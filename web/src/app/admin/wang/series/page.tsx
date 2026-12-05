"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

type SlidesPipelineSummary = {
  status: "not_approved" | "queued" | "running" | "completed" | "stage_blocked" | "needs_attention" | "published";
  unit_count: number;
  passed_count?: number;
  staged_count: number;
  published_count: number;
  stage_blocked_count: number;
  needs_attention_count: number;
};

type SeriesItem = {
  id: string;
  title: string;
  lecture_count: number;
  unit_count: number;
  ready_count: number;
  loaded_count?: number;
  approved_count: number;
  slides_pipeline?: SlidesPipelineSummary | null;
};

function slidesBadge(sp?: SlidesPipelineSummary | null) {
  if (!sp) return null;
  if (sp.status === "published") {
    return <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">PPT 已發布 {sp.published_count}/{sp.unit_count}</span>;
  }
  if (sp.status === "completed") {
    return <span className="rounded-full bg-teal-50 px-2.5 py-0.5 text-xs font-medium text-teal-700">PPT 已進預覽 {sp.staged_count}/{sp.unit_count}</span>;
  }
  if (sp.status === "running") {
    return <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-800">PPT 生成中 {sp.passed_count ?? sp.staged_count}/{sp.unit_count}</span>;
  }
  if (sp.status === "queued") {
    return <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-700">PPT 已排隊</span>;
  }
  if (sp.status === "stage_blocked") {
    return <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-900">PPT 待補檔 {sp.stage_blocked_count}</span>;
  }
  if (sp.status === "needs_attention") {
    return <span className="rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700">PPT 需處理 {sp.needs_attention_count}</span>;
  }
  return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-500">PPT 待核准</span>;
}

export default function SeriesListPage() {
  const [items, setItems] = useState<SeriesItem[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    fetch("/api/admin/lecture-argument/series", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`讀取失敗（${r.status}）`))))
      .then((data) => setItems(data.series))
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  return (
    <main className="mx-auto max-w-3xl px-4 py-6">
      <h1 className="text-2xl font-bold text-slate-900">系列的論證（按邏輯單元）</h1>
      <p className="mt-2 text-sm leading-6 text-slate-600">
        以整套系列為單位切分無重疊的邏輯單元（跨講不斷裂）。點進系列後，可逐個單元讀論證、聽原音並做人工驗收。
      </p>
      {error && <p className="mt-6 text-rose-700">{error}</p>}
      {!items && !error && <p className="mt-6 text-slate-400">載入中…</p>}
      {items && items.length === 0 && <p className="mt-6 text-slate-500">目前尚無已切分的系列。</p>}
      <ul className="mt-6 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white">
        {items?.map((s) => (
          <li key={s.id}>
            <Link prefetch={false} href={`/admin/wang/series/${encodeURIComponent(s.id)}`} className="block px-4 py-4 hover:bg-slate-50">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-900">{s.title}</span>
                <div className="flex flex-wrap items-center gap-2">
                  {slidesBadge(s.slides_pipeline)}
                  <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700">
                    {(s.loaded_count ?? 0) > 0
                      ? `${s.loaded_count} / ${s.unit_count} 單元已入庫`
                      : `${s.ready_count} / ${s.unit_count} 單元已生成`}
                  </span>
                </div>
              </div>
              <p className="mt-1 text-xs text-slate-500">
                共 {s.lecture_count} 講 · {s.unit_count} 個邏輯單元 · 已入庫 {s.loaded_count ?? 0} 個
                {s.approved_count > 0 ? ` · 已人工通過 ${s.approved_count} 個` : ""}
              </p>
            </Link>
          </li>
        ))}
      </ul>
    </main>
  );
}
