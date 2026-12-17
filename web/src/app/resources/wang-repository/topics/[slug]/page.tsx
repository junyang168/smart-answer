"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

type JumpTarget = {
  ref: string;
  unit_id: string;
  recording: string | null;
  at: number | null;
  quote: string;
};

type SupportItem = {
  claim_id: string;
  unit_id: string;
  unit_title: string;
  passage: string;
  statement: string;
  relation: string;
  reason: string;
  attribution: string;
  attribution_label: string;
  jump: JumpTarget | null;
};

type SeriesClaimItem = {
  id: string;
  kind: string;
  statement: string;
  existing_claim: string;
  jump: JumpTarget | null;
  supports: SupportItem[];
};

type MemberUnit = {
  unit_id: string;
  title: string;
  passage: string;
  part: string;
  verdict: string;
  jump: JumpTarget | null;
};

type ThemeView = {
  id: string;
  question: {
    statement: string;
    source: string;
    source_label: string;
    ref: string;
    jump: JumpTarget | null;
  };
  answers: SeriesClaimItem[];
  refutations: SeriesClaimItem[];
  member_units: MemberUnit[];
};

type UnitSummary = {
  unit_id: string;
  title: string;
  passage: string;
  source: string;
  version: string;
  theme_ids: string[];
};

type TopicDetail = {
  slug: string;
  series_id: string;
  title: string;
  group_id: string;
  group_label: string;
  unit_count: number;
  theme_count: number;
  themes: ThemeView[];
  units_without_theme: UnitSummary[];
  units: UnitSummary[];
};

function listenHref(slug: string, unitId: string, jump?: JumpTarget | null, label?: string): string {
  const base = `/resources/wang-repository/topics/${encodeURIComponent(slug)}/listen/${encodeURIComponent(unitId)}`;
  if (!jump || !jump.recording || jump.at === null) {
    return base;
  }
  const params = new URLSearchParams();
  params.set("recording", jump.recording);
  params.set("at", String(jump.at));
  if (label) params.set("point", label.slice(0, 60));
  return `${base}?${params.toString()}`;
}

function sourceBadgeStyle(source: string): string {
  if (source === "unit_question") return "bg-amber-100 text-amber-950 border-amber-200";
  if (source === "his_words") return "bg-stone-200/80 text-stone-800 border-stone-300";
  return "bg-slate-100 text-slate-700 border-slate-200";
}

function formatClock(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return "";
  const total = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export default function TopicDetailPage() {
  const routeParams = useParams();
  const slug = String(routeParams?.slug ?? "");
  const [data, setData] = useState<TopicDetail | null>(null);
  const [error, setError] = useState("");
  const [viewMode, setViewMode] = useState<"themes" | "units">("themes");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!slug) return;
    fetch(`/api/public/topics/${encodeURIComponent(slug)}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : Promise.reject(res.status)))
      .then((payload: TopicDetail) => {
        setData(payload);
        if (payload.themes.length > 0) {
          setExpanded({ [payload.themes[0].id]: true });
        }
      })
      .catch(() => setError("讀取專題導覽失敗，請確認連結是否正確。"));
  }, [slug]);

  const toggleTheme = (id: string) => {
    setExpanded((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const expandAll = (open: boolean) => {
    if (!data) return;
    const next: Record<string, boolean> = {};
    for (const t of data.themes) next[t.id] = open;
    setExpanded(next);
  };

  if (error) {
    return (
      <main className="min-h-screen bg-stone-50 px-5 py-16">
        <div className="mx-auto max-w-4xl space-y-4">
          <p className="text-rose-800">{error}</p>
          <Link href="/resources/wang-repository/topics" className="text-sm text-amber-900 underline">
            回到專題講論導覽
          </Link>
        </div>
      </main>
    );
  }

  if (!data) {
    return (
      <main className="min-h-screen bg-stone-50 px-5 py-16">
        <p className="mx-auto max-w-4xl text-stone-600" role="status">
          正在讀取專題導覽…
        </p>
      </main>
    );
  }

  const allExpanded = data.themes.length > 0 && data.themes.every((t) => expanded[t.id]);

  return (
    <main className="min-h-screen bg-stone-50 pb-20">
      <div className="mx-auto flex max-w-5xl flex-col gap-7 px-5 py-8 sm:px-8 sm:py-12">
        {/* Header & Breadcrumb */}
        <header className="space-y-4 border-b border-stone-200 pb-6">
          <nav aria-label="麵包屑" className="flex flex-wrap items-center gap-2 text-sm text-stone-500">
            <Link href="/resources/wang-repository" className="hover:text-amber-900 hover:underline">
              文庫
            </Link>
            <span aria-hidden="true">/</span>
            <Link href="/resources/wang-repository/topics" className="hover:text-amber-900 hover:underline">
              專題講論導覽
            </Link>
            <span aria-hidden="true">/</span>
            <span className="text-stone-800">{data.title}</span>
          </nav>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded-full bg-amber-100/80 px-2.5 py-0.5 font-medium text-amber-950">
                  {data.group_label}
                </span>
                <span className="text-stone-500">
                  {data.theme_count} 個核心問題 · {data.unit_count} 個講論單元（皆含同步 PPT 原聲）
                </span>
              </div>
              <h1 className="font-serif text-3xl font-bold leading-tight text-stone-950 sm:text-4xl">
                {data.title}
              </h1>
            </div>

            {/* View Toggle */}
            <div
              role="tablist"
              aria-label="瀏覽方式"
              className="inline-flex self-start rounded-xl border border-stone-200 bg-white p-1 text-sm shadow-xs"
            >
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === "themes"}
                onClick={() => setViewMode("themes")}
                className={`rounded-lg px-3.5 py-1.5 font-medium transition ${
                  viewMode === "themes"
                    ? "bg-stone-900 text-white"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                按核心問題導覽
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === "units"}
                onClick={() => setViewMode("units")}
                className={`rounded-lg px-3.5 py-1.5 font-medium transition ${
                  viewMode === "units"
                    ? "bg-stone-900 text-white"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                按講次順序（{data.unit_count}）
              </button>
            </div>
          </div>

          {viewMode === "themes" && data.themes.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs text-stone-500">
              <p>
                第一層預設列出教授回答的核心問題與總答；點擊任一問題原地展開辨析與論證支撐，點「直達該段」即定位同步 PPT 與原聲。
              </p>
              <button
                type="button"
                onClick={() => expandAll(!allExpanded)}
                className="shrink-0 font-medium text-amber-900 hover:underline"
              >
                {allExpanded ? "全部收合" : "全部展開"}
              </button>
            </div>
          )}
        </header>

        {/* View 1: 3-Level Progressive Disclosure by Core Questions */}
        {viewMode === "themes" && (
          <div className="space-y-5">
            {data.themes.map((theme, index) => {
              const isOpen = Boolean(expanded[theme.id]);
              const supportCount =
                theme.answers.reduce((sum, a) => sum + a.supports.length, 0) +
                theme.refutations.reduce((sum, r) => sum + r.supports.length, 0);

              return (
                <article
                  key={theme.id}
                  id={`theme-${theme.id}`}
                  className="overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-xs"
                >
                  {/* LEVEL 1: Always Visible Question + Core Answer(s) */}
                  <div className="p-5 sm:p-6">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="font-mono font-semibold text-amber-900">
                        問題 {String(index + 1).padStart(2, "0")}
                      </span>
                      <span
                        className={`rounded-full border px-2 py-0.5 font-medium ${sourceBadgeStyle(
                          theme.question.source,
                        )}`}
                      >
                        {theme.question.source_label}
                      </span>
                      <span className="text-stone-400">·</span>
                      <span className="text-stone-500">涵蓋 {theme.member_units.length} 個講論單元</span>
                    </div>

                    <h2 className="mt-2 font-serif text-xl font-bold leading-snug text-stone-950 sm:text-2xl">
                      {theme.question.statement}
                    </h2>

                    {/* Core Answers (Level 1) */}
                    {theme.answers.length > 0 && (
                      <div className="mt-4 space-y-2.5">
                        {theme.answers.map((ans) => (
                          <div
                            key={ans.id}
                            className="rounded-xl border border-amber-200/80 bg-amber-50/50 px-4 py-3"
                          >
                            <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                              <div className="space-y-1">
                                <span className="text-xs font-semibold tracking-wide text-amber-900">
                                  教授總答
                                </span>
                                <p className="text-base leading-relaxed text-stone-900">{ans.statement}</p>
                              </div>
                              {ans.jump && (
                                <Link
                                  href={listenHref(data.slug, ans.jump.unit_id, ans.jump, ans.statement)}
                                  className="inline-flex shrink-0 items-center gap-1.5 self-start rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-amber-950 hover:bg-amber-100/70"
                                >
                                  <span aria-hidden="true">▶</span>
                                  直達原聲 · {ans.jump.unit_id}
                                  {ans.jump.at !== null && (
                                    <span className="font-mono text-amber-800/80">
                                      {formatClock(ans.jump.at)}
                                    </span>
                                  )}
                                </Link>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {/* Level 2 Expand Trigger */}
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 pt-1">
                      <button
                        type="button"
                        onClick={() => toggleTheme(theme.id)}
                        aria-expanded={isOpen}
                        className="inline-flex items-center gap-2 rounded-lg border border-stone-200 bg-stone-50 px-3.5 py-2 text-sm font-medium text-stone-800 transition hover:border-amber-700 hover:bg-amber-50/50 hover:text-amber-950"
                      >
                        <span>
                          {isOpen ? "收合論證脈絡" : "展開論證脈絡"}
                          {theme.refutations.length > 0 || supportCount > 0
                            ? `（${theme.refutations.length > 0 ? `${theme.refutations.length} 項關鍵辨析` : ""}${
                                theme.refutations.length > 0 && supportCount > 0 ? "・" : ""
                              }${supportCount > 0 ? `${supportCount} 條支撐論據` : ""}）`
                            : ""}
                        </span>
                        <span aria-hidden="true" className="text-xs">
                          {isOpen ? "▲" : "▼"}
                        </span>
                      </button>

                      {!isOpen && theme.member_units.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {theme.member_units.slice(0, 5).map((m) => (
                            <Link
                              key={m.unit_id}
                              href={listenHref(data.slug, m.unit_id, m.jump, m.title)}
                              className="rounded-md bg-stone-100 px-2 py-1 text-xs text-stone-700 hover:bg-amber-100 hover:text-amber-950"
                            >
                              {m.unit_id}
                            </Link>
                          ))}
                          {theme.member_units.length > 5 && (
                            <span className="px-1 py-1 text-xs text-stone-400">
                              +{theme.member_units.length - 5}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* LEVEL 2: In-page Argument Skeleton (Distinctions / Refutations + Supporting Units) */}
                  {isOpen && (
                    <div className="space-y-6 border-t border-stone-200 bg-stone-50/70 px-5 py-5 sm:px-6">
                      {/* Refutations / Key Distinctions */}
                      {theme.refutations.length > 0 && (
                        <section className="space-y-3">
                          <h3 className="text-xs font-semibold uppercase tracking-wider text-stone-500">
                            教授澄清與反駁的關鍵界限
                          </h3>
                          <div className="space-y-3">
                            {theme.refutations.map((refut, rIdx) => (
                              <div
                                key={refut.id}
                                className="rounded-xl border border-stone-200 bg-white p-4"
                              >
                                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                                  <div className="space-y-2">
                                    <div className="flex items-center gap-2 text-xs text-amber-900">
                                      <span className="font-semibold">辨析 {rIdx + 1}</span>
                                      {refut.jump && (
                                        <span className="rounded bg-stone-100 px-1.5 py-0.5 text-stone-600">
                                          出自 {refut.jump.unit_id}
                                        </span>
                                      )}
                                    </div>
                                    <p className="text-sm leading-relaxed text-stone-900 sm:text-base">
                                      {refut.statement}
                                    </p>
                                    {refut.jump?.quote && (
                                      <blockquote className="border-l-2 border-amber-300 pl-3 text-xs leading-relaxed text-stone-600">
                                        教授原話：「{refut.jump.quote}」
                                      </blockquote>
                                    )}
                                  </div>

                                  {refut.jump && (
                                    <div className="flex shrink-0 flex-wrap gap-2 sm:flex-col sm:items-end">
                                      <Link
                                        href={listenHref(
                                          data.slug,
                                          refut.jump.unit_id,
                                          refut.jump,
                                          refut.statement,
                                        )}
                                        className="inline-flex items-center gap-1.5 rounded-lg bg-stone-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-900"
                                      >
                                        <span aria-hidden="true">▶</span>
                                        直達該段
                                        {refut.jump.at !== null && (
                                          <span className="font-mono text-stone-300">
                                            {formatClock(refut.jump.at)}
                                          </span>
                                        )}
                                      </Link>
                                      <Link
                                        href={listenHref(data.slug, refut.jump.unit_id)}
                                        className="text-xs text-stone-500 hover:text-amber-900 hover:underline"
                                      >
                                        從頭聽 {refut.jump.unit_id}
                                      </Link>
                                    </div>
                                  )}
                                </div>

                                {refut.supports.length > 0 && (
                                  <ul className="mt-3 space-y-2 border-t border-stone-100 pt-3">
                                    {refut.supports.map((sup) => (
                                      <li
                                        key={`${sup.claim_id}-${sup.unit_id}`}
                                        className="flex flex-col gap-1.5 rounded-lg bg-stone-50 px-3 py-2 text-xs sm:flex-row sm:items-center sm:justify-between"
                                      >
                                        <div className="space-y-0.5">
                                          <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="font-semibold text-stone-800">
                                              {sup.unit_id} {sup.unit_title}
                                            </span>
                                            <span className="rounded bg-white px-1.5 py-0.5 text-[11px] text-stone-500 ring-1 ring-stone-200">
                                              {sup.attribution_label}
                                            </span>
                                          </div>
                                          <p className="text-stone-600">{sup.reason || sup.statement}</p>
                                        </div>
                                        <Link
                                          href={listenHref(data.slug, sup.unit_id, sup.jump, sup.unit_title)}
                                          className="shrink-0 font-medium text-amber-900 hover:underline"
                                        >
                                          ▶ 聽此處
                                        </Link>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            ))}
                          </div>
                        </section>
                      )}

                      {/* Direct Supporting Evidence for Answers */}
                      {theme.answers.some((a) => a.supports.length > 0) && (
                        <section className="space-y-3">
                          <h3 className="text-xs font-semibold uppercase tracking-wider text-stone-500">
                            支撐總答的各講論據
                          </h3>
                          <ul className="space-y-2">
                            {theme.answers.flatMap((a) => a.supports).map((sup) => (
                              <li
                                key={`${sup.claim_id}-${sup.unit_id}`}
                                className="flex flex-col gap-2 rounded-xl border border-stone-200 bg-white px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between"
                              >
                                <div className="space-y-1">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="font-semibold text-stone-900">
                                      {sup.unit_id} · {sup.unit_title}
                                    </span>
                                    <span className="rounded-full bg-stone-100 px-2 py-0.5 text-xs text-stone-600">
                                      {sup.attribution_label}
                                    </span>
                                  </div>
                                  <p className="text-xs leading-relaxed text-stone-600">
                                    {sup.reason || sup.statement}
                                  </p>
                                  {sup.passage && (
                                    <p className="text-xs text-stone-400">經文：{sup.passage}</p>
                                  )}
                                </div>
                                <div className="flex shrink-0 items-center gap-3">
                                  <Link
                                    href={listenHref(data.slug, sup.unit_id, sup.jump, sup.unit_title)}
                                    className="inline-flex items-center gap-1 rounded-lg border border-stone-300 bg-stone-50 px-3 py-1.5 text-xs font-medium text-stone-900 hover:border-amber-700 hover:bg-amber-50"
                                  >
                                    <span aria-hidden="true">▶</span>
                                    直達該段
                                  </Link>
                                </div>
                              </li>
                            ))}
                          </ul>
                        </section>
                      )}

                      {/* Member Units Strip */}
                      {theme.member_units.length > 0 && (
                        <section className="space-y-2.5 border-t border-stone-200/80 pt-4">
                          <h3 className="text-xs font-semibold uppercase tracking-wider text-stone-500">
                            本問題涵蓋的講論單元（點任一單元開啟完整同步 PPT）
                          </h3>
                          <div className="grid gap-2 sm:grid-cols-2">
                            {theme.member_units.map((m) => (
                              <Link
                                key={m.unit_id}
                                href={listenHref(data.slug, m.unit_id)}
                                className="flex items-start justify-between gap-3 rounded-xl border border-stone-200 bg-white px-3.5 py-2.5 transition hover:border-amber-700"
                              >
                                <div className="min-w-0 space-y-0.5">
                                  <div className="text-sm font-medium text-stone-900">
                                    <span className="mr-1.5 font-mono text-xs text-amber-900">
                                      {m.unit_id}
                                    </span>
                                    {m.title}
                                  </div>
                                  {m.passage && (
                                    <p className="truncate text-xs text-stone-500">{m.passage}</p>
                                  )}
                                </div>
                                <span aria-hidden="true" className="shrink-0 pt-0.5 text-xs text-amber-900">
                                  ▶
                                </span>
                              </Link>
                            ))}
                          </div>
                        </section>
                      )}
                    </div>
                  )}
                </article>
              );
            })}

            {/* Units Without Theme Fallback */}
            {data.units_without_theme.length > 0 && (
              <section className="space-y-3 rounded-2xl border border-stone-200 bg-white p-5 sm:p-6">
                <div className="space-y-1">
                  <h2 className="font-serif text-lg font-bold text-stone-900">
                    本系列其他獨立講論
                  </h2>
                  <p className="text-xs text-stone-500">
                    以下單元為獨立話題或見證，不併入上方跨單元主線，完整保留在此供聆聽。
                  </p>
                </div>
                <div className="grid gap-2.5 sm:grid-cols-2">
                  {data.units_without_theme.map((u) => (
                    <Link
                      key={u.unit_id}
                      href={listenHref(data.slug, u.unit_id)}
                      className="flex items-center justify-between gap-3 rounded-xl border border-stone-200 bg-stone-50 px-3.5 py-3 hover:border-amber-700 hover:bg-white"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="text-sm font-medium text-stone-900">
                          <span className="mr-1.5 font-mono text-xs text-amber-900">{u.unit_id}</span>
                          {u.title}
                        </div>
                        {u.passage && <p className="truncate text-xs text-stone-500">{u.passage}</p>}
                      </div>
                      <span className="shrink-0 text-xs font-medium text-amber-900">▶ 聆聽</span>
                    </Link>
                  ))}
                </div>
              </section>
            )}
          </div>
        )}

        {/* View 2: Sequential Course Order */}
        {viewMode === "units" && (
          <section aria-label="按講次順序" className="space-y-2.5">
            {data.units.map((u) => (
              <div
                key={u.unit_id}
                className="flex flex-col gap-3 rounded-2xl border border-stone-200 bg-white px-5 py-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded bg-stone-100 px-2 py-0.5 font-mono text-xs font-semibold text-amber-900">
                      {u.unit_id}
                    </span>
                    <h2 className="font-serif text-lg font-bold text-stone-900">{u.title}</h2>
                  </div>
                  {u.passage && (
                    <p className="text-xs leading-relaxed text-stone-500">經文：{u.passage}</p>
                  )}
                </div>

                <Link
                  href={listenHref(data.slug, u.unit_id)}
                  className="inline-flex shrink-0 items-center gap-1.5 self-start rounded-xl bg-stone-900 px-4 py-2 text-xs font-medium text-white hover:bg-amber-900 sm:self-center"
                >
                  <span aria-hidden="true">▶</span>
                  同步 PPT 原聲
                </Link>
              </div>
            ))}
          </section>
        )}
      </div>
    </main>
  );
}
