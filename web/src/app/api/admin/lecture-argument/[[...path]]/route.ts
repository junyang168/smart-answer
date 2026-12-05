import { NextRequest, NextResponse } from "next/server";
import { getServerSession } from "next-auth";
import { authConfig } from "@/app/utils/auth";

const BASE = (process.env.SC_API_SERVICE_URL ?? process.env.FULL_ARTICLE_SERVICE_URL)?.replace(/\/$/, "");
if (!BASE) throw new Error("Backend service URL is required");

async function proxy(request: NextRequest, path?: string[]) {
  const headers: Record<string, string> = {
    cookie: request.headers.get("cookie") ?? "",
    "content-type": "application/json",
  };
  if (request.method === "POST") {
    const session = await getServerSession(authConfig);
    const role = (session?.user as { role?: string } | undefined)?.role;
    if (role !== "admin" && role !== "editor") {
      return NextResponse.json({ detail: "需要 admin 或 editor 權限" }, { status: 403 });
    }
    headers["x-admin-user"] = session?.user?.email ?? session?.user?.name ?? "admin";
  }
  const suffix = path?.length ? `/${path.map(encodeURIComponent).join("/")}` : "";
  const response = await fetch(`${BASE}/admin/lecture-argument${suffix}${request.nextUrl.search}`, {
    method: request.method,
    headers,
    body: request.method === "POST" ? await request.text() : undefined,
    cache: "no-store",
  });
  return new NextResponse(response.body, {
    status: response.status,
    headers: { "content-type": response.headers.get("content-type") ?? "application/json" },
  });
}

type Ctx = { params: Promise<{ path?: string[] }> };
export async function GET(req: NextRequest, ctx: Ctx) {
  return proxy(req, (await ctx.params).path);
}
export async function POST(req: NextRequest, ctx: Ctx) {
  return proxy(req, (await ctx.params).path);
}
