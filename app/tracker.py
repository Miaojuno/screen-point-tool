import tkinter as tk
from tkinter import simpledialog
import threading
import time

from .utils import get_mouse_pos, get_screen_at, ui_scale


class TrackerWindow:
    def __init__(self, on_stop=None):
        self.on_stop = on_stop
        self.root = tk.Toplevel()
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.attributes('-alpha', 0.9)
        self.root.configure(bg='#0f0f1a')

        self.label = tk.Label(
            self.root,
            text='',
            bg='#0f0f1a',
            fg='#1de22c',
            font=('Consolas', 10),
            justify=tk.LEFT,
            padx=8,
            pady=6
        )
        self.label.pack()

        self.root.withdraw()
        self._running = False
        self._thread: threading.Thread | None = None

        self.root.bind('<Escape>', self._on_escape)

    def _on_escape(self, event=None):
        self.stop()
        if self.on_stop:
            self.on_stop()

    def bind_mouse(self, button_name: str, callback):
        event_map = {
            'left': '<Button-1>',
            'middle': '<Button-2>',
            'right': '<Button-3>',
        }
        event = event_map.get(button_name.lower())
        if event:
            self.root.bind(event, lambda e: callback(*get_mouse_pos()))

    def unbind_mouse(self, button_name: str):
        event_map = {
            'left': '<Button-1>',
            'middle': '<Button-2>',
            'right': '<Button-3>',
        }
        event = event_map.get(button_name.lower())
        if event:
            self.root.unbind(event)

    def start(self):
        if self._running:
            return
        self._running = True
        self.root.deiconify()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self.root.withdraw()

    def is_running(self) -> bool:
        return self._running

    def _loop(self):
        while self._running:
            try:
                x, y = get_mouse_pos()
                screen = get_screen_at(x, y)
                if screen:
                    rel_x = x - screen['x']
                    rel_y = y - screen['y']
                    xp = round(rel_x / screen['width'] * 100, 1) if screen['width'] > 0 else 0
                    yp = round(rel_y / screen['height'] * 100, 1) if screen['height'] > 0 else 0
                    text = (
                        f"X: {rel_x}  ({xp}%)\n"
                        f"Y: {rel_y}  ({yp}%)\n"
                        f"屏幕: [{screen['index']}] {screen['name']}"
                    )
                else:
                    text = f"X: {x}\nY: {y}"
                self.label.after(0, lambda t=text: self.label.config(text=t))
                self.root.after(0, lambda: self.root.geometry(f'+{x + 18}+{y + 18}'))
            except Exception:
                pass
            time.sleep(0.05)

    def ask_name(self, default_name: str) -> str | None:
        result = {'value': None}

        # Temporarily lower tracker so dialog can appear on top
        self.root.attributes('-topmost', False)
        self.root.lower()

        dlg = tk.Toplevel(self.root)
        dlg.title('收藏坐标')
        dlg.configure(bg='#1e1e2f')
        dlg.attributes('-topmost', True)
        dlg.resizable(False, False)
        dlg.geometry(f'{ui_scale(320)}x{ui_scale(140)}')

        # Center dialog on screen
        dlg.update_idletasks()
        sw = dlg.winfo_screenwidth()
        sh = dlg.winfo_screenheight()
        x = (sw - ui_scale(320)) // 2
        y = (sh - ui_scale(140)) // 2
        dlg.geometry(f'+{x}+{y}')

        tk.Label(
            dlg, text='请输入点位名称：',
            bg='#1e1e2f', fg='#e0e0e0',
            font=('Microsoft YaHei', 10)
        ).pack(pady=(14, 8))

        entry = tk.Entry(
            dlg, bg='#2a2a3f', fg='#e0e0e0',
            insertbackground='#e0e0e0',
            font=('Microsoft YaHei', 10), width=28,
            relief='solid', bd=1, highlightthickness=0
        )
        entry.pack(pady=4)
        entry.insert(0, default_name)
        entry.select_range(0, tk.END)
        entry.focus_set()

        btn_frame = tk.Frame(dlg, bg='#1e1e2f')
        btn_frame.pack(pady=(10, 0))

        def on_ok(event=None):
            result['value'] = entry.get()
            dlg.destroy()

        def on_cancel(event=None):
            dlg.destroy()

        ok_btn = tk.Button(
            btn_frame, text='确定', bg='#1de22c', fg='#000000',
            font=('Microsoft YaHei', 9), width=8, command=on_ok,
            relief='flat', cursor='hand2'
        )
        ok_btn.pack(side=tk.LEFT, padx=6)

        cancel_btn = tk.Button(
            btn_frame, text='取消', bg='#3a3a55', fg='#e0e0e0',
            font=('Microsoft YaHei', 9), width=8, command=on_cancel,
            relief='flat', cursor='hand2'
        )
        cancel_btn.pack(side=tk.LEFT, padx=6)

        dlg.bind('<Return>', on_ok)
        dlg.bind('<Escape>', on_cancel)
        dlg.lift()
        dlg.focus_force()
        dlg.wait_window()

        # Restore tracker topmost
        self.root.attributes('-topmost', True)
        self.root.lift()

        return result['value']
