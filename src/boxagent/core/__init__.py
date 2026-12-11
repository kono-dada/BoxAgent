"""Dependency-free shared identifiers, events, states, and errors."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from boxagent.core.errors import TaskFailure
    from boxagent.core.states import Snapshot, presentation_state

__all__ = ["Snapshot", "TaskFailure", "presentation_state"]


def __getattr__(name: str) -> object:
    # Apple's LLDB imports core.paths in its own interpreter.
    if name == "TaskFailure":
        from boxagent.core.errors import TaskFailure

        return TaskFailure
    if name in {"Snapshot", "presentation_state"}:
        from boxagent.core import states

        return getattr(states, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
