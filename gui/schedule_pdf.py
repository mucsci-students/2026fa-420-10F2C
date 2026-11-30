"""Print-friendly PDF of a schedule export (Sprint 4 Section 5.3).

View layer (Section 20), presentation only. What an export contains -- its
sections, rows and their order -- is decided by the model in
app/schedule_export.py. This module only puts a ``ScheduleExport`` on paper,
and it returns the PDF as bytes: it writes no files and handles no requests.

``ScheduleDocument`` is the Template Method pattern. ``build()`` fixes the
steps every schedule PDF follows:

    1. a title block naming the schedule and what the export covers
    2. for each section, a table whose first two rows -- the section heading
       and the column headings -- repeat on every page the section runs onto
    3. or, when there is nothing to export, a line saying so
    4. a header and page number on every page

The two concrete documents supply only what differs between a room/lab export
and a faculty export: the document's name, how a section is headed, which
columns its table has, and the one fact a calendar block shows besides the
course and time.

There are two layouts. The table layout (RoomLabDocument, FacultyDocument) is
the complete one: every fact, wrapped in full. The weekly calendar layout
(CalendarDocument and its two subclasses) overrides one step, section_block,
to draw each section as a Monday-to-Friday grid on its own landscape page,
with overlapping classes side by side the way the Schedule Viewer places them
(gui/calendar_layout.assign_lanes). build() and the other steps are unchanged.

Page: US Letter, 0.75 inch margins; portrait for tables, landscape for
calendars. Black text on white with gray rules and light gray bands, so it
reads the same in grayscale. Long names wrap inside their cell instead of
being cut off; in a calendar block too small for its text the text shrinks,
and as a last resort is shortened with an ellipsis (the table layout always
has the full text).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    CondPageBreak,
    Flowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.schedule_export import (
    BY_FACULTY,
    BY_ROOM_OR_LAB,
    NO_MEETING_TIMES_LABEL,
    ExportRow,
    ExportSection,
    ScheduleExport,
)
from app.schedule_io import DAY_NAMES, DAYS
from app.schedule_view import ROOM, MeetingBlock
from gui.calendar_layout import (
    assign_lanes,
    axis_bounds,
    clock_minutes,
    hour_label,
    range_text,
)
from gui.constants import (
    PDF_LAYOUT_CALENDAR,
    PDF_LAYOUT_TABLE,
    TIME_FORMAT_24,
)

PAPER_NAME = "US Letter"
PAGE_SIZE = letter
MARGIN = 0.75 * inch
CONTENT_WIDTH = PAGE_SIZE[0] - 2 * MARGIN

DAY_ABBREVIATIONS = {
    "MON": "Mon",
    "TUE": "Tue",
    "WED": "Wed",
    "THU": "Thu",
    "FRI": "Fri",
}

# Grayscale only: nothing on the page depends on color.
RULE = colors.Color(0.55, 0.55, 0.55)
SECTION_BAND = colors.Color(0.82, 0.82, 0.82)
COLUMN_BAND = colors.Color(0.93, 0.93, 0.93)

_TITLE = ParagraphStyle(
    "title", fontName="Helvetica-Bold", fontSize=16, leading=20, alignment=TA_LEFT
)
_SUBTITLE = ParagraphStyle("subtitle", fontName="Helvetica", fontSize=11, leading=14)
_SECTION = ParagraphStyle("section", fontName="Helvetica-Bold", fontSize=12, leading=15)
_COLUMN = ParagraphStyle("column", fontName="Helvetica-Bold", fontSize=9, leading=11)
_CELL = ParagraphStyle("cell", fontName="Helvetica", fontSize=10, leading=12.5)
_NOTE = ParagraphStyle("note", fontName="Helvetica-Oblique", fontSize=11, leading=14)
_SMALL_NOTE = ParagraphStyle("small", fontName="Helvetica", fontSize=8.5, leading=10.5)

HEADER_FONT = ("Helvetica", 8)

# A section is not started in the last bit of a page: without room for its two
# heading rows and a couple of meetings it begins on the next page instead.
MIN_SECTION_START = 1.3 * inch


@dataclass(frozen=True)
class Column:
    """One column of a section's table."""

    heading: str
    share: float  # of the content width; a table's shares add up to 1
    text: Callable[[ExportRow], str]


def text_paragraph(text: str, style: ParagraphStyle) -> Paragraph:
    """Plain text as a wrapping paragraph. Names are escaped, so an ampersand or
    an angle bracket in a course or faculty name prints as itself."""
    return Paragraph(escape(text), style)


def fit(text: str, width: float) -> str:
    """The running header is one line, so text too long for its half of the
    line is cut with an ellipsis there. The title block and the section
    headings always carry the full text."""
    if stringWidth(text, *HEADER_FONT) <= width:
        return text
    while text and stringWidth(text + "\u2026", *HEADER_FONT) > width:
        text = text[:-1]
    return text.rstrip() + "\u2026"


def days_text(row: ExportRow) -> str:
    """ "Mon, Wed, Fri", or "No meeting times" for a section that never meets."""
    if not row.has_meeting_times:
        return NO_MEETING_TIMES_LABEL
    return ", ".join(DAY_ABBREVIATIONS.get(day, day) for day in row.days)


def location_text(row: ExportRow) -> str:
    """ "Roddy 147 (lab)", or "No room assigned" -- never an invented room."""
    if row.resource is None:
        return row.location_label
    return f"{row.location_label} ({row.location_kind})"


class ScheduleDocument(ABC):
    """A schedule export as a PDF. Subclasses say how their orientation is
    named, headed and laid out in columns; ``build()`` does the rest."""

    #: The export's name on the page: "By room or lab".
    name: str
    #: The paper: US Letter, portrait for tables (calendars turn it landscape).
    page_size: tuple[float, float] = PAGE_SIZE

    def __init__(
        self,
        export: ScheduleExport,
        schedule_label: str,
        time_format: str = TIME_FORMAT_24,
    ) -> None:
        self.export = export
        self.schedule_label = schedule_label  # e.g. "Schedule 2 of 5"
        self.time_format = time_format

    # ------------------------------------------------------------------ #
    #  The steps that differ between orientations
    # ------------------------------------------------------------------ #
    @abstractmethod
    def section_heading(self, section: ExportSection) -> str:
        """The heading of one section: "Lab: Roddy 147", "Faculty: Hogg"."""

    @abstractmethod
    def columns(self) -> Sequence[Column]:
        """The columns of a section's table, left to right."""

    @abstractmethod
    def block_detail(self, row: ExportRow) -> str:
        """The fact a calendar block shows besides the course and the time:
        the faculty member in a room's calendar, the room or lab in a
        faculty member's."""

    # ------------------------------------------------------------------ #
    #  The template method
    # ------------------------------------------------------------------ #
    def build(self) -> bytes:
        """The whole document as PDF bytes."""
        story: list[Flowable] = [*self.title_block()]
        if self.export.is_empty:
            story.extend(self.empty_block())
        for section in self.export.sections:
            story.extend(self.section_block(section))

        buffer = BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=self.page_size,
            leftMargin=MARGIN,
            rightMargin=MARGIN,
            topMargin=MARGIN + 0.3 * inch,  # room for the running header
            bottomMargin=MARGIN,
            title=self.title,
            author="Course Scheduler",
            subject=self.subtitle,
            invariant=1,  # the same export always gives the same bytes
        )
        document.build(
            story, onFirstPage=self.page_furniture, onLaterPages=self.page_furniture
        )
        return buffer.getvalue()

    # ------------------------------------------------------------------ #
    #  The steps every schedule PDF shares
    # ------------------------------------------------------------------ #
    @property
    def content_width(self) -> float:
        return self.page_size[0] - 2 * MARGIN

    @property
    def title(self) -> str:
        """Identifies the exported schedule and its grouping."""
        return f"{self.schedule_label} — {self.name}"

    @property
    def subtitle(self) -> str:
        """Which groups the export covers: "All rooms and labs", "Hogg (faculty)"."""
        return self.export.scope

    def title_block(self) -> list[Flowable]:
        return [
            text_paragraph(self.title, _TITLE),
            text_paragraph(self.subtitle, _SUBTITLE),
            Spacer(1, 0.2 * inch),
        ]

    def empty_block(self) -> list[Flowable]:
        return [text_paragraph(self.export.empty_label, _NOTE)]

    def section_block(self, section: ExportSection) -> list[Flowable]:
        """One section: a table headed by the section heading and the column
        headings, both repeated on every page the table continues onto."""
        columns = self.columns()
        heading = text_paragraph(self.section_heading(section), _SECTION)
        rows: list[list[Paragraph | str]] = [
            [heading, *[""] * (len(columns) - 1)],
            [text_paragraph(column.heading, _COLUMN) for column in columns],
        ]
        rows.extend(
            [text_paragraph(column.text(row), _CELL) for column in columns]
            for row in section.rows
        )
        table = Table(
            rows,
            colWidths=[column.share * self.content_width for column in columns],
            repeatRows=2,
        )
        table.setStyle(
            TableStyle(
                [
                    ("SPAN", (0, 0), (-1, 0)),
                    ("BACKGROUND", (0, 0), (-1, 0), SECTION_BAND),
                    ("BACKGROUND", (0, 1), (-1, 1), COLUMN_BAND),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
                    ("BOX", (0, 0), (-1, -1), 0.75, RULE),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        return [CondPageBreak(MIN_SECTION_START), table, Spacer(1, 0.25 * inch)]

    def page_furniture(self, canvas: Canvas, document: SimpleDocTemplate) -> None:
        """The running header and the page number, drawn on every page."""
        canvas.saveState()
        width, height = self.page_size
        top = height - MARGIN
        canvas.setFont(*HEADER_FONT)
        canvas.drawString(MARGIN, top + 4, fit(self.title, self.content_width * 0.48))
        canvas.drawRightString(
            width - MARGIN, top + 4, fit(self.subtitle, self.content_width * 0.48)
        )
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, top, width - MARGIN, top)
        canvas.drawCentredString(
            width / 2, MARGIN - 0.3 * inch, f"Page {canvas.getPageNumber()}"
        )
        canvas.restoreState()

    # ------------------------------------------------------------------ #
    #  Column text the two orientations share
    # ------------------------------------------------------------------ #
    def time_text(self, row: ExportRow) -> str:
        """Start and end in the chosen clock format; nothing when it never meets."""
        if not row.has_meeting_times:
            return ""
        return range_text(row.start, row.end, self.time_format)

    def shared_columns(self) -> tuple[Column, Column]:
        return (
            Column("Course", 0.17, lambda row: row.course_name),
            Column("Section", 0.10, lambda row: row.section),
        )

    def time_columns(self) -> tuple[Column, Column]:
        return (
            Column("Days", 0.21, days_text),
            Column("Time", 0.22, self.time_text),
        )


class RoomLabDocument(ScheduleDocument):
    """By room or lab: each section is one room or one lab, and its table says
    who teaches there (Section 5.1)."""

    name = "By room or lab"

    def section_heading(self, section: ExportSection) -> str:
        if section.is_unassigned:
            return section.title
        return f"{section.kind.capitalize()}: {section.title}"

    def columns(self) -> Sequence[Column]:
        return (
            *self.shared_columns(),
            Column("Faculty", 0.30, lambda row: row.faculty_label),
            *self.time_columns(),
        )

    def block_detail(self, row: ExportRow) -> str:
        return row.faculty_label


class FacultyDocument(ScheduleDocument):
    """By faculty: each section is one faculty member, and its table says where
    each meeting is, or that it has no room (Section 5.2)."""

    name = "By faculty"

    def section_heading(self, section: ExportSection) -> str:
        if section.is_unassigned:
            return section.title
        return f"Faculty: {section.title}"

    def columns(self) -> Sequence[Column]:
        return (
            *self.shared_columns(),
            Column("Room or lab", 0.30, location_text),
            *self.time_columns(),
        )

    def block_detail(self, row: ExportRow) -> str:
        return location_text(row)


# ---------------------------------------------------------------------- #
#  Weekly calendar layout
# ---------------------------------------------------------------------- #
BLOCK_FILL = colors.Color(0.9, 0.9, 0.9)
GRID_LINE = colors.Color(0.8, 0.8, 0.8)
AXIS_WIDTH = 0.6 * inch
DAY_HEADER_HEIGHT = 16
BLOCK_PADDING = 2.5
BLOCK_FONT_SIZES = (8, 7.5, 7, 6.5, 6, 5.5)  # tried largest first


@dataclass(frozen=True)
class PlacedBlock:
    """One meeting on the week grid."""

    day: int  # 0 = Monday
    start: int  # minutes after midnight
    end: int
    lane: int
    lane_count: int
    lines: tuple[str, ...]  # course, time, detail


def block_text(lines: Sequence[str], width: float, height: float):
    """(font size, wrapped lines) for a block's text: the largest size at which
    every line fits; otherwise the smallest size, cut to the lines that fit with
    the last one ending in an ellipsis."""
    for size in BLOCK_FONT_SIZES:
        wrapped = _wrap(lines, size, width)
        if len(wrapped) * size * 1.15 <= height:
            return size, wrapped
    size = BLOCK_FONT_SIZES[-1]
    wrapped = _wrap(lines, size, width)
    room = max(1, int(height // (size * 1.15)))
    if len(wrapped) > room:
        wrapped = wrapped[:room]
        last_font, last = wrapped[-1]
        wrapped[-1] = (last_font, fit_font(last, width, last_font, size))
    return size, wrapped


def _wrap(lines: Sequence[str], size: float, width: float) -> list[tuple[str, str]]:
    """Each line wrapped to the width, the first (the course) in bold. A piece
    with no space to wrap at ("09:00–10:15" in a narrow lane) is broken
    between characters, so no text ever runs past the block's edge."""
    out = []
    for index, line in enumerate(lines):
        font = "Helvetica-Bold" if index == 0 else "Helvetica"
        for part in simpleSplit(line, font, size, width) or [""]:
            out.extend((font, piece) for piece in _hard_break(part, font, size, width))
    return out


_BREAK_AFTER = "–-/"  # a piece too wide is broken after one of these first


def _hard_break(text: str, font: str, size: float, width: float) -> list[str]:
    """``text`` cut into pieces no wider than ``width``: after a dash or slash
    where one fits ("09:00–" then "10:15"), otherwise between characters."""
    pieces = []
    while text and stringWidth(text, font, size) > width:
        fits = 1
        while fits < len(text) and stringWidth(text[: fits + 1], font, size) <= width:
            fits += 1
        cut = max((text.rfind(mark, 0, fits) for mark in _BREAK_AFTER), default=-1)
        cut = cut + 1 if cut > 0 else fits
        pieces.append(text[:cut])
        text = text[cut:]
    return [*pieces, text]


def fit_font(text: str, width: float, font: str, size: float) -> str:
    """``text`` shortened with an ellipsis until it fits ``width``."""
    if stringWidth(text + "\u2026", font, size) <= width:
        return text + "\u2026"
    while text and stringWidth(text + "\u2026", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "\u2026"


class WeekGrid(Flowable):
    """A Monday-to-Friday grid filling the rest of the page: day names along
    the top, hours down the left, one gray block per meeting."""

    def __init__(
        self,
        blocks: Sequence[PlacedBlock],
        axis: tuple[int, int],
        time_format: str,
    ) -> None:
        super().__init__()
        self.blocks = list(blocks)
        self.axis = axis
        self.time_format = time_format
        self.width = 0.0
        self.height = 0.0

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        """Fill whatever room the page has left (same parameter names as Flowable.wrap)."""
        self.width, self.height = availWidth, availHeight
        return availWidth, availHeight

    def draw(self) -> None:
        canvas = self.canv
        first, last = self.axis
        span = last - first
        grid_top = self.height - DAY_HEADER_HEIGHT
        day_width = (self.width - AXIS_WIDTH) / len(DAYS)

        def y(minutes: int) -> float:
            return grid_top - (minutes - first) / span * grid_top

        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 9)
        for index, day in enumerate(DAYS):
            canvas.drawCentredString(
                AXIS_WIDTH + day_width * (index + 0.5), grid_top + 5, DAY_NAMES[day]
            )

        canvas.setFont("Helvetica", 7)
        canvas.setStrokeColor(GRID_LINE)
        canvas.setLineWidth(0.5)
        for minutes in range(first, last + 1, 60):
            line_y = y(minutes)
            canvas.line(AXIS_WIDTH, line_y, self.width, line_y)
            canvas.drawRightString(
                AXIS_WIDTH - 4,
                line_y - 2.5,
                hour_label(minutes // 60, self.time_format),
            )
        canvas.setStrokeColor(RULE)
        for index in range(len(DAYS) + 1):
            x = AXIS_WIDTH + day_width * index
            canvas.line(x, 0, x, grid_top)
        canvas.line(AXIS_WIDTH, grid_top, self.width, grid_top)
        canvas.line(AXIS_WIDTH, 0, self.width, 0)

        for block in self.blocks:
            lane_width = day_width / block.lane_count
            left = AXIS_WIDTH + day_width * block.day + lane_width * block.lane + 1
            top, bottom = y(block.start), y(block.end)
            width, height = lane_width - 2, top - bottom
            canvas.setFillColor(BLOCK_FILL)
            canvas.setStrokeColor(RULE)
            canvas.rect(left, bottom, width, height, fill=1, stroke=1)
            size, lines = block_text(
                block.lines, width - 2 * BLOCK_PADDING, height - 2 * BLOCK_PADDING
            )
            canvas.setFillColor(colors.black)
            text_y = top - BLOCK_PADDING - size
            for font, line in lines:
                canvas.setFont(font, size)
                canvas.drawString(left + BLOCK_PADDING, text_y, line)
                text_y -= size * 1.15
        canvas.restoreState()


class CalendarDocument(ScheduleDocument):
    """The weekly calendar layout: each section on its own landscape page as a
    Monday-to-Friday grid. Overrides section_block only; build() is the same."""

    page_size = landscape(PAGE_SIZE)
    layout_name = "weekly calendar"

    @property
    def title(self) -> str:
        return f"{super().title}, {self.layout_name}"

    @property
    def axis(self) -> tuple[int, int]:
        """The hours every page shows: the whole export's earliest start to its
        latest end, so pages can be compared side by side."""
        minutes = [
            clock_minutes(value)
            for section in self.export.sections
            for row in section.rows
            if row.has_meeting_times
            for value in (row.start, row.end)
        ]
        return axis_bounds(minutes)

    def section_block(self, section: ExportSection) -> list[Flowable]:
        heading = Table(
            [[text_paragraph(self.section_heading(section), _SECTION)]],
            colWidths=[self.content_width],
        )
        heading.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), SECTION_BAND),
                    ("BOX", (0, 0), (-1, -1), 0.75, RULE),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story: list[Flowable] = []
        if section is not self.export.sections[0]:
            story.append(PageBreak())
        story += [heading, Spacer(1, 0.08 * inch)]
        never_meets = [row for row in section.rows if not row.has_meeting_times]
        if never_meets:
            listed = "; ".join(
                f"{row.course_name} {row.section}".strip()
                + f" ({self.block_detail(row)})"
                for row in never_meets
            )
            story += [
                text_paragraph(f"{NO_MEETING_TIMES_LABEL}: {listed}", _SMALL_NOTE),
                Spacer(1, 0.06 * inch),
            ]
        story.append(WeekGrid(self.placed_blocks(section), self.axis, self.time_format))
        return story

    def placed_blocks(self, section: ExportSection) -> list[PlacedBlock]:
        """Every meeting of the section on its day, with overlapping meetings
        given lanes the way the Schedule Viewer gives them."""
        by_day: dict[str, list[tuple[MeetingBlock, ExportRow]]] = {
            day: [] for day in DAYS
        }
        for row in section.rows:
            for day in row.days:
                by_day[day].append((self._as_block(row, day), row))
        placed = []
        for index, day in enumerate(DAYS):
            meetings = sorted(
                by_day[day],
                key=lambda pair: (pair[0].start, pair[0].end, pair[0].course),
            )
            lanes = assign_lanes([block for block, _ in meetings])
            for (block, row), lane in zip(meetings, lanes, strict=True):
                placed.append(
                    PlacedBlock(
                        day=index,
                        start=clock_minutes(block.start),
                        end=clock_minutes(block.end),
                        lane=lane.lane,
                        lane_count=lane.lane_count,
                        lines=(
                            f"{row.course_name} {row.section}".strip(),
                            self.time_text(row),
                            self.block_detail(row),
                        ),
                    )
                )
        return placed

    @staticmethod
    def _as_block(row: ExportRow, day: str) -> MeetingBlock:
        resource = row.resource
        return MeetingBlock(
            course=row.course,
            course_name=row.course_name,
            section=row.section,
            faculty=row.faculty,
            resource_kind=resource.kind if resource else ROOM,
            resource_name=resource.name if resource else None,
            day=day,
            start=row.start,
            end=row.end,
            duration=row.duration,
        )


class RoomLabCalendarDocument(CalendarDocument, RoomLabDocument):
    """By room or lab, as a weekly calendar per room and per lab."""

    name = RoomLabDocument.name


class FacultyCalendarDocument(CalendarDocument, FacultyDocument):
    """By faculty, as a weekly calendar per faculty member."""

    name = FacultyDocument.name


DOCUMENTS: dict[str, type[ScheduleDocument]] = {
    BY_ROOM_OR_LAB: RoomLabDocument,
    BY_FACULTY: FacultyDocument,
}

CALENDAR_DOCUMENTS: dict[str, type[ScheduleDocument]] = {
    BY_ROOM_OR_LAB: RoomLabCalendarDocument,
    BY_FACULTY: FacultyCalendarDocument,
}

LAYOUTS = {PDF_LAYOUT_TABLE: DOCUMENTS, PDF_LAYOUT_CALENDAR: CALENDAR_DOCUMENTS}


def render_pdf(
    export: ScheduleExport,
    schedule_label: str,
    time_format: str = TIME_FORMAT_24,
    layout: str = PDF_LAYOUT_TABLE,
) -> bytes:
    """A schedule export as PDF bytes.

    ``schedule_label`` names the schedule on every page ("Schedule 2 of 5").
    ``time_format`` is the viewer's clock choice; times are written the same
    way throughout the document. ``layout`` is PDF_LAYOUT_TABLE (one table per
    room, lab or faculty member) or PDF_LAYOUT_CALENDAR (one weekly calendar
    page each); anything else is a ValueError.
    """
    if layout not in LAYOUTS:
        raise ValueError(f"Unknown PDF layout {layout!r}.")
    document = LAYOUTS[layout][export.orientation]
    return document(export, schedule_label, time_format).build()
