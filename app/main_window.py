import tkinter as tk
from .utils import set_window_topmost, get_screen_info, ui_scale


class Tooltip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip_window = None
        widget.bind('<Enter>', self.show)
        widget.bind('<Leave>', self.hide)

    def show(self, event=None):
        if self.tip_window or not self.text:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f'+{x}+{y}')
        tw.attributes('-topmost', True)
        label = tk.Label(
            tw, text=self.text, justify=tk.LEFT,
            background='#333333', foreground='#ffffff',
            relief=tk.SOLID, borderwidth=1,
            font=('Microsoft YaHei', 9)
        )
        label.pack(ipadx=4, ipady=2)

    def hide(self, event=None):
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


class MainWindow:
    def __init__(self, on_toggle_tracker=None, on_toggle_bookmark=None,
                 on_settings=None, on_move=None,
                 on_exit=None, initial_pos=None, version='1.2'):
        self.on_toggle_tracker = on_toggle_tracker
        self.on_toggle_bookmark = on_toggle_bookmark
        self.on_settings = on_settings
        self.on_move = on_move
        self.on_exit = on_exit

        self.root = tk.Tk()
        self.root.title('ScreenPointTool')
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.configure(bg='#333333')
        self.version = version

        x, y = self._resolve_pos(initial_pos)
        self._w, self._h = ui_scale(280), ui_scale(40)
        self.root.geometry(f'{self._w}x{self._h}+{x}+{y}')

        self._tracker_active = False

        self._build_ui()
        self._setup_drag()
        self._setup_context_menu()

    def _resolve_pos(self, initial_pos):
        if initial_pos and isinstance(initial_pos, (tuple, list)) and len(initial_pos) == 2:
            if initial_pos[0] is not None and initial_pos[1] is not None:
                return int(initial_pos[0]), int(initial_pos[1])

        screens = get_screen_info()
        if screens:
            primary = screens[0]
            for s in screens:
                if s['x'] == 0 and s['y'] == 0:
                    primary = s
                    break
            cx = primary['x'] + (primary['width'] - ui_scale(280)) // 2
            cy = primary['y'] + (primary['height'] - ui_scale(40)) // 2
            return cx, cy
        return 100, 100

    def _build_ui(self):
        self.frame = tk.Frame(self.root, bg='#333333', bd=1, relief='solid')
        self.frame.pack(fill=tk.X)

        self.title_label = tk.Label(
            self.frame,
            text=f' 屏幕坐标定位工具 v{self.version} ',
            bg='#333333',
            fg='#ffffff',
            font=('Microsoft YaHei', 10),
            padx=6
        )
        self.title_label.pack(side=tk.LEFT, fill=tk.Y)

        self._original_title = f' 屏幕坐标定位工具 v{self.version} '
        self._auto_click_title = ' ⚡ 连点中 '

        btn_style = {
            'bg': '#333333', 'fg': '#cccccc', 'font': ('Arial', 12),
            'width': 3, 'height': 1, 'bd': 0,
            'activebackground': '#555555',
            'activeforeground': '#ffffff'
        }

        self.tracker_btn = tk.Button(
            self.frame, text='➤', **btn_style,
            command=self._toggle_tracker
        )
        self.tracker_btn.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.menu_btn = tk.Button(
            self.frame, text='▼', **btn_style,
            command=self._toggle_bookmark
        )
        self.menu_btn.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Small icon buttons for settings and exit
        icon_style = {
            'bg': '#333333', 'fg': '#cccccc', 'font': ('Arial', 10),
            'width': 2, 'height': 1, 'bd': 0,
            'activebackground': '#555555',
            'activeforeground': '#ffffff'
        }

        self.settings_btn = tk.Button(
            self.frame, text='⚙', **icon_style,
            command=self._open_settings
        )
        self.settings_btn.pack(side=tk.LEFT, fill=tk.BOTH)

        self.exit_btn = tk.Button(
            self.frame, text='✕', **icon_style,
            command=self._confirm_exit
        )
        self.exit_btn.pack(side=tk.LEFT, fill=tk.BOTH)

        # Tooltips
        Tooltip(self.title_label, '按住拖动窗口')
        Tooltip(self.tracker_btn, '开启/关闭定位 (F6)')
        Tooltip(self.menu_btn, '展开/收起收藏菜单 (F7)')
        Tooltip(self.settings_btn, '打开设置')
        Tooltip(self.exit_btn, '退出程序')

        self.dropdown_frame = tk.Frame(self.root, bg='#2b2b2b', bd=1, relief='solid')

    def _setup_drag(self):
        self._dragging = False
        self._drag_start_x = 0
        self._drag_start_y = 0
        self._win_start_x = 0
        self._win_start_y = 0

        for widget in (self.frame, self.title_label):
            widget.bind('<Button-1>', self._start_drag)
            widget.bind('<B1-Motion>', self._on_drag)
            widget.bind('<ButtonRelease-1>', self._stop_drag)

    def _start_drag(self, event):
        self._dragging = True
        self._drag_start_x = event.x_root
        self._drag_start_y = event.y_root
        self._win_start_x = self.root.winfo_x()
        self._win_start_y = self.root.winfo_y()

    def _on_drag(self, event):
        if not self._dragging:
            return
        dx = event.x_root - self._drag_start_x
        dy = event.y_root - self._drag_start_y
        self.root.geometry(
            f'+{self._win_start_x + dx}+{self._win_start_y + dy}'
        )

    def _stop_drag(self, event):
        self._dragging = False
        if self.on_move:
            self.on_move(self.root.winfo_x(), self.root.winfo_y())

    def _setup_context_menu(self):
        # Right-click menu simplified (optional, kept for minimal use)
        self.context_menu = tk.Menu(
            self.root, tearoff=0, bg='#3c3c3c', fg='#ffffff',
            activebackground='#505050', activeforeground='#ffffff'
        )
        self.context_menu.add_command(label='退出', command=self._confirm_exit)
        self.root.bind('<Button-3>', self._show_context_menu)

    def _show_context_menu(self, event):
        self.context_menu.tk_popup(event.x_root, event.y_root)

    def _open_settings(self):
        if self.on_settings:
            self.on_settings()

    def _confirm_exit(self):
        import tkinter.messagebox as messagebox
        if messagebox.askyesno('确认退出', '确定要退出屏幕坐标定位工具吗？', parent=self.root):
            if self.on_exit:
                self.on_exit()
            self.root.destroy()

    def _toggle_tracker(self):
        self._tracker_active = not self._tracker_active
        color = '#4fc3f7' if self._tracker_active else '#cccccc'
        self.tracker_btn.config(fg=color)
        if self.on_toggle_tracker:
            self.on_toggle_tracker(self._tracker_active)

    def _toggle_bookmark(self):
        if self.on_toggle_bookmark:
            self.on_toggle_bookmark()

    def set_tracker_active(self, active: bool):
        self._tracker_active = active
        color = '#4fc3f7' if active else '#cccccc'
        self.tracker_btn.config(fg=color)

    def set_auto_click_active(self, active: bool):
        if active:
            self.title_label.config(text=self._auto_click_title, fg='#1de22c')
        else:
            self.title_label.config(text=self._original_title, fg='#ffffff')

    def get_dropdown_frame(self):
        return self.dropdown_frame

    def show_dropdown(self):
        self.dropdown_frame.pack(fill=tk.BOTH, expand=True)
        self.root.geometry(f'{self._w}x{ui_scale(240)}')

    def update_dropdown_height(self, content_height: int):
        if self.dropdown_frame.winfo_ismapped():
            height = min(ui_scale(600), max(ui_scale(140), self._h + content_height))
            self.root.geometry(f'{self._w}x{height}')

    def hide_dropdown(self):
        self.dropdown_frame.pack_forget()
        self.root.geometry(f'{self._w}x{self._h}')

    def toggle_dropdown(self):
        if self.dropdown_frame.winfo_ismapped():
            self.hide_dropdown()
        else:
            self.show_dropdown()

    def is_dropdown_visible(self):
        return self.dropdown_frame.winfo_ismapped()

    def run(self):
        self.root.mainloop()
