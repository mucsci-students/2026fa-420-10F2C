"""
AI assistant (Sprint 3): type a request in everyday language and the AI
carries it out with a fixed set of tools.

    prompt.py      the base prompt (the AI's role and rules) and the capability list
    tools.py       the registry: every tool the model is offered, and the combined-change tools
    toolbox.py     ToolBox: runs tools for one request, checks arguments, records what happened
    lookups.py, adds.py, updates.py, timing_updates.py, deletes.py
                   the configuration tools, by what they do
    generation.py, locks.py, lifecycle.py, exports.py, undo.py, diagnose.py, clarify.py
                   the other application actions
    base.py        what every tool shares (AiTool, ToolResult, name matching)
    pending.py     the Command pattern behind describe-then-confirm steps
    state.py       what the assistant remembers between messages, per browser session
    runner.py      the Adapter that lets the app use the LangChain + OpenAI agent (which picks the tools to call)
    service.py     one request from start to finish: guard, run, plain-language reply

The AI never edits the configuration itself. It can only call the tools in the
registry, and every tool goes through the same gui/controllers/ functions the
normal pages use, so the same validation and safeguards apply.
"""
