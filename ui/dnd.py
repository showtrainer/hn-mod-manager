"""Let files be dropped from Explorer onto a Tk window (Windows only, standard library only).

Tk 8.6 has no drag and drop, so this subclasses the top-level window's message handler
and listens for WM_DROPFILES. Returns False (and does nothing) anywhere else.
"""
from __future__ import annotations

import sys
from typing import Callable

WM_DROPFILES = 0x0233
WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4


def enable_file_drop(widget, on_drop: Callable[[list[str]], None]) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32")

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = LRESULT
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragFinish.argtypes = [ctypes.c_void_p]

    widget.update_idletasks()
    hwnd = user32.GetParent(widget.winfo_id()) or widget.winfo_id()  # Tk's outer frame window

    # If this program runs as administrator, Windows blocks drops from a normal Explorer
    # unless these messages are allowed through.
    try:
        user32.ChangeWindowMessageFilterEx.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD,
                                                       ctypes.c_void_p]
        for msg in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
            user32.ChangeWindowMessageFilterEx(hwnd, msg, MSGFLT_ALLOW, None)
    except AttributeError:
        pass

    old_proc = None
    pending: list[list[str]] = []

    def poll():
        while pending:
            on_drop(pending.pop(0))
        state["after"] = widget.after(150, poll)

    def stop(event=None):
        if event is None or event.widget is widget:
            try:
                widget.after_cancel(state["after"])
            except Exception:
                pass
    state = {}

    def proc(h, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            files = []
            try:
                count = shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                for i in range(count):
                    length = shell32.DragQueryFileW(wparam, i, None, 0)
                    buf = ctypes.create_unicode_buffer(length + 1)
                    shell32.DragQueryFileW(wparam, i, buf, length + 1)
                    files.append(buf.value)
            finally:
                shell32.DragFinish(wparam)
            if files:
                # Never call Tk from here: this runs inside Tk's own event handling, and a nested
                # tkinter call crashes Python. The poller below picks the files up.
                pending.append(files)
            return 0
        return user32.CallWindowProcW(old_proc, h, msg, wparam, lparam)

    callback = WNDPROC(proc)
    old_proc = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
    if not old_proc:
        return False
    shell32.DragAcceptFiles(hwnd, True)
    widget._file_drop_refs = (callback, old_proc)  # keep the callback alive as long as the window
    state["after"] = widget.after(150, poll)
    widget.bind("<Destroy>", stop, add="+")
    return True
