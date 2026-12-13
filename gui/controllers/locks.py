"""
gui/controllers/locks.py -- locking sections so that the next generation keeps them.

This is the controller behind the padlock buttons on the Schedule Viewer and the "Locked sections"
card on the Schedule Generator. Both pages read and change the SAME list, the session's locks
(app/locks.py), so they always agree with each other.

    lock_section(request, 2, "CMSC 141.01")     lock one section, as placed in schedule 2
    lock_faculty(request, 2, "Hogg")            lock every section Hogg teaches in schedule 2
    unlock_section(request, "CMSC 141.01")
    unlock_faculty(request, "Hogg")             unlock every locked section Hogg teaches
    clear_all(request)                          unlock everything

Every lock and unlock, from these page actions and from the assistant, goes through the same two
functions, lock_sections() and unlock_sections() (see "Changing locks" below).

A lock remembers the section's whole placement (instructor, room, lab, days and times) as it was in
the schedule the user locked it from. Nothing here touches the configuration, the saved schedules or
the undo history.

Every refusal is a ControllerError with a plain sentence for the user. A lock that would clash with
one already held (the same room, lab or instructor at overlapping times) is refused on the spot, so
the user hears about it when they click, not later when generating fails.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.locks import Lock, LockSet, find_conflicts
from app.schedule_io import Assignment
from app.schedule_view import NO_LOCATION_LABEL
from gui.calendar_layout import range_text
from gui.constants import DAY_NAMES
from gui.controllers import schedule_controller
from gui.controllers.errors import ControllerError
from gui.session_store import get_session

FREE = "free"  # not locked
LOCKED = "locked"  # locked, and this schedule places it exactly as locked
DIFFERENT = "different"  # locked, but this schedule places it somewhere else


@dataclass(frozen=True)
class SectionRow:
    """One section of the viewed schedule and how it is locked."""

    assignment: Assignment
    state: str


@dataclass(frozen=True)
class FacultyGroup:
    """The viewed schedule's sections for one instructor, with what the bulk buttons need."""

    faculty: str | None
    rows: tuple[SectionRow, ...]  # the sections to list (may be fewer than in_schedule)
    in_schedule: int  # every section this instructor teaches in the viewed schedule
    to_lock: int  # of those, how many are not yet locked exactly like this
    locked_now: int  # locked sections of this instructor, from any schedule


def _locks(request) -> LockSet:
    return get_session(request).locks


# ---------------------------------------------------------------------- #
#  Reading
# ---------------------------------------------------------------------- #
def lock_count(request) -> int:
    """How many sections are locked."""
    return len(_locks(request))


def locked_assignments(request) -> list[Assignment]:
    """The locked placements, ordered by section name."""
    return _locks(request).assignments()


def section_states(request, assignments) -> dict[str, str]:
    """For each section: FREE, LOCKED or DIFFERENT, judged against the given schedule."""
    locks = _locks(request)
    states: dict[str, str] = {}
    for assignment in assignments:
        if assignment.course not in locks:
            states[assignment.course] = FREE
        elif locks.holds(assignment):
            states[assignment.course] = LOCKED
        else:
            states[assignment.course] = DIFFERENT
    return states


def faculty_groups(
    request, schedule: list[Assignment], shown=None
) -> list[FacultyGroup]:
    """The schedule's sections grouped by instructor (A to Z, "no faculty" last).

    `shown` limits which sections are listed (for example the ones the calendar is showing);
    the counts for the bulk buttons always cover the whole schedule.
    """
    locks = _locks(request)
    states = section_states(request, schedule)
    wanted = None if shown is None else set(shown)

    by_faculty: dict[str | None, list[Assignment]] = {}
    for assignment in schedule:
        by_faculty.setdefault(assignment.faculty, []).append(assignment)

    groups: list[FacultyGroup] = []
    for faculty in sorted(
        by_faculty, key=lambda name: (name is None, (name or "").lower())
    ):
        members = sorted(by_faculty[faculty], key=lambda item: item.course)
        rows = tuple(
            SectionRow(item, states[item.course])
            for item in members
            if wanted is None or item.course in wanted
        )
        if not rows:
            continue
        groups.append(
            FacultyGroup(
                faculty=faculty,
                rows=rows,
                in_schedule=len(members),
                to_lock=sum(1 for item in members if states[item.course] != LOCKED),
                locked_now=len(locks.for_faculty(faculty))
                if faculty is not None
                else 0,
            )
        )
    return groups


# ---------------------------------------------------------------------- #
#  How a section is written in the lock lists (pages and assistant alike)
# ---------------------------------------------------------------------- #
def when_text(
    assignment: Assignment, time_format: str, none: str = "No meeting times"
) -> str:
    """'Mon 09:00-09:50, Wed 09:00-09:50' for a section, or `none` when it never meets."""
    if not assignment.meetings:
        return none
    return ", ".join(
        f"{DAY_NAMES.get(meeting.day, meeting.day)[:3]} "
        f"{range_text(meeting.start, meeting.end, time_format)}"
        for meeting in assignment.meetings
    )


def where_text(assignment: Assignment) -> str:
    """The section's room and lab, or the "no room" label."""
    places = [place for place in (assignment.room, assignment.lab) if place]
    return ", ".join(places) if places else NO_LOCATION_LABEL


# ---------------------------------------------------------------------- #
#  Changing locks
#
#  lock_sections() and unlock_sections() are the only functions that add, replace or remove
#  individual locks (clear_all() just empties the set). Each checks everything before it changes
#  anything, so one unknown section, or one clash, locks and unlocks nothing. The single-section and per-instructor actions the pages use
#  (gui/views_locks.py) and the assistant's tools (gui/ai/locks.py) all go through them, so every
#  way of locking gets the same checks.
# ---------------------------------------------------------------------- #
@dataclass(frozen=True)
class LockChange:
    """What lock_sections did, section by section."""

    locked: tuple[str, ...] = ()  # newly locked
    replaced: tuple[str, ...] = ()  # were locked to another placement; now this one
    already: tuple[str, ...] = ()  # were already locked exactly like this
    released: tuple[str, ...] = ()  # other locks removed (replace_existing)

    @property
    def changed(self) -> bool:
        """True when the set of locks is different afterwards."""
        return bool(self.locked or self.replaced or self.released)


def lock_sections(
    request,
    schedule_number: int,
    sections: Sequence[str],
    replace_existing: bool = False,
) -> LockChange:
    """Lock several sections, exactly as schedule `schedule_number` (1-based) places them.

    All or nothing: when any name is not in that schedule, or the result would clash (the same
    room, lab or instructor at overlapping times), nothing is locked and nothing is released.
    With `replace_existing` every OTHER lock is released first, so the named sections become the
    only locks; the locks that are about to go cannot cause a clash.
    """
    wanted = _distinct(sections)
    if not wanted:
        raise ControllerError("Choose at least one section to lock.")
    schedule = schedule_controller.get_schedule(request, schedule_number - 1)
    placed = {item.course: item for item in schedule}
    missing = [name for name in wanted if name not in placed]
    if missing:
        raise ControllerError(
            f"{_quoted(missing)} {'is' if len(missing) == 1 else 'are'} not in schedule "
            f"{schedule_number}, so {'it' if len(missing) == 1 else 'they'} cannot be "
            "locked from there. Nothing was locked."
        )
    found = [placed[name] for name in wanted]
    locks = _locks(request)
    released = (
        [name for name in locks.sections() if name not in wanted]
        if replace_existing
        else []
    )
    _refuse_clashes(locks, found, ignore=released)

    # Everything is valid: only now does anything change.
    locks.unlock_many(released)
    locked: list[str] = []
    replaced: list[str] = []
    already: list[str] = []
    for item in found:
        earlier = locks.get(item.course)
        if not locks.lock(item, schedule_number):
            already.append(item.course)
        elif earlier is not None:
            replaced.append(item.course)
        else:
            locked.append(item.course)
    return LockChange(tuple(locked), tuple(replaced), tuple(already), tuple(released))


def unlock_sections(request, sections: Sequence[str]) -> list[str]:
    """Unlock several sections; all or nothing (a section that is not locked unlocks nothing).

    Returns the section names that were unlocked, in the order given.
    """
    wanted = _distinct(sections)
    if not wanted:
        raise ControllerError("Choose at least one section to unlock.")
    locks = _locks(request)
    not_locked = [name for name in wanted if name not in locks]
    if not_locked:
        raise ControllerError(
            f"{_quoted(not_locked)} {'is' if len(not_locked) == 1 else 'are'} not "
            "locked. Nothing was unlocked."
        )
    locks.unlock_many(wanted)
    return wanted


def _refuse_clashes(
    locks: LockSet, new: list[Assignment], ignore: Iterable[str] = ()
) -> None:
    """Refuse when locking `new` would clash with a lock already held (or with each other).

    `ignore` names locks that are about to be released, so they cannot clash with anything.
    """
    names = {item.course for item in new}
    released = set(ignore)
    prospective = {
        item.course: item for item in locks.assignments() if item.course not in released
    }
    prospective.update({item.course: item for item in new})
    clashes = [
        clash
        for clash in find_conflicts(prospective.values())
        if clash.first in names or clash.second in names
    ]
    if clashes:
        raise ControllerError(
            " ".join(clash.message for clash in clashes)
            + " Unlock one of them first. Nothing was locked."
        )


# ---------------------------------------------------------------------- #
#  The page actions: one section, or one instructor's sections
# ---------------------------------------------------------------------- #
def lock_section(request, schedule_number: int, section: str) -> str:
    """Lock `section` exactly as schedule `schedule_number` (1-based) places it."""
    change = lock_sections(request, schedule_number, [section])
    if change.already:
        return f'"{section}" was already locked exactly like this.'
    if change.replaced:
        return (
            f'Locked "{section}" to the placement in schedule {schedule_number} '
            "instead of its earlier lock."
        )
    return f'Locked "{section}". It stays exactly as it is the next time you generate schedules.'


def lock_faculty(request, schedule_number: int, faculty: str) -> str:
    """Lock every section `faculty` teaches in schedule `schedule_number` (1-based)."""
    schedule = schedule_controller.get_schedule(request, schedule_number - 1)
    sections = [item.course for item in schedule if item.faculty == faculty]
    if not sections:
        raise ControllerError(
            f"{faculty} does not teach any section in schedule {schedule_number}."
        )
    change = lock_sections(request, schedule_number, sections)
    total = _count(len(sections))
    if not change.changed:
        return f"All {total} taught by {faculty} were already locked exactly like this."
    return (
        f"Locked {total} taught by {faculty}. They stay exactly as they are "
        "the next time you generate schedules."
    )


def unlock_section(request, section: str) -> str:
    """Remove the lock on one section."""
    unlock_sections(request, [section])
    return f'Unlocked "{section}". It can change the next time you generate schedules.'


def unlock_faculty(request, faculty: str) -> str:
    """Remove the lock on every locked section `faculty` teaches."""
    sections = [lock.section for lock in _locks(request).for_faculty(faculty)]
    if not sections:
        raise ControllerError(f"None of the sections taught by {faculty} is locked.")
    unlock_sections(request, sections)
    return f"Unlocked {_count(len(sections))} taught by {faculty}."


def clear_all(request) -> int:
    """Remove every lock. Returns how many there were."""
    return _locks(request).clear()


def locked_entries(request) -> list[Lock]:
    """Every lock (the placement and the schedule it came from), ordered by section name."""
    return list(_locks(request))


def _count(number: int) -> str:
    return f"{number} section{'' if number == 1 else 's'}"


def _distinct(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(name for name in names if name))


def _quoted(names: Iterable[str]) -> str:
    return ", ".join(f'"{name}"' for name in names)
