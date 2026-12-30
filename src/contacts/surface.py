"""Which surface asked for the work: the command line ("terminal") or a web screen ("screen").

The web server wraps every HTTP request in `screen()`. Background jobs started through
`web.server.JOBS` copy the request's `contextvars` context, so they inherit `"screen"` too.
Everything else (CLI commands, scripts, direct calls in tests) stays `"terminal"`.
"""

from __future__ import annotations

import contextlib
import contextvars

TERMINAL = "terminal"
SCREEN = "screen"
_SURFACE: contextvars.ContextVar[str] = contextvars.ContextVar("contacts_surface", default=TERMINAL)


def current() -> str:
    """The active surface: `'screen'` inside a web request or job, else `'terminal'`."""
    return _SURFACE.get()


def on_screen() -> bool:
    """True when serving an HTTP request or running a background job started from one."""
    return _SURFACE.get() == SCREEN


@contextlib.contextmanager
def screen():
    """Mark the current execution context (and any `copy_context()` job it starts) as `'screen'`."""
    token = _SURFACE.set(SCREEN)
    try:
        yield SCREEN
    finally:
        _SURFACE.reset(token)


@contextlib.contextmanager
def terminal():
    """Mark the current execution context as `'terminal'`."""
    token = _SURFACE.set(TERMINAL)
    try:
        yield TERMINAL
    finally:
        _SURFACE.reset(token)


def say(terminal: str, screen: str, **params) -> str:
    """Translate and return `screen` when `on_screen()`, else `terminal`, with `{params}`."""
    from . import i18n

    return i18n.t(screen if on_screen() else terminal, **params)
