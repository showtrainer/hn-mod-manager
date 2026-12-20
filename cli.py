"""Command-line interface for the Hello Neighbor mod manager.

    python cli.py locate                 find the game automatically
    python cli.py locate --path "D:\\Games\\Hello Neighbor"
    python cli.py locate --json          machine-readable output
    python cli.py scan                   list every mod and whether it's installed right
    python cli.py scan --scan "E:\\mods" --no-user-folders -v
    python cli.py diagnose               plan a fix for every problem (changes nothing)
    python cli.py fix --dry-run          show the plan and run all safety checks
    python cli.py fix                    back up, apply the plan, re-scan to check it worked
    python cli.py fix --mod OnlyOne      only fix one mod
    python cli.py undo                   undo the last fix run  (undo --list to see all runs)

Exit code: 0 if at least one valid install was found, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import sys

from core.game_locator import GameInstall, locate_installs
from core.mod_model import Location, Severity, Status
from core.backup import BACKUPS_DIR_NAME, STATUS_APPLIED, list_runs, undo
from core.describe import describe_step as _describe, shortener as _shortener
from core.fixer import Fixer, game_is_running
from core.rules import diagnose
from core.scanner import scan


def cmd_locate(args: argparse.Namespace) -> int:
    installs = locate_installs(manual_paths=args.path or ())
    valid = [i for i in installs if i.is_valid]

    if args.json:
        print(json.dumps([i.to_dict() for i in installs], indent=2))
        return 0 if valid else 1

    if not installs:
        print("No Hello Neighbor install found.")
        print('If the game is installed somewhere unusual, run:  python cli.py locate --path "<game folder>"')
        return 1

    print(f"Found {len(valid)} valid Hello Neighbor install(s)"
          + (f" and {len(installs) - len(valid)} candidate(s) with problems" if len(installs) > len(valid) else "")
          + ":\n")
    for n, inst in enumerate(installs, 1):
        _print_install(n, inst)
    return 0 if valid else 1


def _print_install(n: int, inst: GameInstall) -> None:
    if not inst.is_valid:
        status = "NOT VALID"
    elif inst.problems:
        status = "OK (with warnings)"
    else:
        status = "OK"
    rows = [
        ("Source", inst.source),
        ("Status", status),
        ("Content", inst.content_dir),
        ("Mods folder", _mods_label(inst)),
        ("Base paks", inst.paks_dir),
        ("Executable", inst.exe_path),
        ("Exe version", inst.exe_version),
        ("Steam build", inst.steam_build_id),
        ("Steam library", inst.steam_library),
    ]
    print(f"  [{n}] {inst.root}")
    for label, value in rows:
        if value is not None:
            print(f"      {label:<13}: {value}")
    for p in inst.problems:
        print(f"      ! {p}")
    for note in inst.notes:
        print(f"      - {note}")
    print()


_STATUS_ORDER = [Status.BROKEN, Status.NOT_INSTALLED, Status.WARNING, Status.OK, Status.COPY]


def _run_scan(args: argparse.Namespace):
    installs = locate_installs(manual_paths=[args.game] if args.game else ())
    valid = [i for i in installs if i.is_valid]
    if args.game:  # prefer the folder the user named
        valid.sort(key=lambda i: i.source != "Manual")
    if not valid:
        print("No valid Hello Neighbor install found. Run 'python cli.py locate' for details.")
        return None
    return scan(valid[0], extra_dirs=args.scan or (), user_dirs=[] if args.no_user_folders else None)


def cmd_scan(args: argparse.Namespace) -> int:
    result = _run_scan(args)
    if result is None:
        return 1
    game = result.game

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
        return 0

    print(f"Game: {game.root}  (engine {game.exe_version or '?'})")
    print("Scanned:")
    for loc, path in result.scanned:
        print(f"  - {loc.value:<25} {path}")
    print()

    for loc in Location:
        mods = sorted(result.by_location(loc),
                      key=lambda m: (_STATUS_ORDER.index(m.status), m.name.lower()))
        if not mods:
            continue
        print(f"== {loc.value} ({len(mods)}) ==")
        for m in mods:
            _print_mod(m, verbose=args.verbose)
        print()

    counts = {s: sum(1 for m in result.mods if m.status == s) for s in _STATUS_ORDER}
    print("Summary: " + ", ".join(f"{n} {s.value.lower()}" for s, n in counts.items() if n))
    if result.skipped and args.verbose:
        print(f"\nCould not read {len(result.skipped)} archive(s) (probably not mods):")
        for s in result.skipped:
            print(f"  ? {s}")
    elif result.skipped:
        print(f"({len(result.skipped)} archive(s) could not be read; use -v to list them)")
    return 0


def _print_mod(m, verbose: bool) -> None:
    bits = []
    if m.plugin and m.plugin.version_name:
        bits.append(f"v{m.plugin.version_name}")
    if m.plugin and m.plugin.created_by:
        bits.append(f"by {m.plugin.created_by}")
    if m.size:
        bits.append(f"{m.size / 1_048_576:.1f} MB")
    if m.workshop_id:
        bits.append(f"workshop {m.workshop_id}")
    print(f"  [{m.status.value}] {m.name}" + (f"  ({', '.join(bits)})" if bits else ""))
    print(f"      {m.path}")
    for f in m.findings:
        if f.severity == Severity.INFO and not verbose:
            continue
        mark = {"error": "!", "warning": "~", "info": "-"}[f.severity.value]
        print(f"      {mark} {f.message}")


def cmd_diagnose(args: argparse.Namespace) -> int:
    result = _run_scan(args)
    if result is None:
        return 1
    diag = diagnose(result)

    if args.json:
        print(json.dumps(diag.to_dict(), indent=2))
        return 0

    short = _shortener(result)
    affected = []
    for m in result.mods:
        if diag.for_mod(m) and m not in affected:
            affected.append(m)
    affected.sort(key=lambda m: (_STATUS_ORDER.index(m.status), m.name.lower()))
    ok = sum(1 for m in result.mods if m.status in (Status.OK, Status.COPY) and not diag.for_mod(m))

    print(f"Game: {result.game.root}")
    print(f"{len(result.mods)} mod(s) found: {ok} fine, {len(affected)} need attention.\n")
    if not affected:
        print("Nothing to fix.")
        return 0

    for m in affected:
        where = short(m.path) + (f", Workshop {m.workshop_id}" if m.workshop_id else "")
        print(f"[{m.status.value}] {m.name}  ({where})")
        for issue in diag.for_mod(m):
            tag = "optional" if issue.optional else ("automatic" if issue.automatic else "needs you")
            print(f"  {'?' if issue.optional else '!'} {issue.title}  [{tag}]")
            for step in issue.steps:
                print(f"      - {_describe(step, short)}")
            for note in issue.notes:
                print(f"      note: {note}")
        print()

    plan = diag.plan
    print("=" * 70)
    print(f"FIX PLAN: {len(plan)} step(s) for 'Fix all'. Nothing has been changed; applying it is milestone 4.")
    for n, step in enumerate(plan, 1):
        print(f"  {n:>2}. {_describe(step, short)}")
    if diag.optional_plan:
        print("\nOptional (only if you choose them):")
        for step in diag.optional_plan:
            print(f"   - {_describe(step, short)}")
    if diag.needs_user:
        print("\nNeeds you:")
        for issue in diag.needs_user:
            print(f"   - {issue.mod.name}: {issue.title}")
    return 0


def cmd_fix(args: argparse.Namespace) -> int:
    result = _run_scan(args)
    if result is None:
        return 1
    diag = diagnose(result)
    short = _shortener(result)

    issues = diag.issues
    if args.mod:
        wanted = [w.lower() for w in args.mod]
        issues = [i for i in issues if any(w in i.mod.name.lower() or w == i.mod.key for w in wanted)]
    steps = diag.steps_for(issues, include_optional=args.include_optional)
    manual = [i for i in issues if not i.automatic]

    if not steps:
        print("Nothing to fix automatically.")
        for i in manual:
            print(f"  needs you: {i.mod.name}: {i.title}")
        return 0

    print(f"Planned fix ({len(steps)} step(s)):")
    for n, step in enumerate(steps, 1):
        print(f"  {n:>2}. {_describe(step, short)}")
    if manual:
        print("\nNot included (needs you):")
        for i in manual:
            print(f"   - {i.mod.name}: {i.title}")
    optional_left = [i for i in issues if i.optional and i.automatic]
    if optional_left and not args.include_optional:
        print(f"\n{len(optional_left)} optional fix(es) not included; add --include-optional to apply them.")

    fixer = Fixer(result.game, log=(print if args.verbose else None))
    problems = fixer.preflight(steps)
    if problems:
        print("\nCan't apply the fix; nothing was changed:")
        for p in problems:
            print(f"   ! {p}")
        return 1
    print("\nPreflight checks passed.")

    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if not args.yes:
        try:
            answer = input(f"\nApply these {len(steps)} step(s)? A backup is made first. [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled; nothing was changed.")
            return 0

    chosen = {id(s) for s in steps}
    label = ", ".join(sorted({i.mod.name for i in issues if any(id(s) in chosen for s in i.steps)}))
    report = fixer.apply(steps, label=label)
    if report.problems:  # something changed between preflight and apply
        print("Can't apply; nothing was changed:")
        for p in report.problems:
            print(f"   ! {p}")
        return 1
    if report.error:
        print(f"\nA step failed: {report.error}")
        print("Everything this run had done was undone." if report.rolled_back else "")
        for w in report.rollback_warnings:
            print(f"   ~ {w}")
        return 1

    print(f"\nDone: {len(report.applied)} step(s) applied. Backup: {report.run_dir}")

    # Verify: scan again and see what's left.
    after = diagnose(scan(result.game, extra_dirs=args.scan or (),
                          user_dirs=[] if args.no_user_folders else None))
    fixed_names = {i.mod.name for i in issues if i.automatic and not (i.optional and not args.include_optional)}
    still = [i for i in after.issues if i.mod.name in fixed_names and i.automatic and not i.optional]
    if still:
        print("\nStill not fixed after re-scanning:")
        for i in still:
            print(f"   ! {i.mod.name}: {i.title}")
    else:
        print("Re-scan: every automatic fix checked out.")
    if after.needs_user:
        print("Still needs you: " + ", ".join(sorted({i.mod.name for i in after.needs_user})))
    print("To undo this run:  python cli.py undo")
    return 0 if not still else 1


def cmd_undo(args: argparse.Namespace) -> int:
    installs = locate_installs(manual_paths=[args.game] if args.game else ())
    valid = [i for i in installs if i.is_valid]
    if args.game:
        valid.sort(key=lambda i: i.source != "Manual")
    if not valid:
        print("No valid Hello Neighbor install found.")
        return 1
    game = valid[0]
    runs = list_runs(game.mods_dir.parent / BACKUPS_DIR_NAME)

    if args.list or not runs:
        if not runs:
            print("No fix runs to undo.")
            return 0
        print("Fix runs (newest first):")
        for j in runs:
            print(f"  {j.name}  [{j.status}]  {len(j.ops)} operation(s)  {j.data.get('label', '')}")
        return 0

    if args.run:
        chosen = next((j for j in runs if j.name == args.run), None)
        if chosen is None:
            print(f"No run named {args.run}. Use --list to see them.")
            return 1
    else:
        chosen = next((j for j in runs if j.status == STATUS_APPLIED), None)
        if chosen is None:
            print("Nothing to undo: no applied runs. Use --list to see them.")
            return 0
    if chosen.status != STATUS_APPLIED:
        print(f"Run {chosen.name} is '{chosen.status}', not applied; nothing to undo.")
        return 1
    newer = [j for j in runs if j.name > chosen.name and j.status == STATUS_APPLIED]
    if newer:
        print(f"Undo the newer run(s) first: {', '.join(j.name for j in newer)}")
        return 1
    if game_is_running():
        print("Hello Neighbor is running. Close the game first.")
        return 1
    if not args.yes:
        try:
            answer = input(f"Undo run {chosen.name} ({chosen.data.get('label', '')})? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 0
    warnings = undo(chosen, log=(print if args.verbose else None))
    print(f"Undid run {chosen.name}.")
    for w in warnings:
        print(f"   ~ {w}")
    return 0 if not warnings else 1


def _mods_label(inst: GameInstall) -> str | None:
    if inst.mods_dir is None:
        return None
    if not inst.mods_dir.is_dir():
        return f"{inst.mods_dir} (not created yet)"
    return f"{inst.mods_dir} ({inst.mod_folder_count} mod folder(s))"


def main(argv: list[str] | None = None) -> int:
    from core import __version__
    parser = argparse.ArgumentParser(prog="hnmm", description="Hello Neighbor mod manager")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_locate = sub.add_parser("locate", help="find Hello Neighbor installs")
    p_locate.add_argument("--path", action="append", metavar="DIR",
                          help="also check this folder (can be given more than once)")
    p_locate.add_argument("--json", action="store_true", help="print JSON instead of text")
    p_locate.set_defaults(func=cmd_locate)

    p_scan = sub.add_parser("scan", help="find every mod and check how it is installed")
    p_scan.add_argument("--game", metavar="DIR", help="game folder to use (default: first one found)")
    p_scan.add_argument("--scan", action="append", metavar="DIR",
                        help="extra folder to look for mods in (can be given more than once)")
    p_scan.add_argument("--no-user-folders", action="store_true",
                        help="don't look in Downloads, Desktop and Documents")
    p_scan.add_argument("-v", "--verbose", action="store_true", help="also show info notes")
    p_scan.add_argument("--json", action="store_true", help="print JSON instead of text")
    p_scan.set_defaults(func=cmd_scan)

    p_diag = sub.add_parser("diagnose", help="plan fixes for every problem (changes nothing)")
    p_diag.add_argument("--game", metavar="DIR", help="game folder to use (default: first one found)")
    p_diag.add_argument("--scan", action="append", metavar="DIR", help="extra folder to look for mods in")
    p_diag.add_argument("--no-user-folders", action="store_true",
                        help="don't look in Downloads, Desktop and Documents")
    p_diag.add_argument("--json", action="store_true", help="print JSON instead of text")
    p_diag.set_defaults(func=cmd_diagnose)

    p_fix = sub.add_parser("fix", help="apply the fix plan (backs up first, can be undone)")
    p_fix.add_argument("--game", metavar="DIR", help="game folder to use (default: first one found)")
    p_fix.add_argument("--scan", action="append", metavar="DIR", help="extra folder to look for mods in")
    p_fix.add_argument("--no-user-folders", action="store_true",
                       help="don't look in Downloads, Desktop and Documents")
    p_fix.add_argument("--mod", action="append", metavar="NAME",
                       help="only fix mods whose name contains this (can be given more than once)")
    p_fix.add_argument("--include-optional", action="store_true", help="also apply optional fixes")
    p_fix.add_argument("--dry-run", action="store_true", help="show the plan and run checks, change nothing")
    p_fix.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p_fix.add_argument("-v", "--verbose", action="store_true", help="print each file operation")
    p_fix.set_defaults(func=cmd_fix)

    p_undo = sub.add_parser("undo", help="undo the last fix run")
    p_undo.add_argument("run", nargs="?", help="run name from --list (default: newest applied run)")
    p_undo.add_argument("--game", metavar="DIR", help="game folder to use (default: first one found)")
    p_undo.add_argument("--list", action="store_true", help="list fix runs")
    p_undo.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p_undo.add_argument("-v", "--verbose", action="store_true", help="print each file operation")
    p_undo.set_defaults(func=cmd_undo)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
