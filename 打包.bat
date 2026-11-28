@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal

echo ============================================================
echo  PerfDog 报告导出 - 打包为 exe
echo  产物：dist\PerfDog报告导出.exe（单文件，双击即启动网页）
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 没有找到 python，请先安装 Python 3.9+ 并勾选 Add to PATH
  goto :end
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo [信息] 未安装 PyInstaller，正在安装...
  python -m pip install pyinstaller
  if errorlevel 1 goto :err
)

python -c "import fastapi, uvicorn, openpyxl, requests" >nul 2>nul
if errorlevel 1 (
  echo [信息] 缺少运行依赖，正在安装 requirements.txt ...
  python -m pip install -r requirements.txt
  if errorlevel 1 goto :err
)

echo [1/3] 清理上次的构建产物...
if exist build rmdir /s /q build
if exist "dist\PerfDog报告导出.exe" del /q "dist\PerfDog报告导出.exe"

echo [2/3] 开始打包（约 1-3 分钟，请勿关闭窗口）...
python -m PyInstaller --noconfirm --clean perfdog.spec
if errorlevel 1 goto :err

echo [3/3] 复制使用说明...
if exist "docs\使用说明.txt" copy /y "docs\使用说明.txt" "dist\使用说明.txt" >nul

echo.
echo 打包完成！
echo   产物：%CD%\dist\PerfDog报告导出.exe
echo   用法：双击 exe，等控制台打印地址后浏览器会自动打开
echo   数据：默认保存在 exe 同目录的 data 文件夹（模板、别名等）
echo.
goto :end

:err
echo.
echo [失败] 打包过程中出错，请看上面的报错信息。

:end
pause
endlocal
