"""
The assistant's lookup tools: they read the open configuration and never change anything.

    ToolBox(request).call("list_rooms")
    ToolBox(request).call("get_faculty", {"name": "Hogg"})

Each one reads the configuration fresh through the same controller functions the pages use, so
an edit made in the Configuration Editor a moment ago is always seen (Sprint 3 story 6). Their
results are for the model to read (see AiTool.final in gui/ai/base.py): it can look something up
and then act on it, or answer in its own words.
"""

from __future__ import annotations

from gui.ai.base import (
    AiTool,
    CourseArgs,
    NameArgs,
    NoArgs,
    _course_line,
    _join,
    _place,
    _plural,
    _require,
    find_name,
    not_found,
)
from gui.ai.prompt import CAPABILITIES
from gui.controllers import (
    config_controller,
    courses,
    faculty,
    labs,
    meetings,
    patterns,
    rooms,
    settings,
    timeslots,
)


# ---------------------------------------------------------------------- #
#  Read tools (story 8) -- never change anything
# ---------------------------------------------------------------------- #
def describe_capabilities(request, args) -> str:
    return CAPABILITIES


def show_configuration(request, args) -> str:
    data = _require(config_controller.describe_configuration(request))
    counts = data["counts"]
    name = data.get("name") or "an unsaved configuration"
    lines = [f"The open configuration is {name}:"]
    for key, label in (
        ("rooms", "room"),
        ("labs", "lab"),
        ("courses", "course section"),
        ("faculty", "faculty member"),
        ("time_blocks", "time slot"),
        ("patterns", "class pattern"),
        ("meetings", "meeting"),
    ):
        lines.append(f"- {_plural(counts.get(key) or 0, label)}")
    lines.append(
        "It has unsaved changes." if data["dirty"] else "It has no unsaved changes."
    )
    return "\n".join(lines)


def list_rooms(request, args) -> str:
    items = _require(rooms.describe_rooms(request))["rooms"]
    if not items:
        return "There are no rooms in the configuration."
    return "\n".join(
        [f"Rooms ({len(items)}):"]
        + [f"- {room['name']}: {_place(room)}" for room in items]
    )


def get_room(request, args: NameArgs) -> str:
    items = _require(rooms.describe_rooms(request))["rooms"]
    found = find_name(args.name, [room["name"] for room in items])
    if found is None:
        return not_found("room", args.name, [room["name"] for room in items])
    room = next(room for room in items if room["name"] == found)
    used = f" Used by {_join(room['referenced_by'])}." if room["referenced_by"] else ""
    return f"Room {room['name']}: {_place(room)}.{used}"


def list_labs(request, args) -> str:
    items = _require(labs.describe_labs(request))["labs"]
    if not items:
        return "There are no labs in the configuration."
    return "\n".join(
        [f"Labs ({len(items)}):"] + [f"- {lab['name']}: {_place(lab)}" for lab in items]
    )


def get_lab(request, args: NameArgs) -> str:
    items = _require(labs.describe_labs(request))["labs"]
    found = find_name(args.name, [lab["name"] for lab in items])
    if found is None:
        return not_found("lab", args.name, [lab["name"] for lab in items])
    lab = next(lab for lab in items if lab["name"] == found)
    used = f" Used by {_join(lab['referenced_by'])}." if lab["referenced_by"] else ""
    return f"Lab {lab['name']}: {_place(lab)}.{used}"


def list_courses(request, args) -> str:
    rows = _require(courses.describe_courses(request))["courses"]
    if not rows:
        return "There are no courses in the configuration."
    lines = [f"Course sections ({len(rows)}):"]
    lines += [
        f"- {row['display']}: {row['credits']} credits, capacity {row['capacity']}"
        for row in rows
    ]
    return "\n".join(lines)


def get_course(request, args: CourseArgs) -> str:
    rows = _require(courses.describe_courses(request))["courses"]
    found = find_name(args.course_id, sorted({row["course_id"] for row in rows}))
    if found is None:
        ids = sorted({row["course_id"] for row in rows})
        return not_found("course", args.course_id, ids).replace(" named '", " '", 1)
    sections = [row for row in rows if row["course_id"] == found]
    if len(sections) == 1:
        return _course_line(sections[0]) + "."
    lines = [f"{found} has {len(sections)} sections:"]
    return "\n".join(lines + [f"- {_course_line(row)}" for row in sections])


def list_faculty(request, args) -> str:
    people = _require(faculty.describe_faculty(request))["faculty"]
    if not people:
        return "There are no faculty in the configuration."
    lines = [f"Faculty ({len(people)}):"]
    lines += [
        f"- {person['name']}: {person['minimum_credits']}-{person['maximum_credits']} credits"
        for person in people
    ]
    return "\n".join(lines)


def get_faculty(request, args: NameArgs) -> str:
    people = _require(faculty.describe_faculty(request))["faculty"]
    found = find_name(args.name, [person["name"] for person in people])
    if found is None:
        return not_found(
            "faculty member", args.name, [person["name"] for person in people]
        )
    person = next(person for person in people if person["name"] == found)
    available = (
        "; ".join(f"{row['day']} {row['ranges']}" for row in person["availability"])
        or "never"
    )
    preferences = "; ".join(
        f"{group['label']}: "
        + _join(f"{entry['name']} ({entry['weight']})" for entry in group["entries"])
        for group in person["preferences"]
        if group["entries"]
    )
    limit, days = person["unique_course_limit"], person["maximum_days"]
    lines = [
        f"Faculty member {person['name']}: {person['minimum_credits']}-{person['maximum_credits']} credits, "
        + (
            f"at most {_plural(limit, 'different course')}, "
            if limit is not None
            else ""
        )
        + (
            f"at most {_plural(days, 'teaching day')} a week."
            if days is not None
            else "no limit on teaching days."
        ),
        f"Available: {available}.",
        f"Mandatory days: {_join(person['mandatory_days'])}.",
        f"Preferences: {preferences or 'none'}.",
    ]
    if person["referenced_by"]:
        lines.append(f"Assigned to {_join(person['referenced_by'])}.")
    return "\n".join(lines)


def list_time_slots(request, args) -> str:
    data = _require(timeslots.describe_timeslots(request))
    lines = ["Time slots:"]
    for day in data["days"]:
        blocks = [
            f"{b['start']}-{b['end']} (every {b['spacing']} min)" for b in day["blocks"]
        ]
        lines.append(f"- {day['day']}: {_join(blocks)}")
    lines.append(
        f"Max time gap: {data['max_time_gap']} min. Min time overlap: {data['min_time_overlap']} min."
    )
    return "\n".join(lines)


def list_class_patterns(request, args) -> str:
    rows = _require(patterns.describe_patterns(request))["patterns"]
    if not rows:
        return "There are no class patterns in the configuration."
    lines = [f"Class patterns ({len(rows)}) and their meetings:"]
    for row in rows:
        extra = "" if row["enabled"] else " (disabled)"
        if row["start_time"]:
            extra += f", starts at {row['start_time']}"
        lines.append(
            f"- Pattern {row['index']}: {row['credits']} credits{extra}: {row['summary']}"
        )
    return "\n".join(lines)


def list_meetings(request, args) -> str:
    rows = _require(meetings.describe_meetings(request))["patterns"]
    if not rows:
        return "There are no class patterns, so there are no meetings."
    lines = [
        "Meetings, by class pattern (meetings are numbered from 1 within their pattern):"
    ]
    for row in rows:
        extra = "" if row["enabled"] else ", disabled"
        lines.append(f"- Pattern {row['index']} ({row['credits']} credits{extra}):")
        lines += [
            f"  {number}. {meeting['summary']}"
            for number, meeting in enumerate(row["meetings"], start=1)
        ]
    return "\n".join(lines)


def get_global_settings(request, args) -> str:
    data = _require(settings.describe_settings(request))
    default = " (the default)" if data["is_default_limit"] else ""
    on = [flag["name"] for flag in data["flags"] if flag["enabled"]]
    off = [flag["name"] for flag in data["flags"] if not flag["enabled"]]
    return (
        f"Generation limit: {data['limit']}{default}.\n"
        f"Optimizer flags on: {_join(on)}.\nOptimizer flags off: {_join(off)}."
    )


# ---------------------------------------------------------------------- #
#  The registry for this file (gui/ai/tools.py adds these to TOOLS)
# ---------------------------------------------------------------------- #
LOOKUP_TOOLS: tuple[AiTool, ...] = (
    AiTool(
        "describe_capabilities",
        "Say what this assistant can do. Use when the user asks what you can do or asks for help.",
        NoArgs,
        describe_capabilities,
        needs_config=False,
    ),
    AiTool(
        "show_configuration",
        "Summarize the open configuration: how many of each item it has.",
        NoArgs,
        show_configuration,
    ),
    AiTool("list_rooms", "List every room with its capacity.", NoArgs, list_rooms),
    AiTool(
        "get_room",
        "Show one room: capacity, features, availability, what uses it.",
        NameArgs,
        get_room,
    ),
    AiTool("list_labs", "List every lab with its capacity.", NoArgs, list_labs),
    AiTool(
        "get_lab",
        "Show one lab: capacity, features, availability, what uses it.",
        NameArgs,
        get_lab,
    ),
    AiTool(
        "list_courses",
        "List every course section with credits and capacity.",
        NoArgs,
        list_courses,
    ),
    AiTool(
        "get_course",
        "Show one course: credits, capacity, rooms, labs, faculty, conflicts (all of its sections).",
        CourseArgs,
        get_course,
    ),
    AiTool(
        "list_faculty",
        "List every faculty member with their credit range.",
        NoArgs,
        list_faculty,
    ),
    AiTool(
        "get_faculty",
        "Show one faculty member: credits, availability, preferences, assigned courses.",
        NameArgs,
        get_faculty,
    ),
    AiTool(
        "list_time_slots",
        "List the time slots (time blocks) for each weekday.",
        NoArgs,
        list_time_slots,
    ),
    AiTool(
        "list_class_patterns",
        "List the class patterns and the meetings each one has.",
        NoArgs,
        list_class_patterns,
    ),
    AiTool(
        "list_meetings",
        "List every meeting of every class pattern, numbered within its pattern.",
        NoArgs,
        list_meetings,
    ),
    AiTool(
        "get_global_settings",
        "Show the global settings: generation limit and optimizer flags.",
        NoArgs,
        get_global_settings,
    ),
)
