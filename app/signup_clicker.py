"""
@Description: 报名连点器——锁定鼠标、每次点击前识别按钮文字、文字变更即停并输出判定日志
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import threading
import time
from datetime import datetime

from .ocr import INSTALL_HINT, V_SUCCESS, V_TARGET, V_VETO, get_rechecker
from .vision import (ScreenGrabber, TextProbe, evaluate_frame,
                     get_cursor_rect, make_baseline)
from .wininput import (foreground_window_title, send_left_click, user32,
                       window_title_at)

# 取样框自适应的尺寸阶梯（每级约上一级的 1.35 倍）。不同电脑的分辨率/DPI/
# 界面缩放差异很大，固定尺寸在别的机器上总要手动调，改为从小到大试探。
ROI_SIZES = ((80, 22), (108, 30), (146, 40), (196, 54), (250, 66))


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
        self._recheck = None            # 停止复核 / 每帧判定 OCR（未启用/不可用时为 None）
        self._rearm_max = 0             # OCR 判定误停后允许的重新唤起次数
        self._judge_ocr = False         # True=每帧 OCR 直读文字判定；False=形状指纹三特征
        self._strict_edge = False       # 启动校准余量从未达标 → 顶边时"带疑不点"严格模式
        self._last_cal_fallback = False
        self._last_cal_text = None      # 校准命中时量到的文字尺寸 (宽, 高)，仅用于日志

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
        w = max(40, int(cfg.get('roi_w', 110)))
        h = max(16, int(cfg.get('roi_h', 30)))

        grabber = ScreenGrabber()
        probe = self._probe
        self._judge_ocr = False
        self._strict_edge = False
        self._fixed_box = None
        self._fixed_thr = None
        self._cursor_excludes = None
        baseline = None
        raw = None
        excludes = None
        cursor_note = ''

        # 判定方式：OCR 引擎可用且配置开启时，用「每帧 OCR 直读」——语义判定，
        # 不受按钮发光/悬停动画对形状指纹的扰动（实测约 10~15ms/帧）。
        # 否则回退到形状指纹三特征比对 + 停止时 OCR 复核。
        rc = None
        if bool(cfg.get('ocr_judge', True)):
            rc = get_rechecker(cfg)
            if not rc.installed():
                self.emit('info', '　判定方式：形状比对（未安装 rapidocr_onnxruntime，'
                                  f'{INSTALL_HINT} 后可用 OCR 每帧直读）')
                rc = None
            elif not rc.available:
                self.emit('warn', f'　判定方式：形状比对（OCR 引擎加载失败：'
                                  f'{rc.unavailable_reason}）')
                rc = None
        if rc is not None:
            self._recheck = rc
            self._rearm_max = 0
            if bool(cfg.get('roi_auto', True)):
                # 取样框自适应：不同电脑分辨率/界面缩放差异大，固定尺寸总要手动调；
                # 从偏小的框开始逐级放大，直到能完整读到「报名」且留有余量
                cal = self._calibrate_roi(grabber, x, y)
                if cal is None:
                    grabber.close()
                    self.emit('stop', f'启动失败：取样框从 {ROI_SIZES[0][0]}x{ROI_SIZES[0][1]}'
                                      f'逐级放大到 {ROI_SIZES[-1][0]}x{ROI_SIZES[-1][1]} 仍未'
                                      f'可靠读到「报名」；请确认鼠标放在按钮文字上、游戏为'
                                      f'窗口化模式，或在设置中关闭自适应改用手动取样框')
                    return False
                if cal[0] == 'success':
                    grabber.close()
                    self.emit('stop', f'启动中止：OCR 读到「{cal[1]}」，按钮已是报名成功'
                                      f'状态，拒绝启动')
                    return False
                idx, w, h = cal
                self._judge_ocr = True
                self._strict_edge = self._last_cal_fallback
                size_note = (f'，文字 {self._last_cal_text[0]}x{self._last_cal_text[1]}px'
                             if self._last_cal_text else '')
                self.emit('info', f'　取样框自适应：命中 {w}x{h}'
                                  f'（第 {idx + 1}/{len(ROI_SIZES)} 级{size_note}）')
            else:
                try:
                    grabber.set_rect(x - w // 2, y - h // 2, w, h)
                    raw = grabber.grab()
                except Exception as e:
                    grabber.close()
                    self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
                    return False
                if raw is None:
                    grabber.close()
                    self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
                    return False
                f0 = self._probe.scan(raw, w, h)     # 手动取样框同样紧贴文字识别
                out = rc.check(raw, w, h, f0.bbox if f0.ok else None)
                if out.ok and out.verdict == V_TARGET:
                    self._judge_ocr = True
                elif out.ok and out.verdict == V_SUCCESS:
                    grabber.close()
                    self.emit('stop', f'启动中止：OCR 读到「{out.text}」，按钮已是报名成功'
                                      f'状态，拒绝启动')
                    return False
                else:
                    grabber.close()
                    self.emit('stop', f'启动失败：OCR 未读到「报名」（读到 '
                                      f'{out.text or "(空)"}），请把鼠标准确放在按钮文字上'
                                      f'（当前取样框 {w}x{h}）')
                    return False
            if self._judge_ocr:
                self.emit('info', '　判定方式：OCR 每帧直读（初始已读到「报名」）')

        first = None
        if not self._judge_ocr:
            if raw is None:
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
                excludes, cursor_note = self._cursor_probe(roi_x, roi_y, w, h)
                self._cursor_excludes = excludes
            first = probe.scan(raw, w, h, excludes=excludes)
            if first.peak < 24:
                grabber.close()
                self.emit('stop', f'启动失败：取样框内画面全黑（最亮值 {first.peak}），'
                                  f'请确认游戏为窗口化/无边框窗口模式')
                return False
            if first.occluded > 0.6:
                grabber.close()
                self.emit('stop', f'启动中止：鼠标指针遮挡了取样框 {int(first.occluded * 100)}%'
                                  f'的区域，几乎看不到按钮文字；请把鼠标挪到按钮边缘'
                                  f'（仍要在按钮范围内）')
                return False
            if not first.ok:
                grabber.close()
                self.emit('stop', f'启动失败：{first.reason}，请把鼠标准确放在按钮文字上'
                                  f'（当前取样框 {w}x{h}）')
                return False
            baseline = self._make_baseline(first, w, h, excludes)
            self._fixed_box = tuple(baseline['bbox']) if baseline.get('bbox') else None
            self._fixed_thr = baseline.get('thr')
        self.auto_baseline_used = not self._judge_ocr

        self._stop_event.clear()
        self._manual_reason = '用户停止'
        self._running = True
        self._set_snap(0, 0.0, 'armed')

        if self._judge_ocr:
            rc = self._recheck
            self.emit('info', f'▶ 启动：按钮 ({x}, {y})｜判定 OCR 每帧直读｜'
                              f'取样框 {w}x{h}｜间隔 {interval}ms｜读到「报名」点击｜'
                              f'读到「{"、".join(rc.success)}」停止')
        else:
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
            self._setup_recheck(cfg)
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

    # ------------------------------------------------------------------ OCR 复核

    def _calibrate_roi(self, grabber, x: int, y: int, start_idx: int = 0,
                       fallback: bool = True):
        """从最小尺寸逐级放大，找到"能读到「报名」且留有余量"的取样框。

        返回 (级号, w, h)；任一级读到成功词返回 ('success', 文字)；全部失败返回 None。
        每一级都会输出日志（读到什么、为什么接受/拒绝）并把引擎视角画面存到
        ocr_debug/，便于排查"为什么选了这个尺寸"。
        余量要求：文字宽 ≤ 核心区 60%——报名成功后文字（如「取消报名」）会变宽到
        约 1.5 倍，取样框必须提前留出空间，否则变化后的文字被截断，碎片可能
        恰好读成"报名"两个字，造成误点击；高度则要求上下各留 2px，避免字形被
        竖着切。两把尺子量的都是**去掉框线后的真实文字范围**（见 TextProbe.scan），
        识别输入则是按这块范围紧贴裁剪的（见 OcrRechecker.check），所以"框大一点"
        既不会让文字被框线污染，也不会让识别率下降。
        fallback=True（启动时）：所有级都读到过「报名」但余量始终不足时，取最大
        可用级兜底而不是拒绝启动；fallback=False（运行中放大）：不兜底，读不出
        可靠结果就返回 None，由调用方跳过本帧——运行中放大只是复核手段。
        """
        rc = self._recheck
        e = self._probe.edge
        best = None                 # 读到过「报名」但余量不足的最大一级 (idx, w, h)
        self._last_cal_fallback = False
        self._last_cal_text = None
        for idx in range(start_idx, len(ROI_SIZES)):
            w, h = ROI_SIZES[idx]
            tag = f'　自适应 {idx + 1}/{len(ROI_SIZES)}：{w}x{h} → '
            try:
                grabber.set_rect(x - w // 2, y - h // 2, w, h)
                raw = grabber.grab()
            except Exception:
                self.emit('info', tag + '抓屏异常，校准中止')
                return None
            if raw is None:
                self.emit('info', tag + '抓屏失败（独占全屏模式下无法抓屏），校准中止')
                return None

            # 先定位文字范围，再让 OCR 只看这块：按钮描边/发光/背景留白都排除在
            # 识别输入之外，大取样框才不会把识别率拖下去。
            frame = self._probe.scan(raw, w, h)
            if frame.peak < 24:
                self.emit('info', tag + '画面全黑/无内容 → 放大重试')
                continue
            box = frame.bbox if frame.ok else None
            out = rc.check(raw, w, h, box)
            shot = rc.dump_frame(raw, w, h, f'cal{idx + 1}_{w}x{h}_{out.text or "空"}', box)
            shot_note = f'｜截图 {shot}' if shot else ''
            if out.ok and out.text:
                txt = f'读到「{out.text}」（置信度 {out.score:.2f}）'
            elif out.ok:
                txt = '裁剪与整框都没读到文字'
            else:
                txt = f'未读到文字（{out.note}）'

            if out.ok and out.verdict == V_SUCCESS:
                self.emit('info', tag + txt + ' → 按钮已是报名成功状态' + shot_note)
                return ('success', out.text)
            if not (out.ok and out.verdict == V_TARGET):
                self.emit('info', tag + txt + ' → 不是「报名」→ 放大重试' + shot_note)
                continue
            if not frame.ok:
                self.emit('info', tag + txt + '，但形状上定位不到文字 → 放大重试' + shot_note)
                continue
            bx0, by0, bx1, by1 = frame.bbox
            tw, th_ = bx1 - bx0, by1 - by0
            core_w, core_h = w - 2 * e, h - 2 * e
            lim_w = int(0.60 * core_w)          # 成功词约 1.5 倍宽，必须提前留位
            lim_h = max(8, core_h - 4)          # 上下各留 2px，字形不被竖着切
            if tw > lim_w or th_ > lim_h:
                best = (idx, w, h)
                self.emit('info', tag + txt + f'，但余量不足（文字 {tw}x{th_}px，'
                              f'核心区上限 {lim_w}x{lim_h}px）→ 放大重试' + shot_note)
                continue
            self._last_cal_text = (tw, th_)
            self.emit('info', tag + txt + f' ✓ 命中（文字 {tw}x{th_}px，'
                          f'紧贴裁剪 {tw + 4}x{th_ + 4}，余量充足）' + shot_note)
            return (idx, w, h)
        if best and fallback:
            idx, w, h = best
            self._last_cal_fallback = True
            # 关键：循环里矩形已经逐级放大并停在**最后一级**（250x66），这里返回的却是
            # 兜底级（146x40）；不复位的话，后续每帧 grab() 拿到的是 250x66 字节，
            # 却按 146x40 解析 → reshape 失败，判定永远跑不起来。
            self._sync_rect(grabber, x, y, w, h)
            self.emit('warn', f'　自适应：各级余量均不足，取最大可用级 {w}x{h} 兜底'
                              f'（运行中文字顶边时进入严格模式：带疑不点）')
            return (idx, w, h)
        return None

    @staticmethod
    def _sync_rect(grabber, x: int, y: int, w: int, h: int) -> None:
        """把抓屏矩形对齐到判定用的 (w, h)。

        校准会临时把矩形放大到别的尺寸，一旦与调用方的 w/h 不一致，抓到的字节数
        就对不上宽高（ValueError: cannot reshape ...）。set_rect 在尺寸未变时直接
        返回，每帧调用开销可忽略。
        """
        try:
            grabber.set_rect(x - w // 2, y - h // 2, w, h)
        except Exception:
            pass

    @staticmethod
    def _next_roi_idx(w: int):
        for i, (sw, _sh) in enumerate(ROI_SIZES):
            if sw > w:
                return i
        return None

    def _setup_recheck(self, cfg: dict) -> None:
        """按配置启用/关闭停止复核 OCR，并预热引擎（后台加载，不阻塞启动）。"""
        self._recheck = None
        self._rearm_max = max(0, int(cfg.get('ocr_rearm_max', 3)))
        if not cfg.get('ocr_recheck', True):
            self.emit('info', '　OCR 复核：已在配置中关闭，停止判定仅用形状比对')
            return
        rc = get_rechecker(cfg)
        if not rc.installed():
            self.emit('info', f'　OCR 复核：未启用（未安装 rapidocr_onnxruntime，'
                              f'{INSTALL_HINT} 后可启用），停止判定仅用形状比对')
            return
        rc.warm_up_async()
        self._recheck = rc
        self.emit('info', f'　OCR 复核：已启用（引擎后台预热）｜成功词 '
                          f'{"、".join(rc.success)}｜否决词 {"、".join(rc.veto)}｜'
                          f'目标词 {"、".join(rc.target)}｜误停唤起上限 {self._rearm_max} 次')

    def _recheck_stop(self, raw, w: int, h: int, re_arms: int, box=None):
        """形状判定"已变化"后的 OCR 复核。返回 None 表示不做复核或复核失败
        （一律维持停止，安全侧）；只有明确读回目标词才返回 V_TARGET。"""
        if self._recheck is None or re_arms >= self._rearm_max:
            return None
        try:
            out = self._recheck.check(raw, w, h, box)
        except Exception as e:
            self.emit('warn', f'　OCR 复核异常 {type(e).__name__}: {e}，维持形状判定结果')
            return None
        if not out.ok:
            self.emit('warn', f'　OCR 复核未完成：{out.note}，维持形状判定结果')
            return None
        return out

    def _adopt_baseline(self, grabber, w: int, h: int):
        """OCR 判定误停后，把"当前稳定画面"采纳为新基准，返回新基准或 None。

        先等一小会儿让瞬时干扰（弹提示/特效）过去再取帧：按钮上多出的良性装饰
        （描边、角标）从此不再触发误报；取帧/识别失败则保留原基准，
        由重新唤起次数上限兜底。
        """
        self._stop_event.wait(0.15)
        try:
            raw = grabber.grab()
        except Exception:
            raw = None
        if not raw:
            return None
        f = self._probe.scan(raw, w, h, excludes=self._cursor_excludes)
        if not f.ok:
            return None
        baseline = self._make_baseline(f, w, h, self._cursor_excludes)
        self._fixed_box = tuple(baseline['bbox']) if baseline.get('bbox') else None
        self._fixed_thr = baseline.get('thr')
        self.emit('info', f'　已把当前画面采纳为新基准：文字宽 {baseline["width"]}px｜'
                          f'像素 {baseline["pixels"]}｜阈值 {baseline.get("thr")}')
        return baseline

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
        re_arms = 0
        enlarge_left = 3            # 运行中因"文字可能被截断"而放大的剩余次数
        stop_reason = '用户停止'
        t_start = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                cycle = time.perf_counter()

                def pace():
                    """本帧节拍。分支里的 continue 会跳过循环尾部的统一等待，必须先补上。"""
                    left = interval / 1000.0 - (time.perf_counter() - cycle)
                    if left > 0:
                        self._stop_event.wait(left)

                user32.SetCursorPos(int(x), int(y))     # 锁定鼠标位置

                self._sync_rect(grabber, x, y, w, h)    # 任何路径改过矩形都要先对齐
                raw = grabber.grab()
                if raw is None:
                    unknown_streak += 1
                    self.emit('warn', '抓屏失败（画面被遮挡或显卡限制）')
                    if unknown_streak >= 4:
                        stop_reason = '连续抓屏失败'
                        break
                else:
                    if self._judge_ocr:
                        # 每帧 OCR 直读：语义判定，读到目标词才点击。
                        # 读不清/否决词一律跳过不点（安全侧），连续 4 次失败才停止。
                        # 先定位文字范围再喂给 OCR：取样框为了给「取消报名」留空间而
                        # 放大，不该让按钮描边/背景一起进识别输入。
                        f_shape = self._probe.scan(raw, w, h)
                        box = f_shape.bbox if f_shape.ok else None
                        out = self._recheck.check(raw, w, h, box) if self._recheck else None
                        if out is None or not out.ok:
                            unknown_streak += 1
                            note = out.note if out is not None else 'OCR 引擎未启用'
                            self._set_snap(clicks, 0.0, 'unknown')
                            self.emit('warn', f'#{clicks + 1:03d}  OCR 判定未完成'
                                              f'（{note}），跳过不点')
                            if unknown_streak >= 4:
                                stop_reason = f'连续无法判定（{note}）'
                                break
                        elif out.verdict == V_SUCCESS:
                            self._set_snap(clicks, out.score, 'stopped')
                            self.emit('stop', f'#{clicks + 1:03d}  OCR 读到「{out.text}」'
                                              f'（{out.score:.2f}）→ 报名成功，立即停止')
                            stop_reason = f'OCR 读到「{out.text}」，判定为报名成功'
                            break
                        elif out.verdict == V_TARGET:
                            # 截断复核（仅在读到目标词、即将点击时做）：若这枚「报名」
                            # 其实是「取消报名」被取样框截断出的碎片，其包围盒必顶到
                            # 框边；干净的完整「报名」四周留白充足。注意画面杂物多的
                            # 场景包围盒会被周边内容撑大而频繁误触发——所以：
                            #   ① 放大只是尽力而为的复核（限次），放大后 OCR 读得动
                            #      才采信几何结论；
                            #   ② 放大无果时信任 OCR 的语义判定继续点击，绝不因此
                            #      永久停摆；只有启动时余量从未达标的运行（strict）
                            #      才保持"带疑不点"。
                            e = self._probe.edge
                            bx0, by0, bx1, by1 = f_shape.bbox
                            touching = (f_shape.ok and (bx0 <= e or by0 <= e
                                        or bx1 >= w - e or by1 >= h - e))
                            if not touching:
                                unknown_streak = 0
                                clicks += 1
                                self._set_snap(clicks, out.score, 'click')
                                self.emit('click', f'#{clicks:03d}  OCR 读到「{out.text}」'
                                                  f'（{out.score:.2f}）→ 点击')
                                send_left_click(x, y, 15)
                            else:
                                acted = False
                                if enlarge_left > 0:
                                    enlarge_left -= 1
                                    nxt = self._next_roi_idx(w)
                                    cal = (self._calibrate_roi(grabber, x, y,
                                                               start_idx=nxt,
                                                               fallback=False)
                                           if nxt is not None else None)
                                    if cal and cal[0] == 'success':
                                        self._set_snap(clicks, 0.0, 'stopped')
                                        self.emit('stop', f'#{clicks + 1:03d}  文字变宽顶到'
                                                          f'取样框边缘，放大后 OCR 读到'
                                                          f'「{cal[1]}」→ 报名成功，立即停止')
                                        stop_reason = f'OCR 读到「{cal[1]}」，判定为报名成功'
                                        break
                                    if cal:
                                        w, h = cal[1], cal[2]
                                        unknown_streak = 0
                                        self.emit('warn', f'#{clicks + 1:03d}  文字顶到取样'
                                                          f'框边缘（可能截断），取样框已放大到'
                                                          f' {w}x{h}，重新判定')
                                        acted = True
                                    else:
                                        # 放大无果：把抓屏矩形恢复回当前尺寸，
                                        # 否则后续帧的宽高与字节数错位，全部判定失效
                                        self._sync_rect(grabber, x, y, w, h)
                                if not acted:
                                    if self._strict_edge:
                                        unknown_streak += 1
                                        self.emit('warn', f'#{clicks + 1:03d}  读到'
                                                          f'「{out.text}」但文字顶到取样框'
                                                          f'边缘（严格模式：启动时余量未达'
                                                          f'标），跳过不点')
                                        if unknown_streak >= 4:
                                            stop_reason = '文字持续顶边（严格模式不带疑点击）'
                                            break
                                    else:
                                        unknown_streak = 0
                                        clicks += 1
                                        self._set_snap(clicks, out.score, 'click')
                                        self.emit('warn', f'#{clicks:03d}  文字顶到取样框'
                                                          f'边缘，但放大复核无果；信任 OCR '
                                                          f'读到的「{out.text}」'
                                                          f'（{out.score:.2f}）→ 点击')
                                        send_left_click(x, y, 15)
                                pace()
                                continue
                        else:   # V_VETO / V_UNKNOWN
                            unknown_streak += 1
                            self._set_snap(clicks, out.score, 'unknown')
                            extra = f'｜截图 {out.debug_path}' if out.debug_path else ''
                            self.emit('warn', f'#{clicks + 1:03d}  OCR 读到'
                                              f'「{out.text or "(未读到文字)"}」'
                                              f'（{out.label}），跳过不点{extra}')
                            if unknown_streak >= 4:
                                stop_reason = (f'连续无法识别（OCR 读到 '
                                               f'{out.text or "空"}，{out.label}）')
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
                            # 形状判定"已变化"→ 先 OCR 复核再决定是否真的停止。
                            # 只有 OCR 正面读回目标词（仍是"报名"）才允许重新唤起；
                            # 成功词/否决词/读不清/复核失败一律维持停止（安全侧）。
                            ocr = self._recheck_stop(raw, w, h, re_arms,
                                                     frame.bbox if frame.ok else None)
                            if ocr is not None and ocr.verdict == V_TARGET:
                                re_arms += 1
                                self.emit('warn', f'#{clicks + 1:03d}  形状判定已变化，但 OCR '
                                                  f'复核读回「{ocr.text}」（置信度 '
                                                  f'{ocr.score:.2f}）→ 判定为瞬时干扰误停，'
                                                  f'重新唤起 {re_arms}/{self._rearm_max}')
                                nb = self._adopt_baseline(grabber, w, h)
                                if nb:
                                    baseline = nb
                                unknown_streak = 0
                                self._set_snap(clicks, info['sim'], 'armed')
                                pace()
                                continue
                            note = ''
                            if ocr is not None:
                                note = f'｜OCR 复核：{ocr.text or "(未读到文字)"}（{ocr.label}）'
                                if ocr.debug_path:
                                    note += f'｜截图 {ocr.debug_path}'
                            self._set_snap(clicks, info['sim'], 'changed')
                            self.emit('stop', self._fmt(clicks + 1, '已不是「报名」', info,
                                                        '立即停止', frame) + note)
                            if ocr is not None and ocr.verdict == V_SUCCESS:
                                stop_reason = f'按钮文字已变更（OCR 读到「{ocr.text}」，判定为报名成功）'
                            elif ocr is not None and ocr.verdict == V_VETO:
                                stop_reason = (f'按钮文字已变更（OCR 读到「{ocr.text}」，'
                                               f'疑似可撤销状态，维持停止不点击）')
                            else:
                                stop_reason = '按钮文字已变更（判定为报名成功/其他状态）'
                            self._set_snap(clicks, info['sim'], 'stopped')
                            break

                pace()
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
