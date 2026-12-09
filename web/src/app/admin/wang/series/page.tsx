"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

type SlidesPipelineSummary = {
  status: "not_approved" | "queued" | "running" | "completed" | "stage_blocked" | "needs_attention" | "published";
  unit_count: number;
  passed_count?: number;
  staged_count: number;
  published_count: number;
  stage_blocked_count: number;
  needs_attention_count: number;
};

type StudyPipelineSummary = {
  status: "published" | "completed" | "running" | "queued" | "needs_attention" | "waiting_source" | "not_started";
  unit_count: number;
  done_count: number;
  published_count: number;
  no_entries_count: number;
  staged_count: number;
  running_count: number;
  queued_count: number;
  needs_attention_count: number;
  waiting_source_count: number;
};

type SeriesItem = {
  id: string;
  catalog_id?: string;
  group?: string;
  title: string;
  subtitle?: string;
  lecture_count: number;
  unit_count: number;
  ready_count: number;
  loaded_count?: number;
  approved_count: number;
  has_run?: boolean;
  status?: "loaded" | "in_progress" | "pending" | "excluded";
  independent_lectures?: boolean;
  argument_excluded?: boolean;
  argument_excluded_reason?: string;
  slides_pipeline?: SlidesPipelineSummary | null;
  study_pipeline?: StudyPipelineSummary | null;
};

type GroupBucket = {
  name: string;
  items: SeriesItem[];
  activeSeries: number;
  lectureCount: number;
  activeLectures: number;
  loadedSeries: number;
  inProgressSeries: number;
  pendingSeries: number;
  excludedSeries: number;
  loadedLectures: number;
  inProgressLectures: number;
};

function deriveStatus(s: SeriesItem): "loaded" | "in_progress" | "pending" | "excluded" {
  if (s.status) return s.status;
  if (s.argument_excluded) return "excluded";
  if (s.unit_count > 0 && (s.loaded_count ?? 0) >= s.unit_count) return "loaded";
  if (s.has_run !== false && (s.unit_count > 0 || s.ready_count > 0 || (s.loaded_count ?? 0) > 0)) return "in_progress";
  return "pending";
}

function slidesBadge(sp?: SlidesPipelineSummary | null) {
  if (!sp) return null;
  if (sp.status === "published") {
    return (
      <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
        PPT 已發布 {sp.published_count}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "completed") {
    return (
      <span className="rounded-full bg-teal-50 px-2.5 py-0.5 text-xs font-medium text-teal-700">
        PPT 已進預覽 {sp.staged_count}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "running") {
    return (
      <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-800">
        PPT 生成中 {sp.passed_count ?? sp.staged_count}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "queued") {
    return (
      <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-700">
        PPT 已排隊
      </span>
    );
  }
  if (sp.status === "stage_blocked") {
    return (
      <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-900">
        PPT 待補檔 {sp.stage_blocked_count}
      </span>
    );
  }
  if (sp.status === "needs_attention") {
    return (
      <span className="rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700">
        PPT 需處理 {sp.needs_attention_count}
      </span>
    );
  }
  return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-500">PPT 待核准</span>;
}

function studyBadge(sp?: StudyPipelineSummary | null) {
  if (!sp) return null;
  const readyCount = sp.done_count + sp.staged_count;
  if (sp.status === "published") {
    return (
      <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
        查經已發布 {sp.done_count}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "completed") {
    return (
      <span className="rounded-full bg-teal-50 px-2.5 py-0.5 text-xs font-medium text-teal-700">
        查經已預備 {readyCount}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "running") {
    return (
      <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-800">
        查經生成中 {readyCount}/{sp.unit_count}
      </span>
    );
  }
  if (sp.status === "queued") {
    return (
      <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-700">
        查經已排隊
      </span>
    );
  }
  if (sp.status === "waiting_source") {
    return (
      <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-900">
        查經待來源 {sp.waiting_source_count}
      </span>
    );
  }
  if (sp.status === "needs_attention") {
    return (
      <span className="rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700">
        查經需處理 {sp.needs_attention_count}
      </span>
    );
  }
  return (
    <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-500">
      查經待準備 {readyCount}/{sp.unit_count}
    </span>
  );
}

function StatusPills({
  loaded,
  inProgress,
  pending,
  excluded = 0,
  unitLabel = "系列",
}: {
  loaded: number;
  inProgress: number;
  pending: number;
  excluded?: number;
  unitLabel?: string;
}) {
  return (
    <span className="flex flex-wrap gap-2 text-xs">
      <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-800">
        已入庫 {loaded} {unitLabel}
      </span>
      {inProgress > 0 ? (
        <span className="rounded-full bg-amber-50 px-2.5 py-0.5 font-medium text-amber-800">
          進行中 {inProgress}
        </span>
      ) : null}
      <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-600">
        待生成 {pending}
      </span>
      {excluded > 0 ? (
        <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-stone-500">
          已排除 {excluded}
        </span>
      ) : null}
    </span>
  );
}

function ProgressBar({ loaded, inProgress, total }: { loaded: number; inProgress: number; total: number }) {
  const loadedPct = total ? (loaded / total) * 100 : 0;
  const progPct = total ? (inProgress / total) * 100 : 0;
  return (
    <span className="flex h-2 w-full overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
      <span className="bg-emerald-500" style={{ width: `${loadedPct}%` }} />
      <span className="bg-amber-400" style={{ width: `${progPct}%` }} />
    </span>
  );
}

export default function SeriesListPage() {
  const [items, setItems] = useState<SeriesItem[] | null>(null);
  const [error, setError] = useState("");
  const [selectedGroup, setSelectedGroup] = useState<string>("全部");
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});

  useEffect(() => {
    fetch("/api/admin/lecture-argument/series", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`讀取失敗（${r.status}）`))))
      .then((data) => setItems(data.series))
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  const groups = useMemo<GroupBucket[]>(() => {
    if (!items) return [];
    const order: string[] = [];
    const byGroup = new Map<string, SeriesItem[]>();
    for (const s of items) {
      const g = (s.group || "").trim() || "其他";
      if (!byGroup.has(g)) {
        order.push(g);
        byGroup.set(g, []);
      }
      byGroup.get(g)!.push(s);
    }
    return order.map((name) => {
      const list = byGroup.get(name)!;
      let loadedSeries = 0;
      let inProgressSeries = 0;
      let pendingSeries = 0;
      let excludedSeries = 0;
      let loadedLectures = 0;
      let inProgressLectures = 0;
      let lectureCount = 0;
      let activeLectures = 0;
      for (const s of list) {
        const st = deriveStatus(s);
        lectureCount += s.lecture_count;
        if (st === "excluded") {
          excludedSeries += 1;
          continue;
        }
        activeLectures += s.lecture_count;
        if (st === "loaded") {
          loadedSeries += 1;
          loadedLectures += s.lecture_count;
        } else if (st === "in_progress") {
          inProgressSeries += 1;
          inProgressLectures += s.lecture_count;
        } else {
          pendingSeries += 1;
        }
      }
      return {
        name,
        items: list,
        activeSeries: list.length - excludedSeries,
        lectureCount,
        activeLectures,
        loadedSeries,
        inProgressSeries,
        pendingSeries,
        excludedSeries,
        loadedLectures,
        inProgressLectures,
      };
    });
  }, [items]);

  const totals = useMemo(() => {
    let loadedSeries = 0;
    let inProgressSeries = 0;
    let pendingSeries = 0;
    let excludedSeries = 0;
    let loadedLectures = 0;
    let inProgressLectures = 0;
    let activeLectures = 0;
    let totalUnits = 0;
    let loadedUnits = 0;
    for (const s of items || []) {
      const st = deriveStatus(s);
      totalUnits += s.unit_count;
      loadedUnits += s.loaded_count ?? 0;
      if (st === "excluded") {
        excludedSeries += 1;
        continue;
      }
      activeLectures += s.lecture_count;
      if (st === "loaded") {
        loadedSeries += 1;
        loadedLectures += s.lecture_count;
      } else if (st === "in_progress") {
        inProgressSeries += 1;
        inProgressLectures += s.lecture_count;
      } else {
        pendingSeries += 1;
      }
    }
    return {
      activeSeries: (items || []).length - excludedSeries,
      loadedSeries,
      inProgressSeries,
      pendingSeries,
      excludedSeries,
      loadedLectures,
      inProgressLectures,
      activeLectures,
      totalUnits,
      loadedUnits,
    };
  }, [items]);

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
    for (const g of groups) updated[g.name] = next;
    setExpandedGroups(updated);
  };

  return (
    <main className="mx-auto max-w-4xl px-4 py-6">
      <h1 className="text-2xl font-bold text-slate-900">系列的論證（按邏輯單元）</h1>
      <p className="mt-2 text-sm leading-6 text-slate-600">
        第一層按書卷或大範圍主題追蹤論證層生成與入庫進度，展開後點進已生成的系列可逐單元閱讀論證、聽原音並驗收。
      </p>

      {error && <p className="mt-6 text-rose-700">{error}</p>}
      {!items && !error && <p className="mt-6 text-slate-400">載入中…</p>}
      {items && items.length === 0 && <p className="mt-6 text-slate-500">目前尚無系列資料。</p>}

      {items && items.length > 0 ? (
        <div className="mt-6 flex flex-col gap-5">
          <section className="flex flex-col gap-3 rounded-2xl border border-slate-200 bg-white p-5">
            <div className="flex flex-wrap items-baseline justify-between gap-3">
              <div>
                <h2 className="text-lg font-bold text-slate-900">
                  目標 {totals.activeSeries} 個系列
                  <span className="ml-2 font-mono text-sm font-normal text-slate-500">
                    {totals.loadedLectures} / {totals.activeLectures} 講已入庫 · {totals.loadedUnits} 個單元在庫
                  </span>
                </h2>
              </div>
              <StatusPills
                loaded={totals.loadedSeries}
                inProgress={totals.inProgressSeries}
                pending={totals.pendingSeries}
                excluded={totals.excludedSeries}
              />
            </div>
            <ProgressBar
              loaded={totals.loadedLectures}
              inProgress={totals.inProgressLectures}
              total={totals.activeLectures}
            />

            {groups.length > 1 ? (
              <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                <div className="flex flex-wrap gap-2" role="tablist" aria-label="書卷與大主題篩選">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={selectedGroup === "全部"}
                    onClick={() => setSelectedGroup("全部")}
                    className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                      selectedGroup === "全部"
                        ? "bg-slate-900 text-white"
                        : "bg-slate-100 text-slate-700 hover:bg-slate-200"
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
                      className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                        selectedGroup === g.name
                          ? "bg-slate-900 text-white"
                          : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                      }`}
                    >
                      {g.name}
                      <span
                        className={`ml-1 font-mono ${
                          selectedGroup === g.name ? "text-slate-300" : "text-slate-500"
                        }`}
                      >
                        {g.loadedSeries}/{g.activeSeries}
                      </span>
                    </button>
                  ))}
                </div>
                {selectedGroup === "全部" ? (
                  <button
                    type="button"
                    onClick={toggleAll}
                    className="text-xs font-medium text-indigo-700 hover:text-indigo-900"
                  >
                    {allExpanded ? "全部收合" : "全部展開"}
                  </button>
                ) : null}
              </div>
            ) : null}
          </section>

          <div className="flex flex-col gap-3">
            {visibleGroups.map((group) => {
              const open = isExpanded(group.name);
              return (
                <section key={group.name} className="overflow-hidden rounded-2xl border border-slate-200 bg-white">
                  <button
                    type="button"
                    aria-expanded={open}
                    onClick={() => (selectedGroup === "全部" ? toggleGroup(group.name) : setSelectedGroup("全部"))}
                    className="flex w-full flex-col gap-2 bg-slate-50/70 px-5 py-4 text-left hover:bg-slate-50"
                  >
                    <div className="flex flex-wrap items-baseline justify-between gap-3">
                      <span className="flex items-baseline gap-2.5">
                        <span
                          className={`inline-block text-xs text-slate-500 transition-transform ${open ? "rotate-90" : ""}`}
                          aria-hidden="true"
                        >
                          ▶
                        </span>
                        <span className="text-base font-bold text-slate-900">{group.name}</span>
                        <span className="font-mono text-xs text-slate-500">
                          {group.activeSeries} 個系列 · {group.loadedLectures}/{group.activeLectures} 講已入庫
                        </span>
                      </span>
                      <StatusPills
                        loaded={group.loadedSeries}
                        inProgress={group.inProgressSeries}
                        pending={group.pendingSeries}
                        excluded={group.excludedSeries}
                      />
                    </div>
                    <ProgressBar
                      loaded={group.loadedLectures}
                      inProgress={group.inProgressLectures}
                      total={group.activeLectures}
                    />
                  </button>

                  {open ? (
                    <ul className="divide-y divide-slate-100 border-t border-slate-200 bg-white">
                      {group.items.map((s) => {
                        const st = deriveStatus(s);
                        const badge =
                          st === "loaded" ? (
                            <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-800">
                              {s.loaded_count ?? 0} / {s.unit_count} 單元已入庫
                            </span>
                          ) : st === "in_progress" ? (
                            <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700">
                              {(s.loaded_count ?? 0) > 0
                                ? `${s.loaded_count} / ${s.unit_count} 單元已入庫`
                                : `${s.ready_count} / ${s.unit_count} 單元已生成`}
                            </span>
                          ) : st === "excluded" ? (
                            <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-xs text-stone-500">
                              已排除（內容重複）
                            </span>
                          ) : (
                            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-500">
                              待生成
                            </span>
                          );

                        const inner = (
                          <>
                            <div className="flex flex-wrap items-center justify-between gap-3">
                              <span className="font-semibold text-slate-900">
                                {s.title}
                                {s.independent_lectures ? (
                                  <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-xs font-normal text-slate-600">
                                    獨立單講
                                  </span>
                                ) : null}
                              </span>
                              <div className="flex flex-wrap items-center gap-1.5">
                                {badge}
                                {slidesBadge(s.slides_pipeline)}
                                {studyBadge(s.study_pipeline)}
                              </div>
                            </div>
                            <p className="mt-1 text-xs text-slate-500">
                              共 {s.lecture_count} 講
                              {s.has_run !== false && s.unit_count > 0
                                ? ` · ${s.unit_count} 個邏輯單元 · 已入庫 ${s.loaded_count ?? 0} 個`
                                : s.argument_excluded_reason
                                  ? ` · ${s.argument_excluded_reason}`
                                  : s.subtitle
                                    ? ` · ${s.subtitle}`
                                    : ""}
                              {s.approved_count > 0 ? ` · 已人工通過 ${s.approved_count} 個` : ""}
                            </p>
                          </>
                        );

                        return (
                          <li key={s.catalog_id || s.id}>
                            {s.has_run !== false ? (
                              <Link
                                prefetch={false}
                                href={`/admin/wang/series/${encodeURIComponent(s.id)}`}
                                className="block py-3.5 pl-9 pr-5 hover:bg-slate-50"
                              >
                                {inner}
                              </Link>
                            ) : (
                              <div className={`py-3.5 pl-9 pr-5 ${st === "excluded" ? "opacity-55" : "opacity-80"}`}>
                                {inner}
                              </div>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  ) : null}
                </section>
              );
            })}
          </div>
        </div>
      ) : null}
    </main>
  );
}
