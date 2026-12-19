# PyInstaller one-folder distribution. Both entry points share the same runtime.
from pathlib import Path

here = Path(SPECPATH)
a = Analysis([str(here / "launcher.py")], pathex=[str(here.parent)],
             binaries=[], datas=[], hiddenimports=[], hookspath=[], runtime_hooks=[],
             excludes=["pytest", "unittest", "numpy", "PIL", "matplotlib", "pandas"],
             noarchive=False)
pyz = PYZ(a.pure)
gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="YGOAgent",
          console=False, debug=False, strip=False, upx=False)
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="YGOAgentCLI",
          console=True, debug=False, strip=False, upx=False)
dist = COLLECT(gui, cli, a.binaries, a.datas, name="YGOAgent", strip=False, upx=False)
