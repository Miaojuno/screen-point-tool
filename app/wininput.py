"""
@Description: Win32 鼠标/键盘注入与窗口信息查询（报名连点 / 宣战连点共用）
@Author: chenjiex
@Date: 2026-11-14
@Version: 1.1
"""

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL('user32', use_last_error=True)

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_RETURN = 0x0D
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


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT)]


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
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ULONG_PTR]
user32.keybd_event.restype = None
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL

kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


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


def foreground_hwnd():
    """当前前台窗口句柄（键盘消息只会送到前台窗口，回车前要用它做校验）。"""
    return user32.GetForegroundWindow()


def window_hwnd_at(x: int, y: int):
    """鼠标坐标下窗口的顶层句柄；取不到返回 0。"""
    pt = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if not hwnd:
        return 0
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def window_title_at(x: int, y: int) -> str:
    hwnd = window_hwnd_at(x, y)
    return _window_title(hwnd) if hwnd else ''


def activate_window(hwnd) -> bool:
    """尽量把窗口切到前台，返回是否成功。

    SetForegroundWindow 受"前台锁"限制：只有当前前台进程、或刚接收过输入的进程
    才能抢前台。连点刚注入过鼠标点击，通常一次就成功；失败时临时把自己的输入线程
    附加到前台窗口/目标窗口的输入队列再试，成功率明显更高，随后立即解除附加。
    """
    if not hwnd:
        return False
    try:
        if user32.SetForegroundWindow(hwnd):
            return True

        fg = user32.GetForegroundWindow()
        tid_cur = kernel32.GetCurrentThreadId()
        tids = []
        if fg:
            tids.append(user32.GetWindowThreadProcessId(fg, None))
        tids.append(user32.GetWindowThreadProcessId(hwnd, None))

        attached = []
        for tid in tids:
            if tid and tid != tid_cur and user32.AttachThreadInput(tid_cur, tid, True):
                attached.append(tid)
        try:
            user32.BringWindowToTop(hwnd)
            ok = bool(user32.SetForegroundWindow(hwnd))
        finally:
            for tid in attached:
                user32.AttachThreadInput(tid_cur, tid, False)
        return ok
    except Exception:
        return False


def send_key(vk: int, hold_ms: int = 20) -> bool:
    """向前台窗口发送一次按键（按下/抬起）。

    注意：键盘消息没有"坐标"，只会送进**当前前台窗口**。调用方必须先确认游戏
    在前台（foreground_hwnd / window_hwnd_at），否则回车会打进别的程序。
    """
    down = INPUT(type=INPUT_KEYBOARD,
                 u=_INPUT_UNION(ki=KEYBDINPUT(int(vk), 0, 0, 0, 0)))
    up = INPUT(type=INPUT_KEYBOARD,
               u=_INPUT_UNION(ki=KEYBDINPUT(int(vk), 0, KEYEVENTF_KEYUP, 0, 0)))

    sent = user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(max(1, int(hold_ms)) / 1000.0)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))

    if not sent:
        user32.keybd_event(int(vk), 0, 0, 0)
        time.sleep(max(1, int(hold_ms)) / 1000.0)
        user32.keybd_event(int(vk), 0, KEYEVENTF_KEYUP, 0)
        return False
    return True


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
