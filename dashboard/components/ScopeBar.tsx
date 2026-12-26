"use client";

import { useEffect, useState } from "react";
import {
  apiGetCached, apiInvalidate, apiSend, variantLabel, UNKNOWN_VARIANT_ID,
  type Pin, type PlayerVariants, type PlayerWeaponNames, type VariantOption,
} from "../lib/api";
import { t as translate, useT } from "@/lib/i18n";
import { weaponTypeName } from "@/lib/names";
import { useFilterOptions } from "./useFilterOptions";
import SearchSelect from "./SearchSelect";
import WeaponVariantManager from "./WeaponVariantManager";

const SCOPE_KEY = "hp.scope";
const VARIANT_KEY = "hp.variant";
const PARTY_KEY = "hp.party";

/** Default party size: null = all sizes. Must NOT default to a fixed size —
 *  hunts with CPU supporters (stored as 3) and solo/duo runs would be hidden
 *  from every view until the user discovers the Party filter. */
export const DEFAULT_PARTY_SIZE: number | null = null;

export function loadParty(): number | null {
  try {
    const raw = localStorage.getItem(PARTY_KEY);
    // Nothing stored yet: show all party sizes.
    if (raw === null) return DEFAULT_PARTY_SIZE;
    const v = raw ? (JSON.parse(raw) as unknown) : null;
    if (v === null) return null;
    return typeof v === "number" && v >= 1 && v <= 8 ? v : DEFAULT_PARTY_SIZE;
  } catch {
    return DEFAULT_PARTY_SIZE;
  }
}

export function storeParty(size: number | null) {
  try {
    localStorage.setItem(PARTY_KEY, JSON.stringify(size));
  } catch { /* private mode: party just won't persist */ }
}

export function loadScope(): number[] {
  try {
    const raw = localStorage.getItem(SCOPE_KEY);
    const ids = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(ids) ? ids.filter((x) => typeof x === "number") : [];
  } catch {
    return [];
  }
}

export function storeScope(ids: number[]) {
  try {
    localStorage.setItem(SCOPE_KEY, JSON.stringify(ids));
  } catch { /* private mode: scope just won't persist */ }
}

export function loadVariant(): number | string | null {
  try {
    const raw = localStorage.getItem(VARIANT_KEY);
    const v = raw ? (JSON.parse(raw) as unknown) : null;
    return typeof v === "number" || typeof v === "string" ? v : null;
  } catch {
    return null;
  }
}

export function storeVariant(id: number | string | null) {
  try {
    localStorage.setItem(VARIANT_KEY, JSON.stringify(id));
  } catch { /* private mode: variant just won't persist */ }
}

const WEAPON_NAME_KEY = "hp.weaponname";

export function loadWeaponName(): string | null {
  try {
    const v = localStorage.getItem(WEAPON_NAME_KEY);
    return v || null;
  } catch {
    return null;
  }
}

export function storeWeaponName(name: string | null) {
  try {
    if (name) localStorage.setItem(WEAPON_NAME_KEY, name);
    else localStorage.removeItem(WEAPON_NAME_KEY);
  } catch { /* private mode: weapon name just won't persist */ }
}

interface Props {
  scope: number[];
  onScope: (ids: number[]) => void;
  variantId: number | string | null;
  onVariant: (id: number | string | null) => void;
  weaponName: string | null;
  onWeaponName: (name: string | null) => void;
  partySize: number | null;
  onParty: (size: number | null) => void;
  /** Fixed party size set by a view (e.g. Leaderboard's damage-share boards);
   *  the global selector is disabled until the view releases the lock. */
  partyFixed?: number | null;
}

/** One dropdown row for a multi-build group: stat ranges + build count. */
function groupLabel(members: { weapon_type: string; raw: number; element: number; affinity: number; hunts: number }[]): string {
  const byRaw = [...members].sort((a, b) => a.raw - b.raw);
  const lo = byRaw[0], hi = byRaw[byRaw.length - 1];
  const r = (a: number, b: number, unit: string) =>
    Math.round(a) === Math.round(b) ? `${Math.round(a)}${unit}` : `${Math.round(a)}–${Math.round(b)}${unit}`;
  const eles = members.map((m) => m.element);
  const affs = members.map((m) => m.affinity);
  const aff = Math.round(Math.min(...affs)) === Math.round(Math.max(...affs))
    ? ` / ${Math.round(affs[0])}%`
    : ` / ${Math.round(Math.min(...affs))}–${Math.round(Math.max(...affs))}%`;
  const hunts = members.reduce((a, m) => a + m.hunts, 0);
  const huntLabel = translate(hunts === 1 ? "scope.hunts.one" : "scope.hunts.other", { n: hunts });
  return `${weaponTypeName(lo.weapon_type)} · ${r(lo.raw, hi.raw, "")} ${translate("unit.raw")} / ` +
    `${r(Math.min(...eles), Math.max(...eles), "")} ${translate("unit.element")}${aff}` +
    ` · ${translate("name.builds", { n: members.length })} · ${huntLabel}`;
}

/** Hunter scope bar: star (pin) hunters, toggle who's in scope. Persisted.
 *  With exactly one scoped hunter who has gear data, a weapon-variant
 *  filter appears next to the hunter chips, with an edit button that
 *  opens the label-once naming menu. */
export default function ScopeBar({ scope, onScope, variantId, onVariant, weaponName, onWeaponName, partySize, onParty, partyFixed = null }: Props) {
  const { t } = useT();
  const partyLocked = partyFixed != null;
  const shownParty = partyLocked ? partyFixed : partySize;
  const opts = useFilterOptions();
  const players = opts?.players ?? [];
  const [pins, setPins] = useState<Pin[]>([]);
  const [variants, setVariants] = useState<PlayerVariants | null>(null);
  const [weaponNames, setWeaponNames] = useState<PlayerWeaponNames | null>(null);
  const [open, setOpen] = useState(false);
  const [variantMenu, setVariantMenu] = useState(false);
  const [query, setQuery] = useState("");

  const refresh = () => {
    apiGetCached<{ pins: Pin[] }>("/players/pins").then((d) => setPins(d.pins)).catch(() => {});
  };
  useEffect(refresh, []);

  const loadVariants = (playerId: number) => {
    apiGetCached<PlayerVariants>(`/players/${playerId}/variants`)
      .then(setVariants).catch(() => {});
  };

  const loadWeaponNames = (playerId: number) => {
    apiGetCached<PlayerWeaponNames>(`/players/${playerId}/weapon-names`)
      .then(setWeaponNames).catch(() => {});
  };

  // Variant options only exist for a single scoped hunter with gear data;
  // weapon names only for the local player (from the REFramework mod).
  const scopeKey = scope.join(",");
  useEffect(() => {
    setVariants(null);
    setWeaponNames(null);
    setVariantMenu(false);
    if (scope.length !== 1) {
      if (variantId !== null) onVariant(null);
      if (weaponName !== null) onWeaponName(null);
      return;
    }
    loadVariants(scope[0]);
    loadWeaponNames(scope[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scopeKey]);

  // Drop a persisted variant the hunter no longer has (e.g. DB rebuild).
  useEffect(() => {
    if (variantId === null || variants === null) return;
    const ok = variantId === UNKNOWN_VARIANT_ID
      ? variants.unknown_hunts > 0
      : typeof variantId === "string"
        ? variants.variants.some((v) => v.group === variantId)
        : variants.variants.some((v) => v.id === variantId);
    if (!ok) onVariant(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [variants]);

  // Drop a persisted weapon name the hunter no longer has.
  useEffect(() => {
    if (weaponName === null || weaponNames === null) return;
    if (!weaponNames.weapons.some((w) => w.name === weaponName)) {
      onWeaponName(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [weaponNames]);

  const pinnedIds = new Set(pins.map((p) => p.player_id));
  const byId = new Map(players.map((p) => [p.id, p.name]));

  const toggleScope = (id: number) => {
    onScope(scope.includes(id) ? scope.filter((s) => s !== id) : [...scope, id]);
    setOpen(false);
  };

  const togglePin = async (id: number) => {
    if (pinnedIds.has(id)) await apiSend("DELETE", `/players/${id}/pin`);
    else {
      await apiSend("POST", `/players/${id}/pin`);
      if (!scope.includes(id)) onScope([...scope, id]);
    }
    setOpen(false);
    apiInvalidate();
    refresh();
  };

  const q = query.trim().toLowerCase();
  const hit = (name: string) => !q || name.toLowerCase().includes(q);
  // Starred hunters stay fixed on top, then everyone else — both alphabetical.
  const starred = pins
    .map((p) => ({ id: p.player_id, name: byId.get(p.player_id) ?? p.name }))
    .filter((p) => hit(p.name))
    .sort((a, b) => a.name.localeCompare(b.name));
  const rest = players
    .filter((p) => !pinnedIds.has(p.id) && hit(p.name))
    .sort((a, b) => a.name.localeCompare(b.name));
  const matchCount = starred.length + rest.length;
  const shownRest = rest.slice(0, Math.max(0, 100 - starred.length));

  // The filter only appears once the hunter has real fingerprint data;
  // "Unknown (pre-gear hunts)" joins the options when those exist too.
  // Same-stat builds collapse into one group row (stat ranges + build
  // count); lone builds keep their exact row.
  const hasVariants = variants !== null && variants.variants.length > 0;
  const variantGroups = new Map<string, VariantOption[]>();
  for (const v of variants?.variants ?? []) {
    const g = variantGroups.get(v.group);
    if (g) g.push(v);
    else variantGroups.set(v.group, [v]);
  }
  const variantOptions = [
    ...[...variantGroups.entries()].map(([key, members]) => (
      members.length > 1
        ? { value: key, label: groupLabel(members) }
        : {
            value: String(members[0].id ?? `fp:${members[0].weapon_type}:${members[0].raw}:${members[0].element}:${members[0].affinity}`),
            label: `${variantLabel(members[0])} · ${t(members[0].hunts === 1 ? "scope.hunts.one" : "scope.hunts.other", { n: members[0].hunts })}`,
          }
    )),
    ...((variants?.unknown_hunts ?? 0) > 0 ? [{
      value: String(UNKNOWN_VARIANT_ID),
      label: `${t("name.unknownGear")} · ${t(variants!.unknown_hunts === 1 ? "scope.hunts.one" : "scope.hunts.other", { n: variants!.unknown_hunts })}`,
    }] : []),
  ];

  // Weapon names (local player, from the REFramework mod) — a concrete weapon
  // like "Onyx Choros", as opposed to the gear-fingerprint build filter.
  const hasWeaponNames = (weaponNames?.weapons.length ?? 0) > 0;
  const weaponNameOptions = (weaponNames?.weapons ?? []).map((w) => ({
    value: w.name,
    label: `${w.name} · ${t(w.hunts === 1 ? "scope.hunts.one" : "scope.hunts.other", { n: w.hunts })}`,
  }));

  const row = (p: { id: number; name: string }) => (
    <div key={p.id} className="scope-row">
      <button
        className={scope.includes(p.id) ? "scope-name in" : "scope-name"}
        onClick={() => toggleScope(p.id)}
      >
        {p.name}
      </button>
      <button
        className={pinnedIds.has(p.id) ? "star on" : "star"}
        title={pinnedIds.has(p.id) ? t("scope.unpin") : t("scope.pin")}
        onClick={() => togglePin(p.id)}
      >
        {pinnedIds.has(p.id) ? "★" : "☆"}
      </button>
    </div>
  );

  return (
    <div className="scopebar">
      <span className="scope-label">{t("scope.hunters")}</span>
      {scope.length === 0 && <span className="scope-hint">{t("scope.allHunters")}</span>}
      {scope.map((id) => (
        <button key={id} className="chip" onClick={() => toggleScope(id)} title={t("scope.removeFromScope")}>
          {pinnedIds.has(id) ? "★ " : ""}{byId.get(id) ?? `#${id}`} ✕
        </button>
      ))}
      <div className="scope-picker">
        <button onClick={() => setOpen(!open)}>{t("scope.addHunters")}</button>
        {open && (
          <div className="scope-menu">
            <input
              className="scope-search"
              placeholder={t("scope.searchHunters")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {starred.length > 0 && (
              <>
                <div className="scope-section">{t("scope.starred")}</div>
                {starred.map(row)}
              </>
            )}
            {starred.length > 0 && shownRest.length > 0 && <div className="scope-div" />}
            {shownRest.map(row)}
            {players.length === 0 && <span className="scope-hint">{t("scope.noHunters")}</span>}
            {q && matchCount === 0 && <span className="scope-hint">{t("scope.search.noMatches")}</span>}
            {matchCount > starred.length + shownRest.length && (
              <span className="scope-hint">{t("scope.search.matches", { n: matchCount })}</span>
            )}
          </div>
        )}
      </div>
      {scope.length > 0 && (
        <button className="scope-clear" onClick={() => onScope([])}>{t("scope.clear")}</button>
      )}
      <span className="scope-label">{t("scope.party")}</span>
      <div className="seg" role="group"
        aria-label={partyLocked
          ? t("scope.partyFixed", { n: partyFixed })
          : t("scope.partyFilter")}
        title={partyLocked ? t("scope.partyFixed", { n: partyFixed }) : undefined}>
        <button type="button" disabled={partyLocked}
          className={shownParty === null ? "on" : ""}
          aria-pressed={shownParty === null}
          onClick={() => onParty(null)}>{t("common.all")}</button>
        {[1, 2, 3, 4].map((n) => (
          <button key={n} type="button" disabled={partyLocked}
            className={shownParty === n ? "on" : ""}
            aria-pressed={shownParty === n}
            onClick={() => onParty(n)}>{n}</button>
        ))}
      </div>
      {hasVariants && (
        <div className="scope-variant">
          <SearchSelect
            label={t("scope.weapon")}
            value={variantId === null ? "" : String(variantId)}
            options={variantOptions}
            placeholder={t("scope.allWeapons")}
            onChange={(v) => {
              // Unlabeled fingerprints without an identity row (shouldn't
              // happen — ingest auto-creates them) can't filter server-side.
              // Group keys pass through as strings; ids as numbers.
              if (v.startsWith("fp:")) return;
              if (v !== "" && !v.startsWith("g:") && Number.isNaN(Number(v))) return;
              onVariant(v === "" ? null : (v.startsWith("g:") ? v : Number(v)));
            }}
          />
          <button className="scope-edit" title={t("scope.nameWeapons")}
            onClick={() => setVariantMenu(!variantMenu)}>✎</button>
          {variantMenu && (
            <div className="scope-variant-menu">
              <WeaponVariantManager playerId={scope[0]}
                onChanged={() => { apiInvalidate(); loadVariants(scope[0]); }} />
            </div>
          )}
        </div>
      )}
      {hasWeaponNames && (
        <div className="scope-variant">
          <SearchSelect
            label={t("scope.weaponName")}
            value={weaponName ?? ""}
            options={weaponNameOptions}
            placeholder={t("scope.allWeapons")}
            onChange={(v) => onWeaponName(v === "" ? null : v)}
          />
        </div>
      )}
    </div>
  );
}
