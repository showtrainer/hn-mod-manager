"""Build the Windows programs with PyInstaller (milestone 7).

    pip install pyinstaller
    python build.py

Makes, in dist\\:
    HNModManager.exe   the window (no console)
    hnmm.exe           the command-line tool (same features: locate, scan, diagnose, fix, undo)
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from core import APP_NAME, __version__

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
ICON = ROOT / "assets" / "icon.ico"

VERSION_INFO = """\
VSVersionInfo(
  ffi=FixedFileInfo(filevers={v4}, prodvers={v4}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', '{desc}'),
      StringStruct('FileVersion', '{v}'),
      StringStruct('InternalName', '{name}'),
      StringStruct('OriginalFilename', '{name}.exe'),
      StringStruct('ProductName', '{product}'),
      StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def version_file(name: str, desc: str) -> Path:
    parts = [int(x) for x in __version__.split(".")] + [0, 0, 0]
    path = BUILD / f"{name}_version.txt"
    path.write_text(VERSION_INFO.format(v4=tuple(parts[:4]), v=__version__, name=name, desc=desc,
                                        product=APP_NAME), encoding="utf-8")
    return path


def pyinstaller(script: str, name: str, desc: str, windowed: bool) -> Path:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
           "--windowed" if windowed else "--console",
           "--name", name, "--icon", str(ICON),
           "--version-file", str(version_file(name, desc)),
           "--add-data", f"{ICON};assets",
           "--distpath", str(DIST), "--workpath", str(BUILD / name), "--specpath", str(BUILD),
           # not used by the app; keeps the .exe smaller
           "--exclude-module", "unittest", "--exclude-module", "pydoc", "--exclude-module", "test",
           str(ROOT / script)]
    print(">", " ".join(cmd[3:]))
    subprocess.run(cmd, check=True, cwd=ROOT)
    return DIST / f"{name}.exe"


def main() -> int:
    if not ICON.is_file():
        subprocess.run([sys.executable, str(ROOT / "scripts" / "make_icon.py")], check=True)
    shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.mkdir(parents=True)
    built = [
        pyinstaller("gui.py", "HNModManager", f"{APP_NAME}", windowed=True),
        pyinstaller("cli.py", "hnmm", f"{APP_NAME} (command line)", windowed=False),
    ]
    print()
    for exe in built:
        print(f"built {exe}  ({exe.stat().st_size / 1_048_576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
