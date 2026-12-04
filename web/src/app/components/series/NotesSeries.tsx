import Link from "next/link";
import { fetchNotesToManuscriptSeries } from "@/app/resources/notes_to_manuscript_series/data";

/** Reuse the notes catalog and its existing final.md reader. */
export async function NotesSeries() {
  let seriesList;
  try {
    seriesList = await fetchNotesToManuscriptSeries();
  } catch {
    return (
      <p className="rounded-2xl border border-stone-200 bg-white p-5 text-stone-700" role="status">
        釋經筆記清單暫時無法讀取，請稍後重新整理。
      </p>
    );
  }

  const matthewSeries = seriesList.filter(
    (series) => series.project_type === "sermon_note" && /[馬马]太福音/.test(series.title),
  );
  if (!matthewSeries.length) return null;

  return (
    <section aria-label="馬太福音釋經筆記" className="overflow-hidden rounded-2xl border border-stone-200 bg-white">
      {matthewSeries.map((series) => (
        <Link
          key={series.id}
          href={`/resources/notes_to_manuscript_series/${encodeURIComponent(series.id)}?view=manuscript`}
          className="flex flex-col gap-2 border-t border-stone-100 px-5 py-4 first:border-t-0 hover:bg-stone-50 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-amber-700"
        >
          <span className="flex flex-wrap items-baseline justify-between gap-3">
            <span className="font-semibold text-stone-900">馬太福音釋經筆記</span>
            <span className="text-sm text-stone-600">
              {series.project_count} 份母本 · {series.available_project_count} 份可閱讀
            </span>
          </span>
          <span className="text-sm text-stone-600">列出全部母本，點選閱讀編輯後的全文。</span>
        </Link>
      ))}
    </section>
  );
}
