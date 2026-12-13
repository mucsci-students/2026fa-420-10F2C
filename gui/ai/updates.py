"""
The assistant's update tools: change one item, sending only what changes.

    ToolBox(request).call("update_room", {"name": "Roddy 140", "capacity": 40})

"Create, update, and delete items in the required configuration areas": every area has an update
tool (rooms, labs, courses, faculty, time slots, class patterns, meetings, global settings), plus
add_meeting. The model only sends what the user wants changed; the tool reads the item as it is
right now, merges the change into it, and hands the complete result to the same controller the
Edit form uses. So the scheduler library validates the COMPLETE configuration, and a failed edit
leaves the last valid configuration untouched, with nothing half-applied. A successful edit lands
in the undo history like any other edit.

Nothing here edits the configuration directly; every change is a controller call.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, Field, field_validator

from gui.ai.base import (
    WEEKDAYS,
    AiTool,
    AvailabilityArgs,
    CourseArgs,
    Unchanged,
    _course_line,
    _day,
    _join,
    _notes,
    _place,
    _plural,
    _resolve,
    find_name,
    not_found,
)
from gui.controllers import (
    courses,
    faculty,
    labs,
    rooms,
    settings,
)
from gui.controllers.errors import ControllerError
from gui.session_store import get_session

UNDO_HINT = "You can undo it from the History page."
NOTHING_TO_CHANGE = "Tell me what to change, for example a new capacity or name."


# ---------------------------------------------------------------------- #
#  Small helpers
# ---------------------------------------------------------------------- #
def existing_name(wanted: str, names: Iterable[str], label: str) -> str:
    """The existing item the user meant, or a ControllerError saying there is none."""
    names = list(names)
    found = find_name(str(wanted).strip(), names)
    if found is None:
        raise ControllerError(not_found(label, wanted, names))
    return found


def hhmm(value: str) -> str:
    """'9:00' -> '09:00' so a time typed loosely still finds the block it names."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value))
    return (
        f"{int(match.group(1)):02d}:{match.group(2)}" if match else str(value).strip()
    )


def config_version(request) -> int:
    """Changes every time the configuration really changes (undo and redo included)."""
    return get_session(request).history.version


def _weekday(value: str) -> str:
    try:
        return _day(value)
    except ValueError as error:
        raise ControllerError(str(error)) from error


class ListChange(BaseModel):
    """How to change a list: replace all of it, or add to it and remove from it."""

    replace: list[str] | None = Field(
        default=None,
        description="Make the list exactly these. Leave out to keep the current list",
    )
    add: list[str] = Field(
        default_factory=list, description="Things to add to the list"
    )
    remove: list[str] = Field(
        default_factory=list, description="Things to take out of the list"
    )

    @property
    def asked(self) -> bool:
        return self.replace is not None or bool(self.add) or bool(self.remove)


def asked_for(*values: Any) -> bool:
    """True when the user asked for at least one change. None and empty mean "not asked";
    False IS a request for optional yes/no fields (disable, not a lab). Flags that default to
    False are passed as `flag or None`."""
    for value in values:
        if isinstance(value, ListChange):
            if value.asked:
                return True
        elif value is None or value == "" or value == []:
            continue
        else:
            return True
    return False


def _edited_list(
    current: list[str], change: ListChange | None, known: Iterable[str] | None = None
) -> list[str]:
    """`current` with the change applied; names are matched to `known` items when given."""
    if change is None or not change.asked:
        return list(current)
    known = list(known) if known is not None else None

    def match(items: list[str], against: Iterable[str] | None) -> list[str]:
        return (
            _resolve(items, against)
            if against is not None
            else [str(item).strip() for item in items]
        )

    result = (
        match(change.replace, known) if change.replace is not None else list(current)
    )
    gone = set(match(change.remove, list(current) if known is None else known))
    result = [item for item in result if item not in gone]
    for item in match(change.add, known):
        if item not in result:
            result.append(item)
    return list(dict.fromkeys(result))


def _list_changes(label: str, before: list[str], after: list[str]) -> list[str]:
    added = [item for item in after if item not in before]
    removed = [item for item in before if item not in after]
    lines = []
    if added:
        lines.append(f"{label} added: {_join(added)}")
    if removed:
        lines.append(f"{label} removed: {_join(removed)}")
    if not added and not removed and before != after:
        lines.append(f"{label} reordered")
    return lines


def _times_from(items: Iterable[AvailabilityArgs]) -> dict[str, list[dict]]:
    times: dict[str, list[dict]] = {}
    for item in items:
        times.setdefault(item.day, []).append(
            {"start": hhmm(item.start), "end": hhmm(item.end)}
        )
    return times


def _times_text(times: dict) -> str:
    rows = [
        f"{day} "
        + ", ".join(f"{block['start']}-{block['end']}" for block in times[day])
        for day in WEEKDAYS
        if times.get(day)
    ]
    return "; ".join(rows) if rows else "any time"


def finish_update(
    request,
    before_version: int,
    label: str,
    changes: list[str],
    notices: list[str],
    now: str = "",
) -> str:
    """The reply for an update: what changed, built from what the controller really did."""
    if config_version(request) == before_version:
        return Unchanged(f"{label} already has those values, so nothing was changed.")
    said = "; ".join(changes) if changes else "updated"
    return (
        f"{label} updated: {said}." + (f" Now: {now}." if now else "") + _notes(notices)
    )


# ---------------------------------------------------------------------- #
#  Rooms and labs
# ---------------------------------------------------------------------- #
class UpdatePlaceArgs(BaseModel):
    name: str = Field(description="The room or lab to change, as the user wrote it")
    new_name: str | None = Field(
        default=None, description="A new name. Only when the user wants to rename it"
    )
    capacity: int | None = Field(
        default=None, description="The new capacity. Only when it should change"
    )
    features: ListChange | None = Field(
        default=None,
        description="Change the features it provides: replace the list, or add/remove some",
    )
    availability: list[AvailabilityArgs] | None = Field(
        default=None,
        description="The COMPLETE new weekly availability (every day and time range). Leave out to keep it",
    )
    any_time: bool = Field(
        default=False,
        description="True to make it available at any time (clears availability)",
    )


def _update_place(
    request, args: UpdatePlaceArgs, *, kind: str, names, get, update
) -> str:
    label = kind.capitalize()
    found = existing_name(args.name, names, kind)
    if not asked_for(
        args.new_name,
        args.capacity,
        args.features,
        args.availability,
        args.any_time or None,
    ):
        raise ControllerError(NOTHING_TO_CHANGE)
    current = get(request, found)

    new_name = (args.new_name or "").strip() or found
    capacity = current["capacity"] if args.capacity is None else args.capacity
    features = _edited_list(current["features"], args.features)
    times = current["times"]
    if args.any_time:
        times = {}
    elif args.availability is not None:
        times = _times_from(args.availability)

    changes = []
    if new_name != found:
        changes.append(f"renamed to '{new_name}'")
    if capacity != current["capacity"]:
        changes.append(f"capacity {current['capacity']} -> {capacity}")
    changes += _list_changes("features", current["features"], features)
    if times != current["times"]:
        changes.append(f"availability: {_times_text(times)}")
    if not changes:
        return Unchanged(
            f"{label} '{found}' already has those values, so nothing was changed."
        )

    before = config_version(request)
    notices = update(
        request,
        found,
        {"name": new_name, "capacity": capacity, "features": features, "times": times},
    )
    return finish_update(
        request,
        before,
        f"{label} '{found}'",
        changes,
        notices,
        _place(get(request, new_name)),
    )


def update_room(request, args: UpdatePlaceArgs) -> str:
    names = [room.name for room in get_session(request).require_config().config.rooms]
    return _update_place(
        request,
        args,
        kind="room",
        names=names,
        get=rooms.get_room,
        update=rooms.update_room,
    )


def update_lab(request, args: UpdatePlaceArgs) -> str:
    names = [lab.name for lab in get_session(request).require_config().config.labs]
    return _update_place(
        request, args, kind="lab", names=names, get=labs.get_lab, update=labs.update_lab
    )


# ---------------------------------------------------------------------- #
#  Courses
# ---------------------------------------------------------------------- #
class SectionArgs(CourseArgs):
    section: str | None = Field(
        default=None,
        description='Which section, e.g. "02", only when the course has several. Leave out if it has one',
    )


class UpdateCourseArgs(SectionArgs):
    new_course_id: str | None = Field(
        default=None, description='A new course ID, e.g. "CMSC 421"'
    )
    new_section_id: str | None = Field(default=None, description="A new section ID")
    credits: int | None = Field(
        default=None,
        description="New credit hours (an enabled class pattern must have them)",
    )
    capacity: int | None = Field(default=None, description="New enrollment capacity")
    modality: str | None = Field(
        default=None, description="in_person, online, or hybrid"
    )
    rooms: ListChange | None = Field(
        default=None, description="Rooms the course may use (names of existing rooms)"
    )
    labs: ListChange | None = Field(
        default=None, description="Labs the course may use (names of existing labs)"
    )
    faculty: ListChange | None = Field(
        default=None,
        description="Faculty who teach it (existing names). Replacing with an empty list lets the scheduler choose",
    )
    conflicts: ListChange | None = Field(
        default=None, description="Course IDs it must not overlap with"
    )
    required_room_features: ListChange | None = Field(
        default=None, description="Features its room must have"
    )
    required_lab_features: ListChange | None = Field(
        default=None, description="Features its lab must have"
    )
    reserve_room_during_lab: bool | None = Field(
        default=None, description="Keep the room reserved during lab meetings"
    )


def find_section(request, args: SectionArgs, what: str) -> dict:
    """The one course section the user meant, as a row of describe_courses()."""
    rows = courses.describe_courses(request)["courses"]
    course_id = existing_name(
        args.course_id, sorted({row["course_id"] for row in rows}), "course"
    )
    sections = [row for row in rows if row["course_id"] == course_id]
    if args.section is None or not str(args.section).strip():
        if len(sections) > 1:
            listing = _join(row["display"] for row in sections)
            raise ControllerError(
                f"{course_id} has {len(sections)} sections ({listing}). Say which one to {what}."
            )
        return sections[0]
    wanted = str(args.section).strip().casefold()
    for row in sections:
        names = {
            str(row["section_id"] or "").casefold(),
            row["display"].casefold(),
            row["display"].split(".")[-1].casefold(),
        }
        if wanted in names:
            return row
    raise ControllerError(
        f"{course_id} has no section '{args.section}'. Its sections are: {_join(row['display'] for row in sections)}."
    )


def update_course(request, args: UpdateCourseArgs) -> str:
    session = get_session(request)
    entities = session.require_config().config
    if not asked_for(
        args.new_course_id, args.new_section_id, args.credits, args.capacity, args.modality, args.rooms,
        args.labs, args.faculty, args.conflicts, args.required_room_features, args.required_lab_features,
        args.reserve_room_during_lab,
    ):  # fmt: skip
        raise ControllerError(NOTHING_TO_CHANGE)
    row = find_section(request, args, "change")
    current = courses.get_course(request, row["index"])

    form = dict(current)
    form["course_id"] = (args.new_course_id or "").strip() or current["course_id"]
    form["section_id"] = (args.new_section_id or "").strip() or current["section_id"]
    for key in ("credits", "capacity"):
        if getattr(args, key) is not None:
            form[key] = getattr(args, key)
    if args.modality is not None:
        form["modality"] = args.modality.strip().lower()
    if args.reserve_room_during_lab is not None:
        form["reserve_room_during_lab"] = args.reserve_room_during_lab

    other_ids = sorted(
        {
            c.course_id
            for position, c in enumerate(entities.courses)
            if position != row["index"]
        }
    )
    for key, field, known in (
        ("room", args.rooms, [room.name for room in entities.rooms]),
        ("lab", args.labs, [lab.name for lab in entities.labs]),
        ("faculty", args.faculty, [person.name for person in entities.faculty]),
        ("conflicts", args.conflicts, other_ids),
    ):
        form[key] = _edited_list(current[key], field, known)
    for key, field in (
        ("required_room_features", args.required_room_features),
        ("required_lab_features", args.required_lab_features),
    ):
        before = [item.strip() for item in str(current[key]).split(",") if item.strip()]
        form[key] = _edited_list(before, field)

    changes = []
    for label, key in (("course ID", "course_id"), ("section ID", "section_id"), ("credits", "credits"),
                       ("capacity", "capacity"), ("modality", "modality"),
                       ("keep room during lab", "reserve_room_during_lab")):  # fmt: skip
        if form[key] != current[key]:
            changes.append(f"{label} {current[key]} -> {form[key]}")
    for label, key in (
        ("rooms", "room"),
        ("labs", "lab"),
        ("faculty", "faculty"),
        ("conflicts", "conflicts"),
    ):
        changes += _list_changes(label, current[key], form[key])
    for label, key in (
        ("required room features", "required_room_features"),
        ("required lab features", "required_lab_features"),
    ):
        before = [item.strip() for item in str(current[key]).split(",") if item.strip()]
        changes += _list_changes(label, before, form[key])
    name = row["display"]
    if not changes:
        return Unchanged(f"{name} already has those values, so nothing was changed.")

    before_version = config_version(request)
    notices = courses.update_course(
        request, row["index"], form, expected_course_id=current["course_id"]
    )
    now_row = courses.describe_courses(request)["courses"][row["index"]]
    return finish_update(
        request,
        before_version,
        f"Course {name}",
        changes,
        notices,
        _course_line(now_row),
    )


# ---------------------------------------------------------------------- #
#  Faculty
# ---------------------------------------------------------------------- #
class PreferenceArgs(BaseModel):
    kind: str = Field(description="What the preference is for: course, room or lab")
    name: str = Field(description="The course ID, room name or lab name")
    weight: int | None = Field(
        default=None,
        ge=0,
        le=10,
        description="How much they want it, 0 to 10. Leave out to REMOVE the preference",
    )

    @field_validator("kind")
    @classmethod
    def check_kind(cls, value: str) -> str:
        kind = str(value).strip().lower()
        if kind not in ("course", "room", "lab"):
            raise ValueError("kind must be course, room or lab")
        return kind


class UpdateFacultyArgs(BaseModel):
    name: str = Field(description="The faculty member to change, as the user wrote it")
    new_name: str | None = Field(
        default=None, description="A new name. Only when the user wants to rename them"
    )
    minimum_credits: int | None = Field(
        default=None, description="Fewest credits they must teach"
    )
    maximum_credits: int | None = Field(
        default=None, description="Most credits they can teach"
    )
    unique_course_limit: int | None = Field(
        default=None, description="Most different courses they can teach"
    )
    maximum_days: int | None = Field(
        default=None, description="Most teaching days per week (0 to 5)"
    )
    availability: list[AvailabilityArgs] | None = Field(
        default=None,
        description="The COMPLETE new weekly availability (every day and range). Leave out to keep it",
    )
    mandatory_days: ListChange | None = Field(
        default=None, description="Weekdays (MON..FRI) they must teach on"
    )
    preferences: list[PreferenceArgs] | None = Field(
        default=None,
        description="Course, room or lab preferences to set (with a weight) or remove (no weight)",
    )


def update_faculty(request, args: UpdateFacultyArgs) -> str:
    session = get_session(request)
    entities = session.require_config().config
    found = existing_name(
        args.name, [person.name for person in entities.faculty], "faculty member"
    )
    if not asked_for(
        args.new_name, args.minimum_credits, args.maximum_credits, args.unique_course_limit, args.maximum_days,
        args.availability, args.mandatory_days, args.preferences,
    ):  # fmt: skip
        raise ControllerError(NOTHING_TO_CHANGE)
    current = faculty.get_faculty(request, found)

    form = {key: current[key] for key in (
        "name", "minimum_credits", "maximum_credits", "unique_course_limit", "maximum_days",
        "mandatory_days", "times", "course_preferences", "room_preferences", "lab_preferences",
    )}  # fmt: skip
    form["name"] = (args.new_name or "").strip() or found
    for key in (
        "minimum_credits",
        "maximum_credits",
        "unique_course_limit",
        "maximum_days",
    ):
        if getattr(args, key) is not None:
            form[key] = getattr(args, key)
        elif form[key] is None:
            # The edit form needs a whole number here; never invent one for the user.
            raise ControllerError(
                f"{found} has no {key.replace('_', ' ')} set. Tell me what it should be."
            )
    if args.availability is not None:
        form["times"] = _times_from(args.availability)
    if args.mandatory_days is not None and args.mandatory_days.asked:
        day_change = ListChange(
            replace=None if args.mandatory_days.replace is None else [_weekday(d) for d in args.mandatory_days.replace],
            add=[_weekday(d) for d in args.mandatory_days.add],
            remove=[_weekday(d) for d in args.mandatory_days.remove],
        )  # fmt: skip
        form["mandatory_days"] = _edited_list(current["mandatory_days"], day_change)

    form["course_preferences"] = dict(current["course_preferences"])
    form["room_preferences"] = dict(current["room_preferences"])
    form["lab_preferences"] = dict(current["lab_preferences"])
    known = {
        "course": sorted({course.course_id for course in entities.courses}),
        "room": [room.name for room in entities.rooms],
        "lab": [lab.name for lab in entities.labs],
    }
    preference_changes = []
    for item in args.preferences or []:
        bucket = form[f"{item.kind}_preferences"]
        target = find_name(
            item.name.strip(), list(bucket) if item.weight is None else known[item.kind]
        )
        if target is None:
            raise ControllerError(
                f"No {item.kind} named '{item.name.strip()}' "
                + (
                    "has a preference to remove."
                    if item.weight is None
                    else "exists to have a preference for."
                )
            )
        if item.weight is None:
            bucket.pop(target, None)
            preference_changes.append(f"{item.kind} preference for {target} removed")
        elif bucket.get(target) != item.weight:
            bucket[target] = item.weight
            preference_changes.append(
                f"{item.kind} preference for {target} set to {item.weight}"
            )

    changes = []
    if form["name"] != found:
        changes.append(f"renamed to '{form['name']}'")
    for label, key in (("minimum credits", "minimum_credits"), ("maximum credits", "maximum_credits"),
                       ("different-course limit", "unique_course_limit"), ("teaching days", "maximum_days")):  # fmt: skip
        if form[key] != current[key]:
            changes.append(f"{label} {current[key]} -> {form[key]}")
    if form["times"] != current["times"]:
        changes.append(f"availability: {_times_text(form['times'])}")
    changes += _list_changes(
        "mandatory days", current["mandatory_days"], form["mandatory_days"]
    )
    changes += preference_changes
    if not changes:
        return Unchanged(
            f"Faculty member '{found}' already has those values, so nothing was changed."
        )

    before_version = config_version(request)
    notices = faculty.update_faculty(request, found, form)
    now = faculty.get_faculty(request, form["name"])
    summary = (
        f"{now['minimum_credits']}-{now['maximum_credits']} credits, at most "
        f"{_plural(now['unique_course_limit'], 'different course')} and {_plural(now['maximum_days'], 'teaching day')}"
    )
    return finish_update(
        request, before_version, f"Faculty member '{found}'", changes, notices, summary
    )


# ---------------------------------------------------------------------- #
#  Global settings
# ---------------------------------------------------------------------- #
class UpdateSettingsArgs(BaseModel):
    limit: int | None = Field(
        default=None, description="New generation limit (a positive whole number)"
    )
    reset_limit: bool = Field(
        default=False,
        description="True to put the generation limit back to its default",
    )
    enable_flags: list[str] = Field(
        default_factory=list, description="Optimizer flags to turn on"
    )
    disable_flags: list[str] = Field(
        default_factory=list, description="Optimizer flags to turn off"
    )


def update_global_settings(request, args: UpdateSettingsArgs) -> str:
    if not asked_for(
        args.limit, args.reset_limit or None, args.enable_flags, args.disable_flags
    ):
        raise ControllerError(NOTHING_TO_CHANGE)
    if args.limit is not None and args.reset_limit:
        raise ControllerError(
            "Ask for either a new generation limit or a reset to the default, not both."
        )
    data = settings.describe_settings(request)
    known = [flag["name"] for flag in data["flags"]]
    enable = [
        existing_name(flag, known, "optimizer flag") for flag in args.enable_flags
    ]
    disable = [
        existing_name(flag, known, "optimizer flag") for flag in args.disable_flags
    ]
    if set(enable) & set(disable):
        raise ControllerError(
            "The same optimizer flag can't be turned both on and off."
        )
    wanted = [
        flag
        for flag in known
        if (flag in data["enabled_flags"] and flag not in disable) or flag in enable
    ]
    limit = data["default_limit"] if args.reset_limit else args.limit
    before = config_version(request)
    changes = settings.update_settings(
        request, {"limit": limit, "optimizer_flags": wanted}
    )
    if config_version(request) == before:
        return Unchanged(
            "The global settings already have those values, so nothing was changed."
        )
    return "Global settings updated: " + " ".join(changes)


# ---------------------------------------------------------------------- #
#  The registry for this file (gui/ai/tools.py adds these to TOOLS)
# ---------------------------------------------------------------------- #
UPDATE_TOOLS: tuple[AiTool, ...] = (
    AiTool(
        "update_room",
        "Change a room: rename it, change its capacity, features or availability. Send only what changes.",
        UpdatePlaceArgs,
        update_room,
        write=True,
    ),
    AiTool(
        "update_lab",
        "Change a lab: rename it, change its capacity, features or availability. Send only what changes.",
        UpdatePlaceArgs,
        update_lab,
        write=True,
    ),
    AiTool(
        "update_course",
        "Change one course section: ID, credits, capacity, modality, rooms, labs, faculty, conflicts, "
        "required features. Send only what changes.",
        UpdateCourseArgs,
        update_course,
        write=True,
    ),
    AiTool(
        "update_faculty",
        "Change a faculty member: name, credit limits, teaching days, availability, mandatory days, "
        "preferences. Send only what changes.",
        UpdateFacultyArgs,
        update_faculty,
        write=True,
    ),
    AiTool(
        "update_global_settings",
        "Change the global settings: the generation limit and which optimizer flags are on.",
        UpdateSettingsArgs,
        update_global_settings,
        write=True,
    ),
)
