"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";

export type ReadingDeckColumn = {
  heading: string;
  bullets: string[];
  highlight: boolean;
  footnote: string;
};

export type ReadingDeckCard = {
  heading: string;
  body: string;
};

export type ReadingDeckStage = {
  label: string;
  lines: string[];
  accent: boolean;
};

export type ReadingDeckExcerpt = {
  section_category: string;
  heading_path: string[];
  block_kind: string;
  text: string;
};

export type ReadingDeckSlide = {
  index: number;
  section_index: number;
  section_title: string;
  section_slide_index: number;
  section_slide_count: number;
  title: string;
  banner: string;
  layout:
    | "comparison_table"
    | "table_callout"
    | "two_column"
    | "three_cards"
    | "four_stage_flow"
    | "word_study_split"
    | string;
  table_headers: string[];
  table_rows: string[][];
  columns: ReadingDeckColumn[];
  cards: ReadingDeckCard[];
  stages: ReadingDeckStage[];
  callout: string;
  reading_notes: string[];
  excerpts: ReadingDeckExcerpt[];
};

export type ReadingDeckSection = {
  title: string;
  first_slide_index: number;
  slide_count: number;
  slides: { index: number; title: string }[];
};

export type ReadingDeckPayload = {
  series: string;
  deck_title: string;
  subtitle: string;
  passage: string;
  source_url: string;
  sections: ReadingDeckSection[];
  slides: ReadingDeckSlide[];
};

type Props = {
  deck: ReadingDeckPayload;
  initialSlide: number;
  backHref: string;
  backLabel: string;
};

/** Render simple inline markdown (**bold**, *italic*, `code`) safely as React nodes. */
function InlineText({ text, dark = false }: { text?: string | null; dark?: boolean }) {
  const safeText = typeof text === "string" ? text : "";
  const tokens = useMemo(() => {
    const parts: { kind: "text" | "bold" | "italic" | "code"; value: string }[] = [];
    const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
    let last = 0;
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(safeText)) !== null) {
      if (match.index > last) {
        parts.push({ kind: "text", value: safeText.slice(last, match.index) });
      }
      const raw = match[0];
      if (raw.startsWith("**") && raw.endsWith("**")) {
        parts.push({ kind: "bold", value: raw.slice(2, -2) });
      } else if (raw.startsWith("`") && raw.endsWith("`")) {
        parts.push({ kind: "code", value: raw.slice(1, -1) });
      } else {
        parts.push({ kind: "italic", value: raw.slice(1, -1) });
      }
      last = pattern.lastIndex;
    }
    if (last < safeText.length) {
      parts.push({ kind: "text", value: safeText.slice(last) });
    }
    return parts;
  }, [safeText]);

  return (
    <>
      {tokens.map((tok, i) => {
        if (tok.kind === "bold") {
          return (
            <strong key={i} className={dark ? "font-semibold text-amber-200" : "font-semibold text-stone-900"}>
              {tok.value}
            </strong>
          );
        }
        if (tok.kind === "code") {
          return (
            <code
              key={i}
              className={
                dark
                  ? "rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[0.9em] text-amber-300"
                  : "rounded bg-stone-100 px-1.5 py-0.5 font-mono text-[0.9em] text-stone-800"
              }
            >
              {tok.value}
            </code>
          );
        }
        if (tok.kind === "italic") {
          return (
            <em key={i} className="italic">
              {tok.value}
            </em>
          );
        }
        return <Fragment key={i}>{tok.value}</Fragment>;
      })}
    </>
  );
}

function SlideBody({ slide }: { slide: ReadingDeckSlide }) {
  const { layout, table_headers, table_rows, columns, cards, stages } = slide;

  if ((layout === "comparison_table" || layout === "table_callout") && table_headers.length > 0) {
    return (
      <div className="overflow-x-auto rounded-xl border border-slate-700/80 bg-slate-900/70">
        <table className="w-full min-w-[440px] border-collapse text-left text-sm sm:min-w-0 sm:text-[15px]">
          <thead>
            <tr className="border-b border-slate-700 bg-slate-800/80">
              {table_headers.map((header, i) => (
                <th
                  key={i}
                  className={`px-3 py-2.5 font-semibold text-amber-300 sm:px-4 sm:py-3 ${
                    i === 0 ? "whitespace-nowrap" : ""
                  }`}
                >
                  <InlineText text={header} dark />
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800">
            {table_rows.map((row, rIdx) => (
              <tr key={rIdx} className="hover:bg-slate-800/40">
                {row.map((cell, cIdx) => (
                  <td
                    key={cIdx}
                    className={`px-3 py-2.5 align-top leading-relaxed sm:px-4 sm:py-3 ${
                      cIdx === 0 ? "whitespace-nowrap font-medium text-white" : "text-slate-200"
                    }`}
                  >
                    <InlineText text={cell} dark />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (layout === "three_cards" && cards.length > 0) {
    const gridCols = cards.length === 2 ? "sm:grid-cols-2" : "sm:grid-cols-3";
    return (
      <div className={`grid gap-4 ${gridCols}`}>
        {cards.map((card, i) => (
          <div
            key={i}
            className="flex flex-col rounded-xl border border-slate-700/80 bg-slate-900/85 p-4 sm:p-5"
          >
            <div className="mb-2 flex items-center gap-2">
              <span className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-amber-400/20 font-mono text-xs font-bold text-amber-300">
                {i + 1}
              </span>
              <h3 className="font-serif text-base font-bold text-amber-200 sm:text-lg">
                <InlineText text={card.heading} dark />
              </h3>
            </div>
            <p className="text-sm leading-relaxed text-slate-200 sm:text-[15px]">
              <InlineText text={card.body} dark />
            </p>
          </div>
        ))}
      </div>
    );
  }

  if (layout === "four_stage_flow" && stages.length > 0) {
    const gridCols = stages.length <= 3 ? "sm:grid-cols-3" : "sm:grid-cols-2 lg:grid-cols-4";
    return (
      <div className={`grid gap-3.5 ${gridCols}`}>
        {stages.map((stage, i) => (
          <div
            key={i}
            className={`relative flex flex-col rounded-xl border p-4 ${
              stage.accent
                ? "border-amber-400/70 bg-amber-950/35"
                : "border-slate-700/80 bg-slate-900/85"
            }`}
          >
            <span className="mb-2 inline-block w-fit rounded-full bg-amber-500/20 px-2.5 py-0.5 text-xs font-semibold text-amber-300">
              {stage.label || `階段 ${i + 1}`}
            </span>
            <div className="space-y-2 text-sm leading-relaxed text-slate-200">
              {(stage.lines ?? []).map((line, lIdx) => (
                <p key={lIdx}>
                  <InlineText text={line} dark />
                </p>
              ))}
            </div>
          </div>
        ))}
      </div>
    );
  }

  if ((layout === "two_column" || layout === "word_study_split") && columns.length > 0) {
    return (
      <div className="grid gap-4 sm:grid-cols-2">
        {columns.map((col, i) => (
          <div
            key={i}
            className={`flex flex-col rounded-xl border p-4 sm:p-5 ${
              col.highlight
                ? "border-amber-400/60 bg-amber-950/35"
                : "border-slate-700/80 bg-slate-900/85"
            }`}
          >
            <h3
              className={`mb-3 font-serif text-base font-bold sm:text-lg ${
                col.highlight ? "text-amber-300" : "text-white"
              }`}
            >
              <InlineText text={col.heading} dark />
            </h3>
            <ul className="space-y-2.5 text-sm leading-relaxed text-slate-200 sm:text-[15px]">
              {col.bullets.map((bullet, bIdx) => (
                <li key={bIdx} className="flex gap-2.5">
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" />
                  <span>
                    <InlineText text={bullet} dark />
                  </span>
                </li>
              ))}
            </ul>
            {col.footnote && (
              <p className="mt-3 border-t border-slate-700/70 pt-2.5 text-xs leading-relaxed text-slate-400">
                <InlineText text={col.footnote} dark />
              </p>
            )}
          </div>
        ))}
      </div>
    );
  }

  // Fallback if a slide only has callout/notes
  return null;
}

function getExcerptSubHeading(excerpt: ReadingDeckExcerpt): string {
  return excerpt.heading_path.length > 1
    ? excerpt.heading_path.slice(1).join(" · ")
    : excerpt.section_category;
}

function VerbatimExcerpt({
  excerpt,
  showHeading = true,
}: {
  excerpt: ReadingDeckExcerpt;
  showHeading?: boolean;
}) {
  const lines = excerpt.text.split("\n");
  const subHeading = showHeading ? getExcerptSubHeading(excerpt) : "";

  if (excerpt.block_kind === "table") {
    const tableLines = lines.map((l) => l.trim()).filter((l) => l.startsWith("|"));
    const parsedRows = tableLines
      .filter((l) => !/^\|[\s:|-]+\|$/.test(l))
      .map((l) =>
        l
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((cell) => cell.trim())
      );
    if (parsedRows.length >= 2) {
      const [headers, ...rows] = parsedRows;
      return (
        <div className="space-y-2">
          {subHeading && <div className="text-xs font-semibold text-amber-800">{subHeading}</div>}
          <div className="overflow-x-auto rounded-lg border border-stone-200">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-stone-200 bg-stone-50">
                  {headers.map((h, i) => (
                    <th key={i} className="px-3 py-2 font-semibold text-stone-800">
                      <InlineText text={h} />
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {rows.map((r, rIdx) => (
                  <tr key={rIdx}>
                    {r.map((cell, cIdx) => (
                      <td key={cIdx} className="px-3 py-2 align-top text-stone-700">
                        <InlineText text={cell} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      );
    }
  }

  if (excerpt.block_kind === "scripture_quote") {
    return (
      <blockquote className="rounded-r-lg border-l-4 border-amber-500/70 bg-amber-50/50 px-4 py-3 text-[15px] leading-relaxed text-stone-800">
        {subHeading && <div className="mb-1 text-xs font-semibold text-amber-800">{subHeading}</div>}
        <p className="whitespace-pre-line font-serif">
          <InlineText text={excerpt.text.replace(/^>\s?/gm, "")} />
        </p>
      </blockquote>
    );
  }

  return (
    <div className="space-y-1">
      {subHeading && <div className="text-xs font-semibold text-amber-800">{subHeading}</div>}
      <div className="whitespace-pre-line text-[15px] leading-[1.85] text-stone-800">
        <InlineText text={excerpt.text} />
      </div>
    </div>
  );
}

export default function ReadingDeckViewer({ deck, initialSlide, backHref, backLabel }: Props) {
  const total = deck.slides.length;
  const clamp = useCallback((idx: number) => Math.max(0, Math.min(total - 1, idx)), [total]);
  const [currentIdx, setCurrentIdx] = useState(() => clamp(initialSlide));
  const [overviewMode, setOverviewMode] = useState(false);

  const goTo = useCallback(
    (idx: number) => {
      const next = clamp(idx);
      setCurrentIdx(next);
      setOverviewMode(false);
      if (typeof window !== "undefined") {
        const url = new URL(window.location.href);
        url.searchParams.set("slide", String(next + 1));
        window.history.replaceState({}, "", url.toString());
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    },
    [clamp]
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (overviewMode) return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) return;
      if (e.key === "ArrowRight") {
        e.preventDefault();
        goTo(currentIdx + 1);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        goTo(currentIdx - 1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [currentIdx, goTo, overviewMode]);

  const currentSlide = deck.slides[currentIdx];
  const nextSlide = currentIdx < total - 1 ? deck.slides[currentIdx + 1] : null;

  const renderSlideCard = (slide: ReadingDeckSlide, isSingleView: boolean) => {
    const nextInView = slide.index < total - 1 ? deck.slides[slide.index + 1] : null;
    return (
      <article key={slide.index} id={`slide-${slide.index + 1}`} className="scroll-mt-20 space-y-4">
        {/* Dark PPT Stage (aligned with ChapterSlide.tsx) */}
        <section className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 text-slate-100 shadow-lg">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 px-6 py-3.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-amber-300">{slide.section_title}</span>
              {slide.section_slide_count > 1 && (
                <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                  本段第 {slide.section_slide_index} / {slide.section_slide_count} 頁
                </span>
              )}
            </div>
            <span className="font-mono text-slate-400">
              第 {slide.index + 1} / {total} 頁
            </span>
          </div>

          <div className="space-y-5 px-6 py-6 sm:px-8 sm:py-7">
            <h2 className="font-serif text-2xl font-bold leading-snug text-white sm:text-[28px]">
              {slide.title}
            </h2>

            {slide.banner && (
              <div className="rounded-lg border border-amber-500/30 bg-amber-950/50 px-4 py-2.5 text-sm leading-relaxed text-amber-200">
                <InlineText text={slide.banner} dark />
              </div>
            )}

            <SlideBody slide={slide} />

            {slide.callout && (
              <div className="rounded-r-xl border-l-4 border-amber-400 bg-slate-900/90 px-4 py-3 text-sm leading-relaxed text-slate-100 sm:text-[15px]">
                <span className="mr-2 font-semibold text-amber-300">核心結論</span>
                <InlineText text={slide.callout} dark />
              </div>
            )}
          </div>

          <div className="flex items-center justify-between border-t border-slate-800/80 px-6 py-2.5 text-xs text-slate-400">
            <span>{slide.section_title}</span>
            <span>要點為編輯整理，非原話</span>
          </div>
        </section>

        {/* Prominent Stage Pager Bar directly beneath the PPT */}
        {isSingleView && (
          <nav
            aria-label="投影片換頁"
            className="grid grid-cols-2 items-center gap-3 rounded-xl border border-stone-200 bg-white px-4 py-3 shadow-xs sm:flex sm:items-center sm:justify-between"
          >
            <button
              type="button"
              onClick={() => goTo(slide.index - 1)}
              disabled={slide.index === 0}
              className="order-1 justify-self-start inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-800 transition hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              ← 上一頁
            </button>

            <button
              type="button"
              onClick={() => goTo(slide.index + 1)}
              disabled={slide.index === total - 1}
              className="order-2 justify-self-end sm:order-3 inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-amber-500 px-5 py-2 text-sm font-bold text-slate-950 shadow-xs transition hover:bg-amber-400 disabled:cursor-not-allowed disabled:bg-stone-200 disabled:text-stone-400"
            >
              下一頁 →
            </button>

            <div className="order-3 col-span-2 flex flex-col items-center gap-1.5 text-center sm:order-2 sm:col-span-1">
              <div className="flex flex-wrap items-center justify-center gap-1.5">
                {deck.slides.map((s) => {
                  const active = s.index === slide.index;
                  return (
                    <button
                      key={s.index}
                      type="button"
                      onClick={() => goTo(s.index)}
                      aria-label={`跳至第 ${s.index + 1} 頁：${s.title}`}
                      aria-current={active ? "page" : undefined}
                      className={`h-2.5 rounded-full transition-all ${
                        active
                          ? "w-7 bg-amber-600"
                          : "w-2.5 bg-stone-300 hover:bg-amber-400"
                      }`}
                    />
                  );
                })}
              </div>
              <p className="text-xs text-stone-500">
                第 {slide.index + 1} / {total} 頁
                {nextInView ? ` · 下一頁：${nextInView.title}` : " · 已到最後一頁"}
              </p>
            </div>
          </nav>
        )}

        {/* Directly Expanded 釋經筆記 Verbatim Panel */}
        <section className="overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 px-6 py-3.5">
            <h3 className="font-serif text-base font-bold text-stone-900">釋經筆記</h3>
            {deck.source_url && (
              <a
                href={deck.source_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs font-medium text-amber-800 hover:text-amber-950 hover:underline"
              >
                閱讀完整原文 ↗
              </a>
            )}
          </div>

          {slide.reading_notes.length > 0 && (
            <div className="border-b border-stone-100 bg-amber-50/60 px-6 py-4">
              <div className="mb-1.5 inline-block rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-900">
                精讀導言
              </div>
              <div className="space-y-2 text-sm leading-relaxed text-stone-700">
                {slide.reading_notes.map((note, nIdx) => (
                  <p key={nIdx}>
                    <InlineText text={note} />
                  </p>
                ))}
              </div>
            </div>
          )}

          <div className="space-y-4 px-6 py-5">
            {slide.excerpts.length > 0 ? (
              slide.excerpts.map((ex, eIdx) => {
                const heading = getExcerptSubHeading(ex);
                const prevHeading =
                  eIdx > 0 ? getExcerptSubHeading(slide.excerpts[eIdx - 1]) : "";
                return (
                  <VerbatimExcerpt
                    key={eIdx}
                    excerpt={ex}
                    showHeading={Boolean(heading) && heading !== prevHeading}
                  />
                );
              })
            ) : (
              <p className="text-sm text-stone-500">本頁對應之釋經筆記請見上方精讀導言或完整原文。</p>
            )}
          </div>
        </section>
      </article>
    );
  };

  return (
    <div className="min-h-screen bg-stone-100 text-stone-900">
      {/* Header (sticky on desktop only so mobile gets full reading viewport) */}
      <header className="border-b border-stone-200 bg-white lg:sticky lg:top-0 lg:z-30">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex flex-wrap items-center gap-3">
            <Link
              href={backHref}
              className="inline-flex min-h-9 items-center text-sm font-medium text-amber-800 hover:text-amber-950"
            >
              ← {backLabel}
            </Link>
            <span className="text-stone-300" aria-hidden="true">
              |
            </span>
            <h1 className="font-serif text-lg font-bold text-stone-900 sm:text-xl">
              {deck.deck_title}
            </h1>
            <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-900">
              釋經筆記 · 圖文精讀
            </span>
            {deck.passage && <span className="text-xs text-stone-500">{deck.passage}</span>}
          </div>

          <div className="flex items-center gap-2">
            <a
              href={`/api/public/repository/reading-decks/${encodeURIComponent(deck.series)}/pptx`}
              download
              className="rounded-full border border-amber-300 bg-amber-50 px-3.5 py-1.5 text-xs font-semibold text-amber-900 hover:bg-amber-100"
            >
              下載 PPT
            </a>
            <button
              type="button"
              onClick={() => setOverviewMode((v) => !v)}
              className="rounded-full border border-stone-300 bg-white px-3.5 py-1.5 text-xs font-semibold text-stone-800 hover:bg-stone-50"
            >
              {overviewMode ? "回到單頁精讀" : "全章展開閱讀"}
            </button>
          </div>
        </div>
      </header>

      {/* Main 2-Column Layout: Left Stone-50 Sidebar + Right PPT & Verbatim Notes */}
      <div className="mx-auto grid max-w-7xl grid-cols-1 lg:grid-cols-[19rem_minmax(0,1fr)]">
        {/* Left Section Sidebar (desktop only; hidden on mobile so PPT appears immediately) */}
        <aside className="hidden border-r border-stone-200 bg-stone-50 p-4 lg:sticky lg:top-[57px] lg:block lg:h-[calc(100vh-57px)] lg:overflow-y-auto">
          <div className="mb-3 px-2">
            <span className="text-xs font-semibold tracking-wider text-stone-500">段落目錄</span>
          </div>
          <nav aria-label="段落目錄" className="space-y-1">
            {deck.sections.map((sec, sIdx) => {
              const isActiveSec = !overviewMode && currentSlide.section_index === sIdx;
              return (
                <div key={sIdx}>
                  <button
                    type="button"
                    onClick={() => {
                      if (overviewMode) {
                        document
                          .getElementById(`slide-${sec.first_slide_index + 1}`)
                          ?.scrollIntoView({ behavior: "smooth", block: "start" });
                      } else {
                        goTo(sec.first_slide_index);
                      }
                    }}
                    className={`flex w-full items-start rounded-lg px-3 py-2.5 text-left text-sm transition ${
                      isActiveSec
                        ? "bg-amber-100/80 font-semibold text-amber-950"
                        : "text-stone-700 hover:bg-stone-200/60"
                    }`}
                  >
                    <span className="leading-snug">{sec.title}</span>
                  </button>

                  {/* Auto-expanded sub-slide list when active section has multiple slides */}
                  {isActiveSec && sec.slides.length > 1 && (
                    <div className="mt-1 ml-3 space-y-0.5 border-l-2 border-amber-300 pl-2.5">
                      {sec.slides.map((sub) => {
                        const subActive = sub.index === currentIdx;
                        return (
                          <button
                            key={sub.index}
                            type="button"
                            onClick={() => goTo(sub.index)}
                            className={`block w-full rounded-md px-2.5 py-1.5 text-left text-xs leading-snug transition ${
                              subActive
                                ? "bg-white font-semibold text-amber-900 shadow-2xs"
                                : "text-stone-600 hover:bg-stone-200/60 hover:text-stone-900"
                            }`}
                          >
                            {sub.title}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </nav>
        </aside>

        {/* Main Reading Stage */}
        <main className="p-4 sm:p-6 lg:p-8">
          <div className="mx-auto max-w-4xl">
            {overviewMode ? (
              <div className="space-y-10">
                {deck.slides.map((slide) => renderSlideCard(slide, false))}
              </div>
            ) : (
              renderSlideCard(currentSlide, true)
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
