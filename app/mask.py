import tkinter as tk
from .utils import get_screen_info


class MaskWindow:
    def __init__(self, master):
        self.master = master
        self.windows: list[tk.Toplevel] = []
        self._build()

    def _build(self):
        screens = get_screen_info()
        for screen in screens:
            win = tk.Toplevel(self.master)
            win.overrideredirect(True)
            win.attributes('-topmost', True)
            win.attributes('-alpha', 0.2)
            win.configure(bg='#0f0f1a')
            win.geometry(f"{screen['width']}x{screen['height']}+{screen['x']}+{screen['y']}")
            win.withdraw()
            # Prevent interaction passing through
            win.bind('<Button>', lambda e: 'break')
            self.windows.append(win)

    def show(self):
        for win in self.windows:
            win.deiconify()
            win.lift()

    def hide(self):
        for win in self.windows:
            win.withdraw()

    def is_visible(self) -> bool:
        return any(win.winfo_viewable() for win in self.windows)

    def destroy(self):
        for win in self.windows:
            win.destroy()
        self.windows.clear()
