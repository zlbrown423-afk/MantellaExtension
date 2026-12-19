"""Undo one install.py run, using the rollback.json journal in its backup folder.

    python rollback.py <backup folder>            undo that install (asks first)
    python rollback.py --latest                   undo the newest install
    python rollback.py --latest --restore-db      also put the world databases back as they were

Server files the install added are deleted, files it replaced or removed are restored, scripts are
written back in place (so the Vortex hardlink between staging and Data stays one file), VERSION.txt
and the install record go back to the previous state.

Databases are only touched with --restore-db, because the server migrates them on its next start and
you may have played since: every session since the install would be lost. The current databases are
copied to <backup>\\db-before-rollback-<time> first.

A file that changed again after the install (e.g. a Vortex redeploy or a hand edit) is skipped and
reported; --force restores it anyway. Refuses to run while Skyrim VR or the Mantella server runs.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lwinstall as L  # noqa: E402


def _prune_empty(folder: Path, stop: Path) -> None:
    """Remove folders the install created that are now empty (or hold only __pycache__)."""
    import shutil
    while folder != stop and stop in folder.parents:
        cache = folder / "__pycache__"
        if cache.is_dir() and all(f.suffix == ".pyc" for f in cache.iterdir()):
            shutil.rmtree(cache, ignore_errors=True)
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def latest_backup(root: Path) -> Path | None:
    found = sorted(p for p in root.glob("backup-*-lwinstall") if (p / L.JOURNAL_NAME).is_file())
    return found[-1] if found else None


def rollback(backup: Path, cfg: dict, log: L.Log, restore_db: bool = False, force: bool = False,
             processes=None, port_check=L.port_open) -> int:
    jpath = backup / L.JOURNAL_NAME
    if not jpath.is_file():
        log(f"No {L.JOURNAL_NAME} in {backup}")
        return 2
    found = L.blockers(cfg, processes, port_check)
    if found:
        for f in found:
            log(f"  {f}")
        log("STOPPED: close Skyrim VR and the Mantella server first. Nothing changed.")
        return 2
    j = json.loads(jpath.read_text(encoding="utf-8"))
    meta = j["meta"]
    if j.get("status") == "rolled-back" and not force:
        log("This install was already rolled back (use --force to run it again).")
        return 2
    server = Path(meta["server_dir"])
    skipped, done = [], 0

    log.head(f"Rolling back {backup.name} ({meta.get('me') or ''} {meta.get('spell') or ''})".strip())
    for e in reversed(j["server"]):
        p = server / Path(e["rel"])
        if e["new_hash"] is not None and p.is_file() and L.sha_file(p) != e["new_hash"] and not force:
            skipped.append(f"{e['rel']} (changed after the install)")
            continue
        if e["existed"]:
            src = Path(e["backup"])
            if not src.is_file():
                skipped.append(f"{e['rel']} (backup copy missing: {src})")
                continue
            L.copy_verified(src, p)
        elif p.is_file():
            p.unlink()
            _prune_empty(p.parent, server)
        done += 1
    log(f"  server: {done} file(s) restored")

    n = 0
    for e in reversed(j["scripts"]):
        p = Path(e["target"])
        if p.is_file() and L.sha_file(p) != e["new_hash"] and not force:
            skipped.append(f"{p} (changed after the install)")
            continue
        if e["backup"]:
            src = Path(e["backup"])
            if not src.is_file():
                skipped.append(f"{p} (backup copy missing)")
                continue
            cur = L.sha_file(p) if p.is_file() else None
            if cur == L.sha_file(src):
                n += 1
                continue  # already back (e.g. restored through its hardlink twin)
            L.write_in_place(src, p)
        elif p.is_file():
            p.unlink()
        n += 1
    log(f"  scripts: {n} file(s) restored")

    for e in j["files"]:
        if e.get("restore"):
            L.copy_verified(Path(e["backup"]), Path(e["path"]))
            log(f"  restored {e['path']}")
    state = Path(meta["state_dir"])
    for name, prev in j.get("manifests", {}).items():
        target = state / name
        if prev:
            L.copy_verified(Path(prev), target)
        elif target.is_file():
            target.unlink()
    log("  install record put back to the previous install")

    if restore_db:
        keep = backup / f"db-before-rollback-{L.stamp()}"
        for e in j["dbs"]:
            live, copy = Path(e["live"]), Path(e["copy"])
            if not copy.is_file():
                skipped.append(f"{live.name} (backup copy missing)")
                continue
            if live.is_file():
                L.sqlite_copy(live, keep / live.name)
                L.restore_db(copy, live)
            else:
                L.copy_verified(copy, live)
            log(f"  database {live.name}: back to v{e['version']} (integrity {L.integrity(live)}); "
                f"the pre-rollback copy is in {keep}")
    elif j["dbs"]:
        log("  databases left as they are (add --restore-db to put them back; play since the install is lost)")

    j["status"] = "rolled-back" if not skipped else "partly-rolled-back"
    jpath.write_text(json.dumps(j, indent=1), encoding="utf-8")
    for s in skipped:
        log(f"  SKIPPED {s}")
    log("Rollback finished." + (f" {len(skipped)} item(s) skipped, see above (--force restores them)."
                                if skipped else ""))
    log.save(backup / f"rollback-{L.stamp()}.log")
    return 0 if not skipped else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Undo an install.py run.")
    ap.add_argument("backup", nargs="?", help="backup-<time>-lwinstall folder")
    ap.add_argument("--latest", action="store_true", help="the newest install")
    ap.add_argument("--restore-db", action="store_true", help="also restore the world databases")
    ap.add_argument("--force", action="store_true", help="restore files changed after the install too")
    ap.add_argument("--yes", action="store_true", help="do not ask first")
    ap.add_argument("--config")
    a = ap.parse_args(argv)
    cfg = L.load_config(a.config)
    log = L.Log()
    if a.latest:
        b = latest_backup(Path(cfg["backup_root"]))
        if b is None:
            log("No install backups found.")
            return 2
    elif a.backup:
        b = Path(a.backup)
    else:
        ap.print_help()
        return 2
    log(f"Backup: {b}")
    if not a.yes:
        q = "Roll back this install" + (" AND restore the databases" if a.restore_db else "") + "?"
        if not sys.stdin.isatty() or input(f"{q} Type YES to continue: ").strip() != "YES":
            log("Not confirmed; nothing changed.")
            return 2
    return rollback(b, cfg, log, restore_db=a.restore_db, force=a.force)


if __name__ == "__main__":
    sys.exit(main())
