"use client";

import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import ReadingDeckViewer, { type ReadingDeckPayload } from "./ReadingDeckViewer";

export default function ReadingDeckPage() {
  return (
    <Suspense fallback={null}>
      <ReadingDeckLoader />
    </Suspense>
  );
}

function ReadingDeckLoader() {
  const routeParams = useParams();
  const series = String(routeParams?.series ?? "");
  const params = useSearchParams();
  const [deck, setDeck] = useState<ReadingDeckPayload | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!series) return;
    fetch(`/api/public/repository/reading-decks/${encodeURIComponent(series)}`, {
      cache: "no-store",
    })
      .then((res) => (res.ok ? res.json() : Promise.reject(res.status)))
      .then(setDeck)
      .catch(() => setError("找不到這份圖文精讀簡報。"));
  }, [series]);

  const from = params.get("from") || "";
  const studyBook = params.get("studyBook") || "matthew";
  const studyChapter = params.get("studyChapter") || "1";
  const backHref =
    from === "study"
      ? `/resources/scripture-study#chapter/${encodeURIComponent(studyBook)}/${encodeURIComponent(studyChapter)}`
      : from === "notes"
        ? `/resources/wang-repository/books/mat?source=${encodeURIComponent("教授釋經筆記")}`
        : "/resources/wang-repository";
  const backLabel =
    from === "study"
      ? "回到查經章節"
      : from === "notes"
        ? "返回馬太福音釋經課"
        : "回到講論文庫";

  const rawSlide = Number(params.get("slide") ?? "1");
  const initialSlide = Number.isFinite(rawSlide) && rawSlide >= 1 ? rawSlide - 1 : 0;

  if (error) {
    return (
      <main className="mx-auto max-w-3xl px-5 py-16 text-rose-800">
        <p>{error}</p>
      </main>
    );
  }

  if (!deck) {
    return (
      <main className="mx-auto max-w-3xl px-5 py-16 text-stone-600" role="status">
        正在載入圖文精讀…
      </main>
    );
  }

  return (
    <ReadingDeckViewer
      deck={deck}
      initialSlide={initialSlide}
      backHref={backHref}
      backLabel={backLabel}
    />
  );
}
