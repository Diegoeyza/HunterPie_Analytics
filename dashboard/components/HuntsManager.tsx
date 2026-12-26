"use client";

import { useEffect, useMemo, useState } from "react";
import { apiInvalidate, apiPatch, apiSend, type HuntSummary } from "../lib/api";
import { fmtClearTime, fmtDate, fmtDateTime } from "../lib/format";
import { ApiState, useAllHunts } from "../lib/useApi";
import Modal from "./Modal";
import FavoriteButton from "./FavoriteButton";
import { useToast } from "./Toast";
import { useT } from "@/lib/i18n";
import { monsterName } from "@/lib/names";

type ConfirmDelete =
  | { kind: "one"; id: number }
  | { kind: "batch"; ids: number[] }
  | null;

/** Header-level hunt manager: searchable list of every hunt with
 *  ignore/restore, single or batch delete (soft, restorable via "show
 *  deleted") and a destructive inline confirmation. Mutations invalidate
 *  the cached API data so the tabs update without a reload. */
export default function HuntsManager() {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [confirm, setConfirm] = useState<ConfirmDelete>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [showDeleted, setShowDeleted] = useState(false);
  const [overrides, setOverrides] = useState<Map<number, boolean>>(new Map());
  const [favoriteOverrides, setFavoriteOverrides] = useState<Map<number, boolean>>(new Map());
  const toast = useToast();
  const { t, locale } = useT();

  const { data, error, loading, refetch } = useAllHunts(
    open ? {
      include_ignored: 1,
      ...(showDeleted ? { include_deleted: 1 } : {}),
    } : null);
  const hunts = useMemo(() => {
    const list = data?.hunts ?? null;
    if (!list || (overrides.size === 0 && favoriteOverrides.size === 0)) return list;
    return list.map((h) => {
      let out = h;
      if (overrides.has(h.id)) out = { ...out, ignored: overrides.get(h.id)! };
      if (favoriteOverrides.has(h.id)) out = { ...out, favorite: favoriteOverrides.get(h.id)! };
      return out;
    });
  }, [data, overrides, favoriteOverrides]);

  useEffect(() => {
    if (open) {
      setQ("");
      setOverrides(new Map());
      setFavoriteOverrides(new Map());
      setSelectedIds(new Set());
      setConfirm(null);
      setBatchBusy(false);
    }
  }, [open]);

  // Reconcile optimistic stars with every refetch: the server is the truth
  // once it answers (the same hunt may have been toggled from the Hunts tab).
  useEffect(() => {
    setFavoriteOverrides(new Map());
  }, [data]);

  // Drop selected/deleted rows from the selection when a refetch changes
  // which hunts are live.
  useEffect(() => {
    if (!hunts) return;
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev;
      const live = new Set(hunts.filter((h) => !h.deleted).map((h) => h.id));
      const next = new Set([...prev].filter((id) => live.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [hunts]);

  // Drop a pending confirmation if its hunt(s) vanished (deleted from another
  // tab or hidden by a refetch).
  useEffect(() => {
    if (!confirm || !hunts) return;
    if (confirm.kind === "one") {
      if (!hunts.some((h) => h.id === confirm.id)) setConfirm(null);
      return;
    }
    const live = new Set(hunts.filter((h) => !h.deleted).map((h) => h.id));
    const ids = confirm.ids.filter((id) => live.has(id));
    if (ids.length === 0) setConfirm(null);
    else if (ids.length !== confirm.ids.length) setConfirm({ kind: "batch", ids });
  }, [confirm, hunts]);

  const filtered = useMemo(() => {
    // "#1209" works like "1209" here too; the list only stores the number.
    const needle = q.trim().toLowerCase().replace(/^#/, "");
    if (!needle) return hunts ?? [];
    return (hunts ?? []).filter((h) =>
      String(h.id).includes(needle) ||
      h.monster.toLowerCase().includes(needle) ||
      monsterName(h.monster, h.monster_id).toLowerCase().includes(needle) ||
      fmtDate(h.started_at).includes(needle));
  }, [hunts, q, locale]);

  const selectableIds = useMemo(
    () => filtered.filter((h) => !h.deleted).map((h) => h.id),
    [filtered]);
  const allShownSelected = selectableIds.length > 0
    && selectableIds.every((id) => selectedIds.has(id));
  const someShownSelected = selectableIds.some((id) => selectedIds.has(id));

  const confirmHunt = confirm?.kind === "one"
    ? hunts?.find((h) => h.id === confirm.id) ?? null
    : null;

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectAll = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      const every = selectableIds.length > 0
        && selectableIds.every((id) => next.has(id));
      for (const id of selectableIds) {
        if (every) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  };

  const dropSelected = (ids: number[]) => {
    const gone = new Set(ids);
    setSelectedIds((prev) => {
      if (![...prev].some((id) => gone.has(id))) return prev;
      const next = new Set(prev);
      for (const id of gone) next.delete(id);
      return next;
    });
  };

  const changeFavorite = (id: number, favorite: boolean) => {
    setFavoriteOverrides((m) => new Map(m).set(id, favorite));
  };

  const toggle = async (h: HuntSummary) => {
    setBusyId(h.id);
    try {
      const res = await apiPatch<{ id: number; ignored: boolean }>(
        `/hunts/${h.id}/ignore`, { ignored: !h.ignored });
      setOverrides((m) => new Map(m).set(h.id, res.ignored));
      apiInvalidate();
    } catch (e) {
      toast.push(e instanceof Error ? e.message : t("table.hunts.toggleFailed"), true);
    } finally {
      setBusyId(null);
    }
  };

  const remove = async (h: HuntSummary) => {
    setBusyId(h.id);
    setConfirm(null);
    try {
      await apiSend<{ id: number; deleted: boolean }>("DELETE", `/hunts/${h.id}`);
      toast.push(t("table.hunts.deletedToast", { id: h.id }));
      dropSelected([h.id]);
      apiInvalidate();
      refetch();
    } catch (e) {
      toast.push(e instanceof Error ? e.message : t("table.hunts.deleteFailed"), true);
    } finally {
      setBusyId(null);
    }
  };

  const removeBatch = async (ids: number[]) => {
    setBatchBusy(true);
    setConfirm(null);
    try {
      const res = await apiSend<{ deleted: number[]; skipped: number[] }>(
        "POST", "/hunts/batch-delete", { ids });
      const count = res.deleted.length;
      if (count > 0) {
        toast.push(t(count === 1
          ? "table.hunts.deletedBatchToast.one"
          : "table.hunts.deletedBatchToast.other", { count }));
      }
      dropSelected(res.deleted);
      apiInvalidate();
      refetch();
    } catch (e) {
      toast.push(e instanceof Error ? e.message : t("table.hunts.deleteFailed"), true);
    } finally {
      setBatchBusy(false);
    }
  };

  const restore = async (h: HuntSummary) => {
    setBusyId(h.id);
    try {
      await apiSend<{ id: number; deleted: boolean }>("POST", `/hunts/${h.id}/restore`);
      toast.push(t("table.hunts.restoredToast", { id: h.id }));
      apiInvalidate();
      refetch();
    } catch (e) {
      toast.push(e instanceof Error ? e.message : t("table.hunts.restoreFailed"), true);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <button type="button" className="import-button" onClick={() => setOpen(true)}>
        {t("table.hunts.open")}
      </button>
      {open && (
        <Modal label={t("table.hunts.manageLabel")} onClose={() => setOpen(false)}>
          <div className="modal-head">
            <h2>{t("table.hunts.title")}{hunts ? ` (${hunts.length})` : ""}</h2>
            <button type="button" className="import-button" onClick={() => { setOpen(false); refetch(); }}>
              {t("common.close")}
            </button>
          </div>
          <input
            className="modal-search"
            autoFocus
            placeholder={t("table.hunts.search")}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <div className="hunt-toolbar">
            <label className="hunt-filter">
              <input
                type="checkbox"
                checked={allShownSelected}
                ref={(el) => {
                  if (el) el.indeterminate = someShownSelected && !allShownSelected;
                }}
                disabled={batchBusy || selectableIds.length === 0}
                onChange={toggleSelectAll}
              />
              <span>{t("table.hunts.selectAll")}</span>
            </label>
            <label className="hunt-filter">
              <input type="checkbox" checked={showDeleted}
                onChange={(e) => setShowDeleted(e.target.checked)} />
              <span>{t("table.hunts.showDeleted")}</span>
            </label>
            {selectedIds.size > 0 && (
              <div className="hunt-batch">
                <span aria-live="polite">
                  {t("table.hunts.selectedCount", { count: selectedIds.size })}
                </span>
                <button type="button" className="row-action"
                  disabled={batchBusy}
                  onClick={() => setSelectedIds(new Set())}>
                  {t("table.hunts.clearSelection")}
                </button>
                <button type="button" className="row-action danger"
                  disabled={batchBusy}
                  onClick={() => setConfirm({ kind: "batch", ids: [...selectedIds] })}>
                  {t("table.hunts.deleteSelected", { count: selectedIds.size })}
                </button>
              </div>
            )}
          </div>
          {confirm?.kind === "one" && confirmHunt && (
            <div className="confirm-bar" role="alertdialog" aria-label={t("table.hunts.confirmLabel")}>
              <span>
                {t("table.hunts.confirmBefore")}{" "}
                <b>#{confirmHunt.id} {monsterName(confirmHunt.monster, confirmHunt.monster_id)}</b>
                {t("table.hunts.confirmAfter")}
              </span>
              <button type="button" className="row-action"
                onClick={() => setConfirm(null)}>
                {t("common.cancel")}
              </button>
              <button type="button" className="row-action danger"
                disabled={busyId === confirmHunt.id}
                onClick={() => remove(confirmHunt)}>
                {busyId === confirmHunt.id ? "…" : t("table.hunts.delete")}
              </button>
            </div>
          )}
          {confirm?.kind === "batch" && (
            <div className="confirm-bar" role="alertdialog" aria-label={t("table.hunts.confirmLabel")}>
              <span>
                {t("table.hunts.confirmBatch", { count: confirm.ids.length })}
              </span>
              <button type="button" className="row-action"
                disabled={batchBusy}
                onClick={() => setConfirm(null)}>
                {t("common.cancel")}
              </button>
              <button type="button" className="row-action danger"
                disabled={batchBusy}
                onClick={() => removeBatch(confirm.ids)}>
                {batchBusy ? "…" : t("table.hunts.delete")}
              </button>
            </div>
          )}
          <ApiState error={error} loading={loading || !hunts} />
          {hunts && (
            <div className="hunt-list">
              {filtered.map((h) => (
                <div key={h.id}
                  className={`hunt-row${h.ignored ? " is-ignored" : ""}${h.deleted ? " is-deleted" : ""}`}>
                  {!h.deleted && (
                    <input
                      type="checkbox"
                      className="hunt-select"
                      checked={selectedIds.has(h.id)}
                      disabled={batchBusy || busyId === h.id}
                      aria-label={t("table.hunts.selectHunt", { id: h.id })}
                      onChange={() => toggleSelect(h.id)}
                    />
                  )}
                  {!h.deleted && (
                    <FavoriteButton hunt={h} onChanged={changeFavorite}
                      disabled={batchBusy || busyId === h.id} />
                  )}
                  <span className="hunt-id">#{h.id}</span>
                  <span className="hunt-main">
                    <strong>{monsterName(h.monster, h.monster_id)}</strong>
                    {h.quest_stars != null && <span> {h.quest_stars}★</span>}
                    <span className="hunt-sub">
                      {fmtDateTime(h.started_at)} · {t("table.hunts.players", { count: h.players })} ·{" "}
                      {h.clear_s != null ? fmtClearTime(h.clear_s) : "—"}{" "}
                      · {h.cleared ? t("table.hunts.cleared") : t("table.hunts.failed")}
                      {h.deleted ? ` · ${t("table.hunts.deleted")}` : ""}
                    </span>
                  </span>
                  {h.deleted ? (
                    <button
                      type="button"
                      className="row-action"
                      disabled={busyId === h.id || batchBusy}
                      title={t("table.hunts.restoreTitle", { id: h.id })}
                      onClick={() => restore(h)}
                    >
                      {busyId === h.id ? "…" : t("table.hunts.restore")}
                    </button>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="row-action"
                        disabled={busyId === h.id || batchBusy}
                        title={h.ignored
                          ? t("table.hunts.restoreIgnoredTitle", { id: h.id })
                          : t("table.hunts.ignoreTitle", { id: h.id })}
                        onClick={() => toggle(h)}
                      >
                        {busyId === h.id ? "…" : h.ignored ? t("table.hunts.restore") : t("table.hunts.ignore")}
                      </button>
                      <button
                        type="button"
                        className="row-action danger"
                        disabled={busyId === h.id || batchBusy}
                        title={t("table.hunts.deleteTitle", { id: h.id })}
                        onClick={() => setConfirm({ kind: "one", id: h.id })}
                      >
                        {t("table.hunts.delete")}
                      </button>
                    </>
                  )}
                </div>
              ))}
              {filtered.length === 0 && <p className="hunt-empty">{t("table.hunts.noMatch")}</p>}
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
