/** Pure display-state rules for ChapterSlide's unified Diagram/Verse secondary slot. */

export type SecondaryTab = "diagram" | "verse";

export type SlideDiagramTiming = {
  at: number;
  sha256: string;
};

/**
 * Determine whether a slide's structural diagram is active at `seconds`.
 *
 * Intentionally does NOT require `clipStart <= diagram.at`: when a single slide
 * spans multiple audio cuts (stretches), `diagram.at` belongs to an earlier cut
 * and must remain visible on every subsequent cut of that slide.
 */
export function isDiagramActive(
  diagram: SlideDiagramTiming | undefined,
  seconds: number,
  clipEnd: number,
): boolean {
  return Boolean(diagram && diagram.at < clipEnd && diagram.at <= seconds);
}

/**
 * Resolve which secondary slot (`diagram` or `verse`) is shown.
 *
 * Rule (Gold Key 2021/U01 Slide 2): once a slide's diagram is active, it stays
 * shown by default so quoting verses mid-explanation never preempts the diagram.
 * Listeners can still toggle manually via the pill; manual overrides reset when
 * the slide or active diagram changes.
 */
export function resolveSecondarySlot({
  slideAt,
  diagram,
  hasVerse,
  seconds,
  clipEnd,
  override,
}: {
  slideAt: number;
  diagram: SlideDiagramTiming | undefined;
  hasVerse: boolean;
  seconds: number;
  clipEnd: number;
  override: { key: string; tab: SecondaryTab } | null;
}) {
  const hasDiagram = isDiagramActive(diagram, seconds, clipEnd);
  const hasSecondary = hasDiagram || hasVerse;
  const defaultTab: SecondaryTab = hasDiagram ? "diagram" : "verse";
  const key = `${slideAt}:${hasDiagram ? diagram!.sha256 : ""}`;
  const activeTab: SecondaryTab =
    override && override.key === key && (override.tab === "diagram" ? hasDiagram : hasVerse)
      ? override.tab
      : defaultTab;
  return {
    hasDiagram,
    hasVerse,
    hasSecondary,
    key,
    activeTab,
    showingDiagram: hasDiagram && activeTab === "diagram",
  };
}
