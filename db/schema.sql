-- HunterPie_Analytics V1 schema draft (SQLite + Postgres compatible)
-- Source: PLAN.md §4 as amended by plan review.
-- Timestamps are TIMESTAMP (SQLite stores ISO8601 text); offsets are REAL seconds.

CREATE TABLE players (
    id            INTEGER PRIMARY KEY,
    display_name  TEXT NOT NULL,
    canonical     TEXT,             -- lower(display_name): rename detection key (NOT unique: case variants coexist until merged)
    first_seen_at TIMESTAMP NOT NULL
);
CREATE INDEX idx_players_name ON players(display_name);
CREATE INDEX idx_players_canonical ON players(canonical);

-- Case-/rename-variant sightings awaiting review (ingest writes, Phase 4 UI).
CREATE TABLE player_aliases (
    id          INTEGER PRIMARY KEY,
    alias       TEXT NOT NULL UNIQUE,
    player_id   INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE weapons (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    weapon_type TEXT NOT NULL  -- GS, LS, SnS, DB, ...
);

-- Quest-end award definitions (the 30 "hunter highlights"); localized
-- name/explanation/unit captured by the REFramework mod. unit: 0=count,
-- 1=time (seconds), 2=none.
CREATE TABLE awards (
    id      INTEGER PRIMARY KEY,   -- award id 0..29
    name    TEXT NOT NULL,
    explain TEXT,
    unit    INTEGER NOT NULL DEFAULT 2
);

CREATE TABLE monsters (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    species TEXT
);

CREATE TABLE hunts (
    id                      INTEGER PRIMARY KEY,
    quest_id_external       TEXT,            -- HunterPie quest/session ID when available
    dedup_hash              TEXT UNIQUE,     -- fallback: hash(monster, players, start_ts rounded to 1s)
    monster_id              INTEGER NOT NULL REFERENCES monsters(id),
    quest_id                INTEGER,         -- HunterPie quest id (same monster, different HP per quest)
    quest_type              INTEGER,
    quest_level             INTEGER,
    quest_stars             INTEGER,         -- e.g. 6★ Xu Wu
    monster_max_hp          REAL,            -- per-hunt instance HP (varies by quest)
    monster_variant         INTEGER,
    monster_crown           INTEGER,         -- crown roll (0 = none seen yet)
    started_at              TIMESTAMP NOT NULL,
    ended_at                TIMESTAMP,
    quest_time_seconds      REAL,            -- HunterPie "quest time"
    real_hunt_time_seconds  REAL,            -- HunterPie "real hunt time" (may differ)
    cart_count              INTEGER NOT NULL DEFAULT 0,
    cleared                 BOOLEAN NOT NULL DEFAULT 0,
    ignored                 BOOLEAN NOT NULL DEFAULT 0,  -- hidden from stats: manual Ignore or the quest-objective filter
    favorite                BOOLEAN NOT NULL DEFAULT 0,  -- user-starred hunt (favorites filter), independent of visibility
    ignore_reason           TEXT,            -- NULL = visible, 'manual' = user Ignore, 'quest_target' = auto-hidden, 'deleted' = soft-deleted
    deleted_at              TIMESTAMP,       -- soft delete: row kept so dedup can't resurrect it; NULL = live
    is_target               BOOLEAN,         -- quest objective per the companion dump (NULL = unknown)
    player_count            INTEGER NOT NULL DEFAULT 1,
    is_sos                  BOOLEAN NOT NULL DEFAULT 0,  -- upstream: SOS data is inaccurate
    joined_mid_hunt         BOOLEAN NOT NULL DEFAULT 0,  -- upstream: mid-join not tracked properly
    quest_damage            REAL,            -- quest-wide total (identical on split siblings)
    is_split_quest          BOOLEAN NOT NULL DEFAULT 0,  -- multi-monster: total_damage is shared
    hunterpie_version       TEXT NOT NULL,   -- Phase 4 version-mismatch gating needs this stored
    game_version            TEXT NOT NULL,
    mod_version             TEXT,            -- HuntDumper version (NULL for companion-only hunts)
    source                  TEXT NOT NULL DEFAULT 'hunterpie',  -- hunterpie | reframework
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (player_count >= 1),
    CHECK (cart_count >= 0)
);
CREATE INDEX idx_hunts_started ON hunts(started_at);
CREATE INDEX idx_hunts_monster ON hunts(monster_id);
CREATE INDEX idx_hunts_quest ON hunts(quest_id);
CREATE INDEX idx_hunts_stars ON hunts(quest_stars);
CREATE INDEX idx_hunts_players ON hunts(player_count);
CREATE INDEX idx_hunts_ignored ON hunts(ignored);
CREATE INDEX idx_hunts_favorite ON hunts(favorite);
CREATE INDEX idx_hunts_deleted ON hunts(deleted_at);
CREATE INDEX idx_hunts_is_target ON hunts(is_target);
CREATE INDEX idx_hunts_cleared ON hunts(cleared);

CREATE TABLE hunt_players (
    hunt_id       INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    player_id     INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    weapon_id     INTEGER REFERENCES weapons(id) ON DELETE SET NULL,  -- nullable: Wilds may not expose per-player weapon
    total_damage  REAL NOT NULL DEFAULT 0,
    peak_dps      REAL NOT NULL DEFAULT 0,
    is_supporter  BOOLEAN NOT NULL DEFAULT 0,      -- NPC/supporter: exclude from synergy stats
    gear_raw      REAL,  -- fork gear fingerprint (local player only); NULL = pre-gear export
    gear_element  REAL,
    gear_affinity REAL,
    weapon_name   TEXT,  -- localized name, LOCAL player only (REFramework mod); NULL otherwise
    hunter_rank   INTEGER,  -- HR at quest time (HunterPie fork); NULL for old/companion-less dumps
    PRIMARY KEY (hunt_id, player_id),
    CHECK (total_damage >= 0),
    CHECK (peak_dps >= 0)
);
CREATE INDEX idx_hunt_players_player ON hunt_players(player_id);
CREATE INDEX idx_hunt_players_weapon ON hunt_players(weapon_id);

-- Per-player quest awards (hunter highlights). channels holds the award-0
-- uint32[4] array as JSON; count is 0 for undefinable rows.
CREATE TABLE hunt_player_awards (
    hunt_id   INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    award_id  INTEGER NOT NULL REFERENCES awards(id),
    count     REAL NOT NULL DEFAULT 0,
    channels  TEXT,
    PRIMARY KEY (hunt_id, player_id, award_id),
    CHECK (count >= 0)
);
CREATE INDEX idx_hunt_player_awards_player ON hunt_player_awards(player_id);
CREATE INDEX idx_hunt_player_awards_award ON hunt_player_awards(award_id);

CREATE TABLE weapon_identities (
    id            INTEGER PRIMARY KEY,
    weapon_type   TEXT NOT NULL,   -- e.g. HuntingHorn
    gear_raw      REAL NOT NULL,
    gear_element  REAL NOT NULL,
    gear_affinity REAL NOT NULL,
    label         TEXT,            -- user-assigned name, e.g. "Artian Horn III"
    UNIQUE (weapon_type, gear_raw, gear_element, gear_affinity)
);

CREATE TABLE dps_snapshots (
    id                 INTEGER PRIMARY KEY,
    hunt_id            INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    player_id          INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    ts_offset_seconds  REAL NOT NULL,   -- offset from quest start (REAL, not INT: 1-5s frames + moving avg)
    cumulative_damage  REAL NOT NULL DEFAULT 0,
    instant_dps        REAL NOT NULL DEFAULT 0,
    CHECK (ts_offset_seconds >= 0),
    CHECK (cumulative_damage >= 0)
);
CREATE INDEX idx_snapshots_hunt_ts ON dps_snapshots(hunt_id, ts_offset_seconds);
CREATE INDEX idx_snapshots_hunt_player ON dps_snapshots(hunt_id, player_id);

-- Phase/enrage/abnormality spans for FR-3.3 markers.
-- HunterPie's own Hunt Export already tracks enrage + abnormality uptimes.
CREATE TABLE monster_events (
    id                   INTEGER PRIMARY KEY,
    hunt_id              INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    monster_id           INTEGER NOT NULL REFERENCES monsters(id) ON DELETE CASCADE,
    event_type           TEXT NOT NULL,  -- e.g. 'enrage', 'abnormality'
    start_offset_seconds REAL NOT NULL,
    end_offset_seconds   REAL
);
CREATE INDEX idx_events_hunt ON monster_events(hunt_id, monster_id);
CREATE INDEX idx_events_type ON monster_events(event_type);

-- Monster HP fraction over time (HunterPie health_steps) — feeds the HP
-- overlay on FR-3.3 damage curves.
CREATE TABLE monster_health_steps (
    id                 INTEGER PRIMARY KEY,
    hunt_id            INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    monster_id         INTEGER NOT NULL REFERENCES monsters(id) ON DELETE CASCADE,
    ts_offset_seconds  REAL NOT NULL,
    hp_fraction        REAL NOT NULL,   -- 1.0 = full, 0.0 = dead
    CHECK (hp_fraction >= 0 AND hp_fraction <= 1)
);
CREATE INDEX idx_hpsteps_hunt_ts ON monster_health_steps(hunt_id, ts_offset_seconds);

-- Player HP fraction over time (REFramework mod party poll) — feeds the
-- Survival tab's per-hunter HP curves + time-in-danger summary.
CREATE TABLE player_health_steps (
    id                 INTEGER PRIMARY KEY,
    hunt_id            INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    player_id          INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    ts_offset_seconds  REAL NOT NULL,
    hp_fraction        REAL NOT NULL,   -- 1.0 = full, 0.0 = carted
    red_fraction       REAL,            -- recoverable (red) HP, NULL when unknown
    max_hp             REAL,            -- absolute max HP, NULL when unknown
    CHECK (hp_fraction >= 0 AND hp_fraction <= 1),
    CHECK (red_fraction IS NULL OR (red_fraction >= 0 AND red_fraction <= 1))
);
CREATE INDEX idx_playerhp_hunt_player_ts ON player_health_steps(hunt_id, player_id, ts_offset_seconds);

-- Player abnormality (buff/debuff) activations per hunt.
CREATE TABLE player_abnormalities (
    id                  INTEGER PRIMARY KEY,
    hunt_id             INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
    player_id           INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    abnormality_id      TEXT NOT NULL,
    category            TEXT NOT NULL,
    started_at_offset   REAL NOT NULL,
    finished_at_offset  REAL
);
CREATE INDEX idx_abnormalities_hunt_player ON player_abnormalities(hunt_id, player_id);
CREATE INDEX idx_abnormalities_hunt ON player_abnormalities(hunt_id);

-- Pinned hunters (own hunters): star them once, scope views to them.
CREATE TABLE player_pins (
    player_id INTEGER PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
    pinned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Import skip manifest: one row per fully processed HuntExports file.
-- A file is skipped when name + size + mtime all match.
CREATE TABLE imported_files (
    filename     VARCHAR(256) PRIMARY KEY,
    size         INTEGER NOT NULL,
    mtime_ns     INTEGER NOT NULL,
    hunts_created INTEGER NOT NULL DEFAULT 0,
    warnings_json TEXT,   -- JSON list of warning strings from the file's import
    imported_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
