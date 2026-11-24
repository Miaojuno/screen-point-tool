# ScreenPointTool — 项目开发说明

## 一、项目概述

本项目是一个 Windows 桌面小工具，基于 Python 3.10+ 和 tkinter 构建，使用 PyInstaller 打包为单文件 exe。核心功能包括屏幕坐标实时定位、坐标收藏、多显示器支持、点位分组、快捷键自定义与鼠标连点。

## 二、技术栈

| 技术项 | 版本 | 说明 |
|--------|------|------|
| Python | 3.10+ | 开发语言 |
| tkinter | 内置 | GUI 框架 |
| pynput | >=1.7.6 | 全局键盘监听 |
| PyInstaller | >=6.3.0 | 打包工具 |
| ctypes / Win32 API | 内置 | 鼠标控制、屏幕枚举、窗口属性 |

## 三、项目结构

```
screen-point-tool/
├── app/                          # 主业务包
│   ├── __init__.py               # 包导出
│   ├── config_manager.py         # JSON 配置持久化（单例模式）
│   ├── utils.py                  # Win32 API 封装（鼠标、屏幕、快捷键、窗口样式）
│   ├── tracker.py                # 定位模式悬浮窗
│   ├── mask.py                   # 定位时全局半透明蒙罩
│   ├── point_label.py            # 屏幕常驻点位标签（十字准星）
│   ├── bookmark_manager.py       # 收藏管理面板（含分组筛选）
│   └── main_window.py            # 极简主界面弹框（无边框、强制置顶）
├── main.py                       # 入口文件 / App 主控制器
├── requirements.txt              # Python 依赖
├── design.md                     # 产品设计文档
├── DEV.md                        # 本文件
└── USER_MANUAL.md                # 用户使用手册
```

## 四、本地运行

### 4.1 环境准备

确保已安装 Python 3.10 或更高版本（推荐 3.11/3.12）。

```powershell
# 检查 Python 版本
python --version
# 或
py -3 --version
```

### 4.2 安装依赖

```powershell
# 进入项目根目录
cd path\to\screen-point-tool

# 安装依赖
py -3 -m pip install -r requirements.txt
```

`requirements.txt` 内容：

```
pynput>=1.7.6
pyinstaller>=6.3.0
```

> tkinter 为 Python 内置模块，无需额外安装。

### 4.3 运行项目

```powershell
py -3 main.py
```

程序启动后会显示一个极简悬浮工具栏（约 280x40 像素），即表示运行成功。

### 4.4 运行时文件

首次运行会在 exe（或 main.py）同级目录下自动生成 `config.json`，用于存储收藏点、分组和设置。该文件可随程序一起复制迁移。

## 五、打包项目

### 5.1 打包为单文件 exe

```powershell
py -3 -m PyInstaller --onefile --windowed --name ScreenPointTool main.py
```

参数说明：

| 参数 | 说明 |
|------|------|
| `--onefile` | 打包为单个可执行文件 |
| `--windowed` | 不显示控制台黑窗口（GUI 程序必需） |
| `--name` | 指定输出文件名 |
| `main.py` | 入口脚本 |

打包完成后，输出目录结构：

```
dist/
└── ScreenPointTool.exe         # 主程序
build/                          # 构建缓存（可删除）
ScreenPointTool.spec            # PyInstaller 配置（可保留复用）
```

### 5.2 分发给用户

将 `dist/ScreenPointTool.exe` 复制到任意文件夹即可运行。首次运行会自动在同目录生成 `config.json`。

建议的分发结构：

```
ScreenPointTool/
├── ScreenPointTool.exe
└── config.json                 # 用户配置（首次运行自动生成）
```

### 5.3 重新打包

如果修改了代码，直接重新执行打包命令即可。建议先清理旧构建：

```powershell
# 删除旧构建缓存（可选）
Remove-Item -Recurse -Force build, dist
Remove-Item ScreenPointTool.spec

# 重新打包
py -3 -m PyInstaller --onefile --windowed --name ScreenPointTool main.py
```

### 5.4 体积优化（可选）

若觉得 PyInstaller 打包体积过大，可尝试使用 **Nuitka**：

```powershell
py -3 -m pip install nuitka
py -3 -m nuitka --standalone --onefile --windows-disable-console --output-filename=ScreenPointTool.exe main.py
```

> Nuitka 打包体积更小、启动更快，但编译时间较长。

## 六、开发规范

### 6.1 模块职责

| 模块 | 职责 | 对外暴露 |
|------|------|----------|
| `config_manager.py` | 读写 `config.json`，管理收藏点/分组/设置 | `ConfigManager` 单例 |
| `utils.py` | Win32 API 封装，纯工具函数 | `get_mouse_pos`, `get_screen_info`, `move_mouse` 等 |
| `tracker.py` | 定位模式悬浮窗 + 收藏命名弹框 | `TrackerWindow` |
| `mask.py` | 定位时全屏半透明蒙罩，防止点击穿透 | `MaskOverlay` |
| `point_label.py` | 屏幕常驻十字准星（含空心十字交互）。注意它是置顶的分层窗口，会被抓屏合成进画面——连点运行期间由 `App._suppress_labels` 统一隐藏 | `PointLabel` |
| `bookmark_manager.py` | 收藏面板 UI、分组筛选、点位高亮 | `BookmarkManager` |
| `main_window.py` | 无边框主工具栏 UI、强制置顶、连点状态显示 | `MainWindow` |
| `vision.py` | ROI 抓屏（GDI BitBlt + DIB）与文字形状特征提取，无第三方依赖 | `ScreenGrabber`, `TextProbe`, `profile_similarity` |
| `signup_clicker.py` | 报名连点引擎：锁定鼠标、点前文字校验、文字变更即停、判定日志 | `SignupClicker` |
| `signup_ui.py` | 锁定效果提示徽标（可按阶段换标题）、实时判定日志窗口、取样框预览 | `LockBadge`, `SignupLogWindow`, `RoiPreview` |
| `wininput.py` | SendInput 鼠标/键盘注入、窗口标题与前台窗口查询（两个连点功能共用） | `send_left_click`, `send_key`, `foreground_hwnd` |
| `declare_clicker.py` | 宣战连点引擎（两阶段）：阶段一在入口位置预连点（OCR 只拦成功词/否决词）→ 读到完整「确认宣战」转阶段二（读到才点）→ OCR 确认弹框（读「是否要确认宣战」）→ 回车确认 + 三路信号复核；形状比对兜底没有阶段一 | `DeclareClicker`, `PHASE_PRE`, `PHASE_CONFIRM`, `ROI_SIZES` |
| `ocr.py` | RapidOCR 封装（单行识别、关键词裁决、整块识别、调试截图），两个连点共用引擎 | `OcrRechecker`, `get_rechecker`, `get_declare_rechecker` |
| `main.py` | 模块组装、事件路由、快捷键监听、全局悬停检测、鼠标连点线程；连点运行期间隐藏全部点位标记（准星会被抓屏抓进画面）并在结束后恢复 | `App` |

### 6.2 配置持久化格式

见 [design.md](design.md) 第五章「数据结构与持久化」。

### 6.3 新增功能建议流程

1. 阅读 `design.md` 确认需求是否已有规划
2. 在对应模块中实现功能
3. 更新 `main.py` 中的事件路由
4. 运行 `py -3 main.py` 验证
5. 重新打包测试

## 七、常见问题

### Q1: 运行时提示 `No module named 'pynput'`

```powershell
py -3 -m pip install pynput
```

缺少 pynput 时，程序会自动降级为 ctypes 轮询方式监听快捷键，功能仍然可用但 CPU 占用略高。

### Q2: 打包后 exe 无法运行

检查是否使用了 `--windowed` 参数。若去掉 `--windowed` 后能看到控制台报错，根据错误信息修复。

常见原因：
- 使用了 Python 未内置的模块但未正确安装
- `config.json` 路径权限问题（确保 exe 所在目录有写入权限）

### Q3: 多显示器坐标异常 / DPI 缩放问题

`utils.py` 中的 `get_screen_info()` 使用 Win32 `EnumDisplayMonitors` 枚举显示器。程序已调用 `SetProcessDpiAwarenessContext` 启用 DPI 感知，统一物理像素坐标系。若坐标仍异常，请检查：
- 显示器排列设置（Windows 设置 > 系统 > 显示）
- 各显示器的缩放比例是否一致

### Q4: 窗口边框未去除 / 任务栏显示问题

主窗口使用 `overrideredirect(True)` 创建无边框窗口，默认不在任务栏显示。若在某些系统上出现异常：
- 确保未在代码中调用 `show_window_in_taskbar` 等覆盖样式的 API
- 无边框窗口依赖 tkinter 原生实现，通常无需额外处理

## 八、扩展方向

见 [design.md](design.md) 第九章「后续可扩展方向」。
