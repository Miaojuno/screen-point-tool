"""
@Description: 屏幕 ROI 抓屏与文字形状特征提取（纯 ctypes/标准库实现，用于连点前的界面状态判定）
@Author: chenjiex
@Date: 2026-11-07
@Version: 1.0
"""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime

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

    def grab_view(self):
        """抓取 ROI 并直接返回零拷贝像素视图（整屏分析用）。"""
        if not self._bits:
            return None
        x, y, w, h = self._rect
        if not gdi32.BitBlt(self._hdc_mem, 0, 0, w, h, self._hdc_src, x, y, SRCCOPY):
            return None
        return self.view()

    def view(self):
        """零拷贝访问 DIB 像素（可直接下标读取），失败返回 None。

        整屏网格分析用它，避免每帧复制十几 MB。
        """
        if not self._bits:
            return None
        w, h = self._rect[2], self._rect[3]
        return (ctypes.c_ubyte * (w * h * 4)).from_address(self._bits.value)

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

    def __init__(self, buckets: int = 48, min_pixels: int = 24, edge: int = 3):
        self.buckets = max(8, int(buckets))
        self.min_pixels = max(4, int(min_pixels))
        self.edge = max(0, int(edge))     # 边缘腐蚀宽度：忽略取样框最外圈像素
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

        边缘腐蚀（edge）：统计前先丢弃取样框最外圈几像素。示廓框/游戏按钮高亮/
        窗口边线这类"框形"元素恰好压在取样框边界上时，左右两条竖线会把文字
        包围盒撑到取样框全宽、上下横线撑到接近全高，三项特征全部越界、必然
        误判"文字已变"。腐蚀对基准和每帧同口径生效，ROI 足够小时自动关闭。
        """
        frame = TextFrame()
        if not raw or len(raw) < w * h * 4:
            frame.reason = '抓屏数据为空'
            return frame

        row_skip = {}
        e = self.edge
        if e > 0 and w - 2 * e >= 24 and h - 2 * e >= 12:
            for y in range(h):
                if y < e or y >= h - e:
                    row_skip[y] = [(0, w)]
                else:
                    row_skip[y] = [(0, e), (w - e, w)]
            core_area = (w - 2 * e) * (h - 2 * e)
        else:
            core_area = w * h
        valid_area = core_area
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
        frame.occluded = 1.0 - valid_area / float(core_area) if valid_area > 0 else 1.0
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

        # 框线行：示廓框/按钮高光边是"横贯整行"的亮线，不是文字。不排除的话，每一列
        # 都会因它记到 1~2 个亮像素，列集合被撑到框的全宽（实测 37px 的文字被算成
        # 109px），"余量够不够""文字有没有顶边"两项判定全部失真。这里先按整行亮度
        # 占比把它们认出来，行带与列统计都跳过。
        line_rows = set(y for y in range(h)
                        if row_valid[y] > 0 and row_cnt[y] >= 0.55 * row_valid[y])

        text_rows = [
            y for y in range(h)
            if y not in line_rows and row_valid[y] > 0 and 2 <= row_cnt[y]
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

        # 统计行带内的列分布，并按"该列有效像素数"归一化（框线行不参与统计）
        col_text = [0] * w
        col_valid = [0] * w
        for y in range(fy0, fy1 + 1):
            if y in line_rows:
                continue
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

        # 框线列：示廓框的左右竖边是"整条实心"的亮列，去掉框线行后依然满足上面的
        # 列条件，会紧贴文字一起进来。按"大间隔"把列切成若干簇，取离取样框中心
        # 最近的一簇——鼠标是压在按钮文字上的，文字必在中心附近，框线自然被甩开。
        gap_thr = max(3, h_band // 3)
        clusters = []
        c_start = cols[0]
        c_prev = cols[0]
        for c in cols[1:]:
            if c - c_prev > gap_thr:
                clusters.append((c_start, c_prev))
                c_start = c
            c_prev = c
        clusters.append((c_start, c_prev))

        mid = w / 2.0

        def _center_dist(cl):
            a, b = cl
            if a <= mid <= b + 1:
                return 0.0
            return min(abs(a - mid), abs(b - mid))

        x0, x1 = min(clusters, key=lambda cl: (_center_dist(cl), -(cl[1] - cl[0])))
        span = x1 - x0 + 1
        if span < 4:
            frame.reason = '文字过窄'
            return frame

        # 纵向收紧：粗行带的门槛只有 2 个亮像素，会被"压在文字上的鼠标指针细尾巴"
        # （实测宽 1~6px）、按钮描边的横线拉长，height 于是虚高——启动余量判定会把
        # 本来合适的框判成"余量不足"，运行时还会误判"文字顶边"。改成用选中的列区间
        # 重新量一遍：一行里至少 30% 宽度是亮的才算文字行；整段 90% 都亮的则是框线
        # （按钮描边横线正好横穿文字所在列），排除。
        row_need = max(2, int(0.30 * span))
        line_need = max(4, int(0.90 * span))
        tight_rows = []
        for y in range(h):
            if y in line_rows:
                continue
            cnt = masks[y][x0:x1].count(255)
            if row_need <= cnt < line_need:
                tight_rows.append(y)
        if len(tight_rows) >= 4:
            det_y0, det_y1 = tight_rows[0], tight_rows[-1]
            h_t = det_y1 - det_y0 + 1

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


class ScreenGrid:
    """整屏粗格网格签名：判断"画面哪一块发生了大幅变化"，用于自动发现弹框。

    每格取样 9 个点取均值，2K 分辨率下约 2600 格；再取"最大连通块"，
    地图上零散的动画/光效只会形成很小的连通块，不会误判。
    """

    def __init__(self, block: int = 32):
        self.block = max(12, int(block))

    def build(self, buf, w: int, h: int):
        b = self.block
        gw = (w + b - 1) // b
        gh = (h + b - 1) // b
        vals = [0] * (gw * gh)
        for gy in range(gh):
            y0 = gy * b
            y1 = min(h, y0 + b)
            ym = (y0 + y1) // 2
            for gx in range(gw):
                x0 = gx * b
                x1 = min(w, x0 + b)
                xm = (x0 + x1) // 2
                total = 0
                for yy in (y0, ym, y1 - 1):
                    base = yy * w
                    for xx in (x0, xm, x1 - 1):
                        total += buf[(base + xx) * 4 + 1]
                vals[gy * gw + gx] = total // 9
        return gw, gh, vals

    @staticmethod
    def changed(a, b, thr: int = 20):
        return [abs(x - y) > thr for x, y in zip(a, b)]

    @staticmethod
    def largest_cluster(flags, gw: int, gh: int):
        """返回最大连通块：(格数, gx0, gy0, gx1, gy1, 中位数中心cx, cy)。

        中心用"中位数"而不是包围盒中心：包围盒容易被少量离群块拉偏
        （比如弹框出现时状态栏文字也变了），用中位数能稳稳落在主体区域上。
        """
        seen = [False] * (gw * gh)
        best = (0, 0, 0, 0, 0, 0, 0)
        for start in range(gw * gh):
            if not flags[start] or seen[start]:
                continue
            stack = [start]
            seen[start] = True
            n = 0
            gx0 = gy0 = 1 << 30
            gx1 = gy1 = -1
            xs = []
            ys = []
            while stack:
                idx = stack.pop()
                n += 1
                gx, gy = idx % gw, idx // gw
                xs.append(gx)
                ys.append(gy)
                if gx < gx0:
                    gx0 = gx
                if gx > gx1:
                    gx1 = gx
                if gy < gy0:
                    gy0 = gy
                if gy > gy1:
                    gy1 = gy
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = gx + dx, gy + dy
                    if 0 <= nx < gw and 0 <= ny < gh:
                        ni = ny * gw + nx
                        if flags[ni] and not seen[ni]:
                            seen[ni] = True
                            stack.append(ni)
            if n > best[0]:
                xs.sort()
                ys.sort()
                best = (n, gx0, gy0, gx1, gy1, xs[n // 2], ys[n // 2])
        return best


def find_red_button(buf, w: int, h: int, x0: int, y0: int, x1: int, y1: int,
                    step: int = 2, min_pixels: int = 120, min_width: int = 18):
    """在指定区域内找"红色按钮"，返回要点击的中心坐标 (x, y)，找不到返回 None。

    关键点：确认框里「是 / 否」是**并排的一对**同样的红底按钮，而背景地图上的
    红色地块形状杂乱、尺寸不一。所以判定顺序是：
      1. 先找"成对且形状相近、水平相邻"的两个红块 → 取左边那个（= 是）；
      2. 没有成对的，再取形状最像按钮（宽扁、填充率高）的一块；
      3. 都没有就返回 None，由调用方走兜底逻辑。
    这样即使搜索范围里混进了红色地图，也不会点到地图上。
    """
    x0 = max(0, int(x0))
    y0 = max(0, int(y0))
    x1 = min(w, int(x1))
    y1 = min(h, int(y1))
    if x1 - x0 < 16 or y1 - y0 < 8:
        return None

    step = max(1, int(step))
    n = x1 - x0
    counts = [0] * n
    ytop = [-1] * n
    ybot = [-1] * n
    for y in range(y0, y1, step):
        base = y * w
        for x in range(x0, x1, step):
            i = (base + x) * 4
            r = buf[i + 2]
            g = buf[i + 1]
            b = buf[i]
            if r > 105 and g < 80 and b < 80 and r - g > 45:
                k = x - x0
                counts[k] += 1
                if ytop[k] < 0:
                    ytop[k] = y
                ybot[k] = y

    runs = []
    start = None
    for i in range(n):
        if counts[i] > 0:
            if start is None:
                start = i
        elif start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, n - 1))

    merged = []
    for a, b in runs:
        if merged and a - merged[-1][1] <= 4:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))

    cands = []
    for a, b in merged:
        width = b - a + 1
        total = sum(counts[a:b + 1])
        if width < min_width or total < min_pixels:
            continue
        top = min(v for v in ytop[a:b + 1] if v >= 0)
        bot = max(ybot[a:b + 1])
        height = bot - top + 1
        if height < 8 or height > 220:
            continue
        # 红块填充率：真按钮是实心矩形，地图地块边缘杂乱、填充率低
        density = total * step * step / float(width * height)
        if density < 0.32:
            continue
        cands.append({
            'x0': a, 'x1': b, 'w': width, 'h': height,
            'cx': x0 + (a + b) // 2, 'cy': (top + bot) // 2,
            'n': total, 'density': density,
        })

    # ① 优先找"成对的按钮"（是 / 否）
    # 成对之外，两个都必须是"按钮形状"：宽扁、实心（地图上圆形/方形红色地块
    # 的高宽比接近 1，会在这里被排除，避免被当成按钮对）。
    best_pair = None
    for i, A in enumerate(cands):
        if not (0.15 <= A['h'] / float(A['w']) <= 0.9):
            continue
        for j, B in enumerate(cands):
            if i == j or A['cx'] >= B['cx']:
                continue
            if not (0.6 <= A['w'] / float(B['w']) <= 1.6):
                continue
            if not (0.15 <= B['h'] / float(B['w']) <= 0.9):
                continue
            if abs(A['cy'] - B['cy']) > max(24, A['h']):
                continue
            gap = B['x0'] - A['x1']
            if not (-2 <= gap <= 3 * A['w']):
                continue
            # 评分：填充率优先，其次像素量——按钮是实心的，地图斑块边缘破碎
            score = (round(min(A['density'], B['density']), 2), min(A['n'], B['n']))
            if best_pair is None or score > best_pair[0]:
                best_pair = (score, A)
    if best_pair:
        A = best_pair[1]
        return (A['cx'], A['cy'])

    # ② 退而求其次：取最左侧、形状像按钮的一块（宽扁、填充率高）
    shaped = [c for c in cands if 0.12 <= c['h'] / float(c['w']) <= 0.9]
    if shaped:
        A = min(shaped, key=lambda c: c['cx'])
        return (A['cx'], A['cy'])
    return None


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


class PatchProbe:
    """把一块区域压成 gw×gh 的灰度网格，用于判断"这块画面是不是明显变了"。

    不依赖文字：弹框出现会整块盖住原画面，平均差极大；地图上的小动画、
    光效只影响少数格子，平均差很小。
    """

    def __init__(self, gw: int = 16, gh: int = 8):
        self.gw = max(4, int(gw))
        self.gh = max(2, int(gh))

    def sign(self, raw, w: int, h: int):
        """返回网格灰度均值序列（0~255），长度 gw*gh；失败返回空元组。"""
        if not raw or len(raw) < w * h * 4:
            return ()
        out = []
        for gy in range(self.gh):
            y0 = gy * h // self.gh
            y1 = max(y0 + 1, (gy + 1) * h // self.gh)
            for gx in range(self.gw):
                x0 = gx * w // self.gw
                x1 = max(x0 + 1, (gx + 1) * w // self.gw)
                total = 0
                cnt = 0
                for y in range(y0, y1):
                    base = y * w
                    for x in range(x0, x1):
                        total += raw[(base + x) * 4 + 1]
                        cnt += 1
                out.append(total / cnt if cnt else 0.0)
        return tuple(out)

    @staticmethod
    def diff(a, b) -> float:
        """两份网格的归一化平均绝对差（0~1）。"""
        n = min(len(a), len(b))
        if n == 0:
            return 1.0
        total = 0.0
        for i in range(n):
            total += abs(a[i] - b[i])
        return total / (n * 255.0)


def make_baseline(frame: 'TextFrame', w: int, h: int, cursor_mask=None) -> dict:
    """把一帧的文字特征固化成一个可持久化的"基准"字典。"""
    return {
        'profile': list(frame.profile),
        'width': frame.width,
        'height': frame.height,
        'pixels': frame.pixels,
        'invert': bool(frame.invert),
        'roi_w': w,
        'roi_h': h,
        'cursor_mask': [int(v) for v in cursor_mask] if cursor_mask else None,
        'bbox': [int(v) for v in frame.bbox],
        'thr': int(frame.thr),
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }


def evaluate_frame(frame: 'TextFrame', baseline: dict, sim_thr: float):
    """把一帧与基准比对，返回 (是否仍是目标状态, 指标明细)。

    三项特征（相似度 / 宽度比 / 像素比）里有两项越界就判为"状态已变"：
      · 文字真正变化时三项会同时越界，留一项做容错；
      · 画面轻微抖动通常只扰动其中一项，不会误停。
    """
    if not frame.ok:
        return False, {'sim': 0.0, 'rw': 0.0, 'rp': 0.0, 'votes': 0,
                       'reason': frame.reason}

    sim = band_min_similarity(baseline.get('profile', ()), frame.profile, 3)
    bw = baseline.get('width') or 0
    bp = baseline.get('pixels') or 0
    rw = frame.width / bw if bw else 0.0
    rp = frame.pixels / bp if bp else 0.0

    votes = 0
    if sim < sim_thr:
        votes += 1
    # 宽度/像素的容差留得宽一些：贴着阈值的边缘光晕偶尔会让检测到的包围盒
    # 差几个像素；真文字变化时这两项是成倍变化（≈2.0），不会漏
    if not (0.80 <= rw <= 1.25):
        votes += 1
    if not (0.65 <= rp <= 1.50):
        votes += 1
    return votes < 2, {'sim': sim, 'rw': rw, 'rp': rp, 'votes': votes, 'reason': ''}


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
