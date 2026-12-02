"""Read-only: list the named places in the installed game, for the grounding gazetteer (``gazetteer.py``).

Usage:  python -m livingworld.grounding.extract_places "<Skyrim Data folder>" "<plugins.txt>" [output.json]

Reads the base masters (Skyrim, Update, Dawnguard, HearthFires, Dragonborn, SkyrimVR, those present) and every
active plugin in ``plugins.txt`` (lines starting with ``*``), in load order, with their English .STRINGS files when
a plugin is localized. Writes only the output file (default: ``places_installed.json`` next to this script's
``data`` folder). Nothing in the game folder is changed.

What counts as a place:
- a location record (LCTN) with a name: its kind comes from its LocType keywords, its town and hold from its parent
  chain (PNAM), so "The Ragged Flagon" -> the Ratway -> Riften -> The Rift;
- a named interior cell (CELL with FULL and the interior flag): mod houses and shops often add only a cell; its town
  comes from the cell's location (XLCN) when it has one;
- a map marker (REFR with XMRK) with a name.

A later plugin's edit of the same record wins, as in the game. Mod-added places are the reason this exists: a vanilla
list cannot know them.
"""
from __future__ import annotations

import json
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

BASE_MASTERS = ["Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm", "SkyrimVR.esm"]
WANTED = {b"LCTN", b"KYWD", b"CELL", b"REFR"}
COMPRESSED = 0x00040000
LOCALIZED = 0x80

# LocType keyword editor ids -> gazetteer kind (first match in this order wins)
KIND_BY_KEYWORD = [
    ("LocTypeHold", "hold"), ("LocTypeCity", "city"), ("LocTypeTown", "town"), ("LocTypeSettlement", "village"),
    ("LocTypeInn", "inn"), ("LocTypeStore", "shop"), ("LocTypeCastle", "castle"), ("LocTypeJail", "jail"),
    ("LocTypeTemple", "temple"), ("LocTypeGuild", "guild"), ("LocTypePlayerHouse", "home"), ("LocTypeHouse", "home"),
    ("LocTypeDwelling", "home"), ("LocTypeMine", "mine"), ("LocTypeFarm", "farm"), ("LocTypeLumberMill", "mill"),
    ("LocTypeMilitaryFort", "fort"), ("LocTypeMilitaryCamp", "camp"), ("LocTypeBanditCamp", "camp"),
    ("LocTypeGiantCamp", "camp"), ("LocTypeForswornCamp", "camp"), ("LocTypeOrcStronghold", "village"),
    ("LocTypeDungeon", "dungeon"), ("LocTypeClearable", "dungeon"),
]
SETTLEMENT_KINDS = {"city", "town", "village"}


def load_strings(path: Path) -> dict[int, str]:
    try:
        d = path.read_bytes()
    except OSError:
        return {}
    n, _ = struct.unpack_from("<II", d, 0)
    base, out = 8 + n * 8, {}
    for i in range(n):
        sid, off = struct.unpack_from("<II", d, 8 + i * 8)
        s = base + off
        out[sid] = d[s:d.index(b"\0", s)].decode("cp1252", "replace")
    return out


def subrecords(data: bytes):
    i, big = 0, None
    while i + 6 <= len(data):
        t = data[i:i + 4]
        size = struct.unpack_from("<H", data, i + 4)[0]
        i += 6
        if t == b"XXXX":
            big = struct.unpack_from("<I", data, i)[0]
            i += size
            continue
        if big is not None:
            size, big = big, None
        yield t, data[i:i + size]
        i += size


def records(d: bytes, start: int, end: int):
    """(type, form id, flags, body) of every record of a WANTED type, groups walked recursively."""
    i = start
    while i < end:
        t = d[i:i + 4]
        if t == b"GRUP":
            size = struct.unpack_from("<I", d, i + 4)[0]
            label = d[i + 8:i + 12]
            gtype = struct.unpack_from("<i", d, i + 12)[0]
            # top-level groups of types we never read are skipped whole (fast)
            if gtype == 0 and label not in WANTED and label not in (b"WRLD",):
                i += size
                continue
            yield from records(d, i + 24, i + size)
            i += size
            continue
        dsize, flags, fid = struct.unpack_from("<III", d, i + 4)
        if t in WANTED:
            body = d[i + 24:i + 24 + dsize]
            if flags & COMPRESSED:
                try:
                    body = zlib.decompress(body[4:])
                except zlib.error:
                    body = b""
            yield t, fid, flags, body
        i += 24 + dsize


@dataclass
class Plugin:
    name: str
    masters: list[str]
    localized: bool
    strings: dict[int, str] = field(default_factory=dict)

    def owner(self, fid: int) -> str:
        index = fid >> 24
        files = self.masters + [self.name]
        return files[index] if index < len(files) else self.name

    def key(self, fid: int) -> tuple[str, int]:
        return self.owner(fid).lower(), fid & 0xFFFFFF

    def text(self, value: bytes) -> str | None:
        if self.localized and len(value) == 4:
            return self.strings.get(struct.unpack_from("<I", value)[0])
        return value.rstrip(b"\0").decode("cp1252", "replace") or None


def read_header(d: bytes, name: str) -> tuple[Plugin, int]:
    header_size = struct.unpack_from("<I", d, 4)[0]
    flags = struct.unpack_from("<I", d, 8)[0]
    masters = [v.rstrip(b"\0").decode("ascii", "replace") for t, v in subrecords(d[24:24 + header_size]) if t == b"MAST"]
    return Plugin(name, masters, bool(flags & LOCALIZED)), 24 + header_size


class Scan:
    """Everything read from the plugins so far; later plugins overwrite earlier records with the same key."""

    def __init__(self) -> None:
        self.keywords: dict[tuple[str, int], str] = {}
        self.locations: dict[tuple[str, int], dict] = {}
        self.cells: dict[tuple[str, int], dict] = {}
        self.markers: dict[tuple[str, int], dict] = {}

    def read(self, data: bytes, name: str, strings: dict[int, str] | None = None) -> None:
        plugin, start = read_header(data, name)
        plugin.strings = strings or {}
        for t, fid, flags, body in records(data, start, len(data)):
            key = plugin.key(fid)
            subs = list(subrecords(body))
            if t == b"KYWD":
                edid = next((v.rstrip(b"\0").decode("ascii", "replace") for s, v in subs if s == b"EDID"), "")
                self.keywords[key] = edid
            elif t == b"LCTN":
                full = next((plugin.text(v) for s, v in subs if s == b"FULL"), None)
                parent = next((plugin.key(struct.unpack_from("<I", v)[0]) for s, v in subs if s == b"PNAM" and len(v) >= 4), None)
                kwda = next((v for s, v in subs if s == b"KWDA"), b"")
                kws = [plugin.key(struct.unpack_from("<I", kwda, j)[0]) for j in range(0, len(kwda) - 3, 4)]
                self.locations[key] = {"name": full, "parent": parent, "keywords": kws, "plugin": key[0], "form": key[1],
                                       "plugin_name": plugin.owner(fid)}
            elif t == b"CELL":
                full = next((plugin.text(v) for s, v in subs if s == b"FULL"), None)
                data_ = next((v for s, v in subs if s == b"DATA"), b"")
                interior = bool(data_ and data_[0] & 0x01)
                loc = next((plugin.key(struct.unpack_from("<I", v)[0]) for s, v in subs if s == b"XLCN" and len(v) >= 4), None)
                if full and interior:
                    self.cells[key] = {"name": full, "location": loc, "plugin_name": plugin.owner(fid), "form": key[1]}
                elif key in self.cells and not full:
                    pass   # an edit without a name keeps the earlier one
            elif t == b"REFR":
                in_marker = False
                for s, v in subs:
                    if s == b"XMRK":
                        in_marker = True
                    elif in_marker and s == b"FULL":
                        name_ = plugin.text(v)
                        if name_:
                            self.markers[key] = {"name": name_, "plugin_name": plugin.owner(fid), "form": key[1]}
                        break

    # ---- results ----
    def kind_of(self, loc: dict) -> str:
        names = {self.keywords.get(k, "") for k in loc.get("keywords", [])}
        for edid, kind in KIND_BY_KEYWORD:
            if edid in names:
                return kind
        return "place"

    def chain(self, key) -> list[dict]:
        out, seen = [], set()
        while key is not None and key in self.locations and key not in seen:
            seen.add(key)
            loc = self.locations[key]
            out.append(loc)
            key = loc.get("parent")
        return out

    def where(self, key) -> tuple[str | None, str | None]:
        """(settlement, hold) of a location, from its parent chain (the location itself counts)."""
        settlement = hold = None
        for loc in self.chain(key):
            kind = self.kind_of(loc)
            if settlement is None and kind in SETTLEMENT_KINDS and loc.get("name"):
                settlement = loc["name"]
            if hold is None and kind == "hold" and loc.get("name"):
                hold = loc["name"]
        return settlement, hold

    def places(self) -> list[dict]:
        out: dict[tuple[str, str | None], dict] = {}

        def add(name, kind, settlement, hold, plugin, form, source):
            if not name or len(name.strip()) < 3:
                return
            entry = {"name": name.strip(), "kind": kind, "settlement": settlement, "hold": hold,
                     "plugin": plugin, "form_id": f"0x{form:08X}", "source": source}
            k = (entry["name"].lower(), settlement)
            if k not in out or out[k]["kind"] in ("place", "marker"):
                out[k] = entry

        for key, loc in self.locations.items():
            settlement, hold = self.where(key)
            kind = self.kind_of(loc)
            if kind in SETTLEMENT_KINDS and settlement == loc.get("name"):
                settlement = loc.get("name")
            add(loc.get("name"), kind, settlement, hold, loc["plugin_name"], loc["form"], "location")
        for cell in self.cells.values():
            settlement, hold = self.where(cell.get("location"))
            kind = self.kind_of(self.locations[cell["location"]]) if cell.get("location") in self.locations else "place"
            add(cell["name"], kind if kind not in SETTLEMENT_KINDS else "place", settlement, hold, cell["plugin_name"],
                cell["form"], "cell")
        for marker in self.markers.values():
            add(marker["name"], "marker", None, None, marker["plugin_name"], marker["form"], "marker")
        return sorted(out.values(), key=lambda e: (e["name"].lower(), e["settlement"] or ""))


def load_order(plugins_txt: Path | None, data: Path) -> list[str]:
    order = [m for m in BASE_MASTERS if (data / m).exists()]
    if plugins_txt is not None:
        try:
            lines = plugins_txt.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            line = line.strip()
            if line.startswith("*") and line[1:] not in order:
                order.append(line[1:])
    return order


def scan(data_dir: str, plugins_txt: str | None = None) -> tuple[list[dict], list[str]]:
    data = Path(data_dir)
    s, skipped = Scan(), []
    for name in load_order(Path(plugins_txt) if plugins_txt else None, data):
        path = data / name
        try:
            raw = path.read_bytes()
        except OSError:
            skipped.append(name)
            continue
        strings = load_strings(data / "Strings" / (Path(name).stem + "_ENGLISH.STRINGS"))
        try:
            s.read(raw, name, strings)
        except (struct.error, ValueError, IndexError):
            skipped.append(name)
    return s.places(), skipped


def main(data_dir: str, plugins_txt: str | None = None, out_path: str | None = None) -> int:
    places, skipped = scan(data_dir, plugins_txt)
    target = Path(out_path) if out_path else Path(__file__).parent / "data" / "places_installed.json"
    target.write_text(json.dumps({"places": places, "skipped": skipped}, indent=1, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    print(f"{len(places)} places written to {target}" + (f"; could not read {', '.join(skipped)}" if skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
