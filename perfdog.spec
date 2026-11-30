# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（单文件 exe）。

构建命令（或直接双击 打包.bat）：
    python -m PyInstaller --noconfirm --clean perfdog.spec

要点说明：
  1. datas：收录网页运行资源、已核对摘要的图文 PDF 和后备 README。运行时从 sys._MEIPASS 读取。
  2. hiddenimports：uvicorn 的动态导入（loops/protocols/lifespan）PyInstaller
     静态分析看不到，必须显式收集，否则 exe 启动会 ModuleNotFoundError。
  3. excludes：排除完全用不到的大库，减小体积。
  4. onefile：EXE 直接带 binaries/datas，不生成 COLLECT 目录。
"""
import sys
from pathlib import Path

# spec 执行时项目根不一定在 sys.path；从 spec 自身位置加载同一套文档发行规则。
root = Path(SPECPATH).resolve()
sys.path.insert(0, str(root))
from core.guide import packaged_data

for required in ('static/univer/index.html', 'static/univer/THIRD_PARTY_NOTICES.txt'):
    if not Path(required).is_file():
        raise SystemExit('Missing Univer bundle/notices; run npm.cmd run build in univer before packaging: ' + required)

from PyInstaller.utils.hooks import collect_submodules

# uvicorn 用字符串动态加载协议实现，这里把它所有子模块都收进来
hidden = collect_submodules("uvicorn")
hidden += [
    "anyio._backends._asyncio",
    "h11",
    "httptools",          # 未安装时 PyInstaller 只警告，不影响纯 python 实现
    "websockets",
    "watchfiles",
    "email.mime.multipart",  # openpyxl / starlette 间接用到
]

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=[],
    datas=packaged_data(root),
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 本项目完全不用的重型库，排除后 exe 小很多、启动更快
        "tkinter", "matplotlib", "numpy", "pandas", "scipy", "PIL",
        "IPython", "pytest", "setuptools", "pip",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PerfDog报告导出",
    icon="static/icon.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,        # 保留控制台：能看到本机/局域网地址和报错，方便排障
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
