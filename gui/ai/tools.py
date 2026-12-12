"""
The AI assistant's tools (Sprint 3: explicit tools routed through controllers).

Each tool is a small command object: a name, a description the model reads,
a Pydantic schema for its arguments, and a handler that calls one of the
gui/controllers/ functions the normal pages use. The model never touches the
configuration directly; it can only ask for one of these tools by name.

    ToolBox(request).call("add_room", {"name": "RODDY150", "capacity": 35})

ToolBox runs a tool for one browser's request and records every result, so
the reply the user sees is built from what the application really did, not
from the model's own text. A tool:
  * checks its arguments against its schema first (wrong types never reach
    a controller),
  * answers "There is no configuration yet..." when nothing is loaded,
  * reads the session's configuration fresh on every call, so manual edits
    made in the Configuration Editor a moment ago are always seen (story 6),
  * turns ControllerError into a plain-language failure; the controller's
    atomic edit already left the configuration unchanged.

Read tools never change anything. Add tools (story 9) go through the same
controller checks as the Add forms, duplicate names included.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.memento import ConfigOriginator, MementoError
from gui.ai import clarify
from gui.ai.adds import ADD_TOOLS
from gui.ai.base import (
    AiTool,
    NeedsDetails,
    Unchanged,
    _join,
    _plural,
)
from gui.ai.deletes import DELETE_TOOLS
from gui.ai.diagnose import DIAGNOSE_TOOLS
from gui.ai.exports import EXPORT_TOOLS
from gui.ai.generation import GENERATION_TOOLS
from gui.ai.lifecycle import LIFECYCLE_TOOLS
from gui.ai.locks import LOCK_TOOLS
from gui.ai.lookups import LOOKUP_TOOLS
from gui.ai.timing_updates import TIMING_UPDATE_TOOLS
from gui.ai.toolbox import ToolBox
from gui.ai.undo import UNDO_TOOLS
from gui.ai.updates import UPDATE_TOOLS
from gui.controllers.common import require_config
from gui.controllers.errors import ControllerError
from gui.session_store import get_session

logger = logging.getLogger("gui.ai")


# ---------------------------------------------------------------------- #
#  Several changes as one (#128) -- all of them, or none of them
# ---------------------------------------------------------------------- #
BATCH_PREFIXES = (
    "add_",
    "update_",
)  # deletes need their own confirmation, so they stay out
MAX_BATCH = 20  # most steps one apply_changes call may hold


class OperationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(description='The add_ or update_ tool to run, e.g. "update_room"')
    arguments: dict[str, Any] = Field(
        default_factory=dict, description="That tool's arguments"
    )


class ApplyChangesArgs(BaseModel):
    operations: list[OperationArgs] = Field(
        min_length=1,
        max_length=MAX_BATCH,
        description="The changes, in order. They are applied all together, or not at all",
    )


def _batch_tools() -> dict[str, AiTool]:
    return {
        tool.name: tool
        for tool in TOOLS
        if tool.write and tool.name.startswith(BATCH_PREFIXES)
    }


def _roll_back(session, memento, checkpoint, dirty_before: bool) -> None:
    """Put the configuration, the undo history and the unsaved flag back to how
    they were before the first step (the memento was taken at that moment)."""
    try:
        ConfigOriginator(session.config).restore(memento)
    except MementoError as error:
        logger.error("apply_changes could not roll back: %s", error)
        raise ControllerError(
            "A step failed and the earlier steps could not be taken back automatically. "
            "Check the History page and undo them there."
        ) from error
    if checkpoint is not None:
        session.history.rewind_to(checkpoint)
    session.dirty = dirty_before


def apply_changes(request, args: ApplyChangesArgs) -> str:
    """Run several add/update tools as ONE change (#128).

    A memento of the whole configuration (app/memento.py) is taken before the
    first step. If any step fails, the memento is restored and the history is
    rewound (app/history.py checkpoint / rewind_to), so nothing is half-applied
    and Undo still matches what the user sees. The steps run through a second
    ToolBox, so each one gets exactly the checks it gets on its own.
    """
    allowed = _batch_tools()
    refused = [
        operation.tool for operation in args.operations if operation.tool not in allowed
    ]
    if refused:
        raise ControllerError(
            f"{_join(dict.fromkeys(refused))} can't be part of a combined change. "
            "Only add_ and update_ actions can; deletes are confirmed one at a time."
        )
    session = get_session(request)
    config = require_config(session, "making changes")
    memento = ConfigOriginator(
        config
    ).create_memento()  # every part, before anything changes
    history = getattr(session, "history", None)
    checkpoint = history.checkpoint() if history is not None else None
    dirty_before = session.dirty

    steps = ToolBox(request, allowed.values(), remember=False)
    done: list[str] = []
    edited = False
    for number, operation in enumerate(args.operations, start=1):
        result = steps.call(operation.tool, operation.arguments)
        if result.questions:
            # The whole combined change waits (nothing is applied) and the details are given for this step.
            _roll_back(session, memento, checkpoint, dirty_before)
            raise NeedsDetails(result.questions, step=number)
        if not result.ok:
            _roll_back(session, memento, checkpoint, dirty_before)
            # The step's own message already starts with "Could not ...".
            raise ControllerError(
                f"step {number} ({operation.tool}) failed. {result.message} "
                f"None of the {_plural(len(args.operations), 'change')} were applied."
            )
        edited = edited or result.changed
        done.append(f"{number}. {result.message}")
    if history is not None and checkpoint is not None:
        # One change for the user, so one Undo takes all of it back.
        history.squash_since(checkpoint, memento, dirty_before, session.config)
    text = "\n".join(
        [f"All {_plural(len(done), 'change')} were applied together:"] + done
    )
    return text if edited else Unchanged(text)


def provide_details(request, args: clarify.ProvideDetailsArgs) -> str:
    """Merge the user's answer into the waiting request and run it again through a tool box, so it gets
    exactly the checks it would have got had it been complete (gui/ai/clarify.py)."""
    box = ToolBox(request)
    return clarify.resume(request, args, box.tools, box.call)


# ---------------------------------------------------------------------- #
#  The registry: every tool the model is offered, in one place
# ---------------------------------------------------------------------- #
TOOLS: tuple[AiTool, ...] = (
    *LOOKUP_TOOLS,
    *ADD_TOOLS,
    *UPDATE_TOOLS,
    *TIMING_UPDATE_TOOLS,
    *DELETE_TOOLS,
    AiTool(
        "apply_changes",
        "Make several add_ or update_ changes as ONE change: either all of them are applied, or none are. "
        "Use it whenever one message asks for more than one add or update.",
        ApplyChangesArgs,
        apply_changes,
        write=True,
    ),
    *GENERATION_TOOLS,
    *LOCK_TOOLS,
    *LIFECYCLE_TOOLS,
    *EXPORT_TOOLS,
    AiTool(
        "provide_details",
        "Give the application the details it asked for, or correct one you gave, for the request that is "
        "waiting for details (see the note about the waiting request). Pass ONLY the new or corrected "
        "values in details, using the argument names of the waiting tool; structured values (lists, "
        "objects) are allowed. The application keeps everything already given and runs the request once "
        "nothing is missing. Do not repeat the whole request.",
        clarify.ProvideDetailsArgs,
        provide_details,
        needs_config=False,
    ),
    *clarify.CLARIFY_TOOLS,
    *UNDO_TOOLS,
    *DIAGNOSE_TOOLS,
)

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}
