"""Bring the target app back to the front before keyboard input (issue #236).

The CLI posts keys to whichever app has focus. To answer a terminal
confirmation the user brings the terminal forward (cmd-tab or a click), so
after the prompt an approved `type` or `press` would land in the terminal.
The brain records the app in front when a prompt opens and, before the next
keyboard line, activates it again and checks it is frontmost
(`bring_to_front`); if it cannot, the line is refused and nothing is typed.
Activation is asked of AppKit first; `activateWithOptions_` is deprecated
from macOS 14 and may be declined for a process that is not an app with a
main run loop (the CLI), so when the target is not read back in front the
app is opened by its bundle id (`/usr/bin/open -b`) and read back again.

macOS: the frontmost app is read from LaunchServices (`lsappinfo`), which is
always current: NSWorkspace's frontmostApplication is refreshed on the main
run loop, which the CLI does not run, so it can be stale. Windows: the
foreground window and the process that owns it (`WindowsFrontApp`). Other
platforms have no reader (`make_front_app` returns None): no target is
recorded and keyboard lines go to whichever app has focus, as before.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Callable, Protocol

LSAPPINFO = "/usr/bin/lsappinfo"
OPEN = "/usr/bin/open"
# NSApplicationActivateIgnoringOtherApps
ACTIVATE_IGNORING_OTHER_APPS = 1 << 1
# How long the target app has to become frontmost after it is activated.
REFOCUS_TIMEOUT_S = 1.0
REFOCUS_POLL_S = 0.05
_PID = re.compile(r'"pid"\s*=\s*(\d+)')
# A bundle id as `open -b` takes it; anything else (NULL, an option-like
# string) is not passed on.
_BUNDLE = re.compile(r'"CFBundleIdentifier"\s*=\s*"([A-Za-z0-9][A-Za-z0-9.\-]*)"')
_NAME = re.compile(r'"LSDisplayName"\s*=\s*"(.*)"\s*$', re.M)


class FrontApp(Protocol):
    def front_pid(self) -> int | None:
        """The frontmost app's process id, None if it cannot be read."""

    def activate(self, pid: int) -> bool:
        """Ask for the app with this pid to come to the front."""

    def open_app(self, pid: int) -> bool:
        """Fallback: open the app with this pid by its bundle id."""

    def bundle_id(self, pid: int) -> str | None:
        """The app's bundle id, None if it cannot be read."""

    def app_name(self, pid: int) -> str | None:
        """The app's display name, None if it cannot be read."""


class MacFrontApp:
    def _run(self, *args: str) -> str:
        return subprocess.run([LSAPPINFO, *args], capture_output=True, text=True, timeout=2, check=False).stdout.strip()

    def front_pid(self) -> int | None:
        try:
            asn = self._run("front")
            if not asn:
                return None
            m = _PID.search(self._run("info", "-only", "pid", asn))
        except Exception:
            return None
        return int(m.group(1)) if m else None

    def activate(self, pid: int) -> bool:
        try:
            from AppKit import NSRunningApplication

            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            return bool(app is not None and app.activateWithOptions_(ACTIVATE_IGNORING_OTHER_APPS))
        except Exception:
            return False

    def bundle_id(self, pid: int) -> str | None:
        try:
            m = _BUNDLE.search(self._run("info", "-only", "bundleid", f"#{pid}"))
        except Exception:
            return None
        return m.group(1) if m else None

    def app_name(self, pid: int) -> str | None:
        """The display name for a prompt: control characters dropped, at
        most 60 characters."""
        try:
            m = _NAME.search(self._run("info", "-only", "name", f"#{pid}"))
        except Exception:
            return None
        if not m:
            return None
        name = "".join(ch for ch in m.group(1) if ch.isprintable())[:60].strip()
        return name or None

    def open_app(self, pid: int) -> bool:
        """`/usr/bin/open -b <bundle id>`: a fixed argv, no shell. If several
        instances share the bundle id, another may come forward; the caller
        reads the front app back by pid, so that fails closed."""
        bundle = self.bundle_id(pid)
        if bundle is None:
            return False
        try:
            done = subprocess.run([OPEN, "-b", bundle], capture_output=True, text=True, timeout=5, check=False)
        except Exception:
            return False
        return done.returncode == 0


class WindowsFrontApp:
    """The app that owns the foreground window. Its id is its executable's
    file name, lower case (`notepad.exe`): Windows has no bundle ids. The
    window seen in front for each process is kept, so the one the agent
    worked in comes back, not another window of the same app."""

    def __init__(self, desktop=None) -> None:
        if desktop is None:
            from ..winlist import Win32Desktop

            desktop = Win32Desktop()
        self._desktop = desktop
        self._window: dict[int, int] = {}

    def _owner(self, hwnd: int) -> int | None:
        from ..winlist import owner_pid

        return owner_pid(self._desktop.window(hwnd), self._desktop.exe) or None

    def front_pid(self) -> int | None:
        try:
            hwnd = self._desktop.foreground()
            pid = self._owner(hwnd) if hwnd else None
        except Exception:
            return None
        if pid is not None:
            self._window[pid] = hwnd
        return pid

    def activate(self, pid: int) -> bool:
        try:
            hwnd = self._window.get(pid)
            if hwnd is None or self._owner(hwnd) != pid:  # closed, or the handle was reused
                return False
            return self._desktop.bring_forward(hwnd)
        except Exception:
            return False

    def open_app(self, pid: int) -> bool:
        """No fallback: starting the program again would open another copy."""
        return False

    def bundle_id(self, pid: int) -> str | None:
        from ..winlist import image_file

        try:
            return image_file(self._desktop.exe(pid)) or None
        except Exception:
            return None

    def app_name(self, pid: int) -> str | None:
        name = (self.bundle_id(pid) or "").removesuffix(".exe")
        return "".join(ch for ch in name if ch.isprintable())[:60].strip() or None


class TerminalWindow:
    """The window `freefall start` runs in, on Windows. It is minimized while
    the agent works, so it covers nothing the agent clicks and no typed text
    can land in it, and comes back for each question and at the end. No
    window found (an old Windows Terminal hides it): both do nothing."""

    def __init__(self, desktop=None) -> None:
        if desktop is None:
            from ..winlist import Win32Desktop

            desktop = Win32Desktop()
        self._desktop = desktop
        self._hwnd = desktop.console()

    def show(self) -> None:
        if self._hwnd:
            self._desktop.bring_forward(self._hwnd)

    def hide(self) -> None:
        """Minimize, then wait for Windows to put the app behind in front:
        the next line reads which app that is."""
        if not self._hwnd or not self._desktop.minimize(self._hwnd):
            return
        for _ in range(max(1, round(REFOCUS_TIMEOUT_S / REFOCUS_POLL_S))):
            if self._desktop.foreground() not in (0, self._hwnd):
                return
            time.sleep(REFOCUS_POLL_S)


def bring_to_front(
    front: FrontApp,
    pid: int,
    timeout_s: float = REFOCUS_TIMEOUT_S,
    poll_s: float = REFOCUS_POLL_S,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Bring `pid` to the front and wait until it is frontmost. Returns how it
    got there ("already", "activate", "open") only once the frontmost app has
    been read back as `pid`; None if it never was (activation declined or not
    obeyed, and the `open -b` fallback did not bring it either)."""
    if front.front_pid() == pid:
        return "already"

    def read_back() -> bool:
        for _ in range(max(1, round(timeout_s / poll_s))):
            sleep(poll_s)
            if front.front_pid() == pid:
                return True
        return False

    if front.activate(pid) and read_back():
        return "activate"
    if front.open_app(pid) and read_back():
        return "open"
    return None


def make_front_app() -> FrontApp | None:
    if sys.platform == "win32":
        return WindowsFrontApp()
    return MacFrontApp() if sys.platform == "darwin" else None
