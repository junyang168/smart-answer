import path from "node:path";
import { renderScriptureStudy } from "../../../../private/scripture-study/render.mjs";
import { getServerSession } from "next-auth";
import { authConfig } from "@/app/utils/auth";
import { canViewScriptureStudy } from "@/app/utils/roles";

export const dynamic = "force-dynamic";

export async function GET() {
  const session = await getServerSession(authConfig);
  const headers = { "Cache-Control": "private, no-store", Vary: "Cookie" };
  if (!canViewScriptureStudy(session?.user?.role)) {
    return new Response(null, { status: 404, headers });
  }
  const page = await renderScriptureStudy(path.join(process.cwd(), "private"));
  return new Response(page, { headers: { ...headers, "Content-Type": "text/html; charset=utf-8" } });
}
