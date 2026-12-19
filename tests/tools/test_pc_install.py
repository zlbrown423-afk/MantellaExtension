"""tools/pc_install: compare-first server copy, script install with hardlinks, migration dry run,
backups and rollback, on a fake PC laid out in a temp folder."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import textwrap
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "pc_install"))
import install  # noqa: E402
import lwinstall as L  # noqa: E402
import rollback  # noqa: E402

FAKE_WORLD_STORE = textwrap.dedent('''
    import os, sqlite3
    HERE = os.path.dirname(os.path.abspath(__file__))
    def _migration_files():
        d = os.path.join(HERE, "migrations")
        return sorted((int(n[:3]), open(os.path.join(d, n), encoding="utf-8").read())
                      for n in os.listdir(d) if n.endswith(".sql"))
    class WorldStore:
        def __init__(self, path):
            self.c = sqlite3.connect(path, isolation_level=None)
            self.c.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER)")
            have = {r[0] for r in self.c.execute("SELECT version FROM schema_version")}
            for v, sql in _migration_files():
                if v not in have:
                    self.c.executescript("BEGIN;" + sql + f";INSERT INTO schema_version VALUES({v});COMMIT;")
        def close(self):
            self.c.close()
''')

FAKE_COMPILER = textwrap.dedent('''
    import sys, os, hashlib
    psc = sys.argv[1]
    out = [a[3:] for a in sys.argv[2:] if a.startswith("-o=")][0]
    text = open(psc, encoding="utf-8").read()
    if "SYNTAX ERROR" in text:
        print("Compiling...\\n" + psc + "(3,1): error: no viable alternative\\n1 error(s), 0 warning(s)")
        sys.exit(1)
    name = os.path.splitext(os.path.basename(psc))[0]
    open(os.path.join(out, name + ".pex"), "w").write("PEX " + hashlib.sha256(text.encode()).hexdigest())
    print("0 error(s), 0 warning(s)")
''')


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def make_me(root: Path, files: dict[str, str], migrations: dict[str, str] | None = None) -> Path:
    write(root / "main.py", "print('mantella')\n")
    write(root / "livingworld" / "__init__.py", "")
    write(root / "livingworld" / "integration.py", "X = 1\n")
    write(root / "livingworld" / "store" / "__init__.py", "")
    write(root / "livingworld" / "store" / "world_store.py", FAKE_WORLD_STORE)
    for name, sql in (migrations or {"001_a.sql": "CREATE TABLE a(x)"}).items():
        write(root / "livingworld" / "store" / "migrations" / name, sql)
    # the dry run uses the helper inside the download, as on the PC
    write(root / "tools" / "pc_install" / "migrate_check.py",
          (REPO / "tools" / "pc_install" / "migrate_check.py").read_text(encoding="utf-8"))
    for rel, text in files.items():
        write(root / rel, text)
    return root


def make_spell(root: Path, scripts: dict[str, str]) -> Path:
    for name, text in scripts.items():
        write(root / "Scripts" / "Source" / name, text)
    return root


def tree_snapshot(*roots: Path) -> dict[str, str]:
    snap = {}
    for r in roots:
        for p in sorted(r.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                snap[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


@pytest.fixture
def pc(tmp_path):
    """A fake play PC: installed server (old), staging scripts hardlinked into Data, a world DB."""
    forks = tmp_path / "forks"
    server = make_me(forks / "server", {"livingworld/old.py": "OLD\n", "livingworld/keep.py": "same\n",
                                        "livingworld/gone.py": "removed upstream\n"})
    write(server / "VERSION.txt", "previous line\n")
    write(server / "GPT_SECRET_KEY.txt", "sk-secret\n")
    write(server / "livingworld" / "pc_only.py", "local tool\n")
    staging = tmp_path / "vortex" / "Mantella" / "Scripts"
    data = tmp_path / "game" / "Data"
    write(staging / "Source" / "MantellaRepository.psc", "Scriptname MantellaRepository\r\nold\r\n")
    write(staging / "MantellaRepository.pex", "OLD PEX")
    write(staging / "Source" / "Untouched.psc", "Scriptname Untouched\n")
    write(staging / "Untouched.pex", "UNTOUCHED PEX")
    (data / "Scripts").mkdir(parents=True)
    os.link(staging / "MantellaRepository.pex", data / "Scripts" / "MantellaRepository.pex")
    db_dir = tmp_path / "mygames" / "livingworld"
    db_dir.mkdir(parents=True)
    c = sqlite3.connect(db_dir / "World1.sqlite")
    c.executescript("CREATE TABLE schema_version(version INTEGER); INSERT INTO schema_version VALUES(1);"
                    "CREATE TABLE a(x); INSERT INTO a VALUES(1),(2);")
    c.commit()
    c.close()
    plugins = tmp_path / "local" / "Skyrim VR"
    write(plugins / "plugins.txt", "*Mantella.esp\n")
    write(plugins / "loadorder.txt", "Mantella.esp\n")
    write(forks / "Start.bat", "@echo off\n")
    tools = tmp_path / "tools"
    write(tools / "compiler.py", FAKE_COMPILER)
    write(tools / "flags.flg", "flags")
    cfg = {
        "forks_dir": str(forks), "server_dir": str(server), "python": sys.executable,
        "launcher": str(forks / "Start.bat"), "state_dir": str(forks / "state"),
        "work_dir": str(forks / "work"), "backup_root": str(forks), "db_dir": str(db_dir),
        "mantella_config": str(tmp_path / "mygames" / "config.ini"), "plugins_dir": str(plugins),
        "staging_scripts": str(staging), "data_dir": str(data),
        "papyrus_compiler": str(tools / "compiler.py"), "papyrus_flags": str(tools / "flags.flg"),
        "papyrus_imports": [str(staging / "Source"), str(tmp_path / "missing-import")],
        "server_port": 4999, "blocking_processes": ["SkyrimVR.exe", "Mantella.exe"],
    }
    return SimpleNamespace(root=tmp_path, cfg=cfg, server=server, staging=staging, data=data, db_dir=db_dir,
                           forks=forks)


def baseline(pc) -> Path:
    """The version that is installed now (as a downloaded folder)."""
    return make_me(pc.root / "dl" / "MantellaExtension-old",
                   {"livingworld/old.py": "OLD\n", "livingworld/keep.py": "same\n",
                    "livingworld/gone.py": "removed upstream\n"})


def baseline_spell(pc) -> Path:
    return make_spell(pc.root / "dl" / "Mantella-Spell-old",
                      {"MantellaRepository.psc": "Scriptname MantellaRepository\nold\n",
                       "Untouched.psc": "Scriptname Untouched\n"})


def new_me(pc, **extra) -> Path:
    files = {"livingworld/old.py": "NEW\n", "livingworld/keep.py": "same\n", "livingworld/added.py": "added\n"}
    files.update(extra.pop("files", {}))
    return make_me(pc.root / "dl" / "MantellaExtension-new", files,
                   extra.pop("migrations", {"001_a.sql": "CREATE TABLE a(x)", "002_b.sql": "CREATE TABLE b(y)"}))


def new_spell(pc, repo_text="Scriptname MantellaRepository\nnew\n", extra=None) -> Path:
    scripts = {"MantellaRepository.psc": repo_text, "Untouched.psc": "Scriptname Untouched\r\n"}
    scripts.update(extra or {})
    return make_spell(pc.root / "dl" / "Mantella-Spell-new", scripts)


def go(pc, *argv, processes=None, port=False, confirm=True):
    args = install.parse_args([*argv, "--skip-tests"])
    cfg = L.load_config(overrides=pc.cfg)
    log = L.Log(quiet=True)
    r = install.Runner(args, cfg, log, processes=processes or [], port_check=lambda p: port,
                       confirm=lambda q: confirm)
    rc = r.run()
    return rc, "\n".join(log.lines), r


def undo(pc, backup: Path, **kw):
    log = L.Log(quiet=True)
    rc = rollback.rollback(backup, L.load_config(overrides=pc.cfg), log, processes=[], port_check=lambda p: False,
                           **kw)
    return rc, "\n".join(log.lines)


# ------------------------------------------------------------------------------------------ units
@pytest.mark.parametrize("cur,new,base,known,want", [
    ("a", "a", None, False, L.SAME),
    (None, "a", None, False, L.ADD),
    ("x", "a", None, False, L.UNKNOWN),
    ("x", "a", "x", True, L.UPDATE),
    ("y", "a", "x", True, L.CONFLICT),
    ("y", "a", None, True, L.CONFLICT),
    ("x", None, "x", True, L.REMOVE),
    ("y", None, "x", True, L.KEPT),
    ("y", None, None, True, L.LOCAL),
    ("y", None, None, False, L.LOCAL),
    (None, None, "x", True, None),
])
def test_classify(cur, new, base, known, want):
    assert L.classify(cur, new, base, known) == want


def test_secret_key_version_and_caches_are_never_compared(tmp_path):
    write(tmp_path / "GPT_SECRET_KEY.txt", "k")
    write(tmp_path / "VERSION.txt", "v")
    write(tmp_path / "a" / "__pycache__" / "m.pyc", "c")
    write(tmp_path / "venv" / "x.py", "v")
    write(tmp_path / "a" / "m.py", "m")
    assert set(L.tree_hashes(tmp_path)) == {"a/m.py"}


def test_psc_compare_ignores_line_endings_and_bom(tmp_path):
    a = write(tmp_path / "a.psc", "Scriptname A\nfoo\n")
    b = tmp_path / "b.psc"
    b.write_bytes(b"\xef\xbb\xbfScriptname A\r\nfoo\r\n")
    assert L.sha_text(a) == L.sha_text(b)


def test_zip_source_reads_commit_and_root(tmp_path):
    z = tmp_path / "MantellaExtension-main.zip"
    sha = "a" * 40
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("MantellaExtension-main/livingworld/__init__.py", "")
        zf.writestr("MantellaExtension-main/main.py", "")
        zf.comment = sha.encode()
    src = L.open_source(str(z), tmp_path / "work", "me", "livingworld")
    assert src.commit == sha and src.root.name == "MantellaExtension-main"


def test_zip_with_escaping_path_is_refused(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../outside.txt", "x")
    with pytest.raises(L.InstallError):
        L.open_source(str(z), tmp_path / "work", "me", "livingworld")
    assert not (tmp_path / "outside.txt").exists()


def test_default_config_expands_environment(monkeypatch):
    monkeypatch.setenv("OneDrive", "/od")
    cfg = L.load_config()
    assert cfg["db_dir"].startswith("/od")
    assert "_comment" not in cfg


# ------------------------------------------------------------------------------------------ guards
@pytest.mark.parametrize("procs,port,needle", [
    (["skyrimvr.exe d:\\steam\\skyrimvr.exe"], False, "SkyrimVR.exe is running"),
    (["mantella.exe"], False, "Mantella.exe is running"),
    (["python.exe d:\\moddingtools\\mantellaforks\\venv\\scripts\\python.exe main.py"], False, "Mantella server"),
    ([], True, "port 4999"),
])
def test_refuses_while_game_or_server_runs(pc, procs, port, needle):
    before = tree_snapshot(pc.server, pc.staging, pc.data, pc.db_dir)
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)), processes=procs, port=port)
    assert rc == 2 and needle in out and "Nothing on the PC was changed" in out
    assert tree_snapshot(pc.server, pc.staging, pc.data, pc.db_dir) == before


def test_plan_reports_every_problem_then_exits_blocked(pc):
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--spell", str(new_spell(pc)), "--plan")
    assert rc == 2
    assert "WOULD STOP" in out and "BLOCKED" in out
    assert "World1.sqlite: v1 -> v2" in out          # carried on to the dry run
    assert "ok     MantellaRepository.psc" in out   # and test-compiled the unknown script


def test_no_record_and_no_baseline_blocks_until_accepted(pc):
    rc, out, _ = go(pc, "--me", str(new_me(pc)))
    assert rc == 2 and "no install record" in out
    assert (pc.server / "livingworld" / "old.py").read_text() == "OLD\n"
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--accept-unknown")
    assert rc == 0, out
    assert (pc.server / "livingworld" / "old.py").read_text() == "NEW\n"
    # without a record nothing can be known to be removed upstream, so it stays
    assert (pc.server / "livingworld" / "gone.py").exists()


# ------------------------------------------------------------------------------------------ plan
def test_plan_changes_nothing_and_reports(pc):
    before = tree_snapshot(pc.server, pc.staging, pc.data, pc.db_dir, pc.root / "local")
    rc, out, r = go(pc, "--me", str(new_me(pc)), "--spell", str(new_spell(pc)), "--baseline-me",
                    str(baseline(pc)), "--baseline-spell", str(baseline_spell(pc)), "--plan")
    assert rc == 0, out
    assert tree_snapshot(pc.server, pc.staging, pc.data, pc.db_dir, pc.root / "local") == before
    assert "update      livingworld/old.py" in out
    assert "add         livingworld/added.py" in out
    assert "remove      livingworld/gone.py" in out
    assert "livingworld/pc_only.py" in out and "left alone" in out
    assert "World1.sqlite: v1 -> v2" in out
    assert "ok     MantellaRepository.psc" in out and "Untouched" not in out.split("5. Compile")[1].split("Summary")[0]
    assert "import folder missing" in out
    assert not (pc.forks / "state").exists()
    assert not list(pc.forks.glob("backup-*"))


# ------------------------------------------------------------------------------------------ install + rollback
def test_install_then_rollback_round_trip(pc):
    before = tree_snapshot(pc.server, pc.staging, pc.data)
    rc, out, r = go(pc, "--me", str(new_me(pc)), "--spell", str(new_spell(pc)), "--baseline-me",
                    str(baseline(pc)), "--baseline-spell", str(baseline_spell(pc)), "--note", "test")
    assert rc == 0, out
    s = pc.server / "livingworld"
    assert (s / "old.py").read_text() == "NEW\n"
    assert (s / "added.py").read_text() == "added\n"
    assert not (s / "gone.py").exists()
    assert (s / "pc_only.py").read_text() == "local tool\n"
    assert (pc.server / "GPT_SECRET_KEY.txt").read_text() == "sk-secret\n"
    assert (pc.server / "VERSION.txt").read_text().startswith("lwinstall ")
    assert "World1 v1->v2" in (pc.server / "VERSION.txt").read_text().splitlines()[0]
    # scripts: staging updated, Data still the same file (Vortex hardlink kept)
    st_pex, data_pex = pc.staging / "MantellaRepository.pex", pc.data / "Scripts" / "MantellaRepository.pex"
    assert st_pex.read_text().startswith("PEX ")
    assert os.path.samefile(st_pex, data_pex)
    assert (pc.staging / "Source" / "MantellaRepository.psc").read_text() == "Scriptname MantellaRepository\nnew\n"
    assert (pc.staging / "Untouched.pex").read_text() == "UNTOUCHED PEX"
    # database untouched by the install itself (migrations run when the server starts)
    assert L.schema_version(pc.db_dir / "World1.sqlite") == 1
    backup = r.backup
    assert (backup / "db" / "World1.sqlite").is_file()
    assert (backup / "server-tree" / "livingworld" / "old.py").read_text() == "OLD\n"
    assert (backup / "scripts" / "staging" / "MantellaRepository.pex").read_text() == "OLD PEX"
    assert any(p.name.endswith("plugins.txt") for p in (backup / "files").iterdir())
    assert json.loads((backup / "rollback.json").read_text())["status"] == "done"
    man = json.loads((pc.forks / "state" / L.SERVER_MANIFEST).read_text())
    assert "livingworld/added.py" in man["files"]

    rc, out = undo(pc, backup)
    assert rc == 0, out
    assert tree_snapshot(pc.server, pc.staging, pc.data) == before
    assert os.path.samefile(st_pex, data_pex)
    dirs_before_added = {p for p in pc.server.rglob("*") if p.is_dir()}
    assert pc.server / "livingworld" in dirs_before_added
    assert not (pc.forks / "state" / L.SERVER_MANIFEST).exists()   # no record before the first install
    rc, out = undo(pc, backup)
    assert rc == 2 and "already rolled back" in out


def test_second_install_uses_the_record_and_keeps_local_edits(pc):
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)))
    assert rc == 0, out
    write(pc.server / "livingworld" / "keep.py", "hand edit on the PC\n")
    newer = make_me(pc.root / "dl" / "MantellaExtension-newer",
                    {"livingworld/old.py": "NEWER\n", "livingworld/keep.py": "upstream change\n",
                     "livingworld/added.py": "added\n"},
                    {"001_a.sql": "CREATE TABLE a(x)", "002_b.sql": "CREATE TABLE b(y)"})
    rc, out, _ = go(pc, "--me", str(newer))
    assert rc == 2 and "conflict    livingworld/keep.py" in out and "install record" in out
    assert (pc.server / "livingworld" / "old.py").read_text() == "NEW\n"
    rc, out, _ = go(pc, "--me", str(newer), "--skip-conflicts")
    assert rc == 0, out
    assert (pc.server / "livingworld" / "old.py").read_text() == "NEWER\n"
    assert (pc.server / "livingworld" / "keep.py").read_text() == "hand edit on the PC\n"
    # still a conflict next time, not silently "same as record"
    rc, out, _ = go(pc, "--me", str(newer), "--plan")
    assert "conflict    livingworld/keep.py" in out
    rc, out, r = go(pc, "--me", str(newer), "--overwrite-conflicts")
    assert rc == 0, out
    assert (pc.server / "livingworld" / "keep.py").read_text() == "upstream change\n"
    assert (r.backup / "conflicts" / "livingworld" / "keep.py").read_text() == "hand edit on the PC\n"


def test_nothing_to_install_writes_the_record(pc):
    same = make_me(pc.root / "dl" / "same", {"livingworld/old.py": "OLD\n", "livingworld/keep.py": "same\n",
                                             "livingworld/gone.py": "removed upstream\n",
                                             "livingworld/pc_only.py": "local tool\n"})
    rc, out, _ = go(pc, "--me", str(same))
    assert rc == 0 and "Nothing to install" in out
    assert (pc.forks / "state" / L.SERVER_MANIFEST).is_file()
    assert not list(pc.forks.glob("backup-*"))


def test_rollback_removes_folders_the_install_created(pc):
    me = new_me(pc, files={"livingworld/brandnew/deep/mod.py": "x\n"})
    rc, out, r = go(pc, "--me", str(me), "--baseline-me", str(baseline(pc)))
    assert rc == 0, out
    (pc.server / "livingworld" / "brandnew" / "deep" / "__pycache__").mkdir()
    (pc.server / "livingworld" / "brandnew" / "deep" / "__pycache__" / "mod.cpython-311.pyc").write_text("c")
    rc, out = undo(pc, r.backup)
    assert rc == 0, out
    assert not (pc.server / "livingworld" / "brandnew").exists()
    assert (pc.server / "livingworld").is_dir()


def test_new_script_gets_a_data_link_and_rollback_removes_it(pc):
    spell = new_spell(pc, extra={"LWNew.psc": "Scriptname LWNew\n"})
    rc, out, r = go(pc, "--spell", str(spell), "--accept-unknown")
    assert rc == 0, out
    st, dp = pc.staging / "LWNew.pex", pc.data / "Scripts" / "LWNew.pex"
    assert os.path.samefile(st, dp)
    rc, out = undo(pc, r.backup)
    assert rc == 0, out
    assert not st.exists() and not dp.exists() and not (pc.staging / "Source" / "LWNew.psc").exists()


def test_compile_error_stops_before_any_change(pc):
    before = tree_snapshot(pc.server, pc.staging, pc.data)
    spell = new_spell(pc, repo_text="Scriptname MantellaRepository\nSYNTAX ERROR\n")
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--spell", str(spell), "--baseline-me", str(baseline(pc)),
                    "--accept-unknown")
    assert rc == 2 and "FAILED MantellaRepository.psc" in out and "no viable alternative" in out
    assert tree_snapshot(pc.server, pc.staging, pc.data) == before


def test_failing_migration_stops_before_any_change(pc):
    before = tree_snapshot(pc.server, pc.db_dir)
    me = new_me(pc, migrations={"001_a.sql": "CREATE TABLE a(x)", "002_b.sql": "THIS IS NOT SQL"})
    rc, out, _ = go(pc, "--me", str(me), "--baseline-me", str(baseline(pc)))
    assert rc == 2 and "migration dry run failed" in out
    assert tree_snapshot(pc.server, pc.db_dir) == before


def test_migration_that_deletes_rows_is_refused(pc):
    me = new_me(pc, migrations={"001_a.sql": "CREATE TABLE a(x)", "002_b.sql": "DELETE FROM a"})
    rc, out, _ = go(pc, "--me", str(me), "--baseline-me", str(baseline(pc)), "--plan")
    assert rc == 2 and "ROWS LOST" in out


def test_rollback_skips_files_changed_after_install_unless_forced(pc):
    rc, out, r = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)))
    assert rc == 0
    write(pc.server / "livingworld" / "old.py", "edited after install\n")
    rc, out = undo(pc, r.backup)
    assert rc == 1 and "SKIPPED" in out and "old.py" in out
    assert (pc.server / "livingworld" / "old.py").read_text() == "edited after install\n"
    assert not (pc.server / "livingworld" / "added.py").exists()
    rc, out = undo(pc, r.backup, force=True)
    assert (pc.server / "livingworld" / "old.py").read_text() == "OLD\n"


def test_rollback_restore_db_keeps_a_copy_of_the_current_one(pc):
    rc, out, r = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)))
    assert rc == 0
    live = pc.db_dir / "World1.sqlite"
    c = sqlite3.connect(live)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("INSERT INTO a VALUES(99)")
    c.commit()
    c.close()
    rc, out = undo(pc, r.backup, restore_db=True)
    assert rc == 0, out
    assert sqlite3.connect(live).execute("SELECT COUNT(*) FROM a").fetchone()[0] == 2
    kept = list(r.backup.glob("db-before-rollback-*/World1.sqlite"))
    assert kept and sqlite3.connect(kept[0]).execute("SELECT COUNT(*) FROM a").fetchone()[0] == 3


def test_rollback_refuses_while_game_runs(pc):
    rc, out, r = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)))
    log = L.Log(quiet=True)
    rc = rollback.rollback(r.backup, L.load_config(overrides=pc.cfg), log, processes=["skyrimvr.exe"],
                           port_check=lambda p: False)
    assert rc == 2 and (pc.server / "livingworld" / "old.py").read_text() == "NEW\n"


def test_unconfirmed_install_changes_nothing(pc):
    before = tree_snapshot(pc.server)
    rc, out, _ = go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)), confirm=False)
    assert rc == 2 and "Not confirmed" in out
    assert tree_snapshot(pc.server) == before


# ------------------------------------------------------------------------------------------ real migrations
def test_dry_run_with_the_real_migrations(tmp_path):
    """Builds a DB at an older schema with this repo's own migrations, then dry-runs the rest."""
    import migrate_check
    sys.path.insert(0, str(REPO))
    from livingworld.store import world_store
    files = world_store._migration_files()
    newest = files[-1][0]
    db = tmp_path / "w.sqlite"
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("PRAGMA foreign_keys = ON")
    cut = files[-3][0]
    for v, sql in files:
        if v >= cut:
            break
        c.executescript(f"BEGIN;\n{sql}\nCOMMIT;")
    c.close()
    before = L.schema_version(db)
    assert 0 < before < newest
    res = migrate_check.check(str(REPO), str(db))
    assert res["ok"], res
    assert res["before"] == before and res["after"] == newest and res["integrity"] == "ok"


def test_python_tools_named_like_main_are_not_mistaken_for_the_server(pc):
    cfg = L.load_config(overrides=pc.cfg)
    assert not L.blockers(cfg, ["python.exe c:\\tools\\mantella\\domain.py"], lambda p: False)
    assert L.blockers(cfg, ['python.exe "d:\\moddingtools\\mantellaforks\\venv\\python.exe" main.py'],
                      lambda p: False)


def test_auto_takes_the_commit_from_the_matching_download(pc, monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    me = new_me(pc)
    z = home / "Downloads" / "MantellaExtension-main.zip"
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("MantellaExtension-main/livingworld/integration.py", (me / "livingworld" / "integration.py").read_bytes())
        zf.comment = b"b" * 40
    cfg = L.load_config(overrides=pc.cfg)
    assert install.commit_of_matching_zip(cfg, me) == "b" * 40
    (me / "livingworld" / "integration.py").write_text("changed")
    assert install.commit_of_matching_zip(cfg, me) is None


def test_refuses_the_installed_folder_as_the_download(pc):
    rc, out, _ = go(pc, "--me", str(pc.server), "--accept-unknown")
    assert rc == 2 and "installed server folder" in out


def test_old_work_folders_are_pruned(pc):
    work = Path(pc.cfg["work_dir"])
    for i in range(8):
        (work / f"2026010{i}-000000").mkdir(parents=True)
    go(pc, "--me", str(new_me(pc)), "--baseline-me", str(baseline(pc)), "--plan")
    assert len([d for d in work.iterdir() if d.is_dir()]) == 6   # 5 kept + this run


def test_spell_zip_extracts_only_the_script_sources(tmp_path):
    """Windows without long paths fails on Spriggit_data under a 40-character commit folder."""
    z = tmp_path / "Mantella-Spell-abc.zip"
    top = "Mantella-Spell-" + "c" * 40
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(f"{top}/Scripts/Source/A.psc", "Scriptname A")
        zf.writestr(f"{top}/Scripts/Source/Sub/B.psc", "Scriptname B")
        zf.writestr(f"{top}/Scripts/A.pex", "pex")
        zf.writestr(f"{top}/Spriggit_data/DialogTopics/" + "x" * 200 + ".yaml", "deep")
        zf.writestr(f"{top}/Tools/LWDiary/build.ps1", "ps")
    src = L.open_source(str(z), tmp_path / "work", "spell", "Scripts/Source", only="Scripts/Source")
    assert src.commit == "c" * 40
    files = sorted(p.relative_to(src.root).as_posix() for p in src.root.rglob("*") if p.is_file())
    assert files == ["Scripts/Source/A.psc", "Scripts/Source/Sub/B.psc"]
