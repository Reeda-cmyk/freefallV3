"""Top-level windows on Windows: who owns them, which one is in front, and
where password managers show.

The decisions are pure functions over `RawWindow` and run on any OS; only
`Win32Desktop` calls Windows (ctypes, no new dependency). The same rules as
the Windows client (clients/windows/src/winlist.rs, clients/core/src/
privacy.rs), so `freefall run` on Windows hides the same windows and names
the same apps.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol, Sequence

from ._win32 import OUR_TAG, ensure_dpi_aware

# left, top, right, bottom in physical virtual-screen pixels.
Rect = tuple[float, float, float, float]

# The frame every Store app is drawn in belongs to ApplicationFrameHost.exe,
# which all Store apps share; the app's own window is this child of it.
FRAME_HOST_CLASS = "ApplicationFrameWindow"
FRAME_HOST_IMAGE = "applicationframehost.exe"
CORE_WINDOW_CLASS = "Windows.UI.Core.CoreWindow"

# Password managers and Windows' credential prompt, by executable name (case
# and punctuation ignored, matched from the start).
PASSWORD_MANAGER_APPS = (
    "1password",
    "bitwarden",
    "keepassxc",
    "keepass",
    "dashlane",
    "lastpass",
    "protonpass",
    "credentialuibroker",
)
# (owner, exact title): Explorer shows Credential Manager. A web page with the
# same words in its title is not one.
PASSWORD_MANAGER_TITLES = (("explorer", "credentialmanager"),)


@dataclass(frozen=True)
class RawWindow:
    """One top-level window; lists of them are topmost first."""

    hwnd: int
    pid: int
    rect: Rect
    on_screen: bool = True  # visible, not minimized, not cloaked, not empty
    class_name: str = ""
    hosted: tuple[tuple[str, int], ...] = ()  # (class, pid) of a Store frame's children
    # Layered or click-through (may show what is behind it), or left out of
    # screen capture: never counts as covering a password manager.
    see_through: bool = False


def image_file(path: str | None) -> str:
    """`C:\\Windows\\Notepad.exe` -> `notepad.exe`."""
    return (path or "").replace("/", "\\").rsplit("\\", 1)[-1].strip().lower()


def owner_pid(w: RawWindow, exe: Callable[[int], str | None]) -> int:
    """The app a window belongs to. A Store app's frame belongs to its app,
    not to the frame host; any other program may use the frame's class name,
    so the host's executable is checked too."""
    if w.class_name == FRAME_HOST_CLASS and image_file(exe(w.pid)) == FRAME_HOST_IMAGE:
        for class_name, pid in w.hosted:
            if class_name == CORE_WINDOW_CLASS and pid and pid != w.pid:
                return pid
    return w.pid


def _squash(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum()).lower()


def is_password_manager(exe: str | None, title: str) -> bool:
    app = _squash(image_file(exe).removesuffix(".exe"))
    if not app:
        return False
    if app.startswith(PASSWORD_MANAGER_APPS):
        return True
    return any(app.startswith(owner) and _squash(title) == name for owner, name in PASSWORD_MANAGER_TITLES)


def _intersect(a: Rect, b: Rect) -> Rect | None:
    left, top, right, bottom = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (left, top, right, bottom) if right > left and bottom > top else None


def visible_parts(rect: Rect, above: Iterable[Rect]) -> list[Rect]:
    """`rect` minus every rect in `above`: what the windows in front of a
    window leave visible, as rects that do not overlap (none when covered)."""
    parts = [rect]
    for cover in above:
        rest: list[Rect] = []
        for part in parts:
            hole = _intersect(part, cover)
            if hole is None:
                rest.append(part)
                continue
            left, top, right, bottom = part
            if hole[1] > top:
                rest.append((left, top, right, hole[1]))
            if hole[3] < bottom:
                rest.append((left, hole[3], right, bottom))
            if hole[0] > left:
                rest.append((left, hole[1], hole[0], hole[3]))
            if hole[2] < right:
                rest.append((hole[2], hole[1], right, hole[3]))
        parts = rest
    return parts


def password_manager_rects(
    windows: Sequence[RawWindow], exe: Callable[[int], str | None], title: Callable[[int], str]
) -> list[Rect]:
    """The visible parts of password manager windows (topmost window first)."""
    out: list[Rect] = []
    above: list[Rect] = []
    for w in windows:
        if not w.on_screen:
            continue
        if is_password_manager(exe(owner_pid(w, exe)), title(w.hwnd)):
            out += visible_parts(w.rect, above)
        if not w.see_through:
            above.append(w.rect)
    return out


def desktop_password_manager_rects(desktop: Desktop) -> list[Rect]:
    return password_manager_rects(desktop.windows(), desktop.exe, desktop.title)


class Desktop(Protocol):
    """What the rest of Freefall asks Windows; tests pass a stand-in."""

    def windows(self) -> list[RawWindow]: ...
    def window(self, hwnd: int) -> RawWindow: ...
    def exe(self, pid: int) -> str | None: ...
    def title(self, hwnd: int) -> str: ...
    def foreground(self) -> int: ...
    def bring_forward(self, hwnd: int) -> bool: ...
    def minimize(self, hwnd: int) -> bool: ...
    def console(self) -> int: ...


# --- Windows itself -----------------------------------------------------------

_GA_ROOTOWNER = 3
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SW_MINIMIZE = 6
_SW_RESTORE = 9


class Win32Desktop:  # pragma: no cover - Windows only (tests/test_winlist.py runs it there)
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32Desktop needs Windows")
        ensure_dpi_aware()
        self._user32 = u = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dwmapi = d = ctypes.WinDLL("dwmapi")
        hwnd, dword, boolean = wintypes.HWND, wintypes.DWORD, wintypes.BOOL
        self._enum_proc = ctypes.WINFUNCTYPE(boolean, hwnd, wintypes.LPARAM)
        for fn, res, args in (
            (u.EnumWindows, boolean, [self._enum_proc, wintypes.LPARAM]),
            (u.EnumChildWindows, boolean, [hwnd, self._enum_proc, wintypes.LPARAM]),
            (u.GetWindowThreadProcessId, dword, [hwnd, ctypes.POINTER(dword)]),
            (u.IsWindowVisible, boolean, [hwnd]),
            (u.IsIconic, boolean, [hwnd]),
            (u.GetWindowRect, boolean, [hwnd, ctypes.POINTER(wintypes.RECT)]),
            (u.GetClassNameW, ctypes.c_int, [hwnd, wintypes.LPWSTR, ctypes.c_int]),
            (u.GetWindowTextW, ctypes.c_int, [hwnd, wintypes.LPWSTR, ctypes.c_int]),
            (u.GetWindowLongW, wintypes.LONG, [hwnd, ctypes.c_int]),
            (u.GetWindowDisplayAffinity, boolean, [hwnd, ctypes.POINTER(dword)]),
            (u.GetForegroundWindow, hwnd, []),
            (u.SetForegroundWindow, boolean, [hwnd]),
            (u.GetAncestor, hwnd, [hwnd, wintypes.UINT]),
            (u.ShowWindow, boolean, [hwnd, ctypes.c_int]),
            (d.DwmGetWindowAttribute, ctypes.c_long, [hwnd, dword, ctypes.c_void_p, dword]),
            (k.GetConsoleWindow, hwnd, []),
            (k.OpenProcess, wintypes.HANDLE, [dword, boolean, dword]),
            (k.CloseHandle, boolean, [wintypes.HANDLE]),
            (
                k.QueryFullProcessImageNameW,
                boolean,
                [wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword)],
            ),
        ):
            fn.restype, fn.argtypes = res, args

    def _pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def _class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, buf, len(buf))
        return buf.value

    def _cloaked(self, hwnd: int) -> bool:
        value = wintypes.DWORD()
        code = self._dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        return code == 0 and value.value != 0

    def _rect(self, hwnd: int) -> Rect:
        r = wintypes.RECT()
        if self._dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)):
            self._user32.GetWindowRect(hwnd, ctypes.byref(r))
        return float(r.left), float(r.top), float(r.right), float(r.bottom)

    def _children(self, hwnd: int) -> tuple[tuple[str, int], ...]:
        found: list[tuple[str, int]] = []

        def collect(child, _):
            found.append((self._class(child), self._pid(child)))
            return True

        self._user32.EnumChildWindows(hwnd, self._enum_proc(collect), 0)
        return tuple(found)

    def _see_through(self, hwnd: int) -> bool:
        if self._user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & (_WS_EX_LAYERED | _WS_EX_TRANSPARENT):
            return True
        affinity = wintypes.DWORD()
        return bool(self._user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity))) and affinity.value != 0

    def window(self, hwnd: int) -> RawWindow:
        rect, class_name = self._rect(hwnd), self._class(hwnd)
        return RawWindow(
            hwnd=hwnd,
            pid=self._pid(hwnd),
            rect=rect,
            on_screen=not self._user32.IsIconic(hwnd)
            and not self._cloaked(hwnd)
            and rect[2] > rect[0]
            and rect[3] > rect[1],
            class_name=class_name,
            hosted=self._children(hwnd) if class_name == FRAME_HOST_CLASS else (),
            see_through=self._see_through(hwnd),
        )

    def windows(self) -> list[RawWindow]:
        handles: list[int] = []

        def collect(hwnd, _):
            if hwnd and self._user32.IsWindowVisible(hwnd):
                handles.append(hwnd)
            return True

        if not self._user32.EnumWindows(self._enum_proc(collect), 0):
            raise OSError(ctypes.get_last_error(), "EnumWindows failed")
        return [self.window(h) for h in handles]

    def exe(self, pid: int) -> str | None:
        handle = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            ok = self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return buf.value if ok else None
        finally:
            self._kernel32.CloseHandle(handle)

    def title(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(hwnd, buf, len(buf))
        return buf.value

    def foreground(self) -> int:
        return self._user32.GetForegroundWindow() or 0

    def bring_forward(self, hwnd: int) -> bool:
        """Restore `hwnd` if it is minimized and put it in front. Windows only
        lets the process that got the last input event do that, so an empty
        mouse event of our own (tagged: the input monitor ignores it) goes
        first."""
        from .act.windows import INPUT, _mouse_input

        event = _mouse_input(0)
        assert event.mi.dwExtraInfo == OUR_TAG
        self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
        if self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, _SW_RESTORE)
        return bool(self._user32.SetForegroundWindow(hwnd))

    def minimize(self, hwnd: int) -> bool:
        self._user32.ShowWindow(hwnd, _SW_MINIMIZE)
        return bool(self._user32.IsIconic(hwnd))

    def console(self) -> int:
        """The window this console program shows in: the console's own, or the
        Windows Terminal window that owns the hidden one it is given there. 0
        when there is none on screen."""
        hwnd = self._kernel32.GetConsoleWindow()
        root = self._user32.GetAncestor(hwnd, _GA_ROOTOWNER) if hwnd else None
        return root if root and self._user32.IsWindowVisible(root) else 0
