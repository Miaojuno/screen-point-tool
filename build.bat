@echo off
rem 打包 ScreenPointTool（自动带上 RapidOCR 模型，如果本机已安装）。
rem
rem 注意：不要用 "pyinstaller main.py" 打包——它会用默认模板覆盖
rem ScreenPointTool.spec，模型收集逻辑丢失后，打出的 exe 运行时报
rem config.yaml FileNotFoundError、OCR 功能失效。
cd /d "%~dp0"
pyinstaller --noconfirm ScreenPointTool.spec
echo.
echo 完成：dist\ScreenPointTool.exe
pause
