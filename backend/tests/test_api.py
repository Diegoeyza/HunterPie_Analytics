"""API tests: one per endpoint, seeded DB + real-hunt shape fixtures."""
import os
import tempfile
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app import api
from app.db import dispose_engine, init_db, make_session

_TEST_DBS: list[str] = []
_SEED_SESSIONS: list = []


def make_client(seed=None):
    """Temp-file DB: shared across the seed session and per-request sessions
    (in-memory SQLite would give each connection its own empty DB)."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    _TEST_DBS.append(path)
    init_db(path)
    session = make_session(path)
    _SEED_SESSIONS.append(session)
    if seed:
        seed(session)

    def _override():
        s = make_session(path)
        try:
            yield s
        finally:
            s.close()

    api.app.dependency_overrides[api.get_db] = _override
    return TestClient(api.app), session


def seed_two_hunts(s):
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    s.add_all([Monster(id=31, name="Xu Wu"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
               Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
    s.flush()

    def payload(hid, monster, monster_name, members, start, end):
        # members: [(display_name, weapon_id, total_damage)]
        return {
            "quest_id_external": f"q{hid}", "dedup_hash": f"h{hid}",
            "monster_id": monster, "_monster_name": monster_name,
            "started_at": start, "ended_at": end,
            "quest_time_seconds": (end - start).total_seconds(),
            "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": n, "weapon_id": w,
                         "total_damage": dmg, "peak_dps": 50.0,
                         "hunter_rank": 100 + (0 if n == "Isi" else 1),
                         "is_supporter": False} for n, w, dmg in members],
            "snapshots": [{"display_name": n, "ts_offset_seconds": 10.0,
                           "cumulative_damage": dmg / 2, "instant_dps": 40.0}
                          for n, _, dmg in members],
            "events": [],
        }

    upsert_hunt(s, payload(1, 31, "Xu Wu", [("Isi", 6, 1000.0)],
                           datetime(2026, 9, 6, 3, 0), datetime(2026, 9, 6, 3, 3)))
    upsert_hunt(s, payload(2, 31, "Xu Wu", [("Isi", 6, 2000.0), ("Pal", 1, 500.0)],
                           datetime(2026, 9, 7, 3, 0), datetime(2026, 9, 7, 3, 4)))


def test_hunts_player_filter():
    """GET /hunts narrows to hunts the given hunter(s) fought in (any-of);
    unfiltered returns everything (curve quest list follows the scope)."""
    from sqlalchemy import select

    from app.models import Player

    client, s = make_client(seed_two_hunts)
    ids = {name: s.execute(select(Player.id).where(
        Player.display_name == name)).scalar_one() for name in ("Isi", "Pal")}
    assert len(client.get("/api/hunts").json()["hunts"]) == 2
    assert len(client.get("/api/hunts",
                          params={"player_ids": str(ids["Isi"])}).json()["hunts"]) == 2
    pal_only = client.get("/api/hunts",
                           params={"player_ids": str(ids["Pal"])}).json()["hunts"]
    assert len(pal_only) == 1
    both = client.get("/api/hunts",
                      params={"player_ids": f"{ids['Isi']},{ids['Pal']}"}).json()["hunts"]
    assert len(both) == 2
    assert client.get("/api/hunts",
                      params={"player_ids": "9999"}).json()["hunts"] == []


def test_hunts_offset_paginates():
    """Offset pages through the full hunt list in the same newest-first order."""
    client, _ = make_client(seed_two_hunts)
    newest = client.get("/api/hunts",
                        params={"limit": 1}).json()["hunts"]
    older = client.get("/api/hunts",
                       params={"limit": 1, "offset": 1}).json()["hunts"]
    assert [h["id"] for h in newest] == [2]
    assert [h["id"] for h in older] == [1]
    assert client.get("/api/hunts",
                      params={"limit": 10, "offset": 2}).json()["hunts"] == []


def test_hunts_flag_buff_data():
    """`/hunts` flags buff data only when the hunt holds displayable
    abnormalities. Buffs are companion-only, so a mod-only hunt never
    carries them even if its payload lists abnormalities."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()

        def payload(start, abnormalities, source="hunterpie"):
            return {
                "monster_id": 31, "_monster_name": "Xu Wu",
                "started_at": start, "ended_at": start + timedelta(minutes=3),
                "hunterpie_version": "t", "game_version": "g",
                "source": source,
                "players": [{"display_name": "Isi", "weapon_id": 6,
                             "total_damage": 1000.0, "peak_dps": 50.0,
                             "is_supporter": False}],
                "abnormalities": abnormalities,
            }

        skill = [{
            "display_name": "Isi", "abnormality_id": "Songs_Songs.12",
            "category": "Songs", "started_at_offset": 10.0,
            "finished_at_offset": 20.0,
        }]
        upsert_hunt(s, payload(datetime(2026, 9, 6, 3, 0), []))
        upsert_hunt(s, payload(datetime(2026, 9, 7, 3, 0), skill))
        # Newest companion hunt = companion wasn't running.
        upsert_hunt(s, payload(datetime(2026, 9, 8, 3, 0), []))
        # Mod-only payload carries abnormalities, but they are never stored.
        upsert_hunt(s, payload(datetime(2026, 9, 9, 3, 0), skill,
                               source="reframework"))

    client, _ = make_client(seed)
    hunts = client.get("/api/hunts").json()["hunts"]
    assert [h["has_buffs"] for h in hunts] == [False, False, True, False]
    assert [h["source"] for h in hunts] == ["reframework", "hunterpie",
                                            "hunterpie", "hunterpie"]
    mod = client.get("/api/hunts", params={"source": "reframework"}).json()
    assert [h["source"] for h in mod["hunts"]] == ["reframework"]


def test_abnormalities_reports_first_hit():
    """`/hunts/{id}/abnormalities` carries `first_hit_s` (party first
    damage tick) so the buff tab can measure uptime from first hit."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        upsert_hunt(s, {
            "monster_id": 31, "_monster_name": "Xu Wu",
            "started_at": datetime(2026, 9, 6, 3, 0),
            "ended_at": datetime(2026, 9, 6, 3, 3),
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 1000.0, "peak_dps": 50.0,
                         "is_supporter": False}],
            "snapshots": [
                {"display_name": "Isi", "ts_offset_seconds": 42.0,
                 "cumulative_damage": 500.0, "instant_dps": 40.0},
                {"display_name": "Isi", "ts_offset_seconds": 60.0,
                 "cumulative_damage": 1000.0, "instant_dps": 40.0},
            ],
            "abnormalities": [{
                "display_name": "Isi", "abnormality_id": "Songs_Songs.12",
                "category": "Songs", "started_at_offset": 10.0,
                "finished_at_offset": 20.0,
            }],
        })

    client, _ = make_client(seed)
    hunt_id = client.get("/api/hunts").json()["hunts"][0]["id"]
    body = client.get(f"/api/hunts/{hunt_id}/abnormalities").json()
    assert body["monster_id"] == 31
    assert body["first_hit_s"] == 42.0
    assert body["players"][0]["abnormalities"][0]["start"] == 10.0


def test_buff_window_ends_at_last_hit():
    """The companion writes `finished_at` at the results screen, so its stored
    duration can outlast the fight by a minute or more. A cleared hunt's buff
    window ends at the party's last hit; short tails, failed hunts and hunts
    without damage data keep the stored duration."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()

        def payload(day, duration, cleared, snapshots):
            start = datetime(2026, 9, day, 3, 0)
            return {
                "monster_id": 31, "_monster_name": "Xu Wu",
                "started_at": start,
                "ended_at": start + timedelta(seconds=duration),
                "quest_time_seconds": duration, "cleared": cleared,
                "hunterpie_version": "t", "game_version": "g",
                "players": [{"display_name": "Isi", "weapon_id": 6,
                             "total_damage": 1000.0, "peak_dps": 50.0,
                             "is_supporter": False}],
                "snapshots": [{"display_name": "Isi", "ts_offset_seconds": t,
                               "cumulative_damage": float(i * 500),
                               "instant_dps": 40.0}
                              for i, t in enumerate(snapshots)],
                "abnormalities": [{
                    "display_name": "Isi", "abnormality_id": "Songs_Songs.12",
                    "category": "Songs", "started_at_offset": 13.2,
                    "finished_at_offset": None,
                }],
            }

        # Hunt #1377 shape: 351.5 stored, last hit at 276.8 (results tail).
        upsert_hunt(s, payload(6, 351.5, True, [15.3, 276.8]))
        # Normal short tail: 2 s is clock noise, not a results screen.
        upsert_hunt(s, payload(7, 351.1, True, [15.3, 349.1]))
        # Failed hunts keep the quest timer even if the party stopped hitting.
        upsert_hunt(s, payload(8, 697.5, False, [15.3, 339.9]))
        # No damage data: nothing to clamp against.
        upsert_hunt(s, payload(9, 300.0, True, []))

    client, _ = make_client(seed)
    hunts = sorted(client.get("/api/hunts").json()["hunts"],
                   key=lambda h: h["started_at"])
    tailed, normal, failed, empty = [
        client.get(f"/api/hunts/{h['id']}/abnormalities").json()
        for h in hunts
    ]
    assert tailed["clear_s"] == 276.8
    assert tailed["first_hit_s"] == 15.3
    assert normal["clear_s"] == 351.1
    assert failed["clear_s"] == 697.5
    assert empty["clear_s"] == 300.0

    # The Monster sub-tab uses the same window.
    status = client.get(f"/api/hunts/{hunts[0]['id']}/monster-status").json()
    assert status["clear_s"] == 276.8


def test_buff_window_covers_recorded_events():
    """A buff that closed after the last damage snapshot keeps its window.

    Snapshots and buff windows are sampled by different loops; cutting the
    window at the last snapshot would count that activation with zero uptime.
    """
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        start = datetime(2026, 9, 12, 3, 0)
        upsert_hunt(s, {
            "monster_id": 31, "_monster_name": "Xu Wu",
            "started_at": start, "ended_at": start + timedelta(seconds=400),
            "quest_time_seconds": 400.0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 1000.0, "peak_dps": 50.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": t,
                           "cumulative_damage": float(i * 500),
                           "instant_dps": 40.0}
                          for i, t in enumerate([15.3, 276.8])],
            "abnormalities": [
                {"display_name": "Isi", "abnormality_id": "Songs_Songs.12",
                 "category": "Songs", "started_at_offset": 270.0,
                 "finished_at_offset": 284.5},
                {"display_name": "Isi", "abnormality_id": "Songs_Songs.20",
                 "category": "Songs", "started_at_offset": 20.0,
                 "finished_at_offset": None},
            ],
        })

    client, _ = make_client(seed)
    hunt = client.get("/api/hunts").json()["hunts"][0]
    body = client.get(f"/api/hunts/{hunt['id']}/abnormalities").json()
    assert body["clear_s"] == 284.5  # not the 276.8 last-hit trim


def test_abnormalities_reports_enrage_windows():
    """`/hunts/{id}/abnormalities` carries the monster's enrage spans so the
    Buffs tab can derive Agitator uptime. Overlapping spans merge, and a
    mod-only hunt (no enrage events) returns an empty list."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()

        def payload(start, source="hunterpie", events=None):
            return {
                "monster_id": 31, "_monster_name": "Xu Wu",
                "started_at": start, "ended_at": start + timedelta(minutes=3),
                "hunterpie_version": "t", "game_version": "g",
                "source": source,
                "players": [{"display_name": "Isi", "weapon_id": 6,
                             "total_damage": 1000.0, "peak_dps": 50.0,
                             "is_supporter": False}],
                "events": events or [],
            }

        # Overlapping spans merge into one window: 10-40.
        upsert_hunt(s, payload(datetime(2026, 9, 6, 3, 0), events=[
            {"event_type": "enrage", "start_offset_seconds": 10.0,
             "end_offset_seconds": 35.0},
            {"event_type": "enrage", "start_offset_seconds": 30.0,
             "end_offset_seconds": 40.0},
        ]))
        # Open-ended span (still enraged when the quest ended).
        upsert_hunt(s, payload(datetime(2026, 9, 7, 3, 0), events=[
            {"event_type": "enrage", "start_offset_seconds": 50.0,
             "end_offset_seconds": None},
        ]))
        upsert_hunt(s, payload(datetime(2026, 9, 8, 3, 0),
                               source="reframework"))

    client, _ = make_client(seed)
    hunts = sorted(client.get("/api/hunts").json()["hunts"],
                   key=lambda h: h["started_at"])
    merged = client.get(
        f"/api/hunts/{hunts[0]['id']}/abnormalities").json()
    assert merged["enrage"] == [{"start": 10.0, "end": 40.0}]
    open_ended = client.get(
        f"/api/hunts/{hunts[1]['id']}/abnormalities").json()
    assert open_ended["enrage"] == [{"start": 50.0, "end": None}]
    mod_only = client.get(
        f"/api/hunts/{hunts[2]['id']}/abnormalities").json()
    assert mod_only["enrage"] == []


def test_monster_status_reports_enrage_and_ailments():
    """`/hunts/{id}/monster-status` feeds the Monster sub-tab: enrage plus
    ailment windows, each merged per status. Curve events stay enrage-only so
    ailments don't shade the damage charts."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        start = datetime(2026, 9, 6, 3, 0)
        upsert_hunt(s, {
            "monster_id": 31, "_monster_name": "Xu Wu",
            "started_at": start, "ended_at": start + timedelta(minutes=3),
            "hunterpie_version": "t", "game_version": "g",
            "source": "hunterpie",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 1000.0, "peak_dps": 50.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 42.0,
                           "cumulative_damage": 1000.0, "instant_dps": 50.0}],
            "events": [
                # Overlaps merge: 10-40.
                {"event_type": "enrage", "start_offset_seconds": 10.0,
                 "end_offset_seconds": 35.0},
                {"event_type": "enrage", "start_offset_seconds": 30.0,
                 "end_offset_seconds": 40.0},
                # Duplicate slots merge: 50-80.
                {"event_type": "ailment.poison", "start_offset_seconds": 50.0,
                 "end_offset_seconds": 70.0},
                {"event_type": "ailment.poison", "start_offset_seconds": 60.0,
                 "end_offset_seconds": 80.0},
                {"event_type": "ailment.stun", "start_offset_seconds": 100.0,
                 "end_offset_seconds": 112.0},
            ],
        })

    client, _ = make_client(seed)
    hunt_id = client.get("/api/hunts").json()["hunts"][0]["id"]
    body = client.get(f"/api/hunts/{hunt_id}/monster-status").json()
    assert body["monster"] == "Xu Wu"
    assert body["monster_id"] == 31
    assert body["first_hit_s"] == 42.0
    enrage = [s for s in body["statuses"] if s["id"] == "enrage"]
    assert enrage == [{"id": "enrage", "name": "Enrage", "kind": "Enrage",
                       "start": 10.0, "end": 40.0}]
    poison = [s for s in body["statuses"] if s["id"] == "ailment.poison"]
    assert poison == [{"id": "ailment.poison", "name": "Poison",
                       "kind": "Ailment", "start": 50.0, "end": 80.0}]
    stun = [s for s in body["statuses"] if s["id"] == "ailment.stun"]
    assert stun == [{"id": "ailment.stun", "name": "Stun", "kind": "Ailment",
                     "start": 100.0, "end": 112.0}]

    curve = client.get(f"/api/hunts/{hunt_id}/curve").json()
    assert {e["type"] for e in curve["events"]} == {"enrage"}
    assert len(curve["events"]) == 2
    assert client.get("/api/hunts/9999/monster-status").status_code == 404


def test_sos_join_dps_uses_own_window():
    """Late (SOS) joiner: DPS = own damage / own tracked window, not the
    party-wide first-hit→death window (regression: showed ~2x real DPS)."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=8, name="Lagiacrus"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
               Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
    s.flush()
    upsert_hunt(s, {
        "quest_id_external": "sos", "dedup_hash": "sos",
        "monster_id": 8, "_monster_name": "Lagiacrus",
        "started_at": datetime(2026, 9, 7, 1, 0),
        "ended_at": datetime(2026, 9, 7, 1, 10),
        "quest_time_seconds": 587.0,
        "cart_count": 0, "cleared": True,
        "hunterpie_version": "t", "game_version": "g",
        "players": [
            {"display_name": "Isi", "weapon_id": 6,
             "total_damage": 23385.0, "peak_dps": 300.0, "is_supporter": False},
            {"display_name": "Host", "weapon_id": 1,
             "total_damage": 12909.0, "peak_dps": 150.0, "is_supporter": False},
        ],
        # Isi joins mid-fight (first snapshot at 33s); host tracked from 7s.
        # HP tracking goes stale early (last step 67s) while damage runs to 152s.
        "snapshots": [
            {"display_name": "Isi", "ts_offset_seconds": 33.0,
             "cumulative_damage": 100.0, "instant_dps": 50.0},
            {"display_name": "Isi", "ts_offset_seconds": 152.0,
             "cumulative_damage": 23385.0, "instant_dps": 190.0},
            {"display_name": "Host", "ts_offset_seconds": 7.0,
             "cumulative_damage": 50.0, "instant_dps": 40.0},
            {"display_name": "Host", "ts_offset_seconds": 152.0,
             "cumulative_damage": 12909.0, "instant_dps": 85.0},
        ],
        "hp_steps": [{"ts_offset_seconds": 7.0, "hp_fraction": 1.0},
                     {"ts_offset_seconds": 67.0, "hp_fraction": 0.25}],
        "events": [],
    })
    scores = client.get("/api/high-scores").json()["scores"]
    assert len(scores) == 2
    # Isi 23385 / (152 - 33) = 196.5 — old code gave 23385 / (67 - 7) = 389.8
    assert abs(scores[0]["dps"] - 196.5) < 0.1
    assert scores[0]["player"] == "Isi"
    assert scores[1]["player"] == "Host"
    assert abs(scores[1]["dps"] - 12909.0 / (152 - 7)) < 0.1


def cleanup_test_dbs():
    """Close seed sessions, dispose cached engines, delete temp DB files.

    Order matters on Windows: an open seed session holds a checked-out
    connection that dispose() cannot close, and Windows refuses to unlink a
    DB file any live connection still holds open (WinError 32).
    """
    api.app.dependency_overrides.clear()
    while _SEED_SESSIONS:
        _SEED_SESSIONS.pop().close()
    while _TEST_DBS:
        path = _TEST_DBS.pop()
        dispose_engine(path)  # drop pooled connections; Windows can't unlink
        if os.path.exists(path):
            os.remove(path)


def teardown_function():
    cleanup_test_dbs()


def test_health_empty():
    client, _ = make_client()
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["hunts"] == 0
    assert isinstance(body["sources"], list)
    opts = client.get("/api/filter-options").json()
    assert {"monsters", "weapons", "players", "quests", "stars"} <= set(opts)
    assert opts["quests"] == [] and opts["stars"] == []


def test_hunts_and_progress():
    client, _ = make_client(seed_two_hunts)
    hunts = client.get("/api/hunts").json()["hunts"]
    assert len(hunts) == 2
    assert {h["monster_id"] for h in hunts} == {31}
    prog = client.get("/api/progress").json()
    assert len(prog["points"]) == 3  # solo Isi + duo Isi/Pal
    assert len(prog["rolling"]) == 3
    assert prog["rolling"][-1]["avg_dps"] > 0
    assert {p["monster_id"] for p in prog["points"]} == {31}
    assert {p["weapon_id"] for p in prog["points"]} == {6, 1}
    # filters narrow
    assert len(client.get("/api/progress", params={"monster_id": 31}).json()["points"]) == 3
    assert client.get("/api/progress", params={"monster_id": 999}).json()["points"] == []


def test_weapons_and_synergy():
    client, _ = make_client(seed_two_hunts)
    weapons = client.get("/api/weapons").json()["weapons"]
    names = {w["weapon"] for w in weapons}
    assert "HuntingHorn" in names and "GreatSword" in names
    hh = next(w for w in weapons if w["weapon"] == "HuntingHorn")
    assert hh["hunts"] == 2 and hh["clear_rate"] == 1.0
    assert hh["weapon_id"] == 6
    gs = next(w for w in weapons if w["weapon"] == "GreatSword")
    assert gs["weapon_id"] == 1
    pairings = client.get("/api/synergy").json()["pairings"]
    assert {p["pairing"] for p in pairings} == {"Isi", "Isi + Pal"}
    duo = next(p for p in pairings if p["pairing"] == "Isi + Pal")
    assert abs(sum(duo["avg_share"].values()) - 1.0) < 1e-9


def test_curve_and_404():
    client, _ = make_client(seed_two_hunts)
    hunt = client.get("/api/hunts").json()["hunts"][0]
    hunt_id = hunt["id"]
    assert {p["player"]: p["hunter_rank"] for p in hunt["party"]}["Isi"] == 100
    curve = client.get(f"/api/hunts/{hunt_id}/curve").json()
    assert curve["monster"] == "Xu Wu" and curve["monster_id"] == 31
    assert curve["players"] and curve["players"][0]["points"]
    assert set(curve["players"][0]["points"][0]) == {"t", "dmg", "dps"}
    assert {p["player"]: p["hunter_rank"] for p in curve["players"]}["Isi"] == 100
    assert {p["player"]: p["weapon_id"] for p in curve["players"]}["Isi"] == 6
    assert client.get("/api/hunts/9999/curve").status_code == 404


def test_curve_quest_hp_ignores_session_mates():
    """Same quest_id_external but different started_at = different quests of
    one session (the external id is per-session, not per-quest): quest_hp=1
    must return only the selected hunt's HP, not every session-mate."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=27, name="Arkveld"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
    s.flush()
    for hid, start in ((1, datetime(2026, 9, 21, 22, 16)),
                       (2, datetime(2026, 9, 21, 22, 30))):
        upsert_hunt(s, {
            "quest_id_external": "BEE84F9D", "dedup_hash": f"bee{hid}",
            "monster_id": 27, "_monster_name": "Arkveld",
            "started_at": start, "ended_at": datetime(2026, 9, 21, 22, 35),
            "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                           "cumulative_damage": 4500.0, "instant_dps": 40.0}],
            "hp_steps": [{"ts_offset_seconds": 10.0, "hp_fraction": 0.9},
                         {"ts_offset_seconds": 20.0, "hp_fraction": 0.8}],
            "events": [],
        })
    hunts = client.get("/api/hunts").json()["hunts"]
    assert len(hunts) == 2
    quest = client.get(
        f"/api/hunts/{hunts[0]['id']}/curve", params={"quest_hp": 1}).json()
    assert len(quest["quest_hp"]) == 1
    assert quest["quest_hp"][0]["hunt_id"] == hunts[0]["id"]


def test_curve_quest_hp_returns_all_quest_monsters():
    """Multi-monster quest: quest_hp=1 returns every sibling hunt's HP
    steps so the curve view can draw all monsters' HP at once."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=8, name="Lagiacrus"),
               Monster(id=1, name="Rathalos"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
    s.flush()
    start = datetime(2026, 9, 7, 2, 0)
    for hid, mid, mname in ((1, 8, "Lagiacrus"), (2, 1, "Rathalos")):
        upsert_hunt(s, {
            "quest_id_external": f"q{hid}", "dedup_hash": f"qh{hid}",
            "monster_id": mid, "_monster_name": mname,
            "started_at": start, "ended_at": datetime(2026, 9, 7, 2, 5),
            "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                           "cumulative_damage": 4500.0, "instant_dps": 40.0}],
            "hp_steps": [{"ts_offset_seconds": 10.0, "hp_fraction": 0.9},
                         {"ts_offset_seconds": 20.0, "hp_fraction": 0.8}],
            "events": [],
        })
    hunt_id = client.get("/api/hunts").json()["hunts"][0]["id"]
    plain = client.get(f"/api/hunts/{hunt_id}/curve").json()
    assert "quest_hp" not in plain
    quest = client.get(f"/api/hunts/{hunt_id}/curve", params={"quest_hp": 1}).json()
    assert {q["monster"] for q in quest["quest_hp"]} == {"Lagiacrus", "Rathalos"}
    assert {q["monster_id"] for q in quest["quest_hp"]} == {8, 1}
    assert all(len(q["points"]) == 2 for q in quest["quest_hp"])


def test_curve_quest_hp_returns_all_monsters_events():
    """Multi-monster quest (N monsters): quest_hp=1 returns every sibling's
    enrage spans with monster attribution; plain curve returns only its own."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=8, name="Lagiacrus"),
               Monster(id=1, name="Rathalos"),
               Monster(id=2, name="Ajarakan"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
    s.flush()
    start = datetime(2026, 9, 7, 3, 0)
    monsters = ((1, 8, "Lagiacrus", 100.0), (2, 1, "Rathalos", 200.0),
                (3, 2, "Ajarakan", 300.0))
    for hid, mid, mname, estart in monsters:
        upsert_hunt(s, {
            "quest_id_external": f"qe{hid}", "dedup_hash": f"qeh{hid}",
            "monster_id": mid, "_monster_name": mname,
            "started_at": start, "ended_at": datetime(2026, 9, 7, 3, 5),
            "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                           "cumulative_damage": 4500.0, "instant_dps": 40.0}],
            "hp_steps": [{"ts_offset_seconds": 10.0, "hp_fraction": 0.9}],
            "events": [{"event_type": "enrage",
                        "start_offset_seconds": estart,
                        "end_offset_seconds": estart + 50.0}],
        })
    hunts = {h["monster"]: h["id"] for h in client.get("/api/hunts").json()["hunts"]}
    lagia_id = hunts["Lagiacrus"]
    plain = client.get(f"/api/hunts/{lagia_id}/curve").json()
    assert len(plain["events"]) == 1
    assert plain["events"][0]["monster"] == "Lagiacrus"
    assert plain["events"][0]["start"] == 100.0
    quest = client.get(f"/api/hunts/{lagia_id}/curve", params={"quest_hp": 1}).json()
    assert {e["monster"] for e in quest["events"]} == {
        "Lagiacrus", "Rathalos", "Ajarakan"}
    assert {(e["monster"], e["monster_id"]) for e in quest["events"]} == {
        ("Lagiacrus", 8), ("Rathalos", 1), ("Ajarakan", 2)}
    assert sorted(e["start"] for e in quest["events"]) == [100.0, 200.0, 300.0]
    assert all("hunt_id" in e for e in quest["events"])
    # Same quest-wide set regardless of which sibling is selected.
    other = client.get(
        f"/api/hunts/{hunts['Ajarakan']}/curve", params={"quest_hp": 1}).json()
    assert sorted((e["monster"], e["start"]) for e in other["events"]) == \
        sorted((e["monster"], e["start"]) for e in quest["events"])


def test_quest_star_and_scope_filters():
    from app.ingest import upsert_hunt

    def make_client_with_quests():
        client, s = make_client()

        from app.models import Monster, Weapon
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        base = {
            "monster_id": 31, "hunterpie_version": "t", "game_version": "g",
            "cart_count": 0, "cleared": True, "quest_time_seconds": 180.0,
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [], "events": [],
        }
        upsert_hunt(s, {**base, "dedup_hash": "qa",
                         "started_at": datetime(2026, 9, 1, 3, 0),
                         "quest_id": 543, "quest_stars": 6,
                         "monster_max_hp": 18450.0})
        upsert_hunt(s, {**base, "dedup_hash": "qb",
                         "started_at": datetime(2026, 9, 2, 3, 0),
                         "quest_id": 544, "quest_stars": 5,
                         "monster_max_hp": 15000.0})
        return client, s

    client, s = make_client_with_quests()
    assert len(client.get("/api/progress").json()["points"]) == 2
    assert len(client.get("/api/progress", params={"stars": 6}).json()["points"]) == 1
    assert len(client.get("/api/progress", params={"quest_id": 544}).json()["points"]) == 1
    isi_id = next(p["id"] for p in
                  client.get("/api/filter-options").json()["players"] if p["name"] == "Isi")
    scoped = client.get("/api/progress", params={"player_ids": str(isi_id)}).json()
    assert len(scoped["points"]) == 2
    assert client.get("/api/progress", params={"player_ids": "9999"}).json()["points"] == []

    quests = client.get("/api/quests").json()["quests"]
    assert {q["quest_id"] for q in quests} == {543, 544}
    q543 = next(q for q in quests if q["quest_id"] == 543)
    assert q543["stars"] == 6 and q543["max_hp"] == 18450.0
    assert q543["hunts"] == 1 and q543["best_dps"] == 50.0

    assert len(client.get("/api/records").json()["records"]) == 1
    record = client.get("/api/records").json()["records"][0]
    assert record["monster_id"] == 31
    assert record["top_dps"]["weapon_id"] == 6
    assert len(client.get("/api/activity").json()["days"]) == 2
    comp = client.get("/api/compare", params={"player_ids": str(isi_id)}).json()
    assert len(comp["points"]) == 2 and comp["scope"] == ["Isi"]
    assert client.get("/api/compare").json()["points"] == []


def test_multi_monster_quest_reads_as_one_quest():
    """Same quest_id, two monsters: /quests shows one row with combined
    names and /filter-options one option (no duplicate values)."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"), Monster(id=27, name="Arkveld"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        base = {
            "hunterpie_version": "t", "game_version": "g",
            "cart_count": 0, "cleared": True, "quest_time_seconds": 180.0,
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [], "events": [],
        }
        upsert_hunt(s, {**base, "dedup_hash": "m1", "monster_id": 31,
                         "started_at": datetime(2026, 9, 1, 3, 0),
                         "quest_id": 558, "quest_stars": 10,
                         "monster_max_hp": 18450.0})
        upsert_hunt(s, {**base, "dedup_hash": "m2", "monster_id": 27,
                         "started_at": datetime(2026, 9, 1, 3, 0),
                         "quest_id": 558, "quest_stars": 10,
                         "monster_max_hp": 240000.0})

    client, _ = make_client(seed)
    quests = client.get("/api/quests").json()["quests"]
    assert len(quests) == 1
    assert quests[0]["quest_id"] == 558 and quests[0]["hunts"] == 2
    assert quests[0]["monster"] == "Xu Wu + Arkveld"
    opts = client.get("/api/filter-options").json()["quests"]
    assert [o["quest_id"] for o in opts] == [558]
    assert opts[0]["monster"] == "Xu Wu + Arkveld"


def test_quest_detail_returns_instances_with_hunters():
    """Quest rows carry a stable key; /api/quests/detail resolves it to one
    entry per quest instance (latest first), each with its hunters' damage
    + engagement-based DPS."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
                   Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
        s.flush()
        base = {
            "hunterpie_version": "t", "game_version": "g",
            "cart_count": 0, "cleared": True, "quest_time_seconds": 180.0,
            "snapshots": [], "events": [],
        }
        upsert_hunt(s, {**base, "dedup_hash": "qd1", "monster_id": 31,
                         "started_at": datetime(2026, 9, 1, 3, 0),
                         "quest_id": 543, "quest_stars": 6,
                         "players": [
                             {"display_name": "Isi", "weapon_id": 6,
                              "total_damage": 9000.0, "peak_dps": 60.0,
                              "is_supporter": False},
                             {"display_name": "Pal", "weapon_id": 1,
                              "total_damage": 3000.0, "peak_dps": 20.0,
                              "is_supporter": False},
                         ]})
        upsert_hunt(s, {**base, "dedup_hash": "qd2", "monster_id": 31,
                         "started_at": datetime(2026, 9, 2, 3, 0),
                         "quest_id": 543, "quest_stars": 6,
                         "players": [{"display_name": "Isi", "weapon_id": 6,
                                      "total_damage": 6000.0, "peak_dps": 40.0,
                                      "is_supporter": False}]})

    client, _ = make_client(seed)
    quests = client.get("/api/quests").json()["quests"]
    assert len(quests) == 1 and quests[0]["key"] == "quest:543"

    detail = client.get("/api/quests/detail",
                        params={"key": "quest:543"}).json()
    assert [h["id"] for h in detail["hunts"]] == [2, 1]  # latest first
    solo, duo = detail["hunts"]
    assert solo["members"] == [{
        "player": "Isi", "weapon": "HuntingHorn", "weapon_id": 6,
        "total_damage": 6000.0, "dps": 6000.0 / 180.0}]
    assert [m["player"] for m in duo["members"]] == ["Isi", "Pal"]
    assert duo["members"][0]["total_damage"] == 9000.0
    assert duo["members"][0]["dps"] == 50.0  # 9000 / 180s engagement
    assert client.get("/api/quests/detail",
                      params={"key": "bogus"}).status_code == 404


def test_high_scores():
    client, _ = make_client(seed_two_hunts)
    # hunt 1 = solo Isi (5.6 dps), hunt 2 = Isi (8.3) + Pal (2.1)
    # one row per player per hunt, default sort = individual dps
    scores = client.get("/api/high-scores").json()["scores"]
    assert [(s["hunt_id"], s["player"]) for s in scores] == [
        (2, "Isi"), (1, "Isi"), (2, "Pal")]
    assert [s["rank"] for s in scores] == [1, 2, 3]
    top = scores[0]
    assert top["monster"] == "Xu Wu" and top["monster_id"] == 31
    assert top["player"] == "Isi"
    assert top["weapon"] == "HuntingHorn" and top["dps"] > 0
    assert top["weapon_id"] == 6
    assert isinstance(top["player_id"], int)
    assert [m["player"] for m in top["party"]] == ["Pal"]
    assert top["party"][0]["weapon_id"] == 1
    assert isinstance(top["party"][0]["player_id"], int)
    solo = scores[1]
    assert solo["party"] == []
    pal = scores[2]
    assert pal["player"] == "Pal" and pal["weapon_id"] == 1
    assert pal["player_id"] != top["player_id"]
    assert [m["player"] for m in pal["party"]] == ["Isi"]

    # top-N limit
    assert len(client.get("/api/high-scores",
                          params={"limit": 1}).json()["scores"]) == 1

    # sort by fastest clear: hunt 1 (180s) before hunt 2 (240s), then DPS
    by_time = client.get("/api/high-scores",
                         params={"sort_by": "time"}).json()["scores"]
    assert [(s["hunt_id"], s["player"]) for s in by_time] == [
        (1, "Isi"), (2, "Isi"), (2, "Pal")]

    assert client.get("/api/high-scores",
                      params={"monster_id": 999}).json()["scores"] == []

    # global hunter scope keeps only the scoped player's rows
    pal_id = next(p["id"] for p in
                  client.get("/api/filter-options").json()["players"]
                  if p["name"] == "Pal")
    scoped = client.get("/api/high-scores",
                        params={"player_ids": str(pal_id)}).json()["scores"]
    assert len(scoped) == 1 and scoped[0]["player"] == "Pal"
    assert scoped[0]["player_id"] == pal_id
    assert [m["player"] for m in scoped[0]["party"]] == ["Isi"]

    # weapon filter keeps player rows using that weapon: GreatSword (id 1)
    # is Pal's — hunt 2 lists Pal even unscoped
    unscoped_gs = client.get("/api/high-scores",
                             params={"weapon_id": 1}).json()["scores"]
    assert len(unscoped_gs) == 1 and unscoped_gs[0]["player"] == "Pal"
    scoped_gs = client.get("/api/high-scores",
                           params={"weapon_id": 1,
                                   "player_ids": str(pal_id)}).json()["scores"]
    assert len(scoped_gs) == 1 and scoped_gs[0]["player"] == "Pal"


def test_high_scores_same_weapon_players_both_rank():
    """Two same-weapon players in one hunt get separate ranked rows; weapon
    and hunter filters keep the full party breakdown."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=31, name="Xu Wu"),
               Weapon(id=3, name="DualBlades", weapon_type="DualBlades"),
               Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
    s.flush()
    members = [("Salander", 3, 12000.0), ("Attachment", 3, 7000.0),
               ("Isi", 1, 5000.0)]
    start = datetime(2026, 9, 7, 3, 0)
    upsert_hunt(s, {
        "quest_id_external": "q-same-weapon",
        "dedup_hash": "h-same-weapon",
        "monster_id": 31, "_monster_name": "Xu Wu",
        "started_at": start, "ended_at": start + timedelta(seconds=100),
        "quest_time_seconds": 100.0, "cart_count": 0, "cleared": True,
        "hunterpie_version": "t", "game_version": "g",
        "players": [{"display_name": n, "weapon_id": w,
                     "total_damage": dmg, "peak_dps": 50.0,
                     "is_supporter": False} for n, w, dmg in members],
        "snapshots": [{"display_name": n, "ts_offset_seconds": 10.0,
                       "cumulative_damage": dmg / 2, "instant_dps": 40.0}
                      for n, _w, dmg in members],
        "events": [],
    })
    rows = client.get("/api/high-scores").json()["scores"]
    assert [(r["player"], r["weapon"], round(r["dps"], 1)) for r in rows] == [
        ("Salander", "DualBlades", 120.0),
        ("Attachment", "DualBlades", 70.0),
        ("Isi", "GreatSword", 50.0),
    ]
    sal, att, _isi = rows
    assert [m["player"] for m in sal["party"]] == ["Attachment", "Isi"]
    assert [m["player"] for m in att["party"]] == ["Salander", "Isi"]

    # Weapon filter keeps both Dual Blades rows with the full party.
    db = client.get("/api/high-scores", params={"weapon_id": 3}).json()["scores"]
    assert [r["player"] for r in db] == ["Salander", "Attachment"]
    assert [m["player"] for m in db[0]["party"]] == ["Attachment", "Isi"]
    assert [m["player"] for m in db[1]["party"]] == ["Salander", "Isi"]

    # Scoping to one player keeps only their row, with full party intact.
    ids = {p["name"]: p["id"] for p in
           client.get("/api/filter-options").json()["players"]}
    scoped = client.get(
        "/api/high-scores",
        params={"player_ids": str(ids["Attachment"])}).json()["scores"]
    assert [r["player"] for r in scoped] == ["Attachment"]
    assert scoped[0]["player_id"] == ids["Attachment"]
    assert [m["player"] for m in scoped[0]["party"]] == ["Salander", "Isi"]


def test_leaderboard():
    """Per-hunter ranking over cleared hunts: filters, min_hunts gate,
    scope narrows to scoped hunters only."""
    from app.ingest import upsert_hunt

    client, s = make_client(seed_two_hunts)
    # Uncleared hunt for a third hunter: must not appear (cleared-only).
    # (Monster 31 + HuntingHorn already seeded by seed_two_hunts.)
    upsert_hunt(s, {
        "quest_id_external": "q9", "dedup_hash": "h9",
        "monster_id": 31, "_monster_name": "Xu Wu",
        "started_at": datetime(2026, 9, 8, 3, 0),
        "ended_at": datetime(2026, 9, 8, 3, 3),
        "quest_time_seconds": 180.0, "cart_count": 3, "cleared": False,
        "hunterpie_version": "t", "game_version": "g",
        "players": [{"display_name": "Quitter", "weapon_id": 6,
                     "total_damage": 50000.0, "peak_dps": 500.0,
                     "is_supporter": False}],
        "snapshots": [{"display_name": "Quitter", "ts_offset_seconds": 10.0,
                       "cumulative_damage": 25000.0, "instant_dps": 400.0}],
        "events": [],
    })

    leaders = client.get("/api/leaderboard").json()["leaders"]
    assert {r["player"] for r in leaders} == {"Isi", "Pal"}
    isi = next(r for r in leaders if r["player"] == "Isi")
    assert isi["hunts"] == 2 and isi["avg_dps"] > 0
    assert isi["best_dps"] >= isi["avg_dps"]
    # default sort: avg DPS desc
    assert [r["player"] for r in leaders] == sorted(
        [r["player"] for r in leaders],
        key=lambda n: -next(r["avg_dps"] for r in leaders if r["player"] == n))

    # min_hunts gate drops one-off Pal
    gated = client.get("/api/leaderboard", params={"min_hunts": 2}).json()["leaders"]
    assert [r["player"] for r in gated] == ["Isi"]

    # filters narrow the pool
    assert len(client.get("/api/leaderboard",
                          params={"monster_id": 31}).json()["leaders"]) == 2
    assert client.get("/api/leaderboard",
                      params={"monster_id": 999}).json()["leaders"] == []
    assert {r["player"] for r in client.get(
        "/api/leaderboard", params={"weapon_id": 1}).json()["leaders"]} == {"Pal"}

    # scope ranks only scoped hunters
    pal_id = next(p["id"] for p in
                  client.get("/api/filter-options").json()["players"]
                  if p["name"] == "Pal")
    scoped = client.get("/api/leaderboard",
                        params={"player_ids": str(pal_id)}).json()["leaders"]
    assert [r["player"] for r in scoped] == ["Pal"]


def _leaderboard_hunt(s, hid, members, *, cleared=True, health=None,
                      start=None, monster_id=27, monster_name="Arkveld"):
    """One hunt for the Leaderboard metric tests.

    ``members`` = [(name, weapon_id, damage, is_supporter)]; ``health`` maps a
    player name to sorted ``[(t, hp_fraction)]`` Survival samples.
    """
    from app.ingest import upsert_hunt

    start = start or (datetime(2026, 10, 1, 10, 0) + timedelta(days=hid))
    player_health = []
    for name, series in (health or {}).items():
        for ts, hp in series:
            player_health.append({
                "display_name": name, "ts_offset_seconds": ts,
                "hp_fraction": hp, "red_fraction": 0.0, "max_hp": 150.0})
    upsert_hunt(s, {
        "quest_id_external": f"lb{hid}", "dedup_hash": f"lbh{hid}",
        "monster_id": monster_id, "_monster_name": monster_name,
        "started_at": start, "ended_at": start + timedelta(minutes=5),
        "quest_time_seconds": 300.0, "cart_count": 0,
        "cleared": cleared, "hunterpie_version": "t", "game_version": "g",
        "players": [{
            "display_name": name, "weapon_id": wid,
            "total_damage": dmg, "peak_dps": 100.0,
            "is_supporter": supporter,
        } for name, wid, dmg, supporter in members],
        "snapshots": [], "events": [], "player_health": player_health,
    })


def test_leaderboard_damage_share_by_party_size_and_scope():
    """Fixed party-size share boards average each hunter's share of the full
    non-supporter party; scope/weapon filters only narrow emitted rows."""
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=27, name="Arkveld"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
                   Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
        s.flush()
        _leaderboard_hunt(s, 1, [("Isi", 6, 750.0, False),
                                 ("Pal", 1, 250.0, False),
                                 ("Palico", 6, 500.0, True)])
        _leaderboard_hunt(s, 2, [("Isi", 6, 500.0, False),
                                 ("Pal", 1, 500.0, False)])
        _leaderboard_hunt(s, 3, [("Isi", 6, 200.0, False),
                                 ("Pal", 1, 300.0, False),
                                 ("Bob", 1, 500.0, False)])
        _leaderboard_hunt(s, 4, [("Isi", 6, 250.0, False),
                                 ("Pal", 1, 250.0, False),
                                 ("Bob", 1, 250.0, False),
                                 ("Kylar", 6, 250.0, False)])
        _leaderboard_hunt(s, 5, [("Isi", 6, 100.0, False),
                                 ("Pal", 1, 900.0, False)], cleared=False)

    client, s = make_client(seed)
    # Supporter damage is excluded from the denominator: 750 / 1000, 500 / 1000.
    duo = client.get("/api/leaderboard", params={
        "metric": "share", "players": 2}).json()["leaders"]
    by_name = {r["player"]: r for r in duo}
    assert set(by_name) == {"Isi", "Pal"}
    assert abs(by_name["Isi"]["avg_share"] - 0.625) < 1e-9
    assert abs(by_name["Pal"]["avg_share"] - 0.375) < 1e-9
    assert by_name["Isi"]["hunts"] == 2 and by_name["Pal"]["hunts"] == 2
    assert by_name["Isi"]["carts"] is None and by_name["Pal"]["carts"] is None
    assert [r["player"] for r in duo] == ["Isi", "Pal"]

    trio = {r["player"]: r for r in client.get(
        "/api/leaderboard", params={"metric": "share", "players": 3}
    ).json()["leaders"]}
    assert set(trio) == {"Isi", "Pal", "Bob"}
    assert abs(trio["Isi"]["avg_share"] - 0.2) < 1e-9
    assert abs(trio["Pal"]["avg_share"] - 0.3) < 1e-9
    assert abs(trio["Bob"]["avg_share"] - 0.5) < 1e-9

    squad = client.get("/api/leaderboard", params={
        "metric": "share", "players": 4}).json()["leaders"]
    assert len(squad) == 4
    assert all(abs(r["avg_share"] - 0.25) < 1e-9 for r in squad)

    # Scope and weapon narrow rows only; Isi's share stays 62.5%, not 100%.
    isi_id = next(p["id"] for p in
                  client.get("/api/filter-options").json()["players"]
                  if p["name"] == "Isi")
    scoped = client.get("/api/leaderboard", params={
        "metric": "share", "players": 2, "player_ids": str(isi_id)}).json()["leaders"]
    assert [r["player"] for r in scoped] == ["Isi"]
    assert abs(scoped[0]["avg_share"] - 0.625) < 1e-9
    weapon = client.get("/api/leaderboard", params={
        "metric": "share", "players": 2, "weapon_id": 1}).json()["leaders"]
    assert [r["player"] for r in weapon] == ["Pal"]
    assert abs(weapon[0]["avg_share"] - 0.375) < 1e-9

    # min_hunts gates on the player's qualifying hunts.
    assert client.get("/api/leaderboard", params={
        "metric": "share", "players": 3, "min_hunts": 2}).json()["leaders"] == []
    assert len(client.get("/api/leaderboard", params={
        "metric": "share", "players": 2, "min_hunts": 2}).json()["leaders"]) == 2

    # Failed hunts join only with include_failed.
    allin = {r["player"]: r for r in client.get("/api/leaderboard", params={
        "metric": "share", "players": 2, "include_failed": "true"}
    ).json()["leaders"]}
    assert allin["Isi"]["hunts"] == 3
    assert abs(allin["Isi"]["avg_share"] - (0.75 + 0.5 + 0.1) / 3) < 1e-9
    assert abs(allin["Pal"]["avg_share"] - (0.25 + 0.5 + 0.9) / 3) < 1e-9


def test_leaderboard_cart_rating_from_zero_hp_episodes():
    """Cart board: contiguous/exact zero episodes, near-zero HP ignored,
    missing HP excluded, 4-cart per-hunt cap, average rating drives order."""
    from app.models import Monster, Weapon

    def zero_series(count):
        pts = [(0.0, 1.0)]
        for i in range(count):
            t = 10.0 + 20.0 * i
            pts += [(t - 1.0, 0.5), (t, 0.0), (t + 1.0, 1.0)]
        return pts

    def seed(s):
        s.add_all([Monster(id=27, name="Arkveld"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
                   Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
        s.flush()
        # 2 carts (one double-zero run + one single zero); Pal stays near-zero.
        _leaderboard_hunt(s, 1, [("Isi", 6, 1000.0, False),
                                 ("Pal", 1, 1000.0, False)], health={
            "Isi": [(0.0, 1.0), (10.0, 0.5), (11.0, 0.0), (16.0, 0.0),
                    (17.0, 1.0), (30.0, 0.4), (31.0, 0.0), (36.0, 1.0)],
            "Pal": [(0.0, 1.0), (10.0, 0.0067), (15.0, 0.5), (20.0, 1.0)],
        })
        # 5 transitions but capped at 4 (insurance meal max).
        _leaderboard_hunt(s, 2, [("Isi", 6, 1000.0, False),
                                 ("Pal", 1, 1000.0, False)], health={
            "Isi": zero_series(5),
            "Pal": [(0.0, 1.0), (10.0, 0.8)],
        })
        # Failed hunt: Isi has HP samples (0 carts), Bob never gets HP samples.
        _leaderboard_hunt(s, 3, [("Isi", 6, 1000.0, False),
                                 ("Bob", 1, 1000.0, False)], cleared=False,
                          health={"Isi": [(0.0, 1.0), (10.0, 0.8)]})

    client, _ = make_client(seed)
    board = client.get("/api/leaderboard", params={"metric": "carts"}).json()["leaders"]
    by_name = {r["player"]: r for r in board}
    assert set(by_name) == {"Isi", "Pal"}  # Bob has no HP data
    isi, pal = by_name["Isi"], by_name["Pal"]
    assert isi["hunts"] == 2
    assert isi["carts"] == 6  # 2 + capped 4
    assert isi["max_carts"] == 4
    assert abs(isi["cart_index"] - (0.5 + 1.0) / 2) < 1e-9
    assert pal["hunts"] == 2 and pal["carts"] == 0
    assert pal["max_carts"] == 0 and pal["cart_index"] == 0.0
    assert [r["player"] for r in board] == ["Isi", "Pal"]

    # DPS and damage-share boards carry the same HP-tracked total carts column
    # (Pal has HP samples with zero carts, so 0 rather than a dash).
    share = {r["player"]: r for r in client.get("/api/leaderboard", params={
        "metric": "share", "players": 2}).json()["leaders"]}
    assert share["Isi"]["carts"] == 6 and share["Pal"]["carts"] == 0
    dps = {r["player"]: r for r in client.get(
        "/api/leaderboard").json()["leaders"]}
    assert dps["Isi"]["carts"] == 6 and dps["Pal"]["carts"] == 0
    weapon_dps = client.get("/api/leaderboard",
                            params={"weapon_id": 1}).json()["leaders"]
    assert [(r["player"], r["carts"]) for r in weapon_dps] == [("Pal", 0)]

    # min_hunts counts HP-tracked hunts.
    assert [r["player"] for r in client.get("/api/leaderboard", params={
        "metric": "carts", "min_hunts": 2}).json()["leaders"]] == ["Isi", "Pal"]
    assert client.get("/api/leaderboard", params={
        "metric": "carts", "min_hunts": 3}).json()["leaders"] == []

    # Failed hunt included on request: Isi's third tracked hunt has 0 carts.
    allin = client.get("/api/leaderboard", params={
        "metric": "carts", "include_failed": "true"}).json()["leaders"]
    isi_all = next(r for r in allin if r["player"] == "Isi")
    assert isi_all["hunts"] == 3 and isi_all["carts"] == 6
    assert isi_all["max_carts"] == 4
    assert abs(isi_all["cart_index"] - (0.5 + 1.0) / 3) < 1e-9
    assert {r["player"] for r in allin} == {"Isi", "Pal"}

    # Exact party / weapon filters still apply to the cart board's pool.
    assert client.get("/api/leaderboard", params={
        "metric": "carts", "players": 3}).json()["leaders"] == []
    only_pal = client.get("/api/leaderboard", params={
        "metric": "carts", "weapon_id": 1}).json()["leaders"]
    assert [r["player"] for r in only_pal] == ["Pal"]


def test_leaderboard_carts_dedup_multi_monster_siblings():
    """Sibling hunt rows from one quest duplicate quest-wide HP; cart totals
    and tracked-hunt averages must count the quest instance once."""
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=27, name="Arkveld"),
                   Monster(id=28, name="Gore Magala"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn"),
                   Weapon(id=1, name="GreatSword", weapon_type="GreatSword")])
        s.flush()
        start = datetime(2026, 10, 10, 10, 0)
        # Two target monsters from the same quest: same started_at and HP
        # series on both sibling rows, as import_hunt creates them.
        health = {
            "Isi": [(0.0, 1.0), (10.0, 0.5), (11.0, 0.0), (16.0, 0.0),
                    (17.0, 1.0), (30.0, 0.4), (31.0, 0.0), (36.0, 1.0)],
            "Pal": [(0.0, 1.0), (10.0, 0.8), (20.0, 1.0)],
        }
        _leaderboard_hunt(s, 1, [("Isi", 6, 1000.0, False),
                                 ("Pal", 1, 1000.0, False)],
                          health=health, start=start, monster_id=27,
                          monster_name="Arkveld")
        _leaderboard_hunt(s, 2, [("Isi", 6, 1000.0, False),
                                 ("Pal", 1, 1000.0, False)],
                          health=health, start=start, monster_id=28,
                          monster_name="Gore Magala")
        # A separate quest instance adds one more cart for Isi (same monster as
        # the second sibling so filtering by Arkveld isolates the sibling pair).
        _leaderboard_hunt(s, 3, [("Isi", 6, 1000.0, False),
                                 ("Pal", 1, 1000.0, False)],
                          health={"Isi": [(0.0, 1.0), (5.0, 0.4),
                                          (6.0, 0.0), (11.0, 1.0)],
                                  "Pal": [(0.0, 1.0), (5.0, 0.9)]},
                          monster_id=28, monster_name="Gore Magala")

    client, _ = make_client(seed)
    board = {r["player"]: r for r in client.get(
        "/api/leaderboard", params={"metric": "carts"}).json()["leaders"]}
    isi, pal = board["Isi"], board["Pal"]
    # 2 carts in the duo-sibling quest (once, not twice) + 1 in the other.
    assert isi["carts"] == 3
    assert isi["hunts"] == 2
    assert isi["max_carts"] == 2
    assert abs(isi["cart_index"] - (0.5 + 0.25) / 2) < 1e-9
    assert pal["carts"] == 0 and pal["hunts"] == 2
    # Total carts on the other boards use the same quest-instance dedupe.
    share = {r["player"]: r for r in client.get("/api/leaderboard", params={
        "metric": "share", "players": 2}).json()["leaders"]}
    assert share["Isi"]["carts"] == 3 and share["Pal"]["carts"] == 0

    # Filtering to one monster still counts that quest instance once.
    arkveld = {r["player"]: r for r in client.get("/api/leaderboard", params={
        "metric": "carts", "monster_id": 27}).json()["leaders"]}
    assert arkveld["Isi"]["carts"] == 2 and arkveld["Isi"]["hunts"] == 1


def test_leaderboard_carts_empty_without_hp_data():
    client, _ = make_client(seed_two_hunts)
    assert client.get("/api/leaderboard",
                      params={"metric": "carts"}).json()["leaders"] == []


def test_pins():
    client, _ = make_client(seed_two_hunts)
    assert client.get("/api/players/pins").json() == {"pins": []}
    isi_id = next(p["id"] for p in
                  client.get("/api/filter-options").json()["players"] if p["name"] == "Isi")
    assert client.post(f"/api/players/{isi_id}/pin").json()["pinned"] is True
    pins = client.get("/api/players/pins").json()["pins"]
    assert [p["name"] for p in pins] == ["Isi"]
    assert client.delete(f"/api/players/{isi_id}/pin").json()["pinned"] is False
    assert client.get("/api/players/pins").json() == {"pins": []}
    assert client.post("/api/players/9999/pin").status_code == 404


def test_migration_backfills_old_db():
    import sqlite3

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    _TEST_DBS.append(path)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE hunts (id INTEGER PRIMARY KEY, monster_id INTEGER, "
                "started_at TIMESTAMP)")
    con.execute("CREATE TABLE hunt_players (hunt_id INTEGER, player_id INTEGER)")
    con.commit()
    con.close()
    from app.db import init_db
    init_db(path)
    con = sqlite3.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(hunts)")}
    hp_cols = {r[1] for r in con.execute("PRAGMA table_info(hunt_players)")}
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert {"quest_id", "quest_stars", "monster_max_hp", "monster_crown"} <= cols
    assert {"gear_raw", "gear_element", "gear_affinity", "hunter_rank"} <= hp_cols
    assert "weapon_identities" in tables


def _seed_gear_hunts(s):
    """Two hunts: one with a gear fingerprint (auto-creates identity),
    one without (Unknown). Returns (isi_id, identity_id)."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    s.add_all([Monster(id=8, name="Lagiacrus"),
               Weapon(id=5, name="HuntingHorn", weapon_type="HuntingHorn")])
    s.flush()
    gear = {"raw": 264.0, "element": 560.0, "affinity": 20.0}
    hunt1, _, _ = upsert_hunt(s, {
        "quest_id_external": "g1", "dedup_hash": "gear1",
        "monster_id": 8, "_monster_name": "Lagiacrus",
        "started_at": datetime(2026, 9, 7, 4, 0),
        "ended_at": datetime(2026, 9, 7, 4, 5),
        "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
        "hunterpie_version": "t", "game_version": "g",
        "players": [{"display_name": "Isi", "weapon_id": 5, "gear": gear,
                     "total_damage": 9000.0, "peak_dps": 60.0,
                     "is_supporter": False}],
        "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                       "cumulative_damage": 4500.0, "instant_dps": 40.0},
                      {"display_name": "Isi", "ts_offset_seconds": 20.0,
                       "cumulative_damage": 9000.0, "instant_dps": 40.0}],
        "events": [],
    })
    upsert_hunt(s, {
        "quest_id_external": "g2", "dedup_hash": "gear2",
        "monster_id": 8, "_monster_name": "Lagiacrus",
        "started_at": datetime(2026, 9, 7, 5, 0),
        "ended_at": datetime(2026, 9, 7, 5, 5),
        "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
        "hunterpie_version": "t", "game_version": "g",
        "players": [{"display_name": "Isi", "weapon_id": 5,
                     "total_damage": 8000.0, "peak_dps": 55.0,
                     "is_supporter": False}],
        "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                       "cumulative_damage": 4000.0, "instant_dps": 40.0},
                      {"display_name": "Isi", "ts_offset_seconds": 20.0,
                       "cumulative_damage": 8000.0, "instant_dps": 40.0}],
        "events": [],
    })
    from sqlalchemy import select

    from app.models import Player, WeaponIdentity
    isi_id = s.execute(select(Player.id)
                       .where(Player.display_name == "Isi")).scalar_one()
    identity = s.execute(select(WeaponIdentity)).scalars().all()
    assert len(identity) == 1
    return isi_id, identity[0].id


def test_gear_import_creates_identity_and_variants():
    client, s = make_client()
    isi_id, identity_id = _seed_gear_hunts(s)
    body = client.get(f"/api/players/{isi_id}/variants").json()
    assert body["unknown_hunts"] == 1
    assert len(body["variants"]) == 1
    v = body["variants"][0]
    assert (v["raw"], v["element"], v["affinity"]) == (264.0, 560.0, 20.0)
    assert v["hunts"] == 1 and v["label"] is None
    # label-once
    renamed = client.patch(f"/api/weapon-identities/{identity_id}",
                           json={"label": "Artian Horn III"}).json()
    assert renamed["label"] == "Artian Horn III"
    assert client.patch("/api/weapon-identities/9999",
                        json={"label": "x"}).status_code == 404
    # label surfaces on high-scores + progress + curve
    scores = client.get("/api/high-scores").json()["scores"]
    assert all(s["variant"] == "Artian Horn III" for s in scores
               if s["hunt_id"] == 1)
    assert all(s["variant"] is None for s in scores if s["hunt_id"] == 2)
    prog = client.get("/api/progress").json()["points"]
    assert {p["variant"] for p in prog} == {"Artian Horn III", None}
    hunt_id = client.get("/api/hunts").json()["hunts"][0]["id"]
    curve = client.get(f"/api/hunts/{hunt_id}/curve").json()
    assert set(curve["players"][0]) >= {"player", "weapon", "variant", "points"}


def test_variant_filter_narrows_scoped_queries():
    client, s = make_client()
    isi_id, identity_id = _seed_gear_hunts(s)
    params = {"player_ids": str(isi_id), "variant_id": identity_id}
    assert {s["hunt_id"] for s in
            client.get("/api/high-scores", params=params).json()["scores"]} == {1}
    assert {p["hunt_id"] for p in
            client.get("/api/progress", params=params).json()["points"]} == {1}
    assert {p["hunt_id"] for p in
            client.get("/api/compare", params=params).json()["points"]} == {1}
    assert client.get("/api/weapons", params=params).json()["weapons"][0]["hunts"] == 1
    assert {p["pairing"] for p in
            client.get("/api/synergy", params=params).json()["pairings"]} == {"Isi"}
    # unknown-variant pseudo id narrows to the gear-less hunt
    unk = dict(params, variant_id=0)
    assert {s["hunt_id"] for s in
            client.get("/api/high-scores", params=unk).json()["scores"]} == {2}
    # bogus identity id narrows to nothing; multi-hunter scope ignores variant
    assert client.get("/api/high-scores",
                      params={"player_ids": str(isi_id),
                              "variant_id": 9999}).json()["scores"] == []
    assert len(client.get(
        "/api/high-scores",
        params={"player_ids": f"{isi_id},999",
                "variant_id": identity_id}).json()["scores"]) == 2


def test_variant_groups_cluster_similar_stats():
    """Unit: near-identical builds group; distant, raw-vs-elemental,
    affinity-split and cross-weapon pairs never do."""
    from app.variants import cluster_weapon_variants

    def fp(w, raw, ele, aff, pos=0):
        return {"_pos": pos, "weapon_type": w, "raw": raw,
                "element": ele, "affinity": aff}

    # user's example: 500/300 vs 520/325 (4% raw, 8% ele) -> one group
    groups = cluster_weapon_variants(
        [fp("Hammer", 500.0, 300.0, 0.0, 0),
         fp("Hammer", 520.0, 325.0, 5.0, 1)])
    assert len(groups) == 1 and len(groups[0]) == 2
    # distant stats split
    groups = cluster_weapon_variants(
        [fp("Hammer", 500.0, 300.0, 0.0, 0),
         fp("Hammer", 900.0, 100.0, 0.0, 1)])
    assert len(groups) == 2
    # raw (0 ele) vs elemental never groups
    groups = cluster_weapon_variants(
        [fp("Hammer", 510.0, 0.0, 0.0, 0),
         fp("Hammer", 500.0, 300.0, 0.0, 1)])
    assert len(groups) == 2
    # affinity 25 points apart splits
    groups = cluster_weapon_variants(
        [fp("Hammer", 500.0, 300.0, 0.0, 0),
         fp("Hammer", 505.0, 305.0, 25.0, 1)])
    assert len(groups) == 2
    # same stats, different weapon types never group
    groups = cluster_weapon_variants(
        [fp("Hammer", 500.0, 300.0, 0.0, 0),
         fp("Greatsword", 500.0, 300.0, 0.0, 1)])
    assert len(groups) == 2


def test_variant_group_filter_unions_group_hunts():
    """Group key narrows scoped queries to the union of the group's hunts;
    single-identity filtering stays exact."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    client, s = make_client()
    s.add_all([Monster(id=8, name="Lagiacrus"),
               Weapon(id=9, name="Hammer", weapon_type="Hammer")])
    s.flush()
    gears = [{"raw": 500.0, "element": 300.0, "affinity": 0.0},
             {"raw": 520.0, "element": 325.0, "affinity": 5.0},
             {"raw": 900.0, "element": 100.0, "affinity": 0.0}]
    hunt_ids = []
    for i, gear in enumerate(gears):
        hunt, _, _ = upsert_hunt(s, {
            "quest_id_external": f"vg{i}", "dedup_hash": f"vgh{i}",
            "monster_id": 8, "_monster_name": "Lagiacrus",
            "started_at": datetime(2026, 9, 7, 6 + i, 0),
            "ended_at": datetime(2026, 9, 7, 6 + i, 5),
            "quest_time_seconds": 300.0, "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": "Isi", "weapon_id": 9, "gear": gear,
                         "total_damage": 9000.0, "peak_dps": 60.0,
                         "is_supporter": False}],
            "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                           "cumulative_damage": 4500.0, "instant_dps": 40.0}],
            "events": [],
        })
        hunt_ids.append(hunt.id)
    from sqlalchemy import select

    from app.models import Player
    isi_id = s.execute(select(Player.id).where(
        Player.display_name == "Isi")).scalar_one()
    body = client.get(f"/api/players/{isi_id}/variants").json()
    assert len(body["variants"]) == 3
    by_raw = {v["raw"]: v for v in body["variants"]}
    assert by_raw[500.0]["group"] == by_raw[520.0]["group"] != \
        by_raw[900.0]["group"]
    key = by_raw[500.0]["group"]
    assert key.startswith("g:Hammer:")
    params = {"player_ids": str(isi_id), "variant_id": key}
    assert {x["hunt_id"] for x in
            client.get("/api/high-scores", params=params).json()["scores"]} == \
        set(hunt_ids[:2])
    assert {p["hunt_id"] for p in
            client.get("/api/progress", params=params).json()["points"]} == \
        set(hunt_ids[:2])
    # bogus group key narrows to nothing
    assert client.get("/api/high-scores",
                      params={"player_ids": str(isi_id),
                              "variant_id": "g:Hammer:99"}).json()["scores"] == []


def test_high_scores_weapon_filter_features_weapon_user():
    """Weapon filter narrows the pool to weapon users, scoped or not.

    Regression: unscoped, the filter was checked against the party top-DPS
    player, so hunts where a non-top player used the weapon vanished — while
    scoping to that hunter showed them (adding a filter widened results).
    """
    client, _ = make_client(seed_two_hunts)
    # Hunt 2: Isi (HuntingHorn) tops DPS, Pal (GreatSword) does not.
    # Unscoped GreatSword filter must still list hunt 2, featuring Pal.
    scores = client.get("/api/high-scores", params={"weapon_id": 1}).json()["scores"]
    assert len(scores) == 1
    assert scores[0]["hunt_id"] == 2
    assert scores[0]["player"] == "Pal"
    # HuntingHorn filter lists both hunts, featuring Isi each time.
    scores = client.get("/api/high-scores", params={"weapon_id": 6}).json()["scores"]
    assert {s["hunt_id"] for s in scores} == {1, 2}
    assert {s["player"] for s in scores} == {"Isi"}


def test_progress_improvement():
    client, s = make_client(seed_two_hunts)
    res = client.get("/api/progress/improvement").json()
    assert "top_hunters" in res
    from sqlalchemy import select

    from app.models import Player
    isi_id = s.execute(select(Player.id).where(Player.display_name == "Isi")).scalar_one()
    p_res = client.get(f"/api/progress/improvement?player_id={isi_id}").json()
    assert p_res["player_id"] == isi_id
    assert "groups" in p_res


def test_progress_improvement_weapon_filter():
    """Weapon filter on /progress/improvement narrows results to hunts with that weapon."""
    client, s = make_client(seed_two_hunts)
    # Isi uses HuntingHorn (id=6) in both hunts; Pal uses GreatSword (id=1) in hunt 2.
    # Without filter: top_hunters should include Isi (qualifying groups with >1 instance).
    res_all = client.get("/api/progress/improvement").json()
    assert "top_hunters" in res_all
    assert any(h["player_name"] == "Isi" for h in res_all["top_hunters"])

    # Filter to GreatSword (id=1): only Pal's hunts, but Pal has only 1 instance → no qualifying groups.
    res_gs = client.get("/api/progress/improvement", params={"weapon_id": 1}).json()
    assert "top_hunters" in res_gs
    assert all(h["player_name"] != "Isi" for h in res_gs["top_hunters"])

    # Filter to HuntingHorn (id=6): Isi's 2 hunts on Xu Wu qualify (same monster, >1 instance).
    res_hh = client.get("/api/progress/improvement", params={"weapon_id": 6}).json()
    assert "top_hunters" in res_hh
    isi_hh = [h for h in res_hh["top_hunters"] if h["player_name"] == "Isi"]
    assert len(isi_hh) == 1
    assert isi_hh[0]["qualifying_groups_count"] >= 1

    # Scoped to Isi + weapon filter still returns player data.
    from sqlalchemy import select

    from app.models import Player
    isi_id = s.execute(select(Player.id).where(Player.display_name == "Isi")).scalar_one()
    p_res = client.get(f"/api/progress/improvement?player_id={isi_id}&weapon_id=6").json()
    assert p_res["player_id"] == isi_id
    assert "groups" in p_res


def test_progress_improvement_unknown_player_fallback():
    """Unknown player_id returns a named empty payload, not player_name=''."""
    client, _ = make_client(seed_two_hunts)
    res = client.get("/api/progress/improvement", params={"player_id": 99999}).json()
    assert res["player_id"] == 99999
    assert res["groups"] == []
    assert res["player_name"] == "Player 99999"


def test_progress_improvement_multi_scope_and_filters():
    """player_ids narrows the ranking; monster filter + top_n clamp work."""
    from sqlalchemy import select

    from app.models import Player
    client, s = make_client(seed_two_hunts)
    isi_id = s.execute(select(Player.id).where(Player.display_name == "Isi")).scalar_one()
    pal_id = s.execute(select(Player.id).where(Player.display_name == "Pal")).scalar_one()

    scoped = client.get("/api/progress/improvement",
                        params={"player_ids": f"{isi_id},{pal_id}"}).json()
    assert "top_hunters" in scoped
    assert {h["player_id"] for h in scoped["top_hunters"]} <= {isi_id, pal_id}

    # Monster filter to Xu Wu (31) keeps Isi; bogus monster empties ranking.
    assert any(h["player_name"] == "Isi" for h in client.get(
        "/api/progress/improvement", params={"monster_id": 31}).json()["top_hunters"])
    assert client.get("/api/progress/improvement",
                      params={"monster_id": 9999}).json()["top_hunters"] == []

    # Out-of-range top_n is a 422 (validated at the API boundary).
    bad = client.get("/api/progress/improvement", params={"top_n": 0})
    assert bad.status_code == 422

    # Trend stats present on qualifying groups.
    detail = client.get("/api/progress/improvement",
                        params={"player_id": isi_id}).json()
    assert detail["groups"], "Isi should have a qualifying Xu Wu group"
    g = detail["groups"][0]
    for key in ("median_dps", "best_dps", "slope_per_hunt",
                "first_clear_s", "latest_clear_s", "clear_pct_improvement"):
        assert key in g


def _export_doc(hash_: str = "IMPORTOK"):
    """Minimal HuntExports-schema doc (mirrors tests/test_import_hunt)."""
    return {
        "game_type": 2,
        "started_at": "2026-09-06T03:33:06.0749492Z",
        "finished_at": "2026-09-06T03:36:02.3393534Z",
        "uploaded_at": "2026-09-06T03:36:02.3393534Z",
        "quest": {"id": 543, "type": 0, "deaths": 0, "max_deaths": 3,
                  "level": 1, "stars": 6},
        "players": [{
            "name": "Isi", "weapon": 5, "is_hunterpie_user": True,
            "damages": [
                {"damage": 57.0, "dealt_at": "2026-09-06T03:33:30.7341915Z"},
                {"damage": 126.0, "dealt_at": "2026-09-06T03:36:12.4542845Z"},
            ],
            "abnormalities": [],
        }],
        "monsters": [{
            "id": 31, "variant": 5, "max_health": 18450.0, "crown": 0,
            "enrage": {"activations": []},
            "hunt_started_at": "2026-09-06T03:33:30.7334751Z",
            "hunt_finished_at": "2026-09-06T03:36:12.4631848Z",
            "hunt_type": 1, "health_steps": [],
        }],
        "hash": hash_,
    }


def _run_import(client, **params):
    """POST /api/import then poll /api/import/status until terminal."""
    import time
    job_id = client.post("/api/import", params=params).json()["job_id"]
    for _ in range(200):
        st = client.get("/api/import/status",
                        params={"job_id": job_id}).json()
        if st["state"] in ("done", "error"):
            return st
        time.sleep(0.05)
    raise AssertionError("import job did not finish in time")


def test_import_endpoint(tmp_path, monkeypatch):
    import json
    (tmp_path / "a.json").write_text(json.dumps(_export_doc()))
    (tmp_path / "bad.json").write_text("{not json")
    monkeypatch.setenv("HUNT_EXPORTS", str(tmp_path))
    client, _ = make_client()
    assert client.get("/api/health").json()["hunts"] == 0

    res = _run_import(client)
    assert res["state"] == "done"
    assert res["imported"] == 1 and len(res["imported_ids"]) == 1
    assert len(res["errors"]) == 1 and res["errors"][0]["file"] == "bad.json"
    assert client.get("/api/health").json()["hunts"] == 1

    # second run is a manifest skip: nothing parsed, nothing duplicated
    res2 = _run_import(client)
    assert res2["imported"] == 0 and res2["duplicates"] == 0
    assert res2["skipped_manifest"] == 1  # bad.json is retried, a.json skipped

    # force=1 rechecks everything: a.json re-parses and dedups by hash
    res3 = _run_import(client, force=1)
    assert res3["skipped_manifest"] == 0
    assert res3["imported"] == 0 and res3["duplicates"] == 1

    # missing dir -> 404
    monkeypatch.setenv("HUNT_EXPORTS", str(tmp_path / "nope"))
    assert client.post("/api/import").status_code == 404

    # unknown job -> 404
    assert client.get("/api/import/status",
                      params={"job_id": "nope"}).status_code == 404


def test_import_skips_changed_file_only_by_manifest(tmp_path, monkeypatch):
    """Touching a file (size change) reprocesses just that file; the dedup
    hash safety net counts it a duplicate and the manifest refreshes."""
    import json
    import os
    (tmp_path / "a.json").write_text(json.dumps(_export_doc()))
    monkeypatch.setenv("HUNT_EXPORTS", str(tmp_path))
    client, _ = make_client()
    assert _run_import(client)["imported"] == 1

    # rewrite with extra whitespace: same hunt, new size+mtime
    (tmp_path / "a.json").write_text(json.dumps(_export_doc(), indent=2))
    os.utime(tmp_path / "a.json", (0, 0))
    res = _run_import(client)
    assert res["imported"] == 0 and res["duplicates"] == 1
    assert res["skipped_manifest"] == 0
    # manifest refreshed: next run skips again
    assert _run_import(client)["skipped_manifest"] == 1


def test_import_content_duplicate_under_new_name(tmp_path, monkeypatch):
    """Same hunt content under a different filename is a manifest miss but
    a dedup-hash hit: no double hunt."""
    import json
    import shutil
    (tmp_path / "a.json").write_text(json.dumps(_export_doc()))
    monkeypatch.setenv("HUNT_EXPORTS", str(tmp_path))
    client, _ = make_client()
    assert _run_import(client)["imported"] == 1
    shutil.copy(tmp_path / "a.json", tmp_path / "b.json")
    res = _run_import(client)
    assert res["imported"] == 0 and res["duplicates"] == 1
    assert client.get("/api/health").json()["hunts"] == 1


def test_import_records_manifest_for_targetless_files(tmp_path, monkeypatch):
    """Files that parse but register no hunts are still manifested, so
    repeat runs never re-parse them."""
    import json
    doc = _export_doc()
    doc["monsters"][0]["health_steps"] = [
        {"time": "2026-09-06T03:34:00.0Z", "percentage": 0.99}]
    (tmp_path / "idle.json").write_text(json.dumps(doc))
    monkeypatch.setenv("HUNT_EXPORTS", str(tmp_path))
    client, _ = make_client()
    first = _run_import(client)
    assert first["imported"] == 0 and first["duplicates"] == 0
    second = _run_import(client)
    assert second["skipped_manifest"] == 1 and not second["errors"]


def test_delete_hunt_hides_everywhere_and_restores():
    """DELETE /hunts/{id} removes a hunt from every view (including the
    manager's ignored listing); the row stays hidden after a re-import and
    can be restored from the "show deleted" view."""
    client, _ = make_client(seed_two_hunts)
    assert client.delete("/api/hunts/9999").status_code == 404
    assert client.post("/api/hunts/9999/restore").status_code == 404

    assert client.delete("/api/hunts/2").json() == {"id": 2, "deleted": True}
    assert client.get("/api/health").json()["hunts"] == 1
    assert [h["id"] for h in client.get("/api/hunts").json()["hunts"]] == [1]
    # ignored-listing callers still don't see a deleted hunt
    assert [h["id"] for h in client.get(
        "/api/hunts", params={"include_ignored": 1}).json()["hunts"]] == [1]
    assert [s["hunt_id"] for s in client.get(
        "/api/high-scores", params={"include_ignored": 1}).json()["scores"]] == [1]

    # per-hunt endpoints 404 and a stale tab can't toggle it back
    assert client.get("/api/hunts/2/curve").status_code == 404
    assert client.get("/api/hunts/2/highlights").status_code == 404
    assert client.patch("/api/hunts/2/ignore",
                        json={"ignored": True}).status_code == 404
    assert client.delete("/api/hunts/2").status_code == 404

    # the manager's "show deleted" view lists it with the flag
    shown = client.get("/api/hunts", params={"include_ignored": 1,
                                             "include_deleted": 1}).json()["hunts"]
    assert [(h["id"], h["deleted"]) for h in shown] == [(2, True), (1, False)]

    assert client.post("/api/hunts/2/restore").json() == {
        "id": 2, "deleted": False}
    assert client.get("/api/health").json()["hunts"] == 2
    assert [s["hunt_id"] for s in client.get(
        "/api/high-scores").json()["scores"]] == [2, 1, 2]


def test_batch_delete_hunts_is_soft_and_restorable():
    client, _ = make_client(seed_two_hunts)
    ids = [h["id"] for h in client.get("/api/hunts").json()["hunts"]]
    assert len(ids) == 2

    res = client.post("/api/hunts/batch-delete",
                      json={"ids": ids + [9999, ids[0]]})
    assert res.status_code == 200
    body = res.json()
    assert set(body["deleted"]) == set(ids)
    assert body["skipped"] == [9999]
    assert client.get("/api/hunts").json()["hunts"] == []
    assert client.get("/api/health").json()["hunts"] == 0
    shown = client.get("/api/hunts", params={"include_ignored": 1,
                                             "include_deleted": 1}).json()["hunts"]
    assert {h["id"] for h in shown} == set(ids)
    assert all(h["deleted"] for h in shown)

    # Repeating skips already-deleted rows; restore remains per hunt.
    again = client.post("/api/hunts/batch-delete", json={"ids": ids}).json()
    assert again == {"deleted": [], "skipped": ids}
    assert client.post(f"/api/hunts/{ids[0]}/restore").status_code == 200
    visible = client.get("/api/hunts").json()["hunts"]
    assert [h["id"] for h in visible] == [ids[0]]


def test_batch_delete_accepts_more_than_a_hunts_page():
    """Select all can exceed the 2000-row /hunts response cap."""
    client, _ = make_client(seed_two_hunts)
    ids = [h["id"] for h in client.get("/api/hunts").json()["hunts"]]
    missing = list(range(100000, 101999))  # +2 real ids = 2001 total
    res = client.post("/api/hunts/batch-delete", json={"ids": ids + missing})
    assert res.status_code == 200
    body = res.json()
    assert set(body["deleted"]) == set(ids)
    assert body["skipped"] == missing


def test_ignore_hunt_hides_everywhere_and_restores():
    """PATCH /hunts/{id}/ignore hides the hunt from every stat view;
    include_ignored=1 reveals it with the flag; un-ignoring restores."""
    client, _ = make_client(seed_two_hunts)
    assert client.get("/api/health").json()["hunts"] == 2
    assert client.patch("/api/hunts/9999/ignore",
                        json={"ignored": True}).status_code == 404

    body = client.patch("/api/hunts/2/ignore", json={"ignored": True}).json()
    assert body == {"id": 2, "ignored": True}

    assert client.get("/api/health").json()["hunts"] == 1
    assert [s["hunt_id"] for s in client.get(
        "/api/high-scores").json()["scores"]] == [1]
    assert client.get("/api/progress").json()["points"] == [
        p for p in client.get("/api/progress").json()["points"]
        if p["hunt_id"] == 1]
    assert all(h["id"] == 1 for h in client.get("/api/hunts").json()["hunts"])

    # hidden by default, visible with flag + ignored marker
    assert client.get("/api/hunts").json()["hunts"][0]["ignored"] is False
    shown = client.get("/api/high-scores",
                       params={"include_ignored": 1}).json()["scores"]
    assert {s["hunt_id"] for s in shown} == {1, 2}
    assert [s["ignored"] for s in shown if s["hunt_id"] == 2] == [True, True]

    # restore
    assert client.patch("/api/hunts/2/ignore",
                        json={"ignored": False}).json()["ignored"] is False
    assert client.get("/api/health").json()["hunts"] == 2
    assert [s["hunt_id"] for s in client.get(
        "/api/high-scores").json()["scores"]] == [2, 1, 2]




def test_party_size_filter():
    """?players=N narrows hunt-pool endpoints to N-hunter hunts (seed has
    a solo hunt 1 and a duo hunt 2); absent = all sizes."""
    client, _s = make_client(seed_two_hunts)
    solo = client.get("/api/hunts", params={"players": 1}).json()["hunts"]
    assert [h["id"] for h in solo] == [1]
    duo = client.get("/api/hunts", params={"players": 2}).json()["hunts"]
    assert [h["id"] for h in duo] == [2]
    assert client.get("/api/hunts", params={"players": 4}).json()["hunts"] == []
    assert len(client.get("/api/hunts").json()["hunts"]) == 2
    pts = client.get("/api/progress", params={"players": 1}).json()["points"]
    assert {p["hunt_id"] for p in pts} == {1}
    leads = client.get(
        "/api/leaderboard", params={"players": 1}).json()["leaders"]
    assert [L["player"] for L in leads] == ["Isi"]
    scores = client.get(
        "/api/high-scores", params={"players": 2}).json()["scores"]
    assert [s["hunt_id"] for s in scores] == [2, 2]


def test_case_variants_stay_separate():
    """No rename review: different casing is a different hunter."""
    from datetime import datetime

    from sqlalchemy import select

    from app.ingest import upsert_hunt
    from app.models import Monster, Player, Weapon

    client, s = make_client()
    s.add_all([Monster(id=31, name="Xu Wu"),
               Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
    s.flush()

    def payload(ext, name):
        return {
            "quest_id_external": ext, "monster_id": 31,
            "started_at": datetime(2026, 9, 6, 3, 0),
            "ended_at": datetime(2026, 9, 6, 3, 3),
            "quest_time_seconds": 180.0, "cart_count": 0, "cleared": True,
            "hunterpie_version": "t", "game_version": "g",
            "players": [{"display_name": name, "weapon_id": 6,
                         "total_damage": 1000.0, "peak_dps": 50.0,
                         "is_supporter": False}],
            "snapshots": [], "events": [],
        }

    upsert_hunt(s, payload("a1", "Isi"))
    _, _, warnings = upsert_hunt(s, payload("a2", "ISI"))
    assert not any("rename-review" in w for w in warnings)
    assert client.get("/api/players/aliases").json()["aliases"] == []
    names = sorted(p.display_name for p in
                   s.execute(select(Player)).scalars())
    assert names == ["ISI", "Isi"]


def test_health_reports_versions():
    client, _ = make_client(seed_two_hunts)
    health = client.get("/api/health").json()
    assert health["status"] == "ok" and health["hunts"] == 2
    assert health["hunterpie_version"] == "t"
    assert health["game_version"] == "g"


def test_health_reports_detected_sources(monkeypatch, tmp_path):
    from app import import_hunt

    hp = tmp_path / "HuntExports"
    hp.mkdir()
    monkeypatch.setattr(import_hunt, "_hunterpie_dir_candidates", lambda: [hp])
    monkeypatch.setattr(import_hunt, "_reframework_dir_candidates", lambda: [])
    monkeypatch.setattr(import_hunt, "_bundled_fork_candidates", lambda: [])

    client, _ = make_client(seed_two_hunts)
    sources = client.get("/api/health").json()["sources"]
    assert sources == [{"kind": "hunterpie", "path": str(hp)}]


def test_health_reports_app_version():
    from app.version import APP_VERSION

    client, _ = make_client(seed_two_hunts)
    assert client.get("/api/health").json()["app_version"] == APP_VERSION


def test_health_reports_mod_status_without_mod_hunts():
    from app.version import bundled_mod_version

    client, _ = make_client(seed_two_hunts)
    mod = client.get("/api/health").json()["mod"]
    assert mod == {"expected": bundled_mod_version(),
                   "installed": None, "outdated": False}


def test_health_flags_outdated_mod_after_app_update():
    """Newest mod dump older than the bundled HuntDumper -> reinstall notice."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=31, name="Xu Wu"),
                   Weapon(id=6, name="HuntingHorn",
                          weapon_type="HuntingHorn")])
        s.flush()
        upsert_hunt(s, {
            "quest_id_external": "q-old", "dedup_hash": "h-old",
            "monster_id": 31, "_monster_name": "Xu Wu",
            "started_at": datetime(2026, 9, 1, 3, 0),
            "ended_at": datetime(2026, 9, 1, 3, 5),
            "hunterpie_version": "t", "game_version": "g",
            "source": "reframework", "mod_version": "0.0.1",
            "players": [{"display_name": "Isi", "weapon_id": 6,
                         "total_damage": 100.0, "peak_dps": 10.0,
                         "is_supporter": False}],
            "snapshots": [],
        })

    client, _ = make_client(seed)
    mod = client.get("/api/health").json()["mod"]
    assert mod["installed"] == "0.0.1"
    assert mod["outdated"] is True


def test_version_lt_pads_missing_parts():
    from app.version import version_lt

    assert version_lt("0.10.9", "0.11.0")
    assert not version_lt("0.11", "0.11.0")
    assert not version_lt("0.11.0", "0.11")
    assert not version_lt(None, "0.11.0")


def test_bundled_mod_version_matches_lua():
    """APP's copy and the shipped Lua must never drift."""
    import re
    from pathlib import Path

    from app.version import bundled_mod_version

    lua = (Path(__file__).resolve().parent.parent.parent
           / "reframework" / "hunt_dumper.lua").read_text(encoding="utf-8")
    m = re.search(r'^local VERSION = "([^"]+)"', lua, re.M)
    assert m and bundled_mod_version() == m.group(1)


def _isolate_sources(monkeypatch):
    """No host auto-detected folders: tests control every scanned dir."""
    from app import import_hunt

    monkeypatch.setattr(import_hunt, "_hunterpie_dir_candidates", lambda: [])
    monkeypatch.setattr(import_hunt, "_reframework_dir_candidates", lambda: [])
    monkeypatch.setattr(import_hunt, "_bundled_fork_candidates", lambda: [])
    monkeypatch.delenv("HUNT_EXPORTS", raising=False)


def test_settings_roundtrip_adds_detected_source(tmp_path, monkeypatch):
    from app import settings as app_settings

    _isolate_sources(monkeypatch)
    folder = tmp_path / "MO2" / "overwrite" / "reframework" / "data" / "HuntExports"
    folder.mkdir(parents=True)
    client, _ = make_client()

    assert client.get("/api/settings").json() == {
        "export_dirs": [], "missing": [], "detected": [], "env_override": False,
        "dps_window": "quest", "quest_targets_only": False,
        "hunterpie_only": False}

    body = client.put("/api/settings",
                      json={"export_dirs": [str(folder)]}).json()
    assert body["export_dirs"] == [str(folder)]
    assert body["missing"] == []
    assert {"kind": "reframework", "path": str(folder)} in body["detected"]
    assert client.get("/api/settings").json()["export_dirs"] == [str(folder)]
    assert app_settings.settings_path().exists()


def test_settings_dps_window_roundtrip_and_validation(tmp_path, monkeypatch):
    _isolate_sources(monkeypatch)
    client, _ = make_client()

    body = client.put("/api/settings", json={"dps_window": "quest"}).json()
    assert body["dps_window"] == "quest"
    assert client.get("/api/settings").json()["dps_window"] == "quest"
    # export_dirs untouched by a window-only PUT
    assert client.get("/api/settings").json()["export_dirs"] == []
    # invalid values rejected, stored value kept
    res = client.put("/api/settings", json={"dps_window": "bogus"})
    assert res.status_code == 422
    assert client.get("/api/settings").json()["dps_window"] == "quest"


def test_whats_new_seen_persists_server_side():
    """The acknowledged release note lives in settings, not localStorage."""
    client, _ = make_client(seed_two_hunts)
    assert client.get("/api/health").json()["whats_new_seen"] == ""

    assert client.post("/api/whats-new/seen",
                       json={"version": "1.2.4"}).json() == {"seen": "1.2.4"}
    assert client.get("/api/health").json()["whats_new_seen"] == "1.2.4"

    # A settings PUT (Settings menu) must not wipe the marker.
    client.put("/api/settings", json={"export_dirs": []})
    assert client.get("/api/health").json()["whats_new_seen"] == "1.2.4"
    assert client.post("/api/whats-new/seen", json={}).status_code == 422


def test_settings_quest_targets_only_filters_and_restores():
    """The quest-objective setting hides non-target hunts (like Ignore),
    restores them when switched off, and never overrides a manual ignore."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=27, name="Arkveld"),
                   Monster(id=2, name="Guardian Rathalos"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()
        same_start = datetime(2026, 11, 10, 23, 43)
        for mid, is_target in ((27, True), (2, False)):
            upsert_hunt(s, {
                "quest_id_external": "q-ark", "dedup_hash": f"d{mid}",
                "monster_id": mid, "started_at": same_start,
                "ended_at": same_start + timedelta(minutes=3),
                "quest_time_seconds": 180, "cart_count": 0, "cleared": True,
                "is_target": is_target,
                "hunterpie_version": "t", "game_version": "g",
                "players": [{"display_name": "Isi", "weapon_id": 6,
                             "total_damage": 1000.0, "peak_dps": 50.0,
                             "is_supporter": False}],
                "snapshots": [], "events": [],
            })

    client, _ = make_client(seed)

    def names(**params):
        return sorted(h["monster"] for h in
                      client.get("/api/hunts", params=params).json()["hunts"])

    assert names() == ["Arkveld", "Guardian Rathalos"]

    body = client.put("/api/settings", json={"quest_targets_only": True}).json()
    assert body["quest_targets_only"] is True
    assert body["filter_applied"] == 1
    assert names() == ["Arkveld"]
    assert names(include_ignored=1) == ["Arkveld", "Guardian Rathalos"]

    # Manually ignore the target, then switch the filter off: only the
    # auto-hidden non-target comes back (manual ignores are kept).
    listed = client.get("/api/hunts", params={"include_ignored": 1}).json()["hunts"]
    ark_id = next(h["id"] for h in listed if h["monster"] == "Arkveld")
    client.patch(f"/api/hunts/{ark_id}/ignore", json={"ignored": True})
    body = client.put("/api/settings", json={"quest_targets_only": False}).json()
    assert body["quest_targets_only"] is False
    assert body["filter_applied"] == 1
    shown = {h["monster"]: h["ignored"] for h in
             client.get("/api/hunts", params={"include_ignored": 1}).json()["hunts"]}
    assert shown == {"Arkveld": True, "Guardian Rathalos": False}


def test_settings_hunterpie_only_filters_and_restores():
    """The hunt-data setting hides REFramework-only hunts from stats and
    listings while keeping them available to the hunt manager."""
    from app.ingest import upsert_hunt
    from app.models import Monster, Weapon

    def seed(s):
        s.add_all([Monster(id=27, name="Arkveld"),
                   Weapon(id=6, name="HuntingHorn", weapon_type="HuntingHorn")])
        s.flush()

        def payload(hash_, start, source):
            return {
                "quest_id_external": f"q-{hash_}", "dedup_hash": hash_,
                "monster_id": 27, "started_at": start,
                "ended_at": start + timedelta(minutes=3),
                "quest_time_seconds": 180, "cart_count": 0, "cleared": True,
                "hunterpie_version": "t", "game_version": "g", "source": source,
                "players": [{"display_name": "Isi", "weapon_id": 6,
                             "total_damage": 1000.0, "peak_dps": 50.0,
                             "is_supporter": False}],
                "snapshots": [{"display_name": "Isi", "ts_offset_seconds": 10.0,
                               "cumulative_damage": 500.0, "instant_dps": 40.0}],
                "events": [],
            }

        upsert_hunt(s, payload("hp", datetime(2026, 11, 10, 23, 43), "hunterpie"))
        upsert_hunt(s, payload("mod", datetime(2026, 11, 11, 23, 43), "reframework"))

    client, _ = make_client(seed)

    def sources(**params):
        return sorted(h["source"] for h in
                      client.get("/api/hunts", params=params).json()["hunts"])

    assert sources() == ["hunterpie", "reframework"]
    assert client.get("/api/health").json()["hunts"] == 2

    body = client.put("/api/settings", json={"hunterpie_only": True}).json()
    assert body["hunterpie_only"] is True
    assert sources() == ["hunterpie"]
    assert sources(include_ignored=1) == ["hunterpie", "reframework"]
    assert client.get("/api/health").json()["hunts"] == 1
    assert len(client.get("/api/high-scores").json()["scores"]) == 1
    assert len(client.get("/api/progress").json()["points"]) == 1

    body = client.put("/api/settings", json={"hunterpie_only": False}).json()
    assert body["hunterpie_only"] is False
    assert sources() == ["hunterpie", "reframework"]
    assert client.get("/api/health").json()["hunts"] == 2


def test_settings_accepts_missing_folder(tmp_path, monkeypatch):
    """MO2 creates overwrite/ only after the first hunt."""
    _isolate_sources(monkeypatch)
    folder = tmp_path / "custom" / "overwrite" / "reframework" / "data" / "HuntExports"
    client, _ = make_client()

    res = client.put("/api/settings", json={"export_dirs": [str(folder)]})
    assert res.status_code == 200
    assert res.json()["export_dirs"] == [str(folder)]
    assert res.json()["missing"] == [str(folder)]
    assert client.get("/api/settings").json()["export_dirs"] == [str(folder)]
    assert client.post("/api/import").status_code == 404


def test_settings_dedupes_folders(tmp_path, monkeypatch):
    _isolate_sources(monkeypatch)
    folder = tmp_path / "reframework" / "data" / "HuntExports"
    folder.mkdir(parents=True)
    client, _ = make_client()
    body = client.put("/api/settings", json={
        "export_dirs": [str(folder), str(folder)]}).json()
    assert body["export_dirs"] == [str(folder)]


def test_settings_normalizes_and_expands_folders(tmp_path, monkeypatch):
    _isolate_sources(monkeypatch)
    folder = tmp_path / "reframework" / "data" / "HuntExports"
    folder.mkdir(parents=True)
    monkeypatch.setenv("HPA_TEST_DIR", str(tmp_path))
    client, _ = make_client()
    body = client.put("/api/settings", json={"export_dirs": [
        str(folder) + "/",
        str(folder) + "/.",
        "$HPA_TEST_DIR/reframework/data/HuntExports",
    ]}).json()
    assert body["export_dirs"] == [str(folder)]


def test_import_uses_configured_folder(tmp_path, monkeypatch):
    import json

    _isolate_sources(monkeypatch)
    folder = tmp_path / "overwrite" / "reframework" / "data" / "HuntExports"
    folder.mkdir(parents=True)
    (folder / "a.json").write_text(json.dumps(_export_doc("CFG")))

    client, _ = make_client()
    saved = client.put("/api/settings", json={"export_dirs": [str(folder)]})
    assert saved.status_code == 200

    res = _run_import(client)
    assert res["state"] == "done" and res["imported"] == 1
    assert client.get("/api/health").json()["hunts"] == 1


def test_update_check_passes_through_updater(monkeypatch):
    from app import updater

    fake = {"current": "1.0.5", "latest": "1.0.6", "update_available": True,
            "url": "https://github.com/x", "sha256": "abc", "size": 10,
            "notes_url": "https://github.com/x", "error": None}
    monkeypatch.setattr(updater, "check_for_update", lambda *a, **k: fake)
    client, _ = make_client(None)
    assert client.get("/api/update").json() == fake


def test_update_run_is_windows_only(monkeypatch):
    # Patch the endpoint's *view* of os, not the global: on Windows pathlib
    # decides at import time (hard-wired PosixPath that always raises), so
    # flipping the global os.name breaks every Path() in this test's teardown.
    class _OsShim:
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(api, "os", _OsShim())
    client, _ = make_client(None)
    assert client.post("/api/update/run").status_code == 400


def _favorite(client, hunt_id, value=True):
    res = client.patch(f"/api/hunts/{hunt_id}/favorite",
                       json={"favorite": value})
    assert res.status_code == 200
    return res.json()


def test_favorites_filter_every_metric():
    """Every metric/list endpoint narrows its hunt pool to starred hunts."""
    from sqlalchemy import select

    from app.models import Player

    client, s = make_client(seed_two_hunts)
    isi = s.execute(select(Player.id).where(
        Player.display_name == "Isi")).scalar_one()
    assert client.get("/api/health").json()["favorites"] == 0

    assert _favorite(client, 2) == {"id": 2, "favorite": True}

    # /hunts: only hunt 2, carrying the flag.
    hunts = client.get("/api/hunts", params={"favorites": 1}).json()["hunts"]
    assert [h["id"] for h in hunts] == [2]
    assert hunts[0]["favorite"] is True
    all_hunts = {h["id"]: h["favorite"] for h in
                 client.get("/api/hunts").json()["hunts"]}
    assert all_hunts == {1: False, 2: True}

    # /progress: no point from hunt 1.
    pts = client.get("/api/progress", params={"favorites": 1}).json()["points"]
    assert {p["hunt_id"] for p in pts} == {2}

    # /weapons: one hunt per weapon (hunt 1 contributed none).
    weapons = client.get("/api/weapons", params={"favorites": 1}).json()
    assert {w["weapon"]: w["hunts"] for w in weapons["weapons"]} == {
        "HuntingHorn": 1, "GreatSword": 1}
    assert all(w["weapon"] != "Unknown" for w in weapons["weapons"])

    # /high-scores and /leaderboard.
    scores = client.get("/api/high-scores",
                        params={"favorites": 1}).json()["scores"]
    assert [s["hunt_id"] for s in scores] == [2, 2]
    leaders = client.get("/api/leaderboard",
                         params={"favorites": 1}).json()["leaders"]
    assert {L["player"]: L["hunts"] for L in leaders} == {
        "Isi": 1, "Pal": 1}

    # /activity: only the hunt-2 day exists.
    days = client.get("/api/activity", params={"favorites": 1}).json()["days"]
    assert [(d["date"], d["hunts"]) for d in days] == [("2026-09-07", 1)]

    # /synergy: the solo pairing from hunt 1 is gone.
    pairings = client.get("/api/synergy",
                          params={"favorites": 1}).json()["pairings"]
    assert [p["pairing"] for p in pairings] == ["Isi + Pal"]
    assert pairings[0]["hunts"] == 1

    # /compare (needs a player scope).
    points = client.get("/api/compare",
                        params={"favorites": 1,
                                "player_ids": str(isi)}).json()["points"]
    assert [p["hunt_id"] for p in points] == [2]

    # /quests (untracked hunts key off hunt:<id>) and its detail popup.
    quests = client.get("/api/quests", params={"favorites": 1}).json()["quests"]
    assert [q["key"] for q in quests] == ["hunt:2"]
    detail = client.get("/api/quests/detail",
                        params={"favorites": 1, "key": "hunt:2"}).json()
    assert [h["id"] for h in detail["hunts"]] == [2]
    # A non-favorite single-hunt group is absent, not an empty 200.
    assert client.get("/api/quests/detail",
                      params={"favorites": 1,
                              "key": "hunt:1"}).status_code == 404

    # /records: one hunt counted per monster.
    records = client.get("/api/records",
                         params={"favorites": 1}).json()["records"]
    assert [(r["monster"], r["hunts"]) for r in records] == [("Xu Wu", 1)]
    assert records[0]["fastest"]["hunt_id"] == 2

    # /highlights: only hunt-2 hunters have damage-share rows.
    shares = client.get("/api/highlights",
                        params={"favorites": 1}).json()["damage_share"]
    assert {d["player"]: d["hunts"] for d in shares} == {"Isi": 1, "Pal": 1}

    # /progress/improvement accepts the filter (only one hunt remains).
    imp = client.get("/api/progress/improvement",
                     params={"favorites": 1, "player_id": isi}).json()
    assert imp["groups"] == []

    # /health: the count reflects visible starred hunts.
    assert client.get("/api/health").json()["favorites"] == 1


def test_favorite_toggle_and_404():
    """PATCH /hunts/{id}/favorite toggles the star; unknown/deleted 404.

    The star is independent of visibility, so ignoring a hunt hides it from
    the visible favorites count but keeps the flag for when it is restored."""
    client, _ = make_client(seed_two_hunts)
    assert client.patch("/api/hunts/9999/favorite",
                        json={"favorite": True}).status_code == 404
    assert client.patch("/api/hunts/9999/favorite",
                        json={"favorite": False}).status_code == 404

    assert _favorite(client, 2, True) == {"id": 2, "favorite": True}
    assert client.get("/api/health").json()["favorites"] == 1
    assert _favorite(client, 2, False) == {"id": 2, "favorite": False}
    assert client.get("/api/health").json()["favorites"] == 0

    # Ignored hunts may still be starred, but not counted as visible.
    assert _favorite(client, 2, True) == {"id": 2, "favorite": True}
    assert client.patch("/api/hunts/2/ignore",
                        json={"ignored": True}).status_code == 200
    assert client.get("/api/health").json()["favorites"] == 0
    assert client.get("/api/hunts",
                      params={"favorites": 1}).json()["hunts"] == []
    ignored = client.get("/api/hunts",
                         params={"favorites": 1,
                                 "include_ignored": 1}).json()["hunts"]
    assert [(h["id"], h["favorite"]) for h in ignored] == [(2, True)]

    # Restoring visibility brings the star back into the visible count.
    assert client.patch("/api/hunts/2/ignore",
                        json={"ignored": False}).status_code == 200
    assert client.get("/api/health").json()["favorites"] == 1

    # A deleted hunt is 404 for the favorite toggle (like ignore).
    assert client.delete("/api/hunts/2").status_code == 200
    assert client.patch("/api/hunts/2/favorite",
                        json={"favorite": False}).status_code == 404
    assert client.get("/api/health").json()["favorites"] == 0
    assert client.post("/api/hunts/2/restore").status_code == 200
    assert client.get("/api/health").json()["favorites"] == 1
    rows = client.get("/api/hunts", params={"favorites": 1}).json()["hunts"]
    assert [(h["id"], h["favorite"]) for h in rows] == [(2, True)]


def test_high_scores_include_ignored_respects_favorites():
    """include_ignored=1 relaxes visibility but never the favorites scope."""
    client, _ = make_client(seed_two_hunts)
    assert _favorite(client, 2)["favorite"] is True
    assert client.patch("/api/hunts/2/ignore",
                        json={"ignored": True}).status_code == 200

    all_ignored = client.get("/api/high-scores",
                             params={"include_ignored": 1}).json()["scores"]
    assert {s["hunt_id"] for s in all_ignored} == {1, 2}

    starred = client.get("/api/high-scores",
                         params={"include_ignored": 1,
                                 "favorites": 1}).json()["scores"]
    assert [s["hunt_id"] for s in starred] == [2, 2]


def test_favorites_survive_delete_restore():
    """The star outlives Ignore and Delete; the visible count follows."""
    client, _ = make_client(seed_two_hunts)
    assert _favorite(client, 2)["favorite"] is True

    client.patch("/api/hunts/2/ignore", json={"ignored": True})
    assert client.get("/api/hunts",
                      params={"favorites": 1}).json()["hunts"] == []
    client.patch("/api/hunts/2/ignore", json={"ignored": False})
    rows = client.get("/api/hunts", params={"favorites": 1}).json()["hunts"]
    assert [(h["id"], h["favorite"]) for h in rows] == [(2, True)]

    client.delete("/api/hunts/2")
    assert client.get("/api/health").json()["favorites"] == 0
    assert client.get("/api/hunts",
                      params={"favorites": 1}).json()["hunts"] == []

    client.post("/api/hunts/2/restore")
    rows = client.get("/api/hunts", params={"favorites": 1}).json()["hunts"]
    assert [(h["id"], h["favorite"]) for h in rows] == [(2, True)]
    assert client.get("/api/health").json()["favorites"] == 1


def test_fresh_db_has_favorite_column_and_version():
    """Fresh DBs carry the v16 column/index and schema version."""
    from sqlalchemy import text

    from app.db import LATEST_VERSION

    client, s = make_client()
    cols = {r[1] for r in s.execute(text("PRAGMA table_info(hunts)"))}
    assert "favorite" in cols
    indexes = {r[1] for r in s.execute(text(
        "SELECT * FROM pragma_index_list('hunts')"))}
    assert "idx_hunts_favorite" in indexes
    assert s.execute(text("PRAGMA user_version")).scalar_one() == 16
    assert LATEST_VERSION == 16
