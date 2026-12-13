"""
Safe configuration edits: change a copy, validate the whole configuration,
and keep the result only if the library accepts it.

Model layer: no Django imports. Every add, change and delete in both
interfaces (the CLI commands and the GUI controllers, and through them the AI
tools) goes through apply_edit(), usually via
app.commands.common.apply_session_edit(), which also records undo history.

apply_edit() is a thin wrapper over the library's CombinedConfig.edit_mode().
edit_mode() yields a deep COPY; when the block ends it rebuilds that copy
through the model class, which re-runs every validation rule, and only then
copies it back onto the original. So:

  * the edit function must change the draft it is given, never the original
    config (changes to the original inside the block are silently lost), and
  * a rejected edit leaves the original exactly as it was, and is reported as
    ValidationFailure with the configuration area that was being edited.

check_no_references() gives the CLI's delete commands one shared refusal for
"this is still used elsewhere".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from scheduler.config import ValidationError


class ValidationFailure(Exception):
    """Raised when a mutation fails whole-config validation. Carries which
    configuration area was being edited so the shell can report it
    (Req #6: 'identify the affected configuration area when possible')."""

    def __init__(self, area: str, message: str):
        super().__init__(message)
        self.area = area
        self.message = message

    def __str__(self) -> str:
        return f"[{self.area}] {self.message}"


class ReferenceError_(Exception):
    """Raised by check_no_references when deleting an item would leave a
    dangling reference elsewhere in the config (Req #7)."""

    def __init__(self, item: str, referenced_by: Iterable[str]):
        refs = ", ".join(referenced_by)
        super().__init__(f"Cannot delete '{item}': still referenced by {refs}")
        self.item = item
        self.referenced_by = list(referenced_by)


def apply_edit(config, area: str, mutate_fn: Callable[[Any], None]) -> None:
    """Run mutate_fn(draft) inside the library's atomic edit context, where
    `draft` is the deep copy edit_mode() yields -- NOT the original config.
    On successful exit, edit_mode() re-validates the draft and copies it
    back onto `config` itself; on ValidationError, the original is left
    untouched and this raises ValidationFailure instead.

    `area` is just a human label ("faculty", "course", "room", ...) used
    in error messages -- it is NOT used to decide what gets validated;
    edit_mode() always validates the complete config, which is the point.

    Usage:
        def _mutate(cfg):
            cfg.config.faculty.append(new_faculty_obj)
        apply_edit(config, "faculty", _mutate)
    """
    try:
        with config.edit_mode() as draft:
            mutate_fn(draft)
    except ValidationError as e:
        raise ValidationFailure(area, str(e)) from e


def check_no_references(name: str, referenced_by: Iterable[str]) -> None:
    """Call this BEFORE deleting a room/lab/faculty/course. Pass in the
    names of anything that still points at `name` (e.g. courses whose
    `faculty` list includes this person, a class pattern using this room).
    Raises ReferenceError_ if the list isn't empty.

    Each entity's delete_* command is responsible for building
    `referenced_by` by scanning the relevant parts of config -- that scan
    is domain-specific per entity, so it isn't generalized here. This just
    gives every delete_* command the same failure shape and message
    format (Req #7: 'account for cases where a room, lab, faculty member,
    or course is referenced elsewhere').
    """
    referenced_by = list(referenced_by)
    if referenced_by:
        raise ReferenceError_(name, referenced_by)
