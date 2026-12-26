"use client";

import { useEffect, useState } from "react";
import type { Health } from "../lib/api";
import { useApi } from "../lib/useApi";
import { apiInvalidate, apiSend } from "../lib/api";
import { parseIds, readParam, writeParams } from "../lib/url";
import { TABS, type ViewCtx } from "../lib/registry";
import ScopeBar, { DEFAULT_PARTY_SIZE, loadParty, loadScope, loadVariant, loadWeaponName, storeParty, storeScope, storeVariant, storeWeaponName } from "../components/ScopeBar";
import HuntsManager from "../components/HuntsManager";
import ImportButton from "../components/ImportButton";
import SettingsMenu from "../components/SettingsMenu";
import WhatsNew from "../components/WhatsNew";
import UpdatePill from "../components/UpdatePill";
import { loadSeenVersion, noteFor, storeSeenVersion } from "../lib/changelog";
import ModPill from "../components/ModPill";
import { ToastProvider } from "../components/Toast";
import { I18nProvider, useT } from "../lib/i18n";

const TAB_IDS = new Set(TABS.map((t) => t.id));
const FAILED_KEY = "hp.includeFailed";
const FAVORITES_KEY = "hp.favoritesOnly";
const UPDATE_KEY = "hp.checkUpdates";
const SOURCE_KEY = "hp.sourceNoteOpen";

/** Read initial global state: URL params win (shareable links), then
 *  localStorage, then defaults. */
function initialTab(): string {
  const t = readParam("tab");
  return t && TAB_IDS.has(t) ? t : TABS[0].id;
}

function initialScope(): number[] {
  const raw = readParam("scope");
  if (raw !== null) return parseIds(raw);
  return loadScope();
}

function initialParty(): number | null {
  const raw = readParam("party");
  if (raw === null) return loadParty();
  if (raw === "all") return null;
  const n = Number(raw);
  return Number.isInteger(n) && n >= 1 && n <= 8 ? n : loadParty();
}

/** Include failed hunts in the stats: URL param wins, then localStorage.
 *  Defaults on so a fresh install/reinstall counts them without a toggle. */
function initialIncludeFailed(): boolean {
  const raw = readParam("failed");
  if (raw === "1") return true;
  if (raw === "0") return false;
  try {
    return localStorage.getItem(FAILED_KEY) !== "0";
  } catch {
    return true;
  }
}

/** Favorites mode: URL param wins, then localStorage. */
function initialFavorites(): boolean {
  const raw = readParam("favorites");
  if (raw === "1") return true;
  if (raw === "0") return false;
  try {
    return localStorage.getItem(FAVORITES_KEY) === "1";
  } catch {
    return false;
  }
}

/** The data-source line starts folded (it is one more row between the toolbar
 *  and the tabs); the ⓘ in the toolbar brings it back. */
function initialSourceOpen(): boolean {
  try {
    return localStorage.getItem(SOURCE_KEY) === "1";
  } catch {
    return false;
  }
}

/** Auto-update checks default on (that's the point) but are opt-out. */
function initialCheckUpdates(): boolean {
  try {
    return localStorage.getItem(UPDATE_KEY) !== "0";
  } catch {
    return true;
  }
}

function Dashboard() {
  // Defaults first (server prerender); URL/localStorage sync in the
  // mount effect below — reading window.location during render would
  // hydrate-mismatch on shared links (?tab=hunts prerenders as tab=0).
  const [tab, setTab] = useState(TABS[0].id);
  const [scope, setScope] = useState<number[]>([]);
  const [variantId, setVariantId] = useState<number | string | null>(null);
  const [weaponName, setWeaponName] = useState<string | null>(null);
  const [partySize, setPartySize] = useState<number | null>(DEFAULT_PARTY_SIZE);
  const [partyFixed, setPartyFixed] = useState<number | null>(null);
  const [includeFailed, setIncludeFailed] = useState(true);
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [checkUpdates, setCheckUpdates] = useState(true);
  const [scopeReady, setScopeReady] = useState(false);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [whatsNewOpen, setWhatsNewOpen] = useState(false);
  const healthQ = useApi<Health>("/health");
  const { t } = useT();

  useEffect(() => {
    setTab(initialTab());
    const ids = initialScope();
    setScope(ids);
    setPartySize(initialParty());
    setIncludeFailed(initialIncludeFailed());
    setFavoritesOnly(initialFavorites());
    setCheckUpdates(initialCheckUpdates());
    setSourceOpen(initialSourceOpen());
    // A persisted variant/weapon-name only survives with the same
    // single-hunter scope.
    setVariantId(ids.length === 1 ? loadVariant() : null);
    setWeaponName(ids.length === 1 ? loadWeaponName() : null);
    setScopeReady(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const changeTab = (id: string) => {
    setTab(id);
    setPartyFixed(null);
    writeParams({ tab: id === TABS[0].id ? null : id });
  };

  const changeScope = (ids: number[]) => {
    setScope(ids);
    if (ids.length !== 1) {
      changeVariant(null);
      changeWeaponName(null);
    }
    storeScope(ids);
    writeParams({ scope: ids.length > 0 ? ids.join(",") : null });
  };

  const changeVariant = (id: number | string | null) => {
    setVariantId(id);
    storeVariant(id);
  };

  const changeWeaponName = (name: string | null) => {
    setWeaponName(name);
    storeWeaponName(name);
  };

  const changeParty = (size: number | null) => {
    setPartySize(size);
    storeParty(size);
    writeParams({ party: size === null ? "all" : String(size) });
  };

  const changeIncludeFailed = (value: boolean) => {
    setIncludeFailed(value);
    try {
      localStorage.setItem(FAILED_KEY, value ? "1" : "0");
    } catch { /* private mode: setting just won't persist */ }
    writeParams({ failed: value ? null : "0" });
  };

  const changeFavorites = (value: boolean) => {
    setFavoritesOnly(value);
    try {
      localStorage.setItem(FAVORITES_KEY, value ? "1" : "0");
    } catch { /* private mode: setting just won't persist */ }
    writeParams({ favorites: value ? "1" : null });
  };

  const changeSourceOpen = (value: boolean) => {
    setSourceOpen(value);
    try {
      localStorage.setItem(SOURCE_KEY, value ? "1" : "0");
    } catch { /* private mode: setting just won't persist */ }
  };

  const changeCheckUpdates = (value: boolean) => {
    setCheckUpdates(value);
    try {
      localStorage.setItem(UPDATE_KEY, value ? "1" : "0");
    } catch { /* private mode: setting just won't persist */ }
  };

  const active = TABS.find((t) => t.id === tab) ?? TABS[0];
  const ctx: ViewCtx = { scope, variantId: scope.length === 1 ? variantId : null, weaponName: scope.length === 1 ? weaponName : null, clearScope: () => changeScope([]), setScope: changeScope, partySize, setPartyFixed, includeFailed, favoritesOnly };
  const health = healthQ.data;

  // An in-place update should say what changed: the note ships with the
  // dashboard (offline, no update check needed) and opens once per version.
  const appVersion = health?.app_version;
  const seenVersion = health?.whats_new_seen;
  useEffect(() => {
    if (!appVersion || !noteFor(appVersion)) return;
    // Server-side record first (survives the desktop app's changing origin),
    // localStorage second (dev/offline fast path).
    if (seenVersion === appVersion || loadSeenVersion() === appVersion) return;
    setWhatsNewOpen(true);
  }, [appVersion, seenVersion]);

  const closeWhatsNew = () => {
    setWhatsNewOpen(false);
    if (!appVersion) return;
    storeSeenVersion(appVersion);
    apiSend<{ seen: string }>("POST", "/whats-new/seen", { version: appVersion })
      .catch(() => { /* localStorage already recorded it */ });
  };

  const versions = health?.hunterpie_version ?? health?.game_version
    ? t("app.versions", {
        hunterpie: health?.hunterpie_version ?? "?",
        game: health?.game_version ?? "?",
      })
    : undefined;

  // First-run source note: which capture tools were found, and what each one
  // can (and cannot) provide so a single-source setup isn't mistaken for a bug.
  const sourceNote = (() => {
    if (!health) return null;
    const sources = health.sources ?? [];
    const hp = sources.some((s) => s.kind === "hunterpie");
    const rf = sources.some((s) => s.kind === "reframework");
    if (!hp && !rf) {
      return { warn: true, text: t("app.sourceNone") };
    }
    if (hp && rf) return { warn: false, text: t("app.sourceBoth") };
    if (hp) return { warn: false, text: t("app.sourceHunterpie") };
    return { warn: false, text: t("app.sourceReframework") };
  })();

  // A missing capture source is not something to hide behind a remembered
  // fold: force the line open when it warns.
  useEffect(() => {
    if (sourceNote?.warn) setSourceOpen(true);
  }, [sourceNote?.warn]);

  return (
    <ToastProvider>
      <header className="topbar">
        <h1>HunterPie Analytics</h1>
        <span className={`status-dot ${health ? "on" : ""}`} />
        <span className="status-text" title={versions}>
          {health
            ? t("app.ingestOnline", { hunts: health.hunts })
            : (healthQ.error ?? t("app.connecting"))}
        </span>
        {sourceNote && (
          <button
            type="button"
            className={`source-pill${sourceNote.warn ? " warn" : ""}`}
            aria-expanded={sourceOpen}
            aria-controls={sourceOpen ? "source-note" : undefined}
            aria-label={t("app.dataSource")}
            title={sourceNote.text}
            onClick={() => changeSourceOpen(!sourceOpen)}
          >
            ⓘ
          </button>
        )}
        <ImportButton onImported={() => { apiInvalidate(); healthQ.refetch(); }} />
        <HuntsManager />
        <UpdatePill enabled={scopeReady && checkUpdates} />
        <ModPill mod={health?.mod} />
        <SettingsMenu includeFailed={includeFailed} onIncludeFailed={changeIncludeFailed}
          checkUpdates={checkUpdates} onCheckUpdates={changeCheckUpdates}
          appVersion={health?.app_version}
          onWhatsNew={() => setWhatsNewOpen(true)} />
      </header>
      {sourceNote && sourceOpen && (
        <div className={`source-note${sourceNote.warn ? " warn" : ""}`} id="source-note">
          <span className="source-note-text">{sourceNote.text}</span>
          <button
            type="button"
            className="source-note-close"
            title={t("app.hide")}
            aria-label={t("app.hideSourceNote")}
            onClick={() => changeSourceOpen(false)}
          >
            ▴
          </button>
        </div>
      )}
      {scopeReady && (
        <ScopeBar scope={scope} onScope={changeScope}
          variantId={scope.length === 1 ? variantId : null}
          onVariant={changeVariant}
          weaponName={scope.length === 1 ? weaponName : null}
          onWeaponName={changeWeaponName}
          partySize={partySize} onParty={changeParty} partyFixed={partyFixed} />
      )}
      <div className="hunt-mode-bar">
        <span className="hunt-mode-label">{t("favorites.switch.label")}</span>
        <div className="seg" role="group" aria-label={t("favorites.switch.aria")}>
          <button
            type="button"
            className={favoritesOnly ? "" : "on"}
            aria-pressed={!favoritesOnly}
            onClick={() => changeFavorites(false)}
          >
            {t("favorites.switch.all")}
          </button>
          <button
            type="button"
            className={favoritesOnly ? "on" : ""}
            aria-pressed={favoritesOnly}
            onClick={() => changeFavorites(true)}
          >
            ★ {t("favorites.switch.only")}
            {health?.favorites != null ? ` (${health.favorites})` : ""}
          </button>
        </div>
        {favoritesOnly && health?.favorites === 0 && (
          <p className="hunt-mode-hint" role="status" aria-live="polite">
            {t("favorites.none")}
          </p>
        )}
      </div>
      <nav className="tabs">
        {TABS.map((tabDef) => (
          <button key={tabDef.id} className={tabDef.id === tab ? "active" : ""} onClick={() => changeTab(tabDef.id)}>
            {t(tabDef.title)}
          </button>
        ))}
      </nav>
      <main>
        <p className="blurb">{t(active.blurb)}</p>
        {active.render(ctx)}
      </main>
      <WhatsNew appVersion={appVersion} open={whatsNewOpen} onClose={closeWhatsNew} />
    </ToastProvider>
  );
}

/** Locale provider sits outside the app so `useT()` is available everywhere,
 *  exactly like ToastProvider. */
export default function Home() {
  return (
    <I18nProvider>
      <Dashboard />
    </I18nProvider>
  );
}

// Re-export for tests/other modules that keyed off the api cache directly.