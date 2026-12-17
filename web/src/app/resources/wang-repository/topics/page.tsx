"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

type TopicSummary = {
  slug: string;
  series_id: string;
  title: string;
  group_id: string;
  group_label: string;
  featured: boolean;
  unit_count: number;
  theme_count: number;
  sample_questions: string[];
};

type TopicGroup = {
  id: string;
  label: string;
  description: string;
  topics: TopicSummary[];
};

export default function TopicsIndexPage() {
  const [groups, setGroups] = useState<TopicGroup[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    fetch("/api/public/topics", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : Promise.reject(res.status)))
      .then((data) => setGroups(data.groups ?? []))
      .catch(() => setError("讀取專題清單失敗。"));
  }, []);

  return (
    <main className="min-h-screen bg-stone-50">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-5 py-8 sm:px-8 sm:py-14">
        <header className="flex flex-col gap-3 border-b border-stone-200 pb-6">
          <nav aria-label="麵包屑" className="flex items-center gap-2 text-sm text-stone-500">
            <Link href="/resources/wang-repository" className="hover:text-amber-900 hover:underline">
              王守仁教授聖經講論文庫
            </Link>
            <span aria-hidden="true">/</span>
            <span className="text-stone-800">專題講論導覽</span>
          </nav>
          <h1 className="font-serif text-3xl font-bold leading-tight text-stone-950 sm:text-4xl">
            專題講論導覽
          </h1>
          <p className="max-w-2xl text-base leading-relaxed text-stone-600">
            先用 10 秒看清每個專題的核心問題與教授總答，展開細看辨析與論證脈絡，再一鍵跳進同步投影片與教授原聲。
          </p>
        </header>

        {error && <p className="text-rose-800">{error}</p>}
        {!groups && !error && (
          <p className="text-stone-600" role="status">
            正在讀取專題清單…
          </p>
        )}

        {groups?.map((group) => (
          <section key={group.id} aria-labelledby={`group-${group.id}`} className="space-y-4">
            <div className="space-y-1">
              <h2 id={`group-${group.id}`} className="font-serif text-2xl font-bold text-stone-900">
                {group.label}
              </h2>
              <p className="text-sm text-stone-600">{group.description}</p>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              {group.topics.map((topic) => (
                <Link
                  key={topic.slug}
                  href={`/resources/wang-repository/topics/${topic.slug}`}
                  className={`group flex flex-col justify-between gap-4 rounded-2xl border bg-white p-5 transition hover:border-amber-700 hover:shadow-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-amber-700 ${
                    topic.featured ? "border-amber-300 ring-1 ring-amber-200/70" : "border-stone-200"
                  }`}
                >
                  <div className="space-y-3">
                    <div className="flex items-start justify-between gap-3">
                      <h3 className="font-serif text-xl font-bold leading-snug text-stone-950 group-hover:text-amber-900">
                        {topic.title}
                      </h3>
                      {topic.featured && (
                        <span className="shrink-0 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-900">
                          推薦樣板
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap gap-2 text-xs text-stone-600">
                      <span className="rounded-md bg-stone-100 px-2 py-1">
                        {topic.theme_count} 個核心問題
                      </span>
                      <span className="rounded-md bg-stone-100 px-2 py-1">
                        {topic.unit_count} 個講論單元・同步 PPT
                      </span>
                    </div>

                    {topic.sample_questions.length > 0 && (
                      <ul className="space-y-1.5 border-t border-stone-100 pt-3 text-sm text-stone-700">
                        {topic.sample_questions.map((q, idx) => (
                          <li key={idx} className="flex items-start gap-2 leading-snug">
                            <span className="mt-0.5 text-xs text-amber-800">Q</span>
                            <span className="line-clamp-2">{q}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div className="flex items-center justify-end text-sm font-medium text-amber-900">
                    進入三級導覽
                    <span aria-hidden="true" className="ml-1 transition-transform group-hover:translate-x-0.5">
                      →
                    </span>
                  </div>
                </Link>
              ))}
            </div>
          </section>
        ))}
      </div>
    </main>
  );
}
