"""The CLI shell's command functions, one module per configuration area.

app/shell.py calls them as ``commands.add_room(session)`` and so on. Each one
lives in its area's module (``rooms.py``, ``courses.py``, ...); this package
only gathers them so the shell has one place to import from. Tests that need to
replace a prompt or a library model patch it on the area's module, for example
``monkeypatch.setattr(app.commands.rooms, "prompt_room_fields", fake)``.
"""

from .configuration import (
    load_config,
    new_config,
    print_config,
    save_config,
    validate_config,
)
from .courses import add_course, delete_course, modify_course, view_course
from .faculty import add_faculty, delete_faculty, modify_faculty, view_faculty
from .labs import add_lab, delete_lab, modify_lab, view_lab
from .meetings import add_meeting, delete_meeting, modify_meeting
from .patterns import add_pattern, delete_pattern, modify_pattern
from .rooms import add_room, delete_room, modify_room, view_room
from .schedules import (
    clear_schedules,
    export_schedule,
    generate_schedule,
    schedule_summary,
    view_schedule,
)
from .settings import (
    disable_optimizer_flag,
    enable_optimizer_flag,
    reset_generation_limit,
    set_generation_limit,
)
from .timeslots import (
    add_timeslot,
    delete_timeslot,
    modify_timeslot,
    modify_timing_options,
)

__all__ = [
    "add_course",
    "add_faculty",
    "add_lab",
    "add_meeting",
    "add_pattern",
    "add_room",
    "add_timeslot",
    "clear_schedules",
    "delete_course",
    "delete_faculty",
    "delete_lab",
    "delete_meeting",
    "delete_pattern",
    "delete_room",
    "delete_timeslot",
    "disable_optimizer_flag",
    "enable_optimizer_flag",
    "export_schedule",
    "generate_schedule",
    "load_config",
    "modify_course",
    "modify_faculty",
    "modify_lab",
    "modify_meeting",
    "modify_pattern",
    "modify_room",
    "modify_timeslot",
    "modify_timing_options",
    "new_config",
    "print_config",
    "reset_generation_limit",
    "save_config",
    "schedule_summary",
    "set_generation_limit",
    "validate_config",
    "view_course",
    "view_faculty",
    "view_lab",
    "view_room",
    "view_schedule",
]
