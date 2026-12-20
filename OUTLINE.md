# Hello Neighbor Mod Manager: Outline

A Windows desktop tool that finds Hello Neighbor mods wherever they ended up (Downloads, Steam Workshop folder, wrong game subfolder, still zipped), checks whether each one is installed correctly, and fixes the ones that aren't.

> **Status:** outline only. No code yet.
> **Reference videos:** "How to properly download Steam mods | Hello Neighbor" (1vm1zKcOBJE) and "How To Download HELLO NEIGHBOR MODS [2025 EDITION]" (BWOgiF2zNp4). Only their titles could be read automatically. The install steps they show still need to be checked by watching them (see Open Questions).

---

## 1. Goals

1. **Find the game**: locate the Hello Neighbor install without the user typing a path.
2. **Find mods**: scan the places mods usually end up, including places they *shouldn't* be.
3. **Diagnose**: decide for each mod whether it is installed correctly, and if not, why.
4. **Fix**: move, extract, rename or re-link files so the game loads the mod.
5. **Be safe**: back up before changing anything, and make every change undoable.

**Non-goals (for now):** making mods, hosting a mod website, supporting games other than Hello Neighbor (2017), multiplayer/online features.

---

## 2. How Hello Neighbor mods are installed (to verify against the videos)

These are working assumptions. Section 10 lists what to confirm.

| Source | What you get | Where it should end up |
|---|---|---|
| **Steam Workshop** (Mod Kit mods) | Subscribed item downloaded by Steam to `steamapps/workshop/content/521890/<workshop_id>/` | Must be **copied** into `HelloNeighbor/Mods/<PluginName>/`. The game does not load from the Workshop folder (confirmed) |
| **Manual download** (ModDB, GameJolt, Discord, etc.) | `.zip` / `.rar` / `.7z` containing a mod folder | `<Game>/HelloNeighbor/Mods/<Name>/` (see the confirmed layout below) |
| **Full game replacement / standalone mod** | A whole game folder or `.exe` | Its own folder, launched separately. Detect it and leave it alone |

Steam App ID for Hello Neighbor: **521890** (confirmed, a Steam manifest with that ID exists on the dev PC).

### Confirmed layout (Steam release, build 4340169, engine 4.20.2)
Checked against a real install on 2026-12-19:
```
<Game>/HelloNeighbor.exe
<Game>/HelloNeighbor/Binaries/Win64/HelloNeighbor-Win64-Shipping.exe
<Game>/HelloNeighbor/Content/...        base game as loose .uasset files (there is NO base Content/Paks)
<Game>/HelloNeighbor/Mods/<Name>/<Name>.uplugin
<Game>/HelloNeighbor/Mods/<Name>/Content/Paks/WindowsNoEditor/<Name>.pak
<Game>/Engine/Binaries/ThirdParty/CEF3/**/*.pak   built-in browser files, NOT mods (scanner must skip)
```
- Each mod is an Unreal **plugin**: a `.uplugin` JSON file plus one `.pak`. The `.pak` name can differ from the folder name (e.g. folder `The Neighbor's Chasing Forever! V 0.2.0`, pak `NeighborChasingForever_V2.pak`).
- `.uplugin` has `FriendlyName`, `VersionName`, `CreatedBy` and `EngineVersion` (e.g. `4.20.0`). Use these for display names and the version check.
- A real broken case on the dev PC: `Mods/GM/` has `GM.uplugin` but no `.pak`. That's a good first test for milestone 2.

### Common mistakes the tool should catch
- The archive was never extracted (`.zip` sitting in `Mods` or Downloads).
- The mod folder is nested one level too deep (`Mods/MyMod/MyMod/MyMod.uplugin`).
- The `.pak` was put in the wrong place (loose in `Mods`, game root, `Content`, Desktop) or is missing `Content/Paks/WindowsNoEditor/`.
- The `.uplugin` or the `.pak` is missing (like `Mods/GM`), or there are duplicate copies of the same mod.
- The Workshop item was downloaded but never copied into `Mods` (confirmed real case: `OnlyOne_Room`).
- The Workshop item is subscribed but not downloaded, or only partly downloaded.
- The mod was made for a different game version (Alpha builds vs. full release).
- Two mods conflict (they replace the same asset or have the same `.pak` name).
- A file name the engine skips (wrong extension, e.g. `.pak.txt` or `.pak (1)`).

---

## 3. Architecture

```
hn_mod_manager/
├── core/
│   ├── game_locator.py      # find the game install(s)
│   ├── scanner.py           # find candidate mod files/folders
│   ├── mod_model.py         # Mod, ModFile, Issue, Fix data classes
│   ├── inspector.py         # look inside archives and .pak files
│   ├── rules/               # one file per "is this installed right?" check
│   │   ├── not_extracted.py
│   │   ├── wrong_folder.py
│   │   ├── nested_folder.py
│   │   ├── missing_companion.py
│   │   ├── duplicate.py
│   │   ├── conflict.py
│   │   ├── bad_filename.py
│   │   ├── workshop.py
│   │   └── compat.py
│   ├── fixer.py             # turns Issues into planned Fix actions and applies them
│   ├── backup.py            # snapshot + undo journal
│   ├── manager.py           # app layer for the window: settings, plans, enable/disable, install, undo
│   └── describe.py          # plain-English step/path text shared by CLI and window
├── ui/
│   ├── main_window.py       # mod list, status icons, "Fix all" button, details panel
│   ├── dialogs.py           # confirm a plan, undo a run, settings (game path, scan folders)
│   └── dnd.py               # drag files from Explorer onto the window (Windows, ctypes)
├── gui.py                   # start the window:  pythonw gui.py
├── cli.py                   # same features without the GUI (for testing/scripting)
├── data/
│   └── known_mods.json      # optional: names, hashes, expected files for popular mods
└── tests/
    └── fixtures/            # fake game folders with broken installs
```

**Stack (as built):** Python 3.11+, standard library only. The GUI is tkinter/ttk (ships with Python, keeps the .exe small); drag and drop uses the Windows API through ctypes. 7-Zip, if installed, reads .rar/.7z. Originally suggested: PySide6 for the GUI, `py7zr` / `rarfile` / `zipfile` for archives, PyInstaller to ship a single `.exe`. (C#/.NET WPF would work as well if you'd rather go that way.)

---

## 4. Step 1: Find the game (`game_locator`)

1. Read the Steam install path from the registry (`HKCU\Software\Valve\Steam` → `SteamPath`).
2. Parse `steamapps/libraryfolders.vdf` to get every Steam library.
3. In each library, look for `steamapps/appmanifest_521890.acf` → `installdir`.
4. Fallbacks: common non-Steam paths (Epic, GOG, `Program Files`), then ask the user to browse.
5. **Validate**: the folder has `HelloNeighbor/Content/Paks/` and the game `.exe`.
6. Find the game version (from the exe's file version or the build id in the `.acf`) so mods can be checked against it.
7. Support several installs (for example, the full game plus an old Alpha) and let the user pick.

---

## 5. Step 2: Find mods (`scanner`)

**Places to scan:**
- `<Game>/HelloNeighbor/Content/Paks/` and all its subfolders (the correct location)
- The rest of the game folder (wrong-location installs)
- `steamapps/workshop/content/521890/*` (Workshop)
- `%USERPROFILE%/Downloads`, Desktop, Documents (limited to recent files and mod-like names)
- Any extra folders the user adds in settings

**What counts as a candidate:**
- `.pak` files that aren't part of the base game. Keep a list of the stock pak names and hashes so they aren't treated as mods.
- Archives (`.zip/.rar/.7z`) whose contents include a `.pak`. Peek inside without extracting.
- Workshop item folders.

Each candidate becomes a `Mod` with: name, source, current files, size, hash, detected game-version hint, and status.

---

## 6. Step 3: Diagnose (`inspector` + `rules`)

Every rule gets a `Mod` plus the game info and returns zero or more `Issue`s:

```
Issue(code="NESTED_FOLDER", severity="error",
      message="MyMod.pak is 2 folders too deep",
      suggested_fix=Fix(action="move", src=..., dst=...))
```

**Statuses shown to the user:**
- ✅ Installed correctly
- ⚠️ Installed with warnings (possible conflict, version mismatch)
- ❌ Not installed / broken, can be fixed automatically
- ❓ Needs the user (ambiguous archive, two mods claiming the same name)
- 🚫 Disabled by the user

**Optional deeper checks:**
- Read the `.pak` index (UE4 pak format) to list the assets it replaces, so conflicts can be found.
- Match file hashes against `known_mods.json` to give friendly names and the expected file list.

---

## 7. Step 4: Fix (`fixer`)

1. Collect every `suggested_fix` into a **fix plan**.
2. Show the plan ("3 mods will be moved, 1 archive extracted, 1 duplicate removed").
3. On confirm: create a backup snapshot, then run actions in order.
4. Re-scan and confirm that each issue is gone.

**Fix actions:**
| Action | Used for |
|---|---|
| `extract` | Archive not unpacked: extract to a temp folder, then `move` the right files |
| `move` | Wrong folder / nested folder |
| `rename` | Bad extension, `(1)` suffixes, name clashes |
| `dedupe` | Same hash in two places: keep the one in the right place, back up the other |
| `disable` | Conflicts/broken mods: move to `HelloNeighbor/Mods_Disabled/` (outside Mods) instead of deleting |
| `steam_validate` | Broken Workshop download: open `steam://validate/521890` and/or tell the user to re-subscribe |
| `manual` | Anything ambiguous: explain what to do, don't guess |

**Rules for fixing:**
- Never delete; move to the backup folder instead.
- Never touch base-game `.pak` files.
- Extract archives in a sandbox temp folder first and check for path traversal (`../`) before moving anything.
- Never run executables found in mods.

---

## 8. Backup and undo (`backup`)

- Backup folder: `<Game>/HelloNeighbor/Mods_Backups/<timestamp>/` (same drive as the mods, outside Mods)
- A journal file (JSON) records every action: `{action, src, dst, hash}`.
- "Undo last fix" plays the journal backwards.
- "Restore clean game" disables every non-stock `.pak` (it doesn't delete them).

---

## 9. User interface

**Main window**
- Header: detected game path + version, "Change" button
- Mod list: name · source (Workshop / Manual / Found in Downloads) · status icon · issue summary
- Buttons: **Scan**, **Fix all**, **Fix selected**, **Enable/Disable**, **Open folder**, **Undo**
- Details panel: files, issues, what the fix will do

**Extras (later)**
- ~~Drag and drop an archive onto the window to install it~~ (done in M5)
- Watch Downloads and offer to install new mods automatically
- Mod profiles (sets of enabled mods)
- Launch game button

---

## 10. Open questions / to verify

- [ ] Watch both reference videos and write down the exact install steps and folders they use.
- [x] Confirm the correct folder for manual mods: `HelloNeighbor/Mods/<Name>/` (plugin layout, see section 2).
- [x] Confirm how the game loads Workshop mods: **only from `HelloNeighbor/Mods/`.** Workshop items (`steamapps/workshop/content/521890/<id>/`) have the same layout as `Mods/<Name>/` but are not loaded from there. On the dev PC, `OnlyOne_Room` (3608338585) is a valid mod (same `.uplugin` format, engine 4.20.0, clean v5 pak) and is missing from the in-game Mods menu because it was never copied into `Mods`. Fix = copy the whole Workshop item folder to `Mods/<PluginName>/`.
- [x] Confirm App ID 521890 and the folder name under `steamapps/common/` (`Hello Neighbor`).
- [x] Do any mods need `.sig` files? None of the 5 working mods on the dev PC have one.
- [ ] Which game versions/builds should be supported (full release only, or Alphas too)?
- [x] Build the list of stock `.pak` names: not needed, the Steam release has no base `.pak` (only CEF browser paks under `Engine/`).
- [x] Python + PySide6, or C#/.NET? Python + tkinter (no extra installs, smaller .exe).

---

## 11. Build order (milestones)

1. **M1 Locate:** `game_locator` + CLI command that prints the game path and version. **Done** (`python cli.py locate`).
2. **M2 Scan:** `scanner` + CLI listing of every mod found and where it is. **Done** (`python cli.py scan`). Also reads `.pak` file lists (`core/pak.py`) to tell which plugin a pak belongs to and which base-game files it replaces.
3. **M3 Diagnose:** rules that turn scanner findings into fix plans. **Done** (`python cli.py diagnose`, changes nothing on disk).
   - `core/fix_model.py`: `Issue` (title, automatic / optional / needs-you) holding ordered `Step`s. Steps run in 3 phases: place (copy/move/extract into Mods), repair (fix inside the mod folder), cleanup (remove leftovers, disable duplicates).
   - `core/rules/`: `not_extracted`, `wrong_folder` (Workshop/Downloads/elsewhere -> Mods), `nested_folder`, `missing_companion` (missing .pak/.uplugin: copy from another copy of the mod, usually the Workshop one, or generate a .uplugin), `pak_problems`, `duplicate` (also updates a Mods copy that is older than its Workshop download), `compat`.
   - When two copies want the same `Mods\<Name>`, priority is Mods > Workshop > game folder > outside. A destination that already exists makes the issue "needs you".
   - Notes for M4: a `MOVE_FOLDER` whose src is inside dst (detail "flatten", e.g. `Mods\Foxy\Foxy` -> `Mods\Foxy`) must go through a temp folder. `replace=True` means back up dst first. `REMOVE` = move to backup, `DISABLE` = move to `HelloNeighbor\Mods_Disabled` (outside Mods, because Unreal searches plugin folders recursively).
4. **M4 Fix + backup:** `fixer` and `backup` with a dry-run mode; undo works. **Done** (`python cli.py fix`, `fix --dry-run`, `fix --mod NAME`, `undo`, `undo --list`).
   - Preflight checks every step against a simulated file system before anything is touched (all or nothing). It refuses while the game is running, never writes outside `Mods`/`Mods_Disabled`, never moves files from outside the game folder (Downloads and Workshop are only copied from), and rejects archives with paths that escape the target folder or that would unpack to more than 8 GB.
   - Each run gets `HelloNeighbor/Mods_Backups/<timestamp>/` with `journal.json` (saved after every file operation, so even a crash can be undone) and `files/` (anything replaced or removed). The backups sit next to Mods, not in AppData, so a backup is a same-drive rename.
   - If any step fails, the whole run is rolled back automatically. A half-finished copy is cleaned up too.
   - After applying, it re-scans and reports anything that still isn't fixed.
5. **M5 GUI:** main window on top of the same core. **Done** (`python gui.py`, or `pythonw gui.py` for no console).
   - Header: game path, version, Steam build; Settings (game folder, Downloads/Desktop/Documents on or off, extra folders; saved in `%APPDATA%\HNModManager\settings.json`).
   - Mod list with status (Broken / Not installed / Warning / Installed / Disabled / Spare copy), where it is, version, size and the main problem. Workshop downloads of mods already in Mods count as spare copies and are hidden unless "Show spare copies" is ticked.
   - Buttons: Scan (F5), Fix all, Fix selected, Enable/Disable, Install mod file..., Open folder, Undo...; right-click menu on rows. Details panel shows what's wrong and exactly what a fix will do.
   - Every change goes through a confirm dialog that lists the steps, shows what needs you, offers optional fixes and runs the preflight first (Apply is greyed out if preflight fails, e.g. the game is running).
   - Drag a .zip/.rar/.7z/.pak/.uplugin or a mod folder onto the window to install it (copied or extracted into Mods; the original is left alone). It says so if the mod is already installed or disabled.
   - Disable moves a mod to `HelloNeighbor\Mods_Disabled`; Enable moves it back. The scanner now reads `Mods_Disabled` as "turned off on purpose", so Fix never reinstalls a disabled mod (not even from its Workshop copy), and it no longer scans `Mods_Backups`.
   - Undo dialog lists every run (fix, install, enable, disable) and only allows the newest applied one.
   - Scan and apply run on a worker thread, so the window never freezes.
   - Fixed while testing: 7-Zip waited 60 s for a password on each password-protected archive (the occasional 2-minute scan in M2). Now it is given a dummy password and no input, so it fails at once.
6. **M6 More rules:** duplicates, conflicts (pak index reading), Workshop validation, version checks. **Done.**
   - **Clashes** (`conflict.py`): two enabled mods that pack the same file with *different contents*. Files are compared by the SHA-1 each pak index stores, because Mod Kit mods carry many identical copies of stock files (dev PC: 64 shared files, 61 byte-identical). Editor-only files (`Engine/Content/Tutorial/...`) are ignored. Gameplay files (maps, blueprints, AI) differing = warning plus a "needs you" issue ("pick one, disable the other"); only textures, meshes or sounds differing = a note ("usually harmless"). Never disables anything by itself. Dev PC result: Hello Puzzles and Custom Story Remastered differ in 3 cosmetic files (a note only).
   - **Pak too new** (`compat.py`): a pak version newer than the game's engine can read (4.20 reads up to v5) = broken, "can't be loaded by this version of the game", optional Disable. Such mods are never copied into Mods from Downloads or the Workshop.
   - **Bad file names** (`bad_filename.py`): `Foo.pak.txt`, `Foo.pak (1)` and similar are renamed to `Foo.pak` in its proper folder (Workshop items are copied first and the copy is renamed). `Foo.uplugin.txt` is renamed instead of generating a new .uplugin, which keeps the author's details. `.crdownload`/`.part` files = unfinished download, needs you. A misnamed spare copy next to a good pak is only a note.
   - **Workshop downloads** (`workshop.py`): reads Steam's `steamapps/workshop/appworkshop_521890.acf`. Subscribed but no folder = "not downloaded"; folder smaller than Steam's recorded size = "incomplete" (dev PC: all 6 items match to the byte); newer manifest waiting = "update waiting in Steam". Incomplete downloads are never copied into Mods and never used to "update" an installed copy.
   - The window shows notes (info findings) in the details panel, and minor clashes in the Problem column.
   - Fixed while testing: the window tests could crash the test run (Tcl "deleted by the wrong thread") because Python's garbage collector freed a closed test window on the next test's worker thread. Worker threads now never hold Tk objects, and the tests free each window on the main thread.
7. **M7 Package:** a PyInstaller `.exe`, an icon and a README. **Done** (`python build.py`).
   - `dist\HNModManager.exe` (the window, ~10 MB) and `dist\hnmm.exe` (command line, ~7 MB), one file each, with Windows version info.
   - The icon (a house with a check mark) is drawn by `scripts/make_icon.py`, standard library only, so no outside artwork.
   - `README.md` for users; `.github/workflows/tests.yml` runs the tests on Windows and builds the .exe files on every push.
