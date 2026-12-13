"""
The assistant's update tools for when classes can meet: time slots, timing options, class
patterns and their meetings (including add_meeting).

    ToolBox(request).call("update_time_slot", {"day": "MON", "start": "08:00", "end": "18:00"})
    ToolBox(request).call("add_meeting", {"pattern": 2, "day": "FRI", "duration": 50})

They work like the other update tools (gui/ai/updates.py): only what changes is sent, the tool
merges it into the item as it is now and hands the complete result to the same controller the
Edit form uses, so the scheduler library validates the whole configuration.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from gui.ai.base import (
    AiTool,
    Unchanged,
    _day,
    _join,
    _notes,
    _plural,
)
from gui.ai.updates import (
    NOTHING_TO_CHANGE,
    asked_for,
    config_version,
    finish_update,
    hhmm,
)
from gui.constants import DAY_NAMES
from gui.controllers import (
    meetings,
    patterns,
    timeslots,
)
from gui.controllers.errors import ControllerError
from gui.session_store import get_session


# ---------------------------------------------------------------------- #
#  Time slots
# ---------------------------------------------------------------------- #
class TimeSlotRef(BaseModel):
    day: str = Field(description="Weekday: MON, TUE, WED, THU or FRI")
    start: str = Field(
        description='Start time of the existing time slot, 24-hour, e.g. "08:00"'
    )

    @field_validator("day")
    @classmethod
    def check_day(cls, value: str) -> str:
        return _day(value)


class UpdateTimeSlotArgs(TimeSlotRef):
    new_start: str | None = Field(default=None, description="New start time (24-hour)")
    new_end: str | None = Field(default=None, description="New end time (24-hour)")
    new_spacing: int | None = Field(
        default=None, description="New minutes between possible class start times"
    )


class TimingOptionsArgs(BaseModel):
    max_time_gap: int | None = Field(
        default=None,
        description="Largest gap in minutes allowed between a faculty member's classes",
    )
    min_time_overlap: int | None = Field(
        default=None,
        description="Smallest overlap in minutes that counts as an overlap",
    )


def find_block(request, day: str, start: str) -> tuple[int, dict]:
    blocks = timeslots.describe_timeslots(request)
    row = next(item for item in blocks["days"] if item["day"] == day)["blocks"]
    wanted = hhmm(start)
    for block in row:
        if block["start"] == wanted:
            return block["index"], block
    starts = _join(f"{block['start']}-{block['end']}" for block in row)
    raise ControllerError(
        f"There is no time slot starting at {wanted} on {DAY_NAMES[day]}. Its time slots are: {starts}."
    )


def update_time_slot(request, args: UpdateTimeSlotArgs) -> str:
    if not asked_for(args.new_start, args.new_end, args.new_spacing):
        raise ControllerError(NOTHING_TO_CHANGE)
    index, block = find_block(request, args.day, args.start)
    form = {
        "start": hhmm(args.new_start) if args.new_start else block["start"],
        "end": hhmm(args.new_end) if args.new_end else block["end"],
        "spacing": block["spacing"] if args.new_spacing is None else args.new_spacing,
    }
    label = f"The {DAY_NAMES[args.day]} time slot {block['start']}-{block['end']}"
    if (form["start"], form["end"], form["spacing"]) == (
        block["start"],
        block["end"],
        block["spacing"],
    ):
        return Unchanged(f"{label} already has those values, so nothing was changed.")
    before = config_version(request)
    warnings = timeslots.update_timeslot(request, args.day, index, form)
    now = f"{form['start']}-{form['end']}, a class can start every {form['spacing']} minutes"
    return finish_update(request, before, label, [f"now {now}"], warnings)


def update_timing_options(request, args: TimingOptionsArgs) -> str:
    if not asked_for(args.max_time_gap, args.min_time_overlap):
        raise ControllerError(NOTHING_TO_CHANGE)
    now = timeslots.describe_timeslots(request)
    form = {
        "max_time_gap": args.max_time_gap
        if args.max_time_gap is not None
        else now["max_time_gap"],
        "min_time_overlap": args.min_time_overlap
        if args.min_time_overlap is not None
        else now["min_time_overlap"],
    }
    changes = []
    if form["max_time_gap"] != now["max_time_gap"]:
        changes.append(
            f"max time gap {now['max_time_gap']} -> {form['max_time_gap']} min"
        )
    if form["min_time_overlap"] != now["min_time_overlap"]:
        changes.append(
            f"min time overlap {now['min_time_overlap']} -> {form['min_time_overlap']} min"
        )
    if not changes:
        return Unchanged(
            "The time slot timing options already have those values, so nothing was changed."
        )
    before = config_version(request)
    timeslots.update_timing_options(request, form)
    return finish_update(request, before, "The time slot timing options", changes, [])


# ---------------------------------------------------------------------- #
#  Class patterns and meetings
# ---------------------------------------------------------------------- #
class PatternRef(BaseModel):
    pattern_number: int = Field(
        description='The pattern number shown by list_class_patterns ("Pattern 2" is 2)'
    )


class UpdatePatternArgs(PatternRef):
    credits: int | None = Field(default=None, description="New credit hours")
    start_time: str | None = Field(
        default=None, description="A fixed 24-hour start time for the whole pattern"
    )
    clear_start_time: bool = Field(
        default=False, description="True to remove the pattern's fixed start time"
    )
    enabled: bool | None = Field(
        default=None, description="True to enable the pattern, False to disable it"
    )


class MeetingRef(PatternRef):
    meeting_number: int = Field(
        description="The meeting's number within its pattern, counting from 1"
    )


class AddMeetingArgs(PatternRef):
    day: str = Field(description="Weekday: MON, TUE, WED, THU or FRI")
    duration: int = Field(description="Length of the meeting in minutes")
    lab: bool = Field(
        default=False, description="True if this meeting is held in a lab"
    )
    delivery: str = Field(
        default="in_person", description="in_person, online, or hybrid"
    )
    start_time: str | None = Field(
        default=None, description="Fixed 24-hour start time, only if the user gave one"
    )

    @field_validator("day")
    @classmethod
    def check_day(cls, value: str) -> str:
        return _day(value)


class UpdateMeetingArgs(MeetingRef):
    day: str | None = Field(
        default=None, description="New weekday: MON, TUE, WED, THU or FRI"
    )
    duration: int | None = Field(default=None, description="New length in minutes")
    lab: bool | None = Field(
        default=None, description="True if it should be held in a lab"
    )
    delivery: str | None = Field(
        default=None, description="in_person, online, or hybrid"
    )
    start_time: str | None = Field(
        default=None, description="A fixed 24-hour start time"
    )
    clear_start_time: bool = Field(
        default=False, description="True to remove the meeting's fixed start time"
    )

    @field_validator("day")
    @classmethod
    def check_day(cls, value: str | None) -> str | None:
        return None if value is None else _day(value)


def pattern_index(request, args: PatternRef) -> int:
    count = len(get_session(request).require_config().time_slot_config.classes)
    if not 0 <= args.pattern_number < count:
        raise ControllerError(
            f"There is no class pattern {args.pattern_number}. Patterns are numbered 0 to {count - 1}; "
            "list_class_patterns shows them."
        )
    return args.pattern_number


def meeting_index(request, args: MeetingRef) -> tuple[int, int]:
    pattern = pattern_index(request, args)
    count = len(
        get_session(request).require_config().time_slot_config.classes[pattern].meetings
    )
    if not 1 <= args.meeting_number <= count:
        raise ControllerError(
            f"Pattern {pattern} has {_plural(count, 'meeting')}, numbered 1 to {count}."
        )
    return pattern, args.meeting_number - 1


def add_meeting(request, args: AddMeetingArgs) -> str:
    pattern = pattern_index(request, args)
    warnings = meetings.add_meeting(
        request,
        pattern,
        {
            "day": args.day,
            "duration": args.duration,
            "lab": args.lab,
            "delivery": args.delivery,
            "start_time": args.start_time,
        },
    )
    return (
        f"Meeting added to pattern {pattern}: {DAY_NAMES[args.day]} {args.duration} min"
        + (" (lab)" if args.lab else "")
        + "."
        + _notes(warnings)
    )


def update_class_pattern(request, args: UpdatePatternArgs) -> str:
    if not asked_for(
        args.credits, args.start_time, args.clear_start_time or None, args.enabled
    ):
        raise ControllerError(NOTHING_TO_CHANGE)
    index = pattern_index(request, args)
    current = patterns.get_pattern(request, index)
    form = {
        "credits": current["credits"] if args.credits is None else args.credits,
        "start_time": ""
        if args.clear_start_time
        else (hhmm(args.start_time) if args.start_time else current["start_time"]),
        "enabled": current["enabled"] if args.enabled is None else args.enabled,
    }
    changes = []
    if form["credits"] != current["credits"]:
        changes.append(f"credits {current['credits']} -> {form['credits']}")
    if form["start_time"] != current["start_time"]:
        changes.append(
            f"start time {current['start_time'] or 'none'} -> {form['start_time'] or 'none'}"
        )
    if form["enabled"] != current["enabled"]:
        changes.append("enabled" if form["enabled"] else "disabled")
    label = f"Class pattern {index}"
    if not changes:
        return Unchanged(f"{label} already has those values, so nothing was changed.")
    before = config_version(request)
    warnings = patterns.update_pattern(request, index, form)
    return finish_update(request, before, label, changes, warnings, current["summary"])


def update_meeting(request, args: UpdateMeetingArgs) -> str:
    if not asked_for(
        args.day,
        args.duration,
        args.lab,
        args.delivery,
        args.start_time,
        args.clear_start_time or None,
    ):
        raise ControllerError(NOTHING_TO_CHANGE)
    pattern, meeting = meeting_index(request, args)
    current = meetings.get_meeting(request, pattern, meeting)
    form = {
        "day": args.day or current["day"],
        "duration": current["duration"] if args.duration is None else args.duration,
        "lab": current["lab"] if args.lab is None else args.lab,
        "delivery": (args.delivery or current["delivery"]).strip().lower(),
        "start_time": ""
        if args.clear_start_time
        else (hhmm(args.start_time) if args.start_time else current["start_time"]),
    }
    changes = []
    for label, key in (
        ("day", "day"),
        ("duration", "duration"),
        ("lab", "lab"),
        ("delivery", "delivery"),
        ("start time", "start_time"),
    ):
        if form[key] != current[key]:
            changes.append(f"{label} {current[key] or 'none'} -> {form[key] or 'none'}")
    label = f"Meeting {args.meeting_number} of pattern {pattern}"
    if not changes:
        return Unchanged(f"{label} already has those values, so nothing was changed.")
    before = config_version(request)
    warnings = meetings.update_meeting(request, pattern, meeting, form)
    return finish_update(request, before, label, changes, warnings)


# ---------------------------------------------------------------------- #
#  The registry for this file (gui/ai/tools.py adds these to TOOLS)
# ---------------------------------------------------------------------- #
TIMING_UPDATE_TOOLS: tuple[AiTool, ...] = (
    AiTool(
        "add_meeting",
        "Add one meeting to an existing class pattern.",
        AddMeetingArgs,
        add_meeting,
        write=True,
    ),
    AiTool(
        "update_time_slot",
        "Change one time slot (found by its weekday and start time): its start, end or spacing.",
        UpdateTimeSlotArgs,
        update_time_slot,
        write=True,
    ),
    AiTool(
        "update_timing_options",
        "Change the max time gap and min time overlap used with time slots.",
        TimingOptionsArgs,
        update_timing_options,
        write=True,
    ),
    AiTool(
        "update_class_pattern",
        "Change a class pattern (found by its number): credits, fixed start time, enabled or disabled.",
        UpdatePatternArgs,
        update_class_pattern,
        write=True,
    ),
    AiTool(
        "update_meeting",
        "Change one meeting of a class pattern: day, duration, lab, delivery or fixed start time.",
        UpdateMeetingArgs,
        update_meeting,
        write=True,
    ),
)
