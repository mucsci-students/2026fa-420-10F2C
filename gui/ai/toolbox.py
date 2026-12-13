"""
ToolBox: runs the assistant's tools for one browser request and records what really happened.

    box = ToolBox(request)
    box.call("add_room", {"name": "RODDY150", "capacity": 35})
    box.results        # one ToolResult per call, in order

The reply the user sees is built from these results, not from the model's own text
(gui/ai/service.py). For every call the box:
  * checks the arguments against the tool's schema first (wrong types never reach a controller),
  * answers "There is no configuration yet..." when nothing is loaded and the tool needs one,
  * asks for details the request left out instead of guessing (gui/ai/clarify.py),
  * turns a ControllerError into a plain-language failure (the controller's atomic edit already
    left the configuration unchanged), and
  * double-checks write tools: a change it cannot see in the configuration is not reported as a
    change, and a change a tool did not report is caught and logged.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import replace

from pydantic import ValidationError

from gui.ai import clarify
from gui.ai.base import (
    NO_CONFIG_MESSAGE,
    UNDO_CHIP,
    AiTool,
    AmbiguousName,
    NeedsDetails,
    Question,
    ToolResult,
    Unchanged,
)
from gui.controllers.errors import ControllerError
from gui.session_store import get_session

logger = logging.getLogger("gui.ai")

UNEXPECTED_MESSAGE = "Something went wrong while doing that, so it was stopped."


def _argument_problems(error: ValidationError) -> str:
    parts = []
    for item in error.errors():
        where = ".".join(str(part) for part in item.get("loc", ()))
        message = str(item.get("msg", "invalid value")).removeprefix("Value error, ")
        parts.append(f"{where}: {message}" if where else message)
    return "; ".join(parts)


NOT_CONFIRMED = "the application could not confirm the change, and the configuration is the same as before."
UNREPORTED_CHANGE = "The configuration was changed anyway; check the History page, where it can be undone."


def _fingerprint(session) -> str | None:
    """The whole configuration as stable JSON, to tell whether it really changed."""
    config = session.config
    return None if config is None else session.dumps()


def _lock_version(session) -> int:
    """Changes whenever a section lock is added, replaced or removed (see app/locks.py)."""
    locks = getattr(session, "locks", None)
    return locks.version if locks is not None else 0


def _failure(tool: AiTool, reason: str) -> str:
    if not tool.write:
        return reason
    return f"Could not {tool.name.replace('_', ' ')}: {reason}"


class ToolBox:
    """The tools for ONE request, bound to that browser's request.

    `results` keeps what each call did, in order, so the reply can be built
    from real outcomes.
    """

    def __init__(
        self,
        request,
        tools: Iterable[AiTool] | None = None,
        history: Iterable[dict] = (),
        remember: bool = True,
    ):
        if tools is None:
            # Every tool. Imported here rather than at the top because the registry includes
            # apply_changes, which runs its steps through a ToolBox of its own.
            from gui.ai.tools import TOOLS

            tools = TOOLS
        self.request = request
        self.tools = {tool.name: tool for tool in tools}
        self.results: list[ToolResult] = []
        # False for the box that runs the steps of a combined change: its questions are reported to
        # apply_changes, which makes the whole change wait, instead of being stored one by one.
        self.remember = remember
        # The last few chat messages ({"role", "content"}) the runner may send along (story 6).
        self.history: list[dict] = list(history)
        # The model may ask for several tools in one turn and LangChain runs them on threads: one at a time,
        # so "undo that, then generate" never interleaves and the results stay in a clear order.
        self._lock = threading.RLock()

    def call(self, name: str, arguments: dict | None = None) -> ToolResult:
        """Run one tool, and note whether it replaced the configuration or the schedules in the viewer."""
        with self._lock:
            return self._locked_call(name, arguments)

    def _locked_call(self, name: str, arguments: dict | None) -> ToolResult:
        session = get_session(self.request)
        config_before, schedules_before = session.config, tuple(session.schedules)
        locks_before = _lock_version(session)
        tool = self.tools.get(name)
        checking = tool is not None and tool.write
        state_before = _fingerprint(session) if checking else None
        result = self._call(name, arguments)
        if checking and tool is not None:
            result = self._verified(tool, result, state_before, _fingerprint(session))
        replaced = session.config is not config_before
        schedules = tuple(session.schedules)
        schedules_changed = len(schedules) != len(schedules_before) or any(
            now is not then for now, then in zip(schedules, schedules_before)
        )
        # Locks are noticed here, from the lock list's own version, so no tool has to remember to
        # report them: the page behind the chat shows the padlocks, so it has to be redrawn.
        locks_changed = _lock_version(session) != locks_before
        if replaced or schedules_changed or locks_changed:
            result = replace(
                result,
                config_replaced=replaced,
                schedules_changed=schedules_changed,
                locks_changed=locks_changed,
            )
            self.results[-1] = result  # _call recorded exactly one result
        return result

    def _verified(
        self, tool: AiTool, result: ToolResult, before: str | None, after: str | None
    ) -> ToolResult:
        """Check a write tool's report against the configuration itself (issue #116).

        A tool only counts as having changed something when the configuration really is different
        afterwards, and a change that did happen is always reported, so the reply can never claim
        more, or less, than what is now in the application."""
        actually_changed = before != after
        if result.changed and not actually_changed:
            logger.error(
                "AI tool %s reported a change but the configuration is the same",
                tool.name,
            )
            result = replace(
                result,
                ok=False,
                changed=False,
                suggestions=(),
                message=_failure(tool, NOT_CONFIRMED),
            )
        elif actually_changed and not result.changed:
            logger.error(
                "AI tool %s changed the configuration without reporting it", tool.name
            )
            result = replace(
                result, changed=True, message=f"{result.message} {UNREPORTED_CHANGE}"
            )
        else:
            return result
        self.results[-1] = result  # _call recorded exactly one result
        return result

    def _call(self, name: str, arguments: dict | None = None) -> ToolResult:
        return self._guarded(name, arguments)

    def _guarded(
        self,
        name: str,
        arguments: dict | None,
        rejected: ValidationError | None = None,
    ) -> ToolResult:
        """Run one tool unless a request is waiting for details (then only reading and answering are allowed).

        `rejected` is the framework's own validation error, when it already refused the arguments.
        """
        tool = self.tools.get(name)
        if tool is None:
            return self._record(
                ToolResult(name, False, f"There is no '{name}' action.")
            )
        session = get_session(self.request)
        held = clarify.current(session)
        dropped = ""
        if held is not None and tool.acts_on_state:
            if name != held.tool:
                return self._record(
                    ToolResult(name, False, clarify.refusal(held), write=tool.write)
                )
            dropped = clarify.drop(session)  # the same action again is a new request
        result = self._run(tool, arguments, rejected)
        if dropped:
            result = replace(result, message=f"{result.message}\n{dropped}")
            self.results[-1] = result  # _run recorded exactly one result
        return result

    def _run(
        self,
        tool: AiTool,
        arguments: dict | None,
        rejected: ValidationError | None = None,
    ) -> ToolResult:
        name = tool.name
        raw = dict(arguments or {})

        # Treat blank required names as missing information.
        if (
            tool.name in {"add_room", "add_lab", "add_faculty"}
            and isinstance(raw.get("name"), str)
            and not raw["name"].strip()
        ):
            raw.pop("name")

        try:
            if rejected is not None:
                raise rejected
            args = tool.args.model_validate(raw)
        except ValidationError as error:
            if rejected is not None and arguments is None:
                return self._invalid_values(tool, None, error)

            return self._invalid_values(tool, raw, error)

        if tool.needs_config and get_session(self.request).config is None:
            return self._record(
                ToolResult(name, False, NO_CONFIG_MESSAGE, write=tool.write)
            )
        recommended = clarify.unanswered(tool, args.model_fields_set)
        if (
            recommended
        ):  # required by the library, defaulted by the schema: the user chooses
            return self._ask(tool, arguments or {}, recommended)
        try:
            message = tool.handler(self.request, args)
        except NeedsDetails as needed:
            return self._ask(tool, arguments or {}, needed.questions, needed.step)
        except AmbiguousName as error:
            field = (
                clarify.field_for(arguments or {}, error.wanted) if tool.final else None
            )
            if (
                field is None
            ):  # a lookup, or not one of the values the AI sent: just the message
                return self._failed(tool, error)
            return self._ask(tool, arguments or {}, (Question(field, error.message),))
        except ControllerError as error:
            return self._failed(tool, error)
        except Exception:
            logger.exception("AI tool %s failed unexpectedly", name)
            return self._record(
                ToolResult(name, False, UNEXPECTED_MESSAGE, write=tool.write)
            )
        edited = (tool.write and not isinstance(message, Unchanged)) or bool(
            getattr(message, "edited", False)
        )
        suggestions = tuple(getattr(message, "suggestions", ()))
        if edited and not suggestions:
            suggestions = (
                UNDO_CHIP,
            )  # every real change can be taken back with one click
        note = bool(getattr(message, "note", True))
        return self._record(
            ToolResult(
                name,
                True,
                message,
                changed=edited,
                write=tool.write,
                suggestions=suggestions,
                note=note,
                action=getattr(message, "action", None),
                questions=tuple(getattr(message, "questions", ())),
            )
        )

    def invalid(self, name: str, error: Exception) -> ToolResult:
        """Record arguments LangChain already rejected (wrong types, missing values).

        Missing values are asked for, like in call(): the framework reports the error without the call, but
        the error carries the values the AI did send."""
        tool = self.tools.get(name)
        if tool is None or not isinstance(error, ValidationError):
            return self._record(
                ToolResult(
                    name,
                    False,
                    "The request had invalid values.",
                    write=bool(tool and tool.write),
                )
            )
        with self._lock:
            return self._guarded(name, None, error)

    def _invalid_values(
        self, tool: AiTool, arguments: dict | None, error: ValidationError
    ) -> ToolResult:
        """A missing value is a question (the request waits); a wrong one is a failure, as before."""
        questions = clarify.missing_questions(tool, error) if tool.final else None
        if questions:
            sent = arguments if arguments is not None else clarify.provided(error)
            # Everything that is missing is asked in one message: the required values and the recommended ones.
            questions += clarify.unanswered(tool, sent or {})
            return self._ask(tool, sent or {}, questions)
        reason = f"the request had invalid values ({_argument_problems(error)})."
        return self._record(
            ToolResult(tool.name, False, _failure(tool, reason), write=tool.write)
        )

    def _failed(self, tool: AiTool, error: ControllerError) -> ToolResult:
        advice = tuple(
            getattr(error, "suggestions", ())
        )  # quick replies a failure can offer ("Undo the last change")
        return self._record(
            ToolResult(
                tool.name,
                False,
                _failure(tool, error.message),
                write=tool.write,
                suggestions=advice,
            )
        )

    def _ask(
        self,
        tool: AiTool,
        details: dict,
        questions: tuple[Question, ...],
        step: int | None = None,
    ) -> ToolResult:
        """Stop the request and ask. Nothing has changed; the request waits for provide_details."""
        held = clarify.ask(
            get_session(self.request),
            tool.name,
            details,
            questions,
            step,
            remember=self.remember,
        )
        # A combined change's steps only report their questions; the whole change is asked about once.
        text = (
            clarify.render(held)
            if self.remember
            else " ".join(q.text for q in questions)
        )
        return self._record(
            ToolResult(
                tool.name,
                True,
                text,
                write=tool.write,
                suggestions=(clarify.CANCEL_CHIP,),
                questions=held.questions,
            )
        )

    def waiting_note(self) -> str:
        """What the AI should know about a request that is waiting for details ('' when none is)."""
        return clarify.prompt_note(get_session(self.request))

    def _record(self, result: ToolResult) -> ToolResult:
        tool = self.tools.get(result.tool)
        if tool is not None and not tool.final:
            result = replace(result, final=False)
        self.results.append(result)
        return result
