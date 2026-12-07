"""SQLAlchemy models — mirrors db/schema.sql (source of truth for V1)."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Player(Base):
    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    # Lowercased lookup aid for rename detection (FR-2.2): exact
    # display_name matches win; canonical-only matches are flagged via
    # warnings + PlayerAlias, never silently merged. Deliberately NOT
    # unique — case-variant rows ("Diego" vs "diego") coexist until a
    # human merges them in the review queue.
    canonical: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        Index("idx_players_name", "display_name"),
        Index("idx_players_canonical", "canonical"),
    )


class PlayerAlias(Base):
    """Case-/rename-variant sightings awaiting review.

    Written by ingest when a new display_name shares a canonical key with
    an existing player (or collides after normalization). The dashboard
    review queue (Phase 4) lets the user merge or keep separate.
    """
    __tablename__ = "player_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alias: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    player_id: Mapped[int] = mapped_column(
        ForeignKey("players.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False,
                                                default=_utcnow)

    player: Mapped[Player] = relationship()


class Weapon(Base):
    __tablename__ = "weapons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    weapon_type: Mapped[str] = mapped_column(Text, nullable=False)


class Monster(Base):
    __tablename__ = "monsters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    species: Mapped[str | None] = mapped_column(Text)


class Award(Base):
    """Quest-end award definition (the 30 hunter highlights).

    unit: 0 = count, 1 = time (seconds), 2 = none. Names/explanation are
    localized at capture time by the REFramework mod.
    """
    __tablename__ = "awards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    explain: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[int] = mapped_column(Integer, nullable=False, default=2)


class Hunt(Base):
    __tablename__ = "hunts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quest_id_external: Mapped[str | None] = mapped_column(String(128))
    dedup_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    monster_id: Mapped[int] = mapped_column(ForeignKey("monsters.id"), nullable=False)
    quest_id: Mapped[int | None] = mapped_column(Integer)
    quest_type: Mapped[int | None] = mapped_column(Integer)
    quest_level: Mapped[int | None] = mapped_column(Integer)
    quest_stars: Mapped[int | None] = mapped_column(Integer)
    monster_max_hp: Mapped[float | None] = mapped_column(Float)
    monster_variant: Mapped[int | None] = mapped_column(Integer)
    monster_crown: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    quest_time_seconds: Mapped[float | None] = mapped_column(Float)
    real_hunt_time_seconds: Mapped[float | None] = mapped_column(Float)
    cart_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cleared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ignored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # User-starred hunt: a filterable "favorites" scope on top of the normal
    # visibility rules (an ignored hunt can still be starred).
    favorite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                           server_default="0")
    # Why the hunt is hidden: NULL = visible, "manual" = a user pressed Ignore,
    # "quest_target" = auto-hidden by the "only quest objectives" setting.
    # Switching that setting off restores only the automatic ones.
    ignore_reason: Mapped[str | None] = mapped_column(Text)
    # Soft delete (the hunt manager's Delete action). The row is kept so the
    # importer's dedup still recognises its dumps — a re-import can never
    # resurrect a deleted hunt — while every read path hides it. NULL = live.
    # "manual" = Ignore, "deleted" = Delete.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Quest-objective identity from the companion dump (monsters[].is_target).
    # NULL = unknown (mod-only hunt or an old companion build).
    is_target: Mapped[bool | None] = mapped_column(Boolean)
    player_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_sos: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    joined_mid_hunt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Multi-monster quests register one hunt per monster, each carrying the
    # FULL quest damage. quest_damage is the quest-wide total (identical on
    # siblings); is_split_quest marks rows whose total_damage is shared, so
    # future leaderboards can attribute or exclude split damage.
    quest_damage: Mapped[float | None] = mapped_column(Float)
    is_split_quest: Mapped[bool] = mapped_column(Boolean, nullable=False,
                                                default=False)
    hunterpie_version: Mapped[str] = mapped_column(Text, nullable=False)
    game_version: Mapped[str] = mapped_column(Text, nullable=False)
    # HuntDumper version that produced this dump (NULL for companion-only
    # hunts). Drives the "reinstall the mod" notice after an app update.
    mod_version: Mapped[str | None] = mapped_column(Text)
    # Authoritative source: "hunterpie" (owns damage/weapons/curves) or
    # "reframework" (the mod; only its awards are kept when both exist).
    source: Mapped[str] = mapped_column(Text, nullable=False,
                                        default="hunterpie",
                                        server_default="hunterpie")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    monster: Mapped[Monster] = relationship()

    __table_args__ = (
        Index("idx_hunts_started", "started_at"),
        Index("idx_hunts_monster", "monster_id"),
        Index("idx_hunts_quest", "quest_id"),
        Index("idx_hunts_stars", "quest_stars"),
        Index("idx_hunts_players", "player_count"),
        Index("idx_hunts_ignored", "ignored"),
        Index("idx_hunts_favorite", "favorite"),
        Index("idx_hunts_deleted", "deleted_at"),
        Index("idx_hunts_cleared", "cleared"),
        CheckConstraint("player_count >= 1", name="ck_hunts_player_count"),
        CheckConstraint("cart_count >= 0", name="ck_hunts_carts"),
    )


class HuntPlayer(Base):
    __tablename__ = "hunt_players"

    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), primary_key=True)
    weapon_id: Mapped[int | None] = mapped_column(ForeignKey("weapons.id", ondelete="SET NULL"))
    total_damage: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    peak_dps: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    is_supporter: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Gear fingerprint (fork export, local player only): exact weapon stats
    # snapshotted at quest start. NULL = pre-gear export ("Unknown").
    gear_raw: Mapped[float | None] = mapped_column(Float)
    gear_element: Mapped[float | None] = mapped_column(Float)
    gear_affinity: Mapped[float | None] = mapped_column(Float)
    # Localized weapon name for the LOCAL player only (REFramework mod; the
    # weapon id -> name lookup is reliable but remote players come out
    # swapped, so only self is recorded). NULL otherwise.
    weapon_name: Mapped[str | None] = mapped_column(Text)
    # Hunter rank at quest time, from the HunterPie fork export (network
    # member info). NULL for older companion builds and mod-only hunts.
    hunter_rank: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        Index("idx_hunt_players_player", "player_id"),
        Index("idx_hunt_players_weapon", "weapon_id"),
        CheckConstraint("total_damage >= 0", name="ck_hp_damage"),
        CheckConstraint("peak_dps >= 0", name="ck_hp_peak"),
    )


class HuntPlayerAward(Base):
    """Per-player quest award (hunter highlight) for one hunt.

    `channels` holds the award-0 uint32[4] array as JSON; `count` is the
    scalar value (0 where the award is channel-based).
    """
    __tablename__ = "hunt_player_awards"

    hunt_id: Mapped[int] = mapped_column(
        ForeignKey("hunts.id", ondelete="CASCADE"), primary_key=True)
    player_id: Mapped[int] = mapped_column(
        ForeignKey("players.id", ondelete="CASCADE"), primary_key=True)
    award_id: Mapped[int] = mapped_column(
        ForeignKey("awards.id"), primary_key=True)
    count: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    channels: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("idx_hunt_player_awards_player", "player_id"),
        Index("idx_hunt_player_awards_award", "award_id"),
        CheckConstraint("count >= 0", name="ck_hpa_count"),
    )


class WeaponIdentity(Base):
    """User-named weapon variant: one row per distinct gear fingerprint.

    The fork exports no weapon names, only (type, raw, element, affinity).
    The first sighting auto-creates an unlabeled row; the user names it
    once in the dashboard and every hunt with that fingerprint resolves.
    """
    __tablename__ = "weapon_identities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weapon_type: Mapped[str] = mapped_column(Text, nullable=False)
    gear_raw: Mapped[float] = mapped_column(Float, nullable=False)
    gear_element: Mapped[float] = mapped_column(Float, nullable=False)
    gear_affinity: Mapped[float] = mapped_column(Float, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("weapon_type", "gear_raw", "gear_element",
                         "gear_affinity"),
    )


class DpsSnapshot(Base):
    __tablename__ = "dps_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), nullable=False)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), nullable=False)
    ts_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    cumulative_damage: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    instant_dps: Mapped[float] = mapped_column(Float, nullable=False, default=0)

    __table_args__ = (
        Index("idx_snapshots_hunt_ts", "hunt_id", "ts_offset_seconds"),
        Index("idx_snapshots_hunt_player", "hunt_id", "player_id"),
        CheckConstraint("ts_offset_seconds >= 0", name="ck_snap_ts"),
        CheckConstraint("cumulative_damage >= 0", name="ck_snap_dmg"),
    )


class MonsterEvent(Base):
    __tablename__ = "monster_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), nullable=False)
    monster_id: Mapped[int] = mapped_column(ForeignKey("monsters.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    start_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    end_offset_seconds: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_events_hunt", "hunt_id", "monster_id"),
        Index("idx_events_type", "event_type"),
        UniqueConstraint("hunt_id", "monster_id", "event_type", "start_offset_seconds"),
    )


class MonsterHealthStep(Base):
    __tablename__ = "monster_health_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), nullable=False)
    monster_id: Mapped[int] = mapped_column(ForeignKey("monsters.id", ondelete="CASCADE"), nullable=False)
    ts_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    hp_fraction: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index("idx_hpsteps_hunt_ts", "hunt_id", "ts_offset_seconds"),
        CheckConstraint("hp_fraction >= 0 AND hp_fraction <= 1",
                        name="ck_hp_fraction"),
    )


class ImportedFile(Base):
    """Skip manifest for HuntExports imports: one row per raw JSON file
    fully processed. A file is skipped when name + size + mtime all match,
    so incremental imports only parse genuinely new/changed files. Manifest
    wins over the hunts table (a hunt deleted from the dashboard is NOT
    re-added) unless the import runs with force=True."""
    __tablename__ = "imported_files"

    filename: Mapped[str] = mapped_column(String(256), primary_key=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False)
    hunts_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # JSON list of warning strings from the file's import (rename reviews,
    # multi-monster splits, ...). Surfaced in the import job result.
    warnings_json: Mapped[str | None] = mapped_column(Text)
    imported_at: Mapped[datetime] = mapped_column(DateTime, nullable=False,
                                                  default=_utcnow)


class PlayerPin(Base):
    __tablename__ = "player_pins"

    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"),
                                           primary_key=True)
    pinned_at: Mapped[datetime] = mapped_column(DateTime, nullable=False,
                                                 default=_utcnow)


class PlayerHealthStep(Base):
    """Per-player HP samples (REFramework mod party poll, ~1 Hz change-only).

    Feeds the Survival tab: per-hunter HP curves + time-in-danger summary.
    Only the mod writes these; HunterPie refreshes must preserve them."""
    __tablename__ = "player_health_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), nullable=False)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), nullable=False)
    ts_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    hp_fraction: Mapped[float] = mapped_column(Float, nullable=False)
    red_fraction: Mapped[float | None] = mapped_column(Float)
    max_hp: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_playerhp_hunt_player_ts", "hunt_id", "player_id",
              "ts_offset_seconds"),
        CheckConstraint("hp_fraction >= 0 AND hp_fraction <= 1",
                        name="ck_playerhp_fraction"),
        CheckConstraint("red_fraction IS NULL OR "
                        "(red_fraction >= 0 AND red_fraction <= 1)",
                        name="ck_playerhp_red"),
    )


class PlayerAbnormality(Base):
    __tablename__ = "player_abnormalities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hunt_id: Mapped[int] = mapped_column(ForeignKey("hunts.id", ondelete="CASCADE"), nullable=False)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), nullable=False)
    abnormality_id: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    started_at_offset: Mapped[float] = mapped_column(Float, nullable=False)
    finished_at_offset: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_abnormalities_hunt_player", "hunt_id", "player_id"),
        Index("idx_abnormalities_hunt", "hunt_id"),
    )
