"""
Schedule generation and CLI export through the scheduler library's public API.

Model layer: no Django imports. `generate_schedules()` builds a `Scheduler`
from the configuration, reads schedules from `Scheduler.get_models()` one at a
time and reports exactly one `GenerationOutcome`. It never changes session
state; the caller decides what to store (the CLI command in
app/commands/schedules.py, or the GUI's background job in
app/generation_job.py).

    result = generate_schedules(config, limit_override=5)
    if result.outcome == GenerationOutcome.SUCCESS:
        session.set_schedules(result.schedules)

One-run overrides (the generation limit and the optimizer flags) are applied
to a copy of the configuration, so the saved configuration never changes.
`Scheduler(config)` validates the whole configuration itself; the library
reports an invalid one as a ValueError (pydantic's ValidationError is one).

`export_schedule()` writes JSON or CSV with the library's own `JSONWriter` and
`CSVWriter` (used by the CLI; the web GUI exports through app/schedule_io.py).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from scheduler import Scheduler
from scheduler.config import OptimizerFlags
from scheduler.writers import CSVWriter, JSONWriter

from app import lock_solver
from app.locks import find_conflicts

DEFAULT_EXPORT_DIR = Path.cwd() / "exports"


class GenerationOutcome:
    """How a generation run ended, so callers never have to guess from an exception."""

    SUCCESS = "success"
    NO_FEASIBLE_SCHEDULE = "no_feasible_schedule"
    INVALID_CONFIG = "invalid_config"
    RUNTIME_ERROR = "runtime_error"
    CANCELLED = "cancelled"  # the user stopped a run in progress; nothing is stored
    # Locked sections cannot all be kept (a clash between locks, a lock that no
    # longer fits the configuration, or no schedule that keeps them all).
    # Nothing is stored and earlier schedules are left alone.
    LOCK_CONFLICT = "lock_conflict"


@dataclass
class GenerationResult:
    outcome: str
    message: str
    schedules: list  # list of (list of CourseInstance); empty unless outcome == SUCCESS
    # The locked sections this run kept in place (SUCCESS only; empty when nothing was locked).
    kept: tuple[str, ...] = ()


def generate_schedules(
    config,
    limit_override: int | None = None,
    optimizer_overrides=None,
    on_progress=None,
    should_cancel=None,
    locks=None,
) -> GenerationResult:
    """Run the scheduler and report exactly one GenerationOutcome.

    `limit_override` and `optimizer_overrides` apply to this run only (see
    `_run_config`). Does not change session state: the caller decides whether
    and how to store `result.schedules`."""

    # Locked sections (a list of Assignment records, see app/locks.py). Clashes
    # between locks need no solver, so they are caught first.
    lock_list = list(locks) if locks else []
    conflicts = find_conflicts(lock_list)
    if conflicts:
        return GenerationResult(
            GenerationOutcome.LOCK_CONFLICT,
            " ".join(conflict.message for conflict in conflicts)
            + " Unlock one of them and try again. Nothing was generated; "
            "your schedules and configuration are unchanged.",
            [],
        )

    run_config = _run_config(config, limit_override, optimizer_overrides)

    # Scheduler() validates the whole configuration. The library rejects an
    # invalid one with a ValueError (pydantic's ValidationError is a ValueError);
    # anything else at this point is an unexpected failure, not a user mistake.
    try:
        engine = Scheduler(run_config)
    except ValueError as e:
        return GenerationResult(GenerationOutcome.INVALID_CONFIG, str(e), [])
    except Exception as e:  # noqa: BLE001 -- reported to the user, never raised
        return GenerationResult(GenerationOutcome.RUNTIME_ERROR, str(e), [])

    # Turn the locks into extra rules for the solver (app/lock_solver.py).
    if lock_list:
        try:
            plan = lock_solver.plan_locks(engine, lock_list)
            if plan.problems:
                return GenerationResult(
                    GenerationOutcome.LOCK_CONFLICT,
                    " ".join(plan.problems)
                    + " Unlock those sections and try again. Nothing was "
                    "generated; your schedules and configuration are unchanged.",
                    [],
                )
            lock_solver.apply_plan(engine, plan)
        except Exception as e:  # noqa: BLE001 -- the library's private parts changed
            return GenerationResult(
                GenerationOutcome.RUNTIME_ERROR,
                f"Could not apply the locked sections: {e}",
                [],
            )

    # The solver stops at the copy's own limit, which now holds any override.
    limit = getattr(run_config, "limit", None)

    # The solver yields one schedule at a time, so progress is simply "schedules
    # found so far" out of `limit`. Both hooks are optional:
    #   on_progress(found, limit)  called after every schedule that is found
    #   should_cancel()            polled between schedules; True stops the run
    # A Z3 call that is already searching cannot be interrupted, so a cancel is
    # noticed when the schedule being searched for comes back.
    schedules: list = []

    def cancelled() -> GenerationResult:
        return GenerationResult(
            GenerationOutcome.CANCELLED,
            f"Generation was cancelled after {len(schedules)} schedule(s) were found. "
            "Nothing was saved; your previous schedules are unchanged.",
            [],
        )

    try:
        if should_cancel is not None and should_cancel():
            return cancelled()
        for schedule in engine.get_models():
            schedules.append(schedule)
            if on_progress is not None:
                on_progress(len(schedules), limit)
            if limit and len(schedules) >= limit:
                break
            if should_cancel is not None and should_cancel():
                return cancelled()
    except Exception as e:  # noqa: BLE001 -- the Z3 layer; treat as unexpected runtime error
        return GenerationResult(GenerationOutcome.RUNTIME_ERROR, str(e), [])

    if not schedules:
        if lock_list:
            return GenerationResult(
                GenerationOutcome.LOCK_CONFLICT, _locks_cannot_hold(lock_list), []
            )
        return GenerationResult(
            GenerationOutcome.NO_FEASIBLE_SCHEDULE,
            "The solver found no schedule satisfying every hard constraint.",
            [],
        )

    message = f"Generated {len(schedules)} schedule(s)."
    if lock_list:
        # Safety net: the rules should make this impossible, but never hand
        # back a schedule that does not keep a lock.
        try:
            for schedule in schedules:
                broken = lock_solver.unkept_locks(schedule, lock_list)
                if broken:
                    names = ", ".join(f'"{name}"' for name in broken)
                    return GenerationResult(
                        GenerationOutcome.RUNTIME_ERROR,
                        f"A generated schedule did not keep the lock on {names}. "
                        "Nothing was saved.",
                        [],
                    )
        except Exception as e:  # noqa: BLE001 -- unreadable schedule: do not trust it
            return GenerationResult(
                GenerationOutcome.RUNTIME_ERROR,
                f"Could not check the locked sections: {e}",
                [],
            )
        message += f" Kept {len(lock_list)} locked section(s) in place."

    return GenerationResult(
        GenerationOutcome.SUCCESS,
        message,
        schedules,
        tuple(lock.course for lock in lock_list),
    )


def _run_config(config, limit_override, optimizer_overrides):
    """The configuration this run uses: a copy holding the one-run overrides.

    Without overrides it is `config` itself. With either override it is a deep
    copy, so the saved configuration (and its saved limit and flags) never
    changes. The limit has to go into the copy because the library's solver
    stops at the configuration's own `limit`."""
    if limit_override is None and optimizer_overrides is None:
        return config
    run_config = deepcopy(config)
    if optimizer_overrides is not None:
        run_config.optimizer_flags = [
            OptimizerFlags(flag) for flag in optimizer_overrides
        ]
    if limit_override is not None:
        run_config.limit = limit_override
    return run_config


def _locks_cannot_hold(lock_list) -> str:
    """The message for 'the solver found nothing, and there are locks'."""
    names = [lock.course for lock in lock_list]
    shown = ", ".join(f'"{name}"' for name in names[:6])
    if len(names) > 6:
        shown += f" and {len(names) - 6} more"
    return (
        f"No schedule can keep all {len(names)} locked section(s) in place "
        f"({shown}). Unlock one or more of them and try again. Nothing was "
        "generated; your schedules and configuration are unchanged."
    )


def summarize_schedule(schedule) -> str:
    """One line per course assignment: course id, faculty, room/lab,
    meeting times -- enough for a user to understand the schedule at a
    glance (Req #9). Relies on `CourseInstance.as_csv()`, which the
    library's README uses directly for this exact purpose."""
    lines = []
    for course_instance in schedule:
        lines.append(course_instance.as_csv())
    return "\n".join(lines)


def export_schedule(
    schedules: list, fmt: str, out_path: str | None, overwrite: bool = False
) -> Path:
    if fmt not in ("json", "csv"):
        raise ValueError(f"Unknown export format: {fmt!r} (expected 'json' or 'csv')")

    target = (
        Path(out_path)
        if out_path and out_path.strip()
        else DEFAULT_EXPORT_DIR / f"schedule.{fmt}"
    )

    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists() and not overwrite:
        raise FileExistsError(
            f"'{target}' already exists. Re-run with overwrite confirmed to replace it."
        )

    writer_cls = JSONWriter if fmt == "json" else CSVWriter
    with writer_cls(str(target)) as writer:
        for schedule in schedules:
            writer.add_schedule(schedule)

    return target.resolve()
