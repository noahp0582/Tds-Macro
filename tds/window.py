"""Find and focus the Roblox window. Windows only; other systems use the whole screen."""

import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"
ROBLOX_EXE = "RobloxPlayerBeta.exe"


def _hwnd():
    import ctypes

    return ctypes.windll.user32.FindWindowW(None, "Roblox") or None


def is_running():
    if not IS_WINDOWS:
        return True
    return _hwnd() is not None


def client_rect():
    """(left, top, width, height) of the Roblox client area in screen pixels."""
    if not IS_WINDOWS:
        import pyautogui

        width, height = pyautogui.size()
        return (0, 0, width, height)

    import ctypes
    from ctypes import wintypes

    hwnd = _hwnd()
    if not hwnd:
        return None
    rect = wintypes.RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
    origin = wintypes.POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(origin))
    if rect.right <= 0 or rect.bottom <= 0:
        return None
    return (origin.x, origin.y, rect.right, rect.bottom)


def dpi_aware():
    """Use real screen pixels everywhere. Without this, on a scaled display (125%, 150%) Tk works in
    scaled pixels while screenshots use real ones, so a dragged box captures only part of the area.
    Must run before the first Tk window."""
    if not IS_WINDOWS:
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per monitor (Windows 8.1+)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def keep_awake(on):
    """While a run is going, stop Windows sleeping or turning the screen off (screenshots of an off
    screen are black). keep_awake(False) gives normal sleep back."""
    if not IS_WINDOWS:
        return
    import ctypes

    continuous, system, display = 0x80000000, 0x00000001, 0x00000002
    ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system | display if on else 0))


def focus():
    if not IS_WINDOWS:
        return
    import ctypes

    hwnd = _hwnd()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE keeps strat coordinates consistent
        ctypes.windll.user32.SetForegroundWindow(hwnd)


def kill():
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/f", "/im", ROBLOX_EXE], capture_output=True)


def open_link(link):
    if IS_WINDOWS:
        import os

        os.startfile(link)
