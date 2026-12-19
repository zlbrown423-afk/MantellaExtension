"""One-step Living World install on the play PC: MantellaExtension server + Mantella-Spell scripts.

    python install.py --me <MantellaExtension zip or folder> --spell <Mantella-Spell zip or folder> [--plan]

Run it with the server's venv python, from the NEW download (so the newest installer is used).
Steps, in order (any failure stops the run; nothing is changed before step 6):

 1. refuse if Skyrim VR, Mantella.exe or the Mantella server is running
 2. compare the new server tree with the installed one (against the record of the last install), so
    files changed on this PC are never overwritten silently
 3. compare the new Papyrus sources with the installed ones the same way
 4. migration dry run: every world database is copied (SQLite backup API) and the copy migrated with the
    new code; integrity, schema version and row counts checked
 5. compile the changed Papyrus scripts into a work folder (0 errors required)
    --plan stops here: it reports and changes nothing outside the work folder
 6. back up: server tree, every world database, plugins.txt, loadorder.txt, launcher, Mantella
    config.ini, VERSION.txt, and the staging + Data copies of every script that will change
 7. copy the server files and scripts (Data hardlinks kept), journalled for rollback.py
 8. verify: hashes, import check, Living World tests; write the install record and a VERSION.txt line

Exit codes: 0 done (or plan clean), 2 blocked (conflicts, running game, dry run or compile failed),
3 installed but verification failed (run rollback.py).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lwinstall as L  # noqa: E402

COPY_ACTIONS = (L.ADD, L.UPDATE)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="One-step Living World install (see README.md).")
    ap.add_argument("--me", help="MantellaExtension zip (GitHub 'Download ZIP') or extracted folder")
    ap.add_argument("--spell", help="Mantella-Spell zip or extracted folder")
    ap.add_argument("--baseline-me", help="zip/folder of the MantellaExtension version currently installed "
                                          "(only needed when there is no install record yet)")
    ap.add_argument("--baseline-spell", help="zip/folder of the Mantella-Spell version currently installed")
    ap.add_argument("--plan", action="store_true", help="report only: compare, dry-run migrations, "
                                                        "test-compile; change nothing")
    ap.add_argument("--yes", action="store_true", help="do not ask before installing")
    ap.add_argument("--skip-conflicts", action="store_true",
                    help="install everything else and leave files changed on this PC as they are")
    ap.add_argument("--overwrite-conflicts", action="store_true",
                    help="replace files changed on this PC too (the PC versions stay in the backup)")
    ap.add_argument("--accept-unknown", action="store_true",
                    help="with no install record, take the new version of every file that differs")
    ap.add_argument("--compile-all", action="store_true", help="recompile every Papyrus script")
    ap.add_argument("--no-compile", action="store_true", help="server only: skip Papyrus scripts")
    ap.add_argument("--skip-tests", action="store_true", help="skip the Living World test run")
    ap.add_argument("--config", help="JSON file with path overrides (see config.default.json)")
    ap.add_argument("--note", default="", help="text for the VERSION.txt line")
    ap.add_argument("--auto", action="store_true",
                    help="use the MantellaExtension folder this script is in as --me, and the newest "
                         "Mantella-Spell*.zip in Downloads or <forks_dir>\\incoming as --spell")
    return ap.parse_args(argv)


def _download_dirs(cfg: dict) -> list[Path]:
    return [Path(L.expand("%USERPROFILE%")) / "Downloads", Path(L.expand("%OneDrive%")) / "Downloads",
            Path(cfg["forks_dir"]) / "incoming", Path.home() / "Downloads"]


def newest_download(cfg: dict, pattern: str) -> Path | None:
    found = []
    for d in _download_dirs(cfg):
        if "%" in str(d) or not d.is_dir():
            continue
        found += [p for p in d.glob(pattern) if p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def find_newest_spell(cfg: dict) -> str | None:
    p = newest_download(cfg, "Mantella-Spell*.zip")
    return str(p) if p else None


def commit_of_matching_zip(cfg: dict, root: Path) -> str | None:
    """The extracted folder has lost the commit id; the downloaded zip still has it as its comment.
    Use it only when the zip holds the same integration.py as this folder."""
    z = newest_download(cfg, "MantellaExtension*.zip")
    mine = root / "livingworld" / "integration.py"
    if z is None or not mine.is_file():
        return None
    import zipfile
    try:
        with zipfile.ZipFile(z) as zf:
            comment = zf.comment.decode("ascii", "ignore").strip()
            names = [n for n in zf.namelist() if n.endswith("/livingworld/integration.py") and n.count("/") == 2]
            if not L.SHA40.fullmatch(comment) or not names:
                return None
            return comment if zf.read(names[0]) == mine.read_bytes() else None
    except (OSError, zipfile.BadZipFile):
        return None


def apply_auto(args, cfg: dict, log: L.Log) -> None:
    if not args.me:
        root = Path(__file__).resolve().parents[2]
        if (root / "livingworld").is_dir():
            args.me = str(root)
            args.me_commit = commit_of_matching_zip(cfg, root)
    if not args.spell and not args.no_compile:
        args.spell = find_newest_spell(cfg)
        if args.spell:
            log(f"Using the newest Mantella-Spell download: {args.spell}")
        else:
            log("No Mantella-Spell*.zip found in Downloads or incoming: installing the server only.")


class Runner:
    def __init__(self, args, cfg: dict, log: L.Log, processes=None, port_check=L.port_open,
                 confirm=None) -> None:
        self.args, self.cfg, self.log = args, cfg, log
        self.processes, self.port_check = processes, port_check
        self.confirm = confirm or self._ask
        self.stamp = L.stamp()
        base, n = self.stamp, 1
        while (Path(cfg["backup_root"]) / f"backup-{self.stamp}-lwinstall").exists() or \
                (Path(cfg["work_dir"]) / self.stamp).exists():
            n += 1
            self.stamp = f"{base}-{n}"
        self.work = Path(cfg["work_dir"]) / self.stamp
        self.state = Path(cfg["state_dir"])
        self.server = Path(cfg["server_dir"])
        self.staging = Path(cfg["staging_scripts"])
        self.data = Path(cfg["data_dir"])
        self.me = self.spell = None
        self.server_plan = self.spell_plan = None
        self.new_server: dict[str, str] = {}
        self.base_server: dict[str, str] | None = None
        self.base_spell: dict[str, str] | None = None
        self.compiled: dict[str, Path] = {}
        self.dryrun: list[dict] = []
        self.blocked: list[str] = []

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _ask(question: str) -> bool:
        if not sys.stdin or not sys.stdin.isatty():
            return False
        return input(f"{question} Type YES to continue: ").strip() == "YES"

    def fail(self, msg: str) -> int:
        self.log("")
        self.log(f"STOPPED: {msg}")
        self.log("Nothing on the PC was changed." if not getattr(self, "journal", None) else
                 f"Changes so far are journalled; undo with: rollback.py \"{self.backup}\"")
        self.save_log("stopped")
        return 2

    def block(self, msg: str) -> int:
        """A stop that --plan reports and then carries on past, so one plan run shows every problem."""
        if not self.args.plan:
            return self.fail(msg)
        self.blocked.append(msg)
        self.log(f"  WOULD STOP: {msg}")
        return 0

    def prune_work(self, keep: int = 5) -> None:
        """Old work folders only hold extracted downloads, DB check copies and compile output."""
        root = Path(self.cfg["work_dir"])
        if not root.is_dir():
            return
        old = sorted(d for d in root.iterdir() if d.is_dir())[:-keep or None]
        for d in old:
            shutil.rmtree(d, onerror=L._force_remove)

    def save_log(self, name: str) -> None:
        target = (self.backup if getattr(self, "backup", None) else self.work) / f"{name}.log"
        try:
            self.log.save(target)
        except OSError:
            pass

    # ------------------------------------------------------------------ steps
    def run(self) -> int:
        a, log = self.args, self.log
        if not a.me and not a.spell:
            log("Give --me and/or --spell (zip or folder).")
            return 2
        self.prune_work()
        self.work.mkdir(parents=True, exist_ok=True)
        log(f"Living World install {self.stamp}  ({'PLAN ONLY' if a.plan else 'install'})")

        log.head("1. Running programs")
        found = L.blockers(self.cfg, self.processes, self.port_check)
        if found:
            for f in found:
                log(f"  {f}")
            return self.fail("close Skyrim VR and the Mantella server first")
        log("  none of Skyrim VR / Mantella.exe / Mantella server running")

        try:
            if a.me:
                self.me = L.open_source(a.me, self.work, "me", "livingworld")
                if self.me.commit is None and getattr(a, "me_commit", None):
                    self.me.commit = a.me_commit
                    self.me.label += f" @ {a.me_commit[:7]}"
                log(f"  MantellaExtension: {self.me.label}  -> {self.me.root}")
            if a.spell and not a.no_compile:
                self.spell = L.open_source(a.spell, self.work, "spell", "Scripts/Source", only="Scripts/Source")
                log(f"  Mantella-Spell:    {self.spell.label}  -> {self.spell.root}")
        except L.InstallError as exc:
            return self.fail(str(exc))

        if self.me and self.me.root.resolve() == self.server.resolve():
            return self.fail("--me points at the installed server folder; give the new download instead")
        if self.me:
            rc = self.step_server_plan()
            if rc:
                return rc
        if self.spell:
            rc = self.step_spell_plan()
            if rc:
                return rc
        rc = self.step_conflicts()
        if rc:
            return rc
        if self.me:
            rc = self.step_dryrun()
            if rc:
                return rc
        if self.spell:
            rc = self.step_compile()
            if rc:
                return rc

        if a.plan:
            self.summary(plan_only=True)
            for b in self.blocked:
                log(f"  BLOCKED: {b}")
            log(f"PLAN ONLY: nothing on the PC was changed (work folder {self.work}).")
            self.save_log("plan")
            return 2 if self.blocked else 0
        if not self.has_changes():
            log("")
            log("Nothing to install: the PC already matches the download.")
            self.write_manifests()
            return 0
        if not a.yes and not self.confirm("Install the changes listed above?"):
            log("Not confirmed; nothing changed.")
            return 2
        try:
            self.step_backup()
            self.step_apply()
        except (L.InstallError, OSError) as exc:
            return self.fail(f"{exc}")
        rc = self.step_verify()
        self.write_manifests()
        self.journal.set("status", "done" if rc == 0 else "verify-failed")
        self.summary(plan_only=False)
        log(f"Backup + rollback journal: {self.backup}")
        rb = self.server / "tools" / "pc_install" / "rollback.py"   # stays after the download is deleted
        if not rb.is_file():
            rb = Path(__file__).with_name("rollback.py")
        log(f"Undo everything:  \"{self.cfg['python']}\" \"{rb}\" \"{self.backup}\"")
        self.save_log("install")
        return rc

    def step_server_plan(self) -> int:
        log = self.log
        log.head("2. Server files")
        if not self.server.is_dir():
            return self.fail(f"server folder not found: {self.server}")
        self.new_server = L.tree_hashes(self.me.root)
        cur = L.tree_hashes(self.server)
        man = L.read_manifest(self.state, L.SERVER_MANIFEST)
        src = "none"
        if man is not None:
            self.base_server, src = man["files"], f"install record ({(man.get('commit') or '?')[:7]}, {man.get('written')})"
        elif self.args.baseline_me:
            b = L.open_source(self.args.baseline_me, self.work, "baseline-me", "livingworld")
            self.base_server, src = L.tree_hashes(b.root), f"baseline {b.label}"
        self.server_plan = L.plan_server(self.new_server, cur, self.base_server, src)
        self.report_plan(self.server_plan, "server")
        req = "requirements.txt"
        if any(i.rel == req and i.action in (L.UPDATE, L.UNKNOWN, L.CONFLICT)
               for i in self.server_plan.items):
            log("  NOTE: requirements.txt changed. After installing, update the venv by hand: "
                f"\"{self.cfg['python']}\" -m pip install -r requirements.txt")
        return 0

    def step_spell_plan(self) -> int:
        log = self.log
        log.head("3. Papyrus scripts")
        if not (self.staging / "Source").is_dir():
            return self.fail(f"staging Scripts\\Source not found: {self.staging}")
        man = L.read_manifest(self.state, L.SPELL_MANIFEST)
        src = "none"
        if man is not None:
            self.base_spell, src = man["files"], f"install record ({(man.get('commit') or '?')[:7]}, {man.get('written')})"
        elif self.args.baseline_spell:
            b = L.open_source(self.args.baseline_spell, self.work, "baseline-spell", "Scripts/Source",
                                  only="Scripts/Source")
            self.base_spell, src = L.psc_hashes(b.root / "Scripts" / "Source"), f"baseline {b.label}"
        self.spell_plan = L.plan_spell(self.spell.root / "Scripts" / "Source", self.staging,
                                       self.base_spell, src, self.args.compile_all)
        self.report_plan(self.spell_plan, "scripts")
        return 0

    def report_plan(self, plan: L.Plan, what: str) -> None:
        log = self.log
        log(f"  compared against: {plan.base_source}")
        counts = {}
        for i in plan.items:
            counts[i.action] = counts.get(i.action, 0) + 1
        log("  " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for i in plan.items:
            if i.action in (L.SAME, L.LOCAL):
                continue
            log(f"    {i.action:<11} {i.rel}" + (f"  ({i.note})" if i.note else ""))
        local = plan.by(L.LOCAL)
        if local:
            log(f"  {len(local)} {what} file(s) exist only on this PC and are left alone"
                + (": " + ", ".join(i.rel for i in local[:8]) + (" ..." if len(local) > 8 else "")))

    def step_conflicts(self) -> int:
        a, log = self.args, self.log
        plans = [p for p in (self.server_plan, self.spell_plan) if p]
        conflicts = [i for p in plans for i in p.by(L.CONFLICT)]
        unknown = [i for p in plans for i in p.by(L.UNKNOWN)]
        if not conflicts and not unknown:
            return 0
        log.head("Conflicts")
        if unknown:
            if a.accept_unknown:
                log(f"  {len(unknown)} file(s) with no install record: taking the new version (--accept-unknown)")
                for i in unknown:
                    i.action, i.note = L.UPDATE, "no install record; new version taken"
            else:
                for i in unknown:
                    log(f"    unknown     {i.rel}")
                return self.block(
                    f"{len(unknown)} file(s) differ and there is no install record to tell a local change "
                    "from an old version. Pass --baseline-me / --baseline-spell (zip of the version now "
                    "installed), or --accept-unknown if the PC has no hand changes.")
        if conflicts:
            for i in conflicts:
                log(f"    conflict    {i.rel}  ({i.note})")
            if a.overwrite_conflicts:
                log("  --overwrite-conflicts: the new versions will replace them (PC copies kept in backup)")
                for i in conflicts:
                    i.action, i.note = L.UPDATE, "local change overwritten (copy in backup\\conflicts)"
                    i.overwrote_local = True
            elif a.skip_conflicts:
                log("  --skip-conflicts: these stay as they are; everything else is installed")
            else:
                return self.block(
                    f"{len(conflicts)} file(s) were changed on this PC since the last install. Copy those "
                    "changes into GitHub first, or rerun with --skip-conflicts (keep them) or "
                    "--overwrite-conflicts (replace them; the PC copies stay in the backup).")
        return 0

    def step_dryrun(self) -> int:
        log = self.log
        log.head("4. Migration dry run (on copies)")
        dbs = L.world_dbs(Path(self.cfg["db_dir"]))
        if not dbs:
            log(f"  no world databases in {self.cfg['db_dir']} (nothing to check)")
            return 0
        helper = self.me.root / "tools" / "pc_install" / "migrate_check.py"
        if not helper.is_file():
            helper = Path(__file__).with_name("migrate_check.py")
        env = dict(os.environ, MANTELLA_LW_MIGRATION_BACKUP="0", PYTHONUTF8="1")
        bad = 0
        for db in dbs:
            copy = self.work / "dbcheck" / db.name
            try:
                L.sqlite_copy(db, copy)
            except Exception as exc:  # noqa: BLE001
                log(f"  {db.name}: could not copy ({exc})")
                bad += 1
                continue
            res = L.run([self.cfg["python"], str(helper), "--tree", str(self.me.root), "--db", str(copy)],
                        cwd=self.me.root, env=env)
            try:
                data = json.loads(res.stdout.strip().splitlines()[-1])
            except (IndexError, ValueError):
                log(f"  {db.name}: dry run crashed: {(res.stderr or res.stdout)[-800:]}")
                bad += 1
                continue
            self.dryrun.append(data)
            line = (f"  {db.name}: v{data.get('before')} -> v{data.get('after')} (newest {data.get('expected')}), "
                    f"integrity {data.get('integrity')}")
            if data.get("new_tables"):
                line += f", new tables {len(data['new_tables'])}"
            log(line + ("" if data["ok"] else "  FAILED"))
            if data.get("grew"):
                log(f"      rows added by migrations: {data['grew']}")
            if data.get("lost"):
                log(f"      ROWS LOST: {data['lost']}")
            if data.get("error"):
                log(f"      {data['error']}")
            if not data["ok"]:
                bad += 1
        if bad:
            return self.fail(f"migration dry run failed for {bad} database(s)")
        return 0

    def to_compile(self) -> list[str]:
        if not self.spell_plan:
            return []
        acts = (L.ADD, L.UPDATE, L.PEX) + ((L.UNKNOWN,) if self.args.plan else ())  # plan: test those too
        return [i.rel for i in self.spell_plan.by(*acts)]

    def step_compile(self) -> int:
        log, cfg = self.log, self.cfg
        log.head("5. Compile Papyrus")
        names = self.to_compile()
        if not names:
            log("  nothing to compile")
            return 0
        compiler, flags = Path(cfg["papyrus_compiler"]), Path(cfg["papyrus_flags"])
        for p, what in ((compiler, "Papyrus compiler"), (flags, "Papyrus flags file")):
            if not p.is_file():
                return self.fail(f"{what} not found: {p}")
        src = self.spell.root / "Scripts" / "Source"
        imports = [str(src)]
        for imp in cfg["papyrus_imports"]:
            if Path(imp).is_dir():
                imports.append(imp)
            else:
                log(f"  import folder missing, skipped: {imp}")
        out = self.work / "out"
        out.mkdir(parents=True, exist_ok=True)
        failed = []
        for name in names:
            res = L.run([str(compiler), str(src / name), f"-f={flags}", f"-i={';'.join(imports)}", f"-o={out}"],
                        cwd=self.work)
            pex = out / (Path(name).stem + ".pex")
            (self.work / "compile.log").open("a", encoding="utf-8").write(
                f"== {name} (exit {res.returncode})\n{res.stdout}\n{res.stderr}\n")
            if res.returncode != 0 or not pex.is_file():
                failed.append(name)
                tail = [ln for ln in (res.stdout + res.stderr).splitlines() if "error" in ln.lower()][:6]
                log(f"  FAILED {name}")
                for ln in tail:
                    log(f"      {ln.strip()}")
            else:
                self.compiled[name] = pex
                log(f"  ok     {name}")
        (self.work / "imports.txt").write_text(";".join(imports), encoding="utf-8")
        if failed:
            return self.fail(f"{len(failed)} script(s) did not compile (full output: {self.work / 'compile.log'})")
        return 0

    def has_changes(self) -> bool:
        s = bool(self.server_plan and self.server_plan.by(L.ADD, L.UPDATE, L.REMOVE))
        return s or bool(self.compiled)

    # ------------------------------------------------------------------ backup
    def step_backup(self) -> None:
        log, cfg = self.log, self.cfg
        log.head("6. Backup")
        self.backup = Path(cfg["backup_root"]) / f"backup-{self.stamp}-lwinstall"
        self.backup.mkdir(parents=True, exist_ok=False)
        self.journal = L.Journal(self.backup, {
            "stamp": self.stamp, "server_dir": str(self.server), "staging": str(self.staging),
            "data_dir": str(self.data), "db_dir": cfg["db_dir"], "state_dir": str(self.state),
            "me": self.me.label if self.me else None, "me_commit": self.me.commit if self.me else None,
            "spell": self.spell.label if self.spell else None,
            "spell_commit": self.spell.commit if self.spell else None})

        if self.me and self.server_plan.by(L.ADD, L.UPDATE, L.REMOVE):
            tree = self.backup / "server-tree"
            shutil.copytree(self.server, tree, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
            n = sum(1 for _ in tree.rglob("*") if _.is_file())
            log(f"  server tree: {n} files -> {tree}")

        for db in L.world_dbs(Path(cfg["db_dir"])):
            copy = self.backup / "db" / db.name
            L.sqlite_copy(db, copy)
            ok = L.integrity(copy)
            if ok != "ok":
                raise L.InstallError(f"backup of {db.name} failed integrity_check: {ok}")
            self.journal.add("dbs", {"live": str(db), "copy": str(copy), "version": L.schema_version(copy)})
            log(f"  database {db.name}: v{L.schema_version(copy)}, integrity ok")

        plugins = Path(cfg["plugins_dir"])
        singles = [plugins / "plugins.txt", plugins / "loadorder.txt", Path(cfg["launcher"]),
                   Path(cfg["mantella_config"]), self.server / "VERSION.txt"]
        for i, p in enumerate(singles):
            if p.is_file():
                dst = self.backup / "files" / f"{i}-{p.name}"
                L.copy_verified(p, dst)
                self.journal.add("files", {"path": str(p), "backup": str(dst),
                                           "restore": p.name == "VERSION.txt"})
                log(f"  {p}")
            else:
                log(f"  (not found, not backed up) {p}")

        for name in self.compiled:
            for target in self.script_targets(name):
                if target.is_file():
                    dst = self.backup / "scripts" / self.target_label(target)
                    L.copy_verified(target, dst)
        for name in (L.SERVER_MANIFEST, L.SPELL_MANIFEST):
            p = self.state / name
            prev = None
            if p.is_file():
                prev = str(self.backup / "state" / name)
                L.copy_verified(p, Path(prev))
            self.journal.data["manifests"][name] = prev
        self.journal.save()
        if self.compiled:
            log(f"  {len(self.compiled)} script(s): staging + Data copies -> {self.backup / 'scripts'}")

    def script_targets(self, name: str) -> list[Path]:
        stem = Path(name).stem
        t = [self.staging / "Source" / f"{stem}.psc", self.staging / f"{stem}.pex",
             self.data / "Scripts" / f"{stem}.pex"]
        for extra in (self.data / "Scripts" / "Source" / f"{stem}.psc", self.data / "Source" / "Scripts" / f"{stem}.psc"):
            if extra.is_file():
                t.append(extra)
        return t

    def target_label(self, target: Path) -> str:
        for root, label in ((self.staging, "staging"), (self.data, "data")):
            try:
                return f"{label}/{target.relative_to(root).as_posix()}"
            except ValueError:
                continue
        return target.name

    # ------------------------------------------------------------------ apply
    def step_apply(self) -> None:
        log = self.log
        log.head("7. Install")
        if self.me:
            tree = self.backup / "server-tree"
            n = 0
            for i in self.server_plan.items:
                dst = self.server / Path(i.rel)
                if i.action in COPY_ACTIONS:
                    existed = dst.is_file()
                    entry = {"rel": i.rel, "action": i.action, "existed": existed,
                             "backup": str(tree / Path(i.rel)) if existed else None,
                             "new_hash": self.new_server[i.rel]}
                    if getattr(i, "overwrote_local", False):
                        keep = self.backup / "conflicts" / Path(i.rel)
                        L.copy_verified(dst, keep)
                    self.journal.add("server", entry)
                    h = L.copy_verified(self.me.root / Path(i.rel), dst)
                    if h != self.new_server[i.rel]:
                        raise L.InstallError(f"copied file does not match the download: {i.rel}")
                    n += 1
                elif i.action == L.REMOVE:
                    self.journal.add("server", {"rel": i.rel, "action": i.action, "existed": True,
                                                "backup": str(tree / Path(i.rel)), "new_hash": None})
                    dst.unlink()
                    n += 1
            log(f"  server: {len(self.server_plan.by(L.ADD))} added, {len(self.server_plan.by(L.UPDATE))} "
                f"updated, {len(self.server_plan.by(L.REMOVE))} removed")
        for name, pex in self.compiled.items():
            stem = Path(name).stem
            psc_new = self.spell.root / "Scripts" / "Source" / name
            st_psc, st_pex = self.staging / "Source" / f"{stem}.psc", self.staging / f"{stem}.pex"
            for target, src in ((st_psc, psc_new), (st_pex, pex)):
                self._script_write(target, src, mode="write")
            data_pex = self.data / "Scripts" / f"{stem}.pex"
            if L.same_file(data_pex, st_pex):
                how = "hardlink kept"
            elif data_pex.is_file():
                self._script_write(data_pex, pex, mode="write")
                how = "copied (was not a hardlink)"
            else:
                self.journal.add("scripts", {"target": str(data_pex), "backup": None, "new_hash": L.sha_file(pex)})
                how = L.link_or_copy(st_pex, data_pex) + " created"
            for extra in self.script_targets(name)[3:]:
                if not L.same_file(extra, st_psc):
                    self._script_write(extra, psc_new, mode="write")
            log(f"  {stem}: staging .psc + .pex, Data .pex {how}")
        self.prepend_version()

    def _script_write(self, target: Path, src: Path, mode: str) -> None:
        backup = self.backup / "scripts" / self.target_label(target)
        self.journal.add("scripts", {"target": str(target), "backup": str(backup) if target.is_file() else None,
                                     "new_hash": L.sha_file(src)})
        L.write_in_place(src, target)

    def prepend_version(self) -> None:
        v = self.server / "VERSION.txt"
        if not self.server.is_dir():
            return
        parts = []
        if self.me:
            s = self.server_plan
            parts.append(f"ME {self.me.commit[:7] if self.me.commit else self.me.label} "
                         f"(+{len(s.by(L.ADD))} ~{len(s.by(L.UPDATE))} -{len(s.by(L.REMOVE))} files"
                         + (f", {len(s.by(L.CONFLICT))} local conflicts kept" if s.by(L.CONFLICT) else "") + ")")
        if self.compiled:
            names = [Path(n).stem for n in self.compiled]
            parts.append(f"Spell {self.spell.commit[:7] if self.spell.commit else self.spell.label} "
                         f"({', '.join(names[:8])}{f' +{len(names) - 8} more' if len(names) > 8 else ''})")
        mig = ", ".join(f"{Path(d['db']).stem} v{d['before']}->v{d['after']}" for d in self.dryrun
                        if d.get("before") != d.get("after"))
        line = (f"lwinstall {self.stamp}: " + "; ".join(parts)
                + (f"; migrations on next start: {mig}" if mig else "")
                + (f"; {self.args.note}" if self.args.note else "")
                + f"; backup {self.backup.name}")
        old = v.read_text(encoding="utf-8", errors="replace") if v.is_file() else ""
        v.write_text(line + "\n" + old, encoding="utf-8")

    # ------------------------------------------------------------------ verify
    def step_verify(self) -> int:
        log, cfg = self.log, self.cfg
        log.head("8. Verify")
        bad = []
        for e in self.journal.data["server"]:
            p = self.server / Path(e["rel"])
            if e["new_hash"] is None:
                if p.exists():
                    bad.append(f"still present: {e['rel']}")
            elif not p.is_file() or L.sha_file(p) != e["new_hash"]:
                bad.append(f"hash mismatch: {e['rel']}")
        for e in self.journal.data["scripts"]:
            p = Path(e["target"])
            if not p.is_file() or L.sha_file(p) != e["new_hash"]:
                bad.append(f"hash mismatch: {p}")
        for name in self.compiled:
            stem = Path(name).stem
            st, dp = self.staging / f"{stem}.pex", self.data / "Scripts" / f"{stem}.pex"
            if not dp.is_file() or L.sha_file(dp) != L.sha_file(st):
                bad.append(f"Data copy differs from staging: {dp}")
        log(f"  files: {'all match' if not bad else str(len(bad)) + ' problem(s)'}")
        for b in bad[:20]:
            log(f"    {b}")
        rc = 3 if bad else 0
        if self.me:
            env = dict(os.environ, PYTHONUTF8="1")
            res = L.run([cfg["python"], "-c", "import livingworld.integration, livingworld.store.world_store"],
                        cwd=self.server, env=env, timeout=300)
            if res.returncode == 0:
                log("  import check: ok")
            else:
                log(f"  import check FAILED: {(res.stderr or res.stdout).strip()[-800:]}")
                rc = 3
            if not self.args.skip_tests:
                has = L.run([cfg["python"], "-m", "pytest", "--version"], cwd=self.server, env=env, timeout=120)
                if has.returncode != 0:
                    log("  tests: pytest is not installed in the venv, skipped")
                else:
                    log("  tests: running tests/livingworld (a few minutes) ...")
                    res = L.run([cfg["python"], "-m", "pytest", "tests/livingworld", "-q", "-p", "no:cacheprovider"],
                                cwd=self.server, env=env, timeout=3600)
                    tail = [ln for ln in res.stdout.strip().splitlines() if ln.strip()][-1:] or ["(no output)"]
                    (self.backup / "tests.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
                    log(f"  tests: {tail[0]}" + ("" if res.returncode == 0 else
                                                 f"  FAILED (full output {self.backup / 'tests.log'})"))
                    if res.returncode != 0:
                        rc = 3
        if rc:
            log("  VERIFY FAILED: the install is in place but something is wrong. Undo with rollback.py "
                "(command below) or look at the lines above.")
        return rc

    def write_manifests(self) -> None:
        if self.me and self.server_plan:
            files = dict(self.new_server)
            for i in self.server_plan.items:
                if i.action == L.CONFLICT:      # skipped: keep the old record so it stays a conflict
                    old = (self.base_server or {}).get(i.rel)
                    if old is None:
                        files.pop(i.rel, None)
                    else:
                        files[i.rel] = old
            L.write_manifest(self.state, L.SERVER_MANIFEST, self.me.commit, files)
        if self.spell and self.spell_plan:
            files = L.psc_hashes(self.spell.root / "Scripts" / "Source")
            for i in self.spell_plan.items:
                if i.action == L.CONFLICT:
                    old = (self.base_spell or {}).get(i.rel)
                    if old is None:
                        files.pop(i.rel, None)
                    else:
                        files[i.rel] = old
            L.write_manifest(self.state, L.SPELL_MANIFEST, self.spell.commit, files)

    def summary(self, plan_only: bool) -> None:
        log = self.log
        log.head("Summary")
        if self.server_plan:
            s = self.server_plan
            log(f"  server: {len(s.by(L.ADD))} to add, {len(s.by(L.UPDATE))} to update, {len(s.by(L.REMOVE))} "
                f"to remove, {len(s.by(L.CONFLICT))} conflicts kept, {len(s.by(L.LOCAL))} local-only left alone")
        if self.spell_plan:
            names = [Path(n).stem for n in self.compiled]
            shown = ", ".join(names[:12]) + (f" and {len(names) - 12} more" if len(names) > 12 else "")
            log(f"  scripts: {len(names)} compiled" + (f" ({shown})" if names else ""))
        for d in self.dryrun:
            log(f"  {Path(d['db']).name}: migrates v{d['before']} -> v{d['after']} on the next server start")
        log("  Not handled here: companion .esp plugins (Tools\\*), Vortex deploys, launcher flags.")


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg = L.load_config(args.config)
    log = L.Log()
    if args.auto:
        apply_auto(args, cfg, log)
    return Runner(args, cfg, log).run()


if __name__ == "__main__":
    sys.exit(main())
