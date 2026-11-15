"""Native Windows system-tray icon for the background server.

Uses only ``ctypes`` and the Win32 API, so it adds no third-party
dependencies. The icon lives in the server process; closing the browser
window keeps LM Runner running in the notification area.

Menu: Open LM Runner, Open models folder, Quit LM Runner.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512

ID_OPEN = 1001
ID_MODELS = 1002
ID_QUIT = 1003


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("hWnd", ctypes.c_void_p),
        ("uID", ctypes.c_uint),
        ("uFlags", ctypes.c_uint),
        ("uCallbackMessage", ctypes.c_uint),
        ("hIcon", ctypes.c_void_p),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", ctypes.c_ulong),
        ("dwStateMask", ctypes.c_ulong),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", ctypes.c_uint),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", ctypes.c_ulong),
        ("guidItem", GUID),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", ctypes.c_ulong),
        ("pt", POINT),
        ("lPrivate", ctypes.c_ulong),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, ctypes.c_uint, WPARAM, LPARAM)


def _bind_win32() -> None:
    """Declare ctypes signatures once.

    Without argtypes ctypes passes Python ints as 32-bit C ints, which
    truncates 64-bit handles and overflows large LPARAM values inside a window
    procedure. Bind everything we call explicitly.
    """
    if getattr(_bind_win32, "_done", False):
        return
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = ctypes.c_ushort
    user32.CreateWindowExW.argtypes = [
        ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow.restype = ctypes.c_int
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, WPARAM, LPARAM]
    user32.PostMessageW.restype = ctypes.c_int
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.LoadImageW.argtypes = [
        ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.LoadIconW.restype = ctypes.c_void_p
    user32.CreatePopupMenu.restype = ctypes.c_void_p
    user32.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p]
    user32.AppendMenuW.restype = ctypes.c_int
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = ctypes.c_int
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.TrackPopupMenu.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [ctypes.c_void_p]
    user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    shell32.Shell_NotifyIconW.argtypes = [ctypes.c_uint, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = ctypes.c_int
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    _bind_win32._done = True


class TrayIcon:
    """A tiny hidden message window hosting a notification-area icon."""

    def __init__(
        self,
        *,
        title: str = "LM Runner",
        tooltip: str = "LM Runner — local AI server is running",
        icon_path: str | Path | None = None,
        on_open: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        on_models: Callable[[], None] | None = None,
    ) -> None:
        self.title = title
        self.tooltip = tooltip[:127]
        self.icon_path = str(icon_path) if icon_path else ""
        self.on_open = on_open
        self.on_quit = on_quit
        self.on_models = on_models

        self.hwnd: int | None = None
        self.hicon: int | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stopping = False
        self._nid = NOTIFYICONDATAW()
        self._wndproc_ref = None  # keep the callback alive

    # ------------------------------------------------------------------ public
    @property
    def supported(self) -> bool:
        return sys.platform == "win32"

    def start(self) -> bool:
        if not self.supported:
            return False
        if self._thread and self._thread.is_alive():
            return True
        self._thread = threading.Thread(target=self._run, name="lmr-tray", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        return self.hwnd is not None

    def stop(self) -> None:
        self._stopping = True
        if self.hwnd:
            try:
                ctypes.windll.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3.0)

    # ------------------------------------------------------------------- setup
    def _load_icon(self, hinstance: int) -> int:
        _bind_win32()
        user32 = ctypes.windll.user32
        if self.icon_path and Path(self.icon_path).exists():
            handle = user32.LoadImageW(
                None,
                self.icon_path,
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if handle:
                return int(handle)
        return int(user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION)) or 0)

    def _run(self) -> None:
        _bind_win32()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        hinstance = int(kernel32.GetModuleHandleW(None) or 0)
        class_name = f"LMRunnerTray_{os.getpid()}"

        def wndproc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_TRAYICON:
                    event = int(lparam) & 0xFFFF
                    if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        self._show_menu(hwnd)
                    elif event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                        self._invoke(self.on_open)
                    return 0
                if msg == WM_COMMAND:
                    command = int(wparam) & 0xFFFF
                    if command == ID_OPEN:
                        self._invoke(self.on_open)
                    elif command == ID_MODELS:
                        self._invoke(self.on_models)
                    elif command == ID_QUIT:
                        self._invoke(self.on_quit)
                        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    return 0
                if msg == WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    self._delete_icon()
                    user32.PostQuitMessage(0)
                    return 0
            except Exception:
                pass
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(wndproc)
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = ctypes.c_void_p(hinstance)
        wc.hIcon = ctypes.c_void_p(0)
        wc.hCursor = ctypes.c_void_p(0)
        wc.hbrBackground = ctypes.c_void_p(0)
        wc.lpszMenuName = None
        wc.lpszClassName = class_name

        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            # The class may already be registered from an earlier tray in this
            # process; that is fine. Continue and try to create the window.
            pass

        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            self.title,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            ctypes.c_void_p(hinstance),
            None,
        )
        if not hwnd:
            self._ready.set()
            return
        self.hwnd = int(hwnd)

        self.hicon = self._load_icon(hinstance)
        self._nid = NOTIFYICONDATAW()
        self._nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self._nid.hWnd = hwnd
        self._nid.uID = 1
        self._nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self._nid.uCallbackMessage = WM_TRAYICON
        self._nid.hIcon = ctypes.c_void_p(self.hicon)
        self._nid.szTip = self.tooltip
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)):
            # Some shells need a moment before they accept new icons.
            time.sleep(0.5)
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid))
        self._ready.set()

        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None

    # ------------------------------------------------------------------ menu
    def _show_menu(self, hwnd) -> None:
        _bind_win32()
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, ID_OPEN, "Open LM Runner")
            user32.AppendMenuW(menu, MF_STRING, ID_MODELS, "Open models folder")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit LM Runner")
            point = POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(
                menu,
                TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
                point.x,
                point.y,
                0,
                hwnd,
                None,
            )
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _delete_icon(self) -> None:
        try:
            _bind_win32()
            if self.hwnd:
                self._nid.hWnd = ctypes.c_void_p(self.hwnd)
                ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        except Exception:
            pass
        if self.hicon:
            try:
                ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(self.hicon))
            except Exception:
                pass
            self.hicon = None

    @staticmethod
    def _invoke(callback: Callable[[], None] | None) -> None:
        if not callback:
            return

        def runner():
            try:
                callback()
            except Exception:
                pass

        threading.Thread(target=runner, name="lmr-tray-action", daemon=True).start()


def default_icon_path() -> Path | None:
    try:
        from .desktop import ensure_icon

        path = ensure_icon()
        return path if path.exists() and path.stat().st_size > 1000 else None
    except Exception:
        return None
