"""models <-> schema.sql <-> migrated-DB consistency (drift guard)."""
import re
import tempfile
from pathlib import Path

from sqlalchemy import MetaData, create_engine

from app import db as dbmod
from app.models import Base


def _schema_tables() -> dict[str, set[str]]:
    """Parse db/schema.sql into {table: {columns}} (CREATE TABLE only)."""
    sql = (Path(__file__).resolve().parent.parent.parent
           / "db" / "schema.sql").read_text()
    # Strip -- comments first (they may contain ");" which would truncate
    # the CREATE TABLE body match below).
    sql = re.sub(r"--[^\n]*", "", sql)
    tables: dict[str, set[str]] = {}
    for m in re.finditer(
            r"CREATE TABLE (\w+)\s*\((.*?)\);", sql, re.S):
        name, body = m.group(1), m.group(2)
        cols = set()
        for line in body.splitlines():
            line = line.strip().rstrip(",")
            if not line or line.startswith(("CHECK", "PRIMARY", "FOREIGN",
                                            "UNIQUE", "CONSTRAINT")):
                continue
            cols.add(line.split()[0])
        tables[name] = cols
    return tables


def test_models_match_schema_sql():
    """Every model table/column exists in schema.sql and vice versa."""
    schema = _schema_tables()
    model_tables = {t.name: {c.name for c in t.columns}
                    for t in Base.metadata.tables.values()}
    assert set(model_tables) == set(schema), (
        set(model_tables) ^ set(schema))
    for table, cols in model_tables.items():
        missing = set(cols) - schema[table]
        # created_at/imported_at defaults vary textually; columns must exist
        assert not missing, f"{table} missing from schema.sql: {missing}"
        extra = schema[table] - set(cols)
        assert not extra, f"{table} has schema.sql-only columns: {extra}"


def test_fresh_db_has_all_tables_and_version():
    fd, path = tempfile.mkstemp(suffix=".db")
    import os
    os.close(fd)
    engines = []
    try:
        dbmod.init_db(path)
        eng = create_engine(f"sqlite:///{path}")
        engines.append(eng)
        with eng.connect() as conn:
            from sqlalchemy import text
            version = conn.execute(
                text("PRAGMA user_version")).scalar_one()
            assert version == dbmod.LATEST_VERSION
            tables = {r[0] for r in conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type='table'"))}
        reflected = MetaData()
        ref_eng = create_engine(f"sqlite:///{path}")
        engines.append(ref_eng)
        reflected.reflect(bind=ref_eng)
        assert {t for t in reflected.tables} >= set(Base.metadata.tables)
        assert tables >= set(Base.metadata.tables)
    finally:
        # Windows can't unlink a DB file an Engine still holds open (WinError
        # 32): close ours plus init_db's cached engine before deleting.
        for engine in engines:
            engine.dispose()
        dbmod.dispose_engine(path)
        Path(path).unlink(missing_ok=True)


def test_fresh_db_has_no_reverted_weapon_model_artifacts():
    """v4/v5 (the reverted REFramework weapon-model experiment) must leave no
    trace on a fresh DB: no weapon_models table, no weapon_model_id column."""
    import os

    from sqlalchemy import text

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engines = []
    try:
        dbmod.init_db(path)
        eng = create_engine(f"sqlite:///{path}")
        engines.append(eng)
        with eng.connect() as conn:
            tables = {r[0] for r in conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type='table'"))}
            cols = {r[1] for r in conn.execute(text(
                "PRAGMA table_info(hunt_players)"))}
        assert "weapon_models" not in tables
        assert "weapon_model_id" not in cols
        assert "weapon_name" in cols  # v7: local-player weapon name
    finally:
        for engine in engines:
            engine.dispose()
        dbmod.dispose_engine(path)
        Path(path).unlink(missing_ok=True)


def test_migrate_is_idempotent():
    import os
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dbmod.init_db(path)
        assert dbmod.migrate(db_path=path) == dbmod.LATEST_VERSION
        assert dbmod.migrate(db_path=path) == dbmod.LATEST_VERSION
    finally:
        dbmod.dispose_engine(path)
        Path(path).unlink(missing_ok=True)


def test_migrate_v15_hides_only_scripted_omega_jin():
    """Only the scripted Jin row is hidden; Nerscylla and real hunts stay."""
    from datetime import datetime

    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    start = datetime(2026, 12, 1, 21, 55, 55)
    other = datetime(2026, 11, 2, 21, 31, 31)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO monsters (id, name) VALUES "
            "(34, 'Omega Planetes'), (30, 'Jin Dahaad'), (9, 'Nerscylla')"))
        for hid, mid, ts in ((1, 34, start), (2, 30, start), (3, 9, start),
                             (4, 30, other), (5, 9, other)):
            conn.execute(text(
                "INSERT INTO hunts (id, monster_id, started_at, created_at, "
                "cart_count, cleared, ignored, player_count, is_sos, "
                "joined_mid_hunt, is_split_quest, hunterpie_version, "
                "game_version, source) "
                "VALUES (:id, :mid, :ts, :ts, 0, 1, 0, 1, 0, 0, 1, 't', 'g', "
                "'hunterpie')"), {"id": hid, "mid": mid, "ts": ts})
        dbmod._migrate_v15(conn)
        rows = dict(conn.execute(text(
            "SELECT id, ignored || ':' || coalesce(ignore_reason, '') || "
            "':' || coalesce(is_target, -1) FROM hunts")).all())
        omega_split = conn.execute(text(
            "SELECT is_split_quest FROM hunts WHERE id = 1")).scalar_one()
    assert rows[1] == "0::-1"    # Omega stays visible
    assert omega_split == 1      # Omega + Nerscylla share quest damage
    assert rows[2] == "1:quest_target:0"  # scripted Jin is hidden
    assert rows[3] == "0::-1"    # Nerscylla was fought and stays visible
    assert rows[4] == "0::-1"    # a real Jin Dahaad hunt is untouched
    assert rows[5] == "0::-1"    # a real Nerscylla hunt is untouched


def test_migrate_v16_adds_favorite_to_existing_db():
    """A shipped v15 DB gains the favorite column/index on upgrade."""
    from sqlalchemy import text

    fd, path = tempfile.mkstemp(suffix=".db")
    import os
    os.close(fd)
    try:
        dbmod.init_db(path)
        eng = dbmod.get_engine(path)
        with eng.begin() as conn:
            conn.execute(text("DROP INDEX idx_hunts_favorite"))
            conn.execute(text("ALTER TABLE hunts DROP COLUMN favorite"))
            conn.execute(text("PRAGMA user_version=15"))

        assert dbmod.migrate(db_path=path) == 16
        with eng.connect() as conn:
            assert "favorite" in {r[1] for r in conn.execute(text(
                "PRAGMA table_info(hunts)"))}
            assert "idx_hunts_favorite" in {r[1] for r in conn.execute(text(
                "PRAGMA index_list(hunts)"))}
        assert dbmod.migrate(db_path=path) == 16
    finally:
        dbmod.dispose_engine(path)
        Path(path).unlink(missing_ok=True)
