"use client";

import { useState, type MouseEvent } from "react";
import { apiInvalidate, apiPatch, type HuntSummary } from "../lib/api";
import { useT } from "@/lib/i18n";
import { useToast } from "./Toast";

/** Star toggle for one hunt. Optimistically reports the new state to the
 *  caller (which keeps it merged over the fetched list) and invalidates the
 *  API cache so every mounted tab refetches.
 *
 *  Always stops click propagation: the star lives inside clickable hunt rows
 *  (Hunts table, hunt manager) that would otherwise open their popup. */
export default function FavoriteButton({ hunt, onChanged, disabled }: {
  hunt: HuntSummary;
  onChanged: (id: number, favorite: boolean) => void;
  disabled?: boolean;
}) {
  const { t } = useT();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const label = t(hunt.favorite ? "hunts.favorite.remove" : "hunts.favorite.add", { id: hunt.id });

  const toggle = async (e: MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    e.preventDefault();
    if (busy || disabled) return;
    const previous = hunt.favorite;
    const next = !previous;
    // Optimistic: flip the caller's row immediately, including rows that
    // disappear from the favorites-mode table while the request is in flight.
    onChanged(hunt.id, next);
    setBusy(true);
    try {
      await apiPatch<{ id: number; favorite: boolean }>(
        `/hunts/${hunt.id}/favorite`, { favorite: next });
      apiInvalidate();
    } catch {
      onChanged(hunt.id, previous);
      toast.push(t("hunts.favorite.error", { id: hunt.id }), true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      className={`star${hunt.favorite ? " on" : ""}`}
      aria-pressed={hunt.favorite}
      aria-label={label}
      title={label}
      aria-busy={busy}
      disabled={busy || disabled}
      onClick={toggle}
    >
      ★
    </button>
  );
}
