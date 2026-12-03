type Hold = { reason?: string; evidence?: unknown; [key: string]: unknown };

export function sourceHoldPresentation(hold?: Hold) {
  if (!hold || hold.reason === "transcript_content_ambiguity") return undefined;
  const omission = hold.reason === "possible_omission";
  const coverage = hold.reason === "asr_coverage_unverified";
  const evidence = hold.evidence as { text?: unknown } | undefined;
  return {
    label: omission ? "疑似漏字待核" : coverage ? "轉錄覆蓋待核" : "來源待核",
    message: omission
      ? `原轉錄提示可能漏掉${typeof evidence?.text === "string" ? `「${evidence.text}」` : "部分文字"}。可直接修訂正文；保存修改或完成本段校對後結清這條提示。`
      : coverage ? "原轉錄提示這個區間可能不完整。可直接補字、修訂正文，或照常完成本段校對，無需另作確認。"
      : "此段仍有來源問題待核，請查看原始待核記錄。",
    isTranscriptNotice: omission || coverage,
  };
}
