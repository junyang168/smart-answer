import test from "node:test";
import assert from "node:assert/strict";
import { onlyLegacyIssueDecisions, safeIssueRecovery } from "../src/app/components/admin/surmons/review-issue-recovery.ts";

const old = {kind: "resolve_transcript_refinement_issue", decision: "keep_original"};
test("only an obsolete verdict may leave the local recovery gate without replay", () => {
  assert.equal(onlyLegacyIssueDecisions({operations: [], packet: {operations: [old]}}), true);
  assert.equal(safeIssueRecovery({operations: [], recheck_refinement_issue_ids: ["q"], only_inapplicable_issue_decisions: true}), true);
  assert.equal(safeIssueRecovery({operations: [], recheck_refinement_issue_ids: ["q"]}), false);
  assert.equal(safeIssueRecovery({operations: [], only_inapplicable_issue_decisions: true}), false);
});
test("pending text, current-text decisions and uncertain sends stay protected", () => {
  for (const extra of [{kind:"text"}, {kind:"paragraph_review"}, {...old, decision:"confirm_current"}]) {
    assert.equal(onlyLegacyIssueDecisions({operations: [extra], packet: {operations: [old]}}), false);
    assert.equal(safeIssueRecovery({operations: [extra], recheck_refinement_issue_ids: ["q"], only_inapplicable_issue_decisions: true}), false);
  }
  assert.equal(onlyLegacyIssueDecisions({operations: []}), false);
});
