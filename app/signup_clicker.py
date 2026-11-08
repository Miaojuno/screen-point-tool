"""
@Description: 报名连点器——锁定鼠标、每次点击前识别按钮文字、文字变更即停并输出判定日志
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import threading
import time
from datetime import datetime

from .vision import (ScreenGrabber, TextProbe, evaluate_frame,
                     get_cursor_rect, make_baseline)
from .wininput import (foreground_window_title, send_left_click, user32,
                       window_title_at)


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
        return make_baseline(frame, w, h, excludes[0] if excludes else None)

    # ------------------------------------------------------------------ 启动

    def start(self, x: int, y: int) -> bool:
        """取样并开始：x/y 是鼠标所在的按钮位置。"""
        if self._running:
            self.emit('warn', '报名连点已在运行中，忽略本次启动')
            return False

        cfg = self._get_config()
        interval = max(20, int(cfg.get('interval', 100)))
        sim_thr = float(cfg.get('similarity', 0.75))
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
        self._cursor_excludes = excludes
        self._fixed_box = None
        self._fixed_thr = None
        first = probe.scan(raw, w, h, excludes=excludes)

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
        if not first.ok:
            grabber.close()
            self.emit('stop', f'启动失败：{first.reason}，请把鼠标准确放在按钮文字上'
                              f'（当前取样框 {w}x{h}）')
            return False

        baseline = self._make_baseline(first, w, h, excludes)
        self._fixed_box = tuple(baseline['bbox']) if baseline.get('bbox') else None
        self._fixed_thr = baseline.get('thr')
        self.auto_baseline_used = True

        self._stop_event.clear()
        self._manual_reason = '用户停止'
        self._running = True
        self._set_snap(0, 0.0, 'armed')

        self.emit('info', f'▶ 取样并启动：按钮 ({x}, {y})，文字宽 {first.width}px / '
                          f'高 {first.height}px｜取样框 {w}x{h}｜间隔 {interval}ms｜'
                          f'相似度阈值 {sim_thr:.2f}')
        self.emit('info', f'　判定口径：文字宽 {baseline["width"]}px｜像素 {baseline["pixels"]}｜'
                          f'阈值 {baseline.get("thr")}｜浅底深字={baseline.get("invert")}')
        if first.width >= int(w * 0.85) or first.pixels > 0.35 * w * h:
            self.emit('warn', '⚠ 取样框内文字/图形占比过高，判定余量不足（可能文字被裁切，'
                              '或指针等图形混进了文字区域）；建议把「取样框(宽x高)」调大一些，'
                              '或把鼠标挪到按钮边缘后重试')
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
        return evaluate_frame(frame, baseline, sim_thr)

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
            stop_reason = f'运行异常：{type(e).__name__}: {e}'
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
