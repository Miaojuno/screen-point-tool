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
# 安装依赖（requirements.txt：pynput / pyinstaller；OCR 依赖需单独装）
pip install -r requirements.txt
py -3 -m pip install rapidocr_onnxruntime

# 运行
python main.py
```

环境要求：Python 3.10+，Windows 10/11。

## 打包

**务必用 `ScreenPointTool.spec` 打包**，不要用 `pyinstaller main.py`——那会按默认模板
重新生成 spec，RapidOCR 的 `.onnx` 模型和 `config.yaml` 不再被收集，打出的 exe 运行时
报 `config.yaml FileNotFoundError`，OCR 判定功能失效。

### 包含 OCR 的完整版

在**已安装 `rapidocr_onnxruntime` 的解释器**下执行（等价于直接运行 `build.bat`）：

```powershell
py -3 -m PyInstaller --noconfirm ScreenPointTool.spec
```

| 事项 | 说明 |
|------|------|
| 解释器 | 必须是装了 `rapidocr_onnxruntime` 的 Python（本机为系统 `py -3`）；项目内 `.venv` 未装 OCR 依赖，用它只会打出精简版 |
| 打包前提 | `py -3 -c "import rapidocr_onnxruntime"` 能正常导入，spec 才会自动 collect_all 收集模型 |
| 产物 | `dist\ScreenPointTool.exe`，带 OCR 约 127 MiB（132,845,940 字节） |
| 精简版 | 打包环境未装 `rapidocr_onnxruntime` 时自动降级：OCR 判定关闭，运行时给出提示（体积约 50 多 MB） |

> 验证是否打成了带 OCR 的版本：打包日志里应出现 `rapidocr_onnxruntime` / `onnxruntime`
> 的收集记录；否则检查是否用错了 Python 环境。
>
> 更硬的判据（体积对不上时用这个）：带 OCR 的 exe 里必须含三个模型文件
> `rapidocr_onnxruntime\models\ch_PP-OCRv4_det_infer.onnx` 等和 `rapidocr_onnxruntime\config.yaml`。
> 可用 `pyi-archive_viewer -l dist\ScreenPointTool.exe` 查看；缺了它们启动后 OCR 判定必然失效。

> 注意：`--noconfirm` 会**清空 `dist` 目录**再输出，`dist` 里用户运行产生的
> `screen_point_tool_config.json` 会被一起删掉，打包前记得先备份。

> 若发现 `ScreenPointTool.spec` 只有 700 字节左右、里面没有 `collect_all`，说明它被
> `pyinstaller main.py` 覆盖成了默认模板，用 git 恢复不了（该文件未纳入版本库），
> 需要按本文件里的收集逻辑重新写回。

## 文档

- [用户使用手册](USER_MANUAL.md)
- [开发说明](DEV.md)
- [设计文档](design.md)

## 技术栈

Python 3.10+ · tkinter · pynput · PyInstaller · Win32 API
