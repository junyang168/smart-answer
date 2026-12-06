"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2, AlertTriangle } from "lucide-react";

type UnitRow = {
  unit_id: string;
  title: string;
  passage: string;
  chars: number;
  cross_lecture: boolean;
  lectures: string[];
  ready: boolean;
  loaded_in_db?: boolean;
  node_count: number;
  edge_count: number;
  claim_count: number;
  fidelity: { faithful: number; total: number; changed: number; added: number } | null;
  roundtrip: { core_covered: number; core_total: number; distortions: number; omissions: number } | null;
  ruling: { verdict: "approved" | "needs_revision"; note: string; at: string } | null;
};

type Words = { text: string; lecture: string; start_ms: number | null; unit: string | null };
type SeriesEdge = {
  from_id: string;
  to_id: string;
  relation: string;
  reason: string;
  attribution: "explicit" | "editorial";
  words: Words[];
  unit: string | null;
  statement: string;
  check: { verdict: "holds" | "weak" | "wrong"; detail: string; judge: string } | null;
};
type SeriesArgument = {
  status: string;
  question: { statement: string; existing_claim: string; words: Words[] };
  nodes: Record<string, { statement: string; kind: "answer" | "refutation"; existing_claim: string; words: Words[] }>;
  edges: SeriesEdge[];
  stale_units: string[];
  verified: boolean;
  store?: { change_set_id: string | null; matches_file: boolean; error?: boolean };
  theme?: { id: string; source: "unit_question" | "his_words" | "editorial"; ref: string; units: string[];
            parts: { id: string; question: string; units: string[] }[] } | null;
};

type SlidesUnitStatus = {
  status: "pending" | "running" | "passed" | "staged" | "stage_blocked" | "needs_attention";
  preview_version: string | null;
  published_version: string | null;
  run_dir: string | null;
  error: string | null;
  study_status?: string | null;
  study_detail?: string | null;
};

type SlidesPipeline = {
  series_id: string;
  status: "not_approved" | "queued" | "running" | "completed" | "stage_blocked" | "needs_attention" | "published";
  approved_by: string | null;
  approved_at: string | null;
  argument_changed: boolean;
  unit_count: number;
  passed_count: number;
  staged_count: number;
  published_count: number;
  stage_blocked_count: number;
  needs_attention_count: number;
  study_ready_count?: number;
  study_pending_count?: number;
  study_review_required_count?: number;
  error: string | null;
  units: Record<string, SlidesUnitStatus>;
};

type SeriesDetail = {
  id: string;
  title: string;
  lectures: { lecture: string; label: string; title: string }[];
  units: UnitRow[];
  non_argument_shells: { pk: string; reason: string }[];
  series_argument: SeriesArgument | null;
  theme_arguments?: SeriesArgument[];
  slides_pipeline?: SlidesPipeline | null;
};

function clock(ms: number | null) {
  if (ms == null) return "";
  const t = Math.floor(ms / 1000);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

function HisWords({ words }: { words: Words[] }) {
  if (!words.length) return null;
  return (
    <details className="mt-1 text-xs text-slate-500">
      <summary className="cursor-pointer select-none">他的原話</summary>
      <ul className="mt-1 space-y-1 border-l-2 border-slate-200 pl-3">
        {words.map((w, i) => (
          <li key={i}>
            <span className="text-slate-400">{w.lecture} {clock(w.start_ms)}</span> {w.text}
          </li>
        ))}
      </ul>
    </details>
  );
}

function ClaimLink({ seriesId, claimRef, unitNo }: { seriesId: string; claimRef: string; unitNo: Record<string, number> }) {
  const [unit, local] = claimRef.split("/");
  return (
    <Link prefetch={false}
      href={`/admin/wang/series/${encodeURIComponent(seriesId)}/${encodeURIComponent(unit)}?node=${encodeURIComponent(local)}`}
      className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-xs font-medium text-slate-600 hover:bg-slate-200"
    >
      單元 {unitNo[unit] ?? unit} · {local}
    </Link>
  );
}

function EdgeBadges({ e }: { e: SeriesEdge }) {
  return (
    <>
      <span className={`rounded px-1.5 py-0.5 text-xs ${e.attribution === "explicit" ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
        {e.attribution === "explicit" ? "他親口連的" : "編輯歸納"}
      </span>
      {e.check && e.check.verdict !== "holds" && (
        <span title={e.check.detail} className={`rounded px-1.5 py-0.5 text-xs ${e.check.verdict === "wrong" ? "bg-rose-50 text-rose-700" : "bg-amber-50 text-amber-800"}`}>
          核查：{e.check.verdict === "wrong" ? "不成立" : "偏弱"}
        </span>
      )}
    </>
  );
}

function SeriesNode({ id, arg, seriesId, unitNo, depth }: {
  id: string; arg: SeriesArgument; seriesId: string; unitNo: Record<string, number>; depth: number;
}) {
  const node = arg.nodes[id];
  const incoming = arg.edges.filter((e) => e.to_id === id);
  return (
    <div className={depth ? "mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3" : "mt-3"}>
      <div className="flex flex-wrap items-start gap-2">
        <span className={`shrink-0 rounded px-1.5 py-0.5 text-xs font-semibold ${node.kind === "answer" ? "bg-indigo-600 text-white" : "bg-amber-100 text-amber-900"}`}>
          {node.kind === "answer" ? "回答" : "反駁"}
        </span>
        <span className="min-w-0 flex-1 font-medium text-slate-900">{node.statement}</span>
        {node.existing_claim && <ClaimLink seriesId={seriesId} claimRef={node.existing_claim} unitNo={unitNo} />}
      </div>
      <HisWords words={node.words} />
      {incoming.length > 0 && (
        <ul className="mt-2 space-y-2">
          {incoming.map((e) =>
            arg.nodes[e.from_id] ? (
              <li key={e.from_id}>
                <SeriesNode id={e.from_id} arg={arg} seriesId={seriesId} unitNo={unitNo} depth={depth + 1} />
                <p className="mt-1 pl-3 text-xs text-slate-500">→ {e.reason} <EdgeBadges e={e} /></p>
              </li>
            ) : (
              <li key={e.from_id} className="rounded-lg border border-slate-200 bg-white p-2.5">
                <div className="flex flex-wrap items-start gap-2">
                  <ClaimLink seriesId={seriesId} claimRef={e.from_id} unitNo={unitNo} />
                  <span className="min-w-0 flex-1 text-sm text-slate-800">{e.statement}</span>
                </div>
                <p className="mt-1 text-xs text-slate-500">→ {e.reason} <EdgeBadges e={e} /></p>
                <HisWords words={e.words} />
              </li>
            ),
          )}
        </ul>
      )}
    </div>
  );
}

function SeriesArgumentPanel({ arg, seriesId, unitNo }: { arg: SeriesArgument; seriesId: string; unitNo: Record<string, number> }) {
  const answers = arg.edges.filter((e) => e.to_id === "Q" && arg.nodes[e.from_id]).map((e) => e.from_id);
  const checked = arg.edges.filter((e) => e.check).length;
  const flagged = arg.edges.filter((e) => e.check && e.check.verdict !== "holds").length;
  return (
    <section id={arg.theme ? `theme-${arg.theme.id}` : "series-argument"}
      className="mt-6 scroll-mt-4 rounded-xl border border-indigo-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-bold text-slate-900">{arg.theme ? "主題論證" : "整個系列的論證"}</h2>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {arg.store?.change_set_id && arg.store.matches_file ? (
            <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-700" title={arg.store.change_set_id}>已入庫（候選）</span>
          ) : arg.store?.change_set_id ? (
            <span className="rounded-full bg-amber-50 px-2.5 py-0.5 font-medium text-amber-800" title={arg.store.change_set_id}>入庫的是舊版</span>
          ) : (
            <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 font-medium text-indigo-700">待入庫</span>
          )}
          {arg.verified ? (
            <span className={`rounded-full px-2.5 py-0.5 ${flagged ? "bg-amber-50 text-amber-800" : "bg-emerald-50 text-emerald-700"}`}>
              關係核查 {checked - flagged}/{checked} 成立
            </span>
          ) : (
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-500">關係未核查</span>
          )}
          {arg.stale_units.length > 0 && (
            <span className="rounded-full bg-rose-50 px-2.5 py-0.5 font-medium text-rose-700">
              依據的單元已更新：{arg.stale_units.map((u) => `單元 ${unitNo[u] ?? u}`).join("、")}
            </span>
          )}
        </div>
      </div>
      {arg.theme ? (
        <p className="mt-1 text-xs text-slate-500">
          幾個單元共同回答的一個問題：{arg.theme.units.map((u) => `單元 ${unitNo[u] ?? u}`).join("、")}。
          問題{arg.theme.source === "editorial" ? "是編輯歸納的，不是他的原話" : "出自他在單元裡的話"}。點單元標籤可打開那一條 Claim。
        </p>
      ) : (
        <p className="mt-1 text-xs text-slate-500">跨單元的 Claim 與各單元 Claim 的連接。點單元標籤可打開那一條 Claim。</p>
      )}
      <div className="mt-3 rounded-lg bg-indigo-50 p-3">
        <div className="flex flex-wrap items-start gap-2">
          <span className="shrink-0 rounded bg-indigo-100 px-1.5 py-0.5 text-xs font-semibold text-indigo-800">問題</span>
          <span className="min-w-0 flex-1 font-semibold text-slate-900">{arg.question.statement}</span>
          {arg.question.existing_claim && <ClaimLink seriesId={seriesId} claimRef={arg.question.existing_claim} unitNo={unitNo} />}
        </div>
        <HisWords words={arg.question.words} />
      </div>
      {answers.map((id) => (
        <SeriesNode key={id} id={id} arg={arg} seriesId={seriesId} unitNo={unitNo} depth={0} />
      ))}
    </section>
  );
}

export default function SeriesDetailPage() {
  const params = useParams<{ seriesId: string }>();
  const seriesId = decodeURIComponent(params.seriesId);
  const [series, setSeries] = useState<SeriesDetail | null>(null);
  const [error, setError] = useState("");
  const [showShells, setShowShells] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approveError, setApproveError] = useState("");

  const loadSeries = () =>
    fetch(`/api/admin/lecture-argument/series/${encodeURIComponent(seriesId)}`, { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`讀取失敗（${r.status}）`))))
      .then(setSeries)
      .catch((e) => setError(String(e.message ?? e)));

  useEffect(() => {
    loadSeries();
  }, [seriesId]);

  const spStatus = series?.slides_pipeline?.status;
  useEffect(() => {
    if (spStatus !== "queued" && spStatus !== "running") return;
    const timer = setInterval(loadSeries, 10000);
    return () => clearInterval(timer);
  }, [spStatus, seriesId]);

  async function handleApproveSlides(retryFailedOnly = false) {
    setApproving(true);
    setApproveError("");
    try {
      const res = await fetch(
        `/api/admin/lecture-argument/series/${encodeURIComponent(seriesId)}/approve-slides`,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ retry_failed_only: retryFailedOnly }),
        },
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? `核准失敗（${res.status}）`);
      }
      setSeries((prev) => (prev ? { ...prev, slides_pipeline: data } : prev));
    } catch (e) {
      setApproveError(String((e as Error).message ?? e));
    } finally {
      setApproving(false);
    }
  }

  if (error) return <main className="mx-auto max-w-4xl px-4 py-6 text-rose-700">{error}</main>;
  if (!series) return <main className="mx-auto max-w-4xl px-4 py-6 text-slate-400">載入中…</main>;

  const allLoaded = series.units.length > 0 && series.units.every((u) => u.ready && u.loaded_in_db);
  const unreadyCount = series.units.filter((u) => !u.ready || !u.loaded_in_db).length;
  const sp = series.slides_pipeline;

  return (
    <main className="mx-auto max-w-4xl px-4 py-6 pb-20">
      <Link prefetch={false} href="/admin/wang/series" className="inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />所有系列
      </Link>
      <h1 className="mt-2 text-2xl font-bold text-slate-900">{series.title}</h1>
      <p className="mt-1 text-sm text-slate-600">
        共 {series.lectures.length} 講，切分為 {series.units.length} 個無重疊邏輯單元。點進已生成的單元可逐點核對原話、聽錄音並做人工驗收。
      </p>

      <section className="mt-4 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">論證層核准與 PPT 生成隊列</h2>
            <p className="mt-1 text-xs text-slate-600">
              {!allLoaded
                ? `尚有 ${unreadyCount} 個單元未完成論證或未入庫，完成後即可核准排入 PPT 生成。`
                : sp?.status === "published"
                  ? `全系列 ${sp.published_count}/${sp.unit_count} 單元已發布公開站。`
                  : sp?.status === "completed"
                    ? `全系列 ${sp.staged_count}/${sp.unit_count} 單元已完成 PPT 生成並進入預覽區，可前往審閱發布。`
                    : sp?.status === "running"
                      ? `背景生成中：已通過評審 ${sp.passed_count}/${sp.unit_count}，已進預覽 ${sp.staged_count}/${sp.unit_count}（每 10 秒自動刷新）。`
                      : sp?.status === "queued"
                        ? `已排入隊列等待背景 worker 執行（由 ${sp.approved_by ?? "管理員"} 核准）。`
                        : sp?.status === "stage_blocked"
                          ? `所有單元已通過評審，但有 ${sp.stage_blocked_count} 個單元因缺影音檔或音訊邊界暫停 stage。`
                          : sp?.status === "needs_attention"
                            ? `已完成 ${sp.staged_count}/${sp.unit_count} 單元，另有 ${sp.needs_attention_count} 個單元需要檢視或重試。`
                            : "全系列論證層皆已入庫。確認無誤（含教授原圖）後，點擊核准即可自動背景生成 PPT 並進預覽。"}
            </p>
            {sp && sp.published_count > 0 && (
              <p className="mt-1 text-xs text-slate-600">
                查經資料入口：已上線 {sp.study_ready_count ?? 0}/{sp.unit_count}
                {(sp.study_pending_count ?? 0) > 0 ? `，生成中 ${sp.study_pending_count}` : ""}
                {(sp.study_review_required_count ?? 0) > 0 ? `，待 RCA ${sp.study_review_required_count}` : ""}。
              </p>
            )}
            {sp?.argument_changed && (
              <p className="mt-1 text-xs font-medium text-amber-800">
                論證層或教授圖表已有更新，重新核准將只針對變動的單元重跑 PPT。
              </p>
            )}
            {sp?.error && <p className="mt-1 text-xs text-rose-700">錯誤：{sp.error}</p>}
            {approveError && <p className="mt-1 text-xs text-rose-700">{approveError}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(sp?.staged_count ?? 0) > 0 && (
              <Link
                prefetch={false}
                href="/admin/wang/slide-previews"
                className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                前往預覽發布頁
              </Link>
            )}
            {(sp?.status === "needs_attention" || sp?.status === "stage_blocked") && (
              <button
                type="button"
                disabled={approving || !allLoaded}
                onClick={() => handleApproveSlides(true)}
                className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {approving ? "排入中…" : "重試失敗／待補單元"}
              </button>
            )}
            {sp?.status !== "queued" && sp?.status !== "running" && (
              <button
                type="button"
                disabled={approving || !allLoaded}
                onClick={() => handleApproveSlides(false)}
                className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-slate-300"
              >
                {approving
                  ? "排入中…"
                  : sp?.status === "completed" || sp?.status === "published"
                    ? "重新核准並檢查 PPT"
                    : "核准並排入 PPT 生成"}
              </button>
            )}
          </div>
        </div>
      </section>

      {series.series_argument && (
        <SeriesArgumentPanel
          arg={series.series_argument}
          seriesId={series.id}
          unitNo={Object.fromEntries(series.units.map((u, i) => [u.unit_id, i + 1]))}
        />
      )}
      {(series.theme_arguments ?? []).map((arg) => (
        <SeriesArgumentPanel
          key={arg.theme?.id}
          arg={arg}
          seriesId={series.id}
          unitNo={Object.fromEntries(series.units.map((u, i) => [u.unit_id, i + 1]))}
        />
      ))}

      <ul className="mt-6 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white">
        {series.units.map((u, idx) => {
          const content = (
            <div className="px-4 py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-slate-400">單元 {idx + 1}</span>
                  <span className="font-semibold text-slate-900">{u.title}</span>
                  {u.cross_lecture && (
                    <span className="rounded bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800">
                      跨講：{u.lectures.join(" → ")}
                    </span>
                  )}
                  {!u.cross_lecture && (
                    <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
                      {u.lectures.join("、")}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2 text-xs">
                  {sp?.units?.[u.unit_id]?.status === "staged" && (
                    <span className="rounded-full bg-teal-50 px-2.5 py-0.5 font-medium text-teal-700">
                      {sp.units[u.unit_id].published_version ? "PPT 已發布" : "PPT 已進預覽"}
                    </span>
                  )}
                  {sp?.units?.[u.unit_id]?.status === "passed" && (
                    <span className="rounded-full bg-sky-50 px-2.5 py-0.5 font-medium text-sky-700">
                      PPT 已通過
                    </span>
                  )}
                  {sp?.units?.[u.unit_id]?.status === "running" && (
                    <span className="rounded-full bg-amber-50 px-2.5 py-0.5 font-medium text-amber-800">PPT 生成中</span>
                  )}
                  {sp?.units?.[u.unit_id]?.status === "stage_blocked" && (
                    <span title={sp.units[u.unit_id].error ?? ""} className="rounded-full bg-amber-100 px-2.5 py-0.5 font-medium text-amber-900">
                      PPT 待補檔
                    </span>
                  )}
                  {sp?.units?.[u.unit_id]?.status === "needs_attention" && (
                    <span title={sp.units[u.unit_id].error ?? ""} className="rounded-full bg-rose-50 px-2.5 py-0.5 font-medium text-rose-700">
                      PPT 需處理
                    </span>
                  )}
                  {(sp?.units?.[u.unit_id]?.study_status === "published" || sp?.units?.[u.unit_id]?.study_status === "no_entries") && (
                    <span className="rounded-full bg-cyan-50 px-2.5 py-0.5 font-medium text-cyan-700">
                      查經已上線
                    </span>
                  )}
                  {(sp?.units?.[u.unit_id]?.study_status === "queued" || sp?.units?.[u.unit_id]?.study_status === "preparing" || sp?.units?.[u.unit_id]?.study_status === "retry_pending") && (
                    <span className="rounded-full bg-amber-50 px-2.5 py-0.5 font-medium text-amber-800">
                      查經生成中
                    </span>
                  )}
                  {(sp?.units?.[u.unit_id]?.study_status === "review_required" || sp?.units?.[u.unit_id]?.study_status === "call_unresolved" || sp?.units?.[u.unit_id]?.study_status === "source_changed") && (
                    <span title={sp.units[u.unit_id].study_detail ?? ""} className="rounded-full bg-rose-50 px-2.5 py-0.5 font-medium text-rose-700">
                      查經待 RCA
                    </span>
                  )}
                  {u.ruling?.verdict === "approved" && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-700">
                      <CheckCircle2 className="h-3.5 w-3.5" />已通過驗收
                    </span>
                  )}
                  {u.ruling?.verdict === "needs_revision" && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 font-medium text-rose-700">
                      <AlertTriangle className="h-3.5 w-3.5" />需要修改
                    </span>
                  )}
                  {!u.ready && <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-500">待生成論證</span>}
                  {u.ready && !u.ruling && u.loaded_in_db && (
                    <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-700">已入庫（候選）</span>
                  )}
                  {u.ready && !u.ruling && !u.loaded_in_db && (
                    <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 font-medium text-indigo-700">待入庫</span>
                  )}
                </div>
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
                {u.passage && <span>經文：{u.passage}</span>}
                <span>約 {u.chars.toLocaleString()} 字</span>
                {u.ready && <span>{u.claim_count} 個論點 · {u.edge_count} 條關係</span>}
                {u.fidelity && (
                  <span className={u.fidelity.changed + u.fidelity.added > 0 ? "text-amber-700" : "text-emerald-700"}>
                    逐點忠實度 {u.fidelity.faithful}/{u.fidelity.total}
                  </span>
                )}
                {u.roundtrip && (
                  <span className={u.roundtrip.distortions > 0 ? "text-rose-700" : "text-emerald-700"}>
                    重構覆蓋 {u.roundtrip.core_covered}/{u.roundtrip.core_total}（扭曲 {u.roundtrip.distortions}）
                  </span>
                )}
              </div>
            </div>
          );
          return (
            <li key={u.unit_id}>
              {u.ready ? (
                <Link prefetch={false} href={`/admin/wang/series/${encodeURIComponent(series.id)}/${encodeURIComponent(u.unit_id)}`} className="block hover:bg-slate-50">
                  {content}
                </Link>
              ) : (
                <div className="opacity-70">{content}</div>
              )}
            </li>
          );
        })}
      </ul>

      {series.non_argument_shells.length > 0 && (
        <section className="mt-6 rounded-xl border border-slate-200 bg-slate-50 p-4">
          <button
            onClick={() => setShowShells((v) => !v)}
            className="text-sm font-medium text-slate-700 underline"
          >
            {showShells ? "收起" : "查看"}本系列已剝離的純禱告／報幕段落（{series.non_argument_shells.length} 段）
          </button>
          {showShells && (
            <ul className="mt-3 space-y-1 text-xs text-slate-600">
              {series.non_argument_shells.map((s) => (
                <li key={s.pk}>{s.pk} · {s.reason === "prayer" ? "禱告" : "場務／報幕"}</li>
              ))}
            </ul>
          )}
        </section>
      )}
    </main>
  );
}
