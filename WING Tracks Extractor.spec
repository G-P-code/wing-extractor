# -*- mode: python ; coding: utf-8 -*-
# Būvēšana:  ../wing-extractor-env/bin/pyinstaller --noconfirm "WING Tracks Extractor.spec"

a = Analysis(
    ['run.py'],
    datas=[('live_rec_icon.png', '.')],
    excludes=['tkinter'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
          name='WING Tracks Extractor', console=False)
coll = COLLECT(exe, a.binaries, a.datas, name='WING Tracks Extractor')
app = BUNDLE(
    coll,
    name='WING Tracks Extractor.app',
    icon='live_rec_icon.icns',
    bundle_identifier='com.wingextractor.app',
    info_plist={'NSHighResolutionCapable': True, 'CFBundleShortVersionString': '3.2',
                'LSMinimumSystemVersion': '14.4'},
)
