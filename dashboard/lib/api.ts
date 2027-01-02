/** Typed fetch helpers for the FastAPI backend.
 *
 *  Default base is RELATIVE so the packaged build — where FastAPI serves both
 *  the UI and /api on one origin — works with zero config. Dev/Docker set
 *  NEXT_PUBLIC_API_URL (e.g. http://localhost:8000) to target a separate port.
 */
import { t } from "./i18n";
import { weaponTypeName } from "./names";

const BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");

export type Params = Record<string, string | number | boolean | null | undefined>;

function apiUrl(path: string, params?: Params): string {
  const qs = new URLSearchParams();
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== "" && v !== undefined && v !== null) qs.set(k, String(v));
    }
  }
  const query = qs.toString();
  return `${BASE}/api${path}${query ? `?${query}` : ""}`;
}

export async function apiGet<T>(path: string, params?: Params): Promise<T> {
  const res = await fetch(apiUrl(path, params), { cache: "no-store" });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return (await res.json()) as T;
}

export async function apiSend<T>(method: string, path: string,
                                 body?: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return (await res.json()) as T;
}

/** Cached GET: 60s TTL + in-flight dedupe.
 *
 *  Every tab switch remounts its view and refires /filter-options; without
 *  caching that's a full round-trip per switch. Import/ignore actions
 *  hard-reload the page, and pin toggles call apiInvalidate(), so a short
 *  TTL is safe.
 */
const _cache = new Map<string, { at: number; data: unknown }>();
const _inflight = new Map<string, Promise<unknown>>();
const CACHE_TTL_MS = 60_000;

function cacheKey(path: string, params?: Params): string {
  return apiUrl(path, params);
}

export async function apiGetCached<T>(path: string, params?: Params): Promise<T> {
  const key = cacheKey(path, params);
  const hit = _cache.get(key);
  if (hit && Date.now() - hit.at < CACHE_TTL_MS) return hit.data as T;
  const ongoing = _inflight.get(key);
  if (ongoing) return ongoing as Promise<T>;
  const p = apiGet<T>(path, params).then((d) => {
    _cache.set(key, { at: Date.now(), data: d });
    _inflight.delete(key);
    return d;
  }).catch((e) => {
    _inflight.delete(key);
    throw e;
  });
  _inflight.set(key, p);
  return p;
}

const _invalidateSubs = new Set<() => void>();

/** Subscribe to invalidations so live hooks (useApi) refetch. */
export function subscribeInvalidate(fn: () => void): () => void {
  _invalidateSubs.add(fn);
  return () => { _invalidateSubs.delete(fn); };
}

/** Drop cached entries and notify mounted hooks to refetch.
 *  Call after mutations (import, pin/unpin, ignore). No arg = all. */
export function apiInvalidate(pathSubstring?: string): void {
  if (!pathSubstring) {
    _cache.clear();
  } else {
    for (const k of [..._cache.keys()]) {
      if (k.includes(pathSubstring)) _cache.delete(k);
    }
  }
  for (const fn of [..._invalidateSubs]) fn();
}

export async function apiPatch<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return (await res.json()) as T;
}

async function errorFromResponse(path: string, res: Response): Promise<Error> {
  try {
    const body = await res.json();
    const detail = body?.detail;
    if (typeof detail === "string") return new Error(detail);
    if (Array.isArray(detail)) {
      const msgs = detail.map((d) => d?.msg).filter(Boolean);
      if (msgs.length > 0) return new Error(msgs.join("; "));
    }
  } catch { /* non-JSON error body */ }
  return new Error(`${path}: HTTP ${res.status}`);
}

export async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await errorFromResponse(path, res);
  return (await res.json()) as T;
}

export interface HealthSource { kind: "hunterpie" | "reframework"; path: string; }

export interface AppSettings {
  export_dirs: string[];
  /** DPS divisor window: "quest" (first hit->kill, the default) or "engagement" (own first->last hit). */
  dps_window: string;
  /** Hide hunts whose monster was not the quest objective (auto-ignore). */
  quest_targets_only: boolean;
  /** Only include hunts captured by the HunterPie companion (granular DPS). */
  hunterpie_only: boolean;
  /** Rows hidden/restored by the last settings save (PUT only). */
  filter_applied?: number;
  /** Companion hunts with no stored target identity (PUT with the filter on):
   *  a force re-import backfills them from the dumps on disk. */
  unknown_targets?: number;
  /** Configured folders that don't exist yet (created later by MO2/game). */
  missing: string[];
  detected: HealthSource[];
  /** $HUNT_EXPORTS is set: it overrides the configured list for imports. */
  env_override: boolean;
}
/** Mod version from the newest dump vs. the mod bundled with the app. */
export interface ModStatus {
  expected: string | null;
  installed: string | null;
  outdated: boolean;
}
export interface Health {
  status: string; hunts: number;
  /** Starred hunts (drives the favorites-mode switch badge/hint). */
  favorites?: number;
  hunterpie_version?: string; game_version?: string;
  sources?: HealthSource[];
  app_version?: string;
  /** App version whose release note was already acknowledged ('' = never). */
  whats_new_seen?: string;
  mod?: ModStatus;
}

/** Response of GET /api/update (release check; error is non-fatal). */
export interface UpdateInfo {
  current: string;
  latest: string | null;
  update_available: boolean;
  /** True when the app can install it silently (Windows Setup exe). */
  installable: boolean;
  url: string | null;
  sha256: string | null;
  size: number | null;
  notes_url: string | null;
  error: string | null;
}

export interface AliasItem {
  id: number; alias: string; player_id: number; player: string; created_at: string;
}

export interface ImportWarning { file: string; warnings: string[]; }

export interface ImportJobStatus {
  job_id: string;
  state: "running" | "done" | "error" | "cancelled";
  total: number;
  scanned: number;
  imported: number;
  duplicates: number;
  skipped_manifest: number;
  imported_ids: number[];
  errors: { file: string; error: string }[];
  warnings: ImportWarning[];
  error: string | null;
}
export interface Option { id: number; name: string; }
export interface QuestOption { quest_id: number | null; monster: string; monster_id: number; stars: number | null; }
export interface PlayerWeaponNames {
  weapons: { name: string; hunts: number }[];
  /** Hunts for this hunter with no weapon name (HunterPie-fork-only hunts). */
  unknown_hunts: number;
}
export interface AwardMeta { id: number; name: string; explain: string | null; unit: number; }
export interface FilterOptions {
  monsters: Option[]; weapons: Option[]; players: Option[];
  awards: AwardMeta[];
  quests: QuestOption[]; stars: number[];
  monster_stars: Record<number, number[]>;
}

export interface HuntHighlightAward { id: number; count: number; channels?: number[]; }
export interface HuntHighlightPlayer {
  player_id: number; player: string; is_supporter: boolean;
  /** Hunter rank at quest time (REFramework mod); null for companion-only hunts. */
  hunter_rank?: number | null;
  total_damage: number; damage_share: number;
  awards: HuntHighlightAward[];
}
export interface HuntHighlights {
  hunt_id: number; monster: string | null; monster_id?: number | null;
  started_at: string; cleared: boolean;
  awards: AwardMeta[]; players: HuntHighlightPlayer[];
}
export interface HighlightLeader {
  player_id: number; player: string; total: number; hunts: number; best: number;
  avg_per_hunt: number;
}
export interface HighlightAward extends AwardMeta { leaders: HighlightLeader[]; }
export interface DamageShareRow {
  player_id: number; player: string; avg_share: number; hunts: number;
}
export interface Highlights {
  awards: HighlightAward[]; damage_share: DamageShareRow[];
}
export interface Pin { player_id: number; name: string; pinned_at: string; }
export interface VariantOption {
  id: number | null; weapon_type: string;
  raw: number; element: number; affinity: number;
  label: string | null; hunts: number;
  /** Similarity group key (`g:<type>:<n>`); same-stat builds share one. */
  group: string;
}
export interface PlayerVariants {
  player_id: number; variants: VariantOption[]; unknown_hunts: number;
}
/** Pseudo id for hunts with no gear data (mirrors backend UNKNOWN_VARIANT_ID). */
export const UNKNOWN_VARIANT_ID = 0;

/** Display label: user name when labeled, else compact fingerprint. */
export const variantLabel = (v: VariantOption): string =>
  v.label ?? `${weaponTypeName(v.weapon_type)} · ${Math.round(v.raw)} ${t("unit.raw")} / ${Math.round(v.element)} ${t("unit.element")} / ${Math.round(v.affinity)}%`;
export interface HuntSummary {
  id: number; monster: string; monster_id?: number | null; started_at: string;
  quest_id: number | null; quest_stars: number | null;
  clear_s: number | null; cleared: boolean; carts: number; players: number;
  /** Non-supporter party, for the Hunters cell tooltip (name + rank). */
  party?: { player: string; hunter_rank?: number | null }[];
  ignored: boolean;
  /** Starred in the hunt manager: favorites-mode tabs only show these. */
  favorite: boolean;
  /** Soft-deleted from the hunt manager (only listed with include_deleted). */
  deleted?: boolean;
  /** Capture source: "hunterpie" (companion) or "reframework" (mod). */
  source?: string;
  /** Companion or mod recorded buff/debuff uptime for this hunt. */
  has_buffs?: boolean;
  /** Mod recorded per-player HP samples for this hunt (Survival tab). */
  has_health?: boolean;
  /** Distinct non-damage awards scored by anyone in the hunt (REFramework). */
  highlight_count?: number;
  highlight_names?: string[];
  /** Award ids, parallel to `highlight_names` (for localized labels). */
  highlight_award_ids?: number[];
}

export const PALETTE = [
  "#e8b64c", "#5aa9e6", "#58b368", "#e05c5c",
  "#9d7bff", "#4dd0c4", "#ef8354", "#7fb069",
];
export const seriesColor = (i: number) => PALETTE[i % PALETTE.length];
