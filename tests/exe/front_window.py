"""A plain window that takes the foreground, for the live key tests: python front_window.py <title>

Started as administrator it is the kind of window that keeps the keyboard away from ordinary programs
(docs/adr/0008); started as an ordinary program it is the control. It prints "front" once Windows made it the active
window and stays until it is killed.
"""
import ctypes
import sys
from ctypes import wintypes


def main(title):
    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    window = user32.CreateWindowExW(0x8, "STATIC", title, 0x10CF0000, 200, 200, 500, 200, None, None, None, None)
    if not window:
        sys.exit(f"no window (error {ctypes.get_last_error()})")
    mine, told, msg = kernel32.GetCurrentThreadId(), False, wintypes.MSG()
    user32.SetTimer(window, 1, 200, None)
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        front = user32.GetForegroundWindow()
        if front == window:
            if not told:
                told = True
                print("front", flush=True)
        elif not told:
            # Windows lets only the active program hand the foreground on; joining its input queue counts as that.
            theirs = user32.GetWindowThreadProcessId(front, None) if front else 0
            joined = theirs and theirs != mine and user32.AttachThreadInput(mine, theirs, True)
            user32.BringWindowToTop(window)
            user32.SetForegroundWindow(window)
            if joined:
                user32.AttachThreadInput(mine, theirs, False)
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main(sys.argv[1])
