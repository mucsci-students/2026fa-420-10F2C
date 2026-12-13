"""
The assistant's add tools: one new room, lab, course, faculty member, time slot or class pattern.

    ToolBox(request).call("add_room", {"name": "RODDY150", "capacity": 35})

Each one builds the same form data the Add page would and calls the same controller, so it gets
exactly the same checks, duplicate names included (Sprint 3 story 9). Values the library requires
but the model did not send are asked for (gui/ai/clarify.py), never invented.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from gui.ai.base import (
    WEEKDAYS,
    AiTool,
    AvailabilityArgs,
    NeedsDetails,
    Question,
    _day,
    _join,
    _key,
    _notes,
    _resolve,
)
from gui.constants import DAY_NAMES
from gui.controllers import (
    courses,
    faculty,
    labs,
    patterns,
    rooms,
    timeslots,
)
from gui.controllers.common import require_config
from gui.session_store import get_session

DEFAULT_FACULTY_HOURS = ("09:00", "17:00")  # same default as the CLI's faculty add


# ---------------------------------------------------------------------- #
#  Argument schemas (what the model must send; checked before anything runs)
# ---------------------------------------------------------------------- #
class AddPlaceArgs(BaseModel):
    name: str = Field(description="The new name, exactly as the user wrote it")
    capacity: int = Field(
        description="How many students it holds (a positive whole number)"
    )
    features: list[str] = Field(
        default_factory=list, description="Features it provides, if the user named any"
    )


class AddCourseArgs(BaseModel):
    course_id: str = Field(description='The course ID, e.g. "CMSC 421"')
    credits: int = Field(
        description="Credit hours; an enabled class pattern must have this many credits"
    )
    capacity: int | None = Field(
        default=None,
        description="Enrollment capacity. Leave out if the user did not say; the smallest listed room's "
        "capacity is used, and if there is no room the tool asks for it",
    )
    rooms: list[str] = Field(
        default_factory=list, description="Names of existing rooms the course may use"
    )
    labs: list[str] = Field(
        default_factory=list, description="Names of existing labs the course may use"
    )
    faculty: list[str] = Field(
        default_factory=list,
        description="Names of existing faculty who teach it. Ask the user if not given; leave empty only "
        "when some faculty already prefer this course",
    )
    conflicts: list[str] = Field(
        default_factory=list, description="Course IDs it must not overlap with"
    )
    section_id: str | None = Field(
        default=None, description="Section ID, only if the user gave one"
    )
    modality: str = Field(
        default="in_person", description="in_person, online, or hybrid"
    )


class AddFacultyArgs(BaseModel):
    name: str = Field(
        description="The faculty member's name, exactly as the user wrote it"
    )
    maximum_credits: int = Field(
        default=12, description="Most credits they can teach (default 12)"
    )
    minimum_credits: int = Field(
        default=0, description="Fewest credits they must teach (default 0)"
    )
    unique_course_limit: int = Field(
        default=2, description="Most different courses they can teach (default 2)"
    )
    maximum_days: int = Field(
        default=5, description="Most teaching days per week (default 5)"
    )
    availability: list[AvailabilityArgs] = Field(
        default_factory=list,
        description="When they can teach. Leave empty for the default, every weekday 09:00-17:00",
    )


class AddTimeSlotArgs(BaseModel):
    day: str = Field(description="Weekday: MON, TUE, WED, THU or FRI")
    start: str = Field(description='24-hour start time, e.g. "09:00"')
    end: str = Field(description='24-hour end time, e.g. "17:00"')
    spacing: int = Field(
        default=60,
        description="Minutes between possible class start times (default 60)",
    )

    @field_validator("day")
    @classmethod
    def check_day(cls, value: str) -> str:
        return _day(value)


class MeetingArgs(BaseModel):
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


class AddPatternArgs(BaseModel):
    credits: int = Field(description="Credit hours of courses that use this pattern")
    meetings: list[MeetingArgs] = Field(
        min_length=1, description="The weekly meetings, at least one"
    )
    start_time: str | None = Field(
        default=None, description="Fixed 24-hour start time, only if the user gave one"
    )


# ---------------------------------------------------------------------- #
#  Add tools (story 9) -- the same controller calls as the Add forms
# ---------------------------------------------------------------------- #
def add_room(request, args: AddPlaceArgs) -> str:
    rooms.add_room(
        request,
        {"name": args.name, "capacity": args.capacity, "features": args.features},
    )
    return f"Room '{args.name.strip()}' added with capacity {args.capacity}."


def add_lab(request, args: AddPlaceArgs) -> str:
    labs.add_lab(
        request,
        {"name": args.name, "capacity": args.capacity, "features": args.features},
    )
    return f"Lab '{args.name.strip()}' added with capacity {args.capacity}."


def _someone_prefers(people, course_id: str) -> bool:
    """True when some faculty member already has a preference for this course (the library can
    then work out who teaches it, so the user does not have to name a teacher)."""
    wanted = _key(course_id)
    return any(
        _key(name) == wanted for person in people for name in person.course_preferences
    )


def add_course(request, args: AddCourseArgs) -> str:
    entities = require_config(get_session(request), "adding a course").config
    room_names = _resolve(args.rooms, [room.name for room in entities.rooms])
    lab_names = _resolve(args.labs, [lab.name for lab in entities.labs])
    teachers = _resolve(args.faculty, [person.name for person in entities.faculty])
    conflicts = _resolve(
        args.conflicts, sorted({course.course_id for course in entities.courses})
    )

    # Ask for ALL that is missing at once, instead of trying and failing one library error at a time (or
    # letting the AI guess). A value the user gave, even an empty one ("none"), is answered, not asked again.
    capacity, capacity_note = args.capacity, ""
    sizes = {
        room.name: room.capacity for room in entities.rooms if room.name in room_names
    }
    questions: list[Question] = []
    if capacity is None:
        if sizes:
            smallest = min(sizes, key=lambda name: sizes[name])
            capacity, capacity_note = sizes[smallest], f" (from room {smallest})"
        else:
            questions.append(
                Question("capacity", "How many students does the course hold?")
            )
    people = _join(person.name for person in entities.faculty)
    if not teachers and not _someone_prefers(entities.faculty, args.course_id):
        questions.append(
            Question(
                "faculty",
                "Faculty is required here: nobody prefers this course yet, so say which faculty member "
                f"teaches it (they must already exist: {people}; otherwise add the faculty member first).",
            )
        )
    elif "faculty" not in args.model_fields_set:
        questions.append(
            Question(
                "faculty",
                f'Which faculty teach it? Existing faculty: {people}. Say "none" to let it be chosen '
                "from faculty preferences.",
            )
        )
    if "rooms" not in args.model_fields_set:
        places = _join(room.name for room in entities.rooms)
        questions.append(
            Question(
                "rooms",
                f'Which rooms may it use? Existing rooms: {places}. Say "none" if it needs no room.',
            )
        )
    if questions:
        raise NeedsDetails(questions)

    notices = courses.add_course(
        request,
        {
            "course_id": args.course_id,
            "section_id": args.section_id,
            "credits": args.credits,
            "capacity": capacity,
            "modality": args.modality,
            "room": room_names,
            "lab": lab_names,
            "faculty": teachers,
            "conflicts": conflicts,
        },
    )
    taught = _join(teachers, "chosen from faculty preferences")
    return (
        f"Course '{args.course_id.strip()}' added: {args.credits} credits, capacity {capacity}{capacity_note}, "
        f"rooms: {_join(room_names)}, labs: {_join(lab_names)}, faculty: {taught}."
        + _notes(notices)
    )


def add_faculty(request, args: AddFacultyArgs) -> str:
    if args.availability:
        times: dict[str, list[dict]] = {day: [] for day in WEEKDAYS}
        for item in args.availability:
            times[item.day].append({"start": item.start, "end": item.end})
    else:
        start, end = DEFAULT_FACULTY_HOURS
        times = {day: [{"start": start, "end": end}] for day in WEEKDAYS}
    faculty.add_faculty(
        request,
        {
            "name": args.name,
            "minimum_credits": args.minimum_credits,
            "maximum_credits": args.maximum_credits,
            "unique_course_limit": args.unique_course_limit,
            "maximum_days": args.maximum_days,
            "times": times,
            "mandatory_days": [],
        },
    )
    available = "; ".join(
        f"{day} " + ", ".join(f"{block['start']}-{block['end']}" for block in blocks)
        for day, blocks in times.items()
        if blocks
    )
    return f"Faculty member '{args.name.strip()}' added: up to {args.maximum_credits} credits, available {available}."


def add_time_slot(request, args: AddTimeSlotArgs) -> str:
    warnings = timeslots.add_timeslot(
        request,
        args.day,
        {"start": args.start, "end": args.end, "spacing": args.spacing},
    )
    return (
        f"Time slot added on {DAY_NAMES[args.day]}: {args.start}-{args.end}, "
        f"a class can start every {args.spacing} minutes." + _notes(warnings)
    )


def add_class_pattern(request, args: AddPatternArgs) -> str:
    meetings = [meeting.model_dump() for meeting in args.meetings]
    warnings = patterns.add_pattern(
        request,
        {
            "credits": args.credits,
            "start_time": args.start_time,
            "enabled": True,
            "meetings": meetings,
        },
    )
    summary = ", ".join(
        f"{DAY_NAMES[m.day]} {m.duration} min" + (" (lab)" if m.lab else "")
        for m in args.meetings
    )
    return f"Class pattern added: {args.credits} credits, meeting {summary}." + _notes(
        warnings
    )


# ---------------------------------------------------------------------- #
#  The registry for this file (gui/ai/tools.py adds these to TOOLS)
# ---------------------------------------------------------------------- #
ADD_TOOLS: tuple[AiTool, ...] = (
    AiTool("add_room", "Add a new room.", AddPlaceArgs, add_room, write=True),
    AiTool("add_lab", "Add a new lab.", AddPlaceArgs, add_lab, write=True),
    AiTool(
        "add_course",
        "Add a new course section. Rooms, labs and faculty must already exist.",
        AddCourseArgs,
        add_course,
        write=True,
    ),
    AiTool(
        "add_faculty",
        "Add a new faculty member. The library requires their credit range, course limit and availability: "
        "the application asks the user for any they did not give, so do not fill them in yourself. When the "
        "user accepts the defaults, pass the default values explicitly (availability: an empty list).",
        AddFacultyArgs,
        add_faculty,
        write=True,
        ask=(
            "maximum_credits",
            "minimum_credits",
            "unique_course_limit",
            "availability",
        ),
    ),
    AiTool(
        "add_time_slot",
        "Add a time slot (time block) to one weekday. The library requires the spacing: the application asks "
        "for it when the user did not give it; when they accept the default, pass it explicitly.",
        AddTimeSlotArgs,
        add_time_slot,
        write=True,
        ask=("spacing",),
    ),
    AiTool(
        "add_class_pattern",
        "Add a class pattern: a credit amount and its weekly meetings.",
        AddPatternArgs,
        add_class_pattern,
        write=True,
    ),
)
