import { readFile } from "node:fs/promises";
import path from "node:path";

/** @param {string} directory The web/private directory in this release. */
export async function renderStudyDemo(directory) {
  const catalog = path.join(directory, "scripture-study");
  // Only explicitly selected pilots are served by the private demo.
  const files = ["U02.json", "U03.json"];
  const passages = await Promise.all(files.map(async name =>
    JSON.parse(await readFile(path.join(catalog, name), "utf8"))
  ));
  const html = await readFile(path.join(directory, "scripture-study.html"), "utf8");
  const marker = '<script id="study-passages" type="application/json">[]</script>';
  const data = JSON.stringify(passages).replace(/</g, "\\u003c");
  return html.replace(marker, () => '<script id="study-passages" type="application/json">' + data + "</script>");
}
