"""Build the Windows download with PyInstaller.

    pip install -r requirements-dev.txt
    python build.py           # the window version, zipped for release
    python build.py --cli     # also the command-line version (dist\\hnmm\\)

Makes, in dist\\:
    HNModManager\\                           the program folder: HNModManager.exe + _internal\\
    HNModManager-<version>-win64.zip        that folder, zipped, with a short "How to start" note

The program is built as a normal folder (PyInstaller "onedir"), not one self-unpacking .exe.
Nothing is unpacked into Temp when it starts and it runs as a single process, which is what
antivirus sandboxes flag most often in one-file builds.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from core import APP_NAME, __version__

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
ICON = ROOT / "assets" / "icon.ico"
ZIP_FOLDER = "HN Mod Manager"          # top folder inside the zip

HOW_TO_START = f"""\
{APP_NAME} {__version__}

1. Make sure you extracted this zip (right-click it > Extract All).
   The program does not work from inside the zip.
2. Open HNModManager.exe.
3. Keep the _internal folder next to HNModManager.exe. The program needs it.

If Windows says "Windows protected your PC", click More info > Run anyway.
This happens because the program is not code-signed. It is free, open source and
makes no internet connections. Source code, checksums and virus scans:
https://github.com/showtrainer/hn-mod-manager

To remove it, delete this folder. Your mods are not inside it.
"""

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
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
           "--windowed" if windowed else "--console",
           "--name", name, "--icon", str(ICON),
           "--version-file", str(version_file(name, desc)),
           "--add-data", f"{ICON};assets",
           "--distpath", str(DIST), "--workpath", str(BUILD / name), "--specpath", str(BUILD),
           # not used by the app; keeps the download smaller
           "--exclude-module", "unittest", "--exclude-module", "pydoc", "--exclude-module", "test",
           str(ROOT / script)]
    print(">", " ".join(cmd[3:]))
    subprocess.run(cmd, check=True, cwd=ROOT)
    return DIST / name


# Tcl's time-zone and date-translation files (~740 small files) are only used by Tcl's
# "clock" command, which the app never calls. Dropping them makes the zip extract much faster.
UNUSED_DATA = ("_internal/_tcl_data/tzdata", "_internal/_tcl_data/msgs")


def prune(folder: Path) -> None:
    for rel in UNUSED_DATA:
        shutil.rmtree(folder / rel, ignore_errors=True)


def make_zip(folder: Path) -> Path:
    out = DIST / f"HNModManager-{__version__}-win64.zip"
    out.unlink(missing_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr(f"{ZIP_FOLDER}/How to start.txt", HOW_TO_START.replace("\n", "\r\n"))
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, f"{ZIP_FOLDER}/{f.relative_to(folder).as_posix()}")
    return out


def folder_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cli", action="store_true", help="also build the command-line version")
    args = ap.parse_args(argv)

    if not ICON.is_file():
        subprocess.run([sys.executable, str(ROOT / "scripts" / "make_icon.py")], check=True)
    shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.mkdir(parents=True)

    gui = pyinstaller("gui.py", "HNModManager", APP_NAME, windowed=True)
    prune(gui)
    zipped = make_zip(gui)
    print()
    print(f"built {gui}  ({folder_size(gui) / 1_048_576:.1f} MB)")
    print(f"built {zipped}  ({zipped.stat().st_size / 1_048_576:.1f} MB)")
    if args.cli:
        cli = pyinstaller("cli.py", "hnmm", f"{APP_NAME} (command line)", windowed=False)
        prune(cli)
        print(f"built {cli}  ({folder_size(cli) / 1_048_576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
