"""Weapon names: drop the catalogue debug placeholders written by mod <= 0.12.7.

The old positional lookup could return ``#Rejected# Hammer_92`` from
``EquipDataSetting._Weapon<Type>:get_Values()``. The dashboard must never store
or offer that string: ingest drops it, a migration NULLs existing rows, and the
UI then falls back to the localized weapon class.
"""
import os
import tempfile
from datetime import datetime

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app import db as dbmod
from app.db import init_db, make_session
from app.import_hunt import import_doc
from app.ingest import clean_weapon_name, upsert_hunt
from app.models import Base, HuntPlayer, Monster, Weapon
from app.queries import player_weapon_names


def make_memory_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)()


def sample_doc(weapon_name):
    return {
        "game_type": 2,
        "source": "reframework",
        "started_at": "2026-09-06T03:33:06.0749492Z",
        "finished_at": "2026-09-06T03:36:02.3393534Z",
        "quest": {"id": 543, "type": 0, "deaths": 0, "max_deaths": 3,
                  "level": 1, "stars": 6},
        "players": [{
            "name": "Isi", "weapon": 5, "is_hunterpie_user": True,
            "weapon_name": weapon_name,
            "damages": [
                {"damage": 57.0, "dealt_at": "2026-09-06T03:33:30.7341915Z"},
                {"damage": 126.0, "dealt_at": "2026-09-06T03:36:12.4542845Z"},
            ],
            "abnormalities": [],
        }],
        "monsters": [{
            "id": 31, "variant": 5, "max_health": 18450.0, "crown": 0,
            "hunt_type": 1, "health_steps": [],
        }],
        "hash": "5B0389D5685CA451",
    }


def test_clean_weapon_name():
    assert clean_weapon_name("War Conga") == "War Conga"
    assert clean_weapon_name("  Onyx Choros  ") == "Onyx Choros"
    assert clean_weapon_name(None) is None
    assert clean_weapon_name("") is None
    assert clean_weapon_name("<COLOR FF0000>#Rejected#</COLOR> Hammer_92") is None
    assert clean_weapon_name("#Rejected# ChargeAxe_91") is None
    assert clean_weapon_name("<COLOR FF0000>Hammer</COLOR>") is None


def test_import_drops_placeholder_weapon_name():
    session = make_memory_session()
    import_doc(session, sample_doc("<COLOR FF0000>#Rejected#</COLOR> Hammer_92"),
               {31: "Arkveld"}, "hv", "gv")
    row = session.execute(select(HuntPlayer)).scalars().one()
    assert row.weapon_name is None


def test_import_keeps_real_weapon_name():
    session = make_memory_session()
    import_doc(session, sample_doc("War Conga"), {31: "Arkveld"}, "hv", "gv")
    row = session.execute(select(HuntPlayer)).scalars().one()
    assert row.weapon_name == "War Conga"


def test_upsert_drops_placeholder_weapon_name():
    """The last line of defence: a payload that bypassed the importer (for
    example a companion merge) still cannot store a debug placeholder."""
    session = make_memory_session()
    session.add_all([Monster(name="Arkveld", species="Flying Wyvern"),
                     Weapon(name="HuntingHorn", weapon_type="HuntingHorn")])
    session.commit()
    upsert_hunt(session, {
        "monster_id": 1,
        "started_at": datetime(2026, 9, 6, 3, 33, 6),
        "ended_at": datetime(2026, 9, 6, 3, 36, 2),
        "quest_time_seconds": 176,
        "real_hunt_time_seconds": 176,
        "cleared": True,
        "players": [{
            "display_name": "Isi", "weapon_id": 1, "total_damage": 183,
            "peak_dps": 57,
            "weapon_name": "<COLOR FF0000>#Rejected#</COLOR> Hammer_92",
        }],
        "snapshots": [], "events": [],
        "hunterpie_version": "2.14.0", "game_version": "1.0",
    })
    row = session.execute(select(HuntPlayer)).scalars().one()
    assert row.weapon_name is None


def test_migration_nulls_existing_placeholders():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        init_db(path)
        session = make_session(path)
        import_doc(session, sample_doc("War Conga"), {31: "Arkveld"}, "hv", "gv")
        session.commit()
        player_id = session.execute(select(HuntPlayer.player_id)).scalars().one()
        # Simulate a DB written before v14.
        session.execute(text(
            "UPDATE hunt_players SET weapon_name = "
            "'<COLOR FF0000>#Rejected#</COLOR> ChargeAxe_91'"))
        session.commit()
        session.close()
        with create_engine(f"sqlite:///{path}").begin() as conn:
            conn.execute(text("PRAGMA user_version=13"))

        assert dbmod.migrate(db_path=path) == dbmod.LATEST_VERSION

        session = make_session(path)
        names = [n for (n,) in session.execute(
            select(HuntPlayer.weapon_name)).all()]
        assert names and all(n is None for n in names)
        # The filter must not offer the legacy junk.
        players = player_weapon_names(session, player_id)
        assert players["weapons"] == []
        session.close()
    finally:
        os.unlink(path)
