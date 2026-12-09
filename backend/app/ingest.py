"""Phase 1 data-layer logic: identity resolution + idempotent hunt upsert.

Rules (from PLAN + review):
- Exact display_name match wins. Case variants are separate hunters by
  design; the app never merges or flags them.
- Dedup: HunterPie quest/session ID when present, else composite
  dedup_hash(monster_id, sorted player ids-or-names, start_ts rounded to 1s).
- One DB transaction per hunt: crash mid-hunt must not leave orphans.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, select, update
from sqlalchemy.orm import Session

from .abnormalities import AbnormalityId
from .awards import support_applied, support_rows
from .models import (
    Award,
    DpsSnapshot,
    Hunt,
    HuntPlayer,
    HuntPlayerAward,
    MonsterEvent,
    MonsterHealthStep,
    Player,
    PlayerAbnormality,
    PlayerHealthStep,
    Weapon,
    WeaponIdentity,
)

log = logging.getLogger(__name__)

# The REFramework mod's old positional catalogue lookup could land on a
# "#Rejected#" debug row and write that string as the weapon name. It is not a
# name: keep NULL so the UI falls back to the localized weapon class and the
# weapon-name filter never offers it.
DEBUG_WEAPON_NAME = re.compile(r"#Rejected#|<COLOR", re.IGNORECASE)


def clean_weapon_name(name: str | None) -> str | None:
    """Return ``name`` unless it is a catalogue debug placeholder."""
    if not name:
        return None
    name = str(name).strip()
    if not name or DEBUG_WEAPON_NAME.search(name):
        return None
    return name


REQUIRED_HUNT_FIELDS = (
    "monster_id",
    "started_at",
    "hunterpie_version",
    "game_version",
)


def _shift_payload_offsets(payload: dict, delta: float) -> None:
    """Move every offset in a payload by `delta` seconds.

    Used when the incoming dump's clock starts later than the hunt's (the
    companion attached mid-hunt): its offsets are attach-relative, so the
    true quest timeline needs them pushed later."""
    for x in payload.get("snapshots", []):
        x["ts_offset_seconds"] += delta
    for x in payload.get("events", []):
        x["start_offset_seconds"] += delta
        if x.get("end_offset_seconds") is not None:
            x["end_offset_seconds"] += delta
    for x in payload.get("hp_steps", []):
        x["ts_offset_seconds"] += delta
    for x in payload.get("player_health", []):
        x["ts_offset_seconds"] += delta
    for x in payload.get("abnormalities", []):
        x["started_at_offset"] += delta
        if x.get("finished_at_offset") is not None:
            x["finished_at_offset"] += delta


#: Two HP samples this close are the same instant from the two clocks.
HP_MERGE_TOLERANCE_S = 2.0
#: Monster HP can tick up a little while the monster sleeps/heals; a larger
#: rise is a pointer switch (another monster / reset), not a heal.
HP_UP_TOLERANCE = 0.05


def _hp_is_sane(points: list[tuple[float, float]],
                tolerance: float = HP_UP_TOLERANCE) -> bool:
    """True when an HP series never rises by more than a small heal tick."""
    return all(float(b) <= float(a) + tolerance
               for (_, a), (_, b) in zip(points, points[1:]))


def _merge_monster_hp(primary: list[tuple[float, float]],
                      secondary: list[tuple[float, float]],
                      tolerance: float = HP_MERGE_TOLERANCE_S,
                      ) -> list[tuple[float, float]]:
    """Union two monster-HP curves, preferring ``primary`` when they overlap.

    The mod samples at 1 Hz; the companion polls sparsely and can start late.
    Keeping the companion points that don't overlap fills any gap in the mod
    curve without doubling samples at the same instant. Any point that would
    jump up by more than a sleep-heal tick is dropped, so a dirty secondary
    curve can't introduce a fake reset.
    """
    merged = [(float(t), float(hp)) for t, hp in primary]
    for t, hp in secondary:
        if any(abs(float(t) - mt) <= tolerance for mt, _ in merged):
            continue
        merged.append((float(t), float(hp)))
    merged.sort(key=lambda point: point[0])
    clean: list[tuple[float, float]] = []
    for t, hp in merged:
        if clean and hp > clean[-1][1] + HP_UP_TOLERANCE:
            continue
        clean.append((t, hp))
    return clean


def _replace_monster_hp(session: Session, hunt, points: list[tuple[float, float]]) -> None:
    """Replace a hunt's monster-HP samples with an already-merged curve."""
    session.execute(delete(MonsterHealthStep).where(
        MonsterHealthStep.hunt_id == hunt.id))
    for ts, hp in points:
        session.add(MonsterHealthStep(
            hunt_id=hunt.id, monster_id=hunt.monster_id,
            ts_offset_seconds=ts, hp_fraction=hp))


#: Quest accept → first in-quest sample. The companion's clock starts when the
#: quest is accepted (it keeps sampling through the loading screen), the mod's
#: first sample is the real quest start. Observed lead: median ~11s, p90 ~20s.
LOADING_LEAD_MAX_S = 60.0
#: The mod's first monster-HP step must land inside this window...
QUEST_START_SLOP_S = 5.0
#: ...and show the monster untouched, or the mod missed the opening seconds
#: (script reloaded / attached mid-hunt) and the companion clock is the truth.
QUEST_START_FULL_HP = 0.99


def _is_loading_lead(seconds: float) -> bool:
    """Small, one-sided gap between quest accept and the quest actually starting."""
    return 0 < seconds <= LOADING_LEAD_MAX_S


def _mod_saw_quest_start(payload: dict) -> bool:
    """Did the mod catch the quest from its first second?

    A first monster-HP step at t≈0 with full HP means the mod sampled the
    monster before anything hit it, so its clock is the quest start. If the
    monster is already hurt, the mod attached mid-fight and its later clock
    proves nothing about the companion's lead.
    """
    steps = payload.get("hp_steps") or []
    if not steps:
        return False
    first = min(steps, key=lambda s: s["ts_offset_seconds"])
    return (first["ts_offset_seconds"] <= QUEST_START_SLOP_S
            and (first.get("hp_fraction") or 0.0) >= QUEST_START_FULL_HP)


def _stored_mod_saw_quest_start(session: Session, hunt_id: int) -> bool:
    """Same check against an existing (mod-created) hunt's stored HP curve."""
    first = session.execute(
        select(MonsterHealthStep)
        .where(MonsterHealthStep.hunt_id == hunt_id)
        .order_by(MonsterHealthStep.ts_offset_seconds)
        .limit(1)).scalar_one_or_none()
    if first is None:
        return False
    return (first.ts_offset_seconds <= QUEST_START_SLOP_S
            and (first.hp_fraction or 0.0) >= QUEST_START_FULL_HP)


def _shared_quest_hunts(session: Session, hunt, started_at: datetime) -> list:
    """Sibling hunts of a multi-monster quest (one dump, one clock).

    A skipped bystander monster (its HP never dropped below the engagement
    floor) gets no mod payload of its own, so without this its timeline keeps
    the companion's loading-screen origin while its twin is corrected.
    """
    stmt = select(Hunt).where(Hunt.id != hunt.id,
                              Hunt.started_at == started_at)
    if hunt.quest_id_external:
        stmt = stmt.where(Hunt.quest_id_external == hunt.quest_id_external)
    return list(session.execute(stmt).scalars().all())


def _drop_loading_lead(session: Session, hunt, lead: float) -> None:
    """Re-anchor a companion-created hunt onto the real quest start.

    The companion began on the loading screen, so its timeline runs `lead`
    seconds early: move every stored offset back and move the whole window
    forward. ``quest_time_seconds`` is the game's quest timer, not the
    wall-clock span between the two timestamps, so it must not shrink when
    the start is re-anchored.

    Samples before the new origin are dropped *before* the shift: SQLite's
    ``ck_snap_ts``/player-HP checks reject the intermediate negative values,
    and a later ``_clip_pre_quest`` would be too late (the ORM flushes the
    shifted rows on the next query).
    """
    for model in (DpsSnapshot, PlayerHealthStep, MonsterHealthStep):
        session.execute(delete(model).where(
            model.hunt_id == hunt.id,
            model.ts_offset_seconds < lead))
    _shift_existing_offsets(session, hunt.id, -lead)
    hunt.started_at = hunt.started_at + timedelta(seconds=lead)
    if hunt.ended_at is not None:
        hunt.ended_at = hunt.ended_at + timedelta(seconds=lead)
    elif hunt.quest_time_seconds:
        hunt.ended_at = hunt.started_at + timedelta(
            seconds=hunt.quest_time_seconds)


def _clip_pre_quest(session: Session, hunt_id: int) -> None:
    """Drop what now falls before the quest start (loading-screen samples).

    Windows that end before t=0 never existed in the quest; those straddling
    the start are clamped so the active buff still shows from second zero.
    """
    session.execute(delete(PlayerAbnormality).where(
        PlayerAbnormality.hunt_id == hunt_id,
        PlayerAbnormality.finished_at_offset.is_not(None),
        PlayerAbnormality.finished_at_offset <= 0))
    session.execute(update(PlayerAbnormality).where(
        PlayerAbnormality.hunt_id == hunt_id,
        PlayerAbnormality.started_at_offset < 0).values(started_at_offset=0.0))
    for model in (DpsSnapshot, PlayerHealthStep, MonsterHealthStep):
        session.execute(delete(model).where(model.hunt_id == hunt_id,
                                            model.ts_offset_seconds < 0))
    session.execute(delete(MonsterEvent).where(
        MonsterEvent.hunt_id == hunt_id,
        MonsterEvent.end_offset_seconds.is_not(None),
        MonsterEvent.end_offset_seconds <= 0))
    session.execute(update(MonsterEvent).where(
        MonsterEvent.hunt_id == hunt_id,
        MonsterEvent.start_offset_seconds < 0).values(start_offset_seconds=0.0))
    session.flush()


def _shift_existing_offsets(session: Session, hunt_id: int, delta: float) -> None:
    """Move an existing hunt's child offsets by `delta` (same alignment)."""
    for model, fields in (
        (DpsSnapshot, ("ts_offset_seconds",)),
        (MonsterHealthStep, ("ts_offset_seconds",)),
        (PlayerHealthStep, ("ts_offset_seconds",)),
        (MonsterEvent, ("start_offset_seconds", "end_offset_seconds")),
        (PlayerAbnormality, ("started_at_offset", "finished_at_offset")),
    ):
        for row in session.execute(
                select(model).where(model.hunt_id == hunt_id)).scalars():
            for f in fields:
                v = getattr(row, f)
                if v is not None:
                    setattr(row, f, v + delta)
    session.flush()


def _coerce_ts(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is None else value.astimezone(UTC).replace(tzinfo=None)
    return datetime.fromisoformat(value)


def _canonical(display_name: str) -> str:
    return display_name.casefold()


def compute_dedup_hash(monster_id: int, player_keys: list[str], started_at: datetime | str) -> str:
    ts = _coerce_ts(started_at).replace(microsecond=0).isoformat()
    core = "|".join([str(monster_id), ",".join(sorted(player_keys)), ts])
    return hashlib.sha256(core.encode()).hexdigest()[:32]


CROSS_SOURCE_WINDOW_SECONDS = 30
"""Tight window used when damage cannot corroborate the match (failed quests,
old mod dumps): same monster + (subset) roster starting this close is the
same hunt."""

CROSS_SOURCE_DAMAGE_WINDOW_SECONDS = 300
"""Wide start window used only when the quest also ENDS at the same time or
the two windows are the same quest shifted by a mid-hunt attach. A source
can notice the quest up to several minutes late (observed 192 s when the
companion was restarted mid-hunt), so start time alone cannot unite them."""

CROSS_SOURCE_END_WINDOW_SECONDS = 120
"""End timestamps are the reliable witness: the mod and companion both mark
the quest end, while farming repeats of the same monster minutes apart have
different ends. This prevents a later solo run from enriching an earlier
one just because its damage total is within 1%."""


def _hunt_player_names(session: Session, hunt_id: int) -> set[str]:
    rows = session.execute(
        select(Player.display_name)
        .join(HuntPlayer, HuntPlayer.player_id == Player.id)
        .where(HuntPlayer.hunt_id == hunt_id)
    ).scalars().all()
    return set(rows)


def find_hunt_by_payload(session: Session, payload: dict) -> Hunt | None:
    """Cheap pre-check: content dedup hit without touching reference rows.

    Lets callers skip ensure_monster/ensure_weapon (and their commit) for
    files that are already imported.

    Match order: (quest_id_external, monster_id, started_at) first — the
    external id is a per-SESSION hash (every quest uploaded in one gaming
    session shares it), so it only identifies a quest together with its
    start time. Still stable across renames/reorders of the same quest.
    Then the composite dedup_hash fallback. Finally a source-agnostic
    tolerant match (same monster + identical roster within a time window)
    so two tools recording the same hunt dedup.
    """
    quest_id = payload.get("quest_id_external")
    if quest_id:
        hit = session.execute(
            select(Hunt).where(Hunt.quest_id_external == quest_id,
                               Hunt.monster_id == payload["monster_id"],
                               Hunt.started_at == _coerce_ts(payload["started_at"]))
        ).scalar_one_or_none()
        if hit is not None:
            return hit
    dh = payload.get("dedup_hash")
    if not dh:
        names = sorted(p["display_name"] for p in payload.get("players", []))
        dh = compute_dedup_hash(
            payload["monster_id"], names, _coerce_ts(payload["started_at"]))
    hit = session.execute(
        select(Hunt).where(Hunt.dedup_hash == dh)
    ).scalar_one_or_none()
    if hit is not None:
        return hit

    # Tolerant cross-source match: same monster, same roster, start within
    # the window. Guards against double-counting when both the HunterPie fork
    # and the REFramework mod dump the same quest. The two sources disagree
    # on CPU support hunters (the fork lists them, the mod may not), so a
    # subset relationship also counts as the same hunt.
    players = payload.get("players") or []
    if not players:
        return None
    want = {p["display_name"] for p in players}
    started = _coerce_ts(payload["started_at"])
    incoming_end = (_coerce_ts(payload["ended_at"])
                    if payload.get("ended_at") else None)
    our_total = sum(float(p.get("total_damage", 0)) for p in players)
    lo = started - timedelta(seconds=CROSS_SOURCE_DAMAGE_WINDOW_SECONDS)
    hi = started + timedelta(seconds=CROSS_SOURCE_DAMAGE_WINDOW_SECONDS)
    candidates = session.execute(
        select(Hunt).where(Hunt.monster_id == payload["monster_id"],
                           Hunt.started_at >= lo, Hunt.started_at <= hi)
    ).scalars().all()
    for cand in candidates:
        have = _hunt_player_names(session, cand.id)
        if not (have == want or want <= have or have <= want):
            continue
        same_party_tight = abs(
            (cand.started_at - started).total_seconds()
        ) <= CROSS_SOURCE_WINDOW_SECONDS
        if same_party_tight:
            return cand
        # Wider start window is only safe when the quests also END together:
        # repeated solo hunts of the same monster can land within 1% damage.
        if incoming_end and cand.ended_at:
            end_delta = abs(
                (cand.ended_at - incoming_end).total_seconds())
            if end_delta > CROSS_SOURCE_END_WINDOW_SECONDS:
                # A mid-hunt join or a mid-hunt mod/companion reload can
                # leave one source with only a slice of the quest. Two shapes
                # are still the same quest:
                #  * one window is contained in the other, or
                #  * both windows have the same duration and overlap, but
                #    are shifted by the attach delay (later start AND later
                #    end, by roughly the same amount). This is what a
                #    companion restarted mid-hunt produces; the old check
                #    created a duplicate hunt for it.
                contained = (
                    (started >= cand.started_at
                     and incoming_end <= cand.ended_at)
                    or (cand.started_at >= started
                        and cand.ended_at <= incoming_end)
                )
                dur_in = (incoming_end - started).total_seconds()
                dur_have = (cand.ended_at - cand.started_at).total_seconds()
                overlap = (min(incoming_end, cand.ended_at)
                           > max(started, cand.started_at))
                start_shift = (started - cand.started_at).total_seconds()
                end_shift = (incoming_end - cand.ended_at).total_seconds()
                shifted_same_quest = (
                    overlap
                    and abs(start_shift - end_shift) <= 30.0
                    and abs(dur_in - dur_have) <= max(
                        30.0, 0.05 * max(dur_in, dur_have))
                )
                if not contained and not shifted_same_quest:
                    # Fall through to the per-hunter damage check only for
                    # the two shapes above; it distinguishes the same quest
                    # from a farming repeat.
                    continue
        # Wider window needs damage agreement. The mod only tracks hunters
        # it can see: unobserved roster members come in as zeros, so a
        # partial mod dump legitimately totals far less (observed 27% on an
        # 8-hunter Gog siege). Compare over mutually-observed hunters
        # instead: the same quest shows the same splits there (mod/fork
        # bias is ~1-3%), while different quests with the same roster never
        # agree hunter by hunter.
        incoming_dmg = {pl["display_name"]: float(pl.get("total_damage") or 0)
                        for pl in players}
        have_dmg = dict(session.execute(
            select(Player.display_name, HuntPlayer.total_damage)
            .join(HuntPlayer, HuntPlayer.player_id == Player.id)
            .where(HuntPlayer.hunt_id == cand.id)).all())
        common = [n for n in incoming_dmg
                  if incoming_dmg[n] > 0 and have_dmg.get(n, 0) > 0]
        if common:
            sub_in = sum(incoming_dmg[n] for n in common)
            sub_have = sum(have_dmg[n] for n in common)
            bigger = max(sub_in, sub_have)
            if sub_in > 0 and (bigger - min(sub_in, sub_have)) / bigger <= 0.03:
                if all(abs(incoming_dmg[n] - have_dmg[n])
                       / max(incoming_dmg[n], have_dmg[n]) <= 0.10
                       for n in common):
                    return cand
            continue
        # No mutually-observed damage: fall back to the whole-hunt 1%
        # check so distinct quests can't merge on zeros.
        theirs = cand.quest_damage
        if theirs and our_total > 0:
            bigger = max(theirs, our_total)
            if abs(theirs - our_total) / bigger <= 0.01:
                return cand
    return None


def get_or_create_player(
    session: Session, display_name: str, now: datetime, warnings: list[str]
) -> Player:
    exact = session.execute(
        select(Player).where(Player.display_name == display_name)
    ).scalar_one_or_none()
    if exact is not None:
        if exact.canonical is None:
            exact.canonical = _canonical(display_name)
        return exact

    # Same name = same hunter (exact match above). Different casing is just a
    # different hunter whose name happens to collide; never flag or merge it.
    player = Player(display_name=display_name,
                    canonical=_canonical(display_name), first_seen_at=now)
    session.add(player)
    session.flush()
    return player


def get_or_create_identity(session: Session, weapon_type: str,
                             gear: dict) -> WeaponIdentity:
    """First sighting of a gear fingerprint auto-creates an unlabeled
    identity row; the user names it once in the dashboard."""
    identity = session.execute(
        select(WeaponIdentity).where(
            WeaponIdentity.weapon_type == weapon_type,
            WeaponIdentity.gear_raw == gear["raw"],
            WeaponIdentity.gear_element == gear["element"],
            WeaponIdentity.gear_affinity == gear["affinity"],
        )
    ).scalar_one_or_none()
    if identity is None:
        identity = WeaponIdentity(
            weapon_type=weapon_type,
            gear_raw=gear["raw"],
            gear_element=gear["element"],
            gear_affinity=gear["affinity"],
        )
        session.add(identity)
        session.flush()
    return identity


def ensure_awards(session: Session, metas: list[dict] | None) -> None:
    """Upsert award definitions (id/name/explain/unit) captured by the mod."""
    if not metas:
        return
    for m in metas:
        aid = m.get("id")
        if aid is None:
            continue
        aid = int(aid)
        row = session.get(Award, aid)
        if row is None:
            session.add(Award(
                id=aid, name=m.get("name") or f"Award {aid}",
                explain=m.get("explain"), unit=m.get("unit", 2) or 2))
        else:
            if m.get("name"):
                row.name = m["name"]
            if m.get("explain"):
                row.explain = m["explain"]
            if m.get("unit") is not None:
                row.unit = m["unit"]
    session.flush()


def _nonneg(value, field: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{field} must be >= 0, got {value!r}")


def _validate_payload_numbers(payload: dict) -> None:
    """Reject corrupt frames loudly (never silently ingest garbage)."""
    for p in payload.get("players", []):
        _nonneg(p.get("total_damage", 0),
                f"total_damage for {p.get('display_name')!r}")
        _nonneg(p.get("peak_dps", 0),
                f"peak_dps for {p.get('display_name')!r}")
        _nonneg(p.get("hunter_rank"),
                f"hunter_rank for {p.get('display_name')!r}")
        gear = p.get("gear") or {}
        _nonneg(gear.get("raw"), f"gear.raw for {p.get('display_name')!r}")
        _nonneg(gear.get("element"),
                f"gear.element for {p.get('display_name')!r}")
        aff = gear.get("affinity")
        if aff is not None and not -100 <= aff <= 100:
            raise ValueError(
                f"gear.affinity for {p.get('display_name')!r} must be "
                f"-100..100, got {aff!r}")
        for a in p.get("awards") or []:
            _nonneg(a.get("count", 0),
                    f"award {a.get('id')} count for {p.get('display_name')!r}")
    for s in payload.get("snapshots", []):
        _nonneg(s.get("ts_offset_seconds"), "snapshot ts_offset_seconds")
        _nonneg(s.get("cumulative_damage", 0), "snapshot cumulative_damage")
    for e in payload.get("events", []):
        _nonneg(e.get("start_offset_seconds"), "event start_offset_seconds")
        end = e.get("end_offset_seconds")
        if end is not None and end < (e.get("start_offset_seconds") or 0):
            raise ValueError("event end precedes start")
    for h in payload.get("hp_steps", []):
        frac = h.get("hp_fraction")
        if frac is not None and not 0 <= frac <= 1:
            raise ValueError(f"hp_fraction must be 0..1, got {frac!r}")
    for h in payload.get("player_health", []):
        _nonneg(h.get("ts_offset_seconds"), "player_health ts_offset_seconds")
        frac = h.get("hp_fraction")
        if frac is None or not 0 <= frac <= 1:
            raise ValueError(f"player hp_fraction must be 0..1, got {frac!r}")
        red = h.get("red_fraction")
        if red is not None and not 0 <= red <= 1:
            raise ValueError(f"player red_fraction must be 0..1, got {red!r}")


def _hunt_columns(payload: dict, started_at: datetime,
                  ended_at: datetime | None, player_names: list[str]) -> dict:
    """Hunt-level columns derived from a payload (shared by create/refresh)."""
    cols = dict(
        quest_id_external=payload.get("quest_id_external"),
        dedup_hash=payload.get("dedup_hash")
        or compute_dedup_hash(payload["monster_id"], player_names, started_at),
        monster_id=payload["monster_id"],
        quest_id=payload.get("quest_id"),
        quest_type=payload.get("quest_type"),
        quest_level=payload.get("quest_level"),
        quest_stars=payload.get("quest_stars"),
        monster_max_hp=payload.get("monster_max_hp"),
        monster_variant=payload.get("monster_variant"),
        monster_crown=payload.get("monster_crown"),
        started_at=started_at,
        ended_at=ended_at,
        quest_time_seconds=payload.get("quest_time_seconds"),
        real_hunt_time_seconds=payload.get("real_hunt_time_seconds"),
        cart_count=payload.get("cart_count", 0),
        cleared=bool(payload.get("cleared", False)),
        # Party size = human hunters only (CPU supporters don't count). Min 1.
        player_count=max(1, sum(1 for p in payload["players"]
                                if not p.get("is_supporter"))),
        is_sos=bool(payload.get("is_sos", False)),
        joined_mid_hunt=bool(payload.get("joined_mid_hunt", False)),
        quest_damage=sum(float(p.get("total_damage", 0))
                         for p in payload["players"]),
        is_split_quest=bool(payload.get("is_split_quest", False)),
        hunterpie_version=payload["hunterpie_version"],
        game_version=payload["game_version"],
        mod_version=payload.get("mod_version"),
    )
    # Quest-target identity is only present on companion dumps. Absent means
    # "unknown" (mod-only/old companion) and must not clobber a stored value.
    if "is_target" in payload:
        cols["is_target"] = bool(payload["is_target"])
    if payload.get("ignored"):
        cols["ignored"] = True
        cols["ignore_reason"] = "quest_target"
    return cols


def _apply_target_flags(hunt: Hunt, payload: dict) -> None:
    """Refresh target identity / auto-ignore on an existing hunt.

    A manual Ignore (or a deleted hunt) always wins over the automatic
    quest-target filter."""
    if "is_target" in payload:
        hunt.is_target = bool(payload["is_target"])
    if payload.get("ignored") and hunt.ignore_reason not in ("manual", "deleted"):
        hunt.ignored = True
        hunt.ignore_reason = "quest_target"


def _apply_player_ranks(session: Session, hunt: Hunt, payload: dict) -> None:
    """Backfill hunter ranks on a same-source re-import without touching
    damage/curves/HP. Missing ranks (old companion dumps) never erase one."""
    ranks = {p["display_name"]: int(p["hunter_rank"])
             for p in payload.get("players", [])
             if p.get("hunter_rank") is not None}
    if not ranks:
        return
    rows = session.execute(
        select(Player.display_name, HuntPlayer)
        .select_from(HuntPlayer)
        .join(Player, Player.id == HuntPlayer.player_id)
        .where(HuntPlayer.hunt_id == hunt.id)).all()
    for name, hp in rows:
        rank = ranks.get(name)
        if rank is not None and hp.hunter_rank != rank:
            hp.hunter_rank = rank


def _support_applied(players: list[dict]) -> dict[str, float]:
    """Support All-Star ("Buffs and Heals Applied") per player.

    A player's award-0 row is the support they *received*; the game credits the
    applier once per hunter affected, i.e. their column (see ``app.awards``).
    Empty when the dump carries no channel rows (solo hunts export a scalar).
    """
    rows = support_rows(players)
    if not rows:
        return {}
    applied = support_applied(rows)
    out: dict[str, float] = {}
    for i, p in enumerate(players):
        count = applied[i]
        if not rows[i]:
            # No channel row for this hunter (self award only): keep the
            # game's scalar, which is their own self-support.
            for a in p.get("awards") or []:
                if a.get("id") is not None and int(a["id"]) == 0:
                    count = max(count, float(a.get("count", 0) or 0))
                    break
        out[p["display_name"]] = count
    return out


def _add_award(session: Session, hunt_id: int, player_id: int, a: dict,
               support: float | None = None) -> None:
    aid = a.get("id")
    if aid is None:
        return
    ch = a.get("channels")
    count = float(a.get("count", 0) or 0)
    if int(aid) == 0:
        # Buffs/heals applied = the player's column in the party matrix.
        # `support` is absent only for payloads without the party order; fall
        # back to the row sum the mod used to export.
        count = (float(support) if support is not None
                 else (float(sum(x or 0 for x in ch)) if ch else count))
    session.add(HuntPlayerAward(
        hunt_id=hunt_id, player_id=player_id, award_id=int(aid), count=count,
        channels=json.dumps(ch) if ch else None))


def _delete_children(session: Session, hunt_id: int) -> None:
    for model in (DpsSnapshot, MonsterEvent, MonsterHealthStep,
                  PlayerAbnormality, PlayerHealthStep):
        session.execute(delete(model).where(model.hunt_id == hunt_id))
    session.execute(delete(HuntPlayer).where(HuntPlayer.hunt_id == hunt_id))


#: HunterPie exports an already-active buff as sub-second "glimpses" when the
#: quest loads, then the real window once the game applies it — a long
#: quest-start sequence (first hunt after a patch, intro demo) can delay that
#: by a minute. Merge the glimpses into the buff's first real window so a buff
#: carried into the quest is drawn from the start instead of mid-fight.
CARRY_IN_GLIMPSE_MAX_S = 2.0
CARRY_IN_GLIMPSE_WINDOW_S = 10.0


def _merge_carry_in_buffs(abnormalities: list[dict]) -> list[dict]:
    """Fold quest-start glimpses into the buff's first real window.

    Only the opening of the hunt is touched: a glimpse is a window shorter
    than ``CARRY_IN_GLIMPSE_MAX_S`` that starts inside the first
    ``CARRY_IN_GLIMPSE_WINDOW_S`` seconds and is followed by a longer window of
    the same (player, buff). Mid-quest re-drinks are left alone.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for a in abnormalities:
        groups.setdefault((a["display_name"], a["abnormality_id"]), []).append(a)
    out: list[dict] = []
    for windows in groups.values():
        windows.sort(key=lambda w: w["started_at_offset"])
        leading = 0
        for w in windows:
            start = w["started_at_offset"]
            end = w.get("finished_at_offset")
            if start > CARRY_IN_GLIMPSE_WINDOW_S:
                break
            if end is None or end - start > CARRY_IN_GLIMPSE_MAX_S:
                break
            leading += 1
        if 0 < leading < len(windows):
            # Copy: payload dicts are reused (a re-import must see the dump as
            # exported, and running the merge twice must not move anything).
            first = dict(windows[leading])
            first["started_at_offset"] = max(
                0.0, min(w["started_at_offset"] for w in windows[:leading]))
            out.append(first)
            out.extend(windows[leading + 1:])
        else:
            out.extend(windows)
    return out


def _refresh_abnormalities(session: Session, hunt: Hunt, payload: dict) -> None:
    """Re-apply a companion dump's buffs to a hunt it already created.

    Buffs are companion-owned, so re-reading them is idempotent — and it is
    how hunts imported before the carry-in merge (or before the quest-clock
    fix) are healed on the next Import, without touching damage or awards.
    """
    windows = _merge_carry_in_buffs(list(payload.get("abnormalities") or []))
    if not windows:
        return
    # The hunt may have been re-anchored to the mod's quest start since the
    # first import; the payload's offsets are relative to the companion clock,
    # so they move by (companion start - hunt start).
    delta = (_coerce_ts(payload["started_at"]) - hunt.started_at).total_seconds()
    player_ids = dict(session.execute(
        select(Player.display_name, HuntPlayer.player_id)
        .join(HuntPlayer, HuntPlayer.player_id == Player.id)
        .where(HuntPlayer.hunt_id == hunt.id)).all())
    rows = []
    for a in windows:
        pid = player_ids.get(a["display_name"])
        if pid is None:
            continue
        start = a["started_at_offset"] + delta
        end = a.get("finished_at_offset")
        end = None if end is None else end + delta
        if end is not None and end <= 0:
            continue
        rows.append((pid, a["abnormality_id"], a["category"],
                     max(0.0, start), end))
    if not rows:
        return
    session.execute(delete(PlayerAbnormality)
                    .where(PlayerAbnormality.hunt_id == hunt.id))
    for pid, ab_id, category, start, end in rows:
        session.add(PlayerAbnormality(
            hunt_id=hunt.id, player_id=pid, abnormality_id=ab_id,
            category=category, started_at_offset=start,
            finished_at_offset=end))
    session.flush()


def _insert_children(session: Session, hunt: Hunt, payload: dict,
                     now: datetime, warnings: list[str], cache: dict,
                     supporter_names: set[str] | None = None,
                     weapon_names: dict[str, str] | None = None,
                     ranks: dict[str, int] | None = None) -> None:
    """Players (+ awards), snapshots, events, HP steps and abnormalities.

    ``supporter_names`` force-flags CPU support hunters that HunterPie lists
    as ordinary players (it does not mark them; the mod does).
    ``weapon_names`` restores the mod's local-player weapon name when a
    HunterPie dump refreshes a mod-created hunt (HunterPie has no name).
    ``ranks`` preserves the last known hunter ranks when an older
    HunterPie dump (without rank) refreshes a hunt."""
    supporter_names = supporter_names or set()
    weapon_names = weapon_names or {}
    ranks = ranks or {}
    support = _support_applied(payload["players"])
    player_ids: dict[str, int] = {}
    for p in payload["players"]:
        pkey = ("player", p["display_name"])
        pid = cache.get(pkey)
        if pid is None:
            player = get_or_create_player(session, p["display_name"], now,
                                          warnings)
            pid = player.id
            cache[pkey] = pid
        player_ids[p["display_name"]] = pid
        gear = p.get("gear") or {}
        if gear and {"raw", "element", "affinity"} <= set(gear):
            wid = p.get("weapon_id")
            weapon = session.get(Weapon, wid) if wid is not None else None
            wtype = weapon.name if weapon else "Unknown"
            ikey = ("identity", wtype, gear["raw"], gear["element"],
                    gear["affinity"])
            if ikey not in cache:
                cache[ikey] = get_or_create_identity(session, wtype, gear).id
        else:
            gear = {}
        session.add(HuntPlayer(
            hunt_id=hunt.id, player_id=pid, weapon_id=p.get("weapon_id"),
            total_damage=p.get("total_damage", 0),
            peak_dps=p.get("peak_dps", 0),
            is_supporter=bool(p.get("is_supporter", False))
            or p["display_name"] in supporter_names,
            gear_raw=gear.get("raw"), gear_element=gear.get("element"),
            gear_affinity=gear.get("affinity"),
            weapon_name=(clean_weapon_name(p.get("weapon_name"))
                         or clean_weapon_name(
                             weapon_names.get(p["display_name"]))),
            hunter_rank=(p.get("hunter_rank")
                         if p.get("hunter_rank") is not None
                         else ranks.get(p["display_name"]))))
        for a in p.get("awards") or []:
            _add_award(session, hunt.id, pid, a,
                       support.get(p["display_name"]))
    for s in payload.get("snapshots", []):
        if s["display_name"] not in player_ids:
            raise ValueError(
                f"snapshot references unknown player '{s['display_name']}'")
        session.add(DpsSnapshot(
            hunt_id=hunt.id, player_id=player_ids[s["display_name"]],
            ts_offset_seconds=s["ts_offset_seconds"],
            cumulative_damage=s.get("cumulative_damage", 0),
            instant_dps=s.get("instant_dps", 0)))
    for e in payload.get("events", []):
        session.add(MonsterEvent(
            hunt_id=hunt.id, monster_id=hunt.monster_id,
            event_type=e["event_type"],
            start_offset_seconds=e["start_offset_seconds"],
            end_offset_seconds=e.get("end_offset_seconds")))
    for h in payload.get("hp_steps", []):
        session.add(MonsterHealthStep(
            hunt_id=hunt.id, monster_id=hunt.monster_id,
            ts_offset_seconds=h["ts_offset_seconds"],
            hp_fraction=h["hp_fraction"]))
    for a in _merge_carry_in_buffs(list(payload.get("abnormalities") or [])):
        if a["display_name"] not in player_ids:
            continue
        session.add(PlayerAbnormality(
            hunt_id=hunt.id, player_id=player_ids[a["display_name"]],
            abnormality_id=a["abnormality_id"], category=a["category"],
            started_at_offset=a["started_at_offset"],
            finished_at_offset=a.get("finished_at_offset")))
    for h in payload.get("player_health", []):
        if h.get("display_name") not in player_ids:
            continue
        session.add(PlayerHealthStep(
            hunt_id=hunt.id, player_id=player_ids[h["display_name"]],
            ts_offset_seconds=h["ts_offset_seconds"],
            hp_fraction=h["hp_fraction"],
            red_fraction=h.get("red_fraction"),
            max_hp=h.get("max_hp")))


def _refresh_from_hunterpie(session: Session, hunt: Hunt, payload: dict,
                            now: datetime, warnings: list[str],
                            cache: dict) -> None:
    """Replace a REFramework-created hunt's core with the HunterPie dump.

    The mod's per-player weapon map is unreliable and HunterPie owns damage,
    weapons and curves; its awards are left in place (keyed by hunt_id)."""
    started = _coerce_ts(payload["started_at"])
    ended = _coerce_ts(payload["ended_at"]) if payload.get("ended_at") else None
    # The companion's game timer is authoritative. Its wall-clock end is
    # derived from its (possibly loading-screen) start + timer, so it moves
    # with the start when we re-anchor; it must never define the clear time.
    duration = payload.get("quest_time_seconds")
    # The earlier clock wins, but "earlier" is not always the quest start: the
    # companion begins sampling on the loading screen (see _is_loading_lead).
    old_started, old_ended = hunt.started_at, hunt.ended_at
    late_by = (started - old_started).total_seconds()
    dropped_lead = False
    if late_by > 0:
        _shift_payload_offsets(payload, late_by)
        started = old_started
        if duration is not None:
            ended = started + timedelta(seconds=duration)
        elif old_ended is not None:
            ended = old_ended
            payload["quest_time_seconds"] = (
                (ended - started).total_seconds() if ended else None)
    elif _is_loading_lead(-late_by) and \
            _stored_mod_saw_quest_start(session, hunt.id):
        # The companion's clock starts on the loading screen (quest accept),
        # not in the quest. The mod's first in-quest sample is the real start,
        # so drop the lead instead of moving the mod's samples later: every
        # offset (and the window) must be measured from the quest itself.
        dropped_lead = True
        _shift_payload_offsets(payload, late_by)
        started = old_started
        if duration is not None:
            ended = started + timedelta(seconds=duration)
        elif ended is not None:
            ended = ended + timedelta(seconds=-late_by)
        # Siblings are mod-created too, so their offsets already start at the
        # mod's clock: nothing to move there.
    elif late_by < 0:
        # The companion attached before the mod: keep its earlier timeline as
        # the origin and move the mod's existing samples later with it.
        _shift_existing_offsets(session, hunt.id, -late_by)
    # HunterPie lists CPU support hunters as ordinary players; keep the
    # mod's supporter flags (they drive party size and synergy).
    supporters = {name for name, sup in session.execute(
        select(Player.display_name, HuntPlayer.is_supporter)
        .select_from(HuntPlayer)
        .join(Player, Player.id == HuntPlayer.player_id)
        .where(HuntPlayer.hunt_id == hunt.id)).all() if sup}
    # HunterPie has no weapon names; keep the mod's local-player name.
    names = {name: wn for name, wn in session.execute(
        select(Player.display_name, HuntPlayer.weapon_name)
        .select_from(HuntPlayer)
        .join(Player, Player.id == HuntPlayer.player_id)
        .where(HuntPlayer.hunt_id == hunt.id)).all()
        if clean_weapon_name(wn)}
    # Older companion builds have no rank: keep the last known value.
    ranks = {name: rank for name, rank in session.execute(
        select(Player.display_name, HuntPlayer.hunter_rank)
        .select_from(HuntPlayer)
        .join(Player, Player.id == HuntPlayer.player_id)
        .where(HuntPlayer.hunt_id == hunt.id)).all()
        if rank is not None}
    cols = _hunt_columns(payload, started, ended,
                         sorted(p["display_name"] for p in payload["players"]))
    cols["player_count"] = max(1, sum(
        1 for p in payload["players"]
        if p["display_name"] not in supporters))
    # A user's manual Ignore (or a deleted hunt) always wins over the
    # automatic quest-target filter: never rewrite it from an import.
    if hunt.ignore_reason in ("manual", "deleted"):
        cols.pop("ignored", None)
        cols.pop("ignore_reason", None)
    # The companion has no mod_version; keep the last one seen for this hunt
    # so the "reinstall the mod" notice doesn't disappear on a refresh.
    if not cols.get("mod_version"):
        cols["mod_version"] = hunt.mod_version
    try:
        for key, value in cols.items():
            setattr(hunt, key, value)
        hunt.source = "hunterpie"
        # HunterPie has no player HP; keep the mod's samples across the
        # refresh (player ids are name-keyed, so they survive re-insert).
        saved_health = [(
            r.player_id, r.ts_offset_seconds, r.hp_fraction,
            r.red_fraction, r.max_hp,
        ) for r in session.execute(
            select(PlayerHealthStep)
            .where(PlayerHealthStep.hunt_id == hunt.id)).scalars().all()]
        # The mod's 1 Hz monster-HP curve is denser and starts at quest time;
        # the companion's sparse poll can start mid-fight once its pre-quest
        # full-HP sample is clipped. Keep the mod curve across the refresh.
        saved_monster_hp = [(
            r.ts_offset_seconds, r.hp_fraction,
        ) for r in session.execute(
            select(MonsterHealthStep)
            .where(MonsterHealthStep.hunt_id == hunt.id)
            .order_by(MonsterHealthStep.ts_offset_seconds)).scalars().all()]
        _delete_children(session, hunt.id)
        session.flush()
        _insert_children(session, hunt, payload, now, warnings, cache,
                         supporter_names=supporters, weapon_names=names,
                         ranks=ranks)
        for pid, ts, hp, red, mx in saved_health:
            session.add(PlayerHealthStep(
                hunt_id=hunt.id, player_id=pid, ts_offset_seconds=ts,
                hp_fraction=hp, red_fraction=red, max_hp=mx))
        if saved_monster_hp:
            companion_hp = [(h["ts_offset_seconds"], h["hp_fraction"])
                            for h in payload.get("hp_steps") or []]
            if _hp_is_sane(saved_monster_hp):
                points = _merge_monster_hp(saved_monster_hp, companion_hp)
            elif companion_hp:
                # The saved mod curve contains a pointer switch/reset; the
                # companion's curve is the only trustworthy series left.
                points = _merge_monster_hp(companion_hp, [])
            else:
                points = saved_monster_hp
            _replace_monster_hp(session, hunt, points)
        if dropped_lead:
            _clip_pre_quest(session, hunt.id)
        session.commit()
    except Exception:
        session.rollback()
        raise


def _enrich_from_reframework(session: Session, hunt: Hunt,
                             payload: dict) -> None:
    """Apply the mod's extras to an existing HunterPie hunt.

    The mod contributes only what HunterPie lacks: the local player's weapon
    name, CPU-supporter flags, player HP samples, and the quest awards.
    Damage and weapon classes stay as HunterPie recorded them."""
    hp_by_name = {name: hp for name, hp in session.execute(
        select(Player.display_name, HuntPlayer)
        .select_from(HuntPlayer)
        .join(Player, Player.id == HuntPlayer.player_id)
        .where(HuntPlayer.hunt_id == hunt.id)).all()}
    # The companion created this hunt, possibly after a mid-hunt attach: its
    # clock is later than the mod's. Rebase everything onto the mod's earlier
    # (true) start so HP and DPS share one timeline.
    mod_start = _coerce_ts(payload["started_at"])
    lead = (hunt.started_at - mod_start).total_seconds()
    changed = False
    if lead > 0:
        _shift_existing_offsets(session, hunt.id, lead)
        hunt.started_at = mod_start
        if hunt.ended_at is not None:
            hunt.ended_at = hunt.ended_at - timedelta(seconds=lead)
        changed = True
    elif _is_loading_lead(-lead) and _mod_saw_quest_start(payload):
        # The companion's lead over the mod is the loading screen, not a
        # late attach: the mod's first in-quest sample is the quest start.
        # Move the whole companion window with it (the game timer stays
        # authoritative), and throw away loading-screen samples before t=0.
        siblings = _shared_quest_hunts(session, hunt, hunt.started_at)
        _drop_loading_lead(session, hunt, -lead)
        _clip_pre_quest(session, hunt.id)
        # A skipped bystander sibling has no payload of its own (the mod dump
        # leaves untargeted monsters out), so correct it with the same clock.
        for sib in siblings:
            _drop_loading_lead(session, sib, -lead)
            _clip_pre_quest(session, sib.id)
        changed = True
    elif lead < 0:
        # The companion really did attach before the mod (or the mod reloaded
        # mid-hunt): its start is the timeline origin, so the mod's offsets
        # (relative to its later start) move forward.
        _shift_payload_offsets(payload, -lead)
    have = set(session.execute(
        select(HuntPlayerAward.player_id, HuntPlayerAward.award_id)
        .where(HuntPlayerAward.hunt_id == hunt.id)).all())
    # A newer mod dump for a companion-created hunt updates the version we
    # report (the "reinstall the mod" notice clears after an upgrade).
    mod_version = payload.get("mod_version")
    if mod_version and hunt.mod_version != mod_version:
        hunt.mod_version = mod_version
        changed = True
    support = _support_applied(payload["players"])
    for p in payload["players"]:
        hp = hp_by_name.get(p["display_name"])
        if hp is None:
            continue
        wname = p.get("weapon_name")
        if wname and hp.weapon_name != wname:
            hp.weapon_name = wname
            changed = True
        if p.get("is_supporter") and not hp.is_supporter:
            hp.is_supporter = True
            changed = True
        rank = p.get("hunter_rank")
        if rank is not None and hp.hunter_rank != rank:
            hp.hunter_rank = rank
            changed = True
        for a in p.get("awards") or []:
            aid = a.get("id")
            if aid is None or (hp.player_id, int(aid)) in have:
                continue
            _add_award(session, hunt.id, hp.player_id, a,
                       support.get(p["display_name"]))
            changed = True
    # Player HP samples are quest-wide and mod-only: replace any previous
    # attach so repeated enriches can't duplicate rows.
    mod_health = payload.get("player_health") or []
    if mod_health:
        session.execute(delete(PlayerHealthStep)
                        .where(PlayerHealthStep.hunt_id == hunt.id))
        for h in mod_health:
            hp = hp_by_name.get(h.get("display_name"))
            if hp is None:
                continue
            session.add(PlayerHealthStep(
                hunt_id=hunt.id, player_id=hp.player_id,
                ts_offset_seconds=h["ts_offset_seconds"],
                hp_fraction=h["hp_fraction"],
                red_fraction=h.get("red_fraction"),
                max_hp=h.get("max_hp")))
            changed = True
    # The companion owns damage, but the mod's 1 Hz monster-HP samples are
    # denser and start at quest time; the companion's sparse poll can leave
    # the HP line starting a minute into the fight. Merge the mod curve over
    # the companion's, keeping companion points that fill mod gaps.
    mod_monster_hp = [(h["ts_offset_seconds"], h["hp_fraction"])
                      for h in payload.get("hp_steps") or []]
    if mod_monster_hp and _hp_is_sane(mod_monster_hp):
        stored_hp = [(r.ts_offset_seconds, r.hp_fraction) for r in session.execute(
            select(MonsterHealthStep)
            .where(MonsterHealthStep.hunt_id == hunt.id)
            .order_by(MonsterHealthStep.ts_offset_seconds)).scalars().all()]
        _replace_monster_hp(
            session, hunt,
            _merge_monster_hp(mod_monster_hp, stored_hp))
        changed = True
    if changed:
        hunt.player_count = max(1, sum(
            1 for hp in hp_by_name.values() if not hp.is_supporter))
        session.commit()


#: HP identity reconciliation. The mod keys HP samples by control slot
#: but names them by compact-list position; when lobby slot order differs
#: from network user order (observed on an 8-hunter Gog siege) every sample
#: lands correctly-keyed but wrongly-named, and the dump's name-first
#: assignment swaps two hunters — a faint Diego dealt showed up as Light.
#: Repair only on physical impossibility, never on heuristics alone:
#: a hunter dealing damage straight through their own 0-HP readings with
#: instant full recovery cannot be the one who fainted. The unique silent
#: hunter covering that window gets the series. Anything ambiguous only
#: warns. Re-running converges (corrected data shows no contradiction).
HP_ZERO_EPS = 0.01
HP_OWN_GAP_S = 20.0
HP_DAMAGE_NEAR_S = 20.0
HP_RECOVER_S = 20.0
HP_RECOVER_FULL = 0.9
HP_COMPLEMENT_GAP_S = 25.0
HP_PRE_DECLINE = 0.85
HP_PRE_WINDOW_S = 15.0
# A damage tick within ~3s of the first zero sample is the fainting moment
# itself (last hit dealt going down / in-flight damage on a 5s HP poll
# cadence), not proof of fighting while downed. Seen live: a final tick
# 0.1s before the zero nearly caused a false swap of a correct series.
HP_ZERO_EDGE_SLOP_S = 3.0
# The true owner's damage stops AT the faint: a swap candidate whose silence
# started long before the zero fainted earlier (or never) and cannot own
# this one. Seen live: a 47s-earlier silence falsely attracted a swap.
HP_GAP_START_SLOP_S = 10.0


def _hp_zero_runs(series):
    """Contiguous hp<=eps runs as (start, end) from a ts-ordered series."""
    runs = []
    start = None
    prev = 0.0
    for t, hp in series:
        if hp <= HP_ZERO_EPS:
            if start is None:
                start = t
            prev = t
        else:
            if start is not None:
                runs.append((start, prev))
                start = None
    if start is not None:
        runs.append((start, prev))
    return runs


def _covering_gap(ticks, t0, t1, min_len):
    """Longest snapshot gap covering [t0, t1], or None."""
    best = None
    for a, b in zip(ticks, ticks[1:]):
        if a <= t0 and b >= t1 and b - a >= min_len:
            if best is None or b - a > best[1] - best[0]:
                best = (a, b)
    return best


def reconcile_hp_identity(session, hunt):
    """Reattribute swapped player-HP series when the data proves it.

    Returns warnings (empty when nothing was wrong). Swaps whole series:
    the order mismatch poisons every sample of the hunt equally, so a
    window-only fix would leave Frankenstein series behind.
    """
    warnings = []
    hp_rows = session.execute(
        select(PlayerHealthStep.player_id,
               PlayerHealthStep.ts_offset_seconds,
               PlayerHealthStep.hp_fraction)
        .where(PlayerHealthStep.hunt_id == hunt.id)
        .order_by(PlayerHealthStep.player_id,
                   PlayerHealthStep.ts_offset_seconds)
    ).all()
    if not hp_rows:
        return warnings
    by_hp = {}
    for pid, ts, hp in hp_rows:
        by_hp.setdefault(pid, []).append((ts, hp))
    pids = sorted(by_hp)
    tick_rows = session.execute(
        select(DpsSnapshot.player_id, DpsSnapshot.ts_offset_seconds)
        .where(DpsSnapshot.hunt_id == hunt.id,
               DpsSnapshot.player_id.in_(pids))
        .order_by(DpsSnapshot.player_id,
                   DpsSnapshot.ts_offset_seconds)
    ).all()
    by_ticks = {}
    for pid, ts in tick_rows:
        by_ticks.setdefault(pid, []).append(ts)
    if not any(by_ticks.values()):
        return warnings
    names = dict(session.execute(
        select(Player.id, Player.display_name)
        .where(Player.id.in_(pids))).all())

    swaps = {}
    for pid, series in by_hp.items():
        ticks = by_ticks.get(pid, [])
        for t0, t1 in _hp_zero_runs(series):
            # Own silence must cover past the faint boundary: a final tick
            # landing within slop of the first zero is the downing moment.
            if _covering_gap(ticks, t0 + HP_ZERO_EDGE_SLOP_S, t1,
                             HP_OWN_GAP_S) is not None:
                continue  # own silence: consistent with fainting
            near = [t for t in ticks
                    if t0 - HP_DAMAGE_NEAR_S <= t <= t1 + HP_DAMAGE_NEAR_S
                    and abs(t - t0) > HP_ZERO_EDGE_SLOP_S]
            if not near:
                continue  # silent throughout: no contradiction
            rt = next((t for t, hp in series
                       if t > t1 and hp >= HP_RECOVER_FULL), None)
            if rt is None or rt - t1 > HP_RECOVER_S:
                continue  # slow/no recovery: consistent with a real faint
            pre = [hp for t, hp in series
                   if t0 - HP_PRE_WINDOW_S <= t < t0]
            if not pre or pre[-1] >= HP_PRE_DECLINE:
                # Instant 1.0->0 cliff with no taking-damage ramp: sampling
                # artifact, not someone's faint. Flag, don't reassign.
                warnings.append(
                    "hp-artifact?: %s HP hits 0 near t=%.0fs but kept "
                    "dealing damage - no pre-faint decline, left as is"
                    % (names.get(pid, pid), t0))
                continue
            cands = []
            for opid in pids:
                if opid == pid:
                    continue
                oticks = by_ticks.get(opid, [])
                g = _covering_gap(oticks, t0, t1, HP_COMPLEMENT_GAP_S)
                # Interior gap only: started before any damage, ends after.
                # Plus it must START at this zero (within slop): whoever owns
                # the faint stops dealing then. An earlier silence is their
                # own earlier faint, not this one.
                if (g is not None and oticks and oticks[0] < g[0]
                        and oticks[-1] > g[1]
                        and abs(g[0] - t0) <= HP_GAP_START_SLOP_S):
                    cands.append(opid)
            if len(cands) != 1:
                warnings.append(
                    "hp-mislabel?: %s HP hits 0 near t=%.0fs while "
                    "dealing damage (%d silent candidates) - left as is"
                    % (names.get(pid, pid), t0, len(cands)))
                continue
            swaps[pid] = cands[0]
    # Only disjoint pairs (each hunter in at most one swap); chains or
    # conflicts warn without touching anything.
    upairs = set()
    for a, b in swaps.items():
        upairs.add((min(a, b), max(a, b)))
    used = []
    for a, b in upairs:
        used.extend([a, b])
    if swaps and len(set(used)) != 2 * len(upairs):
        warnings.append("hp-mislabel?: conflicting reassignments - left as is")
        return warnings
    for a, b in sorted(upairs):
        # The zero-run sits on a's series but a kept dealing: the faint is
        # b's. Swap the two series wholesale and say so.
        zts = [t0 for t0, t1 in _hp_zero_runs(by_hp[a])]
        zt = zts[0] if zts else 0.0
        session.execute(
            update(PlayerHealthStep)
            .where(PlayerHealthStep.hunt_id == hunt.id,
                   PlayerHealthStep.player_id.in_((a, b)))
            .values(player_id=case(
                (PlayerHealthStep.player_id == a, b), else_=a)))
        warnings.append(
            "hp-identity-fixed: %s HP near t=%.0fs belongs to %s "
            "(series were swapped); reassigned"
            % (names.get(a, a), zt, names.get(b, b)))
    return warnings


def upsert_hunt(session: Session, payload: dict,
                cache: dict | None = None) -> tuple[Hunt, bool, list[str]]:
    """Insert one hunt atomically. Returns (hunt, created, warnings). Idempotent.

    cache: optional per-import-job dict memoizing ("player", name) -> id and
    ("identity", weapon_type, raw, element, affinity) -> id, so bulk imports
    don't re-SELECT the same reference rows for every hunt.
    """
    missing = [f for f in REQUIRED_HUNT_FIELDS if payload.get(f) is None]
    if missing:
        raise ValueError(f"missing required hunt fields: {missing}")
    if not payload.get("players"):
        raise ValueError("hunt must include at least one player")

    warnings: list[str] = []
    now = datetime.now(UTC).replace(tzinfo=None)
    started_at = _coerce_ts(payload["started_at"])
    ended_at = _coerce_ts(payload["ended_at"]) if payload.get("ended_at") else None
    if ended_at is not None and ended_at < started_at:
        raise ValueError("ended_at precedes started_at")
    _validate_payload_numbers(payload)
    player_names = sorted(p["display_name"] for p in payload["players"])
    quest_id = payload.get("quest_id_external")
    cache = cache if cache is not None else {}

    source = payload.get("source", "hunterpie")
    # R1: abnormalities are companion-only. A REFramework payload's buff export
    # is dropped outright so the mod can never contribute abnormality rows.
    # R2: buildup meters (Debuffs.<n>.BuildUp) are 0-100 gauges, not timed
    # windows, so they are filtered here — the single gate before storage.
    if source != "hunterpie":
        payload["abnormalities"] = []
    else:
        payload["abnormalities"] = [
            a for a in (payload.get("abnormalities") or [])
            if AbnormalityId.parse(a["abnormality_id"]).is_displayable
        ]
    # Award definitions (idempotent) must exist before ANY path can write
    # hunt_player_awards — including _enrich_from_reframework below, which
    # adds the mod's awards to a hunt a HunterPie dump created first. On a
    # fresh DB the awards table is empty there, and the FK on award_id would
    # reject every enrich (only visible with PRAGMA foreign_keys=ON, which
    # _on_connect sets for the app's engines).
    ensure_awards(session, payload.get("awards_meta"))
    existing = find_hunt_by_payload(session, payload)
    if existing is not None:
        # HunterPie owns damage/weapons/curves; the REFramework mod adds awards.
        if source == "hunterpie" and existing.source != "hunterpie":
            _refresh_from_hunterpie(session, existing, payload, now, warnings,
                                    cache)
        elif source == "reframework" and existing.source == "hunterpie":
            _enrich_from_reframework(session, existing, payload)
        elif source == "hunterpie":
            # Same-source re-import: buffs are companion-owned, so re-reading
            # them is idempotent and heals hunts imported before the carry-in
            # merge / quest-clock fix. Damage, awards and HP are untouched.
            _refresh_abnormalities(session, existing, payload)
            # A forced recheck of a dump from the newer companion can backfill
            # hunter ranks on a hunt imported before the fork exported them.
            _apply_player_ranks(session, existing, payload)
            # Target identity may be new (companion gained is_target, or the
            # quest-objective filter was just switched on) — refresh it here
            # too, otherwise a forced recheck could never backfill old hunts.
            _apply_target_flags(existing, payload)
            session.commit()
        warnings.extend(reconcile_hp_identity(session, existing))
        return existing, False, warnings

    try:
        hunt = Hunt(source=source,
                    **_hunt_columns(payload, started_at, ended_at, player_names))
        if hunt.is_sos or hunt.joined_mid_hunt:
            warnings.append("untrusted-flags: is_sos/joined_mid_hunt set — verify before trusting stats")
            log.debug("hunt %s has untrusted SOS/mid-join flags", quest_id)
        session.add(hunt)
        session.flush()
        # Guard against orphaned child rows for a reused rowid (a hunt id can
        # be reused after a delete outside the app's FK-cascading session).
        _delete_children(session, hunt.id)
        _insert_children(session, hunt, payload, now, warnings, cache)
        warnings.extend(reconcile_hp_identity(session, hunt))
        session.commit()
    except Exception:
        session.rollback()
        raise
    return hunt, True, warnings
