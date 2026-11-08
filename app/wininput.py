"""
@Description: Win32 鼠标注入与窗口信息查询（供报名连点 / 宣战连点共用）
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL('user32', use_last_error=True)

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
GA_ROOT = 2


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ('u',)
    _fields_ = [
        ('type', wintypes.DWORD),
        ('u', _INPUT_UNION),
    ]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int


def screen_size():
    """主显示器尺寸（物理像素）。"""
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def _window_title(hwnd) -> str:
    if not hwnd:
        return ''
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def foreground_window_title() -> str:
    return _window_title(user32.GetForegroundWindow())


def window_title_at(x: int, y: int) -> str:
    pt = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if not hwnd:
        return ''
    root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    return _window_title(root)


def send_left_click(x: int, y: int, hold_ms: int = 15) -> bool:
    """在指定坐标发送一次左键点击（按下/抬起间隔 hold_ms，避免被游戏 UI 丢弃）。"""
    user32.SetCursorPos(int(x), int(y))
    down = INPUT(type=INPUT_MOUSE,
                 u=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, 0)))
    up = INPUT(type=INPUT_MOUSE,
               u=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, 0)))

    sent = user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(max(1, int(hold_ms)) / 1000.0)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))

    if not sent:
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(max(1, int(hold_ms)) / 1000.0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        return False
    return True
