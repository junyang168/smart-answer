import { realpath } from "node:fs/promises";
import path from "node:path";
import { renderScriptureStudy } from "../../../../private/scripture-study/render.mjs";

export const dynamic = "force-dynamic";

export async function GET() {
  const dataRoot = process.env.DATA_BASE_DIR;
  const publishedRoot = dataRoot
    ? path.join(await realpath(dataRoot), "..", "..", "wang-slide-previews", "published")
    : undefined;
  const page = await renderScriptureStudy(path.join(process.cwd(), "private"), publishedRoot);
  return new Response(page, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" },
  });
}
