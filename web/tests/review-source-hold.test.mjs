import test from 'node:test';
import assert from 'node:assert/strict';
import { sourceHoldPresentation } from '../src/app/components/admin/surmons/review-source-hold.ts';

test('old ASR notices explain the actual concern and allow ordinary proofreading', () => {
  const omission = sourceHoldPresentation({reason:'possible_omission', evidence:{text:'到外面去'}});
  assert.equal(omission.label, '疑似漏字待核');
  assert.match(omission.message, /到外面去/);
  assert.equal(omission.isTranscriptNotice, true);
  assert.equal(sourceHoldPresentation({reason:'asr_coverage_unverified'}).isTranscriptNotice, true);
});
test('content ambiguities and unknown source faults do not acquire an ASR exception', () => {
  assert.equal(sourceHoldPresentation({reason:'transcript_content_ambiguity'}), undefined);
  assert.equal(sourceHoldPresentation({reason:'unknown'}).isTranscriptNotice, false);
  assert.equal(sourceHoldPresentation(), undefined);
});
