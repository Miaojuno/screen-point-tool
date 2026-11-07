"""
@Description: 报名连点器——锁定鼠标、每次点击前识别按钮文字、文字变更即停并输出判定日志
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import ctypes
import threading
import time
from ctypes import wintypes
from datetime import datetime

from .vision import (ScreenGrabber, TextProbe, band_min_similarity,
                     get_cursor_rect)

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


class SignupClicker:
    """报名连点引擎。

    工作流程：
      1. 取样：把鼠标放在按钮上，按取样热键，把当前文字形状存为基准（可持久化）
      2. 开始：锁定鼠标位置，逐帧读取 ROI，只有判定为「报名」才点击
      3. 停止：文字形状与基准不一致（例如变成「取消报名」）立即停止并输出日志
    """

    def __init__(self, get_config, emit, dispatch=None,
                 on_run_start=None, on_run_stop=None):
        self._get_config = get_config
        self._emit_raw = emit
        self._dispatch = dispatch or (lambda fn: fn())
        self.on_run_start = on_run_start
        self.on_run_stop = on_run_stop

        self._probe = TextProbe()
        self._thread = None
        self._stop_event = threading.Event()
        self._manual_reason = '用户停止'
        self._running = False
        self._snap = {'clicks': 0, 'sim': 0.0, 'state': 'idle'}
        self.auto_baseline_used = False
        self._cursor_excludes = None
        self._fixed_box = None
        self._fixed_thr = None

    # ------------------------------------------------------------------ 基础

    @property
    def is_running(self) -> bool:
        return self._running

    def snapshot(self) -> dict:
        return dict(self._snap)

    def emit(self, level: str, text: str) -> None:
        ts = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        try:
            self._emit_raw(level, f'{ts}  {text}')
        except Exception:
            pass

    def _set_snap(self, clicks: int, sim: float, state: str) -> None:
        self._snap = {'clicks': clicks, 'sim': sim, 'state': state}

    # ------------------------------------------------------------------ 取样

    def sample(self, x: int, y: int):
        """在当前鼠标位置取样，返回基准数据；失败返回 None。"""
        cfg = self._get_config()
        w = max(40, int(cfg.get('roi_w', 150)))
        h = max(16, int(cfg.get('roi_h', 44)))
        roi_x, roi_y = x - w // 2, y - h // 2

        grabber = ScreenGrabber()
        try:
            grabber.set_rect(roi_x, roi_y, w, h)
            raw = grabber.grab()
        except Exception as e:
            grabber.close()
            self.emit('stop', f'取样失败：抓屏初始化异常 {e}')
            return None

        if raw is None:
            grabber.close()
            self.emit('stop', '取样失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
            return None

        excludes, note = self._cursor_probe(roi_x, roi_y, w, h)
        self._cursor_excludes = excludes
        frame = self._probe.scan(raw, w, h, invert=None, excludes=excludes)
        grabber.close()

        if frame.peak < 24:
            self.emit('stop', f'取样失败：取样框内画面全黑（最亮值 {frame.peak}），'
                              f'请确认游戏为窗口化/无边框窗口模式')
            return None
        if not frame.ok:
            self.emit('stop', f'取样失败：{frame.reason}，请让取样框完整覆盖按钮文字后再取样')
            return None

        self.emit('info', f'✔ 取样成功：文字宽 {frame.width}px / 高 {frame.height}px / '
                          f'文字像素 {frame.pixels}，取样框 {w}x{h}，基准点 ({x}, {y})'
                          f'｜浅底深字={frame.invert}')
        self.emit('info', f'　光标处理：{note}')
        if frame.occluded > 0.45:
            self.emit('warn', f'⚠ 当前鼠标位置遮挡了取样框 {int(frame.occluded * 100)}% 的区域，'
                              f'判定余量偏小；建议把鼠标挪到按钮边缘（仍要在按钮范围内）后重新取样')
        if frame.width >= int(w * 0.85) or frame.pixels > 0.35 * w * h:
            self.emit('warn', '⚠ 取样框内文字/图形占比过高，判定余量不足（可能文字被裁切，'
                              '或指针等图形混进了文字区域）；建议把「取样框(宽x高)」调大一些，'
                              '或把鼠标挪到按钮边缘后重新取样')
        return self._make_baseline(frame, w, h, excludes)

    def _cursor_probe(self, roi_x: int, roi_y: int, w: int, h: int):
        """评估鼠标指针对取样框的影响，返回 (需要屏蔽的 ROI 局部矩形, 说明)。

        关键事实：GDI BitBlt 抓屏**不会**把鼠标指针画进去（实测含/不含 CAPTUREBLT
        两次抓屏在指针区域完全一致），所以普通游戏光标根本不会影响识别。
        只有当指针本身很大、可能吞掉按钮文字时，才把它所在区域从统计里剔除。
        """
        rect = get_cursor_rect(pad=2)
        if not rect:
            return None, '未检测到可见鼠标指针，无需特殊处理'

        cx, cy, cw, ch = rect
        lx0 = max(0, cx - roi_x)
        ly0 = max(0, cy - roi_y)
        lx1 = min(w, cx + cw - roi_x)
        ly1 = min(h, cy + ch - roi_y)
        if lx1 <= lx0 or ly1 <= ly0:
            return None, '鼠标指针在取样框之外，无需特殊处理'

        cover = (lx1 - lx0) * (ly1 - ly0) / float(w * h)
        if cover < 0.25:
            return None, (f'指针约覆盖取样框 {int(cover * 100)}%，抓屏本身不含指针，'
                          f'文字完整可见')

        return [(lx0, ly0, lx1, ly1)], (
            f'指针较大（约覆盖取样框 {int(cover * 100)}%），已把指针区域从判定中剔除')

    @staticmethod
    def _make_baseline(frame, w: int, h: int, excludes=None) -> dict:
        mask = None
        if excludes:
            x0, y0, x1, y1 = excludes[0]
            mask = [int(x0), int(y0), int(x1), int(y1)]
        return {
            'profile': list(frame.profile),
            'width': frame.width,
            'height': frame.height,
            'pixels': frame.pixels,
            'invert': bool(frame.invert),
            'roi_w': w,
            'roi_h': h,
            # 把基准所用的"光标屏蔽区"一起存下来，保证后续帧与基准使用同一块屏蔽区
            'cursor_mask': mask,
            # 文字区域与灰度阈值也锁定，后续帧按同一块区域、同一阈值计算指纹
            'bbox': [int(v) for v in frame.bbox],
            'thr': int(frame.thr),
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }

    # ------------------------------------------------------------------ 启动

    def start(self, x: int, y: int) -> bool:
        if self._running:
            self.emit('warn', '报名连点已在运行中，忽略本次启动')
            return False

        cfg = self._get_config()
        interval = max(20, int(cfg.get('interval', 100)))
        sim_thr = float(cfg.get('similarity', 0.75))
        baseline = cfg.get('baseline') or None
        self.auto_baseline_used = baseline is None

        if baseline:
            w = max(40, int(baseline.get('roi_w', 150)))
            h = max(16, int(baseline.get('roi_h', 44)))
        else:
            w = max(40, int(cfg.get('roi_w', 150)))
            h = max(16, int(cfg.get('roi_h', 44)))

        grabber = ScreenGrabber()
        roi_x, roi_y = x - w // 2, y - h // 2
        try:
            grabber.set_rect(roi_x, roi_y, w, h)
            raw = grabber.grab()
        except Exception as e:
            grabber.close()
            self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
            return False

        if raw is None:
            grabber.close()
            self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
            return False

        probe = self._probe
        excludes, cursor_note = self._cursor_probe(roi_x, roi_y, w, h)
        stored = baseline.get('cursor_mask') if baseline else None
        if stored:
            # 必须沿用取样时用的屏蔽区，否则基准和实时帧的统计口径不一致
            excludes = [tuple(int(v) for v in stored)]
            cursor_note += '｜沿用取样基准中记录的屏蔽区'
        self._cursor_excludes = excludes
        invert = baseline.get('invert') if baseline else None
        box = (baseline or {}).get('bbox')
        thr = (baseline or {}).get('thr')
        self._fixed_box = tuple(int(v) for v in box) if box else None
        self._fixed_thr = int(thr) if isinstance(thr, (int, float)) and int(thr) >= 0 else None
        first = probe.scan(raw, w, h, invert=invert, excludes=excludes,
                           fixed_box=self._fixed_box, thr=self._fixed_thr)

        if first.peak < 24:
            grabber.close()
            self.emit('stop', f'启动失败：取样框内画面全黑（最亮值 {first.peak}），'
                              f'请确认游戏为窗口化/无边框窗口模式')
            return False
        if first.occluded > 0.6:
            grabber.close()
            self.emit('stop', f'启动中止：鼠标指针遮挡了取样框 {int(first.occluded * 100)}% 的区域，'
                              f'几乎看不到按钮文字；请把鼠标挪到按钮边缘（仍要在按钮范围内）')
            return False

        startup_info = None
        if baseline is None:
            if not first.ok:
                grabber.close()
                self.emit('stop', f'启动失败：{first.reason}，请把鼠标准确放在按钮文字上'
                                  f'（当前取样框 {w}x{h}）')
                return False
            baseline = self._make_baseline(first, w, h, excludes)
            self.emit('warn', '未找到已保存的基准，已用当前画面作为基准'
                              '（请确认此刻按钮显示为「报名」，建议先用取样热键正式取样）')
        else:
            matched, info = self._evaluate(first, baseline, sim_thr)
            if not matched:
                grabber.close()
                self.emit('stop', f'启动中止：当前画面与「报名」基准不一致'
                                  f'（相似度 {info["sim"]:.2f} / 宽度比 {info["rw"]:.2f} / '
                                  f'像素比 {info["rp"]:.2f}，越界 {info["votes"]}/3 项），'
                                  f'按钮可能已不是「报名」状态')
                return False
            startup_info = info

        self._stop_event.clear()
        self._manual_reason = '用户停止'
        self._running = True
        self._set_snap(0, 0.0, 'armed')

        self.emit('info', f'▶ 启动：锁定坐标 ({x}, {y})｜取样框 {w}x{h}｜间隔 {interval}ms｜'
                          f'相似度阈值 {sim_thr:.2f}｜基准宽 {baseline["width"]}px')
        if startup_info:
            self.emit('info', f'　启动校验：相似度 {startup_info["sim"]:.2f}｜'
                              f'宽度比 {startup_info["rw"]:.2f}｜像素比 {startup_info["rp"]:.2f}'
                              f'｜越界 {startup_info["votes"]}/3 项'
                              f'（≥2 项才判为状态变化，故此处允许相似度偏低）')
        self.emit('info', f'　光标处理：{cursor_note}')
        self.emit('info', f'　前台窗口：{foreground_window_title() or "(空)"}｜'
                          f'鼠标下窗口：{window_title_at(x, y) or "(空)"}')

        if self.on_run_start:
            try:
                self.on_run_start(x, y, self.snapshot)
            except Exception:
                pass

        self._thread = threading.Thread(
            target=self._loop, args=(x, y, cfg, baseline, grabber, w, h), daemon=True
        )
        self._thread.start()
        return True

    def stop(self, reason: str = '用户停止') -> bool:
        if not self._running:
            return False
        self._manual_reason = reason
        self._stop_event.set()
        return True

    def dispose(self) -> None:
        if self._running:
            self.stop('程序退出')
            t = self._thread
            if t and t.is_alive():
                t.join(timeout=1.0)

    # ------------------------------------------------------------------ 判定

    @staticmethod
    def _evaluate(frame, baseline: dict, sim_thr: float):
        if not frame.ok:
            return False, {'sim': 0.0, 'rw': 0.0, 'rp': 0.0, 'reason': frame.reason}

        # 分带取最小相似度：光标只压住一部分文字时，露出来的那段仍然会"说不像"
        sim = band_min_similarity(baseline.get('profile', ()), frame.profile, 3)
        bw = baseline.get('width') or 0
        bp = baseline.get('pixels') or 0
        rw = frame.width / bw if bw else 0.0
        rp = frame.pixels / bp if bp else 0.0
        # 三项特征里有两项越界就判"状态已变"：
        #   · 文字真正变化（报名 -> 取消报名）时三项会同时越界，留一项做容错；
        #   · 按钮背景有轻微光效动画时通常只扰动其中一项，不会误停。
        votes = 0
        if sim < sim_thr:
            votes += 1
        # 宽度/像素的容差留得宽一些：画面里贴着阈值的边缘光晕偶尔会让检测到的
        # 包围盒差几个像素；真文字变化时这两项是成倍变化（≈2.0），不会漏
        if not (0.80 <= rw <= 1.25):
            votes += 1
        if not (0.65 <= rp <= 1.50):
            votes += 1
        matched = votes < 2
        return matched, {'sim': sim, 'rw': rw, 'rp': rp, 'votes': votes, 'reason': ''}

    @staticmethod
    def _fmt(idx: int, verdict: str, info: dict, action: str, frame) -> str:
        if not frame.ok:
            return (f'#{idx:03d}  相似度=--  宽度比=--  像素比=--  → {verdict}（{info["reason"]}），{action}')
        votes = info.get('votes')
        tail = f'  越界={votes}/3' if votes is not None else ''
        return (f'#{idx:03d}  相似度={info["sim"]:.2f}  宽度比={info["rw"]:.2f}  '
                f'像素比={info["rp"]:.2f}{tail}  宽={frame.width}px 高={frame.height}px  '
                f'→ {verdict}，{action}')

    # ------------------------------------------------------------------ 主循环

    def _loop(self, x, y, cfg, baseline, grabber, w, h):
        interval = max(20, int(cfg.get('interval', 100)))
        sim_thr = float(cfg.get('similarity', 0.75))

        clicks = 0
        unknown_streak = 0
        stop_reason = '用户停止'
        t_start = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                cycle = time.perf_counter()
                user32.SetCursorPos(int(x), int(y))     # 锁定鼠标位置

                raw = grabber.grab()
                if raw is None:
                    unknown_streak += 1
                    self.emit('warn', '抓屏失败（画面被遮挡或显卡限制）')
                    if unknown_streak >= 4:
                        stop_reason = '连续抓屏失败'
                        break
                else:
                    frame = self._probe.scan(raw, w, h, invert=baseline.get('invert'),
                                             excludes=self._cursor_excludes,
                                             fixed_box=self._fixed_box,
                                             thr=self._fixed_thr)
                    matched, info = self._evaluate(frame, baseline, sim_thr)

                    if not frame.ok:
                        unknown_streak += 1
                        self._set_snap(clicks, 0.0, 'unknown')
                        self.emit('info', self._fmt(clicks + 1, '无法识别', info, '跳过不点', frame))
                        if unknown_streak >= 4:
                            stop_reason = f'连续无法识别（{frame.reason}）'
                            break
                    elif matched:
                        unknown_streak = 0
                        clicks += 1
                        self._set_snap(clicks, info['sim'], 'click')
                        self.emit('click', self._fmt(clicks, '识别为「报名」', info, '点击', frame))
                        send_left_click(x, y, 15)
                    else:
                        self._set_snap(clicks, info['sim'], 'changed')
                        self.emit('stop', self._fmt(clicks + 1, '已不是「报名」', info,
                                                    '立即停止', frame))
                        stop_reason = '按钮文字已变更（判定为已报名/其他状态）'
                        self._set_snap(clicks, info['sim'], 'stopped')
                        break

                wait = interval / 1000.0 - (time.perf_counter() - cycle)
                if wait > 0:
                    self._stop_event.wait(wait)
            else:
                stop_reason = self._manual_reason
        except Exception as e:
            stop_reason = f'运行异常：{e}'
        finally:
            elapsed = time.perf_counter() - t_start
            try:
                grabber.close()
            except Exception:
                pass
            self._running = False
            self._thread = None
            self._set_snap(clicks, self._snap.get('sim', 0.0), 'stopped')
            self.emit('stop', f'■ 已停止：{stop_reason}｜共点击 {clicks} 次｜运行 {elapsed:.1f}s')
            if self.on_run_stop:
                try:
                    self._dispatch(self.on_run_stop)
                except Exception:
                    pass
