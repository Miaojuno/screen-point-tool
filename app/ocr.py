"""
@Description: 连点判定的 RapidOCR 封装——形状判定"文字已变"后读一次按钮文字，或每帧
              直读按钮文字做语义判定。报名连点与宣战连点共用同一份引擎，只是关键词不同：
              报名：读到成功词确认停止；明确读回目标词判定误停并允许重新唤起。
              宣战：预连点阶段读到**完整**目标词（reads_full）说明宣战框已弹出；确认阶段
              读到目标词才点击；两阶段读到成功词都说明按钮已不是可宣战状态，立即停止。
              RapidOCR 为可选依赖：未安装时本模块自动退化为不可用，行为与无 OCR 完全一致。
@Author: chenjiex
@Date: 2026-11-14
@Version: 1.2
"""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime

# 裁决结果
V_SUCCESS = 'success'   # 读到成功词（取消报名）→ 确认成功，停止
V_VETO = 'veto'         # 读到否决词（如残缺读出"取消"）→ 危险状态，维持停止
V_TARGET = 'target'     # 明确读回目标词（仍是"报名"）→ 误停，可重新唤起
V_UNKNOWN = 'unknown'   # 读不清 / 没读到文字 / 引擎不可用 → 维持停止

INSTALL_HINT = 'pip install rapidocr_onnxruntime'


class _EngineHolder:
    """进程级共享的 OCR 引擎与推理线程。

    报名连点、宣战连点各有独立的识别器（关键词不同），但模型很重（onnx 会话
    几十 MB 起，加载约 1s），彼此共用一份实例，避免两个功能先后运行时加载两份。
    """

    def __init__(self):
        self.engine = None
        self.err = ''
        self.lock = threading.Lock()
        self.pool = None
        self.pool_lock = threading.Lock()
        self.line_ok = True          # 引擎是否支持 use_det=False 的单行直读模式


_shared = _EngineHolder()


@dataclass
class OcrOutcome:
    """一次复核的结果。ok=False 表示引擎层面没跑成（不可用/超时/异常）。"""

    ok: bool = False
    text: str = ''
    score: float = 0.0
    verdict: str = V_UNKNOWN
    note: str = ''
    debug_path: str = ''      # 识别结果为「无法确认」时落盘的 ROI 截图路径（便于排查）

    @property
    def label(self) -> str:
        return {
            V_SUCCESS: '成功词', V_VETO: '否决词',
            V_TARGET: '目标词', V_UNKNOWN: '无法确认',
        }.get(self.verdict, self.verdict)


class OcrRechecker:
    """停止复核器：识别一次 ROI 文字并按关键词裁决。

    关键事实：误恢复的代价不是多点几下——报名成功后按钮会变成「取消报名」，
    错误唤起会把名退掉。所以只有 V_TARGET（OCR 正面确认仍是原文字）才允许恢复，
    其余一切结果（包括 OCR 完全失败）都维持停止。
    """

    def __init__(self, target=('报名',), success=('取消报名',),
                 veto=('取消',), min_score=0.5,
                 upscale=4, timeout=3.0):
        self.target = tuple(t for t in target if t)
        self.success = tuple(t for t in success if t)
        self.veto = tuple(t for t in veto if t)
        self.min_score = float(min_score)
        self.upscale = max(1, int(upscale))
        self.timeout = float(timeout)

        self._last_dump = 0.0       # 上次落盘时间（限频用）

    @property
    def full(self) -> str:
        """目标词里最完整的一个（按钮的完整文字，如「确认宣战」）。"""
        return max(self.target, key=len) if self.target else ''

    def reads_full(self, text: str) -> bool:
        """是否读到**完整**目标词，而不是它的残片（「确认宣战」而不是「宣战」）。

        宣战连点用它区分"还在入口按钮上"和"宣战框已经弹出"：目标词表里的「宣战」
        既是完整目标词的子串，也可能单独出现在入口按钮上，只有读到完整的那一个
        才算数。与完整目标词等长的短读出按位对上一半以上也算（「X认宣战」→「确认宣战」），
        口径与 verdict 的宽松匹配一致。
        """
        k = self.full
        t = self._norm(text)
        if not k or not t:
            return False
        if k in t:
            return True
        return (len(t) == len(k) >= 2
                and sum(1 for a, b in zip(t, k) if a == b) * 2 >= len(k))

    # ------------------------------------------------------------------ 引擎

    @staticmethod
    def installed() -> bool:
        """rapidocr 是否已安装（只探测导入，不加载模型，瞬时完成）。"""
        try:
            import rapidocr_onnxruntime    # noqa: F401
            return True
        except Exception:
            return False

    def _ensure_engine(self):
        """加载并缓存共享引擎。必须在 _shared.lock 内调用。"""
        if _shared.engine is not None:
            return True
        if _shared.err:
            return False
        try:
            from rapidocr_onnxruntime import RapidOCR   # 懒导入，可选依赖
            _shared.engine = RapidOCR()
            return True
        except Exception as e:                          # ImportError 或模型加载失败
            _shared.engine = None
            _shared.err = f'{type(e).__name__}: {e}'
            return False

    @property
    def available(self) -> bool:
        """引擎是否可用（首次调用时加载模型，约 0.5~1.5s，慎在启动路径同步调用）。"""
        with _shared.lock:
            return self._ensure_engine()

    def warm_up_async(self) -> None:
        """后台线程预加载模型，避免第一次复核时才冷启动。"""
        threading.Thread(target=lambda: self.available, daemon=True).start()

    @property
    def unavailable_reason(self) -> str:
        with _shared.lock:
            return _shared.err or '未安装 rapidocr_onnxruntime'

    def _pool_get(self):
        with _shared.pool_lock:
            if _shared.pool is None:
                # 单线程池：模型推理串行化，超时后残留任务不会互相挤压
                _shared.pool = ThreadPoolExecutor(max_workers=1)
            return _shared.pool

    # ------------------------------------------------------------------ 识别

    def _recognize_sync(self, raw, w: int, h: int, box=None, line_mode: bool = True,
                        upscale: int = None):
        """在线程池里跑的同步识别；返回 (拼接文字, 最高置信度, 处理后图像)。

        line_mode=True（默认）：ROI 是框死的单行文字，跳过检测模型直接跑识别，
        实测 110x30 ROI 约 10~15ms（全流程 det+cls+rec 要 300ms+，大头在 det）。
        line_mode=False：整块识别（det+rec），用于确认弹框这类多行/大块文字。
        box：先按这块子区域紧贴裁剪再识别（见 _preprocess）。
        upscale：放大倍数，None 用实例默认值（弹框这种大块区域用 2 倍即可）。
        """
        import cv2

        with _shared.lock:
            if not self._ensure_engine():
                raise RuntimeError(f'OCR 引擎不可用（{_shared.err}）')
            engine = _shared.engine

        img = self._preprocess(raw, w, h, box, upscale)

        result = None
        if line_mode and _shared.line_ok:
            try:
                result, _ = engine(img, use_det=False, use_cls=False, use_rec=True)
            except TypeError:
                _shared.line_ok = False   # 旧版引擎不支持单行模式，退回全流程
                result = None
        if result is None:
            # 全流程需要 det：四周补边给检测模型留呼吸空间
            padded = cv2.copyMakeBorder(img, 16, 16, 16, 16, cv2.BORDER_REPLICATE)
            result, _ = engine(padded)

        texts, scores = [], []
        for item in (result or []):
            try:
                # 单行模式返回 [text, score]，全流程返回 [box, text, score]
                if len(item) >= 3:
                    txt, score = str(item[1]).strip(), float(item[2])
                else:
                    txt, score = str(item[0]).strip(), float(item[1])
            except (IndexError, TypeError, ValueError):
                continue
            if txt and score >= self.min_score:
                texts.append(txt)
                scores.append(score)
        if not texts:
            return '', 0.0, img
        # 按钮是单行场景，多行结果直接拼接后整体匹配关键词
        return ''.join(texts), max(scores), img

    @staticmethod
    def _clip_box(box, w: int, h: int):
        """把文字范围裁进 ROI 内；非法输入返回整框。"""
        try:
            x0, y0, x1, y1 = (int(v) for v in box)
        except (TypeError, ValueError):
            return 0, 0, w, h
        x0 = max(0, min(w, x0))
        x1 = max(x0, min(w, x1))
        y0 = max(0, min(h, y0))
        y1 = max(y0, min(h, y1))
        return x0, y0, x1, y1

    def _preprocess(self, raw, w: int, h: int, box=None, upscale: int = None):
        """BGRA 原始字节 → 引擎视角图像（RGB + 双三次放大）。

        顺序不能错：错传 BGR 会让文字/背景颜色反转，识别率大降；
        15px 小字必须放大后再识别，np.repeat 的块状放大边缘锯齿重。

        box 给了就**先紧贴文字裁剪再放大**：rec 是单行文本模型，喂整块按钮
        （描边、发光、背景大片留白）会掉点甚至直接读空——实测同一枚按钮，
        80x22 整框能读到「报名」1.00，放大到 196x54 整框就读不出来了。
        取样框该不该放大是"给「取消报名」留空间"的需求，不该绑架识别精度。
        """
        import cv2
        import numpy as np
        up = max(1, int(self.upscale if upscale is None else upscale))
        bgra = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        if box:
            x0, y0, x1, y1 = self._clip_box(box, w, h)
            if x1 - x0 >= 4 and y1 - y0 >= 4:
                # 复制成连续内存再补 2px 边：贴着字形切会让 rec 把边缘笔画当噪声
                crop = np.ascontiguousarray(bgra[y0:y1, x0:x1])
                bgra = cv2.copyMakeBorder(crop, 2, 2, 2, 2, cv2.BORDER_REPLICATE)
            else:
                bgra = np.ascontiguousarray(bgra)
        img = cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)
        ih, iw = img.shape[:2]
        if up > 1:
            img = cv2.resize(img, (iw * up, ih * up),
                             interpolation=cv2.INTER_CUBIC)
        return img

    def check(self, raw, w: int, h: int, box=None) -> OcrOutcome:
        """识别单行按钮 ROI（BGRA 原始字节）并裁决。任何失败都归为 V_UNKNOWN。

        box=(x0, y0, x1, y1) 是 ROI 内的文字范围（局部坐标）。给了就先紧贴裁剪再
        识别；裁剪读不到文字时自动退回整框重试一次——宁可多花一次识别，也不要因为
        几何范围估偏了就判定"读不清"而漏点。
        """
        return self._run(raw, w, h, box, line_mode=True, upscale=None)

    def read_region(self, raw, w: int, h: int, box=None,
                    upscale: int = None) -> OcrOutcome:
        """整块识别（det + rec）：用于确认弹框这类多行/大块文字。

        与 check 的区别：不做单行直读（那块区域里有标题、正文、按钮好几行）。
        放大倍数按区域大小自适应：小区域放大能救小字，大区域放大纯属白等——
        检测模型本来就会把长边压到 700 多像素，放大到 2 倍只是多花时间。
        裁决仍按本识别器的关键词，但调用方一般只看 text 自己按句式判断。
        """
        if upscale is None:
            upscale = 2 if max(w, h) <= 480 else 1
        return self._run(raw, w, h, box, line_mode=False, upscale=upscale)

    def _run(self, raw, w: int, h: int, box, line_mode: bool,
             upscale: int) -> OcrOutcome:
        need = w * h * 4
        if not raw or len(raw) < need:
            return OcrOutcome(False, note='输入画面为空')
        if len(raw) != need:
            # 抓屏矩形与判定宽高错位（多为取样框尺寸被改动后未复位）：
            # 直接给出可读的提示，而不是让 numpy 抛 "cannot reshape array of size ..."
            return OcrOutcome(False, note=f'取样框尺寸与抓屏不符（按 {w}x{h} 判定，'
                                          f'实际抓到 {len(raw) // 4} 像素）')
        if not self.available:
            return OcrOutcome(False, note=f'OCR 引擎不可用（{self.unavailable_reason}）')

        deadline = time.monotonic() + self.timeout
        img = None
        err = ''
        for bx in ((box, None) if box else (None,)):
            left = deadline - time.monotonic()
            if left <= 0:
                return OcrOutcome(False, note=f'识别超时（>{self.timeout:.1f}s）')
            try:
                future = self._pool_get().submit(self._recognize_sync, raw, w, h, bx,
                                                 line_mode, upscale)
                text, score, img = future.result(timeout=left)
            except (TimeoutError, FutureTimeout):
                return OcrOutcome(False, note=f'识别超时（>{self.timeout:.1f}s）')
            except Exception as e:
                err = f'识别异常 {type(e).__name__}: {e}'
                continue
            if text:
                return self._finish(text, score, img)
        if err:
            return OcrOutcome(False, note=err)
        return self._finish('', 0.0, img)

    def _finish(self, text: str, score: float, img) -> OcrOutcome:
        """收口：裁决结果 + 「无法确认」时限频落盘一张引擎视角图。"""
        outcome = OcrOutcome(True, text=text, score=score, verdict=self.verdict(text))
        if (outcome.verdict == V_UNKNOWN and img is not None
                and time.monotonic() - self._last_dump > 10):
            # 限频：每帧判定模式下 unknown 会连续出现，不能每帧都落盘
            path = self._dump_debug(img, text)
            if path:
                outcome.debug_path = path
                self._last_dump = time.monotonic()
        return outcome

    # ------------------------------------------------------------------ 排查

    DEBUG_DIR = 'ocr_debug'
    DEBUG_KEEP = 20

    @staticmethod
    def _safe_name(text: str, fallback: str = '未读到') -> str:
        safe = ''.join(c if c.isalnum() or '\u4e00' <= c <= '\u9fff' else '_'
                       for c in text)[:12]
        return safe or fallback

    def _save_png(self, img, label: str) -> str:
        """把引擎视角图像存入 配置目录/ocr_debug/，只保留最近 DEBUG_KEEP 张。"""
        try:
            import cv2
            from .config_manager import ConfigManager
            out_dir = os.path.join(ConfigManager._get_config_dir(), self.DEBUG_DIR)
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(
                out_dir,
                f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{label}.png")
            cv2.imwrite(path, cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
            olds = sorted(f for f in os.listdir(out_dir) if f.endswith('.png'))
            for f in olds[:-self.DEBUG_KEEP]:
                try:
                    os.remove(os.path.join(out_dir, f))
                except OSError:
                    pass
            return path
        except Exception:
            return ''

    def _dump_debug(self, img, text: str) -> str:
        """「无法确认」时把引擎实际看到的画面落盘，便于事后对照识别质量。"""
        return self._save_png(img, self._safe_name(text))

    def dump_frame(self, raw, w: int, h: int, label: str = '', box=None) -> str:
        """把一帧 ROI（BGRA 原始字节）按引擎视角（放大后）落盘。

        供启动校准等场景逐级留档用，不受"无法确认"落盘的限频约束。
        box 给了就落紧贴裁剪后的画面——那才是引擎实际看到的输入。
        """
        try:
            return self._save_png(self._preprocess(raw, w, h, box),
                                  self._safe_name(label, fallback='frame'))
        except Exception:
            return ''

    # ------------------------------------------------------------------ 裁决

    @staticmethod
    def _norm(text: str) -> str:
        return ''.join(text.split()).replace('　', '')

    def verdict(self, text: str) -> str:
        """按 成功词 > 否决词 > 目标词 的顺序匹配；全部不中或无文字 → 无法确认。

        注意顺序不能换：「取消报名」里含"报名"子串，必须先排除成功词，
        剩下的"报名"才是真正的"仍是原文字"；「取消」用于拦住残缺读出
        "取消"的情况（大概率就是"取消报名"没读全），同样维持停止。

        宽松匹配：与目标词等长的短读出，按位对上一半以上也认定为目标词
        （如「担名」→「报名」，美术字首字误读很常见）。刻意用**按位**比较
        而不是"含任一字"：「取消报名」被截断读出的「消报」与「报名」按位
        全不命中，会被安全地拒绝，不会误判成可点击状态。
        """
        t = self._norm(text)
        if not t:
            return V_UNKNOWN
        if any(k in t for k in self.success):
            return V_SUCCESS
        if any(k in t for k in self.veto):
            return V_VETO
        if any(k in t for k in self.target):
            return V_TARGET
        for k in self.target:
            if len(t) == len(k) >= 2:
                same = sum(1 for a, b in zip(t, k) if a == b)
                if same * 2 >= len(k):
                    return V_TARGET
        return V_UNKNOWN


_rechecker = None
_declare_rechecker = None
_rechecker_lock = threading.Lock()

# 宣战连点的默认关键词：按钮「确认宣战」可点；「取消宣战 / 已宣战 / 宣战成功」说明
# 已经宣战过（再点会打开撤销确认框，接着按回车就把宣战撤掉了）；「取消」用来拦住
# 「取消宣战」被截断读出的残片（大概率就是没读全），一律不点。
DECLARE_TARGET = ('确认宣战', '宣战')
DECLARE_SUCCESS = ('取消宣战', '已宣战', '宣战成功')
DECLARE_VETO = ('取消',)


def get_rechecker(cfg: dict = None) -> OcrRechecker:
    """进程级单例。关键词变化时重建（引擎随之重新加载，仅发生在改配置后首次启动）。"""
    global _rechecker
    with _rechecker_lock:
        c = cfg or {}
        target = tuple(c.get('ocr_target') or ('报名',))
        success = tuple(c.get('ocr_success') or ('取消报名',))
        veto = tuple(c.get('ocr_veto') or ('取消',))
        if _rechecker is None or (_rechecker.target, _rechecker.success, _rechecker.veto) \
                != (target, success, veto):
            _rechecker = OcrRechecker(target=target, success=success, veto=veto)
        return _rechecker


def get_declare_rechecker(cfg: dict = None) -> OcrRechecker:
    """宣战连点用的识别器（与报名连点各自独立的关键词，引擎/线程仍然共享）。"""
    global _declare_rechecker
    with _rechecker_lock:
        c = cfg or {}
        target = tuple(c.get('ocr_target') or DECLARE_TARGET)
        success = tuple(c.get('ocr_success') or DECLARE_SUCCESS)
        veto = tuple(c.get('ocr_veto') or DECLARE_VETO)
        if _declare_rechecker is None or \
                (_declare_rechecker.target, _declare_rechecker.success,
                 _declare_rechecker.veto) != (target, success, veto):
            _declare_rechecker = OcrRechecker(target=target, success=success, veto=veto)
        return _declare_rechecker
