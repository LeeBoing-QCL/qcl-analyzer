# -*- mode: python ; coding: utf-8 -*-
import os

ROOT_DIR = os.path.abspath(os.path.join(SPECPATH, '..'))

a = Analysis(
    [os.path.join(SPECPATH, 'launcher.py')],
    pathex=[ROOT_DIR],
    binaries=[],
    datas=[(os.path.join(SPECPATH, 'app.ico'), '.')],
    hiddenimports=[
        'scipy.signal',
        'qcl_tool.app',
        'qcl_tool.signal_processing',
        'qcl_tool.nonlinearity',
        'qcl_tool.changelog',
        'qcl_tool.updater',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'numba', 'llvmlite', 'sympy', 'whisper', 'akshare', 'baostock', 'openpyxl', 'lxml', 'bs4', 'flask', 'werkzeug', 'cryptography', 'curl_cffi', 'tiktoken', 'pytdx', 'mootdx', 'tdxpy', 'mplfinance', 'networkx', 'docx', 'PyQt5', 'PyQt6', 'PySide6', 'IPython', 'pytest'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='QCL信号分析工具',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(SPECPATH, 'app.ico')],
)
