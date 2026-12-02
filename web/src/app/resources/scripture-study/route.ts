import path from "node:path";
import { renderScriptureStudy } from "../../../../private/scripture-study/render.mjs";

export const dynamic = "force-dynamic";

export async function GET() {
  const page = await renderScriptureStudy(path.join(process.cwd(), "private"));
  return new Response(page, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" },
  });
}
