@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] 安装依赖...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo [2/3] 打包...
pyinstaller --noconfirm --clean --onefile --windowed --name TestDownload --collect-all yt_dlp --collect-all imageio_ffmpeg app.py

echo [3/3] 改名...
copy /Y "dist\TestDownload.exe" "dist\测试下载.exe"

echo.
echo 完成！exe 在 dist\测试下载.exe
pause
