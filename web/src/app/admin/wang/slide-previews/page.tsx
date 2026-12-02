import { readdir, readFile, realpath } from "node:fs/promises";
import path from "node:path";
import Link from "next/link";
import { getServerSession } from "next-auth";
import { notFound, redirect } from "next/navigation";
import { authConfig } from "@/app/utils/auth";
import { hasEditorAccess } from "@/app/utils/roles";
import ChapterListener, { type ListeningIndex } from "@/app/resources/wang-repository/audio/ChapterListener";
import { canPublish, Publication } from "./publication";
import ChapterPicker from "./ChapterPicker";

export const dynamic = "force-dynamic";

const route = "/admin/wang/slide-previews";
const versionPattern = /^[a-f0-9]{64}$/;

type Preview = {
  chapter: string;
  chapter_label: string;
  sub_unit: string;
  title: string;
  source: string;
  version: string;
  playback: ListeningIndex;
};

async function loadPreviews() {
  if (!process.env.DATA_BASE_DIR) throw new Error("Slide preview storage is unavailable");
  const data = await realpath(process.env.DATA_BASE_DIR);
  const root = path.resolve(data, "..", "..", "wang-slide-previews");
  const entries = await readdir(root, { withFileTypes: true }).catch((error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return [];
    throw error;
  });
  return Promise.all(entries.filter(entry => entry.isFile() && versionPattern.test(path.basename(entry.name, ".json"))
      && entry.name.endsWith(".json")).map(async entry => {
    const preview: Preview = JSON.parse(await readFile(path.join(root, entry.name), "utf8"));
    if (`${preview.version}.json` !== entry.name) throw new Error("Slide preview version does not match its file");
    return preview;
  }));
}

export default async function SlidePreviews({ searchParams }: {
  searchParams: Promise<{ chapter?: string; version?: string; result?: string }>;
}) {
  const session = await getServerSession(authConfig);
  if (!session) redirect(`/api/auth/signin?callbackUrl=${encodeURIComponent(route)}`);
  if (!hasEditorAccess(session.user?.role)) notFound();

  const params = await searchParams;
  const previews = await loadPreviews();
  const selected = params.version && previews.find(preview => preview.version === params.version);
  if (params.version) {
    if (!selected) notFound();
    return <ChapterListener
      reviewActions={canPublish(session.user?.role) && <Publication version={selected.version} />}
      key={selected.version}
      passage={selected.chapter}
      title={selected.chapter_label}
      source={selected.source}
      backHref={`${route}?chapter=${encodeURIComponent(selected.chapter)}#preview-${selected.version}`}
      unitPreview
      reviewPreview={{ version: selected.version, index: selected.playback }}
    />;
  }

  const chapters = [...new Map(previews.map(preview => [preview.chapter, preview.chapter_label])).entries()]
    .sort(([left], [right]) => left.localeCompare(right, undefined, { numeric: true }));
  const chapter = chapters.some(([id]) => id === params.chapter) ? params.chapter : chapters[0]?.[0];
  // Unit order (U02, U03, … U10), not file order; the newest version of a unit goes first.
  const units = previews.filter(preview => preview.chapter === chapter).sort((left, right) =>
    left.sub_unit.localeCompare(right.sub_unit, undefined, { numeric: true })
    || right.version.localeCompare(left.version));
  return (
    <section className="mx-auto max-w-4xl space-y-5 px-3 sm:px-5">
      <h1 className="text-2xl font-semibold">單元投影片審閱</h1>
      {params.result === "study-published" && <p role="status">聆聽頁與查經資料已發布。</p>}
      {params.result === "study-partial" && <p role="status">聆聽頁和已備妥的查經資料已發布。其餘查經資料備妥後可補發。</p>}
      {params.result === "listening-only" && <p role="status">聆聽頁已發布。查經資料備妥後可補發。</p>}
      {params.result === "study-sections-required" && <p role="alert">請先核對全章的查經經段目錄，再發布查經資料。</p>}
      {params.result === "failed" && <p role="alert">發布失敗，請核對目前的預覽版本與剪輯音檔。</p>}
      {canPublish(session.user?.role) && <Publication />}
      {chapters.length > 1 && <ChapterPicker chapters={chapters} selected={chapter ?? ""} />}
      {chapters.length === 1 && <p className="text-stone-600">{chapters[0][1]}</p>}
      {!units.length && <p className="text-stone-600">目前沒有待發布的投影片預覽。</p>}
      <ul className="space-y-3">
        {units.map(unit => (
          <li key={unit.version} id={`preview-${unit.version}`}
            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-stone-200 bg-white p-4">
            <div>
              <p className="text-sm text-stone-600">{unit.source} · {unit.sub_unit} · 版本 {unit.version.slice(0, 8)}</p>
              <h2 className="font-semibold">{unit.title}</h2>
            </div>
            <Link prefetch={false} className="inline-flex min-h-11 items-center rounded-md bg-amber-900 px-4 font-semibold text-white"
              href={`${route}?chapter=${encodeURIComponent(unit.chapter)}&version=${unit.version}`}>預覽投影片</Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
