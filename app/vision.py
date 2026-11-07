"""
@Description: 屏幕 ROI 抓屏与文字形状特征提取（纯 ctypes/标准库实现，用于连点前的界面状态判定）
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field

user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD),
        ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ('bmiHeader', BITMAPINFOHEADER),
        ('bmiColors', wintypes.DWORD * 3),
    ]


user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD
]
gdi32.CreateDIBSection.restype = wintypes.HANDLE
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD
]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
gdi32.GetObjectW.restype = ctypes.c_int


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('flags', wintypes.DWORD),
        ('hCursor', wintypes.HANDLE),
        ('ptScreenPos', wintypes.POINT),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ('fIcon', wintypes.BOOL),
        ('xHotspot', wintypes.DWORD),
        ('yHotspot', wintypes.DWORD),
        ('hbmMask', wintypes.HANDLE),
        ('hbmColor', wintypes.HANDLE),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ('bmType', wintypes.LONG),
        ('bmWidth', wintypes.LONG),
        ('bmHeight', wintypes.LONG),
        ('bmWidthBytes', wintypes.LONG),
        ('bmPlanes', wintypes.WORD),
        ('bmBitsPixel', wintypes.WORD),
        ('bmBits', ctypes.c_void_p),
    ]


CURSOR_SHOWING = 0x0001

user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
user32.GetCursorInfo.restype = wintypes.BOOL
user32.GetIconInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(ICONINFO)]
user32.GetIconInfo.restype = wintypes.BOOL


def get_cursor_rect(pad: int = 2):
    """返回鼠标指针当前在屏幕上占据的矩形 (x, y, w, h)，取不到返回 None。

    用于把"光标自身"从判定区域里剔除——游戏光标常常正好压在按钮文字上。
    """
    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(ci)):
            return None
        if not (ci.flags & CURSOR_SHOWING) or not ci.hCursor:
            return None

        info = ICONINFO()
        if not user32.GetIconInfo(ci.hCursor, ctypes.byref(info)):
            return None
        try:
            bm = BITMAP()
            src = info.hbmColor or info.hbmMask
            if not src:
                return None
            if not gdi32.GetObjectW(src, ctypes.sizeof(BITMAP), ctypes.byref(bm)):
                return None
            w, h = int(bm.bmWidth), int(bm.bmHeight)
            if not info.hbmColor:
                h //= 2          # 单色光标：掩码位图是 AND/XOR 两层
            if w <= 0 or h <= 0:
                return None
            x = ci.ptScreenPos.x - int(info.xHotspot) - pad
            y = ci.ptScreenPos.y - int(info.yHotspot) - pad
            return (x, y, w + pad * 2, h + pad * 2)
        finally:
            for hbmp in (info.hbmMask, info.hbmColor):
                if hbmp:
                    gdi32.DeleteObject(hbmp)     # 不释放会持续泄漏 GDI 句柄
    except Exception:
        return None


@dataclass
class TextFrame:
    """一帧 ROI 的文字形状特征。"""

    ok: bool = False
    width: int = 0                 # 文字包围盒宽度（像素）
    height: int = 0                # 文字行高度（像素）
    pixels: int = 0                # 文字像素数量（已按遮挡面积归一化）
    profile: tuple = field(default_factory=tuple)   # 归一化列投影特征
    invert: bool = False           # 是否为"浅底深字"（取反掩码）
    peak: int = 0                  # 画面最亮值（绿色通道）
    reason: str = ''               # 失败原因
    occluded: float = 0.0          # 被屏蔽（光标）区域占比 0~1
    bbox: tuple = (0, 0, 0, 0)     # 文字包围盒（ROI 局部坐标 x0, y0, x1, y1）
    thr: int = -1                  # 本次使用的灰度阈值（用于基准锁定）


class ScreenGrabber:
    """固定 ROI 的高速抓屏器（GDI BitBlt + 32 位 DIB，缓冲复用）。

    说明：依赖 DWM 合成，游戏需使用"窗口化 / 无边框窗口"模式，
    独占全屏（Exclusive Fullscreen）模式下 BitBlt 只能拿到黑屏。
    """

    def __init__(self):
        self._hdc_src = None
        self._hdc_mem = None
        self._hbmp = None
        self._old_bmp = None
        self._bits = None
        self._rect = (0, 0, 0, 0)

    @property
    def rect(self):
        return self._rect

    def set_rect(self, x: int, y: int, w: int, h: int) -> None:
        x, y, w, h = int(x), int(y), int(w), int(h)
        if w <= 0 or h <= 0:
            raise ValueError('取样框尺寸必须大于 0')
        if self._rect == (x, y, w, h) and self._bits:
            return

        self._release_bitmap()

        if self._hdc_src is None:
            self._hdc_src = user32.GetDC(None)
            if not self._hdc_src:
                raise OSError('GetDC 失败')
        if self._hdc_mem is None:
            self._hdc_mem = gdi32.CreateCompatibleDC(self._hdc_src)
            if not self._hdc_mem:
                raise OSError('CreateCompatibleDC 失败')

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h          # 负值 = 自上而下存储
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(
            self._hdc_src, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp:
            raise OSError('CreateDIBSection 失败')

        self._old_bmp = gdi32.SelectObject(self._hdc_mem, hbmp)
        self._hbmp = hbmp
        self._bits = bits
        self._rect = (x, y, w, h)

    def grab(self):
        """抓取 ROI，返回 BGRA 原始字节（长度 = w*h*4），失败返回 None。

        只用 SRCCOPY：GDI BitBlt 本身不会把鼠标指针画进画面，文字始终完整可见；
        叠加 CAPTUREBLT 反而会把置顶的分层窗口一起抓进来，没有好处。
        """
        if not self._bits:
            return None
        x, y, w, h = self._rect
        if not gdi32.BitBlt(self._hdc_mem, 0, 0, w, h, self._hdc_src, x, y, SRCCOPY):
            return None
        return ctypes.string_at(self._bits, w * h * 4)

    def _release_bitmap(self):
        if self._hbmp:
            if self._old_bmp:
                gdi32.SelectObject(self._hdc_mem, self._old_bmp)
                self._old_bmp = None
            gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
        self._bits = None
        self._rect = (0, 0, 0, 0)

    def close(self):
        self._release_bitmap()
        if self._hdc_mem:
            gdi32.DeleteDC(self._hdc_mem)
            self._hdc_mem = None
        if self._hdc_src:
            user32.ReleaseDC(None, self._hdc_src)
            self._hdc_src = None


class TextProbe:
    """从 ROI 字节流中提取文字掩码的形状特征。

    思路：
      1. 取绿色通道做自适应阈值（min/max 中点），得到 0/255 文字掩码；
      2. 行投影定位文字行、列投影定位文字料包围盒；
      3. 把列投影归一化成固定长度的 profile，作为"文字形状指纹"。

    该特征天然免疫按钮高亮/悬停/发光等整体亮度变化，
    只对"文字内容/字数变化"敏感。
    """

    def __init__(self, buckets: int = 48, min_pixels: int = 24):
        self.buckets = max(8, int(buckets))
        self.min_pixels = max(4, int(min_pixels))
        self._inv = bytes(255 - i for i in range(256))
        self._tables = {}

    def _table(self, thr: int) -> bytes:
        thr = max(0, min(255, int(thr)))
        tb = self._tables.get(thr)
        if tb is None:
            tb = bytes(255 if i > thr else 0 for i in range(256))
            self._tables[thr] = tb
        return tb

    @staticmethod
    def _valid_spans(skips, w: int):
        """把"需要跳过的列区间"取补集，得到本行真正可用的列区间。"""
        if not skips:
            return ((0, w),)
        covered = []
        for a, b in sorted(skips):
            a = max(0, int(a))
            b = min(w, int(b))
            if b > a:
                covered.append((a, b))
        if not covered:
            return ((0, w),)
        spans = []
        cur = 0
        for a, b in covered:
            if a > cur:
                spans.append((cur, a))
            cur = max(cur, b)
        if cur < w:
            spans.append((cur, w))
        return tuple(spans)

    def scan(self, raw, w: int, h: int, invert=None, excludes=None,
             fixed_box=None, thr=None) -> TextFrame:
        """提取文字形状特征。

        excludes: [(x0, y0, x1, y1), ...] 需要屏蔽的矩形（一般是鼠标指针占位）。
        fixed_box: (x0, y0, x1, y1) 基准里记录的文字区域。给了之后就**固定用这块区域**
                   计算形状指纹，不再跟随每帧自己检测出来的包围盒——否则包围盒
                   一个像素的抖动会把整条指纹拉伸错位，相似度就会莫名掉到 0.4~0.7。
        thr: 指定灰度阈值（来自基准）。固定阈值能让掩码在前后帧完全稳定。
        """
        frame = TextFrame()
        if not raw or len(raw) < w * h * 4:
            frame.reason = '抓屏数据为空'
            return frame

        row_skip = {}
        valid_area = w * h
        if excludes:
            for (ex0, ey0, ex1, ey1) in excludes:
                ex0 = max(0, min(w, int(ex0)))
                ex1 = max(0, min(w, int(ex1)))
                ey0 = max(0, min(h, int(ey0)))
                ey1 = max(0, min(h, int(ey1)))
                if ex1 <= ex0 or ey1 <= ey0:
                    continue
                for y in range(ey0, ey1):
                    row_skip.setdefault(y, []).append((ex0, ex1))
                    valid_area -= (ex1 - ex0)
        frame.occluded = 1.0 - valid_area / float(w * h) if valid_area > 0 else 1.0
        if valid_area <= 0:
            frame.reason = '取样区被光标完全遮挡'
            return frame

        green = raw[1::4]

        # 只用有效像素统计灰度范围
        lo, hi = 255, 0
        for y in range(h):
            skips = row_skip.get(y)
            base = y * w
            for a, b in self._valid_spans(skips, w):
                seg = green[base + a:base + b]
                if not seg:
                    continue
                v0, v1 = min(seg), max(seg)
                if v0 < lo:
                    lo = v0
                if v1 > hi:
                    hi = v1
        frame.peak = hi
        if hi - lo < 30:
            frame.reason = f'画面无明暗对比（{lo}~{hi}）'
            return frame

        if thr is not None and 0 <= int(thr) <= 255:
            use_thr = int(thr)          # 沿用基准的阈值，前后帧掩码口径一致
        else:
            use_thr = lo + (hi - lo) // 2
        frame.thr = use_thr
        table = self._table(use_thr)
        masks = []
        spans_per_row = []
        row_cnt = []
        row_valid = []
        for y in range(h):
            spans = self._valid_spans(row_skip.get(y), w)
            spans_per_row.append(spans)
            base = y * w
            m = bytearray(w)
            for a, b in spans:
                m[a:b] = green[base + a:base + b].translate(table)
            mb = bytes(m)
            masks.append(mb)
            row_cnt.append(mb.count(255))
            row_valid.append(sum(b - a for a, b in spans))

        total = sum(row_cnt)
        if invert is None:
            use_inv = total > 0.45 * valid_area      # 浅底深字 -> 取反
        else:
            use_inv = bool(invert)
        frame.invert = use_inv

        if use_inv:
            for y in range(h):
                m = bytearray(masks[y])
                for a, b in spans_per_row[y]:
                    m[a:b] = m[a:b].translate(self._inv)
                masks[y] = bytes(m)
            row_cnt = [masks[y].count(255) for y in range(h)]
            total = sum(row_cnt)

        if total < self.min_pixels:
            frame.reason = '未检测到文字'
            return frame

        text_rows = [
            y for y in range(h)
            if row_valid[y] > 0 and 2 <= row_cnt[y] < 0.9 * row_valid[y]
        ]
        if not text_rows:
            frame.reason = '未检测到文字行'
            return frame
        det_y0, det_y1 = text_rows[0], text_rows[-1]
        h_t = det_y1 - det_y0 + 1
        if h_t < 4:
            frame.reason = '文字行过矮'
            return frame

        # 指纹使用的行带：有基准锁定区域就固定用它，避免每帧抖动
        fy0, fy1 = det_y0, det_y1
        fx0 = fx1 = None
        if fixed_box:
            try:
                bx0, by0, bx1, by1 = (int(v) for v in fixed_box)
            except (TypeError, ValueError):
                bx0 = by0 = bx1 = by1 = -1
            if (bx1 > bx0 and by1 > by0
                    and 0 <= bx0 < w and 0 < bx1 <= w
                    and 0 <= by0 < h and 0 < by1 <= h):
                fx0, fx1 = bx0, bx1 - 1
                fy0, fy1 = by0, by1 - 1
        h_band = fy1 - fy0 + 1

        # 统计行带内的列分布，并按"该列有效像素数"归一化
        col_text = [0] * w
        col_valid = [0] * w
        for y in range(fy0, fy1 + 1):
            m = masks[y]
            for a, b in spans_per_row[y]:
                seg = m[a:b]
                if b'\xff' in seg:
                    for i in range(b - a):
                        if seg[i]:
                            col_text[a + i] += 1
                for x in range(a, b):
                    col_valid[x] += 1

        cols = [
            c for c in range(w)
            if col_valid[c] >= 0.4 * h_band
            and col_text[c] >= max(1, int(col_valid[c] * 0.06))
        ]
        if not cols:
            frame.reason = '未检测到文字列'
            return frame

        x0, x1 = cols[0], cols[-1]
        span = x1 - x0 + 1
        if span < 4:
            frame.reason = '文字过窄'
            return frame

        # 指纹区间：优先用基准锁定的横向区间
        if fx0 is None or fx1 - fx0 + 1 < 4:
            px0, px1 = x0, x1
        else:
            px0, px1 = fx0, fx1
        pspan = px1 - px0 + 1

        nb = self.buckets
        prof = []
        for i in range(nb):
            a = px0 + i * pspan // nb
            b = px0 + (i + 1) * pspan // nb
            if b <= a:
                b = a + 1
            if b > px1 + 1:
                b = px1 + 1
            tv = sum(col_text[a:b])
            vv = sum(col_valid[a:b])
            prof.append(round(tv / vv, 3) if vv else 0.0)

        bbox_text = sum(col_text[x0:x1 + 1])
        bbox_valid = sum(col_valid[x0:x1 + 1])
        frame.ok = True
        frame.width = span
        frame.height = h_t
        frame.bbox = (x0, det_y0, x1 + 1, det_y1 + 1)
        # 像素数按遮挡比例折算回"完整可见"时的等效值
        frame.pixels = int(round(bbox_text * span * h_t / bbox_valid)) if bbox_valid else 0
        frame.profile = tuple(prof)
        return frame


def profile_similarity(a, b, max_shift: int = 2) -> float:
    """比较两个归一化列投影特征，返回 0~1 的相似度（带水平容错对齐）。"""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0

    best = None
    for shift in range(-max_shift, max_shift + 1):
        lo = max(0, shift)
        hi = min(n, n + shift)
        if hi - lo < max(4, n // 2):
            continue
        total = 0.0
        for i in range(lo, hi):
            total += abs(a[i] - b[i - shift])
        mad = total / (hi - lo)
        if best is None or mad < best:
            best = mad

    if best is None:
        return 0.0
    return max(0.0, 1.0 - best * 2.0)


def band_min_similarity(a, b, bands: int = 3, max_shift: int = 2) -> float:
    """把列投影切成若干段，逐段比相似度并取最小值。

    光标常常只压住文字的一部分；只要还有一段露在外面，形状变化就能被看到。
    取 min 等于"最不一样的那一段说了算"，避免整体平均把局部变化抹平。

    比较前先在 ±max_shift 个桶内整体找一次最佳对位：画面整体平移 1~2 像素、
    或包围盒边缘抖动时，靠对位就能吸收掉，不会误判成"文字变了"。
    """
    n = min(len(a), len(b))
    bands = max(1, int(bands))
    if n < bands * 4:
        return profile_similarity(a, b, max_shift)

    best_shift, best_mad = 0, None
    for shift in range(-max_shift, max_shift + 1):
        lo = max(0, shift)
        hi = min(n, n + shift)
        if hi - lo < max(4, n // 2):
            continue
        total = 0.0
        for i in range(lo, hi):
            total += abs(a[i] - b[i - shift])
        mad = total / (hi - lo)
        if best_mad is None or mad < best_mad:
            best_mad, best_shift = mad, shift

    worst = 1.0
    for k in range(bands):
        lo = max(k * n // bands, max(0, best_shift))
        hi = min((k + 1) * n // bands, n + best_shift)
        if hi - lo < 4:
            continue
        total = 0.0
        for i in range(lo, hi):
            total += abs(a[i] - b[i - best_shift])
        sim = max(0.0, 1.0 - (total / (hi - lo)) * 2.0)
        if sim < worst:
            worst = sim
    return worst
