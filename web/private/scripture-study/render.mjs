import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

/** Arrange argument-unit entries in Scripture order while retaining their source and listening unit. */
export async function loadStudyPassages(directory, publishedRoot) {
  const catalog = path.join(directory, "scripture-study");
  const books = JSON.parse(await readFile(path.join(catalog, "books.json"), "utf8"));
  const filenames = await readdir(catalog);
  const published = await loadPublishedStudy(publishedRoot);
  const chapters = await Promise.all(books.flatMap(book => {
    const prefix = book.slug + "-";
    const numbers = filenames.filter(name => name.startsWith(prefix) && /^[1-9]\d*\.json$/.test(name.slice(prefix.length)))
      .map(name => Number(name.slice(prefix.length, -5)));
    const released = published.filter(unit => unit.book === book.code);
    return [...new Set([...numbers, ...released.map(unit => unit.chapter)])]
      .map(number => loadStudyChapter(catalog, book, number, numbers.includes(number),
        released.filter(unit => unit.chapter === number), publishedRoot));
  }));
  chapters.sort((a, b) => books.indexOf(a.book) - books.indexOf(b.book) || a.number - b.number);
  const passages = chapters.flatMap(chapter => chapter.sections);
  for (const {number, book, sections, contextLinks} of chapters) {
    for (const ref of contextLinks) {
      const target = passages.find(s => s.book.code === (ref.book ?? book.code) && s.chapter === (ref.chapter ?? number) && s.entries.some(e => e.id === ref.entry));
      const section = sections.find(s => s.first_verse <= ref.first_verse && ref.first_verse <= s.last_verse);
      if (!section) throw new Error("Study overview section unavailable");
      if (!target) continue;
      section.related.push({title: ref.label, book: target.book.slug, chapter: target.chapter, slug: target.slug, id: ref.entry});
    }
  }
  return passages;
}

async function loadPublishedStudy(root) {
  if (!root) return [];
  const text = await readFile(path.join(root, "catalog.json"), "utf8").catch(error => {
    if (error.code !== "ENOENT") throw error;
    return "{}";
  });
  const units = Object.entries(JSON.parse(text)).flatMap(([series, units]) =>
    Object.entries(units).filter(([, record]) => record.study).map(([unit, record]) => ({series, unit, record})));
  return Promise.all(units.map(async ({series, unit, record}) => {
    if (!/^[a-f0-9]{64}$/.test(record.study)) throw new Error("Invalid published study reference");
    const row = JSON.parse(await readFile(path.join(root, "study", record.study + ".json"), "utf8"));
    if (row.series !== series || row.unit !== unit || row.index_version !== record.version || row.audio_passage !== record.chapter)
      throw new Error("Published study identity mismatch");
    return {...row, namespace: series + "-" + unit, ...(record.source ? {audio_source: record.source} : {})};
  }));
}

async function loadStudyChapter(catalog, book, number, bundled, released, publishedRoot) {
  const read = async name => JSON.parse(await readFile(path.join(catalog, name), "utf8"));
  const chapter = bundled ? await read(`${book.slug}-${number}.json`) : {
    book: book.code, chapter: number, text: released[0].text, units: [],
  };
  if (chapter.book !== book.code || chapter.chapter !== number) throw new Error("Study chapter identity mismatch");
  const layout = await readChapterLayout(catalog, publishedRoot, book.slug + "-" + number + ".json");
  // Section slugs still resolve bookmarks made before the whole-chapter reader.
  const chapterSections = layout ?? chapter.sections ?? released.find(unit => unit.chapter_sections)?.chapter_sections
    ?? [[1, Object.keys(chapter.text).length, book.slug + "-" + number, book.name]];
  validateChapterSections(chapterSections, chapter.text);
  const saved = await Promise.all(chapter.units.map(async name => ({...await read(name + ".json"), namespace: name})));
  const replacements = new Map(released.map(unit => [unit.series + "/" + unit.unit, unit]));
  const units = saved.map(unit => {
    const key = unit.series + "/" + unit.unit;
    const replacement = replacements.get(key);
    replacements.delete(key);
    return replacement ? {...replacement, namespace: unit.namespace} : unit;
  });
  units.push(...replacements.values());
  const sections = chapterSections.map(([first, last, slug, title], index) => ({
    book, chapter: chapter.chapter, slug, title, first_verse: first, last_verse: last,
    text: Object.fromEntries(Object.entries(chapter.text).filter(([v]) => first <= +v && +v <= last)),
    entries: [], related: [],
    ...(index === 0 && chapter.overview_decks ? {overview_decks: chapter.overview_decks} : {}),
  }));
  for (const unit of units) {
    if (unit.chapter !== chapter.chapter || unit.book !== chapter.book)
      throw new Error("Study entry sources belong to different chapters");
    const parentSections = new Map();
    for (const entry of unit.entries) {
      const [first] = entry.verses;
      const section = entry.extension_of ? parentSections.get(entry.extension_of) :
        sections.find(s => s.first_verse <= first && first <= s.last_verse);
      if (!section || parentSections.has(entry.id)) throw new Error("Study entry has no unique chapter location");
      parentSections.set(entry.id, section);
      const namespace = unit.namespace;
      const [audioBook, audioChapter] = unit.audio_passage ? unit.audio_passage.split("-") : [null, null];
      const row = {...entry, id: namespace + "-" + entry.id,
        extension_of: entry.extension_of ? namespace + "-" + entry.extension_of : "",
        argument_unit: unit.unit, unit_revision: unit.unit_revision,
        ...(unit.audio_passage ? {audio_passage: unit.audio_passage} : {}),
        ...(unit.index_version ? {index_version: unit.index_version} : {}),
        ...(unit.audio_source ? {audio_source: unit.audio_source} : {}),
        ...(audioBook ? {audio_book: audioBook, audio_chapter: Number(audioChapter)} : {})};
      const attached = chapter.entry_attachments?.[row.id];
      if (Array.isArray(attached) && attached.length) {
        const extras = [...(row.also_covered_by || [])];
        for (const item of attached) {
          if (!row.reading_deck && item.reading_deck) {
            row.reading_deck = item.reading_deck;
          } else {
            extras.push(item);
          }
        }
        if (extras.length) row.also_covered_by = extras;
      }
      section.entries.push(row);
    }
  }
  return {number, book, sections, contextLinks: chapter.context_links ?? []};
}

async function readChapterLayout(catalog, publishedRoot, filename) {
  const directories = [publishedRoot && path.join(publishedRoot, "study", "chapters"),
    path.join(catalog, "chapters")];
  for (const directory of directories.filter(Boolean)) {
    try {
      return JSON.parse(await readFile(path.join(directory, filename), "utf8"));
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
  }
  return null;
}

function validateChapterSections(sections, text) {
  const slugs = new Set();
  let next = 1;
  for (const [first, last, slug, title] of sections) {
    if (first !== next || !Number.isInteger(last) || last < first || !/^[a-z0-9-]+$/.test(slug) ||
        slugs.has(slug) || typeof title !== "string" || !title.trim())
      throw new Error("Invalid study chapter sections");
    slugs.add(slug);
    next = last + 1;
  }
  if (next !== Object.keys(text).length + 1) throw new Error("Study chapter sections must include all verses");
}

export async function renderScriptureStudy(directory, publishedRoot) {
  const passages = await loadStudyPassages(directory, publishedRoot);
  const html = await readFile(path.join(directory, "scripture-study.html"), "utf8");
  const t2sRaw = await readFile(path.join(directory, "scripture-study", "t2s.json"), "utf8").catch(() => '["",""]');
  const marker = '<script id="study-passages" type="application/json">[]</script>';
  const t2sMarker = '<script id="study-t2s" type="application/json">["",""]</script>';
  const publicPassages = passages.map(passage => ({
    ...passage,
    entries: passage.entries.map(({
      id, title, intro, verses, context_reference, extension_of, source, unit_label,
      section, recording, at, end, segments, index_version, audio_book, audio_chapter, audio_source,
      reading_deck, also_covered_by,
    }) => ({
      id, title, intro, verses, context_reference, extension_of, source, unit_label,
      section, recording, at, end, segments, index_version, audio_book, audio_chapter,
      ...(audio_source ? {audio_source} : {}),
      ...(reading_deck ? {reading_deck} : {}),
      ...(Array.isArray(also_covered_by) && also_covered_by.length ? {also_covered_by} : {}),
    })),
  }));
  const data = JSON.stringify(publicPassages).replace(/</g, "\\u003c");
  return html
    .replace(marker, () => '<script id="study-passages" type="application/json">' + data + "</script>")
    .replace(t2sMarker, () => '<script id="study-t2s" type="application/json">' + t2sRaw.replace(/</g, "\\u003c") + "</script>");
}
