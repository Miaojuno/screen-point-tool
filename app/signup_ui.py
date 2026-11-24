"""
@Description: 报名连点相关界面——鼠标锁定效果提示徽标 + 实时判定日志窗口
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import ctypes
import queue
import tkinter as tk
from ctypes import wintypes
from datetime import datetime
from tkinter import filedialog, ttk

from .utils import ui_scale

user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
user32.SetWindowLongW.restype = wintypes.LONG

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

TRANSPARENT_KEY = '#000001'          # 用作 -transparentcolor 的"空洞色"
COLOR_RUN = '#1de22c'
COLOR_STOP = '#ff5f5f'
COLOR_WARN = '#ffb45c'
COLOR_IDLE = '#8f8fa8'


def _apply_ex_style(root):
    """让窗口穿透点击且不抢焦点，避免挡住游戏按钮 / 抢走游戏焦点。

    注意：这里刻意不使用分层窗口（-transparentcolor / -alpha），
    实测分层窗口在部分显卡/远程环境会被渲染成纯黑块。
    """
    try:
        hwnd = root.winfo_id()
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            ex | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
    except Exception:
        pass


class LockBadge:
    """锁定状态提示：一个悬浮在锁定点上方的窄条，显示点击次数与实时相似度。"""

    W = 190
    H = 30
    BG = '#0d0d18'

    def __init__(self, master, x: int, y: int, snapshot_provider=None,
                 title='鼠标已锁定 · 连点中', bottom_gap=44, phase_titles=None):
        """
        bottom_gap：提示条底边与锁定点之间留多少像素。要盖住取样框的最大半高，
            否则提示条会被一起抓进取样框（宣战连点的取样框最大放大到 440x116）。
        phase_titles：{阶段: 标题}。快照里的 phase 变化时自动换标题（宣战连点用它
            区分"预连点中"和"等待弹框"）；不传则标题固定。
        """
        self._snapshot = snapshot_provider or (lambda: {})
        self._alive = True
        self._after_id = None
        self._bottom_gap = max(8, int(bottom_gap))
        self._phase_titles = dict(phase_titles or {})
        self._phase = None

        self.root = tk.Toplevel(master)
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.configure(bg=self.BG)
        self.root.update_idletasks()
        _apply_ex_style(self.root)

        self.canvas = tk.Canvas(
            self.root, width=self.W, height=self.H,
            bg=self.BG, highlightthickness=0
        )
        self.canvas.pack()

        self._box = self.canvas.create_rectangle(
            1, 1, self.W - 1, self.H - 1,
            fill=self.BG, outline=COLOR_RUN, width=1
        )
        self._dot = self.canvas.create_oval(10, 11, 20, 21, fill=COLOR_RUN, outline='')
        self._title = self.canvas.create_text(
            27, self.H // 2, text=title, anchor='w',
            fill='#e8e8f0', font=('Microsoft YaHei', 9, 'bold')
        )
        self._info = self.canvas.create_text(
            self.W - 10, self.H // 2, text='', anchor='e',
            fill='#9a9ab0', font=('Consolas', 9)
        )

        # 放在锁定点上方，下方留出 bottom_gap，避免遮挡取样框（否则会被一起抓进画面）
        px = max(0, x - self.W // 2)
        py = (y - self.H - self._bottom_gap
              if y > self.H + self._bottom_gap + 8 else y + 30)
        self.root.geometry(f'+{px}+{py}')
        self.root.update_idletasks()

        self._pulse_on = True
        self._poll()

    def _poll(self):
        if not self._alive:
            return
        try:
            snap = self._snapshot() or {}
            state = snap.get('state', 'idle')
            clicks = snap.get('clicks', 0)
            sim = snap.get('sim', 0.0)
            phase = snap.get('phase')
            if phase != self._phase:
                self._phase = phase
                text = self._phase_titles.get(phase)
                if text:
                    self.canvas.itemconfig(self._title, text=text)
            if phase == 'pre' and state in ('click', 'armed'):
                # 预连点阶段没有"像不像"可显示（读到什么都会点击），只报点击次数
                self.canvas.itemconfig(self._info, text=f'×{clicks}')
            elif state == 'unknown':
                self.canvas.itemconfig(self._info, text=f'×{clicks}  识别中')
            else:
                self.canvas.itemconfig(self._info, text=f'×{clicks}  {sim:.2f}')
            if state in ('click', 'armed'):
                if self._pulse_on:
                    self.canvas.itemconfig(self._dot, fill=COLOR_RUN)
                else:
                    self.canvas.itemconfig(self._dot, fill='#0b6b16')
                self._pulse_on = not self._pulse_on
        except tk.TclError:
            self._alive = False
            return
        except Exception:
            pass
        self._after_id = self.root.after(220, self._poll)

    def close(self):
        self._alive = False
        if self._after_id:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.root.destroy()
        except Exception:
            pass


class SignupLogWindow:
    """报名连点日志窗口：逐条记录每次判定的时间戳、相似度与判定结果。"""

    def __init__(self, master, title: str = '报名连点日志'):
        self.master = master
        self._queue = queue.Queue()
        self._alive = True
        self._after_id = None

        self.root = tk.Toplevel(master)
        self.root.title(title)
        self.root.configure(bg='#12121f')
        self.root.protocol('WM_DELETE_WINDOW', self.hide)

        w, h = ui_scale(700), ui_scale(430)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f'{w}x{h}+{max(0, sw - w - 24)}+{max(0, sh - h - 72)}')
        self.root.minsize(ui_scale(420), ui_scale(220))

        self.status = tk.Label(
            self.root, text='待机 · 按开始热键启动',
            bg='#12121f', fg=COLOR_IDLE,
            font=('Microsoft YaHei', 11, 'bold'), anchor='w', padx=12, pady=8
        )
        self.status.pack(fill=tk.X)

        body = tk.Frame(self.root, bg='#12121f')
        body.pack(fill=tk.BOTH, expand=True, padx=10)

        self.text = tk.Text(
            body, bg='#0b0b14', fg='#c8c8d8', insertbackground='#c8c8d8',
            font=('Consolas', 9), relief='flat', wrap='none', height=16
        )
        sb = ttk.Scrollbar(body, orient='vertical', command=self.text.yview)
        hb = ttk.Scrollbar(self.root, orient='horizontal', command=self.text.xview)
        self.text.configure(yscrollcommand=sb.set, xscrollcommand=hb.set)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.text.tag_config('info', foreground='#9a9ab0')
        self.text.tag_config('click', foreground='#1de22c')
        self.text.tag_config('warn', foreground=COLOR_WARN)
        self.text.tag_config('stop', foreground=COLOR_STOP)
        self.text.configure(state='disabled')

        footer = tk.Frame(self.root, bg='#12121f')
        footer.pack(fill=tk.X, padx=10, pady=8)
        tk.Label(
            footer, text='提示：每次判断均带毫秒时间戳，可直接保存用于排查',
            bg='#12121f', fg='#5f5f78', font=('Microsoft YaHei', 8)
        ).pack(side=tk.LEFT)

        tk.Button(
            footer, text='清空', bg='#2a2a50', fg='#e8e8f0', relief='flat',
            font=('Microsoft YaHei', 9), width=7, cursor='hand2', command=self.clear
        ).pack(side=tk.RIGHT, padx=4)
        tk.Button(
            footer, text='保存日志', bg='#2a2a50', fg='#e8e8f0', relief='flat',
            font=('Microsoft YaHei', 9), width=9, cursor='hand2', command=self.save
        ).pack(side=tk.RIGHT, padx=4)

        hb.pack(fill=tk.X, padx=10, pady=(0, 6))

        self.root.withdraw()
        self._after_id = self.root.after(80, self._drain)

    # ------------------------------------------------------------------ 对外

    def append(self, level: str, text: str) -> None:
        """线程安全：任意线程均可调用。"""
        self._queue.put((level, text))

    def set_status(self, text: str, color: str = COLOR_IDLE) -> None:
        try:
            self.status.config(text=text, fg=color)
        except tk.TclError:
            pass

    def show(self, avoid_point=None) -> None:
        """显示日志窗口；传入锁定点时自动挪到离它最远的屏幕角落，避免遮挡按钮。"""
        if avoid_point:
            self._place_avoid(*avoid_point)
        try:
            self.root.deiconify()
            self.root.attributes('-topmost', True)
            self.root.lift()
        except tk.TclError:
            pass

    def _place_avoid(self, x: int, y: int) -> None:
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            w = max(ui_scale(360), min(ui_scale(700), sw - 80))
            h = max(ui_scale(220), min(ui_scale(430), sh - 160))
            margin = ui_scale(24)
            corners = [
                (margin, margin),
                (sw - w - margin, margin),
                (margin, sh - h - 64),
                (sw - w - margin, sh - h - 64),
            ]
            cx, cy = x, y
            best = max(
                corners,
                key=lambda c: (c[0] + w / 2 - cx) ** 2 + (c[1] + h / 2 - cy) ** 2
            )
            self.root.geometry(f'{w}x{h}+{best[0]}+{best[1]}')
        except tk.TclError:
            pass

    def hide(self) -> None:
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ 内部

    def _drain(self):
        if not self._alive:
            return
        try:
            for _ in range(80):
                level, text = self._queue.get_nowait()
                self._write(level, text)
        except queue.Empty:
            pass
        try:
            self._after_id = self.root.after(80, self._drain)
        except tk.TclError:
            self._alive = False

    def _write(self, level: str, text: str):
        tag = level if level in ('info', 'click', 'warn', 'stop') else 'info'
        try:
            self.text.configure(state='normal')
            self.text.insert('end', text + '\n', tag)
            lines = int(self.text.index('end-1c').split('.')[0])
            if lines > 4000:
                self.text.delete('1.0', '1001.0')
            self.text.see('end')
            self.text.configure(state='disabled')
        except tk.TclError:
            self._alive = False

    def clear(self):
        try:
            self.text.configure(state='normal')
            self.text.delete('1.0', 'end')
            self.text.configure(state='disabled')
        except tk.TclError:
            pass

    def save(self):
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        path = filedialog.asksaveasfilename(
            parent=self.root, title='保存报名连点日志',
            defaultextension='.txt',
            initialfile=f'报名连点日志_{ts}.txt',
            filetypes=[('文本文件', '*.txt'), ('所有文件', '*.*')]
        )
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(self.text.get('1.0', 'end'))
            self.set_status(f'日志已保存：{path}', COLOR_RUN)
        except OSError as e:
            self.set_status(f'保存失败：{e}', COLOR_STOP)


class RoiPreview:
    """取样框覆盖范围预览：绿框 + 四角刻度 + 中心点，短暂闪现后自动消失。

    中间是完全透明的（-transparentcolor 挖空），所以能直接看到框住了哪些文字，
    用来判断「取样框(宽x高)」和鼠标位置是否合理。
    只在取样时闪现，抓屏取样前会先 hide，不会污染基准画面。
    """

    HOLD_MS = 2600

    def __init__(self, master):
        self.root = tk.Toplevel(master)
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.configure(bg=TRANSPARENT_KEY)
        self.root.attributes('-transparentcolor', TRANSPARENT_KEY)
        self.canvas = tk.Canvas(self.root, bg=TRANSPARENT_KEY, highlightthickness=0)
        self.canvas.pack()
        self.root.withdraw()
        self._after_id = None
        self._visible = False

    def flash(self, x: int, y: int, w: int, h: int, note: str = '') -> None:
        """在 (x, y) 中心位置闪现一个 w×h 的范围框。

        边框画在取样范围**外侧**（四周各让出 PAD 像素），这样即使预览窗被
        意外合成进画面，取样框内部的像素也不会被框线污染。
        """
        PAD = 4
        w = max(24, int(w))
        h = max(16, int(h))
        pad_top = 16
        box_top = int(y) - h // 2
        win_top = max(0, box_top - pad_top)
        off = box_top - win_top            # 框在窗口内的纵向偏移
        win_w = w + PAD * 2
        win_h = off + h + PAD * 2
        try:
            self.canvas.configure(width=win_w, height=win_h)
            self.canvas.delete('all')

            x0, x1 = PAD, PAD + w - 1
            y0, y1 = off + PAD, off + PAD + h - 1
            self.canvas.create_rectangle(x0, y0, x1, y1,
                                         outline=COLOR_RUN, width=2)
            tick = min(16, max(6, w // 8))
            for cx0, cy0, sx, sy in ((x0, y0, 1, 1), (x1, y0, -1, 1),
                                     (x0, y1, 1, -1), (x1, y1, -1, -1)):
                self.canvas.create_line(cx0, cy0, cx0 + sx * tick, cy0,
                                        fill='#8dffa0', width=3)
                self.canvas.create_line(cx0, cy0, cx0, cy0 + sy * tick,
                                        fill='#8dffa0', width=3)

            mx, my = PAD + w // 2, y0 + h // 2
            self.canvas.create_line(mx - 7, my, mx + 7, my, fill='#ffd24a')
            self.canvas.create_line(mx, my - 7, mx, my + 7, fill='#ffd24a')
            self.canvas.create_oval(mx - 2, my - 2, mx + 2, my + 2,
                                    outline='#ffd24a')

            text = f'{w}×{h}' + (f'  {note}' if note else '')
            ty = 2 if off >= 12 else y0 + 2
            self.canvas.create_text(PAD, ty, text=text, anchor='nw',
                                    fill='#8dffa0', font=('Consolas', 8))

            self.root.geometry(f'{win_w}x{win_h}+{int(x) - w // 2 - PAD}+{win_top}')
            self.root.deiconify()
            self.root.attributes('-topmost', True)
            self.root.lift()
            self._visible = True
        except tk.TclError:
            return

        if self._after_id:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = self.root.after(self.HOLD_MS, self.hide)

    def hide(self) -> None:
        self._after_id = None
        self._visible = False
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def is_visible(self) -> bool:
        return self._visible

    def destroy(self) -> None:
        self.hide()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
