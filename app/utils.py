import ctypes
from ctypes import wintypes


class RECT(ctypes.Structure):
    _fields_ = [
        ('left', ctypes.c_long),
        ('top', ctypes.c_long),
        ('right', ctypes.c_long),
        ('bottom', ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', ctypes.c_ulong),
        ('rcMonitor', RECT),
        ('rcWork', RECT),
        ('dwFlags', ctypes.c_ulong),
    ]


def get_mouse_pos():
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def move_mouse(x: int, y: int) -> None:
    ctypes.windll.user32.SetCursorPos(x, y)


def get_screen_info():
    user32 = ctypes.windll.user32
    screens = []

    def _enum_proc(hMonitor, _hdcMonitor, _lprcMonitor, _dwData):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        user32.GetMonitorInfoW(hMonitor, ctypes.byref(mi))

        width = mi.rcMonitor.right - mi.rcMonitor.left
        height = mi.rcMonitor.bottom - mi.rcMonitor.top
        screens.append({
            'index': len(screens),
            'name': f'Display-{len(screens)}',
            'x': mi.rcMonitor.left,
            'y': mi.rcMonitor.top,
            'width': width,
            'height': height
        })
        return True

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.c_bool,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(RECT),
        ctypes.c_ulong
    )

    callback = MONITORENUMPROC(_enum_proc)
    user32.EnumDisplayMonitors(0, 0, callback, 0)

    if not screens:
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
        screens.append({
            'index': 0,
            'name': 'Primary',
            'x': 0,
            'y': 0,
            'width': width,
            'height': height
        })

    return screens


def get_screen_at(x: int, y: int):
    screens = get_screen_info()
    for s in screens:
        if s['x'] <= x < s['x'] + s['width'] and s['y'] <= y < s['y'] + s['height']:
            return s
    return screens[0] if screens else None


def is_key_pressed(vk_code: int) -> bool:
    return ctypes.windll.user32.GetAsyncKeyState(vk_code) & 0x8000 != 0


def parse_hotkey(hotkey_str: str):
    parts = hotkey_str.replace(' ', '').split('+')
    modifiers = []
    key = None
    for p in parts:
        up = p.upper()
        if up in ('CTRL', 'CONTROL'):
            modifiers.append('ctrl')
        elif up in ('SHIFT',):
            modifiers.append('shift')
        elif up in ('ALT',):
            modifiers.append('alt')
        elif up in ('WIN', 'WINDOWS', 'COMMAND', 'CMD'):
            modifiers.append('win')
        else:
            key = p
    return modifiers, key


VK_MAP = {
    'F1': 0x70,
    'F2': 0x71,
    'F3': 0x72,
    'F4': 0x73,
    'F5': 0x74,
    'F6': 0x75,
    'F7': 0x76,
    'F8': 0x77,
    'F9': 0x78,
    'F10': 0x79,
    'F11': 0x7A,
    'F12': 0x7B,
    'ESC': 0x1B,
    'ESCAPE': 0x1B,
    'TAB': 0x09,
    'SPACE': 0x20,
    'ENTER': 0x0D,
    'RETURN': 0x0D,
    'BACKSPACE': 0x08,
    'BACK': 0x08,
    'DELETE': 0x2E,
    'DEL': 0x2E,
    'INSERT': 0x2D,
    'INS': 0x2D,
    'HOME': 0x24,
    'END': 0x23,
    'PAGEUP': 0x21,
    'PGUP': 0x21,
    'PAGEDOWN': 0x22,
    'PGDN': 0x22,
    'UP': 0x26,
    'DOWN': 0x28,
    'LEFT': 0x25,
    'RIGHT': 0x27,
    'CAPSLOCK': 0x14,
    'CAPS': 0x14,
    'NUMLOCK': 0x90,
    'SCROLLLOCK': 0x91,
    'SCRLOCK': 0x91,
    'PRINTSCREEN': 0x2C,
    'PRTSC': 0x2C,
    'PAUSE': 0x13,
    '0': 0x30,
    '1': 0x31,
    '2': 0x32,
    '3': 0x33,
    '4': 0x34,
    '5': 0x35,
    '6': 0x36,
    '7': 0x37,
    '8': 0x38,
    '9': 0x39,
    'A': 0x41,
    'B': 0x42,
    'C': 0x43,
    'D': 0x44,
    'E': 0x45,
    'F': 0x46,
    'G': 0x47,
    'H': 0x48,
    'I': 0x49,
    'J': 0x4A,
    'K': 0x4B,
    'L': 0x4C,
    'M': 0x4D,
    'N': 0x4E,
    'O': 0x4F,
    'P': 0x50,
    'Q': 0x51,
    'R': 0x52,
    'S': 0x53,
    'T': 0x54,
    'U': 0x55,
    'V': 0x56,
    'W': 0x57,
    'X': 0x58,
    'Y': 0x59,
    'Z': 0x5A,
}


def get_vk_code(key_str: str) -> int:
    up = key_str.upper()
    if up in VK_MAP:
        return VK_MAP[up]
    if len(key_str) == 1:
        return ord(key_str.upper())
    return 0


def make_window_click_through(hwnd):
    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    user32 = ctypes.windll.user32
    exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                          exstyle | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)


def set_window_topmost(hwnd, topmost=True):
    HWND_TOPMOST = -1
    HWND_NOTOPMOST = -2
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    ctypes.windll.user32.SetWindowPos(hwnd,
                                       HWND_TOPMOST if topmost else HWND_NOTOPMOST,
                                       0, 0, 0, 0,
                                       SWP_NOSIZE | SWP_NOMOVE)
