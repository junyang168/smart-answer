"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import ChapterListener, { type ListeningIndex } from "../../../../audio/ChapterListener";

type PlaybackResponse = {
  slug: string;
  series_title: string;
  unit_id: string;
  title: string;
  passage: string;
  source: string;
  version: string;
  index: ListeningIndex;
};

/** 確認跳轉時間落在可見播放段內；若因剪輯或邊界略有偏差，則貼齊最接近的可見起點，避免播放器報錯。 */
function resolveSafeSeek(
  index: ListeningIndex,
  recording: string | null,
  rawAt: string | null,
): { section?: string; recording?: string; time?: number } {
  if (!recording || !rawAt) return {};
  const at = Number(rawAt);
  if (!Number.isFinite(at)) return {};

  type Candidate = { section: string; source: string; start: number; end: number };
  const visibleStretches: Candidate[] = [];
  for (const sec of index.sections ?? []) {
    for (const sermon of sec.sermons ?? []) {
      if (sermon.source_id !== recording) continue;
      for (const st of sermon.stretches ?? []) {
        if (st.left_out) continue;
        visibleStretches.push({ section: sec.passage, source: sermon.source_id, start: st.start, end: st.end });
      }
    }
  }
  if (visibleStretches.length === 0) return {};

  const exact = visibleStretches.find((c) => c.start <= at && at < c.end);
  if (exact) {
    return { section: exact.section, recording: exact.source, time: at };
  }

  // 若錨點剛好落在剪去片段或段首數秒前，貼齊最接近的後續可見段起點
  const next = visibleStretches
    .filter((c) => c.start >= at)
    .sort((a, b) => a.start - b.start)[0];
  if (next) {
    return { section: next.section, recording: next.source, time: next.start };
  }
  const fallback = visibleStretches[0];
  return { section: fallback.section, recording: fallback.source, time: fallback.start };
}

export default function TopicUnitListenPage() {
  return (
    <Suspense fallback={null}>
      <TopicUnitListen />
    </Suspense>
  );
}

function TopicUnitListen() {
  const routeParams = useParams();
  const searchParams = useSearchParams();
  const slug = String(routeParams?.slug ?? "");
  const unitId = String(routeParams?.unitId ?? "");

  const [data, setData] = useState<PlaybackResponse | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!slug || !unitId) return;
    fetch(
      `/api/public/topics/${encodeURIComponent(slug)}/units/${encodeURIComponent(unitId)}/playback`,
      { cache: "no-store" },
    )
      .then((res) => (res.ok ? res.json() : Promise.reject(res.status)))
      .then(setData)
      .catch(() => setError("讀取這個專題單元的同步 PPT 失敗。"));
  }, [slug, unitId]);

  const reviewPreview = useMemo(
    () => (data ? { version: data.version, index: data.index } : undefined),
    [data],
  );

  const safeSeek = useMemo(
    () =>
      data
        ? resolveSafeSeek(data.index, searchParams.get("recording"), searchParams.get("at"))
        : {},
    [data, searchParams],
  );

  const backHref = `/resources/wang-repository/topics/${encodeURIComponent(slug)}`;

  if (error) {
    return (
      <main className="mx-auto max-w-4xl space-y-4 px-5 py-16">
        <p className="text-rose-800">{error}</p>
        <Link href={backHref} className="text-sm text-amber-900 underline">
          回到專題導覽
        </Link>
      </main>
    );
  }

  if (!data || !reviewPreview) {
    return (
      <main className="mx-auto max-w-4xl px-5 py-16">
        <p className="text-stone-600" role="status">
          正在載入同步投影片與教授原聲…
        </p>
      </main>
    );
  }

  return (
    <ChapterListener
      passage={`topic-${data.slug}-${data.unit_id}`}
      title={`${data.series_title} · ${data.unit_id} ${data.title}`}
      source={data.source || data.series_title}
      backHref={backHref}
      backLabel={`回到「${data.series_title}」導覽`}
      initialSection={safeSeek.section}
      initialRecording={safeSeek.recording}
      initialTime={safeSeek.time}
      reviewPreview={reviewPreview}
    />
  );
}
