import { test } from "node:test";
import assert from "node:assert/strict";
import { isDiagramActive, resolveSecondarySlot } from "../src/app/resources/wang-repository/audio/slideDisplay.ts";

const CHIASM_DIAGRAM = { at: 341.31, sha256: "2d9bfa67" };
const WOES_DIAGRAM = { at: 408.0, sha256: "98e2a4e3" };

test("before diagram.at, secondary slot shows verse and hides diagram (2021/U01 Slide 1)", () => {
  const state = resolveSecondarySlot({
    slideAt: 88.0,
    diagram: { at: 223.18, sha256: "11f0a884" },
    hasVerse: true,
    seconds: 170.0,
    clipEnd: 222.87,
    override: null,
  });
  assert.equal(state.hasDiagram, false);
  assert.equal(state.showingDiagram, false);
  assert.equal(state.activeTab, "verse");
});

test("Gold Key 1 (2021/U01 Slide 2): mid-explanation verse quote never preempts active diagram", () => {
  const state = resolveSecondarySlot({
    slideAt: 339.7,
    diagram: CHIASM_DIAGRAM,
    hasVerse: true, // mat-23-2-4 quoted at 349.72s > diagram.at 341.31s
    seconds: 356.3,
    clipEnd: 369.58,
    override: null,
  });
  assert.equal(state.hasDiagram, true);
  assert.equal(state.showingDiagram, true);
  assert.equal(state.activeTab, "diagram");
});

test("Gold Key 2 (2021/U01 Slide 3): diagram stays active on later audio cuts where clipStart > diagram.at", () => {
  // Cut at 422.75..576.0, while diagram.at is 408.0
  assert.equal(isDiagramActive(WOES_DIAGRAM, 425.0, 576.0), true);
  const state = resolveSecondarySlot({
    slideAt: 422.75,
    diagram: WOES_DIAGRAM,
    hasVerse: false,
    seconds: 425.0,
    clipEnd: 576.0,
    override: null,
  });
  assert.equal(state.hasDiagram, true);
  assert.equal(state.showingDiagram, true);
});

test("manual toggle to verse is respected on the same slide and resets on next slide", () => {
  const initial = resolveSecondarySlot({
    slideAt: 339.7,
    diagram: CHIASM_DIAGRAM,
    hasVerse: true,
    seconds: 356.3,
    clipEnd: 369.58,
    override: null,
  });
  const toggled = resolveSecondarySlot({
    slideAt: 339.7,
    diagram: CHIASM_DIAGRAM,
    hasVerse: true,
    seconds: 360.0,
    clipEnd: 369.58,
    override: { key: initial.key, tab: "verse" },
  });
  assert.equal(toggled.activeTab, "verse");
  assert.equal(toggled.showingDiagram, false);

  const nextSlide = resolveSecondarySlot({
    slideAt: 406.04,
    diagram: WOES_DIAGRAM,
    hasVerse: true,
    seconds: 425.0,
    clipEnd: 576.0,
    override: { key: initial.key, tab: "verse" },
  });
  assert.equal(nextSlide.activeTab, "diagram");
  assert.equal(nextSlide.showingDiagram, true);
});
