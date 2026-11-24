"""
@Description: 宣战连点——在入口点位持续点击直到游戏弹出宣战框；之后 OCR 读到「确认宣战」
              才点，按钮上方出现确认弹框后停止连点、直接发送回车（游戏里回车等价于点「是」），
              再用一次复核判定是否成功
@Author: chenjiex
@Date: 2026-11-14
@Version: 4.0
"""

import threading
import time
from dataclasses import dataclass
from datetime import datetime

from .ocr import (INSTALL_HINT, V_SUCCESS, V_TARGET, V_VETO,
                  get_declare_rechecker)
from .vision import (ScreenGrabber, ScreenGrid, TextProbe, evaluate_frame,
                     make_baseline)
from .wininput import (VK_RETURN, activate_window, foreground_hwnd,
                       foreground_window_title, screen_size, send_key,
                       send_left_click, user32, window_hwnd_at, window_title_at)

# 判定带与按钮之间的留白（像素），避免把按钮自身算进"上方区域"
BAND_GAP = 30

# 按钮取样框尺寸阶梯（每级约上一级的 1.35 倍）。不同分辨率/DPI/界面缩放下
# 「确认宣战」的实际尺寸差异很大，文字顶到取样框边缘（可能被截断）时沿阶梯逐级放大。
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

# 阶段一每隔多久汇报一次"还在预连点"（秒）。预连点可能持续几分钟，每帧都写日志
# 会把日志窗口刷满，真正关键的"转入确认阶段"反而被淹没。
PRE_HEARTBEAT = 5.0

# 转阶段后的第一下点击与"复查检测带"之间等多久（秒）：给游戏几帧把确认弹框画出来。
# 取 100ms 与默认判断间隔同量级——游戏画得慢于这个数时复查会扑空，白付一次 OCR
# （约半秒），所以宁可多等一点。
DIALOG_SETTLE = 0.1

PHASE_PRE = 'pre'            # 阶段一：预连点
PHASE_CONFIRM = 'confirm'    # 阶段二：等确认弹框


@dataclass
class _Verdict:
    """一帧按钮判定的结果。"""

    action: str             # click（可点）/ skip（跳过不点）/ stop（立即停止）/
                            # enter（仅阶段一：读到完整目标词，宣战框已弹出）
    note: str = ''          # 日志文案
    score: float = 0.0      # 置信度/相似度，仅用于徽标显示
    roi: tuple = None       # 需要切换到的取样框尺寸 (w, h)
    expanded: bool = False  # 是否消耗了一次"放大复核"机会
    readable: bool = False  # skip 时：文字清晰可辨、只是与基准不符（不是读不清）


class DeclareClicker:
    """宣战连点引擎。

    游戏里的真实流程是三段：① 在入口按钮上点击（活动没到时间时点了没反应）；
    ② 到时间后这一下点开宣战框，框里的「确认宣战」正好落在同一个屏幕位置；
    ③ 继续点击「确认宣战」弹出「是否要确认宣战?」，点「是」才宣战成功。
    入口按钮和「确认宣战」位置重合，所以全程不挪鼠标，按两个阶段跑：

      阶段一 · 预连点：在当前位置持续点击。此刻读到什么都有可能（入口按钮文字、
        地图……），所以不做"读到才点"的限制——那样活动没到时间就永远点不出去。
        只拦两种危险读数：成功词（「取消宣战」/「已宣战」……）立即停止，否决词跳过不点。
      转阶段：OCR 读到**完整**目标词「确认宣战」（不是「宣战」这种残片）说明宣战框
        已经弹出。这一下照常点击，点完先把整条检测带读一遍再拍基准：宣战框淡入的
        那几帧文字还读不清、按钮却已经能点，阶段一的盲点可能早把确认弹框点出来了，
        直接拍基准会把它拍进去、之后永远发现不了。
      阶段二 · 确认：只有读到目标词才点击；每轮比对按钮上方的检测带，格数达标只是
        "候选"，还要 OCR 在新出现的画面里读到「是否要确认宣战」这类确认语句才算弹框。
      弹框确认后不再去定位「是」再移动鼠标点击：直接发一次回车——游戏里回车的
        默认焦点就是「是」，既不受坐标准确性影响，也不用管「是」出现在哪儿。
      回车后复核**一次**：检测带恢复（弹框关闭）或 OCR 读到成功词，任一成立
        即判定成功并结束；都没成立则再发一次回车（上限可配），全程不盲点。

    预连点靠 OCR 每帧判定：既靠它认出宣战框何时弹出，也靠它拦住「取消宣战」。
    未安装/未启用 OCR 时退回形状比对，但形状没有语义，认不出宣战框何时弹出——
    只能在宣战框已经打开、鼠标停在「确认宣战」上时启动，没有阶段一。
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
        self._snap = {'clicks': 0, 'sim': 0.0, 'state': 'idle',
                      'phase': PHASE_CONFIRM}
        self._recheck = None            # 宣战关键词的 OCR 识别器（未启用时为 None）
        self._ocr_mode = False          # True=每帧 OCR 直读；False=形状指纹兜底
        self._preclick = False          # True=OCR 模式（先预连点，读到完整目标词再转确认阶段）
        self._panel_open = False        # 启动时已读到完整目标词（宣战框已打开）
        self._fixed_box = None          # 形状指纹兜底时锁定的文字区域
        self._fixed_thr = None

    # ------------------------------------------------------------------ 基础

    @property
    def is_running(self) -> bool:
        return self._running

    def snapshot(self) -> dict:
        """徽标用的实时状态。必须是方法而不是 @property：主循环把它本身作为
        "快照提供者"交给徽标（徽标每次轮询调用它取最新值），主控制器结束时也按方法调用。"""
        return dict(self._snap)

    def emit(self, level: str, text: str) -> None:
        ts = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        try:
            self._emit_raw(level, f'{ts}  {text}')
        except Exception:
            pass

    def _set_snap(self, clicks: int, sim: float, state: str,
                  phase: str = None) -> None:
        """更新徽标数据。phase 不传时沿用当前阶段（收尾几个状态只改 state）。"""
        self._snap = {'clicks': clicks, 'sim': sim, 'state': state,
                      'phase': phase or self._snap.get('phase', PHASE_CONFIRM)}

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
        """开始：x/y 是入口按钮的位置（与宣战框里的「确认宣战」同一屏幕位置）。"""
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
        self._preclick = False
        self._panel_open = False
        self._recheck = None
        self._fixed_box = None
        self._fixed_thr = None

        # ---- 1. 读一次点位，确定判定方式 ----
        grabber_a = ScreenGrabber()
        init = self._init_button(grabber_a, x, y, w, h, cfg)
        if init is None:
            grabber_a.close()
            return False
        mode, w, h, baseline = init
        self._ocr_mode = (mode == 'ocr')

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
        self._set_snap(0, 1.0, 'armed',
                       PHASE_PRE if (self._preclick and not self._panel_open)
                       else PHASE_CONFIRM)

        if self._preclick and not self._panel_open:
            rc = self._recheck
            self.emit('info', f'▶ 启动：点位 ({x}, {y})｜阶段一 预连点：在当前位置持续点击'
                              f'｜取样框 {w}x{h}｜间隔 {interval}ms')
            self.emit('info', f'　读到完整「{rc.full}」→ 宣战框已弹出，转入确认阶段｜'
                              f'读到「{"、".join(rc.success)}」→ 已宣战，立即停止')
        elif self._preclick:
            rc = self._recheck
            self.emit('info', f'▶ 启动：按钮 ({x}, {y})｜宣战框已打开，直接进入确认阶段'
                              f'｜判定 OCR 每帧直读｜取样框 {w}x{h}｜间隔 {interval}ms｜'
                              f'读到「{rc.target[0]}」点击｜读到'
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
        self.emit('info', f'　确认弹框出现后：停止连点、直接发送回车（等效于点「是」）'
                          f'→ 复核一次判定成功｜回车最多 {retry} 次')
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
            self.emit('info', '　判定方式：形状比对（OCR 每帧判定已在配置中关闭）——'
                              '没有阶段一预连点，需在宣战框已打开时启动')
            return None
        rc = get_declare_rechecker(cfg)
        if not rc.installed():
            self.emit('info', f'　判定方式：形状比对（未安装 rapidocr_onnxruntime，'
                              f'{INSTALL_HINT} 后可用预连点 + OCR 每帧直读）——'
                              f'没有阶段一预连点，需在宣战框已打开时启动')
            return None
        if not rc.available:
            self.emit('warn', f'　判定方式：形状比对（OCR 引擎加载失败：'
                              f'{rc.unavailable_reason}）——'
                              f'没有阶段一预连点，需在宣战框已打开时启动')
            return None
        return rc

    def _init_button(self, grabber, x: int, y: int, w: int, h: int, cfg: dict):
        """读一次点位，确定判定方式。

        返回 ('ocr', w, h, None) / ('shape', w, h, baseline)；不可启动时返回 None
        （失败原因已写入日志）。

        OCR 模式**不要求**此刻就是「确认宣战」：活动没到时间时这里是入口按钮，
        宣战框还没弹出来，很正常。只在读到成功词时拒绝启动——那是"已宣战/可取消"
        状态，再点就打开了撤销确认框。形状比对没有语义，只能靠这一帧锁定
        「确认宣战」的文字形状，所以要求鼠标已经停在它上面。
        """
        rc = self._resolve_rechecker(cfg)
        try:
            grabber.set_rect(x - w // 2, y - h // 2, w, h)
            raw = grabber.grab()
        except Exception as e:
            self.emit('stop', f'启动失败：抓屏初始化异常 {e}')
            return None
        if raw is None:
            self.emit('stop', '启动失败：抓屏返回空数据（独占全屏模式下无法抓屏）')
            return None

        if rc is not None:
            self._recheck = rc
            f0 = self._probe.scan(raw, w, h)
            out = rc.check(raw, w, h, f0.bbox if f0.ok else None)
            if out.ok and out.verdict == V_SUCCESS:
                self.emit('stop', f'启动中止：OCR 读到「{out.text}」，当前位置已是'
                                  f'已宣战/可取消状态，拒绝启动（再点会打开撤销确认框）')
                return None
            self._preclick = True
            self._panel_open = bool(out.ok and rc.reads_full(out.text))
            if out.ok and out.text:
                where = ('宣战框已打开，将直接进入确认阶段' if self._panel_open
                         else '宣战框未打开，先预连点')
                self.emit('info', f'　判定方式：OCR 每帧直读｜启动时点位读到「{out.text}」'
                                  f'（{out.score:.2f}），{where}')
            else:
                why = f'（{out.note}）' if not out.ok else ''
                self.emit('info', f'　判定方式：OCR 每帧直读｜启动时点位未读到文字{why}，'
                                  f'先预连点')
            return ('ocr', w, h, None)

        # ---- 形状指纹兜底：未安装/未启用 OCR 时与旧版行为一致 ----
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

    # ------------------------------------------------------------------ 取样框放大复核

    def _calibrate_roi(self, grabber, x: int, y: int, start_idx: int):
        """运行中的放大复核：从 start_idx 级起逐级放大，找"能读到目标词且留有余量"的取样框。

        返回 (级号, w, h)；任一级读到成功词返回 ('success', 文字)；没有一级合格返回
        None，由调用方跳过本帧并把取样框复位——放大只是复核手段，读不出可靠结果就不换。
        余量要求：文字宽 ≤ 核心区 60%、上下各留 2px——成功词可能更宽，取样框必须
        提前留位，否则变化后的文字被截断，碎片可能恰好读成「宣战」而误点
        （点开撤销确认框，接着按回车就把宣战撤掉了）。
        """
        rc = self._recheck
        e = self._probe.edge
        for idx in range(start_idx, len(ROI_SIZES)):
            w, h = ROI_SIZES[idx]
            tag = f'　放大复核 {idx + 1}/{len(ROI_SIZES)}：{w}x{h} → '
            try:
                grabber.set_rect(x - w // 2, y - h // 2, w, h)
                raw = grabber.grab()
            except Exception:
                self.emit('info', tag + '抓屏异常，复核中止')
                return None
            if raw is None:
                self.emit('info', tag + '抓屏失败（独占全屏模式下无法抓屏），复核中止')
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
            lim_w = int(0.60 * core_w)          # 成功词可能更宽，必须提前留位
            lim_h = max(8, core_h - 4)          # 上下各留 2px，字形不被竖着切
            if tw > lim_w or th_ > lim_h:
                self.emit('info', tag + txt + f'，但余量不足（文字 {tw}x{th_}px，'
                                              f'核心区上限 {lim_w}x{lim_h}px）'
                                              f'→ 放大重试' + shot_note)
                continue
            self.emit('info', tag + txt + f' ✓ 命中（文字 {tw}x{th_}px，'
                                          f'紧贴裁剪 {tw + 4}x{th_ + 4}，余量充足）'
                                          + shot_note)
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

    @staticmethod
    def _touches_edge(frame, w: int, h: int, edge: int) -> bool:
        """文字是否顶到取样框边缘（多半是被截断了）。"""
        if not frame.ok:
            return False
        bx0, by0, bx1, by1 = frame.bbox
        return bx0 <= edge or by0 <= edge or bx1 >= w - edge or by1 >= h - edge

    # ------------------------------------------------------------------ 每帧判定

    def _judge_ocr(self, ga, x: int, y: int, w: int, h: int,
                   can_expand: bool, pre: bool = False) -> _Verdict:
        """OCR 直读点位文字并裁决。

        pre=False（阶段二）：只有读到目标词才点击。读不清/否决词一律跳过不点（安全侧）。
        读到成功词说明按钮已不是可宣战状态，立即停止——这条很关键：宣战后按钮常变成
        「取消宣战」，误点会弹出撤销确认框，紧接着按回车就把刚宣的战撤掉了。

        pre=True（阶段一·预连点）：入口位置此刻读到什么都有可能，所以除成功词/否决词
        外一律照常点击；读到**完整**目标词（「确认宣战」，而不是「宣战」这种残片）说明
        宣战框已经弹出，返回 enter 交给主循环转阶段。
        """
        self._sync_rect(ga, x, y, w, h)
        raw = ga.grab()
        if raw is None:
            return _Verdict('skip', '抓屏失败（画面被遮挡或显卡限制）')
        # 先定位文字范围再喂给 OCR：取样框为成功词留了空间，不该让按钮描边/背景
        # 一起进识别输入。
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
        if pre:
            return self._judge_pre(out, f_shape, w, h)
        if out.verdict != V_TARGET:
            return _Verdict('skip', f'OCR 读到「{out.text or "(未读到文字)"}」'
                                    f'（{out.label}），跳过不点', out.score)

        # 读到目标词：先做一次"文字是否顶到取样框边缘"的截断复核
        if not self._touches_edge(f_shape, w, h, self._probe.edge):
            return _Verdict('click', f'OCR 读到「{out.text}」（{out.score:.2f}）→ 点击',
                            out.score)
        if can_expand:
            nxt = self._next_roi_idx(w)
            cal = (self._calibrate_roi(ga, x, y, start_idx=nxt)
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

    def _judge_pre(self, out, f_shape, w: int, h: int) -> _Verdict:
        """阶段一的裁决：能点就点，只拦危险读数；读到完整目标词就转阶段。"""
        rc = self._recheck
        shown = out.text or '(未读到文字)'
        if out.verdict == V_VETO:
            return _Verdict('skip', f'OCR 读到「{out.text}」（否决词，疑似「取消宣战」'
                                    f'没读全），跳过不点')
        if out.verdict == V_TARGET and rc.reads_full(out.text):
            return _Verdict('enter', f'OCR 读到完整「{out.text}」（{out.score:.2f}）'
                                     f'→ 宣战框已弹出', out.score)

        # 文字顶到取样框边缘：可能就是「确认宣战」被取样框截断了（只读出「宣战」
        # 「认宣战」之类，甚至读成别的字），不放大就永远读不到完整目标词、进不了
        # 阶段二。沿阶梯放大一级再看——入口位置原本就有贴边的大图形时也会走到这里，
        # 代价只是取样框变大、每级跳过一帧，到阶梯顶为止。
        nxt = self._next_roi_idx(w)
        if nxt is not None and self._touches_edge(f_shape, w, h, self._probe.edge):
            nw, nh = ROI_SIZES[nxt]
            return _Verdict('skip', f'OCR 读到「{shown}」，文字顶到取样框边缘'
                                    f'（可能是「{rc.full}」被截断）→ 取样框放大到 '
                                    f'{nw}x{nh} 重新判定',
                            out.score, (nw, nh), True)
        return _Verdict('click', f'预连点：OCR 读到「{shown}」（{out.label}），不是完整'
                                 f'「{rc.full}」→ 照常点击', out.score)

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
                        info['sim'], readable=True)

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
        pre_clicks = 0               # 阶段一共点了多少次（只用于收尾汇报）
        bad_streak = 0
        bad_limit = 4 if self._ocr_mode else 3
        enlarge_left = 2             # 阶段二：文字可能被截断时的放大复核次数
        stop_reason = None           # 循环里没定下结束原因 → 手动停止
        dialog_found = False
        dialog_box = None
        next_probe = 0.0             # 下一次允许做弹框 OCR 的时间点（误触发冷却）
        misses = 0                   # 连续"有变化但不是弹框"的次数
        dialog_grid = None           # 确认弹框被认出来的那一刻的检测带画面（复核用）
        dialog_in_baseline = False   # 检测带基准里是否拍进了确认弹框（见 ⑤）
        # 转阶段后的第一下点击做完，要不要先把整条检测带读一遍（见 ⑤）。
        entry_probe = False
        next_heartbeat = 0.0
        phase = PHASE_PRE if self._preclick else PHASE_CONFIRM
        t_start = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                cycle = time.perf_counter()
                entry_probe = False

                if phase == PHASE_PRE:
                    # ① 阶段一只管点击：不看按钮上方（不做格数比对，更不做弹框 OCR）。
                    #    宣战框弹出前后按钮上方怎么变都无所谓，不能让任何东西打断点击。
                    user32.SetCursorPos(x, y)
                    v = self._judge_ocr(ga, x, y, w, h, True, pre=True)
                    if v.roi:
                        w, h = v.roi
                    if v.action == 'enter':
                        # ② 宣战框已弹出：转入确认阶段。这一下点击照常执行，不浪费一帧；
                        #    检测带基准等点完、复查完再拍（见 ⑤）。
                        phase = PHASE_CONFIRM
                        entry_probe = True
                        bad_streak = 0
                        misses = 0
                        next_probe = 0.0
                        self.emit('info', f'◉ {v.note} → 转入确认阶段：之后只有读到'
                                          f'「{self._recheck.target[0]}」才点击，并盯住'
                                          f'按钮上方的确认弹框')
                        v = _Verdict('click', f'{v.note} → 点击', v.score)
                else:
                    user32.SetCursorPos(x, y)
                    v = None
                    if not self._ocr_mode:
                        # 形状模式先把按钮判了：下面要看"按钮上方的变化"有没有伴随着
                        # 按钮文字自己的变化（见 ① 里的判断）。
                        v = self._judge_shape(ga, x, y, w, h, baseline, sim_thr)

                    # ① 先看按钮上方这条带：是否新出现了一大片画面
                    view = gb.grab_view()
                    if view is not None:
                        n, box = self._analyze_band(view, bw, bh, gw, gh, base_grid)
                        if n < dialog_blocks:
                            misses = 0
                        elif time.perf_counter() >= next_probe:
                            if v is not None and v.action == 'skip' and v.readable:
                                # 形状模式：按钮上方换了画面，而且按钮自己的文字也明确变了。
                                # 确认弹框只出现在按钮上方、不会改按钮文字，所以这是"换了画面"
                                # （最常见：刚从入口位置点开了宣战框），不是确认弹框——
                                # 形状比对读不出新文字是什么，既不能按回车，也不能再点。
                                _, _, base_grid = self._grid.build(view, bw, bh)
                                misses = 0
                                self.emit('info', '　按钮上方换了画面，且按钮文字与启动时'
                                                  '不符 → 不是确认弹框。形状比对读不了新文字，'
                                                  '无法继续（安装 OCR 后可从入口位置一键跑完）')
                            else:
                                # ② 格数达标只是"候选"：必须 OCR 读到确认语句才算弹框，
                                #    否则提示气泡/公告/面板动画都会被当成弹框（会误按回车）。
                                confirmed, note, had_text = self._probe_dialog(view, bw, bh, box)
                                if confirmed:
                                    dialog_found = True
                                    dialog_box = box
                                    # 记下"弹框还在时"的画面：回车后的复核要拿它判断弹框关没关
                                    _, _, dialog_grid = self._grid.build(view, bw, bh)
                                    self.emit('click', f'#{clicks + 1:03d}  按钮上方新增 {n} 格'
                                                       f'（阈值 {dialog_blocks}），OCR {note}'
                                                       f' → 确认是宣战确认框，停止连点，'
                                                       f'准备发送回车')
                                    break
                                misses += 1
                                # 读到了别的文字（公告/气泡）→ 按冷却间隔再来；
                                # 一个字都没读到 → 可能是弹框淡入，很快重试一次。
                                gap = probe_gap if had_text else min(probe_gap, 0.5)
                                next_probe = time.perf_counter() + gap
                                self.emit('warn', f'#{clicks + 1:03d}  按钮上方新增 {n} 格，'
                                                  f'但 {note} → 判定为误触发，继续连点'
                                                  f'（{misses}/{miss_limit}）')
                                if misses >= miss_limit:
                                    # 同一处干扰会一直触发：把当前画面采纳为新基准，
                                    # 之后只有再出现"新的变化"才复核（否则每一轮都要 OCR）。
                                    _, _, base_grid = self._grid.build(view, bw, bh)
                                    misses = 0
                                    self.emit('info', '　同一处干扰反复触发：已把当前画面采纳为'
                                                      '检测带基准，后续只在出现新画面时才复核')

                    # ③ 复核按钮，仍是「确认宣战」才点（形状模式在 ① 之前已经判过）
                    if self._ocr_mode:
                        v = self._judge_ocr(ga, x, y, w, h, enlarge_left > 0)
                        if v.expanded:
                            enlarge_left -= 1
                        if v.roi:
                            w, h = v.roi

                # ④ 执行裁决
                if v.action == 'click':
                    bad_streak = 0
                    clicks += 1
                    self._set_snap(clicks, v.score, 'click', phase)
                    now = time.perf_counter()
                    # 预连点可能持续几分钟：首下和之后每 PRE_HEARTBEAT 秒汇报一次
                    if phase != PHASE_PRE or clicks == 1 or now >= next_heartbeat:
                        self.emit('click', f'#{clicks:03d}  {v.note}')
                        next_heartbeat = now + PRE_HEARTBEAT
                    if phase == PHASE_PRE:
                        pre_clicks = clicks
                    send_left_click(x, y, 15)
                elif v.action == 'stop':
                    self._set_snap(clicks, v.score, 'stopped', phase)
                    self.emit('stop', f'#{clicks + 1:03d}  {v.note}')
                    stop_reason = v.note
                    break
                else:
                    if v.roi:
                        bad_streak = 0      # 刚切换取样框，这一帧的跳过不算识别失败
                    else:
                        bad_streak += 1
                    self._set_snap(clicks, v.score, 'unknown', phase)
                    self.emit('warn', f'#{clicks + 1:03d}  {v.note}')
                    if bad_streak >= bad_limit:
                        stop_reason = f'连续无法确认按钮状态（{v.note}）'
                        break

                # ⑤ 转阶段后的第一下点完：把整条检测带读一遍。
                #    阶段一的盲点可能早已经点到过「确认宣战」——宣战框淡入/白闪的那几帧
                #    文字还读不清，按钮却已经能点，确认弹框于是在"转入确认阶段"之前就
                #    弹出来了。如果这时直接拿当前画面拍基准，弹框会被拍进基准，之后永远
                #    发现不了，只能一直空点。所以先读一遍：弹框在就直接去按回车；
                #    不在才拍基准（这时基准里肯定没有确认弹框，之后弹出来一定能发现）。
                #    平时这一下点击正好把弹框点出来，这次 OCR 也就替代了"弹框出现后的
                #    那次确认"，不额外花时间。
                if entry_probe:
                    entry_probe = False
                    # 给游戏几帧把确认弹框画出来
                    self._stop_event.wait(DIALOG_SETTLE)
                    if self._stop_event.is_set():
                        break               # 已经按了 Esc，不必再花一次 OCR
                    view = gb.grab_view()
                    if view is not None:
                        confirmed, note, _had_text = self._probe_dialog(
                            view, bw, bh, (0, 0, bw, bh))
                        if confirmed:
                            dialog_found = True
                            dialog_box = (0, 0, bw, bh)
                            # 这条路上没有"弹框出现之前"的画面可当基准，只能拿"弹框还在时"
                            # 的这一帧当基准——复核时要反过来判（见 _verify_once）。
                            _, _, base_grid = self._grid.build(view, bw, bh)
                            dialog_in_baseline = True
                            self.emit('click', f'#{clicks:03d}  转入确认阶段后的复查，'
                                               f'OCR {note} → 确认是宣战确认框，'
                                               f'停止连点，准备发送回车')
                            break
                        self.emit('info', f'　转入确认阶段后的复查：{note} → 确认弹框'
                                          f'尚未出现，以当前画面为检测带基准')
                        _, _, base_grid = self._grid.build(view, bw, bh)

                wait = interval / 1000.0 - (time.perf_counter() - cycle)
                if wait > 0:
                    self._stop_event.wait(wait)

            # 没被赋值过的结束原因一律按手动停止写：循环正常退出，或者 Esc 恰好按在
            # "确认弹框刚被认出来"的那一帧（break 出来但弹框确认被取消）。
            if stop_reason is None:
                stop_reason = self._manual_reason

            # ⑥ 弹框已确认出现：发回车确认，并复核一次
            if dialog_found and not self._stop_event.is_set():
                stop_reason = self._confirm(ga, gb, x, y, w, h, bx0, by0, bw, bh,
                                            dialog_box, base_grid, (gw, gh),
                                            dialog_blocks, clicks, game_hwnd,
                                            dialog_grid, dialog_in_baseline)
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
            pre_note = f'（预连点 {pre_clicks} 次）' if self._preclick else ''
            self.emit('stop', f'■ 已结束：{stop_reason}｜连点 {clicks} 次{pre_note}｜'
                              f'运行 {elapsed:.1f}s')
            if self.on_run_stop:
                try:
                    self._dispatch(self.on_run_stop)
                except Exception:
                    pass

    # ------------------------------------------------------------------ 回车确认

    def _confirm(self, ga, gb, x, y, w, h, bx0, by0, bw, bh, box, base_grid,
                 grid_info, dialog_blocks, clicks, game_hwnd,
                 dialog_grid=None, dialog_in_baseline=False):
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
                                         base_grid, grid_info, dialog_blocks,
                                         dialog_grid, dialog_in_baseline)
            if ok:
                self._set_snap(clicks, self._snap.get('sim', 0.0), 'done')
                self.emit('info', f'　复核通过：{note}')
                return f'已发送回车确认宣战｜{note}'
            self.emit('warn', f'　第 {attempt} 次回车后复核未通过：{note}')

        return (f'已发送回车 {retry} 次但弹框仍未消失：可能是回车没送进游戏'
                f'（窗口未激活/被输入法拦截），或弹框不是宣战确认框'
                f'（可把日志发我排查）')

    def _verify_once(self, ga, gb, x, y, w, h, bw, bh,
                     base_grid, grid_info, dialog_blocks,
                     dialog_grid=None, dialog_in_baseline=False):
        """一次成功判断，三路信号任一成立即判定成功。

        ① 画面恢复：基准拍在弹框出现之前，弹框关闭 = 相对基准不再有新增画面。
        ② 按钮文字：OCR 读按钮读到成功词（「取消宣战」/「已宣战」）。
        ③ 兜底（前两路都没成立才做）：把整条检测带再读一遍，确认语句已经读不到，
           **并且**画面相对"弹框被确认时"确实变了，才认定弹框已关。
           为什么需要：宣战成功后游戏可能把整个宣战框一起关掉——按钮位置既读不到
           成功词、画面也和基准大不一样，没有这一路就会误以为弹框还在，连补几次回车。
           为什么要两道条件：只看 OCR，偶发漏读就会被当成"弹框关了"；只看画面变化，
           弹框上叠了别的新画面也会被当成"关了"。

        dialog_in_baseline=True：转阶段复查那条路没有"弹框出现之前"的画面可当基准，
        基准里本来就拍进了弹框，① 不适用，只走 ② ③。

        OCR 实际读到的文字都会写进日志，便于事后核对到底宣战成功了还是弹框只是被
        别的操作关掉了。
        """
        blocks = None          # 相对基准新增的格数
        moved = None           # 相对"弹框被确认时"变化的格数
        view = gb.grab_view()
        if view is not None:
            _, _, vals = self._grid.build(view, bw, bh)
            flags = self._grid.changed(base_grid, vals, BLOCK_THR)
            blocks = self._grid.largest_cluster(flags, grid_info[0], grid_info[1])[0]
            ref = base_grid if dialog_in_baseline else dialog_grid
            if ref is not None:
                dflags = self._grid.changed(ref, vals, BLOCK_THR)
                moved = self._grid.largest_cluster(dflags, grid_info[0], grid_info[1])[0]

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
        if blocks is None:
            parts.append('弹框检测抓屏失败')
        elif dialog_in_baseline:
            parts.append(f'按钮上方相对"弹框还在时"变了 {blocks} 格（阈值 {dialog_blocks}）')
        else:
            parts.append(f'按钮上方新增 {blocks} 格（阈值 {dialog_blocks}）'
                         + ('，弹框已关闭' if blocks < dialog_blocks else '，弹框仍在'))
        parts.append(ocr_note)
        base_note = '；'.join(parts)

        # ① 画面恢复
        if (not dialog_in_baseline and blocks is not None
                and blocks < dialog_blocks):
            return True, base_note
        # ② 按钮读到成功词
        if ocr_success:
            return True, base_note
        # ③ 复读检测带：形状比对模式没有 OCR，无从复读，维持原判（未通过）
        if view is None or moved is None or not self._ocr_mode \
                or self._recheck is None:
            return False, base_note
        still, note, _had_text = self._probe_dialog(view, bw, bh, (0, 0, bw, bh))
        if still:
            return False, base_note + f'；OCR 复读检测带：{note} → 确认弹框仍在'
        if moved < dialog_blocks:
            return False, (base_note + f'；OCR 复读没读到确认语句（{note}），但画面与'
                                      f'弹框出现时一致，不作数')
        return True, (base_note + f'；OCR 复读检测带：{note} → 确认语句已读不到、'
                                  f'画面已变，判定弹框已关闭')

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
