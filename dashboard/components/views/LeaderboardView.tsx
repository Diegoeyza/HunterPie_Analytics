"use client";

import { useEffect, useState, type ReactNode } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { fmtDps, fmtInt, fmtPct } from "../../lib/format";
import { ApiState, useApi, type ApiParams } from "../../lib/useApi";
import DataTable from "../DataTable";
import { MonsterSelect, StarsSelect, WeaponSelect } from "../FilterBar";
import { useFilterOptions } from "../useFilterOptions";
import EmptyState, { ScopeEmpty, scopeNames } from "../EmptyState";
import { useT, type TFn } from "@/lib/i18n";

type Board = "dps" | "share2" | "share3" | "share4" | "carts";
type Metric = "dps" | "share" | "carts";

interface BoardOption {
  id: Board;
  label: string;
  party: 2 | 3 | 4 | null;
}

interface Leader {
  player_id: number;
  player: string;
  hunts: number;
  avg_dps?: number;
  best_dps?: number;
  avg_share?: number;
  carts?: number | null;
  max_carts?: number;
  cart_index?: number;
}

const metricFor = (board: Board): Metric =>
  board === "carts" ? "carts" : board === "dps" ? "dps" : "share";

const boardsFor = (t: TFn): BoardOption[] => [
  { id: "dps", label: t("leaderboard.board.dps"), party: null },
  { id: "share2", label: t("leaderboard.board.share2"), party: 2 },
  { id: "share3", label: t("leaderboard.board.share3"), party: 3 },
  { id: "share4", label: t("leaderboard.board.share4"), party: 4 },
  { id: "carts", label: t("leaderboard.board.carts"), party: null },
];

const columnsFor = (t: TFn, metric: Metric): ColumnDef<Leader>[] => {
  const position: ColumnDef<Leader> = {
    id: "position",
    header: "#",
    enableSorting: false,
    meta: { cls: "num" },
    // Rank follows the table's current sorted order, not the server's default
    // order, so clicking any header renumbers the visible leaderboard.
    cell: ({ row, table }) => {
      const sorted = table.getPrePaginationRowModel().rows;
      return sorted.findIndex((r) => r.id === row.id) + 1;
    },
  };
  const player: ColumnDef<Leader> = {
    id: "player", accessorKey: "player", header: t("leaderboard.col.player"),
  };
  const totalCarts: ColumnDef<Leader> = {
    id: "carts",
    accessorFn: (r) => r.carts ?? -1,
    header: () => (
      <span title={t("leaderboard.cartsHint")}>{t("leaderboard.col.carts")}</span>
    ),
    meta: { cls: "num" },
    cell: ({ row }) => row.original.carts == null
      ? <span title={t("leaderboard.cartsHint")}>—</span>
      : fmtInt(row.original.carts),
  };
  if (metric === "share") {
    return [
      position,
      player,
      {
        id: "avg_share",
        accessorKey: "avg_share",
        header: t("leaderboard.col.avgShare"),
        meta: { cls: "num" },
        cell: ({ row }) => fmtPct(row.original.avg_share ?? 0, 1),
      },
      {
        id: "hunts", accessorKey: "hunts",
        header: t("leaderboard.col.hunts"), meta: { cls: "num" },
      },
      totalCarts,
    ];
  }
  if (metric === "carts") {
    return [
      position,
      player,
      {
        id: "cart_index",
        accessorKey: "cart_index",
        header: t("leaderboard.col.cartIndex"),
        meta: { cls: "num" },
        cell: ({ row }) => (row.original.cart_index ?? 0).toFixed(2),
      },
      totalCarts,
      {
        id: "max_carts", accessorKey: "max_carts",
        header: t("leaderboard.col.maxCarts"), meta: { cls: "num" },
      },
      {
        id: "hunts", accessorKey: "hunts",
        header: t("leaderboard.col.hpHunts"), meta: { cls: "num" },
      },
    ];
  }
  return [
    position,
    player,
    {
      id: "hunts", accessorKey: "hunts",
      header: t("leaderboard.col.hunts"), meta: { cls: "num" },
    },
    {
      id: "avg_dps",
      accessorKey: "avg_dps",
      header: t("leaderboard.col.avgDps"),
      meta: { cls: "num" },
      cell: ({ row }) => fmtDps(row.original.avg_dps ?? 0),
    },
    {
      id: "best_dps",
      accessorKey: "best_dps",
      header: t("leaderboard.col.bestDps"),
      meta: { cls: "num" },
      cell: ({ row }) => fmtDps(row.original.best_dps ?? 0),
    },
    totalCarts,
  ];
};

const sortFor = (metric: Metric): string =>
  metric === "share" ? "avg_share" : metric === "carts" ? "cart_index" : "avg_dps";

/** Keyed per board so useApi starts clean instead of briefly rendering the
 *  previous board's rows under the new board's columns. */
function LeaderboardBoard({ board, metric, boardParty, query, scope, clearScope, boardPicker, filters }: {
  board: Board;
  metric: Metric;
  boardParty: 2 | 3 | 4 | null;
  query: ApiParams;
  scope: number[];
  clearScope: () => void;
  boardPicker: ReactNode;
  filters: ReactNode;
}) {
  const { t } = useT();
  const opts = useFilterOptions();
  const { data, error, loading } = useApi<{ leaders: Leader[] }>("/leaderboard", query);
  const rows = data?.leaders ?? null;

  if (error || loading || !rows) {
    return (
      <div className="card">
        {boardPicker}
        {filters}
        <ApiState error={error} loading={loading} />
      </div>
    );
  }

  if (rows.length === 0) {
    if (metric === "carts") {
      if (scope.length > 0) {
        return (
          <div className="card">
            {boardPicker}
            {filters}
            <ScopeEmpty names={scopeNames(scope, opts?.players)} onClear={clearScope}>
              <p>{t("leaderboard.empty.cartsNone")}</p>
            </ScopeEmpty>
          </div>
        );
      }
      return (
        <div className="card">
          {boardPicker}
          {filters}
          <EmptyState what={t("leaderboard.empty.cartsWhat")}>
            <p>{t("leaderboard.empty.cartsNone")}</p>
          </EmptyState>
        </div>
      );
    }
    if (scope.length > 0) {
      return (
        <div className="card">
          {boardPicker}
          {filters}
          <ScopeEmpty names={scopeNames(scope, opts?.players)} onClear={clearScope}>
            <p>{t("leaderboard.empty.scope")}</p>
          </ScopeEmpty>
        </div>
      );
    }
    return (
      <div className="card">
        {boardPicker}
        {filters}
        <EmptyState what={t("leaderboard.empty.what")}>
          <p>{t("leaderboard.empty.none")}</p>
        </EmptyState>
      </div>
    );
  }

  const heading = metric === "share"
    ? t("leaderboard.heading.share", {
      count: rows.length, party: boardParty ?? 2,
    })
    : metric === "carts"
      ? t("leaderboard.heading.carts", { count: rows.length })
      : t("leaderboard.heading", { count: rows.length });

  return (
    <div className="card">
      {boardPicker}
      {filters}
      <h2>{heading}</h2>
      {metric === "share" && (
        <p className="blurb">{t("leaderboard.shareNote", { party: boardParty ?? 2 })}</p>
      )}
      {metric === "carts" && (
        <p className="blurb">{t("leaderboard.cartsNote")}</p>
      )}
      <DataTable
        key={board}
        data={rows}
        columns={columnsFor(t, metric)}
        initialSort={[{ id: sortFor(metric), desc: true }]}
        getRowId={(r) => String(r.player_id)}
      />
    </div>
  );
}

export default function LeaderboardView({ scope, variantId, weaponName, clearScope, partySize, setPartyFixed, includeFailed, favoritesOnly }: { scope: number[]; variantId: number | string | null; weaponName: string | null; clearScope: () => void; partySize: number | null; setPartyFixed: (size: number | null) => void; includeFailed: boolean; favoritesOnly: boolean }) {
  const { t } = useT();
  const opts = useFilterOptions();
  const [monster, setMonster] = useState("");
  const [weapon, setWeapon] = useState("");
  const [stars, setStars] = useState("");
  const [minHunts, setMinHunts] = useState(1);
  const [board, setBoard] = useState<Board>("dps");
  const boardOption = boardsFor(t).find((b) => b.id === board) ?? boardsFor(t)[0];
  const boardParty = boardOption.party;
  const metric = metricFor(board);

  // Damage-share boards lock the global Party selector to their fixed size.
  useEffect(() => {
    setPartyFixed(boardParty);
    return () => setPartyFixed(null);
  }, [boardParty, setPartyFixed]);

  const requestParty = boardParty ?? partySize;
  const query: ApiParams = {
    metric,
    ...(scope.length > 0 && { player_ids: scope.join(",") }),
    ...(variantId !== null && { variant_id: variantId }),
    ...(monster && { monster_id: Number(monster) }),
    ...(weapon && { weapon_id: Number(weapon) }),
    ...(weaponName && { weapon_name: weaponName }),
    ...(stars && { stars: Number(stars) }),
    ...(requestParty != null && { players: requestParty }),
    ...(includeFailed && { include_failed: true }),
    ...(favoritesOnly && { favorites: 1 }),
    min_hunts: minHunts,
  };

  const boardPicker = (
    <div className="filters">
      <div className="seg" role="group" aria-label={t("leaderboard.board.aria")}>
        {boardsFor(t).map((b) => (
          <button key={b.id} type="button" className={board === b.id ? "on" : ""}
            aria-pressed={board === b.id}
            onClick={() => setBoard(b.id)}>
            {b.label}
          </button>
        ))}
      </div>
    </div>
  );

  const filters = (
    <div className="filters">
      <MonsterSelect value={monster} opts={opts}
        onChange={(v) => { setMonster(v); setStars(""); }} />
      <WeaponSelect value={weapon} onChange={setWeapon} opts={opts} />
      <StarsSelect value={stars} onChange={setStars} monster={monster} opts={opts} />
      <label>{t("leaderboard.filter.minHunts")}
        <input type="number" min={1} value={minHunts}
          onChange={(e) => setMinHunts(Math.max(1, Number(e.target.value) || 1))} />
      </label>
    </div>
  );

  return (
    <LeaderboardBoard
      key={board}
      board={board}
      metric={metric}
      boardParty={boardParty}
      query={query}
      scope={scope}
      clearScope={clearScope}
      boardPicker={boardPicker}
      filters={filters}
    />
  );
}
