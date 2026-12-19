"""Core of the one-step Living World install for the play PC (see README.md in this folder).

Standard library only, so it runs under the PC's portable Python without installing anything.
Everything that touches the machine (process list, compiler, python) goes through small functions
the tests replace.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "config.default.json"
JOURNAL_NAME = "rollback.json"
SERVER_MANIFEST = "server-manifest.json"
SPELL_MANIFEST = "spell-manifest.json"

# Never copied, compared or removed in the server folder.
EXCLUDE_DIRS = {".git", "__pycache__", ".pytest_cache", "venv", ".venv", "node_modules", ".mypy_cache",
                ".lw_install"}
EXCLUDE_FILES = ["*.pyc", "*.pyo", "GPT_SECRET_KEY.txt", "VERSION.txt", "*.log", "Thumbs.db", "desktop.ini"]
SHA40 = re.compile(r"[0-9a-f]{40}")


class InstallError(RuntimeError):
    """Stops the run with a message; nothing after the failing step happens."""


# --------------------------------------------------------------------------------------------- config
_PCT = re.compile(r"%([A-Za-z_][A-Za-z0-9_()]*)%")


def expand(p: str | None) -> str | None:
    """%VAR% (Windows style, on any OS) and ~ expansion; an unset %VAR% is left as written."""
    if p is None:
        return None
    p = _PCT.sub(lambda m: os.environ.get(m.group(1), m.group(0)), p)
    return os.path.expanduser(p)


def load_config(path: str | None = None, overrides: dict | None = None) -> dict:
    cfg = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    extra = None
    if path:
        extra = Path(path)
    else:
        candidate = Path(expand(cfg["state_dir"])) / "install_config.json"
        if candidate.is_file():
            extra = candidate
    if extra is not None:
        cfg.update(json.loads(extra.read_text(encoding="utf-8")))
    if overrides:
        cfg.update(overrides)
    out = {}
    for k, v in cfg.items():
        if k.startswith("_"):
            continue
        if isinstance(v, str):
            out[k] = expand(v)
        elif isinstance(v, list):
            out[k] = [expand(x) if isinstance(x, str) else x for x in v]
        else:
            out[k] = v
    return out


# --------------------------------------------------------------------------------------------- output
class Log:
    """Prints and keeps every line so the run report can be saved next to the backup."""

    def __init__(self, quiet: bool = False) -> None:
        self.lines: list[str] = []
        self.quiet = quiet

    def __call__(self, msg: str = "") -> None:
        self.lines.append(msg)
        if not self.quiet:
            try:
                print(msg, flush=True)
            except UnicodeEncodeError:
                print(msg.encode("ascii", "replace").decode(), flush=True)

    def head(self, msg: str) -> None:
        self("")
        self(f"== {msg}")

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------------- hashing
def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha_text(path: Path) -> str:
    """Hash of a Papyrus source with line endings and a BOM ignored (staging copies may be CRLF)."""
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return sha_bytes(data.replace(b"\r\n", b"\n").rstrip(b"\n") + b"\n")


def excluded(rel: str) -> bool:
    parts = rel.split("/")
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in EXCLUDE_FILES)


def tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            if excluded(rel) or not full.is_file():
                continue
            out[rel] = sha_file(full)
    return out


# --------------------------------------------------------------------------------------------- sources
@dataclass
class Source:
    root: Path
    commit: str | None
    label: str


def _safe_extract(zf: zipfile.ZipFile, dest: Path, only: str | None = None) -> None:
    """Extract, refusing entries that escape ``dest``. ``only`` limits it to one subtree (relative to the
    archive's top folder): Windows without long paths cannot hold deep files such as Mantella-Spell's
    Spriggit_data under a 40-character commit folder, and the installer never needs them."""
    dest = dest.resolve()
    members = []
    for info in zf.infolist():
        target = (dest / info.filename).resolve()
        if target != dest and dest not in target.parents:
            raise InstallError(f"zip entry escapes the folder: {info.filename}")
        if only is not None:
            parts = info.filename.split("/", 1)
            inner = parts[1] if len(parts) > 1 else ""
            if not (inner.startswith(only.rstrip("/") + "/") or (only + "/").startswith(inner) and info.is_dir()):
                continue
        members.append(info)
    zf.extractall(dest, members)


def open_source(path: str, work: Path, name: str, marker: str, only: str | None = None) -> Source:
    """A GitHub 'Download ZIP' archive or an already-extracted folder. ``marker`` is a relative path
    that must exist in the project root (finds the root inside the zip's single top folder)."""
    p = Path(path).resolve()
    commit = None
    if p.is_file() and zipfile.is_zipfile(p):
        dest = work / name
        if dest.exists():
            shutil.rmtree(dest, onerror=_force_remove)
        dest.mkdir(parents=True)
        with zipfile.ZipFile(p) as zf:
            comment = zf.comment.decode("ascii", "ignore").strip()
            if SHA40.fullmatch(comment):
                commit = comment  # GitHub writes the commit id as the archive comment
            _safe_extract(zf, dest, only)
        root = _find_root(dest, marker)
    elif p.is_dir():
        root = _find_root(p, marker)
    else:
        raise InstallError(f"{name}: not a zip or folder: {path}")
    if commit is None:
        m = SHA40.search(root.name)
        commit = m.group(0) if m else None
    return Source(root=root, commit=commit, label=f"{p.name}" + (f" @ {commit[:7]}" if commit else ""))


def _find_root(base: Path, marker: str) -> Path:
    if (base / marker).exists():
        return base
    subs = [d for d in base.iterdir() if d.is_dir()]
    for d in subs:
        if (d / marker).exists():
            return d
    raise InstallError(f"{base}: no project folder with {marker} inside")


# --------------------------------------------------------------------------------------------- processes
def running_processes() -> list[str]:
    """Image names and command lines of running processes (lower case)."""
    if os.name == "nt":
        cmd = ["powershell", "-NoProfile", "-Command",
               "Get-CimInstance Win32_Process | ForEach-Object { $_.Name + ' ' + $_.CommandLine }"]
    else:
        cmd = ["ps", "-eo", "comm=,args="]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
    except Exception as exc:  # noqa: BLE001
        raise InstallError(f"could not list running processes ({exc}); refusing to continue") from exc
    return [line.strip().lower() for line in out.splitlines() if line.strip()]


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


_MAIN_PY = re.compile(r'(^|[\s\\/"])main\.py\b')


def blockers(cfg: dict, processes: list[str] | None = None, port_check=port_open) -> list[str]:
    procs = running_processes() if processes is None else processes
    found = []
    for name in cfg.get("blocking_processes", []):
        n = name.lower()
        for line in procs:
            first = line.split(" ", 1)[0]
            if first == n or first == n.removesuffix(".exe"):
                found.append(f"{name} is running")
                break
    server = (cfg.get("server_dir") or "").lower()
    for line in procs:
        if "python" in line.split(" ", 1)[0] and _MAIN_PY.search(line) and (not server or server in line
                                                                              or "mantella" in line):
            found.append(f"Mantella server (python main.py) is running: {line[:160]}")
            break
    port = cfg.get("server_port")
    if port and port_check(int(port)):
        found.append(f"something is listening on port {port} (the Mantella server)")
    return found


# --------------------------------------------------------------------------------------------- plans
ADD, UPDATE, SAME, CONFLICT, UNKNOWN, REMOVE, KEPT, LOCAL, PEX = (
    "add", "update", "same", "conflict", "unknown", "remove", "kept", "local", "pex-missing")


@dataclass
class Item:
    rel: str
    action: str
    note: str = ""
    overwrote_local: bool = False


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    base_source: str = "none"

    def by(self, *actions: str) -> list[Item]:
        return [i for i in self.items if i.action in actions]


def classify(cur: str | None, new: str | None, base: str | None, base_known: bool) -> str | None:
    if new is not None:
        if cur == new:
            return SAME
        if cur is None:
            return ADD
        if not base_known:
            return UNKNOWN
        if base is not None and cur == base:
            return UPDATE
        return CONFLICT
    if cur is None:
        return None
    if base_known and base is not None:
        return REMOVE if cur == base else KEPT
    return LOCAL


def plan_server(new: dict[str, str], cur: dict[str, str], base: dict[str, str] | None,
                base_source: str) -> Plan:
    plan = Plan(base_source=base_source)
    for rel in sorted(set(new) | set(cur) | set(base or {})):
        action = classify(cur.get(rel), new.get(rel), (base or {}).get(rel), base is not None)
        if action is None:
            continue
        note = ""
        if action == CONFLICT:
            note = "changed on this PC since the last install" if (base or {}).get(rel) else \
                "exists on this PC only and differs from the new file"
        elif action == UNKNOWN:
            note = "differs, and there is no record of what was installed before"
        elif action == KEPT:
            note = "removed upstream but changed on this PC: left in place"
        plan.items.append(Item(rel, action, note))
    return plan


def psc_hashes(folder: Path) -> dict[str, str]:
    out = {}
    if folder.is_dir():
        for f in sorted(folder.iterdir()):
            if f.is_file() and f.suffix.lower() == ".psc":
                out[f.name] = sha_text(f)
    return out


def _staging_names(folder: Path) -> dict[str, Path]:
    """Case-insensitive lookup (Windows paths) of the files in a folder."""
    if not folder.is_dir():
        return {}
    return {f.name.lower(): f for f in folder.iterdir() if f.is_file()}


def plan_spell(new_src: Path, staging_scripts: Path, base: dict[str, str] | None, base_source: str,
               compile_all: bool = False) -> Plan:
    new = psc_hashes(new_src)
    staged_src = _staging_names(staging_scripts / "Source")
    staged_pex = _staging_names(staging_scripts)
    base_l = {k.lower(): v for k, v in (base or {}).items()} if base is not None else None
    plan = Plan(base_source=base_source)
    for name, h in new.items():
        cur_path = staged_src.get(name.lower())
        cur = sha_text(cur_path) if cur_path else None
        action = classify(cur, h, (base_l or {}).get(name.lower()), base_l is not None)
        note = ""
        if action == SAME:
            pex = Path(name).with_suffix(".pex").name.lower()
            if pex not in staged_pex:
                action, note = PEX, "source matches but the compiled .pex is missing"
            elif compile_all:
                action, note = UPDATE, "recompile requested"
        elif action == CONFLICT:
            note = "installed source was changed on this PC since the last install"
        elif action == UNKNOWN:
            note = "installed source differs, and there is no record of what was installed before"
        plan.items.append(Item(name, action, note))
    return plan


# --------------------------------------------------------------------------------------------- manifests
def read_manifest(state_dir: Path, name: str) -> dict | None:
    p = state_dir / name
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def write_manifest(state_dir: Path, name: str, commit: str | None, files: dict[str, str]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    data = {"commit": commit, "written": now_iso(), "files": files}
    tmp = state_dir / (name + ".partial")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_dir / name)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# --------------------------------------------------------------------------------------------- file ops
def _force_remove(func, path, _exc) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def write_in_place(src: Path, dst: Path) -> None:
    """Overwrite ``dst`` with ``src``'s bytes without replacing the file, so a Vortex hardlink between
    the staging copy and the Data copy stays one file."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    if dst.exists() and not os.access(dst, os.W_OK):
        os.chmod(dst, stat.S_IWRITE)
    with open(dst, "wb") as f:
        f.write(data)
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass


def copy_verified(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    h = sha_file(src)
    if sha_file(dst) != h:
        raise InstallError(f"copy did not verify: {src} -> {dst}")
    return h


def same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def link_or_copy(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


# --------------------------------------------------------------------------------------------- databases
def sqlite_copy(src: Path, dst: Path) -> None:
    """Consistent copy through SQLite's backup API (includes what is still in the -wal file)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    s = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    try:
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def integrity(path: Path) -> str:
    c = sqlite3.connect(path)
    try:
        return "; ".join(r[0] for r in c.execute("PRAGMA integrity_check"))
    finally:
        c.close()


def schema_version(path: Path) -> int:
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone():
            return 0
        return c.execute("SELECT COALESCE(MAX(version),0) FROM schema_version").fetchone()[0]
    finally:
        c.close()


def world_dbs(db_dir: Path) -> list[Path]:
    if not db_dir.is_dir():
        return []
    return sorted(p for p in db_dir.iterdir() if p.is_file() and p.suffix.lower() == ".sqlite")


def restore_db(copy: Path, live: Path) -> None:
    """Write a backup copy back over a live database through the backup API (handles its -wal)."""
    s = sqlite3.connect(copy)
    try:
        d = sqlite3.connect(live)
        try:
            s.backup(d)
            d.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            d.close()
    finally:
        s.close()


# --------------------------------------------------------------------------------------------- journal
class Journal:
    """rollback.json in the backup folder, rewritten after every change, so a run that stops half way
    can still be rolled back."""

    def __init__(self, backup: Path, meta: dict) -> None:
        self.path = backup / JOURNAL_NAME
        self.data = {"meta": meta, "status": "started", "server": [], "scripts": [], "dbs": [],
                     "files": [], "manifests": {}}
        self.save()

    def add(self, section: str, entry: dict) -> None:
        self.data[section].append(entry)
        self.save()

    def set(self, key: str, value) -> None:
        self.data[key] = value
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".partial")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)


def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None, timeout: int = 900):
    if cmd and cmd[0].lower().endswith(".py"):
        cmd = [sys.executable] + cmd
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                          errors="replace")
