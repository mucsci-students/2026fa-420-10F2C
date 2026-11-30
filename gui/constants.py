"""
Small constants shared by GUI forms, controllers, and views.

Kept free of Django and scheduler imports so any layer can use them.
"""

# Weekday codes are the scheduler library's own ("MON".."FRI"); the dict keeps
# them in display order (Python dicts preserve insertion order).
DAY_NAMES = {
    "MON": "Monday",
    "TUE": "Tuesday",
    "WED": "Wednesday",
    "THU": "Thursday",
    "FRI": "Friday",
}

# Schedule Viewer filter (Sections 16.1-16.2): ?view=courses (default), rooms, or faculty.
VIEW_COURSES = "courses"
VIEW_ROOMS = "rooms"
VIEW_FACULTY = "faculty"

# Filter option values mapped to their menu labels, in display order.
VIEW_OPTIONS = {VIEW_COURSES: "Courses", VIEW_ROOMS: "Rooms", VIEW_FACULTY: "Faculty"}

# Schedule Viewer clock: ?time=24h (default) or 12h (AM/PM). The choice is kept in the session.
TIME_FORMAT_24 = "24h"
TIME_FORMAT_12 = "12h"
TIME_FORMAT_OPTIONS = {TIME_FORMAT_24: "24-hour", TIME_FORMAT_12: "12-hour (AM/PM)"}

# How a PDF export lays out each room, lab or faculty member (gui/schedule_pdf.py).
PDF_LAYOUT_TABLE = "table"
PDF_LAYOUT_CALENDAR = "calendar"
# Listed in this order in the viewer; the weekly calendar is the default there.
PDF_LAYOUT_OPTIONS = {
    PDF_LAYOUT_CALENDAR: "Weekly calendar (Monday to Friday)",
    PDF_LAYOUT_TABLE: "Table (one row per class)",
}

# The file name box beside every Save JSON button (Configuration Editor and AI chat):
# what the browser may accept and how long a name may be. The controller makes the name safe anyway.
FILENAME_PATTERN = r"[A-Za-z0-9._ \-]+"
MAX_FILENAME_LENGTH = 100

# Plain-language descriptions of the scheduler library's optimizer flags
# (user story 53: hovering over or focusing an option such as "pack_rooms"
# shows what it does). Worded from the library's own OptimizerFlags
# docstrings in scheduler/config.py. Shown as a tooltip and as a short line
# under each checkbox in Global Settings and the Schedule Generator.
OPTIMIZER_FLAG_HELP = {
    "faculty_course": "Try to give each faculty member the courses they prefer, using their course preferences.",
    "faculty_room": "Try to put each faculty member in the rooms they prefer, using their room preferences.",
    "faculty_lab": "Try to put each faculty member in the labs they prefer, using their lab preferences.",
    "same_room": "Try to keep courses taught by the same faculty member in the same room.",
    "same_lab": "Try to keep lab courses taught by the same faculty member in the same lab.",
    "pack_rooms": "Try to use rooms back to back: when meetings are next to each other in time, prefer putting different courses in the same room.",
    "pack_labs": "Try to use labs back to back: prefer putting different courses in the same lab at neighboring lab times.",
}

OPTIMIZER_FLAGS_INTRO = (
    "Optimizer flags are preferences, not hard rules: a schedule is still valid without them. "
    "Each one you turn on can make generation take longer. Hover over or focus a flag to see what it does."
)
