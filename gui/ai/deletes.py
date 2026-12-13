"""
The assistant's delete tools: described first, carried out only when the NEXT message confirms.

    ToolBox(request).call("delete_room", {"name": "Roddy 136"})     # shows what would change
    ToolBox(request).call("confirm_delete")                          # in a LATER message

The Delete pages show what a delete will change and wait for the Delete button. The assistant has
no button, so a delete is two steps, and the server (not the model) enforces it:

  1. delete_room / delete_lab / delete_course / delete_faculty / delete_time_slot /
     delete_class_pattern / delete_meeting only DESCRIBE the delete, using the same plan the
     Delete page shows (gui/controllers/dependencies.py: what else changes, which course
     sections would be deleted too, what blocks it). Nothing is deleted.
  2. confirm_delete runs it, but only when the user's NEXT message asks for it. A delete
     described in a request cannot be confirmed in that same request, the description goes
     stale after 10 minutes, and it is refused if the configuration changed in between.

Every delete goes through the normal controller, so the cascade is one validated edit and can be
undone from the History page.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from gui.ai import pending
from gui.ai.base import (
    AiTool,
    NameArgs,
    NoArgs,
    Unchanged,
    _join,
    _notes,
)
from gui.ai.pending import PendingAction
from gui.ai.timing_updates import (
    MeetingRef,
    PatternRef,
    TimeSlotRef,
    find_block,
    meeting_index,
    pattern_index,
)
from gui.ai.updates import SectionArgs, config_version, existing_name, find_section
from gui.constants import DAY_NAMES
from gui.controllers import (
    courses,
    faculty,
    labs,
    meetings,
    patterns,
    rooms,
    timeslots,
)
from gui.controllers import dependencies as deps
from gui.controllers.common import require_config
from gui.controllers.errors import ControllerError
from gui.session_store import get_session

PENDING_SECONDS = 600  # a described delete stops being confirmable after this long
DELETE_SLOT = "pending_delete"  # where the described delete waits (gui/ai/state.py)
UNDO_HINT = "You can undo it from the History page."

_now: Callable[[], float] = time.monotonic  # tests replace this to age a pending delete


# ---------------------------------------------------------------------- #
#  Deletes: described first, carried out only when the NEXT message confirms
#
#  A described delete is a Command (gui/ai/pending.py): an object that holds everything needed to
#  carry the delete out later (`run` calls the same delete controller the Delete pages use), and
#  says what to tell the user when it cannot run any more. confirm_delete and cancel_delete are the
#  invoker's side; the confirmation steps themselves are written once, in pending.confirm.
# ---------------------------------------------------------------------- #
@dataclass
class PendingDelete(PendingAction):
    """A delete that was described and is waiting for the user's confirmation (a concrete Command)."""

    label: str
    token: str  # the request that described it
    created: float
    version: int  # the configuration it described
    done: str
    run: Callable[[Any], list[str]]  # the receiver's work: the delete controller
    ttl: float = PENDING_SECONDS

    def same_request_message(self) -> str:
        return (
            "A delete has to be confirmed in a separate message, after you have seen what it would change. "
            "Nothing was deleted."
        )

    def expired_message(self) -> str:
        return f"That delete ({self.label}) was described too long ago. Ask me again."

    def stale_message(self, request) -> str | None:
        if config_version(request) != self.version:
            return (
                f"The configuration changed after I described deleting {self.label}, so I did not delete it. "
                "Ask me again to see what it would do now."
            )
        return None

    def execute(self, request) -> str:
        notices = self.run(request)
        return f"{self.done}{_notes(notices)} {UNDO_HINT}"


def _short_names(names: list[str], limit: int = 8) -> str:
    names = list(names)
    return (
        _join(names)
        if len(names) <= limit
        else _join(names[:limit]) + f" and {len(names) - limit} more"
    )


def _plan_lines(plan: deps.Plan) -> list[str]:
    lines = [f"- {effect}" for effect in plan.effects]
    for group in plan.groups:
        lines.append(f"  {group['title']}: {_short_names(group['names'])}")
    lines += [f"- Note: {note}" for note in plan.notes]
    return lines or ["- Nothing else in the configuration refers to it."]


def _stage(
    request, *, label: str, lines: list[str], done: str, run: Callable[[Any], list[str]]
) -> str:
    """Remember the delete that was just described, and tell the user what it would do."""
    session = get_session(request)
    pending.stage(
        session,
        DELETE_SLOT,
        PendingDelete(
            label,
            pending.request_token(request),
            _now(),
            session.history.version,
            done,
            run,
        ),
    )
    return "\n".join(
        [f"Deleting {label} would do this:"]
        + lines
        + [
            'Nothing has been deleted yet. Reply "confirm" to delete it, or "cancel" to keep it.'
        ]
    )


def _stage_plan(
    request, kind: str, ident, label: str, run: Callable[[Any], list[str]]
) -> str:
    config = require_config(get_session(request), "deleting")
    the_plan = deps.plan(config, kind, ident)
    deps.resolve(the_plan)  # raises with the reason when something blocks the delete
    return _stage(
        request,
        label=label,
        lines=_plan_lines(the_plan),
        done=f"Deleted {label}.",
        run=run,
    )


def delete_room(request, args: NameArgs) -> str:
    name = existing_name(
        args.name,
        [room.name for room in get_session(request).require_config().config.rooms],
        "room",
    )
    return _stage_plan(
        request,
        "room",
        name,
        f"room '{name}'",
        lambda req: rooms.delete_room(req, name),
    )


def delete_lab(request, args: NameArgs) -> str:
    name = existing_name(
        args.name,
        [lab.name for lab in get_session(request).require_config().config.labs],
        "lab",
    )
    return _stage_plan(
        request, "lab", name, f"lab '{name}'", lambda req: labs.delete_lab(req, name)
    )


def delete_faculty(request, args: NameArgs) -> str:
    people = [
        person.name for person in get_session(request).require_config().config.faculty
    ]
    name = existing_name(args.name, people, "faculty member")
    return _stage_plan(
        request,
        "faculty",
        name,
        f"faculty member '{name}'",
        lambda req: faculty.delete_faculty(req, name),
    )


def delete_course(request, args: SectionArgs) -> str:
    row = find_section(request, args, "delete")
    course_id, index = row["course_id"], row["index"]
    return _stage_plan(
        request, "course", index, f"course section {row['display']}",
        lambda req: courses.delete_course(req, index, expected_course_id=course_id),
    )  # fmt: skip


def delete_class_pattern(request, args: PatternRef) -> str:
    index = pattern_index(request, args)
    pattern = patterns.get_pattern(request, index)
    label = (
        f"class pattern {index} ({pattern['credits']} credits: {pattern['summary']})"
    )
    return _stage_plan(
        request,
        "pattern",
        index,
        label,
        lambda req: patterns.delete_pattern(req, index),
    )


def delete_time_slot(request, args: TimeSlotRef) -> str:
    index, block = find_block(request, args.day, args.start)
    day_blocks = next(
        item
        for item in timeslots.describe_timeslots(request)["days"]
        if item["day"] == args.day
    )["blocks"]
    if len(day_blocks) == 1:
        raise ControllerError(
            f"Can't delete the only time block on {args.day} -- every weekday needs at least one."
        )
    label = f"the {DAY_NAMES[args.day]} time slot {block['start']}-{block['end']}"
    return _stage(
        request, label=label, lines=["- Nothing else in the configuration refers to it, but fewer time slots may leave some classes with fewer places to go."],
        done=f"Deleted {label}.", run=lambda req: timeslots.delete_timeslot(req, args.day, index),
    )  # fmt: skip


def delete_meeting(request, args: MeetingRef) -> str:
    pattern, meeting = meeting_index(request, args)
    count = len(
        get_session(request).require_config().time_slot_config.classes[pattern].meetings
    )
    if count == 1:
        raise ControllerError(meetings.LAST_MEETING_MESSAGE)
    row = meetings.get_meeting(request, pattern, meeting)
    label = f"meeting {args.meeting_number} of pattern {pattern} ({row['summary']})"
    return _stage(
        request, label=label, lines=["- It is removed from its class pattern; the pattern keeps its other meetings."],
        done=f"Deleted {label}.", run=lambda req: meetings.delete_meeting(req, pattern, meeting),
    )  # fmt: skip


def confirm_delete(request, args: NoArgs) -> str:
    """Carry out the delete described in an EARLIER message, if it is still what was described."""
    return pending.confirm(
        request,
        get_session(request),
        DELETE_SLOT,
        now=_now,
        nothing_waiting=(
            "There is nothing waiting to be deleted. Ask me to delete something first, then confirm."
        ),
    )


def cancel_delete(request, args: NoArgs) -> str:
    """Forget the delete that was described. Nothing is deleted."""
    waiting = pending.take(get_session(request), DELETE_SLOT)
    if waiting is None:
        return Unchanged("Nothing was waiting to be deleted.")
    label = waiting.label[:1].upper() + waiting.label[1:]
    return Unchanged(f"Cancelled. {label} was not deleted.")


# ---------------------------------------------------------------------- #
#  The registry for this file (gui/ai/tools.py adds these to TOOLS)
# ---------------------------------------------------------------------- #
DELETE_TOOLS: tuple[AiTool, ...] = (
    AiTool(
        "delete_room",
        "Describe what deleting a room would change. Deletes nothing yet.",
        NameArgs,
        delete_room,
        acts=True,
    ),
    AiTool(
        "delete_lab",
        "Describe what deleting a lab would change. Deletes nothing yet.",
        NameArgs,
        delete_lab,
        acts=True,
    ),
    AiTool(
        "delete_course",
        "Describe what deleting a course section would change. Deletes nothing yet.",
        SectionArgs,
        delete_course,
        acts=True,
    ),
    AiTool(
        "delete_faculty",
        "Describe what deleting a faculty member would change. Deletes nothing yet.",
        NameArgs,
        delete_faculty,
        acts=True,
    ),
    AiTool(
        "delete_time_slot",
        "Describe what deleting a time slot (found by weekday and start time) would change. Deletes nothing yet.",
        TimeSlotRef,
        delete_time_slot,
        acts=True,
    ),
    AiTool(
        "delete_class_pattern",
        "Describe what deleting a class pattern would change. Deletes nothing yet.",
        PatternRef,
        delete_class_pattern,
        acts=True,
    ),
    AiTool(
        "delete_meeting",
        "Describe what deleting one meeting of a class pattern would change. Deletes nothing yet.",
        MeetingRef,
        delete_meeting,
        acts=True,
    ),
    AiTool(
        "confirm_delete",
        "Carry out the delete that a delete_* tool described in an EARLIER message. The application "
        "remembers which one, so call it immediately, with no questions, whenever the user's newest "
        "message just agrees to go ahead ('confirm', 'yes', 'do it'). Never in the same message that "
        "asked for the delete.",
        NoArgs,
        confirm_delete,
        write=True,
    ),
    AiTool(
        "cancel_delete",
        "Drop the delete that was described. Call it when the user says no, cancel or keep it.",
        NoArgs,
        cancel_delete,
    ),
)
