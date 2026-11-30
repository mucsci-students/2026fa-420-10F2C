"""
View layer (Section 20: View = "GUI pages, forms, tables, components,
dialogs, navigation, and user-facing messages"). Views stay thin: parse the
request, call a controller, render a template with what the controller
returns. Scheduler-domain logic and validation stay out of this file --
see gui/controllers/ and app/.

This module has the welcome page, the Configuration Editor home and its
lifecycle actions, the Schedule Generator form, the Schedule Viewer page with
its import/export/clear actions, and the small helpers the other view modules
share (form errors, flash warnings, file downloads). Each configuration area
has its own gui/views_<area>.py.

The Schedule Viewer's data is not built here: what a schedule contains and how
it is grouped comes from app/schedule_view.py, and where each block sits on the
weekly calendar from gui/calendar_layout.py. What stays here for the viewer is
reading the address (?schedule=, ?view=, ?resource=, ?time=) and building the
links that keep those choices.
"""

import re
from dataclasses import replace
from functools import partial
from urllib.parse import quote, urlencode

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from app import schedule_ops
from app.schedule_view import GROUPINGS, NO_FACULTY_LABEL, NO_LOCATION_LABEL
from gui.calendar_layout import as_resources, range_text, schedule_grid
from gui.constants import (
    DAY_NAMES,
    TIME_FORMAT_24,
    TIME_FORMAT_OPTIONS,
    VIEW_COURSES,
    VIEW_FACULTY,
    VIEW_OPTIONS,
    VIEW_ROOMS,
)
from gui.controllers import (
    config_controller,
    pdf_export,
    schedule_controller,
)
from gui.controllers import locks as lock_controller
from gui.controllers import (
    settings as settings_controller,
)
from gui.controllers.errors import ControllerError
from gui.forms import (
    ConfigLoadForm,
    ConfigNewForm,
    ConfigSaveForm,
    GenerationOverrideForm,
    SavedConfigSelectionForm,
    ScheduleExportForm,
    ScheduleImportForm,
    SchedulePdfExportForm,
)
from gui.schedule_pdf import render_pdf

TIME_FORMAT_KEY = "viewer_time_format"  # where the session remembers the clock choice


def index(request):
    """Welcome screen -- links to the three required modes (Section 1)."""
    return render(request, "gui/index.html", {"active": "home"})


# ---------------------------------------------------------------------- #
#  Configuration Editor home + lifecycle (Sections 8-10): New / Load / Save /
#  Validate. Same shape as every action: POST only, call the controller, then
#  redirect with a flash message (success) or re-render with the errors shown
#  (failure) -- the current configuration is never touched by a failure.
# ---------------------------------------------------------------------- #
# One row per configuration area on the editor home page: (count key from
# config_controller.describe_configuration, label, URL name).
_CONFIG_AREAS = (
    ("time_blocks", "Time Slots", "gui:timeslots"),
    ("rooms", "Rooms", "gui:rooms"),
    ("labs", "Labs", "gui:labs"),
    ("courses", "Courses", "gui:courses"),
    ("faculty", "Faculty", "gui:faculty"),
    ("patterns", "Class Patterns", "gui:patterns"),
    ("meetings", "Meetings", "gui:meetings"),
    ("settings", "Global Settings", "gui:settings"),
)


def _config_areas(counts):
    return [
        {"label": label, "count": counts.get(key), "url": reverse(url_name)}
        for key, label, url_name in _CONFIG_AREAS
    ]


def _render_config_editor(
    request, new_form=None, load_form=None, report=None, save_form=None
):
    state = config_controller.describe_configuration(request)
    note = state["discard_note"]
    if new_form is None:
        new_form = ConfigNewForm(discard_note=note)
    if load_form is None:
        load_form = ConfigLoadForm(discard_note=note)
    if save_form is None:
        save_form = ConfigSaveForm(save_name=state["save_name"])
    context = {
        "active": "config",
        **state,
        "areas": _config_areas(state["counts"]),
        "new_form": new_form,
        "load_form": load_form,
        "save_form": save_form,
        "report": report,
    }
    return render(request, "gui/config_editor.html", context)


def _discard_note(request):
    return config_controller.describe_configuration(request)["discard_note"]


def config_editor(request):
    """Configuration Editor home: current status, New / Load / Save /
    Validate, and the list of configuration areas (Sections 6-12)."""
    return _render_config_editor(request)


def config_new(request):
    if request.method != "POST":
        return redirect("gui:config_editor")
    form = ConfigNewForm(request.POST, discard_note=_discard_note(request))
    if form.is_valid():
        try:
            config_controller.new_configuration(request)
        except ControllerError as error:
            _attach_errors(form, error)
        else:
            messages.success(request, config_controller.STARTED_NEW)
            return redirect("gui:config_editor")
    return _render_config_editor(request, new_form=form)


def config_load(request):
    if request.method != "POST":
        return redirect("gui:config_editor")
    form = ConfigLoadForm(
        request.POST, request.FILES, discard_note=_discard_note(request)
    )
    if form.is_valid():
        uploaded = form.cleaned_data["config_file"]
        try:
            name = config_controller.load_configuration(request, uploaded)
        except ControllerError as error:
            _attach_errors(form, error)
        else:
            messages.success(request, f"Loaded and validated {name}.")
            return redirect("gui:config_editor")
    return _render_config_editor(request, load_form=form)


def config_save(request):
    """Validate, then send the configuration as a file download (Section 9).

    An optional `filename` (the Editor's and the AI chat's file name box)
    names the download; blank keeps the configuration's own name."""
    if request.method != "POST":
        return redirect("gui:config_editor")
    try:
        filename, content = config_controller.save_configuration(
            request, request.POST.get("filename")
        )
    except ControllerError as error:
        report = {
            "heading": "The configuration was not saved.",
            "items": [item.message for item in error.errors],
        }
        return _render_config_editor(
            request,
            report=report,
            save_form=ConfigSaveForm(request.POST, save_name=""),
        )
    return download_response(
        filename, content, "application/json; charset=utf-8", download_token(request)
    )


def config_validate(request):
    """Re-check the whole configuration and report the result (Section 10)."""
    if request.method != "POST":
        return redirect("gui:config_editor")
    try:
        problems = config_controller.validate_configuration(request)
    except ControllerError as error:
        messages.error(request, error.message)
        return redirect("gui:config_editor")
    if not problems:
        messages.success(
            request,
            "Configuration is valid. Every rule was checked and none are broken.",
        )
        return redirect("gui:config_editor")
    return _render_config_editor(
        request,
        report={"heading": "The configuration has problems.", "items": problems},
    )


def _render_schedule_generator(request, form=None, result=None, config_form=None):
    data = settings_controller.describe_settings(request)
    config_choices = config_controller.saved_config_choices(request)
    context = {
        "active": "generator",
        "data": data,
        "generating": schedule_controller.is_generating(request),
        "job_active": schedule_controller.generation_job_active(request),
        "result": result,
        "config_choices": config_choices,
    }
    # The sections locked in the Schedule Viewer, which this run will keep.
    time_format = _current_time_format(request)
    lock_rows = [
        _lock_row(assignment, lock_controller.LOCKED, time_format)
        for assignment in lock_controller.locked_assignments(request)
    ]
    context["locked_total"] = len(lock_rows)
    context["lock_rows"] = lock_rows
    context["lock_next"] = request.get_full_path()
    if config_form is None:
        config_form = (
            SavedConfigSelectionForm(
                config_choices=config_choices,
                initial={
                    "config_name": getattr(
                        config_controller.get_session(request), "config_name", ""
                    )
                },
            )
            if config_choices
            else None
        )
    context["config_form"] = config_form
    if data["has_config"]:
        if form is None:
            form = GenerationOverrideForm(
                flag_choices=data["flag_choices"],
                initial={"optimizer_flags": data["enabled_flags"]},
            )
        context["form"] = form
    return render(request, "gui/schedule_generator.html", context)


def schedule_select_config(request):
    if request.method != "POST":
        return redirect("gui:schedule_generator")
    form = SavedConfigSelectionForm(
        request.POST,
        config_choices=config_controller.saved_config_choices(request),
    )
    if form.is_valid():
        try:
            name = config_controller.select_saved_configuration(
                request, form.cleaned_data["config_name"]
            )
        except ControllerError as error:
            _attach_errors(form, error)
        else:
            messages.success(request, f"Selected {name} for schedule generation.")
            return redirect("gui:schedule_generator")
    return _render_schedule_generator(request, config_form=form)


def schedule_generator(request):
    """Generate schedules using saved settings or one-run overrides."""
    if request.method != "POST":
        return _render_schedule_generator(request)

    data = settings_controller.describe_settings(request)
    form = GenerationOverrideForm(
        request.POST, flag_choices=data.get("flag_choices", ())
    )
    if not form.is_valid():
        return _render_schedule_generator(request, form=form)

    try:
        result = schedule_controller.generate(
            request,
            limit_override=form.cleaned_data["limit"],
            optimizer_overrides=form.cleaned_data["optimizer_flags"],
        )
    except ControllerError as error:
        _attach_errors(form, error)
        return _render_schedule_generator(request, form=form)

    if result.outcome == schedule_ops.GenerationOutcome.SUCCESS:
        messages.success(request, result.message)
        return redirect("gui:schedule_viewer")
    if result.outcome == schedule_ops.GenerationOutcome.NO_FEASIBLE_SCHEDULE:
        messages.warning(
            request,
            "No feasible schedule was found. Check the configuration and try again.",
        )
    elif result.outcome == schedule_ops.GenerationOutcome.LOCK_CONFLICT:
        messages.error(request, result.message)
    elif result.outcome == schedule_ops.GenerationOutcome.INVALID_CONFIG:
        messages.error(request, f"The configuration is invalid: {result.message}")
    else:
        messages.error(
            request, f"Schedule generation failed unexpectedly: {result.message}"
        )
    return _render_schedule_generator(request, form=form, result=result)


def schedule_viewer(request, import_form=None):
    """Schedule Viewer mode (Sections 15-18). Loading schedules from JSON,
    exporting one as JSON, and the grid filter views work; see
    gui/controllers/schedule_controller.py for the schedule data.

    ?schedule=N (1-based) selects the current schedule; anything missing or
    out of range falls back to schedule 1. ?view=rooms labels the grid by
    room and ?view=faculty by faculty member (see _current_view_mode).
    """
    count = schedule_controller.schedule_count(request)
    current = _current_schedule_number(request, count)
    view_mode = _current_view_mode(request)
    grouping = GROUPINGS[view_mode]
    assignments = (
        schedule_controller.get_schedule(request, current - 1) if count else []
    )
    resource_options = grouping.options(assignments)
    resources = _current_resources(request, resource_options)
    time_format = _current_time_format(request)
    grid = (
        schedule_grid(assignments, view_mode, resources, time_format) if count else None
    )
    if import_form is None:
        import_form = ScheduleImportForm(schedule_count=count)
    export_form = ScheduleExportForm(
        schedule_count=count, initial={"schedule": current}
    )
    # The PDF list starts on the orientation that matches the view.
    pdf_form = (
        SchedulePdfExportForm(
            choices=pdf_export.export_choices(request, current - 1),
            initial={"what": VIEW_FACULTY if view_mode == VIEW_FACULTY else VIEW_ROOMS},
        )
        if count
        else None
    )
    pager = _schedule_pager_context(current, count, view_mode, resources)
    # Locked sections: the banner, the padlocks on the blocks and the "Keep sections you like" card.
    lock_context = {
        "locked_total": lock_controller.lock_count(request),
        # Come back to this schedule and view, keeping only picked items that exist.
        "lock_next": f"{request.path}?schedule={current}{_view_query(view_mode, resources)}",
        # A run is already going (started here, from the generator, or in another tab).
        "job_active": schedule_controller.generation_job_active(request),
        # Where a finished "Generate again" comes back to: schedule 1 of the new set, same view.
        "regen_return": f"{request.path}?schedule=1{_view_query(view_mode, resources)}",
    }
    # "Generate again" starts from the saved limit and flags; its box can change the limit for one run.
    saved = settings_controller.describe_settings(request)
    if saved.get("has_config"):
        lock_context["regen_limit"] = saved["limit"]
        lock_context["regen_flags"] = saved["enabled_flags"]
    if grid is not None:
        grid, viewer_locks = _lock_viewer_context(
            request, current, assignments, grid, resources, time_format
        )
        lock_context.update(viewer_locks)
    return render(
        request,
        "gui/schedule_viewer.html",
        {
            "active": "viewer",
            "schedule_count": count,
            "current_schedule": current,
            "schedule_grid": grid,
            "view_mode": view_mode,
            "view_label": VIEW_OPTIONS[view_mode],
            "view_options": VIEW_OPTIONS,
            "resources": resources,
            "resource_options": resource_options,
            "resource_chips": _resource_chips(
                current, view_mode, resources, resource_options
            ),
            "resource_clear": _resource_href(current, view_mode, []),
            "picker_label": grouping.noun.capitalize(),
            "picker_all": f"All {grouping.plural}",
            "legend_noun": grouping.noun,
            "time_format": time_format,
            "time_links": _time_links(current, view_mode, resources, time_format),
            **pager,
            "import_form": import_form,
            "export_form": export_form,
            "pdf_form": pdf_form,
            **lock_context,
        },
    )


def schedule_clear(request):
    """Clear all schedules, after a confirmation page (Section 15, user
    stories 32, 54, 57).

    GET shows "Remove all N schedules?" with Clear and Cancel. POST with
    action=confirm clears them; anything else (Cancel) keeps them. With no
    schedules there is nothing to confirm, so it goes back to the viewer.
    """
    count = schedule_controller.schedule_count(request)
    if count == 0:
        messages.info(request, "There are no schedules to clear.")
        return redirect("gui:schedule_viewer")

    if request.method == "POST":
        noun = "schedule" if count == 1 else "schedules"
        if request.POST.get("action") != "confirm":
            messages.info(request, f"Cancelled. Your {count} {noun} were kept.")
            return redirect("gui:schedule_viewer")
        try:
            cleared = schedule_controller.clear_schedules(request)
        except ControllerError as error:
            messages.error(request, error.message)
        else:
            noun = "schedule" if cleared == 1 else "schedules"
            messages.success(request, f"Cleared {cleared} {noun}.")
        return redirect("gui:schedule_viewer")

    return render(
        request,
        "gui/schedules_clear.html",
        {"active": "viewer", "schedule_count": count},
    )


def _when_text(assignment, time_format):
    """'Mon 09:00-09:50, Wed 09:00-09:50' for a section, or why it has no times."""
    if not assignment.meetings:
        return "No meeting times"
    return ", ".join(
        f"{DAY_NAMES.get(meeting.day, meeting.day)[:3]} {range_text(meeting.start, meeting.end, time_format)}"
        for meeting in assignment.meetings
    )


def _where_text(assignment):
    parts = [place for place in (assignment.room, assignment.lab) if place]
    return ", ".join(parts) if parts else NO_LOCATION_LABEL


def _lock_row(assignment, state, time_format):
    """One section as the lock tables show it."""
    return {
        "section": assignment.course,
        "faculty": assignment.faculty or NO_FACULTY_LABEL,
        "location": _where_text(assignment),
        "when": _when_text(assignment, time_format),
        "state": state,
    }


def _lock_viewer_context(request, current, assignments, grid, resources, time_format):
    """What the viewer needs to show locks: the grid with each calendar block saying whether its
    section is locked, and the card listing the sections the calendar is showing, grouped by
    instructor. Returns (grid, context). The grid is a frozen dataclass, so it is rebuilt, not edited."""
    states = lock_controller.section_states(request, assignments)
    shown = set() if resources else set(grid.without_meetings)
    days = []
    for day in grid.days:
        meetings = []
        for meeting in day.meetings:
            meetings.append(
                replace(meeting, lock=states.get(meeting.course, lock_controller.FREE))
            )
            shown.add(meeting.course)
        days.append(replace(day, meetings=meetings))
    groups = [
        {
            "name": group.faculty or NO_FACULTY_LABEL,
            "faculty": group.faculty,
            "in_schedule": group.in_schedule,
            "to_lock": group.to_lock,
            "locked_now": group.locked_now,
            "rows": [
                _lock_row(row.assignment, row.state, time_format) for row in group.rows
            ],
        }
        for group in lock_controller.faculty_groups(request, assignments, shown)
    ]
    return replace(grid, days=days), {"lock_groups": groups, "lock_schedule": current}


def _current_schedule_number(request, count):
    raw = request.GET.get("schedule", "")
    number = int(raw) if raw.isdigit() else 1
    return number if 1 <= number <= count else 1


def _current_view_mode(request):
    """The ?view= value when it is a known option; anything else means Courses."""
    requested = request.GET.get("view")
    return requested if requested in VIEW_OPTIONS else VIEW_COURSES


def _current_resources(request, options):
    """The ?resource= values (any number of courses, rooms/labs or faculty members) that
    are options for the current view, in the order given and without repeats.
    Unknown values are dropped; none left means "show everything"."""
    valid = {value for value, _ in options}
    return [
        value
        for value in dict.fromkeys(request.GET.getlist("resource"))
        if value in valid
    ]


def _resource_href(current, view_mode, resources):
    """Link to this schedule and view showing only `resources` (all of it when empty)."""
    return f"?schedule={current}{_view_query(view_mode, resources)}"


def _resource_chips(current, view_mode, resources, options):
    """One removable chip per picked item: its label and the link that drops just it."""
    labels = dict(options)
    return [
        {
            "label": labels.get(value, value),
            "href": _resource_href(
                current, view_mode, [other for other in resources if other != value]
            ),
        }
        for value in resources
    ]


def _current_time_format(request):
    """24-hour or 12-hour (AM/PM) clock. ?time= picks one and the session remembers it,
    so it stays while you page through schedules or switch views."""
    requested = request.GET.get("time")
    if requested in TIME_FORMAT_OPTIONS:
        request.session[TIME_FORMAT_KEY] = requested
        return requested
    saved = request.session.get(TIME_FORMAT_KEY)
    return saved if saved in TIME_FORMAT_OPTIONS else TIME_FORMAT_24


def _time_links(current, view_mode, resources, time_format):
    """The 24-hour / 12-hour toggle: each link keeps the schedule, view and picked items."""
    base = _resource_href(current, view_mode, resources)
    return [
        {
            "label": label,
            "href": f"{base}&time={value}",
            "active": value == time_format,
        }
        for value, label in TIME_FORMAT_OPTIONS.items()
    ]


def _schedule_pager_context(
    current: int, count: int, view_mode: str = VIEW_COURSES, resources=()
) -> dict[str, int | bool | str | None]:
    """Build valid one-based pager values from the selected schedule.

    Selection remains request-derived, so navigating never mutates session
    state or creates a second source of truth for the export form. view_query
    carries the chosen view (and the picked room or faculty member) across
    Previous/Next (empty for the default view).
    """
    has_previous = current > 1
    has_next = current < count
    return {
        "has_previous": has_previous,
        "has_next": has_next,
        "previous_schedule": current - 1 if has_previous else None,
        "next_schedule": current + 1 if has_next else None,
        "view_query": _view_query(view_mode, resources),
    }


def _view_query(view_mode, resources=()):
    query = "" if view_mode == VIEW_COURSES else f"&view={view_mode}"
    for resource in as_resources(resources):
        query += f"&resource={quote(resource, safe='')}"
    return query


def schedule_import(request):
    """Load schedules from an uploaded JSON file (Section 17).

    Success: redirect to the viewer with a message. Failure: re-render the
    viewer with the errors on the upload form; the schedules already loaded
    are untouched (the controller only replaces them after a full check).
    """
    if request.method != "POST":
        return redirect("gui:schedule_viewer")
    form = ScheduleImportForm(
        request.POST,
        request.FILES,
        schedule_count=schedule_controller.schedule_count(request),
    )
    if form.is_valid():
        uploaded = form.cleaned_data["schedule_file"]
        try:
            count = schedule_controller.load_schedule_json(request, uploaded)
        except ControllerError as error:
            _attach_errors(form, error)
        else:
            noun = "schedule" if count == 1 else "schedules"
            messages.success(request, f"Loaded {count} {noun} from {uploaded.name}.")
            return redirect("gui:schedule_viewer")
    return schedule_viewer(request, import_form=form)


def schedule_export(request):
    """Download one schedule or the whole set, as JSON or CSV (Section 18).

    A GET form, since nothing changes. Success sends the file as a browser
    download (download_response), so the browser picks where it goes and
    asks before replacing an existing file. Problems (no schedules, a
    schedule number that no longer exists, an unknown format) go back to
    the viewer with an error message. Without file_format the export is
    JSON, so the older /schedules/export/json/ links keep working.
    """
    count = schedule_controller.schedule_count(request)
    form = ScheduleExportForm(request.GET, schedule_count=count)
    if not form.is_valid():
        if count == 0:
            messages.error(request, schedule_controller.NO_SCHEDULES_MESSAGE)
        elif "file_format" in form.errors:
            messages.error(request, "Choose JSON or CSV as the export format.")
        else:
            messages.error(request, f"Choose a schedule from 1 to {count} to export.")
        return redirect("gui:schedule_viewer")

    try:
        export = schedule_controller.export_schedules(
            request, form.cleaned_data["index"], form.cleaned_data["file_format"]
        )
    except ControllerError as error:
        messages.error(request, error.message)
        return redirect("gui:schedule_viewer")
    return download_response(
        export.filename, export.content, export.content_type, download_token(request)
    )


def schedule_export_pdf(request):
    """Download the schedule being viewed as a print-friendly PDF (Sprint 4 Section 5).

    A GET form, since nothing changes. ?schedule=N (1-based) is the schedule,
    ?what= is one value from the viewer's "What to export" list (see
    gui/controllers/pdf_export.export_choices) and ?layout= is "calendar" (the
    default when it is left out) or "table". Times follow the viewer's
    clock choice. Success sends the PDF as a browser download, like the JSON
    and CSV exports. Any problem goes back to the viewer, on the same
    schedule, with a message; nothing in the session changes either way.
    """
    count = schedule_controller.schedule_count(request)
    if count == 0:
        messages.error(request, schedule_controller.NO_SCHEDULES_MESSAGE)
        return redirect("gui:schedule_viewer")
    number = _export_schedule_number(request.GET.get("schedule"), count)
    if number is None:
        messages.error(request, f"Choose a schedule from 1 to {count} to export.")
        return redirect("gui:schedule_viewer")
    back = _viewer_return_url(request, number)

    form = SchedulePdfExportForm(
        request.GET, choices=pdf_export.export_choices(request, number - 1)
    )
    try:
        if not form.is_valid():
            raise ControllerError(pdf_export.CHOOSE_EXPORT_MESSAGE)
        orientation, selected = pdf_export.parse_choice(form.cleaned_data["what"])
        layout = form.cleaned_data["layout"]
        pdf = pdf_export.export_pdf(
            request,
            number - 1,
            orientation,
            selected,
            partial(
                render_pdf,
                time_format=_current_time_format(request),
                layout=layout,
            ),
            layout,
        )
    except ControllerError as error:
        messages.error(request, error.message)
        return redirect(back)
    return download_response(
        pdf.filename, pdf.content, pdf.content_type, download_token(request)
    )


def _viewer_return_url(request, number):
    """Where a failed PDF export goes back to: the viewer as it was when the form
    was sent (Sprint 4 Section 5.4, user story 6). The same schedule, and, when
    the form carried them, the same view and the same picked rooms, labs or
    faculty members. An unknown view is left out, so the viewer shows its default.
    """
    query = [("schedule", str(number))]
    view_mode = request.GET.get("view")
    if view_mode in VIEW_OPTIONS:
        query.append(("view", view_mode))
        picked = dict.fromkeys(request.GET.getlist("resource"))
        query += [("resource", value) for value in picked if value]
    return f"{reverse('gui:schedule_viewer')}?{urlencode(query)}#export-pdf"


def _export_schedule_number(raw, count):
    """The 1-based schedule number in `raw`, or None when it is not one of 1..count."""
    try:
        number = int(raw)
    except TypeError, ValueError:
        return None
    return number if 1 <= number <= count else None


# ---------------------------------------------------------------------- #
#  Helpers shared with the other view modules (gui/views_*.py).
# ---------------------------------------------------------------------- #
def _attach_errors(form, error):
    """Show a controller's errors on the matching form fields (or on the form)."""
    for item in error.errors:
        target = item.field if item.field in form.fields else None
        form.add_error(target, item.message)


DOWNLOAD_TOKEN_FIELD = "download_token"
DOWNLOAD_TOKEN_COOKIE = "download_token"
_DOWNLOAD_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def download_token(request) -> str | None:
    """The token gui/static/gui/js/loading.js sends with a download form, or None.

    Only short letter/digit/-/_ strings are accepted, so nothing odd is
    ever echoed back in a cookie.
    """
    raw = (
        request.POST.get(DOWNLOAD_TOKEN_FIELD)
        or request.GET.get(DOWNLOAD_TOKEN_FIELD)
        or ""
    )
    return raw if _DOWNLOAD_TOKEN_RE.match(raw) else None


def download_response(
    filename: str, content: str | bytes, content_type: str, token: str | None = None
) -> HttpResponse:
    """Send `content` as a file download (config save, schedule export).

    Downloads let the browser choose where the file goes and ask before
    replacing an existing file, so the app never overwrites anything on
    disk -- the documented overwrite protection for Sections 9 and 18.
    Text is sent as UTF-8; include "; charset=utf-8" in `content_type`.

    `token` (from download_token(request)) is echoed back in a short-lived
    cookie. A download doesn't load a new page, so this is how the page's
    loading state (Section 19, user story 48) knows the file has arrived.
    """
    body = content.encode("utf-8") if isinstance(content, str) else content
    response = HttpResponse(body, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    if token and _DOWNLOAD_TOKEN_RE.match(token):
        response.set_cookie(DOWNLOAD_TOKEN_COOKIE, token, max_age=120, samesite="Lax")
    return response


def _flash_warnings(request, warnings):
    for warning in warnings:
        messages.warning(request, warning)
