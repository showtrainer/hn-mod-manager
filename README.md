<img src="assets/icon.png" width="64" align="right" alt="">

# Hello Neighbor Mod Manager

A Windows tool that finds Hello Neighbor (2017) mods wherever they ended up, checks whether each one is installed correctly, and fixes the ones that aren't.

The game only loads mods from `HelloNeighbor\Mods\<Mod>\`, laid out as:

```
Mods\<Mod>\<Plugin>.uplugin
Mods\<Mod>\Content\Paks\WindowsNoEditor\<Plugin>.pak
```

Mods often end up somewhere else: still zipped in Downloads, downloaded by the Steam Workshop but never copied into `Mods`, one folder too deep, missing their `.uplugin`, or saved as `Mod.pak.txt`. This tool finds and fixes those.

> Unofficial fan-made tool. Not affiliated with or endorsed by tinyBuild or Dynamic Pixels. Hello Neighbor is their trademark.

## Download

1. Get `HNModManager-<version>-win64.zip` from the [latest release](../../releases/latest).
2. Right-click it and choose **Extract All**.
3. Open **HNModManager.exe** in the extracted folder. You don't need to install anything. Keep the `_internal` folder next to it.

- Windows may show "Windows protected your PC" because the program isn't code-signed. Click **More info**, then **Run anyway**.
- The program makes no internet connections. It only reads and writes files on your PC.
- To remove it, delete its folder. Your mods aren't inside it.
- [7-Zip](https://www.7-zip.org/) is optional. Install it so `.rar` and `.7z` mods can be checked and extracted (`.zip` works without it).

### Checking the download

Every release is built by GitHub Actions from the source code in this repository, not on anyone's PC. Each release's notes give the zip's SHA-256 checksum and a link to the build log. The build also has a signed [attestation](../../attestations) recording which commit it was built from. To check it with the [GitHub CLI](https://cli.github.com/):

```
gh attestation verify HNModManager-1.0.1-win64.zip -R showtrainer/hn-mod-manager
```

## Using it

1. Open `HNModManager.exe`. It finds the game through Steam (or Epic, or common install folders). If it can't, choose the folder in **Settings**.
2. It lists every mod it found, in the game's Mods folder, the Steam Workshop folder, the rest of the game folder, and Downloads, Desktop and Documents.
3. Click **Fix all**. Before anything changes, it shows exactly what it will do.

| Button | What it does |
|---|---|
| **Scan** (F5) | Look for mods again |
| **Fix all** / **Fix selected** | Apply the automatic fixes (you see the steps first) |
| **Enable / Disable** | Turn a mod off without deleting it (moves it to `HelloNeighbor\Mods_Disabled`) |
| **Install mod file...** | Install a downloaded `.zip`, `.rar`, `.7z`, `.pak` or `.uplugin`. You can also drag files or folders onto the window |
| **Undo...** | Put back everything a fix, install, enable or disable changed |

Click a mod to see what's wrong with it and what a fix would do. Workshop downloads of mods you already have in `Mods` are hidden unless you tick **Show spare copies**.

### It's careful with your files

- It never deletes anything. Replaced or removed files go to `HelloNeighbor\Mods_Backups\<date>\`.
- Every change is recorded as it happens, so any run can be undone, even after a crash. If a step fails, the whole run is put back automatically.
- It only writes inside `HelloNeighbor\Mods` and `Mods_Disabled`. Mods in Downloads and the Workshop folder are copied, never moved.
- It refuses to change anything while the game is running, and it checks archives for unsafe paths and oversized contents before extracting them.

## What it checks

- **Not installed:** a mod in Downloads, on the Desktop or elsewhere in the game folder, a Workshop download that was never copied into `Mods`, or an archive that was never extracted
- **Wrong layout:** a folder nested too deep, a `.pak` outside `Content\Paks\WindowsNoEditor`, loose files directly in `Mods`, or several mods in one folder
- **Missing pieces:** a missing `.pak` (copied from another copy of the mod if there is one) or `.uplugin` (copied, or rebuilt)
- **Broken files:** a damaged or truncated `.pak`, a `.uplugin` that can't be read, or a `.pak` built for a different plugin name
- **Bad file names:** `Mod.pak.txt`, `Mod.pak (1)` and `Mod.uplugin.txt` are renamed; unfinished downloads (`.crdownload`, `.part`) are flagged
- **Duplicates:** the same mod installed twice, or an installed copy older than the Workshop download
- **Clashes:** two mods that change the same game files differently (files are compared by the checksums stored in each `.pak`, so identical copies of stock files don't count)
- **Version problems:** a mod made for a different engine version, or a `.pak` too new for the game to load
- **Steam Workshop:** a subscribed mod that was never downloaded, an incomplete download, or an update waiting in Steam

Anything it can't fix safely by itself is listed as **needs you**, with instructions.

## Command line

`python cli.py` has the same features (see [Running from source](#running-from-source)):

```
python cli.py locate         find the game
python cli.py scan [-v]      list every mod and how it's installed
python cli.py diagnose       show the fix plan (changes nothing)
python cli.py fix --dry-run  show the plan and run the safety checks
python cli.py fix [--mod NAME] [--include-optional] [-y]
python cli.py undo [--list] [RUN]
```

The releases only include the window version. You can build the command-line version yourself with `python build.py --cli`.

Use `--game "D:\Games\Hello Neighbor"` to pick an install, `--scan DIR` to search another folder, and `--no-user-folders` to skip Downloads, Desktop and Documents.

## Running from source

Python 3.11 or newer, standard library only:

```
python gui.py                                    # the window (pythonw gui.py: no console)
python cli.py scan                               # the command line
python -m unittest discover -s tests -t .        # the tests
```

Build the download:

```
pip install -r requirements-dev.txt
python build.py           # dist\HNModManager\ and dist\HNModManager-<version>-win64.zip
python build.py --cli     # also dist\hnmm\, the command-line version
```

To publish a release, add `docs/release-notes/v<version>.md`, set `__version__` in `core/__init__.py`, and push a `v<version>` tag. The release workflow builds PyInstaller's starter program from source, then builds, attests and publishes the zip.

## How it's put together

| Folder | Contents |
|---|---|
| `core/game_locator.py` | Finds installs (Steam registry and library folders, Epic, common paths) |
| `core/scanner.py`, `core/pak.py` | Finds mods and reads `.pak` file indexes without extracting them |
| `core/rules/` | One file per kind of problem; each turns findings into a fix plan |
| `core/fixer.py`, `core/backup.py` | Checks a plan against a simulated file system, applies it, and records every step for undo |
| `core/manager.py` | The layer the window uses: settings, plans, enable/disable, install, undo |
| `ui/` | The tkinter window, its dialogs, and drag and drop |

`OUTLINE.md` has the design notes and the milestone history.

## License

[MIT](LICENSE). Free to use, change and share. Keep the copyright notice.
