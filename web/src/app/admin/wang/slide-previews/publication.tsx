import "server-only";
import { execFile } from "node:child_process";
import Link from "next/link";
import path from "node:path";
import { promisify } from "node:util";
import { getServerSession } from "next-auth";
import { redirect } from "next/navigation";
import { authConfig } from "@/app/utils/auth";

type Unit = { id: string; published: string | null; passage: string;
  choices: { chapter: string; version: string; title: string; source?: string; study_ready: boolean; study_input: string | null; study_pending: boolean;
    study_automatic: { status: string; detail?: string } | null }[] };
type Series = { id: string; title: string; units: Unit[] };
const studyLabels: Record<string, string> = {
  queued: "查經資料已排程",
  preparing: "查經資料準備中",
  waiting_eval: "等待啟用自動查經",
  waiting_source: "等待可核對的來源",
  verifying: "查經資料正在核對公開頁",
  published: "已在公開查經頁確認",
  no_entries: "已核對，本單元沒有適合的查經入口",
  source_changed: "查經來源已改版",
  call_unresolved: "查經模型請求待核",
  review_required: "查經入口待核對",
  retry_pending: "查經準備待續跑",
};
const route = "/admin/wang/slide-previews";
export const canPublish = (role: unknown) => role === "admin" || role === "editor";

function publicChapter(passage: string, source?: string) {
  const [book, chapter] = passage.split("-");
  const query = source ? `?source=${encodeURIComponent(source)}` : "";
  return `/resources/wang-repository/books/${book}/${chapter}${query}`;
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
  const prepared = Object.values(JSON.parse(request).study as Record<string, string | null>);
  const result = prepared.every(Boolean) ? "study-published" :
    prepared.some(Boolean) ? "study-partial" : "study-queued";
  redirect(route + "?result=" + result);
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
    const pendingStudyCount = choices.filter(choice => choice?.study_pending).length;
    const missingStudyCount = choices.filter(choice => choice && !choice.study_ready).length;
    const listeningCurrent = complete && units.every((unit, i) => unit.published === choices[i]?.version);
    const publishLabel = listeningCurrent && pendingStudyCount
      ? "補發已備妥的查經資料"
      : pendingStudyCount ? "發布聆聽與已備妥的查經資料"
        : version ? "發布此單元的聆聽頁" : "發布系列聆聽頁";
    const request = JSON.stringify({ series: group.id, whole: !version,
      selected: Object.fromEntries(units.map((u, i) => [u.id, choices[i]?.version])),
      previous: Object.fromEntries(units.map(u => [u.id, u.published])),
      study: Object.fromEntries(units.map((u, i) => [u.id, choices[i]?.study_input ?? null])) });
    return <details key={group.id} className={version ? "ml-auto rounded border bg-white px-3 py-1.5 text-sm" : "rounded-lg border bg-white p-4"}>
      <summary className="cursor-pointer font-semibold">{version ? "" : group.title + " · " + units.length + " 個單元 · "}{current ? "聆聽已發布" : "發布設定"}</summary>
      <ul className="my-3 space-y-1">{units.map((u, i) => <li key={u.id}>
        {u.passage} · {choices[i]?.title ?? "請從單元預覽選擇發布版本"}
        {choices[i]?.study_automatic && !choices[i]?.study_pending
          ? <span className="ml-2 text-amber-900">
            {studyLabels[choices[i]!.study_automatic!.status] ?? "查經資料準備中"}
            {choices[i]!.study_automatic!.detail && ` · ${choices[i]!.study_automatic!.detail}`}
          </span>
          : choices[i] && (choices[i]?.study_ready
          ? <span className="ml-2 text-green-800">{choices[i]?.study_pending ? "查經資料已備妥" : "查經資料已發布"}</span>
          : <span className="ml-2 text-amber-900">尚無已核對的查經資料</span>)}
        {u.published && choices[i]?.version === u.published && <Link prefetch={false} className="ml-2 underline"
          href={publicChapter(choices[i]!.chapter, choices[i]!.source)}>查看公開章頁</Link>}
      </li>)}</ul>
      {complete && !current && <form action={publish.bind(null, request)}>
        {missingStudyCount > 0 && <p className="mb-2 text-sm text-amber-900">
          {missingStudyCount} 個單元尚無已核對的查經資料。聆聽發布成功後會自動接續準備。
        </p>}
        <button className="rounded bg-amber-900 px-4 py-2 text-white">{publishLabel}</button>
      </form>}
    </details>;
  });
}
