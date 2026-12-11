# Core Graphics window APIs used by the native observers.
from collections.abc import Sequence
from typing import NotRequired, TypedDict

kCGNullWindowID: int
kCGWindowListExcludeDesktopElements: int
kCGWindowListOptionOnScreenOnly: int
kCGScreenSaverWindowLevelKey: int
kCGErrorSuccess: int

class _WindowBounds(TypedDict):
    X: float
    Y: float
    Width: float
    Height: float

class _WindowDescription(TypedDict):
    kCGWindowBounds: _WindowBounds
    kCGWindowLayer: int
    kCGWindowNumber: int
    kCGWindowOwnerPID: int
    kCGWindowAlpha: NotRequired[float]
    kCGWindowName: NotRequired[str]

def CGWindowListCopyWindowInfo(
    options: int, relative_to_window: int, /
) -> Sequence[_WindowDescription] | None: ...
def CGShieldingWindowLevel() -> int: ...
def CGWindowLevelForKey(key: int, /) -> int: ...

class _DisplayOrigin:
    x: float
    y: float

class _DisplaySize:
    width: float
    height: float

class _DisplayBounds:
    origin: _DisplayOrigin
    size: _DisplaySize

def CGGetActiveDisplayList(
    max_displays: int, active_displays: None, display_count: None, /
) -> tuple[int, Sequence[int], int]: ...
def CGDisplayIsCaptured(display: int, /) -> bool: ...
def CGDisplayBounds(display: int, /) -> _DisplayBounds: ...
