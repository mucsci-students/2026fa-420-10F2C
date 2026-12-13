"""
What the assistant keeps between messages for one browser session, in one typed place.

    state = state_for(session)
    state.pending_delete     a described delete waiting for "confirm"          (gui/ai/deletes.py)
    state.generation_plan    reviewed generation settings waiting for "go ahead" (gui/ai/generation.py)
    state.waiting            a request waiting for missing details              (gui/ai/clarify.py)
    state.chats              the saved chats                                    (gui/ai/chats.py)
    state.active_chat        the id of the chat new messages go to
    state.history            the last few messages sent along with the next request (gui/ai/service.py)

Each of these used to be a separate attribute set on app.session.Session by name
(setattr(session, "ai_pending", ...)), spread over five modules, with "ai_history" spelled out in
two of them. Now they are fields of one dataclass, so the type checker knows what exists and what
type it has, and forget_waiting() clears everything that waits for the user in one call.

The state is made on first use and lives exactly as long as its Session. app.session.Session does
not know about it: it is attached under one attribute name, here and nowhere else.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from gui.controllers import config_controller

if TYPE_CHECKING:
    from gui.ai.clarify import Waiting
    from gui.ai.pending import PendingAction

# The two fields a described-then-confirmed command (gui/ai/pending.py) can wait in.
Slot = Literal["pending_delete", "generation_plan"]

_ATTR = "_ai_state"
_LOCK = (
    threading.Lock()
)  # the dev server is threaded: two requests must not each make a state


@dataclass
class AiState:
    """Everything the assistant remembers for one browser session."""

    pending_delete: PendingAction | None = None
    generation_plan: PendingAction | None = None
    waiting: Waiting | None = None
    chats: list[dict[str, Any]] = field(default_factory=list)
    active_chat: str | None = None
    history: list[dict[str, str]] = field(default_factory=list)


def state_for(session) -> AiState:
    """The assistant's state for `session`, made the first time it is asked for."""
    state = getattr(session, _ATTR, None)
    if state is None:
        with _LOCK:
            state = getattr(session, _ATTR, None)
            if state is None:
                state = AiState()
                setattr(session, _ATTR, state)
    return state


def forget_waiting(session) -> None:
    """A different configuration (or chat) is now open: nothing described for the old one may be confirmed.

    Drops the described delete, the reviewed generation settings, the request waiting for details
    and the "start a new configuration?" warning.
    """
    state = state_for(session)
    state.pending_delete = None
    state.generation_plan = None
    state.waiting = None
    config_controller.forget_new_warning(session)
