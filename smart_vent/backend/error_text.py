# SPDX-License-Identifier: AGPL-3.0-or-later
"""Short, readable reasons for exceptions written to the Events feed (#825).

``str(exc)`` is empty for an exception raised with no message, most often a
bare ``TimeoutError`` from ``asyncio.wait_for``, so an event built from it
read "Failed to close vent …: " with an empty ``error`` field. These helpers
always return a reason, and put the exception's type next to it.

They never include a traceback. Events are server-side diagnostics; API
responses still follow the CWE-209 rule and never carry exception text.
"""

from __future__ import annotations

TIMED_OUT = "timed out with no answer"


def error_reason(exc: BaseException) -> str:
    """The exception's message, or a stand-in when it has none."""
    message = str(exc).strip()
    if message:
        return message
    if isinstance(exc, TimeoutError):
        return TIMED_OUT
    return type(exc).__name__


def error_details(exc: BaseException) -> dict[str, str]:
    """The ``error`` and ``error_type`` fields for an event's details."""
    return {"error": error_reason(exc), "error_type": type(exc).__name__}
