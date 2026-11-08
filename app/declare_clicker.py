"""
@Description: 宣战连点——一个热键「取样并开始」：连点「确认宣战」，在按钮上方检测到确认弹框后
              自动找红底「是」按钮点掉，然后结束
@Author: chenjiex
@Date: 2026-11-08
@Version: 2.0
"""

import threading
import time
from datetime import datetime

from .vision import (ScreenGrabber, ScreenGrid, TextProbe, evaluate_frame,
                     find_red_button, make_baseline)
from .wininput import (foreground_window_title, screen_size, send_left_click,
                       user32, window_title_at)

# 判定带与按钮之间的留白（像素），避免把按钮自身算进"上方区域"
BAND_GAP = 30


class DeclareClicker:
    """宣战连点引擎。

    只有两个热键：开始（取样 + 启动）/ 停止。

    流程：
      1. 鼠标放到「确认宣战」上按开始热键 → 当场取样按钮外观，并在**按钮上方**圈出
         一条检测带，记下这条带的画面作为基准，随即开始连点；
      2. 每轮只比对**按钮上方这条检测带**：出现一大片新画面（= 确认弹框）就停止连点；
      3. 在这片区域里找红底按钮，点最左边那个（游戏里「是」在左、「否」在右）；
      4. 复核弹框是否消失，消失即结束。
    """

    def __init__(self, get_config, emit, dispatch=None,
                 on_run_start=None, on_run_stop=None):
        self._get_config = get_config
        self._emit_raw = emit
        self._dispatch = dispatch or (lambda fn: fn())
        self.on_run_start = on_run_start
        self.on_run_stop = on_run_stop

        self._probe = TextProbe()
        self._grid = ScreenGrid(block=32)
        self._thread = None
        self._stop_event = threading.Event()
        self._manual_reason = '用户停止'
        self._running = False
        self._snap = {'clicks': 0, 'sim': 0.0, 'state': 'idle'}

    # ------------------------------------------------------------------ 基础

    @property
    def is_running(self) -> bool:
        return self._running

    @property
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

    # ------------------------------------------------------------------ 启动

    def start(self, x: int, y: int) -> bool:
        """取样并开始：x/y 是鼠标所在的「确认宣战」按钮位置。"""
        if self._running:
            self.emit('warn', '宣战连点已在运行中，忽略本次启动')
            return False

        cfg = self._get_config()
        w = max(40, int(cfg.get('roi_w', 150)))
        h = max(16, int(cfg.get('roi_h', 44)))
        interval = max(20, int(cfg.get('interval', 100)))
        min_blocks = max(4, int(cfg.get('min_blocks', 25)))
        band_w = max(200, int(cfg.get('band_w', 1000)))
        band_h = max(120, int(cfg.get('band_h', 420)))

        x, y = int(x), int(y)
        sw, sh = screen_size()

        # ---- 1. 取样「确认宣战」按钮 ----
        grabber_a = ScreenGrabber()
        try:
            grabber_a.set_rect(x - w // 2, y - h // 2, w, h)
            raw_a = grabber_a.grab()
        except Exception as e:
            grabber_a.close()
            self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
            return False
        if raw_a is None:
            grabber_a.close()
            self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
            return False

        frame = self._probe.scan(raw_a, w, h)
        if frame.peak < 24:
            grabber_a.close()
            self.emit('stop', f'启动失败：取样框内画面全黑（最亮值 {frame.peak}），'
                              f'请确认游戏为窗口化/无边框窗口模式')
            return False
        if not frame.ok:
            grabber_a.close()
            self.emit('stop', f'启动失败：{frame.reason}，请把鼠标放在「确认宣战」按钮文字上')
            return False

        baseline = make_baseline(frame, w, h)
        baseline['point'] = [x, y]

        # ---- 2. 圈出按钮上方的检测带 ----
        bw = min(band_w, sw)
        bx0 = max(0, min(x - bw // 2, sw - bw))
        by1 = max(1, y - BAND_GAP)
        bh = min(band_h, by1)
        by0 = by1 - bh
        if bh < 120 or bw < 200:
            grabber_a.close()
            self.emit('stop', '启动失败：按钮上方空间太小，无法建立检测带')
            return False

        grabber_b = ScreenGrabber()
        try:
            grabber_b.set_rect(bx0, by0, bw, bh)
            view = grabber_b.grab_view()
        except Exception as e:
            grabber_a.close()
            grabber_b.close()
            self.emit('stop', f'启动失败：检测带抓屏异常 {e}')
            return False
        if view is None:
            grabber_a.close()
            grabber_b.close()
            self.emit('stop', '启动失败：检测带抓屏返回空数据（独占全屏模式下无法抓屏）')
            return False

        gw, gh, base_grid = self._grid.build(view, bw, bh)
        dialog_blocks = max(4, min(min_blocks, gw * gh // 4))

        self._stop_event.clear()
        self._manual_reason = '用户停止'
        self._running = True
        self._set_snap(0, 1.0, 'armed')

        self.emit('info', f'▶ 取样并启动：按钮 ({x}, {y})，文字宽 {frame.width}px｜'
                          f'取样框 {w}x{h}｜间隔 {interval}ms')
        self.emit('info', f'　检测带（按钮上方）：({bx0},{by0})-({bx0 + bw},{by1}) '
                          f'＝ {bw}x{bh}｜网格 {gw}x{gh}｜弹框判定 {dialog_blocks} 格')
        self.emit('info', f'　前台窗口：{foreground_window_title() or "(空)"}｜'
                          f'鼠标下窗口：{window_title_at(x, y) or "(空)"}')

        if self.on_run_start:
            try:
                self.on_run_start(x, y, self.snapshot)
            except Exception:
                pass

        self._thread = threading.Thread(
            target=self._loop,
            args=(x, y, w, h, baseline, interval, dialog_blocks,
                  grabber_a, grabber_b, bx0, by0, bw, bh, gw, gh, base_grid),
            daemon=True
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

    # ------------------------------------------------------------------ 主循环

    def _loop(self, x, y, w, h, baseline, interval, dialog_blocks,
              ga, gb, bx0, by0, bw, bh, gw, gh, base_grid):
        sim_thr = float(self._get_config().get('similarity', 0.75))
        clicks = 0
        bad_streak = 0
        stop_reason = '用户停止'
        dialog_found = False
        dialog_box = None
        t_start = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                cycle = time.perf_counter()

                # ① 只看按钮上方这条带：是否新出现了一大片画面（= 弹框）
                view = gb.grab_view()
                if view is not None:
                    _, _, vals = self._grid.build(view, bw, bh)
                    flags = self._grid.changed(base_grid, vals, 22)
                    n, gx0, gy0, gx1, gy1, mcx, mcy = self._grid.largest_cluster(
                        flags, gw, gh)
                    if n >= dialog_blocks:
                        dialog_found = True
                        b = self._grid.block
                        # 搜索框以"变化块中位数中心"为基准（包围盒会被状态栏
                        # 文字等离群变化撑大，把地图红块圈进来导致点错）
                        half_w = max(60, (gx1 - gx0 + 1) * b // 2)
                        half_h = max(40, (gy1 - gy0 + 1) * b // 2)
                        cx = (mcx + 1) * b
                        cy = (mcy + 1) * b
                        dialog_box = (
                            max(0, cx - half_w),
                            max(0, cy - half_h),
                            min(bw, cx + half_w),
                            min(bh, cy + half_h),
                        )
                        self.emit('click', f'#{clicks + 1:03d}  按钮上方新增 {n} 格'
                                           f'（阈值 {dialog_blocks}）→ 检测到确认弹框，停止连点')
                        break

                # ② 复核按钮，仍是「确认宣战」才点
                user32.SetCursorPos(x, y)
                raw_a = ga.grab()
                if raw_a is None:
                    bad_streak += 1
                    self.emit('warn', '抓屏失败（画面被遮挡或显卡限制）')
                else:
                    frame = self._probe.scan(
                        raw_a, w, h, invert=baseline.get('invert'),
                        fixed_box=tuple(baseline['bbox']) if baseline.get('bbox') else None,
                        thr=baseline.get('thr'))
                    if not frame.ok:
                        bad_streak += 1
                        self._set_snap(clicks, 0.0, 'unknown')
                        self.emit('info', f'#{clicks + 1:03d}  无法识别（{frame.reason}），'
                                          f'跳过不点')
                    else:
                        ok, info = evaluate_frame(frame, baseline, sim_thr)
                        if ok:
                            bad_streak = 0
                            clicks += 1
                            self._set_snap(clicks, info['sim'], 'click')
                            self.emit('click', f'#{clicks:03d}  相似度={info["sim"]:.2f}  '
                                               f'宽度比={info["rw"]:.2f}  '
                                               f'像素比={info["rp"]:.2f}  '
                                               f'越界={info["votes"]}/3  '
                                               f'→ 识别为「确认宣战」，点击')
                            send_left_click(x, y, 15)
                        else:
                            bad_streak += 1
                            self._set_snap(clicks, info['sim'], 'changed')
                            self.emit('warn', f'#{clicks + 1:03d}  相似度={info["sim"]:.2f}  '
                                              f'宽度比={info["rw"]:.2f}  '
                                              f'像素比={info["rp"]:.2f}  '
                                              f'越界={info["votes"]}/3  '
                                              f'→ 按钮状态异常，暂不点击')

                if bad_streak >= 3:
                    stop_reason = '「确认宣战」按钮状态与基准不符（可能面板已关闭）'
                    break

                wait = interval / 1000.0 - (time.perf_counter() - cycle)
                if wait > 0:
                    self._stop_event.wait(wait)
            else:
                stop_reason = self._manual_reason

            # ③ 点「是」
            if dialog_found and not self._stop_event.is_set():
                stop_reason = self._confirm(gb, bx0, by0, bw, bh, dialog_box,
                                            base_grid, (gw, gh), dialog_blocks, clicks)
        except Exception as e:
            stop_reason = f'运行异常：{type(e).__name__}: {e}'
        finally:
            for g in (ga, gb):
                try:
                    g.close()
                except Exception:
                    pass
            elapsed = time.perf_counter() - t_start
            self._running = False
            self._thread = None
            self._set_snap(clicks, self._snap.get('sim', 0.0), 'stopped')
            self.emit('stop', f'■ 已结束：{stop_reason}｜连点 {clicks} 次｜运行 {elapsed:.1f}s')
            if self.on_run_stop:
                try:
                    self._dispatch(self.on_run_stop)
                except Exception:
                    pass

    def _confirm(self, gb, bx0, by0, bw, bh, box, base_grid, grid_info,
                 dialog_blocks, clicks):
        """在"按钮上方新出现的那块区域"里找红底按钮，点最左边那个（= 是）。"""
        lx0, ly0, lx1, ly1 = box
        self.emit('info', f'　弹框范围（屏幕坐标）≈ ({bx0 + lx0},{by0 + ly0})-'
                          f'({bx0 + lx1},{by0 + ly1})，在其中查找红色按钮')

        target = None
        used = '自动识别'
        view = gb.grab_view()
        if view is not None:
            local = find_red_button(view, bw, bh, lx0, ly0, lx1, ly1,
                                    step=2, min_pixels=100, min_width=16)
            if local:
                target = (bx0 + local[0], by0 + local[1])
                self.emit('info', f'　红按钮（成对识别）：中心偏移 ({local[0]}, {local[1]})')

        if target is None:
            # 兜底：按截图里「是」在弹框内的相对位置（约 60% 宽 / 78% 高）
            target = (bx0 + int(lx0 + (lx1 - lx0) * 0.60),
                      by0 + int(ly0 + (ly1 - ly0) * 0.78))
            used = '按比例推断'
            self.emit('warn', '　区域里没找到明显的红底按钮，改用弹框范围内的大致位置')

        x, y = target
        self._set_snap(clicks, self._snap.get('sim', 0.0), 'confirm')
        self.emit('info', f'　目标「是」≈ ({x}, {y})（{used}），移动到该处并点击')

        # 逐点尝试 + 失败后向四周小幅修正。
        # 背景：部分环境下 SetCursorPos 的落点与抓屏坐标存在系统性偏移（DPI/驱动
        # 造成，实测见过整体偏下 ~47px），大按钮能蒙对，小按钮必歪。所以第一次
        # 没关掉弹框时，按先纵向后横向的顺序小幅挪动再点，直到弹框消失。
        offsets = [(0, 0), (0, -10), (0, -20), (0, -30), (0, -40), (0, -50),
                   (0, -60), (0, 10), (0, 20), (0, 30), (10, 0), (-10, 0)]
        for attempt, (dx, dy) in enumerate(offsets, 1):
            send_left_click(x + dx, y + dy, 20)
            time.sleep(0.35)
            view = gb.grab_view()
            if view is None:
                continue
            _, _, vals = self._grid.build(view, bw, bh)
            flags = self._grid.changed(base_grid, vals, 22)
            n = self._grid.largest_cluster(flags, grid_info[0], grid_info[1])[0]
            if n < dialog_blocks:
                self._set_snap(clicks, self._snap.get('sim', 0.0), 'done')
                where = '直接命中' if attempt == 1 else f'纠偏 ({dx:+d},{dy:+d}) 后命中'
                self.emit('info', f'　第 {attempt} 次点击 ({x + dx},{y + dy})：'
                                  f'上方新增 {n} 格（<{dialog_blocks}）→ {where}')
                return '已点击「是」，确认弹框已关闭'
            if attempt == 1:
                self.emit('warn', f'　第 1 次点击未关掉弹框（新增 {n} 格），'
                                  f'开始向四周小幅修正位置重试')
        return ('已点击「是」但弹框仍未消失：位置识别可能不准，'
                '或「是」按钮不是红底（可把日志发我排查）')
