import { readFile } from "node:fs/promises";
import path from "node:path";

/** Arrange argument-unit entries in Scripture order while retaining their source and listening unit. */
export async function loadStudyPassages(directory) {
  const chapters = await Promise.all([5, 6, 7].map(chapter => loadStudyChapter(directory, chapter)));
  const passages = chapters.flatMap(chapter => chapter.sections);
  for (const {number, sections, contextLinks} of chapters) {
    for (const ref of contextLinks) {
      const target = passages.find(s => s.chapter === (ref.chapter ?? number) && s.entries.some(e => e.id === ref.entry));
      const section = sections.find(s => s.first_verse === ref.first_verse);
      if (!target || !section) throw new Error("Study overview link unavailable");
      section.related.push({title: ref.label, chapter: target.chapter, slug: target.slug, id: ref.entry});
    }
  }
  return passages;
}

async function loadStudyChapter(directory, number) {
  const read = async name => JSON.parse(await readFile(path.join(directory, "scripture-study", name), "utf8"));
  const chapter = await read(`matthew-${number}.json`);
  const units = await Promise.all(chapter.units.map(name => read(name + ".json")));
  const sections = chapter.sections.map(([first, last, slug, title]) => ({
    chapter: chapter.chapter, slug, title, first_verse: first, last_verse: last,
    text: Object.fromEntries(Object.entries(chapter.text).filter(([v]) => first <= +v && +v <= last)),
    entries: [], related: [],
  }));
  for (const [index, unit] of units.entries()) {
    if (unit.chapter !== chapter.chapter || unit.book !== chapter.book)
      throw new Error("Study entry sources belong to different chapters");
    const parentSections = new Map();
    for (const entry of unit.entries) {
      const [first, last] = entry.verses;
      const section = entry.extension_of ? parentSections.get(entry.extension_of) :
        sections.find(s => s.first_verse <= first && first <= s.last_verse);
      if (!section || parentSections.has(entry.id)) throw new Error("Study entry has no unique chapter location");
      parentSections.set(entry.id, section);
      const namespace = chapter.units[index];
      const row = {...entry, id: namespace + "-" + entry.id,
        extension_of: entry.extension_of ? namespace + "-" + entry.extension_of : "",
        argument_unit: unit.unit, unit_revision: unit.unit_revision,
        audio_passage: unit.audio_passage, index_version: unit.index_version,
        audio_chapter: Number(unit.audio_passage.split("-")[1])};
      section.entries.push(row);
      for (const other of sections) {
        if (other !== section && first <= other.last_verse && last >= other.first_verse)
          other.related.push({title: row.title, slug: section.slug, id: row.id});
      }
    }
  }
  return {number, sections, contextLinks: chapter.context_links ?? []};
}

export async function renderStudyDemo(directory) {
  const passages = await loadStudyPassages(directory);
  const html = await readFile(path.join(directory, "scripture-study.html"), "utf8");
  const marker = '<script id="study-passages" type="application/json">[]</script>';
  const data = JSON.stringify(passages).replace(/</g, "\\u003c");
  return html.replace(marker, () => '<script id="study-passages" type="application/json">' + data + "</script>");
}
