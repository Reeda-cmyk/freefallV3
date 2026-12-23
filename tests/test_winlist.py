"""Windows on Windows: hidden password managers, the app in front, the
terminal window (winlist.py, act/focus.py). The rules run on any OS over a
stand-in desktop; the last tests call Windows itself."""

import re
import sys
from pathlib import Path

import pytest
from PIL import Image

from freefall.act import focus
from freefall.act.focus import TerminalWindow, WindowsFrontApp, bring_to_front
from freefall.capture.backends import MSSBackend, black_out
from freefall.types import DisplayGeometry
from freefall.winlist import (
    CORE_WINDOW_CLASS,
    FRAME_HOST_CLASS,
    PASSWORD_MANAGER_APPS,
    RawWindow,
    is_password_manager,
    owner_pid,
    password_manager_rects,
    visible_parts,
)

ROOT = Path(__file__).resolve().parents[1]
APPS = {
    1: r"C:\Windows\System32\notepad.exe",
    2: r"C:\Program Files\1Password\app\8\1Password.exe",
    3: r"C:\Program Files\WindowsApps\Terminal\WindowsTerminal.exe",
    4: r"C:\Windows\System32\ApplicationFrameHost.exe",
    5: r"C:\Program Files\WindowsApps\Calc\CalculatorApp.exe",
    6: r"C:\Windows\explorer.exe",
}


class FakeDesktop:
    def __init__(self, windows=(), front=0, console=0, titles=None, obeys=True):
        self.all = {w.hwnd: w for w in windows}
        self.front, self.hwnd, self.titles, self.obeys = front, console, titles or {}, obeys
        self.calls = []

    def windows(self):
        return list(self.all.values())

    def window(self, hwnd):
        return self.all.get(hwnd) or RawWindow(hwnd, 0, (0, 0, 0, 0))

    def exe(self, pid):
        return APPS.get(pid)

    def title(self, hwnd):
        return self.titles.get(hwnd, "")

    def foreground(self):
        return self.front

    def bring_forward(self, hwnd):
        self.calls.append(("front", hwnd))
        if self.obeys:
            self.front = hwnd
        return self.obeys

    def minimize(self, hwnd):
        self.calls.append(("minimize", hwnd))
        self.front = next((h for h in self.all if h != hwnd), 0)
        return True

    def console(self):
        return self.hwnd


def win(hwnd, pid, rect=(0, 0, 100, 100), **kw):
    return RawWindow(hwnd, pid, rect, **kw)


@pytest.mark.parametrize(
    ("exe", "title", "hidden"),
    [
        (r"C:\x\1Password.exe", "", True),
        (r"C:\x\Bitwarden.exe", "anything", True),
        (r"C:\x\KeePassXC.exe", "", True),
        (r"C:\x\ProtonPass.exe", "", True),
        (r"C:\Windows\System32\CredentialUIBroker.exe", "", True),
        (r"C:\Windows\explorer.exe", "Credential Manager", True),
        (r"C:\Windows\explorer.exe", "Documents", False),
        (r"C:\x\firefox.exe", "Credential Manager", False),
        (r"C:\x\notepad.exe", "1Password", False),
        (None, "1Password", False),
    ],
)
def test_password_managers_by_program_not_by_title(exe, title, hidden):
    assert is_password_manager(exe, title) is hidden


def test_the_list_matches_the_windows_client():
    rust = (ROOT / "clients/core/src/privacy.rs").read_text(encoding="utf-8")
    names = re.search(r"PASSWORD_MANAGER_APPS[^=]*=\s*&?\[(.*?)\];", rust, re.S).group(1)
    windows_only = {n for n in re.findall(r'"([^"]+)"', names)}
    assert set(PASSWORD_MANAGER_APPS) <= windows_only


def test_visible_parts_leaves_what_covers_a_window_alone():
    assert visible_parts((0, 0, 10, 10), []) == [(0, 0, 10, 10)]
    assert visible_parts((0, 0, 10, 10), [(0, 0, 10, 10)]) == []
    parts = visible_parts((0, 0, 10, 10), [(4, 4, 6, 6)])
    assert sum((r - x) * (b - y) for x, y, r, b in parts) == 96


def test_only_the_visible_part_of_a_password_manager_is_hidden():
    vault = win(20, 2, (0, 0, 100, 100))
    cover = win(10, 1, (50, 0, 100, 100))
    rects = lambda *ws: password_manager_rects(ws, APPS.get, lambda h: "")  # noqa: E731
    assert rects(cover, vault) == [(0, 0, 50, 100)]
    assert rects(vault, cover) == [(0, 0, 100, 100)]
    # A layered window may show what is behind it, and a minimized one shows nothing.
    assert rects(win(10, 1, (50, 0, 100, 100), see_through=True), vault) == [(0, 0, 100, 100)]
    assert rects(win(20, 2, on_screen=False)) == []


def test_a_store_app_owns_its_frame_and_no_other_program_can_claim_one():
    hosted = ((CORE_WINDOW_CLASS, 5),)
    assert owner_pid(win(1, 4, class_name=FRAME_HOST_CLASS, hosted=hosted), APPS.get) == 5
    assert owner_pid(win(1, 1, class_name=FRAME_HOST_CLASS, hosted=hosted), APPS.get) == 1
    assert owner_pid(win(1, 4, class_name=FRAME_HOST_CLASS), APPS.get) == 4


def test_black_out_covers_the_edges_on_a_scaled_second_display():
    display = DisplayGeometry(display_id=2, x=100.0, y=0.0, width_pt=10.0, height_pt=10.0, scale=1.0, is_main=False)
    img = Image.new("RGB", (5, 5), (255, 255, 255))
    black_out(img, display, [(101, 1, 104, 3), (0, 0, 50, 50)])
    black = {(x, y) for x in range(5) for y in range(5) if img.getpixel((x, y)) == (0, 0, 0)}
    assert black == {(x, y) for x in (0, 1) for y in (0, 1)}


class Shot:
    size = (10, 10)
    raw = bytes([255, 255, 255, 0]) * 100
    bgra = raw


def grab(monkeypatch, desktop):
    backend = MSSBackend(desktop)

    class Sct:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def grab(self, region):
            desktop.grabbed = True
            return Shot()

    monkeypatch.setattr(backend, "_mss", Sct)
    display = DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=10.0, height_pt=10.0, scale=1.0, is_main=True)
    return backend.grab(display, 10)


def test_a_vault_that_opens_during_the_grab_is_hidden_too(monkeypatch):
    desktop = FakeDesktop()
    lists = iter([[], [win(20, 2, (0, 0, 5, 10))]])
    desktop.windows = lambda: next(lists)
    img = grab(monkeypatch, desktop)
    assert img.getpixel((2, 5)) == (0, 0, 0) and img.getpixel((7, 5)) == (255, 255, 255)


def test_no_frame_when_the_windows_cannot_be_read(monkeypatch):
    desktop = FakeDesktop()

    def fails():
        raise OSError("EnumWindows failed")

    desktop.windows = fails
    with pytest.raises(OSError):
        grab(monkeypatch, desktop)


# -------------------------------------------------------- the app in front
def test_the_window_the_agent_worked_in_comes_back():
    desktop = FakeDesktop([win(11, 1), win(12, 1), win(30, 3)], front=11)
    front = WindowsFrontApp(desktop)
    assert front.front_pid() == 1 and front.bundle_id(1) == "notepad.exe" and front.app_name(1) == "notepad"
    desktop.front = 30
    assert front.front_pid() == 3
    assert bring_to_front(front, 1, sleep=lambda s: None) == "activate"
    assert desktop.calls == [("front", 11)]


def test_a_window_that_closed_or_does_not_come_is_never_said_to_be_in_front():
    desktop = FakeDesktop([win(11, 1), win(30, 3)], front=11)
    front = WindowsFrontApp(desktop)
    front.front_pid()
    desktop.front, desktop.obeys = 30, False
    assert bring_to_front(front, 1, sleep=lambda s: None) is None
    desktop.obeys = True
    desktop.all[11] = win(11, 3)  # the handle was reused by another app
    assert bring_to_front(front, 1, sleep=lambda s: None) is None
    assert bring_to_front(front, 99, sleep=lambda s: None) is None, "never seen in front"


def test_an_unreadable_desktop_has_no_front_app():
    desktop = FakeDesktop(front=0)
    front = WindowsFrontApp(desktop)
    assert front.front_pid() is None and front.bundle_id(77) is None and front.app_name(77) is None
    desktop.foreground = lambda: 1 / 0
    assert front.front_pid() is None


def test_the_terminal_hides_for_the_work_and_shows_for_a_question(monkeypatch):
    monkeypatch.setattr(focus.time, "sleep", lambda s: None)
    desktop = FakeDesktop([win(30, 3), win(11, 1)], front=30, console=30)
    terminal = TerminalWindow(desktop)
    terminal.hide()
    assert desktop.front == 11
    terminal.show()
    assert desktop.front == 30 and desktop.calls == [("minimize", 30), ("front", 30)]
    nowhere = FakeDesktop(console=0)
    TerminalWindow(nowhere).hide()
    TerminalWindow(nowhere).show()
    assert nowhere.calls == []


# ------------------------------------------------------------ Windows itself
@pytest.mark.skipif(sys.platform != "win32", reason="calls Windows")
def test_windows_lists_its_windows():
    from freefall.winlist import Win32Desktop, desktop_password_manager_rects

    desktop = Win32Desktop()
    windows = desktop.windows()
    assert all(w.hwnd and w.pid for w in windows)
    assert isinstance(desktop_password_manager_rects(desktop), list)
    import os

    assert "python" in (desktop.exe(os.getpid()) or "").lower()
    assert isinstance(desktop.foreground(), int) and isinstance(desktop.console(), int)
    WindowsFrontApp(desktop).front_pid()
