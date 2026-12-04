"use client";

import { useEffect, useRef, useState } from "react";
import { load, plain } from "./ScriptureSlide";

/**
 * 按章页面的投影片：模型读保留的逐字稿写的要点，和教授此刻为止读到的经文。
 *
 * 负责人 2026-11-03：投影片要像查经 PPT，呈现他讲的内容，而不是 Claim 的论证结
 * 构；**他讲到、读到的经文必须显示在投影片上。** 要点是编辑整理，不冒充原话；
 * 经文是和合本全文，按出处去取，不经模型。
 */

// Let listeners read the next point before the professor starts expanding it.
const POINT_PREVIEW_SECONDS = 1;

export function shouldShowSlideItem(at: number, seconds: number, clipEnd: number) {
  // A chapter can jump over the next sentence even when it starts at the clip boundary.
  return at < clipEnd && at <= seconds + POINT_PREVIEW_SECONDS;
}

type InlineNote = {
  at: number;
  scripture: string;
  verse: number;
  span: string;
  original: string;
  reading: string;
  explanation: string;
};

function AnnotatedVerse({ text, notes }: { text: string; notes: InlineNote[] }) {
  const matched = notes.filter(({ span }) => span && text.indexOf(span) >= 0 && text.indexOf(span) === text.lastIndexOf(span));
  const spans = [...new Set(matched.map(({ span }) => span))]
    .map((span) => ({ span, start: text.indexOf(span) }))
    .sort((a, b) => a.start - b.start || b.span.length - a.span.length);
  let cursor = 0;
  const parts = spans.map(({ span, start }) => {
    if (start < cursor) return null;
    const before = text.slice(cursor, start);
    cursor = start + span.length;
    return <span key={span}>{before}<mark className="rounded bg-amber-300/25 text-amber-100">{span}</mark></span>;
  });
  return (
    <div>
      {parts}{text.slice(cursor)}
      {matched.filter(({ original, explanation }) => original || explanation).map((note, index) => (
        <div key={index} className="text-xs leading-4 text-amber-100/70">
          {[note.original, note.explanation].filter(Boolean).join(" · ")}
        </div>
      ))}
    </div>
  );
}

type SlideDiagram = {
  at: number;
  title: string;
  sha256: string;
  image_src: string;
  media_type?: "image/svg+xml" | "image/png";
  width?: number;
  height?: number;
  alt?: string;
  layout?: "covenants" | "overlap" | "literary_structure" | "overview";
  labels?: string[];
};

export type ChapterSlideData = {
  at: number;
  seconds: number;
  title: string;
  /** at 是他开始讲这条要点的时间。 */
  points: { at: number; text: string }[];
  /** 本堂地圖：預告，要點一起出現，不逐條亮。 */
  overview?: boolean;
  verses: string[];
  inline_notes?: InlineNote[];
  diagram?: SlideDiagram;
  scriptures: { at: number; scripture: string; label: string }[];
};

/** `mat-5-4-9` → 逐节的出处 `mat-5-4` … `mat-5-9`；读不出的整段当一节。 */
function eachVerse(slug: string): { number: string; slug: string }[] {
  const match = slug.match(/^([a-z0-9]+)-(\d+)-(\d+)(?:-(\d+))?$/);
  if (!match) return [{ number: "", slug }];
  const [, book, chapter, from, to] = match;
  const first = Number(from);
  const last = to ? Number(to) : first;
  if (last < first || last - first > 30) return [{ number: "", slug }];
  return Array.from({ length: last - first + 1 }, (_, index) => ({
    number: String(first + index),
    slug: `${book}-${chapter}-${first + index}`,
  }));
}

/** 只留汉字，好拿逐字稿的一句和经文比。 */
function hanzi(text: string): string {
  return (text.match(/[\u3400-\u9fff]/g) ?? []).join("");
}

/**
 * 他此刻念的是哪一节：逐字稿这一句的相邻两字，有一半以上出现在某节经文里，就是那一节。
 * 他在讲解、没在念经文时对不上，返回 -1。
 */
function verseBeingRead(sentence: string, texts: string[]): number {
  const said = hanzi(sentence);
  if (said.length < 6) return -1;
  const pairs = Array.from({ length: said.length - 1 }, (_, i) => said.slice(i, i + 2));
  let best = -1;
  let bestShare = 0.5;
  texts.forEach((text, index) => {
    const verse = hanzi(text);
    const share = pairs.filter((pair) => verse.includes(pair)).length / pairs.length;
    if (share > bestShare) {
      best = index;
      bestShare = share;
    }
  });
  return best;
}

/** 手动滑过投影片后，这么久之内不自动滚，免得和手指抢。与逐字稿一致。 */
const HANDS_OFF_MS = 6000;

/**
 * 把一个元素转到投影片框里看得见的地方。只滚投影片自己的框（`data-slide-scroll`），
 * 不动整页；不在聆听模式里（没有这个框）就什么都不做。
 */
const wanted = new WeakMap<HTMLElement, HTMLElement>();

function bringIntoView(element: HTMLElement | null, { yieldToReading = false } = {}) {
  const frame = element?.closest<HTMLElement>("[data-slide-scroll]");
  if (!element || !frame) return;
  // 他正在念的經節優先：念到太5:10 時新出的要點不把那一節捲走（負責人 2026-11-16）。
  if (yieldToReading && frame.dataset.reading) return;
  // 手指剛碰過：先記下這時該看的，等手放開後再轉過去——不然他這期間出的要點
  // 會一直留在框外（負責人 2026-11-16，iPhone 上 inclusio 那條被捲出視野）。
  wanted.set(frame, element);
  const wait = HANDS_OFF_MS - (Date.now() - Number(frame.dataset.handsOff ?? 0));
  if (wait > 0) {
    window.setTimeout(() => {
      if (wanted.get(frame) === element) bringIntoView(element, { yieldToReading });
    }, wait + 50);
    return;
  }
  if (!element.isConnected) return;
  const top = element.getBoundingClientRect().top - frame.getBoundingClientRect().top + frame.scrollTop;
  frame.scrollTo({ top: Math.max(0, top - frame.clientHeight / 4), behavior: "smooth" });
}

/** 一节一行、带节号——他一节一节读，听众要找得到他读到哪里。 */
function Verse({
  slug,
  label,
  latest,
  sentence,
  notes,
}: {
  slug: string;
  label: string;
  latest: boolean;
  notes: InlineNote[];
  /** 逐字稿此刻这一句；只给最新的一段，用来跟着他念到的那一节走。 */
  sentence?: string;
}) {
  const verses = eachVerse(slug);
  const [texts, setTexts] = useState<string[] | null>(null);
  useEffect(() => {
    let alive = true;
    Promise.all(verses.map((verse) => load(verse.slug).then((data) => plain(data.passages.zh)))).then((loaded) => {
      if (alive) setTexts(loaded);
    });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slug]);
  // 手机上一段经文常比投影片框高：他念到哪一节，就亮那一节、滚到那一节（负责人 2026-11-09）。
  const reading = latest && texts && sentence ? verseBeingRead(sentence, texts) : -1;
  const readingLine = useRef<HTMLLIElement | null>(null);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const frame = box.current?.closest<HTMLElement>("[data-slide-scroll]");
    if (!frame || sentence === undefined) return;
    frame.dataset.reading = reading >= 0 ? "1" : "";
    if (reading >= 0) bringIntoView(readingLine.current);
  }, [reading, slug]);
  useEffect(() => {
    const frame = box.current?.closest<HTMLElement>("[data-slide-scroll]");
    return () => {
      if (frame && sentence !== undefined) frame.dataset.reading = "";
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <div ref={box} className={`rounded-lg px-4 py-3 ${latest ? "bg-slate-900 ring-1 ring-amber-300/30" : "bg-slate-900/40"}`}>
      <p className="mb-1.5 font-mono text-[0.7rem] text-amber-300/80">{label}</p>
      <ol className={`space-y-1 font-serif ${latest ? "text-[0.98rem] leading-7 text-slate-200 lg:text-xl lg:leading-9" : "text-[0.9rem] leading-6 text-slate-500 lg:text-base lg:leading-7"}`}>
        {verses.map((verse, index) => (
          <li
            key={verse.slug}
            ref={index === reading ? readingLine : undefined}
            className={`flex gap-2.5 ${index === reading ? "-mx-1.5 rounded bg-amber-300/10 px-1.5 text-white" : ""}`}
          >
            {verse.number && (
              <span className="w-5 shrink-0 pt-[0.15rem] text-right font-mono text-[0.7rem] text-amber-300/60">
                {verse.number}
              </span>
            )}
            {texts ? (
              <AnnotatedVerse text={texts[index]} notes={notes.filter((note) => note.verse === Number(verse.number))} />
            ) : <span>……</span>}
          </li>
        ))}
      </ol>
    </div>
  );
}

const diagramBox = "rounded-lg border border-slate-600 bg-slate-900/60 p-2 [@media(max-width:389px)]:p-1";
const diagramHeading = "font-semibold text-amber-200";

function isPngDiagram(diagram: SlideDiagram): boolean {
  if (diagram.media_type === "image/png") return true;
  return (
    diagram.image_src.startsWith("/api/public/original-audio/diagrams/") ||
    diagram.image_src.startsWith("/web/slide-diagrams/")
  );
}

function Diagram({ diagram }: { diagram: SlideDiagram }) {
  const [zoomed, setZoomed] = useState(false);
  useEffect(() => {
    if (!zoomed) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setZoomed(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoomed]);
  const text = diagram.labels ?? [];
  let content;
  switch (diagram.layout) {
    case "covenants":
      content = (
        <>
          <div className="text-center font-semibold text-amber-200">{text[0]}</div>
          <div className="grid grid-cols-2 gap-2">
            {[text.slice(1, 7), text.slice(7, 13)].map(([title, grace, demand, law, terms, spirit]) => (
              <div key={title} className={diagramBox}>
                <div className={diagramHeading}>{title}</div>
                <div>{grace}</div><div>{demand}{law}</div>
                <div>{terms}</div><div>{spirit}</div>
              </div>
            ))}
          </div>
        </>
      );
      break;
    case "overlap":
      content = (
        <div className="relative grid min-h-24 grid-cols-[1fr_auto_1fr] items-center text-center">
          <div aria-hidden="true" className="pointer-events-none absolute inset-y-0 left-0 w-[60%] rounded-[50%] border border-emerald-400" />
          <div aria-hidden="true" className="pointer-events-none absolute inset-y-0 right-0 w-[60%] rounded-[50%] border border-sky-400" />
          <span className="pl-2 text-emerald-200">{text[2]}</span>
          <strong className="mx-1 text-amber-200">{text[0]}{text[1]}</strong>
          <span className="pr-2 text-sky-200">{text[3]}</span>
        </div>
      );
      break;
    case "literary_structure":
      content = (
        <>
          <div className={diagramBox}>{text[0]}</div>
          <div className={diagramBox}>
            <div className={diagramHeading}>{text[1]}</div>
            <div className="mt-1 border-l border-slate-500 pl-2 [@media(max-width:389px)]:pl-1">
              <div>{text[2]}</div>
              <div className="my-1 rounded border border-slate-600 p-2 [@media(max-width:389px)]:my-0 [@media(max-width:389px)]:p-0">
                <div>{text[3]}</div>
                <div className="mt-1 grid grid-cols-2 gap-1 [@media(max-width:374px)_and_(max-height:620px)]:mt-0">
                  <div>{text[4]} {text[5]}</div>
                  <div>{text[6]} {text[7]}</div>
                </div>
                <div className="mt-1 [@media(max-width:374px)_and_(max-height:620px)]:mt-0">{text[8]}</div>
              </div>
              <div>{text[9]}</div>
            </div>
          </div>
          <div className={diagramBox}>{text[10]}</div>
        </>
      );
      break;
    case "overview":
      content = (
        <>
          <div className="text-center font-semibold text-amber-200">{text[0]}</div>
          <div className="grid grid-cols-2 gap-2">
            <div className={diagramBox}>
              <div className={diagramHeading}>{text[1]}</div>
              <div>{text[2]}</div>
            </div>
            <div className={diagramBox}>
              <div className={diagramHeading}>{text[3]}</div>
              <div>{text[4]}</div><div>{text[5]}</div>
            </div>
          </div>
        </>
      );
      break;
    default: {
      const png = isPngDiagram(diagram);
      const svg = diagram.image_src.startsWith("data:image/svg+xml;base64,");
      if (!png && !svg) return null;
      const altText = diagram.alt || diagram.title;
      content = (
        <>
          <button
            type="button"
            onClick={() => setZoomed(true)}
            aria-label={`放大結構圖：${diagram.title}`}
            className="group relative block w-full cursor-zoom-in rounded-lg focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300"
          >
            {/* eslint-disable-next-line @next/next/no-img-element -- Verified PNG or SVG diagram. */}
            <img
              src={diagram.image_src}
              alt={altText}
              className={
                png
                  ? "mx-auto block max-h-[45dvh] w-full rounded-lg border border-slate-700/60 bg-slate-900/40 object-contain max-sm:max-h-[min(45dvh,max(0px,calc(100cqh_-_7rem)))]"
                  : "mx-auto block max-h-[45dvh] w-full object-contain invert hue-rotate-180 mix-blend-screen max-sm:max-h-[min(45dvh,max(0px,calc(100cqh_-_7rem)))]"
              }
            />
          </button>
          {zoomed && (
            <div
              role="dialog"
              aria-modal="true"
              aria-label={diagram.title}
              onClick={() => setZoomed(false)}
              className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/90 p-4 backdrop-blur-sm"
            >
              <div className="relative max-h-[92dvh] max-w-[95vw]" onClick={(e) => e.stopPropagation()}>
                {/* eslint-disable-next-line @next/next/no-img-element -- Fullscreen diagram lightbox. */}
                <img
                  src={diagram.image_src}
                  alt={altText}
                  className={
                    png
                      ? "max-h-[88dvh] max-w-[92vw] rounded-xl border border-slate-700 bg-slate-950 object-contain shadow-2xl"
                      : "max-h-[88dvh] max-w-[92vw] object-contain invert hue-rotate-180"
                  }
                />
                <button
                  type="button"
                  onClick={() => setZoomed(false)}
                  aria-label="關閉放大檢視"
                  className="absolute right-2 top-2 rounded-full bg-slate-900/85 px-3 py-1 text-xs font-medium text-slate-200 ring-1 ring-slate-600 hover:bg-slate-800"
                >
                  關閉
                </button>
              </div>
            </div>
          )}
        </>
      );
    }
  }
  return (
    <figure aria-label={diagram.title} className={[
      "isolate min-w-0 space-y-2 text-sm leading-snug text-slate-100 max-sm:space-y-1 [@media(max-width:389px)]:leading-[1.1]",
      diagram.layout === "literary_structure" ? "[@media(max-width:374px)_and_(max-height:620px)]:space-y-0" : "",
    ].join(" ")}>
      {content}
    </figure>
  );
}

export default function ChapterSlide({
  slide,
  seconds,
  clipStart,
  clipEnd,
  className = "min-h-[20rem]",
  sentence,
}: {
  slide: ChapterSlideData;
  seconds: number;
  clipStart: number;
  clipEnd: number;
  /** 聆听模式：逐字稿此刻这一句，投影片跟着他念到的经节走。 */
  sentence?: string;
  /** 聆聽模式裡投影片佔滿左邊，不要最小高度。 */
  className?: string;
}) {
  const diagram = slide.diagram;
  const currentDiagram = diagram && clipStart <= diagram.at && diagram.at < clipEnd && diagram.at <= seconds
    ? diagram : undefined;
  // The speech anchor stays exact while points get a short reading lead.
  const points = slide.points.filter((item) => shouldShowSlideItem(item.at, seconds, clipEnd));
  const activePoint = slide.overview ? undefined : points.filter((item) => item.at <= seconds).at(-1);
  const read = slide.scriptures.filter((item) => item.at <= seconds + 1);
  // 他開始新要點後又念新經文，前面要點的經文就收起，免得看起來屬於現在講的。
  const current = read.filter((item) => !read.some((later) => slide.points.some(
    (point) => item.at < point.at && point.at <= later.at)));
  // 同一段經文再念一次，只留最近的那一次。
  const shown = [...current].reverse().filter((item, index, all) =>
    all.findIndex((other) => other.scripture === item.scripture) === index);
  const hasDiagram = Boolean(currentDiagram);
  const hasVerse = shown.length > 0;
  const hasSecondary = hasDiagram || hasVerse;
  const latestVerseAt = shown[0]?.at ?? -1;
  const defaultSecondary: "diagram" | "verse" =
    hasDiagram && hasVerse
      ? (latestVerseAt > currentDiagram!.at ? "verse" : "diagram")
      : hasDiagram
        ? "diagram"
        : "verse";
  const [secondaryOverride, setSecondaryOverride] = useState<{
    key: string;
    tab: "diagram" | "verse";
  } | null>(null);
  const secondaryKey = `${slide.at}:${currentDiagram?.sha256 ?? ""}:${latestVerseAt}`;
  const activeSecondary: "diagram" | "verse" =
    secondaryOverride && secondaryOverride.key === secondaryKey
      ? secondaryOverride.tab
      : defaultSecondary;
  const showingDiagram = hasDiagram && activeSecondary === "diagram";
  // 他在讲解、没在念经文时，新出一条要点就把它转进视野。
  const newestPoint = useRef<HTMLLIElement | null>(null);
  const slidePanel = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const frame = slidePanel.current?.closest<HTMLElement>("[data-slide-scroll]");
    if (showingDiagram && frame) frame.scrollTop = 0;
  }, [showingDiagram, currentDiagram]);
  useEffect(() => {
    if (!activePoint || !newestPoint.current) return;
    const point = newestPoint.current;
    if (!showingDiagram) {
      bringIntoView(point, { yieldToReading: true });
      return;
    }
    const column = point.closest<HTMLElement>("[data-diagram-points]");
    if (column && column.scrollHeight > column.clientHeight) {
      // Move only the point list and leave preceding points in view when they fit.
      const pointBounds = point.getBoundingClientRect();
      const windowBounds = column.getBoundingClientRect();
      if (pointBounds.top < windowBounds.top) {
        column.scrollTop += pointBounds.top - windowBounds.top;
      } else if (pointBounds.bottom > windowBounds.bottom) {
        column.scrollTop += pointBounds.bottom - windowBounds.bottom;
      }
    }
  }, [activePoint, showingDiagram, slide.at]);
  return (
    <section ref={slidePanel} className={`flex ${className} flex-col gap-5 rounded-xl bg-slate-950 px-5 py-5 text-slate-100 shadow-inner sm:px-7 sm:py-6 lg:gap-8 lg:px-12 lg:py-10 ${showingDiagram
      ? "max-sm:gap-3 max-sm:p-3 [@media(max-width:374px)_and_(max-height:620px)]:p-2" : ""}`}>
      <div className={hasSecondary
        ? [
            "grid items-start sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] sm:gap-5 lg:gap-8",
            showingDiagram
              ? "gap-1 max-sm:sticky max-sm:top-0 max-sm:z-10 max-sm:bg-slate-950"
              : "gap-4",
          ].join(" ")
        : undefined}>
        <header className={hasSecondary ? "min-w-0" : undefined}>
          <h2 className={["font-serif font-semibold leading-snug text-white sm:text-2xl lg:text-4xl",
            showingDiagram ? "text-base" : "text-xl",
            showingDiagram && currentDiagram?.layout === "literary_structure" ? "[@media(max-width:374px)_and_(max-height:620px)]:sr-only" : "",
          ].join(" ")}>{slide.title}</h2>
          {(showingDiagram || points.length > 0) && (
            <ol data-diagram-points={showingDiagram ? "" : undefined}
              tabIndex={showingDiagram ? 0 : undefined}
              aria-label={showingDiagram ? "講道要點" : undefined}
              className={showingDiagram
                ? [
                    "mt-1 space-y-1 text-sm leading-snug max-sm:h-[min(4.5rem,21cqh)] max-sm:overflow-y-auto max-sm:overscroll-contain motion-safe:max-sm:scroll-smooth sm:mt-3 sm:space-y-2 sm:text-[1.05rem] sm:leading-relaxed lg:text-2xl",
                    currentDiagram?.layout === "literary_structure" ? "[@media(max-width:374px)_and_(max-height:620px)]:h-9" : "",
                  ].join(" ")
                : "mt-4 space-y-2.5 text-[1.05rem] leading-relaxed lg:mt-6 lg:space-y-4 lg:text-2xl"}>
              {points.map((point, index) => (
                <li
                  key={point.text}
                  ref={point === activePoint ? newestPoint : undefined}
                  aria-current={point === activePoint ? "true" : undefined}
                  className={["flex gap-3", point === activePoint || slide.overview ? "text-white" : "text-slate-400",
                    showingDiagram && point.at > seconds ? "max-sm:hidden" : "",
                  ].join(" ")}
                >
                  <span className={["w-4 shrink-0 text-right font-mono text-sm text-amber-400/80 lg:w-6 lg:text-lg lg:leading-[2.25rem]",
                    showingDiagram ? "sm:leading-[1.75rem]" : "leading-[1.75rem]",
                  ].join(" ")}>
                    {index + 1}
                  </span>
                  <span>{point.text}</span>
                </li>
              ))}
            </ol>
          )}
        </header>
        {hasSecondary && (
          <div className="min-w-0 space-y-2">
            {hasDiagram && hasVerse && (
              <div role="tablist" aria-label="輔助顯示切換" className="flex justify-end">
                <div className="inline-flex rounded-full bg-slate-900 p-0.5 text-xs ring-1 ring-slate-700/80">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeSecondary === "diagram"}
                    onClick={() => setSecondaryOverride({ key: secondaryKey, tab: "diagram" })}
                    className={`rounded-full px-2.5 py-0.5 font-medium transition ${
                      activeSecondary === "diagram"
                        ? "bg-amber-300/20 text-amber-200"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    結構圖
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeSecondary === "verse"}
                    onClick={() => setSecondaryOverride({ key: secondaryKey, tab: "verse" })}
                    className={`rounded-full px-2.5 py-0.5 font-medium transition ${
                      activeSecondary === "verse"
                        ? "bg-amber-300/20 text-amber-200"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    經文
                  </button>
                </div>
              </div>
            )}
            {showingDiagram && currentDiagram ? (
              <Diagram key={currentDiagram.sha256} diagram={currentDiagram} />
            ) : (
              <div className="flex flex-col gap-3">
                {shown.map((item, index) => (
                  <Verse
                    key={`${item.at}-${item.scripture}`}
                    slug={item.scripture}
                    label={item.label}
                    latest={index === 0}
                    notes={(slide.inline_notes ?? []).filter((note) =>
                      note.scripture === item.scripture && note.at < clipEnd && note.at <= seconds)}
                    sentence={index === 0 ? sentence : undefined}
                  />
                ))}
              </div>
            )}
          </div>
        )}
      </div>
      <p className="mt-auto text-right text-[0.65rem] tracking-[0.15em] text-slate-600">要點為編輯整理，非原話</p>
    </section>
  );
}
