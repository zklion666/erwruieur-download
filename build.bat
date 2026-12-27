@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] 安装依赖...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo [2/4] 下载油管解析要用的小 JS 引擎...
if not exist "qjs.exe" (
  powershell -NoProfile -Command "Invoke-WebRequest -Uri 'https://github.com/quickjs-ng/quickjs/releases/download/v0.12.1/qjs-windows-x86_64.exe' -OutFile 'qjs.exe' -UseBasicParsing"
)

echo [3/4] 打包...
pyinstaller --noconfirm --clean --onefile --windowed --name TestDownload --collect-all yt_dlp --collect-all yt_dlp_ejs --collect-all imageio_ffmpeg --add-binary "qjs.exe;." app.py

echo [4/4] 改名...
copy /Y "dist\TestDownload.exe" "dist\测试下载.exe"

echo.
echo 完成！exe 在 dist\测试下载.exe
pause
