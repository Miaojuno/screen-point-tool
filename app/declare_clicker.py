"""
@Description: 宣战连点——OCR 判定「确认宣战」按钮，按钮上方出现确认弹框后停止连点、
              直接发送回车（游戏里回车等价于点「是」），再用一次复核判定是否成功
@Author: chenjiex
@Date: 2026-11-14
@Version: 3.0
"""

import threading
import time
from dataclasses import dataclass
from datetime import datetime

from .ocr import INSTALL_HINT, V_SUCCESS, V_TARGET, get_declare_rechecker
from .vision import (ScreenGrabber, ScreenGrid, TextProbe, evaluate_frame,
                     make_baseline)
from .wininput import (VK_RETURN, activate_window, foreground_hwnd,
                       foreground_window_title, screen_size, send_key,
                       send_left_click, user32, window_hwnd_at, window_title_at)

# 判定带与按钮之间的留白（像素），避免把按钮自身算进"上方区域"
BAND_GAP = 30

# 按钮取样框自适应阶梯（每级约上一级的 1.35 倍）。不同分辨率/DPI/界面缩放下
# 「确认宣战」的实际尺寸差异很大，固定尺寸在别的机器上总要手调，改为从小到大试探。
# 最高两级是给 2K/4K + 高缩放留的余量（4 个汉字在 200% 缩放下能到 150~200px 宽）。
ROI_SIZES = ((110, 30), (146, 40), (196, 54), (250, 66), (330, 88), (440, 116))

# 检测带逐格比对的变化阈值（灰度差）
BLOCK_THR = 22

# 「确认宣战」按钮的默认文字（形状比对兜底时用于日志）
BUTTON_TEXT = '确认宣战'

# 确认弹框的判据：OCR 必须在新出现的那块画面里读到确认语句，才认定弹框出现。
# 粗格比对只能说明"有新画面"——提示气泡、公告、面板动画都会触发它，
# 所以格数只当"候选"，最终由 OCR 说了算（句式容错见 _probe_dialog）。
DIALOG_KEYWORDS = ('是否要确认宣战', '是否确认宣战', '是否要确认', '是否确认')


@dataclass
class _Verdict:
    """一帧按钮判定的结果。"""

    action: str             # click（可点）/ skip（跳过不点）/ stop（立即停止）
    note: str = ''          # 日志文案
    score: float = 0.0      # 置信度/相似度，仅用于徽标显示
    roi: tuple = None       # 需要切换到的取样框尺寸 (w, h)
    expanded: bool = False  # 是否消耗了一次"放大复核"机会


class DeclareClicker:
    """宣战连点引擎（OCR 判定 + 回车确认）。

    只有两个热键：开始（取样 + 启动）/ 停止。

    流程：
      1. 鼠标放到「确认宣战」上按开始热键 → OCR 当场确认读到「确认宣战」，并在
         按钮上方圈出一条检测带、记下这条带的画面作为基准，随即开始连点；
      2. 每轮先比对**按钮上方这条带**：格数达标只是"候选"，还要 OCR 在新出现的
         那块画面里读到「是否要确认宣战」这类确认语句，才算真的出现确认弹框；
      3. 弹框确认后不再去定位「是」再移动鼠标点击：直接发一次回车——游戏里回车的
         默认焦点就是「是」，既不受坐标准确性影响，也不用管「是」出现在哪儿；
      4. 回车后复核**一次**：检测带恢复（弹框关闭）或 OCR 读到成功词，任一成立
         即判定成功并结束；都没成立则再发一次回车（上限可配），全程不盲点。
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
        self._recheck = None            # 宣战关键词的 OCR 识别器（未启用时为 None）
        self._ocr_mode = False          # True=每帧 OCR 直读；False=形状指纹兜底
        self._fixed_box = None          # 形状指纹兜底时锁定的文字区域
        self._fixed_thr = None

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

    @staticmethod
    def _resolve_size(value, screen: int, min_px: int) -> int:
        """把配置里的尺寸换算成像素：0<值≤1 视为占屏幕的比例，否则就是像素。

        比例写法的意义：不同机器分辨率/缩放差别很大（1080p/2K/4K + 100%/150%/200%），
        固定像素在 4K 上会相对变小、盖不住弹框。默认 0.52x0.42 在任何屏幕上都是
        "屏幕宽一半、高四成"，与在 1080p 上填 1000x420 等效。
        """
        try:
            v = float(value)
        except (TypeError, ValueError):
            v = 0.0
        px = int(round(screen * v)) if 0 < v <= 1 else int(v)
        return max(min_px, min(screen, px))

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
        min_blocks = max(4, int(cfg.get('min_blocks', 15)))

        x, y = int(x), int(y)
        sw, sh = screen_size()
        # 检测带尺寸默认按屏幕比例给（0.52 x 0.42），不同分辨率/缩放自动跟着变；
        # 填大于 1 的数才按像素理解（老配置和手工微调都还能用）。
        band_w = self._resolve_size(cfg.get('band_w', 0.52), sw, 200)
        band_h = self._resolve_size(cfg.get('band_h', 0.42), sh, 120)

        self._ocr_mode = False
        self._recheck = None
        self._fixed_box = None
        self._fixed_thr = None

        # ---- 1. 确认按钮当前状态（OCR 直读 / 形状指纹兜底） ----
        grabber_a = ScreenGrabber()
        init = self._init_button(grabber_a, x, y, w, h, cfg)
        if init is None:
            grabber_a.close()
            return False
        mode, w, h, baseline = init
        self._ocr_mode = (mode == 'ocr')
        rc = self._recheck

        # ---- 2. 圈出按钮上方的检测带 ----
        # 留白按按钮尺寸走（比固定 30px 更抗分辨率差异），避免把按钮自身的
        # 悬停高亮/提示圈进检测带。
        gap = max(BAND_GAP, h)
        bw = min(band_w, sw)
        bx0 = max(0, min(x - bw // 2, sw - bw))
        by1 = max(1, y - gap)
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
        # 候选阈值随检测带格数放大：2K/4K 下检测带格数多得多，固定 15 格会被
        # 地图上的零散动画频繁触发（每次触发都要做一次 OCR 复核，拖慢连点）。
        dialog_blocks = max(min_blocks, int(gw * gh * 0.03))
        dialog_blocks = max(4, min(dialog_blocks, gw * gh // 4))

        self._stop_event.clear()
        self._manual_reason = '用户停止'
        self._running = True
        self._set_snap(0, 1.0, 'armed')

        if self._ocr_mode:
            self.emit('info', f'▶ 启动：按钮 ({x}, {y})｜判定 OCR 每帧直读｜'
                              f'取样框 {w}x{h}｜间隔 {interval}ms｜读到'
                              f'「{rc.target[0]}」点击｜读到'
                              f'「{"、".join(rc.success)}」停止')
        else:
            self.emit('info', f'▶ 启动：按钮 ({x}, {y})｜判定 形状指纹｜'
                              f'取样框 {w}x{h}｜间隔 {interval}ms')
            self.emit('info', f'　判定口径：文字宽 {baseline["width"]}px｜'
                              f'像素 {baseline["pixels"]}｜阈值 {baseline.get("thr")}')
        self.emit('info', f'　检测带（按钮上方）：({bx0},{by0})-({bx0 + bw},{by1}) '
                          f'＝ {bw}x{bh}｜屏幕 {sw}x{sh}｜网格 {gw}x{gh}｜'
                          f'弹框判定 {dialog_blocks} 格')
        retry = max(1, int(cfg.get('enter_retry', 3)))
        self.emit('info', f'　弹框出现后：直接发送回车（等效于点「是」）→ 复核一次判定成功'
                          f'｜回车最多 {retry} 次')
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
                  grabber_a, grabber_b, bx0, by0, bw, bh, gw, gh, base_grid,
                  window_hwnd_at(x, y)),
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

    # ------------------------------------------------------------------ 按钮初始化

    def _resolve_rechecker(self, cfg: dict):
        """按配置拿到宣战用 OCR 识别器；不可用时返回 None（回退形状比对）。"""
        if not bool(cfg.get('ocr_judge', True)):
            self.emit('info', '　判定方式：形状比对（OCR 每帧判定已在配置中关闭）')
            return None
        rc = get_declare_rechecker(cfg)
        if not rc.installed():
            self.emit('info', f'　判定方式：形状比对（未安装 rapidocr_onnxruntime，'
                              f'{INSTALL_HINT} 后可用 OCR 每帧直读）')
            return None
        if not rc.available:
            self.emit('warn', f'　判定方式：形状比对（OCR 引擎加载失败：'
                              f'{rc.unavailable_reason}）')
            return None
        return rc

    def _init_button(self, grabber, x: int, y: int, w: int, h: int, cfg: dict):
        """确认按钮当前可宣战，并确定判定方式。

        返回 ('ocr', w, h, None) / ('shape', w, h, baseline)；不可启动时返回 None
        （失败原因已写入日志）。
        """
        rc = self._resolve_rechecker(cfg)
        if rc is not None:
            self._recheck = rc
            if bool(cfg.get('roi_auto', True)):
                cal = self._calibrate_roi(grabber, x, y)
                if cal is None:
                    self.emit('stop', f'启动失败：取样框从 {ROI_SIZES[0][0]}x'
                                      f'{ROI_SIZES[0][1]} 逐级放大到 {ROI_SIZES[-1][0]}x'
                                      f'{ROI_SIZES[-1][1]} 仍未读到「{rc.target[0]}」；'
                                      f'请确认鼠标放在按钮文字上、游戏为窗口化模式，'
                                      f'或在设置中关闭自适应改用手动取样框')
                    return None
                if cal[0] == 'success':
                    self.emit('stop', f'启动中止：OCR 读到「{cal[1]}」，按钮已不是可宣战'
                                      f'状态（已宣战/已取消），拒绝启动')
                    return None
                self.emit('info', f'　取样框自适应：命中 {cal[1]}x{cal[2]}'
                                  f'（第 {cal[0] + 1}/{len(ROI_SIZES)} 级）')
                return ('ocr', cal[1], cal[2], None)

            try:
                grabber.set_rect(x - w // 2, y - h // 2, w, h)
                raw = grabber.grab()
            except Exception as e:
                self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
                return None
            if raw is None:
                self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
                return None
            f0 = self._probe.scan(raw, w, h)     # 手动取样框同样紧贴文字识别
            out = rc.check(raw, w, h, f0.bbox if f0.ok else None)
            if out.ok and out.verdict == V_TARGET:
                self.emit('info', f'　判定方式：OCR 每帧直读（初始已读到「{out.text}」）')
                return ('ocr', w, h, None)
            if out.ok and out.verdict == V_SUCCESS:
                self.emit('stop', f'启动中止：OCR 读到「{out.text}」，按钮已不是可宣战'
                                  f'状态（已宣战/已取消），拒绝启动')
                return None
            self.emit('stop', f'启动失败：OCR 未读到「{rc.target[0]}」（读到 '
                              f'{out.text or "(空)"}），请把鼠标准确放在按钮文字上'
                              f'（当前取样框 {w}x{h}）')
            return None

        # ---- 形状指纹兜底：未安装/未启用 OCR 时与旧版行为一致 ----
        try:
            grabber.set_rect(x - w // 2, y - h // 2, w, h)
            raw = grabber.grab()
        except Exception as e:
            self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
            return None
        if raw is None:
            self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
            return None
        frame = self._probe.scan(raw, w, h)
        if frame.peak < 24:
            self.emit('stop', f'启动失败：取样框内画面全黑（最亮值 {frame.peak}），'
                              f'请确认游戏为窗口化/无边框窗口模式')
            return None
        if not frame.ok:
            self.emit('stop', f'启动失败：{frame.reason}，请把鼠标放在「{BUTTON_TEXT}」'
                              f'按钮文字上')
            return None
        baseline = make_baseline(frame, w, h)
        baseline['point'] = [x, y]
        self._fixed_box = tuple(baseline['bbox']) if baseline.get('bbox') else None
        self._fixed_thr = baseline.get('thr')
        return ('shape', w, h, baseline)

    # ------------------------------------------------------------------ OCR 取样框自适应

    def _calibrate_roi(self, grabber, x: int, y: int, start_idx: int = 0,
                       fallback: bool = True):
        """从最小尺寸逐级放大，找到"能读到目标词且留有余量"的取样框。

        返回 (级号, w, h)；任一级读到成功词返回 ('success', 文字)；全部失败返回 None。
        余量要求：文字宽 ≤ 核心区 60%、上下各留 2px——宣战成功后按钮文字会变宽
        （如「取消宣战」），取样框必须提前留位，否则变化后的文字被截断，碎片可能
        恰好读成「宣战」而误点（点开撤销确认框，接着按回车就把宣战撤掉了）。
        fallback=True（启动时）：所有级都读到过目标词但余量始终不足时，取最大可用级
        兜底而不是拒绝启动；fallback=False（运行中放大）：不兜底，读不出可靠结果
        就返回 None，由调用方跳过本帧——运行中放大只是复核手段。
        """
        rc = self._recheck
        e = self._probe.edge
        best = None                 # 读到过目标词但余量不足的最大一级 (idx, w, h)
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
            shot = rc.dump_frame(raw, w, h, f'declare_cal{idx + 1}_{w}x{h}_'
                                            f'{out.text or "空"}', box)
            shot_note = f'｜截图 {shot}' if shot else ''
            if out.ok and out.text:
                txt = f'读到「{out.text}」（置信度 {out.score:.2f}）'
            elif out.ok:
                txt = '裁剪与整框都没读到文字'
            else:
                txt = f'未读到文字（{out.note}）'

            if out.ok and out.verdict == V_SUCCESS:
                self.emit('info', tag + txt + ' → 按钮已不是可宣战状态' + shot_note)
                return ('success', out.text)
            if not (out.ok and out.verdict == V_TARGET):
                self.emit('info', tag + txt + f' → 不是「{rc.target[0]}」→ 放大重试'
                                              + shot_note)
                continue
            if not frame.ok:
                self.emit('info', tag + txt + '，但形状上定位不到文字 → 放大重试'
                                              + shot_note)
                continue
            bx0, by0, bx1, by1 = frame.bbox
            tw, th_ = bx1 - bx0, by1 - by0
            core_w, core_h = w - 2 * e, h - 2 * e
            lim_w = int(0.60 * core_w)          # 成功词更宽，必须提前留位
            lim_h = max(8, core_h - 4)          # 上下各留 2px，字形不被竖着切
            if tw > lim_w or th_ > lim_h:
                best = (idx, w, h)
                self.emit('info', tag + txt + f'，但余量不足（文字 {tw}x{th_}px，'
                                              f'核心区上限 {lim_w}x{lim_h}px）'
                                              f'→ 放大重试' + shot_note)
                continue
            self.emit('info', tag + txt + f' ✓ 命中（文字 {tw}x{th_}px，'
                                          f'紧贴裁剪 {tw + 4}x{th_ + 4}，余量充足）'
                                          + shot_note)
            return (idx, w, h)
        if best and fallback:
            idx, w, h = best
            # 循环里矩形已停在最后一级，这里返回的是兜底级：不对齐的话后续每帧
            # 抓到的字节数与宽高不符，reshape 会直接失败。
            self._sync_rect(grabber, x, y, w, h)
            self.emit('warn', f'　自适应：各级余量均不足，取最大可用级 {w}x{h} 兜底')
            return (idx, w, h)
        return None

    @staticmethod
    def _sync_rect(grabber, x: int, y: int, w: int, h: int) -> None:
        """把抓屏矩形对齐到判定用的 (w, h)（校准会临时把矩形改成别的尺寸）。"""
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

    # ------------------------------------------------------------------ 每帧判定

    def _judge_ocr(self, ga, x: int, y: int, w: int, h: int,
                   can_expand: bool) -> _Verdict:
        """OCR 直读按钮文字：只有读到目标词才点击。

        读不清/否决词一律跳过不点（安全侧）。读到成功词说明按钮已不是可宣战状态，
        立即停止——这条很关键：宣战后按钮常变成「取消宣战」，误点会弹出撤销确认框，
        紧接着按回车就把刚宣的战撤掉了。
        """
        self._sync_rect(ga, x, y, w, h)
        raw = ga.grab()
        if raw is None:
            return _Verdict('skip', '抓屏失败（画面被遮挡或显卡限制）')
        # 先定位文字范围再喂给 OCR：取样框为「取消宣战」留了空间，不该让按钮
        # 描边/背景一起进识别输入。
        f_shape = self._probe.scan(raw, w, h)
        box = f_shape.bbox if f_shape.ok else None
        try:
            out = self._recheck.check(raw, w, h, box)
        except Exception as e:
            return _Verdict('skip', f'OCR 判定异常 {type(e).__name__}: {e}')

        if not out.ok:
            return _Verdict('skip', f'OCR 判定未完成（{out.note}），跳过不点')
        if out.verdict == V_SUCCESS:
            return _Verdict('stop', f'OCR 读到「{out.text}」（{out.score:.2f}）'
                                    f'→ 按钮已不是可宣战状态，立即停止（不再点击）',
                            out.score)
        if out.verdict != V_TARGET:
            return _Verdict('skip', f'OCR 读到「{out.text or "(未读到文字)"}」'
                                    f'（{out.label}），跳过不点', out.score)

        # 读到目标词：先做一次"文字是否顶到取样框边缘"的截断复核
        e = self._probe.edge
        bx0, by0, bx1, by1 = f_shape.bbox
        touching = f_shape.ok and (bx0 <= e or by0 <= e
                                   or bx1 >= w - e or by1 >= h - e)
        if not touching:
            return _Verdict('click', f'OCR 读到「{out.text}」（{out.score:.2f}）→ 点击',
                            out.score)
        if can_expand:
            nxt = self._next_roi_idx(w)
            cal = (self._calibrate_roi(ga, x, y, start_idx=nxt, fallback=False)
                   if nxt is not None else None)
            if cal and cal[0] == 'success':
                return _Verdict('stop', f'文字变宽顶到取样框边缘，放大后 OCR 读到'
                                        f'「{cal[1]}」→ 按钮已不是可宣战状态，立即停止',
                                out.score, None, True)
            if cal:
                return _Verdict('skip', f'文字顶到取样框边缘（可能截断），取样框已放大到'
                                        f' {cal[1]}x{cal[2]}，重新判定',
                                out.score, (cal[1], cal[2]), True)
            self._sync_rect(ga, x, y, w, h)     # 放大无果：矩形必须复位
        return _Verdict('click', f'OCR 读到「{out.text}」（{out.score:.2f}）'
                                 f'（文字顶边但放大复核无果，信任 OCR 语义判定）→ 点击',
                        out.score)

    def _judge_shape(self, ga, x: int, y: int, w: int, h: int,
                     baseline: dict, sim_thr: float) -> _Verdict:
        """形状指纹兜底判定（未安装/未启用 OCR 时与旧版行为一致）。"""
        self._sync_rect(ga, x, y, w, h)
        raw = ga.grab()
        if raw is None:
            return _Verdict('skip', '抓屏失败（画面被遮挡或显卡限制）')
        frame = self._probe.scan(raw, w, h, invert=baseline.get('invert'),
                                 fixed_box=self._fixed_box, thr=self._fixed_thr)
        if not frame.ok:
            return _Verdict('skip', f'无法识别（{frame.reason}），跳过不点')
        ok, info = evaluate_frame(frame, baseline, sim_thr)
        detail = (f'相似度={info["sim"]:.2f}  宽度比={info["rw"]:.2f}  '
                  f'像素比={info["rp"]:.2f}  越界={info["votes"]}/3')
        if ok:
            return _Verdict('click', f'{detail}  → 识别为「{BUTTON_TEXT}」，点击',
                            info['sim'])
        return _Verdict('skip', f'{detail}  → 按钮状态与基准不符，暂不点击',
                        info['sim'])

    # ------------------------------------------------------------------ 弹框判定

    def _analyze_band(self, view, bw: int, bh: int, gw: int, gh: int, base_grid):
        """比对检测带，返回最大连通块 (格数, 用于 OCR 的搜索框)。

        搜索框 = 连通块的**包围盒**（外扩一格）：弹框是"整块出现"，标题在左上、
        是/否按钮在右下，任何"取一半大小/居中"的裁剪都可能切掉标题——实测那样
        各种缩放下都只读到「是否」或「确认宣战？」，关键词永远匹配不上。
        """
        _, _, vals = self._grid.build(view, bw, bh)
        flags = self._grid.changed(base_grid, vals, BLOCK_THR)
        n, gx0, gy0, gx1, gy1, _mcx, _mcy = self._grid.largest_cluster(flags, gw, gh)
        b = self._grid.block
        pad = b                      # 四周各外扩一格，避免贴着文字切
        box = (max(0, gx0 * b - pad), max(0, gy0 * b - pad),
               min(bw, (gx1 + 1) * b + pad), min(bh, (gy1 + 1) * b + pad))
        return n, box

    def _probe_dialog(self, view, bw: int, bh: int, box):
        """用 OCR 判断"按钮上方新出现的东西"到底是不是宣战确认框。

        粗格比对只能说明"有新画面"：提示气泡、公告、面板动画、目标高亮都会触发它，
        所以这里把新出现的那块区域读一次文字，只有读到「是否要确认宣战」这类确认
        语句才算弹框（句式兜底：「是否」+「宣战/确认」，容忍 OCR 偶发错字）。
        先读连通块包围盒（弹框标题就在里面）；没读到关键词再退化为整条检测带，
        兜住"包围盒被聊天/提示带偏、只圈到弹框一角"的情况。

        返回 (是否确认弹框, 说明, 是否读到了任何文字)。第三项用来区分"画面里确实
        有别的东西"（读到了公告之类）和"一个字都没读到"（可能是弹框淡入中）：
        后者值得很快再复核一次。
        """
        rc = self._recheck
        if rc is None:
            # 形状指纹兜底模式没有 OCR，只能沿用"画面变化即弹框"的旧判据
            return True, '按画面变化判定弹框（OCR 未启用，读不了确认语句）', True

        keywords = tuple(self._get_config().get('ocr_dialog') or DIALOG_KEYWORDS)
        notes = []
        any_text = False
        for raw, rw, rh, tag in self._probe_regions(view, bw, bh, box):
            try:
                out = rc.read_region(raw, rw, rh)
            except Exception as e:
                notes.append(f'{tag}识别异常 {type(e).__name__}: {e}')
                continue
            if not out.ok:
                notes.append(f'{tag}识别未完成（{out.note}）')
                continue
            text = self._norm(out.text)
            if not text:
                notes.append(f'{tag}没读到文字')
                continue
            any_text = True
            shown = out.text if len(out.text) <= 40 else f'{out.text[:40]}…'
            hit = next((k for k in keywords if k in text), '')
            if hit:
                return True, f'{tag}读到「{shown}」（命中「{hit}」，{out.score:.2f}）', True
            if '是否' in text and ('宣战' in text or '确认' in text):
                return True, f'{tag}读到「{shown}」（是否…句式，{out.score:.2f}）', True
            notes.append(f'{tag}读到「{shown}」，不是宣战确认框')
        return False, '；'.join(notes) or 'OCR 没读到文字', any_text

    def _probe_regions(self, view, bw: int, bh: int, box):
        """按"先包围盒、后整条"的顺序给出待识别区域：(BGRA 字节, 宽, 高, 标签)。

        包围盒四周各放 25%（弹框的标题、正文、是/否按钮都在里面）；
        整条带只在包围盒明显小于整条带时才补充一次——它慢一倍多，但能兜住
        "包围盒被聊天/飘字带偏、只圈到弹框一角"的情况。
        """
        x0, y0, x1, y1 = box
        pad_x = max(12, (x1 - x0) // 4)
        pad_y = max(8, (y1 - y0) // 4)
        cx0, cy0 = max(0, x0 - pad_x), max(0, y0 - pad_y)
        cx1, cy1 = min(bw, x1 + pad_x), min(bh, y1 + pad_y)
        if cx1 - cx0 >= 8 and cy1 - cy0 >= 8:
            yield self._crop(view, bw, cx0, cy0, cx1, cy1) + ('新出现区域',)
            covered = (cx1 - cx0) * (cy1 - cy0) / float(bw * bh)
            if covered > 0.85:
                return                       # 包围盒已接近整条带，不必重读
        if (cx0, cy0, cx1, cy1) != (0, 0, bw, bh):
            yield bytes(view[:bw * bh * 4]), bw, bh, '整条检测带'

    @staticmethod
    def _crop(view, bw: int, x0: int, y0: int, x1: int, y1: int):
        """从检测带像素视图里裁出一块，返回 (BGRA 字节, 宽, 高)。"""
        x0 = max(0, min(int(bw), int(x0)))
        x1 = max(x0, min(int(bw), int(x1)))
        y0 = max(0, int(y0))
        y1 = max(y0, int(y1))
        w, h = x1 - x0, y1 - y0
        row = w * 4
        out = bytearray(row * h)
        for i in range(h):
            src = ((y0 + i) * bw + x0) * 4
            out[i * row:(i + 1) * row] = bytes(view[src:src + row])
        return bytes(out), w, h

    @staticmethod
    def _norm(text: str) -> str:
        return ''.join(str(text).split()).replace('　', '')

    # ------------------------------------------------------------------ 主循环

    def _loop(self, x, y, w, h, baseline, interval, dialog_blocks,
              ga, gb, bx0, by0, bw, bh, gw, gh, base_grid, game_hwnd):
        cfg = self._get_config()
        sim_thr = float(cfg.get('similarity', 0.75))
        probe_gap = max(200, int(cfg.get('dialog_probe_ms', 1200))) / 1000.0
        miss_limit = max(1, int(cfg.get('dialog_miss_limit', 3)))
        clicks = 0
        bad_streak = 0
        bad_limit = 4 if self._ocr_mode else 3
        enlarge_left = 2                # 文字可能被截断时的放大复核次数
        stop_reason = '用户停止'
        dialog_found = False
        dialog_box = None
        next_probe = 0.0                # 下一次允许做弹框 OCR 的时间点（误触发冷却）
        misses = 0                      # 连续"有变化但不是弹框"的次数
        t_start = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                cycle = time.perf_counter()

                # ① 先看按钮上方这条带：是否新出现了一大片画面
                view = gb.grab_view()
                if view is not None:
                    n, box = self._analyze_band(view, bw, bh, gw, gh, base_grid)
                    if n < dialog_blocks:
                        misses = 0
                    elif time.perf_counter() >= next_probe:
                        # ② 格数达标只是"候选"：必须 OCR 读到确认语句才算弹框，
                        #    否则提示气泡/公告/面板动画都会被当成弹框（会误按回车）。
                        confirmed, note, had_text = self._probe_dialog(view, bw, bh, box)
                        if confirmed:
                            dialog_found = True
                            dialog_box = box
                            self.emit('click', f'#{clicks + 1:03d}  按钮上方新增 {n} 格'
                                               f'（阈值 {dialog_blocks}），OCR {note}'
                                               f' → 确认是宣战确认框，停止连点，准备发送回车')
                            break
                        misses += 1
                        # 读到了别的文字（公告/气泡）→ 按冷却间隔再来；
                        # 一个字都没读到 → 可能是弹框淡入，很快重试一次。
                        gap = probe_gap if had_text else min(probe_gap, 0.5)
                        next_probe = time.perf_counter() + gap
                        self.emit('warn', f'#{clicks + 1:03d}  按钮上方新增 {n} 格，但 {note}'
                                          f' → 判定为误触发，继续连点（{misses}/{miss_limit}）')
                        if misses >= miss_limit:
                            # 同一处干扰会一直触发：把当前画面采纳为新基准，
                            # 之后只有再出现"新的变化"才复核（否则每一轮都要 OCR）。
                            _, _, base_grid = self._grid.build(view, bw, bh)
                            misses = 0
                            self.emit('info', '　同一处干扰反复触发：已把当前画面采纳为'
                                              '检测带基准，后续只在出现新画面时才复核')

                # ③ 复核按钮，仍是「确认宣战」才点
                user32.SetCursorPos(x, y)
                if self._ocr_mode:
                    v = self._judge_ocr(ga, x, y, w, h, enlarge_left > 0)
                    if v.expanded:
                        enlarge_left -= 1
                    if v.roi:
                        w, h = v.roi
                else:
                    v = self._judge_shape(ga, x, y, w, h, baseline, sim_thr)

                if v.action == 'click':
                    bad_streak = 0
                    clicks += 1
                    self._set_snap(clicks, v.score, 'click')
                    self.emit('click', f'#{clicks:03d}  {v.note}')
                    send_left_click(x, y, 15)
                elif v.action == 'stop':
                    self._set_snap(clicks, v.score, 'stopped')
                    self.emit('stop', f'#{clicks + 1:03d}  {v.note}')
                    stop_reason = v.note
                    break
                else:
                    bad_streak += 1
                    self._set_snap(clicks, v.score, 'unknown')
                    self.emit('warn', f'#{clicks + 1:03d}  {v.note}')
                    if bad_streak >= bad_limit:
                        stop_reason = f'连续无法确认按钮状态（{v.note}）'
                        break

                wait = interval / 1000.0 - (time.perf_counter() - cycle)
                if wait > 0:
                    self._stop_event.wait(wait)
            else:
                stop_reason = self._manual_reason

            # ④ 弹框已确认出现：发回车确认，并复核一次
            if dialog_found and not self._stop_event.is_set():
                stop_reason = self._confirm(ga, gb, x, y, w, h, bx0, by0, bw, bh,
                                            dialog_box, base_grid, (gw, gh),
                                            dialog_blocks, clicks, game_hwnd)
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

    # ------------------------------------------------------------------ 回车确认

    def _confirm(self, ga, gb, x, y, w, h, bx0, by0, bw, bh, box, base_grid,
                 grid_info, dialog_blocks, clicks, game_hwnd):
        """弹框出现后直接发回车，然后复核一次判定成功与否。

        不再定位「是」再移动鼠标点击：游戏里回车的默认焦点就是「是」，不受坐标
        准确性/DPI 偏移影响，也不用管「是」在左边还是右边。
        """
        cfg = self._get_config()
        retry = max(1, int(cfg.get('enter_retry', 3)))
        wait_ms = max(100, int(cfg.get('confirm_wait_ms', 450)))

        lx0, ly0, lx1, ly1 = box
        self.emit('info', f'　弹框范围（屏幕坐标）≈ ({bx0 + lx0},{by0 + ly0})-'
                          f'({bx0 + lx1},{by0 + ly1})；不定位「是」，直接发送回车')

        for attempt in range(1, retry + 1):
            if self._stop_event.is_set():
                return self._manual_reason
            if not self._ensure_foreground(game_hwnd):
                return '游戏窗口不在前台，回车无法送达（请点回游戏窗口后重试）'

            self._set_snap(clicks, self._snap.get('sim', 0.0), 'confirm')
            self.emit('info', f'　第 {attempt}/{retry} 次发送回车'
                              f'（VK 0x{VK_RETURN:02X}）')
            send_key(VK_RETURN, 30)
            # 逐次放宽等待：首次 0.45s 即可覆盖正常关闭动画；后续多留一点时间，
            # 避免"弹框正在关闭"时又补一发回车，把焦点打到别处。
            self._stop_event.wait((wait_ms + (attempt - 1) * 200) / 1000.0)
            if self._stop_event.is_set():
                return self._manual_reason

            ok, note = self._verify_once(ga, gb, x, y, w, h, bw, bh,
                                         base_grid, grid_info, dialog_blocks)
            if ok:
                self._set_snap(clicks, self._snap.get('sim', 0.0), 'done')
                self.emit('info', f'　复核通过：{note}')
                return f'已发送回车确认宣战｜{note}'
            self.emit('warn', f'　第 {attempt} 次回车后复核未通过：{note}')

        return (f'已发送回车 {retry} 次但弹框仍未消失：可能是回车没送进游戏'
                f'（窗口未激活/被输入法拦截），或弹框不是宣战确认框'
                f'（可把日志发我排查）')

    def _verify_once(self, ga, gb, x, y, w, h, bw, bh,
                     base_grid, grid_info, dialog_blocks):
        """一次成功判断：检测带是否恢复（弹框关闭）+ OCR 读一次按钮。

        两路信号任一成立即判定成功；OCR 同时把按钮当前文字写进日志，
        便于事后核对到底宣战成功了还是弹框只是被别的操作关掉了。
        """
        blocks = None
        gone = False
        view = gb.grab_view()
        if view is not None:
            _, _, vals = self._grid.build(view, bw, bh)
            flags = self._grid.changed(base_grid, vals, BLOCK_THR)
            blocks = self._grid.largest_cluster(flags, grid_info[0], grid_info[1])[0]
            gone = blocks < dialog_blocks

        ocr_success = False
        ocr_note = 'OCR 未启用'
        if self._ocr_mode and self._recheck is not None:
            self._sync_rect(ga, x, y, w, h)
            raw = ga.grab()
            if raw is None:
                ocr_note = 'OCR 复核抓屏失败'
            else:
                f_shape = self._probe.scan(raw, w, h)
                try:
                    out = self._recheck.check(
                        raw, w, h, f_shape.bbox if f_shape.ok else None)
                except Exception as e:
                    out = None
                    ocr_note = f'OCR 复核异常 {type(e).__name__}: {e}'
                if out is not None:
                    if out.ok and out.text:
                        ocr_note = (f'OCR 读按钮：「{out.text}」'
                                    f'（{out.score:.2f}，{out.label}）')
                        ocr_success = out.verdict == V_SUCCESS
                    elif out.ok:
                        ocr_note = 'OCR 读按钮：未读到文字'
                    else:
                        ocr_note = f'OCR 读按钮未完成（{out.note}）'

        parts = []
        if blocks is not None:
            parts.append(f'按钮上方新增 {blocks} 格（阈值 {dialog_blocks}）'
                         + ('，弹框已关闭' if gone else '，弹框仍在'))
        else:
            parts.append('弹框检测抓屏失败')
        parts.append(ocr_note)
        return (gone or ocr_success), '；'.join(parts)

    def _ensure_foreground(self, game_hwnd) -> bool:
        """回车是键盘消息，只会送进前台窗口：确认游戏在前台，绝不打进别的程序。"""
        if not game_hwnd:
            self.emit('warn', '　启动时没取到游戏窗口句柄，回车将直接发给当前前台窗口')
            return True
        if foreground_hwnd() == game_hwnd:
            return True

        self.emit('warn', f'　当前前台窗口是「{foreground_window_title() or "(空)"}」，'
                          f'正在切回游戏窗口…')
        activate_window(game_hwnd)
        for _ in range(8):
            self._stop_event.wait(0.08)
            if foreground_hwnd() == game_hwnd:
                return True
        self.emit('warn', '　切换前台失败：本次不发送回车（避免误发到其他程序）')
        return False
