# ScreenPointTool — 屏幕坐标定位工具

一款专为 Windows 设计的轻量级屏幕坐标定位桌面小工具，帮助 UI 设计、前端开发、自动化测试等场景快速查看和收藏屏幕坐标。

## 功能

- **实时坐标定位** — 进入定位模式后，鼠标附近实时显示像素坐标和百分比坐标
- **坐标收藏** — 在定位模式下收藏当前坐标点，支持自定义命名
- **十字准星常驻显示** — 收藏点以十字准星形式悬浮在屏幕上，支持自定义大小、颜色、线宽和透明度
- **收藏管理面板** — 浏览、搜索、分组管理所有收藏点，支持飞移到坐标位置
- **多显示器支持** — 自动识别多屏幕，坐标与屏幕绑定，飞移时定位到正确的屏幕
- **分组管理** — 按项目或场景对收藏点进行分组，方便切换查看
- **全局快捷键** — 支持自定义快捷键（默认 F6 定位、Ctrl+Shift+C 收藏、F7 收藏菜单）
- **设置实时预览** — 调整点位样式时即时生效，所见即所得

## 快速开始

从 [Releases] 下载 `ScreenPointTool.exe`，双击运行即可。

首次运行会自动在同目录生成 `config.json` 配置文件。

## 开发

```powershell
# 安装依赖
pip install -r requirements.txt
pip install rapidocr_onnxruntime

# 运行
python main.py

# 打包
pyinstaller --onefile --windowed --name ScreenPointTool main.py
```

环境要求：Python 3.10+，Windows 10/11。

## 文档

- [用户使用手册](USER_MANUAL.md)
- [开发说明](DEV.md)
- [设计文档](design.md)

## 技术栈

Python 3.10+ · tkinter · pynput · PyInstaller · Win32 API
