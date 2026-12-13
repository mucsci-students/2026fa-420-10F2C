"""
Per-browser session storage: one app.session.Session for each browser.

Django's own session framework (SESSION_ENGINE = signed_cookies, see
config/settings.py) needs no database. The actual mutable state -- one
app.session.Session per browser, holding its CombinedConfig and any
generated schedules -- lives in this plain in-process dict. This is the same
Session class main.py's CLI already uses unmodified, so a Django view and the
CLI shell can both drive the exact same object shape.

The dict is keyed by a random id stored INSIDE the Django session
(_SESSION_ID_KEY), not by request.session.session_key. With signed_cookies
the session key is the signed cookie value itself, which is recomputed
(timestamp included) every time the session is saved -- so it is not a stable
identity. A random id in the session data survives re-signing and any other
writes to the session.

Tradeoff, accepted deliberately: state is lost on server restart and isn't
shared across multiple worker processes. Section 25 rules out database
persistence and multi-user requirements, and this project runs as a single
dev-server process, so that tradeoff costs nothing here.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from app.session import ConfigError, Session

# Every new browser session starts with the shipped example configuration
# (the same one the CLI shell loads), so a first visit has data to look at and
# the demo can start straight away. It is offered as a saved choice named
# config_example.json but has no path, so Save always downloads a copy and never
# writes over the example. Tests set this to False to start with nothing open;
# every page handles "no configuration loaded" (Section 19) either way.
AUTO_LOAD_EXAMPLE = True
EXAMPLE_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "app" / "examples" / "config_example.json"
)

_SESSION_ID_KEY = "scheduler_session_id"
_SESSIONS: dict[str, Session] = {}


def _new_session() -> Session:
    session = Session()
    if AUTO_LOAD_EXAMPLE:
        try:
            session.load(str(EXAMPLE_CONFIG_PATH))
        except ConfigError:
            pass  # leave it empty; pages show the "no configuration" state
        else:
            # Keep the shipped example available as an initial scheduler choice,
            # while still preventing a later save from targeting it on disk.
            session.config_path = None
            session.remember_config("config_example.json")
    return session


def get_session(request) -> Session:
    """Return this browser's Session, creating one on first use."""
    session_id = request.session.get(_SESSION_ID_KEY)
    if session_id is None:
        session_id = uuid.uuid4().hex
        request.session[_SESSION_ID_KEY] = session_id  # sets the cookie on the response
    if session_id not in _SESSIONS:
        _SESSIONS[session_id] = _new_session()
    return _SESSIONS[session_id]
