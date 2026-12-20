"""Small Win32 helpers shared by the Windows-only backends.

ctypes only: no new dependency, and nothing here is imported on other platforms
except for the shared tag constant (which is plain data).
"""

from __future__ import annotations

import ctypes
import sys

# Marks our own injected events in dwExtraInfo so the input hook can tell
# agent input from real user input, like Quartz's kCGEventSourceUserData tag.
OUR_TAG = 0x05C7D1FE

_DPI_AWARE = False


def ensure_dpi_aware() -> None:
    """Put the process in per-monitor DPI-aware mode (once).

    Display rects, cursor positions and mouse injection then all share the
    same physical virtual-screen pixel space instead of being virtualized by
    Windows at non-100% scaling.
    """
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # Windows 10 1703+ supports per-monitor awareness v2.
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_context and set_context(ctypes.c_void_p(-4)):
        _DPI_AWARE = True
        return

    # Earlier builds support v1. If the host already set a DPI mode, Windows
    # rejects changes. Verify that the current mode still gives physical pixels.
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    per_monitor = 2
    if shcore.SetProcessDpiAwareness(per_monitor) != 0:
        current = ctypes.c_int()
        if shcore.GetProcessDpiAwareness(None, ctypes.byref(current)) != 0 or current.value != per_monitor:
            raise RuntimeError("Per-monitor DPI awareness unavailable. Run Freefall in a fresh Python process.")
    _DPI_AWARE = True


def secure_desktop() -> bool:
    """Is Windows' permission prompt, or the lock screen, up? It has a desktop of
    its own: nobody else can see it or click there."""
    from ctypes import wintypes as w

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.OpenInputDesktop.restype, u.OpenInputDesktop.argtypes = w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]
    u.GetUserObjectInformationW.argtypes = [w.HANDLE, ctypes.c_int, w.LPWSTR, w.DWORD, ctypes.POINTER(w.DWORD)]
    u.CloseDesktop.argtypes = [w.HANDLE]
    desktop = u.OpenInputDesktop(0, False, 0x0001)  # read objects
    if not desktop:
        return True
    try:
        name = ctypes.create_unicode_buffer(64)
        ok = u.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(w.DWORD()))  # its name
        return bool(ok) and name.value != "Default"
    finally:
        u.CloseDesktop(desktop)


def runs_as_admin(pid: int) -> bool:
    """Is it a program with administrator rights while this one has none? Then
    Windows drops every click and key sent to it."""
    from ctypes import wintypes as w

    if ctypes.windll.shell32.IsUserAnAdmin():
        return False
    k, a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    a.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    process = k.OpenProcess(0x1000, False, pid)  # query limited information
    if not process:
        return ctypes.get_last_error() == 5  # access denied
    token = w.HANDLE()
    try:
        if not a.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # query
            return ctypes.get_last_error() == 5  # access denied: it ranks higher
        elevated = w.DWORD()
        a.GetTokenInformation(token, 20, ctypes.byref(elevated), 4, ctypes.byref(w.DWORD()))  # TokenElevation
        return bool(elevated.value)
    finally:
        if token:
            k.CloseHandle(token)
        k.CloseHandle(process)
