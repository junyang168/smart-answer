"use client";

import { useRouter } from "next/navigation";

export default function ChapterPicker({ chapters, selected }: {
  chapters: [string, string][];
  selected: string;
}) {
  const router = useRouter();
  return (
    <label className="flex flex-wrap items-center gap-2">
      章別
      <select className="min-h-11 rounded-md border border-stone-300 bg-white px-3" value={selected}
        onChange={event => router.push(`?chapter=${encodeURIComponent(event.target.value)}`)}>
        {chapters.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
    </label>
  );
}
