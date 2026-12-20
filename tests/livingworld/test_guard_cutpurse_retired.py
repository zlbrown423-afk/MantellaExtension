"""The cutpurse (market_theft) is out of guard duty (user 2026-12-19: "delete the cut purse out of the guard duty").

It is never rolled or handed out; one already open is withdrawn on the next conversation, and a cutpurse duty
already in hand is stood down as done, with no merit, no reprimand, no arrest news and no sore complainant.
The other incidents (brawl, road bandits, camp raids) are unchanged. MANTELLA_LW_GUARD_REVIVE=market_theft
brings it back.
"""
import json

from livingworld.guard import incident as INC, orgs as O, store as S
from livingworld.store.world_store import WorldStore

from tests.livingworld.test_guard import DAY, db_path, living_world_inline, npc_id, open_db, service  # noqa: F401
from tests.livingworld.test_guard_complainant import townsperson
from tests.livingworld.test_guard_duty import duties, enlisted, talk, whiterun_guard

WHITERUN = O.by_key("whiterun_guard")
REVIVE = "MANTELLA_LW_GUARD_REVIVE"


def cutpurse():
    return next(k for k in INC.kinds("whiterun_guard") if k.key == "market_theft")


def incidents(work_dir, key=None):
    rows = open_db(work_dir).execute("SELECT event_id, payload_json FROM world_event WHERE type = 'guard.incident'"
                                     " ORDER BY event_id").fetchall()
    return [(r[0], json.loads(r[1])) for r in rows if key is None or json.loads(r[1])["key"] == key]


def closing(work_dir, event_id):
    row = open_db(work_dir).execute("SELECT payload_json FROM world_event WHERE type = 'guard.incident_closed'"
                                    " AND json_extract(payload_json, '$.incident') = ?", (event_id,)).fetchone()
    return json.loads(row[0])["outcome"] if row else None


def count(work_dir, sql, *args):
    return open_db(work_dir).execute(sql, args).fetchone()[0]


def test_the_cutpurse_is_retired_and_the_other_incidents_are_not(monkeypatch):
    monkeypatch.delenv(REVIVE, raising=False)
    assert cutpurse().retired and INC.is_retired(cutpurse())
    active = {k.key for k in INC.active_kinds("whiterun_guard")}
    assert "market_theft" not in active
    assert {"tavern_brawl", "camp_raid"} <= active
    monkeypatch.setenv(REVIVE, "market_theft")
    assert not INC.is_retired(cutpurse())
    assert "market_theft" in {k.key for k in INC.active_kinds("whiterun_guard")}


def test_a_cutpurse_never_comes_up_by_itself(tmp_path, monkeypatch):
    monkeypatch.delenv(REVIVE, raising=False)
    enlisted(tmp_path)
    for day in range(4, 20):
        talk(tmp_path, day + 0.4, npcs=[whiterun_guard()], location="Riverwood")
    assert incidents(tmp_path), "other incidents still come up"
    assert incidents(tmp_path, "market_theft") == []


def test_the_debug_command_no_longer_opens_a_cutpurse(tmp_path, monkeypatch):
    monkeypatch.delenv(REVIVE, raising=False)
    enlisted(tmp_path)
    talk(tmp_path, DAY + 0.005, say="debug guard incident", npcs=[whiterun_guard()], location="Riverwood")
    talk(tmp_path, DAY + 0.006, say="debug guard incident theft", npcs=[whiterun_guard()], location="Riverwood")
    talk(tmp_path, DAY + 0.007, say="debug guard suspect", npcs=[whiterun_guard()], location="Riverwood")
    assert incidents(tmp_path, "market_theft") == []


def _open_cutpurse(tmp_path, monkeypatch, take: bool):
    """A cutpurse opened (and maybe handed out) before the retirement, as in an existing save."""
    monkeypatch.setenv(REVIVE, "market_theft")
    enlisted(tmp_path)
    talk(tmp_path, DAY + 0.005, say="debug guard incident theft", npcs=[whiterun_guard()], location="Riverwood")
    (event_id, payload), = incidents(tmp_path, "market_theft")
    if take:
        talk(tmp_path, DAY + 0.01)                                        # Caius sends Torvar to it
        assert duties(tmp_path)[-1]["template"] == f"duty:incident:market_theft:{event_id}"
        assert duties(tmp_path)[-1]["state"] in ("accepted", "in_progress")
    monkeypatch.delenv(REVIVE)                                            # the update is installed
    return event_id, payload


def test_a_cutpurse_duty_in_hand_is_stood_down_as_a_pass(tmp_path, monkeypatch):
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=True)
    db = open_db(tmp_path)
    merit = service(db)["merit"]
    reprimands = count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'")
    talk(tmp_path, DAY + 0.02, npcs=[whiterun_guard()])
    task = duties(tmp_path)[-1]
    assert task["template"] == f"duty:incident:market_theft:{event_id}" and task["state"] == "completed"
    assert closing(tmp_path, event_id) == INC.WITHDRAWN
    assert service(open_db(tmp_path))["merit"] == merit                    # no merit either way
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'") == reprimands
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.arrested'") == 0
    # reporting back later is not a false report: nothing is in hand
    talk(tmp_path, DAY + 0.03, say="Reporting back, I caught the thief.")
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'") == reprimands
    assert all(t["state"] != "failed" for t in duties(tmp_path))
    # long after, the missed-duty sweep does not reprimand it either
    talk(tmp_path, DAY + 3, npcs=[whiterun_guard()], location="Riverwood")
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'") == reprimands


def test_an_open_cutpurse_nobody_took_is_withdrawn_not_handed_out(tmp_path, monkeypatch):
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=False)
    prompt = talk(tmp_path, DAY + 0.01)                                   # Caius
    assert "catch the cutpurse" not in prompt
    assert not any(t["template"].startswith("duty:incident:market_theft:") for t in duties(tmp_path))
    assert closing(tmp_path, event_id) == INC.WITHDRAWN


def test_the_complainant_is_not_left_sore_about_a_withdrawn_cutpurse(tmp_path, monkeypatch):
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=True)
    who = payload["complainant"]
    talk(tmp_path, DAY + 0.02, npcs=[whiterun_guard()])                   # withdrawn here
    prompt = talk(tmp_path, DAY + 0.03, npcs=[townsperson(who)])
    assert f"{who} went to the Whiterun Guard" not in prompt
    store = WorldStore(db_path(tmp_path))
    with store.transaction() as db:
        assert INC.complaints_by(db, who, DAY + 0.03) == []


def test_other_incidents_are_still_handed_out_and_closed_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv(REVIVE, raising=False)
    enlisted(tmp_path)
    talk(tmp_path, DAY + 0.005, say="debug guard incident brawl", npcs=[whiterun_guard()], location="Riverwood")
    talk(tmp_path, DAY + 0.01)
    assert duties(tmp_path)[-1]["template"].startswith("duty:incident:tavern_brawl:")
    talk(tmp_path, DAY + 0.02, npcs=[whiterun_guard()], location="Bannered Mare")
    talk(tmp_path, DAY + 0.03, say="Reporting back, the brawl is over.")
    assert duties(tmp_path)[-1]["state"] == "completed"
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.arrested'") == 1


def test_a_cutpurse_duty_whose_shift_ran_out_is_a_pass_not_a_missed_duty(tmp_path, monkeypatch):
    """The live save: the cutpurse was in hand past its deadline; the next talk must not sweep it up as missed."""
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=True)
    reprimands = count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'")
    talk(tmp_path, DAY + 2, npcs=[whiterun_guard()], location="Riverwood")
    task = next(t for t in duties(tmp_path) if t["template"] == f"duty:incident:market_theft:{event_id}")
    assert task["state"] == "completed"
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'") == reprimands
    assert closing(tmp_path, event_id) == INC.WITHDRAWN


def test_the_developer_tool_stands_the_cutpurse_down(tmp_path, monkeypatch):
    from livingworld.guard import dev
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=True)
    monkeypatch.setattr(dev, "server_running", lambda: False)
    lines = []
    assert dev.run(["--db", db_path(tmp_path), "--now", str(DAY + 0.02), "withdraw-retired"], out=lines.append) == 0
    assert str(event_id) in lines[0]
    task = next(t for t in duties(tmp_path) if t["template"] == f"duty:incident:market_theft:{event_id}")
    assert task["state"] == "completed"
    assert dev.run(["--db", db_path(tmp_path), "--now", str(DAY + 0.03), "withdraw-retired"], out=lines.append) == 0
    assert lines[-1] == "withdrawn incidents: []"                         # running it again changes nothing


def test_a_cutpurse_already_swept_up_as_missed_becomes_a_pass_and_the_reprimand_is_taken_back(tmp_path, monkeypatch):
    """The live save after the update arrived late: the old code had already expired the duty and reprimanded."""
    from livingworld.guard import duty as DU
    event_id, payload = _open_cutpurse(tmp_path, monkeypatch, take=True)
    before = service(open_db(tmp_path))["merit"]
    monkeypatch.setenv(REVIVE, "market_theft")                            # still the old behaviour: it is missed
    talk(tmp_path, DAY + 2, npcs=[whiterun_guard()], location="Riverwood")
    task = next(t for t in duties(tmp_path) if t["template"] == f"duty:incident:market_theft:{event_id}")
    assert task["state"] == "expired"
    assert service(open_db(tmp_path))["merit"] < before
    store = WorldStore(db_path(tmp_path))
    with store.transaction() as db:
        assert DU.record(db, S.current(db, npc_id(db, "Torvar"))).reprimanded == 1
    monkeypatch.delenv(REVIVE)                                            # the update is installed
    talk(tmp_path, DAY + 2.01, npcs=[whiterun_guard()], location="Riverwood")
    task = next(t for t in duties(tmp_path) if t["template"] == f"duty:incident:market_theft:{event_id}")
    assert task["state"] == "completed"
    db = open_db(tmp_path)
    assert service(db)["merit"] == before                                  # the merit dock is given back
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimand_rescinded'") == 1
    with store.transaction() as db:
        svc = S.current(db, npc_id(db, "Torvar"))
        rec = DU.record(db, svc)
        assert rec.reprimanded == 0 and rec.missed == 0
        assert DU._reprimands_since(db, svc, svc.joined_gt) == 0           # pay and probation skip it too
    talk(tmp_path, DAY + 2.02, npcs=[whiterun_guard()], location="Riverwood")   # done once only
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimand_rescinded'") == 1
    assert count(tmp_path, "SELECT COUNT(*) FROM world_event WHERE type = 'guard.reprimanded'") == 1   # nothing deleted
