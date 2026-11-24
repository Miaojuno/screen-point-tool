import ctypes
import sys
import tkinter as tk
import traceback
from tkinter import ttk, simpledialog, messagebox
import threading
import time


def _set_dpi_aware() -> bool:
    """让整个进程使用"物理像素"坐标系：GetCursorPos / SetCursorPos / BitBlt / Tk 全部一致。

    关键坑：SetProcessDpiAwarenessContext 的参数是指针大小的句柄，必须显式声明
    argtypes=[c_void_p]。直接传 -4 会被 ctypes 按 32 位 int 截断，调用返回 FALSE
    （不抛异常，try/except 根本发现不了）。实测失败后进程处于 DPI-unaware 状态，
    系统会把 SetCursorPos 的坐标按屏幕缩放比例（如 125%）放大——表现为
    "抓屏采样在按钮上、点击却偏到别处"，而且所有连点功能都会中招。
    """
    u32 = ctypes.WinDLL('user32')
    try:
        fn = u32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = ctypes.c_bool
        if fn(ctypes.c_void_p(-4)):          # PER_MONITOR_AWARE_V2
            return True
    except AttributeError:
        pass
    try:
        sh = ctypes.WinDLL('shcore')
        sh.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        sh.SetProcessDpiAwareness.restype = ctypes.HRESULT
        if sh.SetProcessDpiAwareness(2) == 0:   # PER_MONITOR_DPI_AWARE
            return True
    except (AttributeError, OSError):
        pass
    try:
        if u32.SetProcessDPIAware():
            return True
    except Exception:
        pass
    return False


if not _set_dpi_aware():
    print('[警告] DPI 感知设置失败：屏幕缩放非 100% 时，点击坐标会出现系统性偏移',
          file=sys.stderr)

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
from app.declare_clicker import (DeclareClicker, PHASE_CONFIRM, PHASE_PRE,
                                 ROI_SIZES as DECLARE_ROI_SIZES)
from app.signup_clicker import SignupClicker
from app.signup_ui import LockBadge, RoiPreview, SignupLogWindow
from app.utils import (get_mouse_pos, get_screen_at, parse_hotkey,
                       get_vk_code, is_key_pressed, set_window_topmost,
                       ui_scale)

MOUSE_BTN_MAP = {
    '鼠标右键': 'right',
    '鼠标中键': 'middle',
    '鼠标左键': 'left',
    '右键': 'right',
    '中键': 'middle',
    '左键': 'left',
}

# 隐藏点位标记之后、开始抓屏之前等多久（秒）。撤掉窗口后 DWM 要再合成一两帧，
# 抓屏画面里才是干净的；取 80ms 约等于 60Hz 下留足 4 帧。
LABEL_HIDE_SETTLE = 0.08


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

        # 连点运行期间为 True：此时一律不显示点位标记（见 _suppress_labels）
        self._labels_suppressed = False
        self.labels: dict[str, PointLabel] = {}
        self._migrate_point_coords()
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

        # 宣战连点（在入口点位预连点 → OCR 读到「确认宣战」转确认 → 弹框后自动发送回车确认）
        self._declare_badge = None
        self.declare_log = SignupLogWindow(self.main_win.root, title='宣战连点日志')
        self.declare_clicker = DeclareClicker(
            get_config=self._get_declare_config,
            emit=self.declare_log.append,
            dispatch=lambda fn: self.main_win.root.after(0, fn),
            on_run_start=self._on_declare_run_start,
            on_run_stop=self._on_declare_run_stop
        )

        self._install_error_hook()

    def _install_error_hook(self):
        """把未捕获异常写进连点日志窗口，避免只在控制台一闪而过。"""

        def handle(exc_type, exc, tb):
            try:
                text = ''.join(traceback.format_exception(exc_type, exc, tb)).strip()
            except Exception:
                text = f'{exc_type} {exc}'
            one_line = ' | '.join(ln.strip() for ln in text.splitlines() if ln.strip())
            for log in (self.signup_log, self.declare_log):
                try:
                    log.append('stop', f'⚠ 内部异常：{one_line}')
                except Exception:
                    pass
            try:
                sys.stderr.write(text + '\n')
            except Exception:
                pass

        sys.excepthook = handle
        try:
            self.main_win.root.report_callback_exception = handle
        except Exception:
            pass

    def _load_labels(self):
        for pt in self.cfg.get_points():
            if pt.get('visible', True):
                self._create_label(pt)

    def _migrate_point_coords(self):
        """把历史点位坐标换算到当前（物理）屏幕坐标系。

        早期版本进程实际处于 DPI-unaware 状态，点位是在"被系统缩放过的逻辑
        坐标系"里记录的（screen_width 就是当时的逻辑宽度）。修复 DPI 感知后
        程序改用物理像素，这里按「当前屏宽 ÷ 记录时屏宽」整体换算一次，
        点位仍然落在原来的物理位置上；分辨率变化后再次启动也会自动适配。
        """
        try:
            cur_w = ctypes.windll.user32.GetSystemMetrics(0)
            cur_h = ctypes.windll.user32.GetSystemMetrics(1)
        except Exception:
            return
        if cur_w <= 0 or cur_h <= 0:
            return
        changed = False
        for pt in self.cfg.get_points():
            sw = pt.get('screen_width') or 0
            sh = pt.get('screen_height') or 0
            if sw <= 0 or sh <= 0:
                continue
            if abs(sw - cur_w) <= max(4, cur_w // 100):
                pt['screen_width'] = cur_w
                pt['screen_height'] = cur_h
                continue
            kx = cur_w / float(sw)
            ky = cur_h / float(sh)
            pt['x'] = int(round(pt.get('x', 0) * kx))
            pt['y'] = int(round(pt.get('y', 0) * ky))
            pt['screen_width'] = cur_w
            pt['screen_height'] = cur_h
            changed = True
        if changed:
            try:
                self.cfg.save()
            except Exception:
                pass

    def _create_label(self, pt):
        lbl = PointLabel(
            self.main_win.root, pt,
            style=self.point_style,
            on_update=self.cfg.update_point
        )
        self.labels[pt['id']] = lbl
        self._show_label(lbl)

    def _show_label(self, lbl):
        """显示点位标记；连点运行期间一律压住不显示（见 _suppress_labels）。"""
        if not self._labels_suppressed:
            lbl.show()

    def _suppress_labels(self, on: bool) -> None:
        """连点运行期间隐藏全部点位标记，结束后按"可见性 + 当前分组"恢复。

        标记是置顶的分层窗口，Win11 的 BitBlt(SRCCOPY) 会把它合成进抓屏画面：
        真实游戏的落盘图里，「确认宣战」正中就压着一道绿十字——同一次运行里小取样框
        只读出「认」「确认」；合成按钮上实测置信度也从 0.99 掉到 0.94~0.97。
        另外标记的不透明像素是真实窗口：鼠标压在上面时 WindowFromPoint 取到的是标记
        而不是游戏（宣战连点回车前的前台校验会校验错对象），落在标记线上的点击也
        会被标记吃掉。所以抓屏前先把标记全部撤掉；运行期间任何"显示标记"的入口
        都走 _show_label 被压住。
        """
        self._labels_suppressed = on
        if on:
            for lbl in self.labels.values():
                lbl.hide()
            time.sleep(LABEL_HIDE_SETTLE)
        else:
            self.handle_group_changed(self._current_group_id)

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
                self._show_label(lbl)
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
        self.declare_clicker.dispose()
        if self._declare_badge:
            self._declare_badge.close()
            self._declare_badge = None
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

    def handle_signup_start(self):
        x, y = get_mouse_pos()
        if self.signup_clicker.is_running:
            return
        if self.declare_clicker.is_running:
            self.signup_log.set_status('宣战连点正在运行，请先停止它', '#ff5f5f')
            self.signup_clicker.emit('warn', '宣战连点正在运行，已忽略本次报名连点启动')
            return
        self.roi_preview.hide()          # 取样抓屏不能被预览框污染
        self.signup_log.show((x, y))
        self._suppress_labels(True)      # 点位标记同样会被抓进取样框，运行期间隐藏
        try:
            started = self.signup_clicker.start(x, y)
        finally:
            if not self.signup_clicker.is_running:
                self._suppress_labels(False)     # 没跑起来（失败或异常）：立刻恢复标记
        if not started:
            self.signup_log.set_status('启动失败，请查看日志', '#ff5f5f')
            return
        # 注意：连点运行期间不再闪现取样范围预览框（RoiPreview）——它的边框
        # 恰好压在取样框边界上，Win11 下 BitBlt 会把这类分层窗口合成进画面，
        # 导致第二帧就误判"文字已变"而停止（详见 TextProbe 的边缘腐蚀说明）。

    def handle_signup_stop(self):
        if self.signup_clicker.stop('手动停止'):
            self.signup_log.set_status('手动停止中…', '#ffb45c')

    def _on_signup_run_start(self, x, y, snapshot_provider):
        if self._signup_badge:
            self._signup_badge.close()
        self._signup_badge = LockBadge(
            self.main_win.root, x, y, snapshot_provider=snapshot_provider
        )
        self.signup_log.set_status(
            '运行中：已按当前位置取样，每次点击前判定「报名」（Esc 停止）', '#1de22c')

    def _on_signup_run_stop(self):
        self._suppress_labels(False)     # 恢复点位标记
        if self._signup_badge:
            self._signup_badge.close()
            self._signup_badge = None
        snap = self.signup_clicker.snapshot()
        self.signup_log.set_status(
            f'已停止：共点击 {snap.get("clicks", 0)} 次（详见日志）', '#ffb45c'
        )

    # ------------------------------------------------------------- 宣战连点

    def _get_declare_config(self) -> dict:
        return self.cfg.get_settings().get('declare_clicker') or {}

    def handle_declare_start(self):
        """开始：鼠标在哪就以哪为点位（入口按钮，与「确认宣战」同一位置）。"""
        if self.declare_clicker.is_running:
            return
        if self.signup_clicker.is_running:
            self.declare_log.set_status('报名连点正在运行，请先停止它', '#ff5f5f')
            self.declare_clicker.emit('warn', '报名连点正在运行，已忽略本次宣战连点启动')
            return
        x, y = get_mouse_pos()
        self.declare_log.show((x, y))
        self.declare_log.set_status('启动中…', '#ffb45c')
        # 点位标记会被抓进取样框/检测带，而且鼠标压在标记上时取到的窗口句柄是标记
        # 而不是游戏（回车前的前台校验要用它）——必须先撤掉再启动。
        self._suppress_labels(True)
        try:
            started = self.declare_clicker.start(x, y)
        finally:
            if not self.declare_clicker.is_running:
                self._suppress_labels(False)     # 没跑起来（失败或异常）：立刻恢复标记
        if not started:
            self.declare_log.set_status('启动失败，请查看日志', '#ff5f5f')

    def handle_declare_stop(self):
        if self.declare_clicker.is_running:
            self.declare_clicker.stop('手动停止')
            self.declare_log.set_status('手动停止中…', '#ffb45c')

    def _on_declare_run_start(self, x, y, snapshot_provider):
        if self._declare_badge:
            self._declare_badge.close()
        self._declare_badge = LockBadge(
            self.main_win.root, x, y, snapshot_provider=snapshot_provider,
            title='宣战连点 · 预连点中',
            phase_titles={PHASE_PRE: '宣战连点 · 预连点中',
                          PHASE_CONFIRM: '宣战连点 · 等待弹框'},
            # 取样框最大能放大到 440x116，提示条要整个让出它的上半部分
            bottom_gap=DECLARE_ROI_SIZES[-1][1] // 2 + 8,
        )
        self.declare_log.set_status(
            '运行中：先预连点，宣战框弹出后连点「确认宣战」并等确认弹框（Esc 停止）',
            '#1de22c')

    def _on_declare_run_stop(self):
        self._suppress_labels(False)     # 恢复点位标记
        if self._declare_badge:
            self._declare_badge.close()
            self._declare_badge = None
        snap = self.declare_clicker.snapshot()
        self.declare_log.set_status(
            f'已结束：连点 {snap.get("clicks", 0)} 次（详见日志）', '#ffb45c'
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
                        self._show_label(lbl)
            else:
                if lbl:
                    lbl.hide()

    def open_settings(self):
        from tkinter import colorchooser

        win = tk.Toplevel(self.main_win.root)
        win.title('设置')
        win.geometry(f'{ui_scale(420)}x{ui_scale(640)}')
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
        canvas.create_window((0, 0), window=scroll_frame, anchor='nw', width=ui_scale(400))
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
            text='鼠标移到「报名」按钮上按开始热键即可：当场取样并锁定连点；'
                 '只有判定为「报名」时才点击，文字变化立即停止（停止按 Esc）。',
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

        sc_start = make_text_row('开始热键：', signup_cfg.get('start_key', 'F10'))
        sc_interval = make_text_row('判断间隔(ms)：', signup_cfg.get('interval', 100))
        sc_sim = make_text_row('相似度阈值(0~1)：', signup_cfg.get('similarity', 0.75))
        sc_roi_auto = make_text_row(
            '取样框自适应(开/关)：',
            '关' if signup_cfg.get('roi_auto') is False else '开'
        )
        sc_roi = make_text_row(
            '取样框(宽x高)：',
            f"{signup_cfg.get('roi_w', 110)}x{signup_cfg.get('roi_h', 30)}"
        )
        sc_ocr_judge = make_text_row(
            'OCR 每帧判定(开/关)：',
            '关' if signup_cfg.get('ocr_judge') is False else '开'
        )
        sc_ocr = make_text_row(
            'OCR 停止复核(开/关)：',
            '关' if signup_cfg.get('ocr_recheck') is False else '开'
        )
        sc_ocr_kw = make_text_row(
            'OCR 成功词(逗号分隔)：',
            ','.join(signup_cfg.get('ocr_success') or ['取消报名'])
        )
        tk.Label(
            scroll_frame,
            text='※ 取样框自适应（OCR 每帧判定开启时生效）：启动时从 80x22 逐级放大试探，'
                 '找到能完整读到「报名」且留有余量的尺寸，不同电脑无需手动调整；'
                 '报名成功后按钮文字变宽时会自动再放大确认。关闭后使用下方手动尺寸。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 按开始热键即当场取样并开始连点。手动取样框建议略大于按钮文字'
                 '（约为文字宽 1.5~2 倍、高 2 倍），过大易混入周边界面。'
                 '停止请按 Esc。尺寸改动后下次按开始热键即生效。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ OCR 每帧判定（推荐开启，需 pip install rapidocr_onnxruntime）：每帧直接'
                 '读按钮文字（约 10~15ms）——读到「报名」才点击、读到「取消报名」立即停止、'
                 '读不清跳过不点（连续 4 次失败停止）。不受按钮发光/悬停特效影响；'
                 '未装 OCR 或关闭时自动改用形状比对 + 停止时复核的旧方案。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ OCR 停止复核（仅形状比对模式生效）：形状判定文字已变时读一次按钮'
                 '文字——读到成功词确认停止并写入日志；明确读回「报名」则判定为干扰'
                 '误停、自动重新唤起继续连点（每轮上限 3 次，可改配置 ocr_rearm_max）；'
                 '读到「取消」类或读不清则维持停止，绝不冒险点击。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)

        # 宣战连点（预连点 → OCR 判定 → 回车确认）section
        declare_cfg = self.cfg.get_settings().get('declare_clicker', {})

        tk.Label(
            scroll_frame, text='宣战连点（预连点 + OCR 判定 + 弹框出现后自动按回车确认）',
            bg='#16162a', fg='#e8e8f0',
            font=('Microsoft YaHei', 11, 'bold')
        ).pack(anchor='w', pady=(12, 2), padx=12)

        tk.Label(
            scroll_frame,
            text='鼠标放到入口按钮上按开始热键即可（入口按钮和宣战框里的「确认宣战」'
                 '在屏幕同一位置，中途不用挪鼠标）。程序先在当前位置持续点击；'
                 '活动到时间后这一下点开宣战框，OCR 读到完整「确认宣战」就转为'
                 '只有读到才点；按钮上方出现确认弹框（读到「是否要确认宣战」）就'
                 '停止点击、直接发送回车（游戏里回车等价于点「是」），最后复核一次'
                 '是否成功，然后结束。运行期间屏幕上的点位标记会自动隐藏，结束后恢复。',
            bg='#16162a', fg='#a0a0b8',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)

        dc_start = make_text_row('开始热键：', declare_cfg.get('start_key', 'Ctrl+F11'))
        dc_interval = make_text_row('判断间隔(ms)：', declare_cfg.get('interval', 100))
        dc_blocks = make_text_row('弹框判定格数：', declare_cfg.get('min_blocks', 15))
        dc_band = make_text_row(
            '上方检测带(宽x高)：',
            f"{declare_cfg.get('band_w', 0.52)}x{declare_cfg.get('band_h', 0.42)}"
        )
        dc_roi = make_text_row(
            '按钮取样框(宽x高)：',
            f"{declare_cfg.get('roi_w', 150)}x{declare_cfg.get('roi_h', 44)}"
        )
        dc_ocr_judge = make_text_row(
            'OCR 每帧判定(开/关)：',
            '关' if declare_cfg.get('ocr_judge') is False else '开'
        )
        dc_ocr_kw = make_text_row(
            'OCR 目标词(逗号分隔)：',
            ','.join(declare_cfg.get('ocr_target') or ['确认宣战', '宣战'])
        )
        dc_ocr_ok = make_text_row(
            'OCR 成功词(逗号分隔)：',
            ','.join(declare_cfg.get('ocr_success') or ['取消宣战', '已宣战', '宣战成功'])
        )
        dc_ocr_dialog = make_text_row(
            'OCR 弹框关键词(逗号分隔)：',
            ','.join(declare_cfg.get('ocr_dialog') or ['是否要确认宣战', '是否确认宣战'])
        )
        dc_retry = make_text_row('回车重试次数：', declare_cfg.get('enter_retry', 3))

        tk.Label(
            scroll_frame,
            text='※ 弹框判定以 OCR 为准：按钮上方出现新画面只是"候选"，还必须 OCR 读到'
                 '「是否要确认宣战」这类确认语句才认定弹框（提示气泡、公告、面板动画'
                 '都不会再误触发）。读不到确认语句时继续连点，并在日志里说明读到了什么；'
                 '同一处干扰连续 3 次触发会把当前画面采纳为新基准（避免反复识别拖慢连点）。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 上方检测带支持两种写法：屏幕占比（如 0.52x0.42，推荐）或像素'
                 '（如 1000x420）。占比会自动适配不同分辨率/缩放——同一个配置在 1080p、'
                 '2K、4K 上都是"屏幕宽一半、高四成"，4K 下不会因为带子相对变小而盖不住'
                 '弹框；弹框判定格数也会随带子格数放大，避免高分屏上零散动画频繁触发复核。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 弹框确认改为「直接发送回车」：不再定位「是」再移动鼠标点击——'
                 '回车就是游戏默认选中的「是」，不受坐标准确性/DPI 偏移影响，'
                 '也不用管「是」在左还是右。回车只会送进前台窗口，发送前会校验'
                 '游戏是否在前台，必要时自动切回，切不回来就不发（不会打进别的程序）。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 成功复核（一次）：回车后比对检测带是否恢复（弹框关闭）+ OCR 读一次'
                 '按钮文字，任一给出成功信号即判定成功；弹框仍在则重发回车，'
                 '上限为上方「回车重试次数」。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 预连点阶段（需 OCR 每帧判定）：这一步读到什么都会照常点击——活动没到'
                 '时间时入口按钮点了没反应，到时间后这一下就点开宣战框。只有读到成功词'
                 '（如「取消宣战」/「已宣战」，说明已经宣战过，再点就危险了）才立即停止；'
                 '读到「取消」这类否决词、或读不清，则跳过不点（连续 4 次停止）。'
                 '读到完整「确认宣战」即说明宣战框已弹出，转入确认阶段——所以'
                 '「OCR 目标词」的第一项要填按钮的完整文字。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 确认阶段同样靠 OCR 每帧判定：读到目标词才点击、读到成功词立即停止、'
                 '读不清跳过不点（连续 4 次停止）；未装 OCR 时自动退回形状比对，'
                 '但形状认不出宣战框何时弹出，只能在宣战框已打开、鼠标停在'
                 '「确认宣战」上时启动（没有预连点阶段）。',
            bg='#16162a', fg='#5f5f78',
            font=('Microsoft YaHei', 8), wraplength=380, justify=tk.LEFT
        ).pack(anchor='w', pady=(0, 4), padx=12)
        tk.Label(
            scroll_frame,
            text='※ 按钮取样框是读点位文字的范围，默认 150x44（约为按钮文字的两倍大）。'
                 '文字顶到框边（可能把「确认宣战」截断）时会自动沿 196x54 → 440x116 '
                 '逐级放大，所以 2K/4K、高缩放下一般不用手动调；填得过小会把文字截断。',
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
                roi_h = max(16, int(roi_parts[1])) if len(roi_parts) > 1 else 30
                ocr_judge_on = (sc_ocr_judge.get().strip().lower()
                                not in ('关', 'off', 'false', '0', 'no', ''))
                roi_auto_on = (sc_roi_auto.get().strip().lower()
                               not in ('关', 'off', 'false', '0', 'no', ''))
                ocr_on = (sc_ocr.get().strip().lower()
                          not in ('关', 'off', 'false', '0', 'no', ''))
                ocr_kw = [s.strip() for s in
                          sc_ocr_kw.get().replace('，', ',').split(',') if s.strip()]
                new_signup = dict(self.cfg.get_settings().get('signup_clicker') or {})
                new_signup.update({
                    'start_key': sc_start.get().strip() or 'F10',
                    'interval': max(20, int(sc_interval.get().strip() or '100')),
                    'similarity': min(0.99, max(0.10, float(sc_sim.get().strip() or '0.75'))),
                    'roi_w': roi_w,
                    'roi_h': roi_h,
                    'roi_auto': roi_auto_on,
                    'ocr_judge': ocr_judge_on,
                    'ocr_recheck': ocr_on,
                    'ocr_success': ocr_kw or ['取消报名'],
                })
                for _k in ('sample_key', 'stop_key', 'baseline', 'max_seconds'):
                    new_signup.pop(_k, None)

                droi_text = (dc_roi.get().strip().lower()
                             .replace('*', 'x').replace('×', 'x').replace(' ', ''))
                droi_parts = [p for p in droi_text.split('x') if p]
                droi_w = max(40, int(droi_parts[0]))
                droi_h = max(16, int(droi_parts[1])) if len(droi_parts) > 1 else 44
                band_text = (dc_band.get().strip().lower()
                             .replace('*', 'x').replace('×', 'x').replace(' ', ''))
                band_parts = [float(p) for p in band_text.split('x') if p]

                def band_size(parts, idx, min_px, fallback):
                    """0~1 视为占屏幕比例（换分辨率自动缩放），大于 1 就是像素。"""
                    if idx >= len(parts):
                        return fallback
                    v = parts[idx]
                    return round(v, 3) if 0 < v <= 1 else max(min_px, int(v))

                band_w = band_size(band_parts, 0, 200, 0.52)
                band_h = band_size(band_parts, 1, 120, 0.42)
                dc_ocr_judge_on = (dc_ocr_judge.get().strip().lower()
                                   not in ('关', 'off', 'false', '0', 'no', ''))
                dc_ocr_target = [s.strip() for s in
                                 dc_ocr_kw.get().replace('，', ',').split(',') if s.strip()]
                dc_ocr_success = [s.strip() for s in
                                  dc_ocr_ok.get().replace('，', ',').split(',') if s.strip()]
                dc_ocr_dialog_kw = [s.strip() for s in
                                    dc_ocr_dialog.get().replace('，', ',').split(',')
                                    if s.strip()]
                new_declare = dict(self.cfg.get_settings().get('declare_clicker') or {})
                new_declare.update({
                    'start_key': dc_start.get().strip() or 'Ctrl+F11',
                    'interval': max(20, int(dc_interval.get().strip() or '100')),
                    'min_blocks': max(4, int(dc_blocks.get().strip() or '15')),
                    'band_w': band_w,
                    'band_h': band_h,
                    'roi_w': droi_w,
                    'roi_h': droi_h,
                    'ocr_judge': dc_ocr_judge_on,
                    'ocr_target': dc_ocr_target or ['确认宣战', '宣战'],
                    'ocr_success': dc_ocr_success or ['取消宣战', '已宣战', '宣战成功'],
                    'ocr_dialog': dc_ocr_dialog_kw or ['是否要确认宣战', '是否确认宣战'],
                    'enter_retry': max(1, int(dc_retry.get().strip() or '3')),
                })
                # 老版本遗留字段，统一清掉（roi_auto：宣战连点改为两阶段后不再在启动时
                # 自适应取样框，文字顶边时才逐级放大）
                for _k in ('sample_a_key', 'sample_b_key', 'stop_key', 'mode',
                           'patch_threshold', 'baseline_a', 'baseline_b', 'roi_auto'):
                    new_declare.pop(_k, None)
            except (ValueError, IndexError):
                messagebox.showwarning(
                    '参数格式错误',
                    '连点参数填写有误：\n'
                    '· 取样框请写成 150x44\n'
                    '· 判断间隔请填整数\n'
                    '· 相似度/弹框阈值请填 0~1 的小数',
                    parent=win
                )
                return

            self.cfg.update_settings({
                'shortcuts': new_shortcuts,
                'point_style': new_style,
                'auto_click': new_auto_click,
                'signup_clicker': new_signup,
                'declare_clicker': new_declare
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
            ('start_signup', 'start_key', 'F10'),
        ):
            hotkey_str = signup_cfg.get(key_name, default_key)
            if not hotkey_str:
                continue
            mods, key = parse_hotkey(hotkey_str)
            vk = get_vk_code(key)
            if vk:
                self._hotkey_map.setdefault(action, []).append((mods, vk))

        # Register declare-clicker hotkeys
        declare_cfg = self.cfg.get_settings().get('declare_clicker', {})
        for action, key_name, default_key in (
            ('start_declare', 'start_key', 'Ctrl+F11'),
        ):
            hotkey_str = declare_cfg.get(key_name, default_key)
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
                    if self.declare_clicker.is_running:
                        self.main_win.root.after(0, self.handle_declare_stop)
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
                            elif action == 'start_signup':
                                if not self.signup_clicker.is_running:
                                    self.main_win.root.after(0, self.handle_signup_start)
                            elif action == 'start_declare':
                                if not self.declare_clicker.is_running:
                                    self.main_win.root.after(0, self.handle_declare_start)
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
                        if self.declare_clicker.is_running:
                            self.main_win.root.after(0, self.handle_declare_stop)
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
                                elif action == 'start_signup':
                                    if not self.signup_clicker.is_running:
                                        self.main_win.root.after(0, self.handle_signup_start)
                                elif action == 'start_declare':
                                    if not self.declare_clicker.is_running:
                                        self.main_win.root.after(0, self.handle_declare_start)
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
