// components/series/SeriesBrowser.tsx
"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { SermonSeries } from "@/app/interfaces/article";
import { MyWork } from "./MyWork";
import { STATUS_CLASS, STATUS_LABEL, STATUS_ORDER, countByStatus, seriesName } from "./progress";

/** 同工的系列總覽：第一層按書卷或大範圍主題分組，第二層為各邏輯系列。 */

const BAR_CLASS: Record<string, string> = {
  processing: "bg-sky-300",
  published: "bg-emerald-500",
  assigned: "bg-amber-400",
  ready: "bg-stone-200",
};

interface SeriesGroupBucket {
  name: string;
  series: SermonSeries[];
  totalSermons: number;
  counts: Record<string, number>;
}

function Counts({ counts }: { counts: Record<string, number> }) {
  return (
    <span className="flex flex-wrap gap-2 text-sm">
      {STATUS_ORDER.map((status) => (
        <span key={status} className={`rounded-full px-2.5 py-0.5 ${STATUS_CLASS[status]}`}>
          {STATUS_LABEL[status]} {counts[status] ?? 0}
        </span>
      ))}
    </span>
  );
}

function Bar({ counts, total }: { counts: Record<string, number>; total: number }) {
  return (
    <span className="flex h-2 w-full overflow-hidden rounded-full bg-stone-100" aria-hidden="true">
      {STATUS_ORDER.map((status) => (
        <span key={status} className={BAR_CLASS[status]} style={{ width: `${total ? ((counts[status] ?? 0) / total) * 100 : 0}%` }} />
      ))}
    </span>
  );
}

export const SeriesBrowser = () => {
  const [seriesList, setSeriesList] = useState<SermonSeries[] | null>(null);
  const [error, setError] = useState("");
  const [selectedGroup, setSelectedGroup] = useState<string>("全部");
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});

  useEffect(() => {
    fetch("/api/sc_api/sermon_series", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : Promise.reject(res.status)))
      .then(setSeriesList)
      .catch((status) => setError(`讀取失敗（${status}）`));
  }, []);

  const groups = useMemo<SeriesGroupBucket[]>(() => {
    if (!seriesList) return [];
    const order: string[] = [];
    const byGroup = new Map<string, SermonSeries[]>();
    for (const s of seriesList) {
      const g = (s.group || "").trim() || "其他";
      if (!byGroup.has(g)) {
        order.push(g);
        byGroup.set(g, []);
      }
      byGroup.get(g)!.push(s);
    }
    return order.map((name) => {
      const items = byGroup.get(name)!;
      const sermons = items.flatMap((s) => s.sermons);
      return {
        name,
        series: items,
        totalSermons: sermons.length,
        counts: countByStatus(sermons),
      };
    });
  }, [seriesList]);

  if (error) return <p className="py-20 text-center text-rose-800">{error}</p>;
  if (!seriesList) return <p className="py-20 text-center text-stone-600" role="status">正在讀取…</p>;

  const all = seriesList.flatMap((series) => series.sermons);
  const totals = countByStatus(all);
  const visibleGroups = selectedGroup === "全部" ? groups : groups.filter((g) => g.name === selectedGroup);

  const isExpanded = (groupName: string) => {
    if (selectedGroup !== "全部") return true;
    return Boolean(expandedGroups[groupName]);
  };

  const toggleGroup = (groupName: string) => {
    setExpandedGroups((prev) => ({ ...prev, [groupName]: !prev[groupName] }));
  };

  const allExpanded = visibleGroups.length > 0 && visibleGroups.every((g) => isExpanded(g.name));
  const toggleAll = () => {
    const next = !allExpanded;
    const updated: Record<string, boolean> = {};
    for (const g of groups) {
      updated[g.name] = next;
    }
    setExpandedGroups(updated);
  };

  return (
    <div className="flex flex-col gap-6">
      <MyWork seriesList={seriesList} />

      <section className="flex flex-col gap-3 rounded-2xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <h2 className="text-lg font-bold text-stone-900">
            全部 {all.length} 篇
            <span className="ml-2 font-mono text-sm font-normal text-stone-500">
              {groups.length} 個書卷／主題 · {seriesList.length} 個系列
            </span>
          </h2>
          <Counts counts={totals} />
        </div>
        <Bar counts={totals} total={all.length} />

        {groups.length > 1 ? (
          <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-stone-100 pt-3">
            <div className="flex flex-wrap gap-2" role="tablist" aria-label="書卷與大主題篩選">
              <button
                type="button"
                role="tab"
                aria-selected={selectedGroup === "全部"}
                onClick={() => setSelectedGroup("全部")}
                className={`rounded-full px-3 py-1 text-sm transition ${
                  selectedGroup === "全部"
                    ? "bg-stone-900 font-medium text-white"
                    : "bg-stone-100 text-stone-700 hover:bg-stone-200"
                }`}
              >
                全部 ({groups.length})
              </button>
              {groups.map((g) => (
                <button
                  key={g.name}
                  type="button"
                  role="tab"
                  aria-selected={selectedGroup === g.name}
                  onClick={() => setSelectedGroup(g.name)}
                  className={`rounded-full px-3 py-1 text-sm transition ${
                    selectedGroup === g.name
                      ? "bg-stone-900 font-medium text-white"
                      : "bg-stone-100 text-stone-700 hover:bg-stone-200"
                  }`}
                >
                  {g.name}
                  <span className={`ml-1 font-mono text-xs ${selectedGroup === g.name ? "text-stone-300" : "text-stone-500"}`}>
                    {g.totalSermons}
                  </span>
                </button>
              ))}
            </div>

            {selectedGroup === "全部" ? (
              <button
                type="button"
                onClick={toggleAll}
                className="text-sm font-medium text-amber-800 hover:text-amber-950"
              >
                {allExpanded ? "全部收合" : "全部展開"}
              </button>
            ) : null}
          </div>
        ) : null}
      </section>

      <div className="flex flex-col gap-4">
        {visibleGroups.map((group) => {
          const open = isExpanded(group.name);
          return (
            <section
              key={group.name}
              className="overflow-hidden rounded-2xl border border-stone-200 bg-white"
            >
              <button
                type="button"
                aria-expanded={open}
                onClick={() => (selectedGroup === "全部" ? toggleGroup(group.name) : setSelectedGroup("全部"))}
                className="flex w-full flex-col gap-2.5 bg-stone-50/70 px-5 py-4 text-left hover:bg-stone-50 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-amber-700"
              >
                <span className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1.5">
                  <span className="flex items-baseline gap-2.5">
                    <span
                      className={`inline-block text-xs text-stone-500 transition-transform ${open ? "rotate-90" : ""}`}
                      aria-hidden="true"
                    >
                      ▶
                    </span>
                    <span className="text-base font-bold text-stone-900">{group.name}</span>
                    <span className="font-mono text-sm font-normal text-stone-500">
                      {group.series.length} 個系列 · {group.totalSermons} 篇
                    </span>
                  </span>
                  <Counts counts={group.counts} />
                </span>
                <Bar counts={group.counts} total={group.totalSermons} />
              </button>

              {open ? (
                <ol className="border-t border-stone-200 bg-white">
                  {group.series.map((series) => {
                    const counts = countByStatus(series.sermons);
                    const { name, subtitle } = seriesName(series);
                    return (
                      <li key={series.id} className="border-t border-stone-100 first:border-t-0">
                        <Link
                          href={`/resources/series/${encodeURIComponent(series.id)}`}
                          className="flex flex-col gap-2 py-4 pl-9 pr-5 hover:bg-stone-50 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-amber-700"
                        >
                          <span className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                            <span className="flex flex-col">
                              <span className="font-semibold text-stone-900">
                                {name}
                                <span className="ml-2 font-mono text-sm font-normal text-stone-500">
                                  {series.sermons.length} 篇
                                </span>
                                {series.independent_lectures ? (
                                  <span className="ml-2 rounded-full bg-stone-100 px-2 py-0.5 text-xs font-normal text-stone-600">
                                    獨立單講
                                  </span>
                                ) : null}
                              </span>
                              {subtitle ? <span className="text-sm text-stone-500">{subtitle}</span> : null}
                            </span>
                            <Counts counts={counts} />
                          </span>
                          <Bar counts={counts} total={series.sermons.length} />
                        </Link>
                      </li>
                    );
                  })}
                </ol>
              ) : null}
            </section>
          );
        })}
      </div>
    </div>
  );
};
