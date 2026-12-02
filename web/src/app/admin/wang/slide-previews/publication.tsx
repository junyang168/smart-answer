import "server-only";
import { execFile } from "node:child_process";
import Link from "next/link";
import path from "node:path";
import { promisify } from "node:util";
import { getServerSession } from "next-auth";
import { redirect } from "next/navigation";
import { authConfig } from "@/app/utils/auth";

type Unit = { id: string; published: string | null; passage: string;
  choices: { chapter: string; version: string; title: string; study_ready: boolean; study_input: string | null; study_pending: boolean }[] };
type Series = { id: string; title: string; units: Unit[] };
const route = "/admin/wang/slide-previews";
export const canPublish = (role: unknown) => role === "admin" || role === "editor";

function publicChapter(passage: string) {
  const [book, chapter] = passage.split("-");
  return `/resources/wang-repository/books/${book}/${chapter}?source=紐約靈命進深會`;
}

async function run(args: string[]) {
  const data = process.env.DATA_BASE_DIR;
  if (!data) throw new Error("缺少正式站資料目錄");
  const repo = path.resolve(process.cwd(), "..");
  const { stdout } = await promisify(execFile)(path.join(repo, "backend/.venv/bin/python"),
    ["-m", "backend.pipeline.chapter_preview_publish", path.resolve(data), ...args],
    { cwd: repo, maxBuffer: 8 * 1024 * 1024 });
  return stdout;
}

async function publish(request: string) {
  "use server";
  const session = await getServerSession(authConfig);
  if (!canPublish(session?.user?.role)) throw new Error("需要發布權限");
  try {
    await run(["--request", request, "--apply"]);
  } catch {
    redirect(route + "?result=failed");
  }
  redirect(route + "?result=published");
}

export async function Publication({ version }: { version?: string }) {
  const groups: Series[] = JSON.parse(await run([]));
  return groups.map(group => {
    const units = version ? group.units.filter(u => u.choices.some(c => c.version === version)) : group.units;
    if (!units.length) return null;
    const choices = units.map(u => version ? u.choices.find(c => c.version === version) :
      u.choices.length === 1 ? u.choices[0] : u.choices.find(c => c.version === u.published));
    const complete = choices.every(c => !!c);
    const current = complete && units.every((u, i) => u.published === choices[i]?.version && !choices[i]?.study_pending);
    const request = JSON.stringify({ series: group.id, whole: !version,
      selected: Object.fromEntries(units.map((u, i) => [u.id, choices[i]?.version])),
      previous: Object.fromEntries(units.map(u => [u.id, u.published])),
      study: Object.fromEntries(units.map((u, i) => [u.id, choices[i]?.study_input ?? null])) });
    return <details key={group.id} className={version ? "ml-auto rounded border bg-white px-3 py-1.5 text-sm" : "rounded-lg border bg-white p-4"}>
      <summary className="cursor-pointer font-semibold">{version ? "" : group.title + " · " + units.length + " 個單元 · "}{current ? "已發布" : "發布設定"}</summary>
      <ul className="my-3 space-y-1">{units.map((u, i) => <li key={u.id}>
        {u.passage} · {choices[i]?.title ?? "請從單元預覽選擇發布版本"}
        {choices[i]?.study_ready && <span className="ml-2 text-green-800">{choices[i]?.study_pending ? "查經資料已備妥" : "查經資料已發布"}</span>}
        {u.published && choices[i]?.version === u.published && <Link prefetch={false} className="ml-2 underline"
          href={publicChapter(choices[i]!.chapter)}>查看公開章頁</Link>}
      </li>)}</ul>
      {complete && !current && <form action={publish.bind(null, request)}>
        <button className="rounded bg-amber-900 px-4 py-2 text-white">{version ? "發布此單元" : "發布整個系列到公開聆聽頁"}</button>
      </form>}
    </details>;
  });
}
