# One-step Living World install (play PC)

`install.py` installs a MantellaExtension download (server) and a Mantella-Spell download (Papyrus
scripts) on the play PC in one run, with a full backup and a `rollback.py` that undoes it. It needs no
git: it works from GitHub's **Code > Download ZIP** archives. Standard library only, so the server's own
venv Python runs it.

## Quick use

1. Close Skyrim VR and the Mantella server window.
2. Download both repos as zips from GitHub (`main` branch): `MantellaExtension-main.zip` and
   `Mantella-Spell-main.zip`. Leave them in Downloads (or put them in `<forks_dir>\incoming`).
3. Extract `MantellaExtension-main.zip` anywhere (not over the installed server).
4. In the extracted folder, run `tools\pc_install\Install-LivingWorld.bat --plan` first. It reports what
   would change and changes nothing.
5. Run `tools\pc_install\Install-LivingWorld.bat`. It shows the same report and asks for `YES`.

Undo the newest install: `tools\pc_install\Rollback-LivingWorld.bat` (add `--restore-db` to also put
the world databases back; this loses any play since the install).

The `.bat` files use the venv Python from `config.default.json` and pass `--auto`. That takes the
extracted folder the bat is in as the server download. It takes the newest `Mantella-Spell*.zip` in
Downloads or `incoming` as the scripts download, and reads the commit id from the matching
`MantellaExtension*.zip`.

## What a run does

| Step | What | Changes the PC? |
|---|---|---|
| 1 | Refuse if `SkyrimVR.exe`, `Mantella.exe` or a `python ... main.py` Mantella server is running, or port 4999 answers | no |
| 2 | Compare every server file with the installed one (see "Compare first") | no |
| 3 | Compare every `Scripts\Source\*.psc` with the Vortex staging copy (line endings ignored) | no |
| 4 | **Migration dry run**: copy each world DB (`*.sqlite` in the Living World data folder) with SQLite's backup API, migrate the copy with the new code, then check: `integrity_check` ok, schema at the newest migration, no table lost rows | no (copies in the work folder) |
| 5 | Compile the changed / new scripts (plus any whose `.pex` is missing) into the work folder; 0 errors required | no |
| - | `--plan` stops here and lists every problem it found | |
| 6 | Back up the server tree, every world DB (backup API + `integrity_check`), `plugins.txt`, `loadorder.txt`, the launcher `.bat`, Mantella `config.ini`, `VERSION.txt`, and the staging + Data copies of each script that will change | backup folder only |
| 7 | Copy server files, remove files deleted upstream, write scripts into staging. Each step is written to `rollback.json` first | yes |
| 8 | Verify file hashes and the Data `.pex` copies, run an import check and `pytest tests/livingworld` (if pytest is in the venv). Then write the install record and add a line to `VERSION.txt` | yes |

Any failure in steps 1-5 stops the run before anything is changed. The databases themselves are not
migrated by the install: the server migrates them on its next start, after its own pre-migration copy.

Exit codes: `0` done or plan clean, `2` stopped (nothing or only journalled changes made), `3`
installed but verification failed (look at the output, then run rollback if needed).

## Compare first: local changes are never overwritten silently

Every install writes an **install record** (`<state_dir>\server-manifest.json` and
`spell-manifest.json`): the hash of every file it installed. The next run compares three versions of
each file: the record, the file now on the PC, and the download.

- PC file equals the record: it is **updated** (or **removed** if upstream deleted it).
- PC file differs from the record: it is a **conflict** (changed on this PC). The run stops, unless
  you pass `--skip-conflicts` (keep the PC version, install the rest; it stays a conflict next time)
  or `--overwrite-conflicts` (take the new one; the PC copy is kept in `backup\conflicts`).
- Files that are on the PC and in neither the record nor the download (local-only tools, notes) are
  left alone and listed.
- Never compared or touched: `GPT_SECRET_KEY.txt`, `VERSION.txt`, `venv`, `__pycache__`, `*.pyc`, logs.

**First run (no record yet).** Nothing can tell an old version from a hand change. So pass the zip of
the version that is installed now, and the tool compares against that:

```
install.py --auto --baseline-me MantellaExtension-<installed sha>.zip --baseline-spell Mantella-Spell-<installed sha>.zip --plan
```

The download for a commit is `https://github.com/<owner>/<repo>/archive/<sha>.zip`.
`--accept-unknown` takes the new version of every differing file instead (only if the PC has no hand
changes). A run where the PC already matches the download just writes the record.

## Rollback

`rollback.py <backup folder>` or `rollback.py --latest`:

- deletes server files the install added, restores replaced or removed ones from `server-tree`;
- writes scripts back in place, so a Vortex hardlink between staging and Data stays one file, and
  deletes Data links it created;
- restores `VERSION.txt` and the previous install record;
- `--restore-db`: copies the current DBs to `db-before-rollback-<time>` first, then writes the backup
  back through the backup API.

A file that changed again after the install (a Vortex redeploy, a hand edit) is skipped and reported.
`--force` restores it anyway. Rollback refuses while the game or server runs, like the install.

## Options

| Option | Meaning |
|---|---|
| `--me PATH`, `--spell PATH` | zip or extracted folder (instead of `--auto`) |
| `--plan` | report only (steps 1-5) |
| `--yes` | don't ask before installing (for remote sessions) |
| `--baseline-me`, `--baseline-spell` | the version installed now, for a first run without a record |
| `--skip-conflicts`, `--overwrite-conflicts`, `--accept-unknown` | see above |
| `--compile-all` | recompile every script |
| `--no-compile` | server only |
| `--skip-tests` | skip the pytest run in step 8 |
| `--note TEXT` | added to the `VERSION.txt` line |
| `--config FILE` | JSON with path overrides |

## Paths

`config.default.json` holds the play PC's paths. `%VAR%` is expanded, e.g. `%OneDrive%` and
`%LOCALAPPDATA%`. To change one without editing the repo copy, put an `install_config.json` with just
those keys in the state folder, or pass `--config`. `papyrus_imports` is the compiler import list
(the new `Scripts\Source` is always first). A missing import folder is reported and skipped.

## Not handled

- Companion plugins under Mantella-Spell `Tools\*` (`.esp` + their scripts): they need Spriggit and
  Vortex, so build them with their own `build.ps1`.
- Vortex deploys. Script files are written into the Vortex staging folder and Data, the same as
  earlier hand installs.
- Launcher feature flags. New `MANTELLA_LW_*` switches are still set by hand in the launcher.
- `pip install`. If `requirements.txt` changed, the run says so; update the venv by hand.

## Tests

`tests/tools/test_pc_install.py` builds a fake PC in a temp folder: a server tree, Vortex staging with
a Data hardlink, a world DB, and a fake Papyrus compiler. It covers plan, install, conflicts, a
compile error, a failing or row-deleting migration, the running-game refusal, and rollback (with and
without `--restore-db`). It also runs a dry run over this repo's real migrations.
