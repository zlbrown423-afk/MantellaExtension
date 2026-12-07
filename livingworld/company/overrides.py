"""Mantella character overrides for the ten soldiers, so Mantella knows each man by name, bio and voice.

    python -m livingworld.company.overrides --out "<Documents>/My Games/Mantella/data/Skyrim/character_overrides"
        [--dry-run]

Writes one ``WhiterunCompany_<Name>.json`` per soldier (Mantella adds them as new characters: they are not in its
character list). An existing file is left alone unless ``--force`` is given. Their bio holds only what never changes;
everything that happens to them reaches the prompt through Living World (company/prompts.py).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from livingworld.company import config


def override(s: config.Soldier) -> dict[str, str]:
    c = config.company()
    bio = (f"{s.name} is a {s.race} soldier, one of the ten men of the {c.name} of the Plains Wardens in Whiterun, "
           f"formerly of {s.side}. By nature he is {s.archetype}. He serves in Whiterun guard armour and wears a "
           f"{s.ring} identification ring: silver for the five men who came from the Legion, gold for the five who came "
           f"from the Stormcloaks. The ring marks where a man came from, not where his loyalty lies now.")
    return {"name": s.name, "voice_model": s.voice, "skyrim_voice_folder": s.voice, "bio": bio, "race": s.race,
            "gender": "Male", "species": "Human", "base_id": s.base_id[-6:], "ref_id": "",
            "notes": "Living World: The First Ten (PlainsWardensCompany.esp)"}


def file_name(s: config.Soldier) -> str:
    return "WhiterunCompany_" + s.name.replace(" ", "").replace("-", "") + ".json"


def write(folder: Path, *, force: bool = False, dry_run: bool = False) -> list[str]:
    out = []
    for s in config.company().soldiers:
        path = folder / file_name(s)
        if path.exists() and not force:
            out.append(f"kept {path.name}")
            continue
        if not dry_run:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(override(s), indent=2) + "\n", encoding="utf-8")
        out.append(f"{'would write' if dry_run else 'wrote'} {path.name}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    for line in write(a.out, force=a.force, dry_run=a.dry_run):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
