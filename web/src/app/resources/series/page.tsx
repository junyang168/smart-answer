// app/resources/series/page.tsx
import { Breadcrumb } from '@/app/components/common/Breadcrumb';
import { requireSermonEditing } from '@/app/utils/requireSermonEditing';
import { SeriesBrowser } from '@/app/components/series/SeriesBrowser';
import { NotesSeries } from '@/app/components/series/NotesSeries';
import { Suspense } from 'react';

// 同工的編輯入口：每個系列的校對進度（負責人 2026-11-06）。普通信眾從講論文庫找講道。
export default async function AllSeriesPage() {
  await requireSermonEditing();
  const breadcrumbLinks = [
    { name: '首頁', href: '/' },
    { name: '聖經學習資源', href: '/resources' },
    { name: '講道校對與編輯', href: '/resources/sermons' },
    { name: '講道系列' },
  ];

  return (
    <div className="min-h-screen bg-stone-50">
      <div className="container mx-auto max-w-5xl px-6 py-12">
        <Breadcrumb links={breadcrumbLinks} />
        <header className="mb-8">
          <h1 className="text-3xl font-bold text-stone-950">講道系列</h1>
          <p className="mt-2 text-stone-600">各系列的編輯進度與釋經筆記。點選筆記系列閱讀母本，或查看講道的認領人與發佈情況。</p>
        </header>
        <div className="mb-6">
          <Suspense fallback={<p className="text-stone-600" role="status">正在讀取釋經筆記…</p>}>
            <NotesSeries />
          </Suspense>
        </div>
          <Suspense fallback={null}>
            <SeriesBrowser />
          </Suspense>
      </div>
    </div>
  );
}
