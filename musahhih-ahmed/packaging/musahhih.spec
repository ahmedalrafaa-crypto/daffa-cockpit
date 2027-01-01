# بناء «مصحّح أحمد» ملفَّ EXE (مجلد واحد):  pyinstaller --noconfirm --clean packaging/musahhih.spec
from pathlib import Path

root = Path(SPECPATH).parent
icon = str(root / "packaging" / "icon.ico")

a = Analysis(
    [str(root / "run.py")],
    pathex=[str(root)],
    datas=[(str(root / "musahhih" / "assets"), "musahhih/assets")],
    excludes=["pytest", "tkinter", "matplotlib", "IPython", "pandas", "scipy", "lxml"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="MusahhihAhmed",
    console=False,
    icon=icon,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="MusahhihAhmed")
