import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

/** Arrange argument-unit entries in Scripture order while retaining their source and listening unit. */
export async function loadStudyPassages(directory) {
  const catalog = path.join(directory, "scripture-study");
  const books = JSON.parse(await readFile(path.join(catalog, "books.json"), "utf8"));
  const filenames = await readdir(catalog);
  const chapters = await Promise.all(books.flatMap(book => {
    const prefix = book.slug + "-";
    return filenames.filter(name => name.startsWith(prefix) && /^[1-9]\d*\.json$/.test(name.slice(prefix.length)))
      .map(name => loadStudyChapter(catalog, book, Number(name.slice(prefix.length, -5))));
  }));
  chapters.sort((a, b) => books.indexOf(a.book) - books.indexOf(b.book) || a.number - b.number);
  const passages = chapters.flatMap(chapter => chapter.sections);
  for (const {number, book, sections, contextLinks} of chapters) {
    for (const ref of contextLinks) {
      const target = passages.find(s => s.book.code === (ref.book ?? book.code) && s.chapter === (ref.chapter ?? number) && s.entries.some(e => e.id === ref.entry));
      const section = sections.find(s => s.first_verse === ref.first_verse);
      if (!target || !section) throw new Error("Study overview link unavailable");
      section.related.push({title: ref.label, book: target.book.slug, chapter: target.chapter, slug: target.slug, id: ref.entry});
    }
  }
  return passages;
}

async function loadStudyChapter(catalog, book, number) {
  const read = async name => JSON.parse(await readFile(path.join(catalog, name), "utf8"));
  const chapter = await read(`${book.slug}-${number}.json`);
  if (chapter.book !== book.code || chapter.chapter !== number) throw new Error("Study chapter identity mismatch");
  const units = await Promise.all(chapter.units.map(name => read(name + ".json")));
  const sections = chapter.sections.map(([first, last, slug, title]) => ({
    book, chapter: chapter.chapter, slug, title, first_verse: first, last_verse: last,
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
      const [audioBook, audioChapter] = unit.audio_passage.split("-");
      const row = {...entry, id: namespace + "-" + entry.id,
        extension_of: entry.extension_of ? namespace + "-" + entry.extension_of : "",
        argument_unit: unit.unit, unit_revision: unit.unit_revision,
        audio_passage: unit.audio_passage, index_version: unit.index_version,
        audio_book: audioBook, audio_chapter: Number(audioChapter)};
      section.entries.push(row);
      for (const other of sections) {
        if (other !== section && first <= other.last_verse && last >= other.first_verse)
          other.related.push({title: row.title, slug: section.slug, id: row.id});
      }
    }
  }
  return {number, book, sections, contextLinks: chapter.context_links ?? []};
}

export async function renderScriptureStudy(directory) {
  const passages = await loadStudyPassages(directory);
  const html = await readFile(path.join(directory, "scripture-study.html"), "utf8");
  const marker = '<script id="study-passages" type="application/json">[]</script>';
  const publicPassages = passages.map(passage => ({
    ...passage,
    entries: passage.entries.map(({
      id, title, intro, verses, context_reference, extension_of, source, unit_label,
      section, recording, at, end, segments, index_version, audio_book, audio_chapter,
    }) => ({
      id, title, intro, verses, context_reference, extension_of, source, unit_label,
      section, recording, at, end, segments, index_version, audio_book, audio_chapter,
    })),
  }));
  const data = JSON.stringify(publicPassages).replace(/</g, "\\u003c");
  return html.replace(marker, () => '<script id="study-passages" type="application/json">' + data + "</script>");
}
