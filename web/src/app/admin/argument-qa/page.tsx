"use client";

import { useEffect, useMemo, useState } from "react";

type Preset = {
  id: string;
  dimension: string;
  question: string;
  expected_status: string;
};

type CitedItem = {
  text: string;
  citations: string[];
};

type UnitCard = {
  unit_key: string;
  conclusions: CitedItem[];
  evidence: CitedItem[];
  qualifiers: CitedItem[];
  opposed_positions: CitedItem[];
};

type SourceFragment = {
  fragment_id: string;
  source_id: string;
  paragraph_key?: string | null;
  verbatim_excerpt: string;
};

type BundleUnit = {
  unit_key: string;
  unit_title?: string | null;
  primary_passage?: string | null;
  secondary_passages?: string[];
  passage_match_role: string;
  review_status: string;
  relevance_rank: number;
  anchor_node_ids: string[];
  core_node_ids: string[];
  context_node_ids: string[];
  claims: { object_id: string; text: string }[];
  questions: { object_id: string; text: string; answer_state?: string }[];
  evidence_steps: { object_id: string; text: string }[];
  observations: { object_id: string; text: string }[];
  opposed_positions: { object_id: string; text: string }[];
  source_fragments: SourceFragment[];
};

type QAResponse = {
  question: string;
  model: string;
  bundle_id: string;
  bundle_sha256: string;
  answer_status: "answered" | "partial" | "unanswered" | "insufficient_evidence";
  status_reason: string;
  d3_passed: boolean;
  d3_attempts: number;
  d3_fallback: boolean;
  d3_violations: string[];
  structured_answer: {
    editorial_guide: string;
    boundary_note: string;
    unit_cards: UnitCard[];
  };
  markdown: string;
  bundle: {
    access_scope: string;
    units: BundleUnit[];
    overflow_units: { unit_key: string; unit_title?: string | null; primary_passage?: string | null }[];
  };
};

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  answered: { label: "現有資料足以回答", cls: "bg-emerald-100 text-emerald-900 border-emerald-300" },
  partial: { label: "現有資料只能部分回答", cls: "bg-amber-100 text-amber-900 border-amber-300" },
  unanswered: { label: "現有語料未回答（open）", cls: "bg-slate-200 text-slate-900 border-slate-300" },
  insufficient_evidence: { label: "現有語料未涵蓋", cls: "bg-rose-100 text-rose-900 border-rose-300" },
};

const ROLE_LABEL: Record<string, string> = {
  primary_exegesis: "主講釋經",
  secondary_passage: "重點對照經文",
  incidental_citation: "其他講道中的順帶引用佐證",
  topic_only: "主題論證",
};

function localId(objectId: string): string {
  const idx = objectId.lastIndexOf("-");
  return idx >= 0 ? objectId.slice(idx + 1) : objectId;
}

export default function ArgumentQAPage() {
  const [question, setQuestion] = useState("教授是如何解釋馬太福音 11 章 12 節的？");
  const [scope, setScope] = useState<"internal" | "public">("internal");
  const [mode, setMode] = useState<"gpt-6.2-sol" | "gemini-2.5-flash" | "extractive">("gpt-6.2-sol");
  const [presets, setPresets] = useState<Preset[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<QAResponse | null>(null);
  const [showBundleJson, setShowBundleJson] = useState(false);

  useEffect(() => {
    fetch("/api/admin/argument-layer/qa/presets", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : { presets: [] }))
      .then((d) => setPresets(d.presets ?? []))
      .catch(() => setPresets([]));
  }, []);

  const unitMap = useMemo(() => {
    const map = new Map<string, BundleUnit>();
    for (const u of result?.bundle?.units ?? []) {
      map.set(u.unit_key, u);
    }
    return map;
  }, [result]);

  async function runQuery(qText?: string) {
    const target = (qText ?? question).trim();
    if (!target) return;
    if (qText !== undefined) setQuestion(qText);
    setLoading(true);
    setError(null);
    try {
      const resp = await fetch("/api/admin/argument-layer/qa", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        cache: "no-store",
        body: JSON.stringify({ question: target, access_scope: scope, mode }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(typeof err.detail === "string" ? err.detail : `HTTP ${resp.status}`);
      }
      const data: QAResponse = await resp.json();
      setResult(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "查詢失敗");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="mx-auto max-w-6xl px-4 py-8 text-slate-900">
      <header className="mb-6 border-b border-slate-200 pb-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Argument Layer 搜索與忠實問答（內部測試台）</h1>
            <p className="mt-1 text-sm text-slate-600">
              WKP-F07 (#862)：三路混合召回 → 有向論證閉包 → AnswerEvidenceBundle → D3 機械驗票
            </p>
          </div>
          <span className="rounded-full border border-amber-300 bg-amber-50 px-3 py-1 text-xs font-medium text-amber-900">
            Internal Eval Workbench
          </span>
        </div>
      </header>

      <section className="mb-6 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void runQuery();
          }}
          className="space-y-3"
        >
          <div className="flex flex-col gap-3 sm:flex-row">
            <input
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="輸入中文問題或聖經章節（例如：太 11:12、教授如何看因信成義…）"
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-base focus:border-blue-600 focus:outline-none"
            />
            <button
              type="submit"
              disabled={loading}
              className="rounded-lg bg-blue-700 px-5 py-2 font-semibold text-white hover:bg-blue-800 disabled:opacity-50"
            >
              {loading ? "檢索與驗票中…" : "執行問答"}
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-4 text-sm text-slate-700">
            <label className="flex items-center gap-1.5">
              <span>合成模式：</span>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as typeof mode)}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="gpt-6.2-sol">gpt-6.2-sol（預設）</option>
                <option value="gemini-2.5-flash">gemini-2.5-flash</option>
                <option value="extractive">純結構化抽取（不叫模型）</option>
              </select>
            </label>

            <label className="flex items-center gap-1.5">
              <span>權限範圍：</span>
              <select
                value={scope}
                onChange={(e) => setScope(e.target.value as typeof scope)}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="internal">internal（含 candidate）</option>
                <option value="public">public（僅 approved）</option>
              </select>
            </label>
          </div>
        </form>

        {presets.length > 0 && (
          <div className="mt-4 border-t border-slate-100 pt-3">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
              預設測試題（含純章節輸入與 20 題 Eval Key）
            </p>
            <div className="flex flex-wrap gap-1.5">
              {presets.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => void runQuery(p.question)}
                  title={`${p.dimension} (預期: ${p.expected_status})`}
                  className="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-left text-xs text-slate-700 hover:border-blue-400 hover:bg-blue-50"
                >
                  <span className="font-semibold text-blue-800">{p.id}</span>{" "}
                  <span>{p.question.length > 26 ? `${p.question.slice(0, 26)}…` : p.question}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </section>

      {error && (
        <div className="mb-6 rounded-lg border border-rose-300 bg-rose-50 p-4 text-sm text-rose-900">
          執行錯誤：{error}
        </div>
      )}

      {result && (
        <div className="space-y-6">
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <span
                className={`rounded-full border px-3 py-1 text-xs font-semibold ${
                  STATUS_BADGE[result.answer_status]?.cls ?? "bg-slate-100"
                }`}
              >
                {STATUS_BADGE[result.answer_status]?.label ?? result.answer_status}
              </span>
              <span className="rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-700">
                模型：{result.model}
              </span>
              <span
                className={`rounded-full border px-3 py-1 text-xs font-medium ${
                  result.d3_fallback
                    ? "border-amber-300 bg-amber-50 text-amber-900"
                    : result.d3_passed
                      ? "border-emerald-300 bg-emerald-50 text-emerald-900"
                      : "border-rose-300 bg-rose-50 text-rose-900"
                }`}
              >
                D3 機械驗票：
                {result.d3_attempts === 0
                  ? "確定性路徑（未呼叫模型）"
                  : result.d3_fallback
                    ? "觸發 Extractive Fallback"
                    : result.d3_attempts === 1
                      ? "首輪一次通過"
                      : "重試 1 次後通過"}
              </span>
              <span className="ml-auto font-mono text-xs text-slate-500">{result.bundle_id}</span>
            </div>

            {result.structured_answer.editorial_guide && (
              <div className="mb-3 rounded-lg bg-slate-50 p-3 text-sm leading-relaxed text-slate-800">
                <span className="font-semibold text-slate-900">編輯導引：</span>
                {result.structured_answer.editorial_guide}
              </div>
            )}

            {result.structured_answer.boundary_note && (
              <div className="rounded-lg border-l-4 border-amber-500 bg-amber-50/70 p-3 text-sm leading-relaxed text-amber-950">
                <span className="font-semibold">回答邊界：</span>
                {result.structured_answer.boundary_note}
              </div>
            )}
          </section>

          {result.structured_answer.unit_cards.map((card) => {
            const u = unitMap.get(card.unit_key);
            const nodeTextByLocal = new Map<string, string>();
            if (u) {
              for (const list of [u.claims, u.questions, u.evidence_steps, u.observations, u.opposed_positions]) {
                for (const item of list) nodeTextByLocal.set(localId(item.object_id), item.text);
              }
            }
            return (
              <section key={card.unit_key} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
                <div className="mb-4 flex flex-wrap items-center gap-2 border-b border-slate-100 pb-3">
                  <h2 className="text-lg font-bold text-slate-900">
                    {card.unit_key}
                    {u?.unit_title ? ` — ${u.unit_title}` : ""}
                  </h2>
                  {u && (
                    <>
                      <span className="rounded bg-blue-50 px-2 py-0.5 text-xs font-medium text-blue-900">
                        {ROLE_LABEL[u.passage_match_role] ?? u.passage_match_role}
                      </span>
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700">
                        主講經文：{u.primary_passage || "無特定主解經文"}
                      </span>
                      <span className="rounded bg-amber-50 px-2 py-0.5 text-xs text-amber-800">
                        狀態：{u.review_status}
                      </span>
                    </>
                  )}
                </div>

                <div className="space-y-4 text-sm">
                  {(
                    [
                      ["結論主張", card.conclusions, "border-blue-600 bg-blue-50/30"],
                      ["論據與觀察", card.evidence, "border-slate-300 bg-slate-50/50"],
                      ["限定條件（qualifies）", card.qualifiers, "border-amber-500 bg-amber-50/40"],
                      ["教授反駁的外方立場（external_position）", card.opposed_positions, "border-rose-400 bg-rose-50/40"],
                    ] as const
                  ).map(([title, items, boxCls]) =>
                    items.length > 0 ? (
                      <div key={title} className={`rounded-lg border-l-4 p-3 ${boxCls}`}>
                        <h3 className="mb-2 font-semibold text-slate-900">{title}</h3>
                        <ul className="space-y-2">
                          {items.map((it, idx) => (
                            <li key={idx} className="leading-relaxed text-slate-800">
                              <span>{it.text}</span>{" "}
                              <span className="inline-flex flex-wrap gap-1 align-middle">
                                {it.citations.map((cid) => (
                                  <span
                                    key={cid}
                                    title={nodeTextByLocal.get(cid) ?? cid}
                                    className="cursor-help rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-white"
                                  >
                                    {cid}
                                  </span>
                                ))}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null
                  )}
                </div>

                {u && u.source_fragments.length > 0 && (
                  <details className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <summary className="cursor-pointer text-xs font-semibold text-slate-700">
                      展開原始逐字片段（{u.source_fragments.length} 段）
                    </summary>
                    <div className="mt-3 space-y-2">
                      {u.source_fragments.map((f) => (
                        <div key={f.fragment_id} className="rounded border border-slate-200 bg-white p-2.5 text-xs">
                          <div className="mb-1 font-mono text-slate-500">
                            {f.source_id} · {f.paragraph_key} · {localId(f.fragment_id)}
                          </div>
                          <p className="leading-relaxed text-slate-800">{f.verbatim_excerpt}</p>
                        </div>
                      ))}
                    </div>
                  </details>
                )}
              </section>
            );
          })}

          {result.bundle.overflow_units.length > 0 && (
            <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs text-slate-700">
              <span className="font-semibold">其他相關單元索引：</span>
              {result.bundle.overflow_units
                .map((o) => `${o.unit_key}${o.unit_title ? `（${o.unit_title}）` : ""}`)
                .join("、")}
            </section>
          )}

          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => setShowBundleJson((v) => !v)}
              className="text-xs text-slate-500 underline hover:text-slate-800"
            >
              {showBundleJson ? "隱藏 AnswerEvidenceBundle JSON" : "檢視 AnswerEvidenceBundle JSON"}
            </button>
          </div>

          {showBundleJson && (
            <pre className="max-h-96 overflow-auto rounded-xl bg-slate-900 p-4 text-xs text-slate-100">
              {JSON.stringify(result.bundle, null, 2)}
            </pre>
          )}
        </div>
      )}
    </main>
  );
}
