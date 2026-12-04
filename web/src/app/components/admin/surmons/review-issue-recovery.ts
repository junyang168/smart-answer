type Operation = { kind: string; decision?: unknown };
type Pending = { operations: Operation[]; packet?: { operations?: Operation[] } };

// Only an obsolete, provably rejected legacy verdict can leave recovery without
// another user action. Text edits, confirmations and uncertain sends stay protected.
export function onlyLegacyIssueDecisions(saved: Pending): boolean {
  const operations = [...(saved.packet?.operations || []), ...saved.operations];
  return operations.length > 0 && operations.every(
    (op) => op.kind === "resolve_transcript_refinement_issue" && op.decision === "keep_original",
  );
}

export function safeIssueRecovery(plan: {
  operations: unknown[];
  recheck_refinement_issue_ids?: string[];
  only_inapplicable_issue_decisions?: boolean;
}): boolean {
  return plan.operations.length === 0 && plan.only_inapplicable_issue_decisions === true
    && Boolean(plan.recheck_refinement_issue_ids?.length);
}
