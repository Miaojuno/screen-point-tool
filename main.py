import ctypes
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
import threading
import time

# Set DPI awareness so GetCursorPos and tkinter geometry use the same physical pixels
try:
    # Windows 10 1703+ (Per-Monitor DPI Aware v2)
    ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
except (AttributeError, OSError):
    try:
        # Windows 8.1+
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        # Windows Vista+
        ctypes.windll.user32.SetProcessDPIAware()

try:
    from pynput import keyboard
    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False

from app.main_window import MainWindow
from app.tracker import TrackerWindow
from app.bookmark_manager import BookmarkManager
from app.point_label import PointLabel
from app.config_manager import ConfigManager
from app.mask import MaskWindow
from app.signup_clicker import SignupClicker
from app.signup_ui import LockBadge, RoiPreview, SignupLogWindow
from app.utils import (get_mouse_pos, get_screen_at, parse_hotkey,
                       get_vk_code, is_key_pressed, set_window_topmost)

MOUSE_BTN_MAP = {
    '鼠标右键': 'right',
    '鼠标中键': 'middle',
    '鼠标左键': 'left',
    '右键': 'right',
    '中键': 'middle',
    '左键': 'left',
}


class App:
    def __init__(self):
        self.cfg = ConfigManager.get_instance()
        self.settings = self.cfg.get_settings()
        self.shortcuts = self.settings.get('shortcuts', {})
        self.point_style = self.settings.get('point_style', {})

        pos = (self.settings.get('window_x'), self.settings.get('window_y'))
        version = self.cfg.get_version()

        self.main_win = MainWindow(
            on_toggle_tracker=self.handle_toggle_tracker,
            on_toggle_bookmark=self.handle_toggle_bookmark,
            on_settings=self.open_settings,
            on_move=self.handle_window_move,
            on_exit=self.handle_exit,
            initial_pos=pos,
            version=version
        )

        self.tracker = TrackerWindow(on_stop=self.handle_tracker_stopped)
        self.mask = MaskWindow(self.main_win.root)

        self._current_group_id = None

        self.bookmark_mgr = BookmarkManager(
            self.main_win.root,
            self.cfg,
            on_goto=self.handle_goto_point,
            on_toggle_visible=self.handle_toggle_visible,
            on_delete=self.handle_delete_point,
            on_rename_group=self.handle_rename_group,
            on_add_group=self.handle_add_group,
            on_delete_group=self.handle_delete_group,
            on_group_changed=self.handle_group_changed
        )
        self.bookmark_mgr.build_ui(self.main_win.get_dropdown_frame())
        self.main_win.show_dropdown()
        self.bookmark_mgr.show()

        self.labels: dict[str, PointLabel] = {}
        self._load_labels()

        self._hover_check_id = None
        self._start_global_hover_check()

        self._hotkey_listener = None
        self._mouse_listener = None
        self._setup_hotkeys()

        # Auto-click state
        self._auto_click_active = False
        self._auto_click_thread = None
        self._auto_click_stop_event = threading.Event()

        # 报名连点（识图判定）——独立功能，不影响上面的鼠标连点
        self._signup_badge = None
        self.signup_log = SignupLogWindow(self.main_win.root)
        self.roi_preview = RoiPreview(self.main_win.root)
        self.signup_clicker = SignupClicker(
            get_config=self._get_signup_config,
            emit=self.signup_log.append,
            dispatch=lambda fn: self.main_win.root.after(0, fn),
            on_run_start=self._on_signup_run_start,
            on_run_stop=self._on_signup_run_stop
        )

    def _load_labels(self):
        for pt in self.cfg.get_points():
            if pt.get('visible', True):
                self._create_label(pt)

    def _create_label(self, pt):
        lbl = PointLabel(
            self.main_win.root, pt,
            style=self.point_style,
            on_update=self.cfg.update_point
        )
        self.labels[pt['id']] = lbl
        lbl.show()

    def _destroy_label(self, pid):
        lbl = self.labels.pop(pid, None)
        if lbl:
            lbl.destroy()

    def _update_label_visibility(self, pid, visible):
        lbl = self.labels.get(pid)
        if visible:
            if not lbl:
                pt = self._find_point(pid)
                if pt:
                    self._create_label(pt)
            else:
                lbl.show()
        else:
            if lbl:
                lbl.hide()

    def _find_point(self, pid):
        for pt in self.cfg.get_points():
            if pt['id'] == pid:
                return pt
        return None

    def _stop_tracker(self):
        if self.tracker.is_running():
            self.tracker.stop()
            self.mask.hide()
            self.main_win.set_tracker_active(False)

    def handle_tracker_stopped(self):
        self.main_win.set_tracker_active(False)

    def handle_window_move(self, x, y):
        self.cfg.update_settings({'window_x': x, 'window_y': y})

    def handle_exit(self):
        # Cleanup before exit
        if self._hover_check_id:
            self.main_win.root.after_cancel(self._hover_check_id)
        if self._hotkey_listener:
            self._hotkey_listener.stop()
        if self._mouse_listener:
            self._mouse_listener.stop()
        self._stop_auto_click()
        self.signup_clicker.dispose()
        if self._signup_badge:
            self._signup_badge.close()
            self._signup_badge = None
        self.roi_preview.destroy()
        self.mask.destroy()

    def _start_auto_click(self):
        if self._auto_click_active:
            return
        self._auto_click_active = True
        self._auto_click_stop_event.clear()
        self.main_win.set_auto_click_active(True)

        auto_click_cfg = self.cfg.get_settings().get('auto_click', {})
        interval_ms = auto_click_cfg.get('interval', 100)

        def click_loop():
            while not self._auto_click_stop_event.is_set():
                try:
                    # Perform mouse click at current position
                    ctypes.windll.user32.mouse_event(2, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
                    ctypes.windll.user32.mouse_event(4, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
                except Exception:
                    pass
                self._auto_click_stop_event.wait(interval_ms / 1000.0)

        self._auto_click_thread = threading.Thread(target=click_loop, daemon=True)
        self._auto_click_thread.start()

    def _stop_auto_click(self):
        if not self._auto_click_active:
            return
        self._auto_click_active = False
        self._auto_click_stop_event.set()
        self.main_win.set_auto_click_active(False)

    # ------------------------------------------------------------------ 报名连点

    def _get_signup_config(self) -> dict:
        return self.cfg.get_settings().get('signup_clicker') or {}

    def handle_signup_sample(self):
        """把鼠标当前所在位置的按钮文字形状采为基准并持久化。"""
        x, y = get_mouse_pos()
        self.signup_log.show((x, y))
        self.signup_log.set_status('取样中…', '#ffb45c')
        # 预览框先收起，避免被抓进取样画面
        self.roi_preview.hide()
        base = self.signup_clicker.sample(x, y)

        cfg = self._get_signup_config()
        w = int((base or {}).get('roi_w') or cfg.get('roi_w', 150))
        h = int((base or {}).get('roi_h') or cfg.get('roi_h', 44))
        # 取样结束后闪现取样范围，方便判断框得是否合理
        self.roi_preview.flash(x, y, w, h)

        if not base:
            self.signup_log.set_status('取样失败，请查看日志', '#ff5f5f')
            return

        block = dict(cfg)
        block['baseline'] = base
        self.cfg.update_settings({'signup_clicker': block})
        self.signup_log.set_status(
            f'基准已保存：文字宽 {base["width"]}px / 高 {base["height"]}px，可以开始连点', '#1de22c'
        )

    def handle_signup_start(self):
        x, y = get_mouse_pos()
        if self.signup_clicker.is_running:
            return
        self.roi_preview.hide()          # 启动前的校验抓屏不能被预览框污染
        self.signup_log.show((x, y))
        if not self.signup_clicker.start(x, y):
            self.signup_log.set_status('启动失败，请查看日志', '#ff5f5f')

    def handle_signup_stop(self):
        if self.signup_clicker.stop('手动停止'):
            self.signup_log.set_status('手动停止中…', '#ffb45c')

    def _on_signup_run_start(self, x, y, snapshot_provider):
        if self._signup_badge:
            self._signup_badge.close()
        self._signup_badge = LockBadge(
            self.main_win.root, x, y, snapshot_provider=snapshot_provider
        )
        if self.signup_clicker.auto_baseline_used:
            self.signup_log.set_status(
                '⚠ 未取样基准，已按当前画面判定 —— 若此刻不是「报名」请立即按停止热键',
                '#ffb45c'
            )
        else:
            self.signup_log.set_status('运行中：每次点击前判定「报名」', '#1de22c')

    def _on_signup_run_stop(self):
        if self._signup_badge:
            self._signup_badge.close()
            self._signup_badge = None
        snap = self.signup_clicker.snapshot()
        self.signup_log.set_status(
            f'已停止：共点击 {snap.get("clicks", 0)} 次（详见日志）', '#ffb45c'
        )

    def _start_global_hover_check(self):
        self._hover_check_id = self.main_win.root.after(50, self._global_hover_check)

    def _global_hover_check(self):
        try:
            mx = self.main_win.root.winfo_pointerx()
            my = self.main_win.root.winfo_pointery()

            hovered_id = None
            for pl in self.labels.values():
                if not pl.is_visible():
                    continue

                rx = pl.root.winfo_rootx()
                ry = pl.root.winfo_rooty()
                rw = pl.root.winfo_width()
                rh = pl.root.winfo_height()
                cx = rx + rw // 2
                cy = ry + rh // 2

                size = pl.style.get('size', 10)
                threshold = size + 4
                dist = ((mx - cx) ** 2 + (my - cy) ** 2) ** 0.5

                if dist <= threshold:
                    hovered_id = pl.point_data['id']
                    if pl.root.winfo_viewable():
                        pl.show_hover()
                else:
                    if pl.hover_root.winfo_viewable():
                        pl.hide_hover()

            if hovered_id:
                self.bookmark_mgr.highlight_point(hovered_id)
            else:
                self.bookmark_mgr.unhighlight_point()
        except Exception:
            pass

        self._start_global_hover_check()

    def handle_toggle_tracker(self, active: bool):
        if active:
            self.mask.show()
            self.tracker.start()
        else:
            self.tracker.stop()
            self.mask.hide()

    def handle_toggle_bookmark(self):
        self.main_win.toggle_dropdown()
        if self.main_win.dropdown_frame.winfo_ismapped():
            self.bookmark_mgr.show()

    def handle_collect(self, x, y):
        screen = get_screen_at(x, y)
        if not screen:
            return

        self._stop_tracker()

        points = self.cfg.get_points()
        default_name = f'点位 {len(points) + 1}'
        name = self.tracker.ask_name(default_name)

        if not name or not name.strip():
            return

        pt = self.cfg.add_point(
            name=name.strip(),
            x=x,
            y=y,
            screen_index=screen['index'],
            screen_name=screen['name'],
            screen_width=screen['width'],
            screen_height=screen['height']
        )

        if pt.get('visible', True):
            self._create_label(pt)
            # Hide if current group filter doesn't match
            if self._current_group_id is not None and pt.get('group_id') != self._current_group_id:
                lbl = self.labels.get(pt['id'])
                if lbl:
                    lbl.hide()

        if self.main_win.is_dropdown_visible():
            self.bookmark_mgr.refresh()
            content_h = self.bookmark_mgr.compute_needed_height()
            self.main_win.update_dropdown_height(content_h)

    def handle_goto_point(self, pid):
        lbl = self.labels.get(pid)
        if lbl:
            lbl.flash()

    def handle_toggle_visible(self, pid, visible):
        self._update_label_visibility(pid, visible)

    def handle_delete_point(self, pid):
        self._destroy_label(pid)

    def handle_rename_group(self, gid, new_name):
        pass

    def handle_add_group(self, group):
        pass

    def handle_delete_group(self, gid):
        for pt in self.cfg.get_points():
            if pt.get('group_id') == gid:
                self._destroy_label(pt['id'])

    def handle_group_changed(self, gid):
        self._current_group_id = gid
        for pt in self.cfg.get_points():
            pid = pt['id']
            lbl = self.labels.get(pid)
            if gid is None or pt.get('group_id') == gid:
                if pt.get('visible', True):
                    if not lbl:
                        self._create_label(pt)
                    else:
                        lbl.show()
            else:
                if lbl:
                    lbl.hide()

    def open_settings(self):
        from tkinter import colorchooser

        win = tk.Toplevel(self.main_win.root)
        win.title('设置')
        win.geometry('420x640')
        win.configure(bg='#16162a')
        win.attributes('-topmost', True)
        win.transient(self.main_win.root)

        canvas = tk.Canvas(win, bg='#16162a', highlightthickness=0)
        scrollbar = ttk.Scrollbar(win, orient='vertical', command=canvas.yview)
        scroll_frame = tk.Frame(canvas, bg='#16162a')

        scroll_frame.bind(
            '<Configure>',
            lambda e: canvas.configure(scrollregion=canvas.bbox('all'))
        )
        canvas.create_window((0, 0), window=scroll_frame, anchor='nw', width=400)
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        def on_wheel(event):
            canvas.yview_scroll(int(-event.delta / 120), 'units')
        win.bind('<MouseWheel>', on_wheel)

        shortcuts = self.cfg.get_settings().get('shortcuts', {})
        style = self.cfg.get_settings().get('point_style', {})

        # Snapshot current style for cancel restore
        old_style = dict(self.point_style)

        tk.Label(
            scroll_frame, text='快捷键设置（可用逗号分隔多个）',
            bg='#16162a', fg='#e8e8f0',
            font=('Microsoft YaHei', 11, 'bold')
        ).pack(anchor='w', pady=(8, 4), padx=12)

        tk.Label(
            scroll_frame,
            text='鼠标按键可选：鼠标右键、鼠标中键、鼠标左键',
            bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 9)
        ).pack(anchor='w', pady=(0, 4), padx=12)

        def make_row(parent, label_text, key, default_val):
            row = tk.Frame(parent, bg='#16162a')
            row.pack(fill=tk.X, pady=3, padx=12)
            tk.Label(
                row, text=label_text, bg='#16162a', fg='#a0a0b8',
                font=('Microsoft YaHei', 9), width=16, anchor='e'
            ).pack(side=tk.LEFT)
            ent = tk.Entry(
                row, bg='#1e1e3a', fg='#e8e8f0',
                insertbackground='#e8e8f0',
                font=('Consolas', 9), width=24,
                relief='flat', highlightthickness=1,
                highlightcolor='#2a2a50', highlightbackground='#2a2a50'
            )
            ent.pack(side=tk.LEFT, padx=4)
            ent.insert(0, shortcuts.get(key, default_val))
            return ent

        entry1 = make_row(scroll_frame, '开启/关闭定位：', 'toggle_tracker', 'F6')
        entry2 = make_row(scroll_frame, '收藏坐标：', 'collect_point', 'Ctrl+Shift+C, 鼠标左键')
        entry3 = make_row(scroll_frame, '打开收藏菜单：', 'toggle_menu', 'F7')

        # Point style section
        tk.Label(
            scroll_frame, text='点位样式',
            bg='#16162a', fg='#e8e8f0',
            font=('Microsoft YaHei', 11, 'bold')
        ).pack(anchor='w', pady=(12, 4), padx=12)

        def apply_preview(*args):
            temp_style = {
                'type': 'scope',
                'size': int(var_size.get()),
                'color': color_var.get().strip(),
                'line_width': int(var_lw.get()),
                'alpha': round(float(var_alpha.get()), 2)
            }
            self.point_style = temp_style
            for pl in self.labels.values():
                pl.destroy()
            self.labels.clear()
            self._load_labels()

        def make_slider(parent, label_text, min_v, max_v, res, default_val):
            row = tk.Frame(parent, bg='#16162a')
            row.pack(fill=tk.X, pady=3, padx=12)
            tk.Label(
                row, text=label_text, bg='#16162a', fg='#a0a0b8',
                font=('Microsoft YaHei', 9), width=16, anchor='e'
            ).pack(side=tk.LEFT)
            val_var = tk.DoubleVar(value=default_val)
            scale = tk.Scale(
                row, from_=min_v, to=max_v, resolution=res,
                orient=tk.HORIZONTAL, variable=val_var,
                bg='#16162a', fg='#a0a0b8',
                troughcolor='#2a2a50', highlightthickness=0,
                length=160, showvalue=True,
                command=apply_preview
            )
            scale.pack(side=tk.LEFT, padx=4)
            return val_var

        var_size = make_slider(scroll_frame, '大小：', 4, 40, 1, style.get('size', 10))
        var_lw = make_slider(scroll_frame, '线宽：', 1, 10, 1, style.get('line_width', 2))
        var_alpha = make_slider(scroll_frame, '透明度：', 0.1, 1.0, 0.05, style.get('alpha', 1.0))

        # Color picker row
        row_color = tk.Frame(scroll_frame, bg='#16162a')
        row_color.pack(fill=tk.X, pady=3, padx=12)
        tk.Label(
            row_color, text='颜色：', bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 9), width=16, anchor='e'
        ).pack(side=tk.LEFT)
        color_var = tk.StringVar(value=style.get('color', '#1de22c'))
        color_preview = tk.Label(
            row_color, text='  ', bg=color_var.get(),
            font=('Consolas', 9), width=4, relief='solid', bd=1
        )
        color_preview.pack(side=tk.LEFT, padx=4)
        color_entry = tk.Entry(
            row_color, bg='#1e1e3a', fg='#e8e8f0',
            insertbackground='#e8e8f0',
            font=('Consolas', 9), width=16,
            textvariable=color_var,
            relief='flat', highlightthickness=1,
            highlightcolor='#2a2a50', highlightbackground='#2a2a50'
        )
        color_entry.pack(side=tk.LEFT, padx=4)

        def choose_color():
            c = colorchooser.askcolor(color=color_var.get(), title='选择颜色', parent=win)
            if c and c[1]:
                color_var.set(c[1])
                color_preview.config(bg=c[1])
                apply_preview()

        tk.Button(
            row_color, text='选择', bg='#2a2a50', fg='#e8e8f0',
            font=('Microsoft YaHei', 9), width=6, command=choose_color,
            relief='flat', cursor='hand2'
        ).pack(side=tk.LEFT, padx=4)

        def on_color_change(*args):
            color_preview.config(bg=color_var.get())
        color_var.trace_add('write', on_color_change)
        color_entry.bind('<KeyRelease>', apply_preview)

        # Auto-click section
        auto_click_cfg = self.cfg.get_settings().get('auto_click', {})

        tk.Label(
            scroll_frame, text='鼠标连点',
            bg='#16162a', fg='#e8e8f0',
            font=('Microsoft YaHei', 11, 'bold')
        ).pack(anchor='w', pady=(12, 4), padx=12)

        # Auto-click start key
        row_ac_start = tk.Frame(scroll_frame, bg='#16162a')
        row_ac_start.pack(fill=tk.X, pady=3, padx=12)
        tk.Label(
            row_ac_start, text='开启连点热键：', bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 9), width=16, anchor='e'
        ).pack(side=tk.LEFT)
        ac_start_entry = tk.Entry(
            row_ac_start, bg='#1e1e3a', fg='#e8e8f0',
            insertbackground='#e8e8f0',
            font=('Consolas', 9), width=24,
            relief='flat', highlightthickness=1,
            highlightcolor='#2a2a50', highlightbackground='#2a2a50'
        )
        ac_start_entry.pack(side=tk.LEFT, padx=4)
        ac_start_entry.insert(0, auto_click_cfg.get('start_key', 'F8'))

        # Auto-click stop key
        row_ac_stop = tk.Frame(scroll_frame, bg='#16162a')
        row_ac_stop.pack(fill=tk.X, pady=3, padx=12)
        tk.Label(
            row_ac_stop, text='关闭连点热键：', bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 9), width=16, anchor='e'
        ).pack(side=tk.LEFT)
        ac_stop_entry = tk.Entry(
            row_ac_stop, bg='#1e1e3a', fg='#e8e8f0',
            insertbackground='#e8e8f0',
            font=('Consolas', 9), width=24,
            relief='flat', highlightthickness=1,
            highlightcolor='#2a2a50', highlightbackground='#2a2a50'
        )
        ac_stop_entry.pack(side=tk.LEFT, padx=4)
        ac_stop_entry.insert(0, auto_click_cfg.get('stop_key', 'F9'))

        # Auto-click interval input
        row_ac_interval = tk.Frame(scroll_frame, bg='#16162a')
        row_ac_interval.pack(fill=tk.X, pady=3, padx=12)
        tk.Label(
            row_ac_interval, text='连点间隔(ms)：', bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 9), width=16, anchor='e'
        ).pack(side=tk.LEFT)
        ac_interval_entry = tk.Entry(
            row_ac_interval, bg='#1e1e3a', fg='#e8e8f0',
            insertbackground='#e8e8f0',
            font=('Consolas', 9), width=24,
            relief='flat', highlightthickness=1,
            highlightcolor='#2a2a50', highlightbackground='#2a2a50'
        )
        ac_interval_entry.pack(side=tk.LEFT, padx=4)
        ac_interval_entry.insert(0, str(auto_click_cfg.get('interval', 100)))

        # 报名连点（识图判定）section
        signup_cfg = self.cfg.get_settings().get('signup_clicker', {})

        tk.Label(
            scroll_frame, text='报名连点（识别按钮文字）',
            bg='#16162a', fg='#e8e8f0',
            font=('Microsoft YaHei', 11, 'bold')
        ).pack(anchor='w', pady=(12, 2), padx=12)

        tk.Label(
            scroll_frame,
            text='鼠标移到按钮上 → 取样热键保存「报名」基准 → 开始热键锁定并连点；'
                 '只有判定为「报名」时才点击，文字变化立即停止。',
            bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)

        def make_text_row(label_text, default_val):
            row = tk.Frame(scroll_frame, bg='#16162a')
            row.pack(fill=tk.X, pady=3, padx=12)
            tk.Label(
                row, text=label_text, bg='#16162a', fg='#a0a0b8',
                font=('Microsoft YaHei', 9), width=16, anchor='e'
            ).pack(side=tk.LEFT)
            ent = tk.Entry(
                row, bg='#1e1e3a', fg='#e8e8f0',
                insertbackground='#e8e8f0',
                font=('Consolas', 9), width=24,
                relief='flat', highlightthickness=1,
                highlightcolor='#2a2a50', highlightbackground='#2a2a50'
            )
            ent.pack(side=tk.LEFT, padx=4)
            ent.insert(0, str(default_val))
            return ent

        sc_sample = make_text_row('取样基准热键：', signup_cfg.get('sample_key', 'Ctrl+F10'))
        sc_start = make_text_row('开始连点热键：', signup_cfg.get('start_key', 'F10'))
        sc_stop = make_text_row('停止连点热键：', signup_cfg.get('stop_key', 'F11'))
        sc_interval = make_text_row('判断间隔(ms)：', signup_cfg.get('interval', 100))
        sc_sim = make_text_row('相似度阈值(0~1)：', signup_cfg.get('similarity', 0.75))
        sc_roi = make_text_row(
            '取样框(宽x高)：',
            f"{signup_cfg.get('roi_w', 150)}x{signup_cfg.get('roi_h', 44)}"
        )
        tk.Label(
            scroll_frame,
            text='※ 按取样热键时会在鼠标位置闪现一次取样范围，可据此判断取样框是否合理；'
                 '尺寸改动后需重新取样才生效。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)

        btn_frame = tk.Frame(scroll_frame, bg='#16162a')
        btn_frame.pack(fill=tk.X, pady=(12, 8), padx=12)

        def save():
            new_shortcuts = {
                'toggle_tracker': entry1.get().strip(),
                'collect_point': entry2.get().strip(),
                'toggle_menu': entry3.get().strip()
            }
            new_style = {
                'type': 'scope',
                'size': int(var_size.get()),
                'color': color_var.get().strip(),
                'line_width': int(var_lw.get()),
                'alpha': round(float(var_alpha.get()), 2)
            }
            new_auto_click = {
                'start_key': ac_start_entry.get().strip(),
                'stop_key': ac_stop_entry.get().strip(),
                'interval': int(ac_interval_entry.get().strip() or '100')
            }

            try:
                roi_text = (sc_roi.get().strip().lower()
                            .replace('*', 'x').replace('×', 'x').replace(' ', ''))
                roi_parts = [p for p in roi_text.split('x') if p]
                roi_w = max(40, int(roi_parts[0]))
                roi_h = max(16, int(roi_parts[1])) if len(roi_parts) > 1 else 44
                new_signup = dict(self.cfg.get_settings().get('signup_clicker') or {})
                new_signup.update({
                    'sample_key': sc_sample.get().strip() or 'Ctrl+F10',
                    'start_key': sc_start.get().strip() or 'F10',
                    'stop_key': sc_stop.get().strip() or 'F11',
                    'interval': max(20, int(sc_interval.get().strip() or '100')),
                    'similarity': min(0.99, max(0.10, float(sc_sim.get().strip() or '0.75'))),
                    'roi_w': roi_w,
                    'roi_h': roi_h,
                })
                new_signup.pop('max_seconds', None)
            except (ValueError, IndexError):
                messagebox.showwarning(
                    '参数格式错误',
                    '报名连点参数填写有误：\n'
                    '· 取样框请写成 150x44\n'
                    '· 判断间隔请填整数\n'
                    '· 相似度阈值请填 0~1 的小数',
                    parent=win
                )
                return

            self.cfg.update_settings({
                'shortcuts': new_shortcuts,
                'point_style': new_style,
                'auto_click': new_auto_click,
                'signup_clicker': new_signup
            })
            self.cfg.save()
            self.shortcuts = new_shortcuts
            self.point_style = new_style
            self._setup_hotkeys()
            # Restart auto-click with new interval if running
            if self._auto_click_active:
                self._stop_auto_click()
                self._start_auto_click()
            win.destroy()

        def cancel():
            self.point_style = old_style
            for pl in self.labels.values():
                pl.destroy()
            self.labels.clear()
            self._load_labels()
            win.destroy()

        tk.Button(
            btn_frame, text='保存', bg='#1de22c', fg='#000000',
            font=('Microsoft YaHei', 9), width=8, command=save,
            relief='flat', cursor='hand2'
        ).pack(side=tk.RIGHT, padx=4)
        tk.Button(
            btn_frame, text='取消', bg='#2a2a50', fg='#e8e8f0',
            font=('Microsoft YaHei', 9), width=8, command=cancel,
            relief='flat', cursor='hand2'
        ).pack(side=tk.RIGHT)

    def _setup_hotkeys(self):
        shortcuts = self.cfg.get_settings().get('shortcuts', {})
        self._hotkey_map = {}
        for action, hotkey_str in shortcuts.items():
            for single_hotkey in [s.strip() for s in hotkey_str.split(',')]:
                if not single_hotkey:
                    continue
                if single_hotkey.lower() in MOUSE_BTN_MAP or single_hotkey.lower().startswith('鼠标'):
                    continue
                mods, key = parse_hotkey(single_hotkey)
                vk = get_vk_code(key)
                if vk:
                    self._hotkey_map.setdefault(action, []).append((mods, vk))

        # Register auto-click hotkeys
        auto_click_cfg = self.cfg.get_settings().get('auto_click', {})
        start_key_str = auto_click_cfg.get('start_key', 'F8')
        stop_key_str = auto_click_cfg.get('stop_key', 'F9')
        if start_key_str:
            mods, key = parse_hotkey(start_key_str)
            vk = get_vk_code(key)
            if vk:
                self._hotkey_map.setdefault('start_auto_click', []).append((mods, vk))
        if stop_key_str:
            mods, key = parse_hotkey(stop_key_str)
            vk = get_vk_code(key)
            if vk:
                self._hotkey_map.setdefault('stop_auto_click', []).append((mods, vk))

        # Register signup-clicker hotkeys
        signup_cfg = self.cfg.get_settings().get('signup_clicker', {})
        for action, key_name, default_key in (
            ('sample_signup', 'sample_key', 'Ctrl+F10'),
            ('start_signup', 'start_key', 'F10'),
            ('stop_signup', 'stop_key', 'F11'),
        ):
            hotkey_str = signup_cfg.get(key_name, default_key)
            if not hotkey_str:
                continue
            mods, key = parse_hotkey(hotkey_str)
            vk = get_vk_code(key)
            if vk:
                self._hotkey_map.setdefault(action, []).append((mods, vk))

        if not HAS_PYNPUT:
            self._fallback_hotkey_thread()
            return

        if self._hotkey_listener:
            self._hotkey_listener.stop()
            self._hotkey_listener = None
        if self._mouse_listener:
            self._mouse_listener.stop()
            self._mouse_listener = None

        from pynput import mouse

        def on_press(key):
            try:
                if key == keyboard.Key.esc or (hasattr(key, 'vk') and key.vk == 27):
                    if self.tracker.is_running():
                        self.main_win.root.after(0, self._stop_tracker)
                    if self.signup_clicker.is_running:
                        self.main_win.root.after(0, self.handle_signup_stop)
                    return

                for action, hotkeys in self._hotkey_map.items():
                    for mods, target_vk in hotkeys:
                        if self._match_hotkey(mods, target_vk):
                            if action == 'toggle_tracker':
                                self.main_win.root.after(0, self.main_win._toggle_tracker)
                            elif action == 'collect_point':
                                if self.tracker.is_running():
                                    x, y = get_mouse_pos()
                                    self.main_win.root.after(0, lambda: self.handle_collect(x, y))
                            elif action == 'toggle_menu':
                                self.main_win.root.after(0, self.handle_toggle_bookmark)
                            elif action == 'start_auto_click':
                                if not self._auto_click_active:
                                    self.main_win.root.after(0, self._start_auto_click)
                            elif action == 'stop_auto_click':
                                if self._auto_click_active:
                                    self.main_win.root.after(0, self._stop_auto_click)
                            elif action == 'sample_signup':
                                self.main_win.root.after(0, self.handle_signup_sample)
                            elif action == 'start_signup':
                                if not self.signup_clicker.is_running:
                                    self.main_win.root.after(0, self.handle_signup_start)
                            elif action == 'stop_signup':
                                if self.signup_clicker.is_running:
                                    self.main_win.root.after(0, self.handle_signup_stop)
                            break
            except Exception:
                pass

        def on_click(x, y, button, pressed):
            try:
                if not pressed:
                    return
                if not self.tracker.is_running():
                    return
                collect_cfg = self.cfg.get_settings().get('shortcuts', {}).get('collect_point', '')
                for item in [s.strip() for s in collect_cfg.split(',')]:
                    mapped = MOUSE_BTN_MAP.get(item)
                    if mapped == 'right' and button == mouse.Button.right:
                        mx, my = get_mouse_pos()
                        self.main_win.root.after(0, lambda: self.handle_collect(mx, my))
                        return
                    if mapped == 'middle' and button == mouse.Button.middle:
                        mx, my = get_mouse_pos()
                        self.main_win.root.after(0, lambda: self.handle_collect(mx, my))
                        return
                    if mapped == 'left' and button == mouse.Button.left:
                        mx, my = get_mouse_pos()
                        self.main_win.root.after(0, lambda: self.handle_collect(mx, my))
                        return
            except Exception:
                pass

        self._hotkey_listener = keyboard.Listener(on_press=on_press)
        self._hotkey_listener.start()

        self._mouse_listener = mouse.Listener(on_click=on_click)
        self._mouse_listener.start()

    def _match_hotkey(self, mods, target_vk):
        ctrl_needed = 'ctrl' in mods
        shift_needed = 'shift' in mods
        alt_needed = 'alt' in mods

        ctrl_down = is_key_pressed(0x11)
        shift_down = is_key_pressed(0x10)
        alt_down = is_key_pressed(0x12)

        if ctrl_needed != ctrl_down:
            return False
        if shift_needed != shift_down:
            return False
        if alt_needed != alt_down:
            return False
        if not is_key_pressed(target_vk):
            return False
        return True

    def _fallback_hotkey_thread(self):
        def loop():
            prev_states = {}
            esc_was_pressed = False
            while True:
                try:
                    esc_pressed = is_key_pressed(0x1B)
                    if esc_pressed and not esc_was_pressed:
                        if self.tracker.is_running():
                            self.main_win.root.after(0, self._stop_tracker)
                        if self.signup_clicker.is_running:
                            self.main_win.root.after(0, self.handle_signup_stop)
                    esc_was_pressed = esc_pressed

                    for action, hotkeys in self._hotkey_map.items():
                        for mods, vk in hotkeys:
                            matched = self._match_hotkey(mods, vk)
                            prev = prev_states.get((action, mods, vk), False)
                            if matched and not prev:
                                if action == 'toggle_tracker':
                                    self.main_win.root.after(0, self.main_win._toggle_tracker)
                                elif action == 'collect_point':
                                    if self.tracker.is_running():
                                        x, y = get_mouse_pos()
                                        self.main_win.root.after(0, lambda: self.handle_collect(x, y))
                                elif action == 'toggle_menu':
                                    self.main_win.root.after(0, self.handle_toggle_bookmark)
                                elif action == 'start_auto_click':
                                    if not self._auto_click_active:
                                        self.main_win.root.after(0, self._start_auto_click)
                                elif action == 'stop_auto_click':
                                    if self._auto_click_active:
                                        self.main_win.root.after(0, self._stop_auto_click)
                                elif action == 'sample_signup':
                                    self.main_win.root.after(0, self.handle_signup_sample)
                                elif action == 'start_signup':
                                    if not self.signup_clicker.is_running:
                                        self.main_win.root.after(0, self.handle_signup_start)
                                elif action == 'stop_signup':
                                    if self.signup_clicker.is_running:
                                        self.main_win.root.after(0, self.handle_signup_stop)
                            prev_states[(action, mods, vk)] = matched
                except Exception:
                    pass
                time.sleep(0.05)

        t = threading.Thread(target=loop, daemon=True)
        t.start()

    def run(self):
        self.main_win.run()


if __name__ == '__main__':
    app = App()
    app.run()
