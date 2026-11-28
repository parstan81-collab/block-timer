# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

root = Path(SPECPATH)
assets = [(str(root / name), '.') for name in
          ('play.png', 'puse.png', 'end of work.png', 'my_icon.ico',
           'back page.png', 'next page.png', 'set.png', 'mute.png')]
a = Analysis([str(root / 'countere00.py')], pathex=[str(root)],
             binaries=[], datas=assets, hiddenimports=['pystray._win32'],
             hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[],
             noarchive=False, optimize=0)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='تایمر بلوک',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=True,
          upx_exclude=[], runtime_tmpdir=None, console=False,
          disable_windowed_traceback=False, argv_emulation=False,
          target_arch=None, codesign_identity=None, entitlements_file=None,
          icon=[str(root / 'my_icon.ico')])
