# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置：字幕提取与翻译工具
用法：python3 -m PyInstaller build.spec --clean --noconfirm
"""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = []
binaries = []
hiddenimports = []

# 这些包带原生动态库 / 数据文件，必须显式收集
for pkg in (
    "ctranslate2",
    "av",
    "onnxruntime",
    "tokenizers",
    "huggingface_hub",
    "faster_whisper",
):
    datas += collect_data_files(pkg, include_py_files=False)

# 隐式导入的模块
hiddenimports += collect_submodules("faster_whisper")
hiddenimports += collect_submodules("ctranslate2")
hiddenimports += ["scipy", "scipy.special", "tqdm", "yaml"]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "numpy.testing", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="字幕翻译工具",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # GUI 程序，不显示终端窗口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="字幕翻译工具",
)

# macOS 打包成 .app bundle
app = BUNDLE(
    coll,
    name="字幕翻译工具.app",
    icon=None,
    bundle_identifier="com.local.subtitle.translator",
    info_plist={
        "NSHighResolutionCapable": True,
        "CFBundleDisplayName": "字幕翻译工具",
        "CFBundleName": "字幕翻译工具",
    },
)
