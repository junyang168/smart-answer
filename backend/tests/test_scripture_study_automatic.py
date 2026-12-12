import json

import pytest

from backend.pipeline import chapter_preview_publish as listening
from backend.pipeline import scripture_study_automatic as study
from backend.pipeline import scripture_study_publish as inputs


class SavedModel:
    def __init__(self, name, answer):
        self.model = name
        self.answer = answer
        self.calls = []

    def generate_json(self, system, payload, schema):
        self.calls.append(json.loads(payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def release_case(tmp_path, monkeypatch):
    data = tmp_path / "web/data"
    spec = data / "unit_argument_series/series/segmentation.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"series": "六", "sources": [
        {"lecture": "L1", "source_id": "lecture-19"}, {"lecture": "L2", "source_id": "lecture-20"}],
        "units": [{"unit_id": "U18", "passage": "太19", "ranges": ["L1-S1"]},
                  {"unit_id": "U19", "passage": "太20", "ranges": ["L2-S1"]}]}))
    root = listening.preview_root(data)
    root.mkdir()
    versions = {}
    graphs = {}
    for number, unit, last, verse in [(19, "U18", 30, 13), (20, "U19", 34, 25)]:
        recording = f"lecture-{number}"
        text = f"釋經段落 {number}:{verse}"
        obj = {"sub_unit": unit, "title": text, "source": "紐約靈命進深會",
               "chapter": f"mat-{number}-1-{last}", "files": {"semantic-eval": "sha"},
               "playback": {"selection_preview": True, "sections": [{"sermons": [
                   {"source_id": recording, "transcript_id": recording, "media_url": "/audio",
                    "slides": [{"at": 2, "title": text}], "stretches": [{"start": 2, "end": 4}],
                    "transcript": [{"at": 2, "end": 4, "text": text}]}]}]}}
        version = listening.digest(obj)
        (root / (version + ".json")).write_text(json.dumps({**obj, "version": version}))
        versions[unit] = version
        graphs[unit] = {"change_set_id": "rev", "sentences": [
            {"source_id": recording, "text": text, "sentence_id": "1"}],
            "nodes": {"C1": {"at": [1]}}, "edges": []}
    monkeypatch.setattr(listening, "reviewed_media", lambda *_: None)
    monkeypatch.setattr(inputs, "chapter", lambda _, n: {str(i): "經文" for i in range(1, {19: 31, 20: 35}[n])})
    monkeypatch.setattr(inputs, "_read_unit_from_db", lambda _, unit: graphs[unit])
    return data, versions, graphs


def request(versions, *units):
    return {"series": "series", "whole": len(units) == len(versions), "previous": {},
            "selected": {unit: versions[unit] for unit in units},
            "study": {unit: None for unit in units}}


def pair(chapter, unit, last, verse, *, approved=True):
    rows = [] if verse is None else [
        {"id": "topic", "title": "一題", "intro": "", "verses": [verse, verse],
         "nodes": ["C1"], "positions": [1, 1], "section": f"mat-{chapter}-1-{last}-series-{unit}",
         "extension_of": ""}]
    return (SavedModel("gpt", {"entries": rows}),
            SavedModel("claude", {"approved": approved, "issues": [] if approved else ["缺少語境"]}))


def test_button_dry_run_and_failure_do_not_wake(release_case, monkeypatch):
    data, versions, _ = release_case
    wakes = []
    monkeypatch.setattr(study, "wake", lambda *_: wakes.append(1))
    assert listening.publish_request(data, request(versions, "U18"), apply=False) == 1
    with pytest.raises(ValueError):
        listening.publish_request(data, request({"U18": "stale"}, "U18"), apply=True)
    assert not wakes and not listening.catalog(data)


@pytest.mark.parametrize("unit,chapter,last,verse", [("U18", 19, 30, 13), ("U19", 20, 34, 25)])
def test_admin_publish_commits_then_wakes_and_verifies(release_case, monkeypatch, unit, chapter, last, verse):
    data, versions, _ = release_case
    models = pair(chapter, unit, last, verse)
    result = []

    def verify(release, compiled):
        assert release.version == versions[unit]
        assert len(compiled["text"]) == last
        assert compiled["entries"][0]["verses"] == [verse, verse]
        assert compiled["entries"][0]["at"] == 2
        result.append(listening.catalog(data)["series"][unit]["study"])

    def wake(path):
        row = listening.catalog(path)["series"][unit]
        assert row["version"] == versions[unit] and row["study_prepare"]
        study.run(path, clients=models, verify=verify)

    monkeypatch.setattr(study, "wake", wake)
    release = study.StudyRelease("series", unit, versions[unit])
    for _ in range(2):
        assert listening.publish_request(data, request(versions, unit), apply=True) == 1
        assert study.state(data, release)["status"] == "published"
    assert len(result) == 1
    assert [len(m.calls) for m in models] == [1, 1]


def test_restart_after_commit_then_retry_only_public_readback(release_case, monkeypatch):
    data, versions, _ = release_case
    models = pair(19, "U18", 30, 13)
    release = study.StudyRelease("series", "U18", versions["U18"])
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18"), apply=True)
    (listening.preview_root(data) / (release.version + ".json")).unlink()

    def failed_readback(*_):
        raise ValueError("公開站驗證暫時失敗")

    row = listening.catalog(data)["series"]["U18"]
    original_version = listening.chapter_playback(data, row["chapter"], [("series", "U18", row)])["resume_version"]
    study.run(data, clients=models, verify=failed_readback)
    assert study.state(data, release)["status"] == "verifying"
    row = listening.catalog(data)["series"]["U18"]
    assert listening.chapter_playback(data, row["chapter"], [("series", "U18", row)])["resume_version"] == original_version
    study.run(data, verify=lambda *_: None)
    assert study.state(data, release)["status"] == "published"
    assert [len(m.calls) for m in models] == [1, 1]


@pytest.mark.parametrize("approved,expected", [(True, "no_entries"), (False, "review_required")])
def test_backfill_and_empty_result_never_expose_a_fake_entry(release_case, approved, expected):
    data, versions, _ = release_case
    listening.promote(data, "series", {"U19": versions["U19"]}, whole=False, previous={}, apply=True)
    release = study.StudyRelease("series", "U19", versions["U19"])
    assert "study_prepare" not in listening.catalog(data)["series"]["U19"]
    study.backfill(data, "series", {20})
    models = pair(20, "U19", 34, None, approved=approved)
    checked = []
    study.run(data, clients=models, verify=lambda _, compiled: checked.append(compiled))
    assert len(checked) == int(approved)
    if approved:
        assert checked[0]["entries"] == [] and len(checked[0]["text"]) == 34
    assert study.state(data, release)["status"] == expected
    assert [len(m.calls) for m in models] == ([1, 1] if approved else [2, 2])
    row = listening.catalog(data)["series"]["U19"]
    assert ("study" in row) is approved
    assert ("study_receipt" in row) is approved


def test_unknown_generation_is_not_resent(release_case, monkeypatch):
    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    candidate, reviewer = pair(19, "U18", 30, 13)
    lost = SavedModel("gpt", RuntimeError("lost response"))
    models = (lost, reviewer)
    study.run(data, clients=models)
    assert study.state(data, release)["status"] == "retry_pending"
    study.run(data, clients=models)
    assert study.state(data, release)["status"] == "call_unresolved"
    assert [len(m.calls) for m in models] == [1, 0]
    assert "study" not in listening.catalog(data)["series"]["U18"]
    saved_request, = release.directory(data).glob("selection/*/request.json")
    study.write_json(saved_request.with_name("answer.json"), candidate.answer)
    study.run(data, clients=models, verify=lambda *_: None)
    assert study.state(data, release)["status"] == "published"
    assert [len(m.calls) for m in models] == [1, 1]


def test_replaced_release_cannot_publish_old_review(release_case, monkeypatch):
    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18"), apply=True)
    generation, review = pair(19, "U18", 30, 13)

    def replace_listening(*_):
        record = listening.catalog(data)
        record["series"]["U18"]["version"] = "f" * 64
        study.write_json(listening.preview_root(data) / "published/catalog.json", record)
        return review.answer

    monkeypatch.setattr(review, "generate_json", replace_listening)
    study.run(data, clients=(generation, review), verify=lambda *_: pytest.fail("stale result"))
    assert "study" not in listening.catalog(data)["series"]["U18"]


def test_worker_uses_neon_subscription_only(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(study, "load_env", lambda: None)
    monkeypatch.setattr("sys.argv", ["worker", "--data", str(tmp_path)])
    calls = []
    monkeypatch.setattr(study, "run", lambda data, clients: calls.append(clients))
    monkeypatch.delenv("WANG_STUDY_EVAL_APPROVED_REVIEWER", raising=False)
    study.main()
    assert calls == [None]
    monkeypatch.setenv("WANG_STUDY_EVAL_APPROVED_REVIEWER", "claude-opus-5-5")
    with pytest.raises(ValueError, match="Antigravity"):
        study.main()
    monkeypatch.setenv("WANG_STUDY_EVAL_APPROVED_REVIEWER", "gemini-4-neon-high")
    study.main()
    writer, reader = calls[1]
    assert writer.model == "gpt-6.1-sol"
    assert (reader.model, reader.backend) == ("gemini-4-neon-high", "agy_subscription")
    assert "GEMINI_API_KEY" not in reader.environment


def test_text_only_chapter_retries_public_render_without_models(release_case, monkeypatch):
    import subprocess
    from pathlib import Path

    data, versions, _ = release_case
    models = pair(20, "U19", 34, None)
    release = study.StudyRelease("series", "U19", versions["U19"])
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=models))
    pages = ['<script id="study-passages" type="application/json">[]</script>']

    class Reader:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, path):
            assert path == "/resources/scripture-study"
            return study.httpx.Response(200, text=pages[-1], request=study.httpx.Request("GET", study.PUBLIC_URL + path))

    monkeypatch.setattr(study.httpx, "Client", Reader)
    listening.publish_request(data, request(versions, "U19"), apply=True)
    assert study.state(data, release)["status"] == "verifying"
    pages.append(subprocess.check_output([
        "node", "--input-type=module", "-e",
        """import {renderScriptureStudy} from './web/private/scripture-study/render.mjs';
        process.stdout.write(await renderScriptureStudy('web/private', process.argv[1]));""",
        str(listening.preview_root(data) / "published"),
    ], cwd=Path(__file__).resolve().parents[2], text=True))
    study.run(data)
    assert study.state(data, release)["status"] == "no_entries"
    assert [len(m.calls) for m in models] == [1, 1]


def test_large_review_reuses_only_exact_text_and_keeps_recording_times():
    text = "原句" * 16000
    packet = {"source": {"sentences": [{"source": "甲", "position": 1, "time": None, "text": text}]},
              "published_transcripts": [{"recording": "乙", "lines": [
                  {"at": 4, "end": 6, "text": text, "other": 2},
                  {"at": 6, "end": 7, "text": "原句！"}]}], "candidate": [{"id": "a"}]}
    raw = json.dumps(packet, ensure_ascii=False)
    assert len(raw.encode()) > study.REVIEW_MAX_BYTES
    payload = json.loads(study.review_payload(packet))
    assert payload["candidate"] == packet["candidate"]
    assert payload["source"]["sentences"] == [[1, 0, None, text]]
    assert payload["source"]["sources"] == ["甲"]
    assert payload["published_transcripts"] == [
        {"recording": "乙", "lines": [[4, 6, 1, {"other": 2}], [6, 7, "原句！", {}]]}]
    assert json.dumps(packet, ensure_ascii=False) == raw
    packet["candidate"].append({"intro": text})
    with pytest.raises(ValueError, match="未送出"):
        study.review_payload(packet)


def test_oversized_multi_recording_review_splits_losslessly_by_recording():
    t1, t2 = "講一" * 16000, "講二" * 16000
    packet = {
        "source": {
            "target": {"16": "經文"},
            "reading_matches": [{"position": 1, "verse": 16}, {"position": 2, "verse": 16}],
            "sections": [{"passage": "s1", "recordings": [
                {"source": "甲", "recording": "r1", "slides": []},
                {"source": "乙", "recording": "r2", "slides": []},
            ]}],
            "nodes": {"N1": {"at": [1]}, "N2": {"at": [2]}},
            "edges": [{"from_id": "N1", "to_id": "N2", "relation": "supports"}],
            "question_states": [{"question_id": "N1", "state": "answered"}],
            "sentences": [
                {"source": "甲", "position": 1, "time": 1.0, "text": t1},
                {"source": "乙", "position": 2, "time": 2.0, "text": t2},
            ],
        },
        "published_transcripts": [
            {"section": "s1", "recording": "r1", "lines": [{"at": 1, "end": 2, "text": t1}]},
            {"section": "s1", "recording": "r2", "lines": [{"at": 2, "end": 3, "text": t2}]},
        ],
        "candidate": [
            {"id": "c1", "title": "題一", "verses": [16, 16], "source": "甲", "extension_of": ""},
            {"id": "c2", "title": "題二", "verses": [16, 16], "source": "乙", "extension_of": ""},
        ],
    }
    with pytest.raises(ValueError, match="未送出"):
        study.review_payload(packet)
    slices = study.review_payloads(packet)
    assert [name for name, _, _ in slices] == ["review-1", "review-2"]
    assert [label for _, label, _ in slices] == ["甲", "乙"]
    first = json.loads(slices[0][2])
    second = json.loads(slices[1][2])
    assert [e["id"] for e in first["candidate"]] == ["c1"]
    assert [e["id"] for e in second["candidate"]] == ["c2"]
    assert first["review_scope"]["other_recording_candidates"][0]["id"] == "c2"
    assert second["review_scope"]["other_recording_candidates"][0]["id"] == "c1"
    assert len(first["source"]["edges"]) == 1 and len(second["source"]["edges"]) == 1
    assert all(len(payload.encode()) <= study.REVIEW_MAX_BYTES for _, _, payload in slices)


class SequenceModel:
    def __init__(self, name, answers):
        self.model = name
        self.answers = list(answers)
        self.calls = []

    def generate_json(self, system, payload, schema):
        self.calls.append(json.loads(payload))
        return self.answers.pop(0)


@pytest.mark.parametrize("second_approved", [True, False])
def test_major_finding_gets_single_bounded_revision(release_case, monkeypatch, second_approved):
    data, versions, _ = release_case
    entry = {"id": "topic", "title": "一題", "intro": "", "verses": [13, 13],
             "nodes": ["C1"], "positions": [1, 1], "section": "mat-19-1-30-series-U18", "extension_of": ""}
    revised = {**entry, "title": "修正後標題"}
    gen = SequenceModel("gpt", [{"entries": [entry]}, {"entries": [revised]}])
    rev = SequenceModel("neon", [
        {
            "approved": False,
            "findings": [
                {"severity": "minor", "detail": "邊界微調"},
                {"severity": "major", "detail": "掛錯經節"},
            ],
            "issues": [],
        },
        {
            "approved": second_approved,
            "findings": [] if second_approved else [{"severity": "major", "detail": "仍掛錯經節"}],
            "issues": [],
        },
    ])
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=(gen, rev), verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    assert [len(gen.calls), len(rev.calls)] == [2, 2]
    assert gen.calls[1]["revision_feedback"]["major_issues"] == ["掛錯經節"]
    assert gen.calls[1]["revision_feedback"]["minor_issues"] == ["邊界微調"]
    if second_approved:
        assert study.state(data, release)["status"] == "published"
    else:
        assert study.state(data, release)["status"] == "review_required"
        assert "仍掛錯經節" in study.state(data, release)["detail"]


@pytest.mark.parametrize("second_approved", [True, False])
def test_minor_only_finding_gets_single_bounded_revision(release_case, monkeypatch, second_approved):
    data, versions, _ = release_case
    entry = {"id": "topic", "title": "一題", "intro": "", "verses": [13, 13],
             "nodes": ["C1"], "positions": [1, 1], "section": "mat-19-1-30-series-U18", "extension_of": ""}
    revised = {**entry, "title": "修正後標題"}
    revised2 = {**entry, "title": "再修正標題"}
    gen = SequenceModel("gpt", [{"entries": [entry]}, {"entries": [revised]}] + ([] if second_approved else [{"entries": [revised2]}]))
    rev = SequenceModel("neon", [
        {"approved": False, "findings": [{"severity": "minor", "detail": "標題局部微調"}], "issues": []},
        {"approved": second_approved,
         "findings": [] if second_approved else [{"severity": "minor", "detail": "仍需微調"}],
         "issues": []},
    ] + ([] if second_approved else [{"approved": False, "findings": [{"severity": "minor", "detail": "仍未通過"}], "issues": []}]))
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=(gen, rev), verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    assert [len(gen.calls), len(rev.calls)] == ([2, 2] if second_approved else [3, 3])
    assert gen.calls[1]["revision_feedback"]["minor_issues"] == ["標題局部微調"]
    if second_approved:
        assert study.state(data, release)["status"] == "published"
        receipt_key = listening.catalog(data)["series"]["U18"]["study_receipt"]
        receipt = json.loads((listening.preview_root(data) / "published/study/receipts" / f"{receipt_key}.json").read_text())
        assert receipt["revision_count"] == 1
        assert receipt["initial_review"]["findings"][0]["severity"] == "minor"
    else:
        assert study.state(data, release)["status"] == "review_required"
        assert "study_receipt" not in listening.catalog(data)["series"]["U18"]


def test_oversized_single_recording_splits_into_lossless_chunks():
    big = "長句" * 16000
    packet = {
        "source": {
            "target": {"24": "經文"},
            "reading_matches": [],
            "sections": [{"passage": "s1", "recordings": [{"source": "甲", "recording": "r1", "slides": []}]}],
            "nodes": {"N1": {"at": [1]}, "N2": {"at": [2]}},
            "edges": [],
            "question_states": [],
            "sentences": [
                {"source": "甲", "position": 1, "time": 1.0, "text": big},
                {"source": "甲", "position": 2, "time": 100.0, "text": big + "續"},
            ],
        },
        "published_transcripts": [
            {"section": "s1", "recording": "r1", "lines": [
                {"at": 1, "end": 2, "text": big},
                {"at": 100, "end": 101, "text": big + "續"},
            ]},
        ],
        "candidate": [{"id": "c1", "title": "長題", "verses": [24, 24], "source": "甲", "positions": [1, 2], "extension_of": ""}],
    }
    slices = study.review_payloads(packet)
    assert len(slices) == 2
    assert all(len(payload.encode()) <= study.REVIEW_MAX_BYTES for _, _, payload in slices)


def test_retry_units_archives_previous_attempt_and_requeues(release_case, monkeypatch):
    data, versions, _ = release_case
    models = pair(19, "U18", 30, 13, approved=False)
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=models, verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    assert study.state(data, release)["status"] == "review_required"
    study.retry_units(data, "series", ["U18"])
    assert study.state(data, release)["status"] == "queued"
    assert list(release.directory(data).glob("archive-*/status.json"))
    assert listening.catalog(data)["series"]["U18"]["study_prepare"] is True


def test_process_passes_previous_unit_context_to_generator_and_reviewer(release_case, monkeypatch):
    data, versions, _ = release_case
    models = pair(20, "U19", 34, 25)
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=models, verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U19"), apply=True)
    assert models[0].calls[0]["previous_unit"]["unit"] == "U18"
    assert models[0].calls[0]["previous_unit"]["passage"] == "太19"
    assert models[1].calls[0]["source"]["previous_unit"]["unit"] == "U18"


def test_pipelined_review_starts_before_all_selections_finish(release_case, monkeypatch):
    """Concurrency proof: U18 enters Review while U19 is still blocked in Select."""
    import threading

    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18", "U19"), apply=True)

    u18_review_started = threading.Event()
    events: list[str] = []
    lock = threading.Lock()

    class PipelinedGen:
        model = "gpt"

        def generate_json(self, system, payload, schema):
            doc = json.loads(payload)
            unit = doc["sections"][0]["passage"].rsplit("-", 1)[-1]
            with lock:
                events.append(f"select_start:{unit}")
            if unit == "U19":
                assert u18_review_started.wait(timeout=5.0), "Review did not overlap with Select"
            chapter = 19 if unit == "U18" else 20
            last = 30 if unit == "U18" else 34
            verse = 13 if unit == "U18" else 25
            with lock:
                events.append(f"select_done:{unit}")
            return {"entries": [{
                "id": f"topic-{unit}", "title": f"題-{unit}", "intro": "",
                "verses": [verse, verse], "nodes": ["C1"], "positions": [1, 1],
                "section": f"mat-{chapter}-1-{last}-series-{unit}", "extension_of": "",
            }]}

    class PipelinedRev:
        model = "neon"

        def generate_json(self, system, payload, schema):
            doc = json.loads(payload)
            unit = doc["source"]["sections"][0]["passage"].rsplit("-", 1)[-1]
            with lock:
                events.append(f"review_start:{unit}")
            if unit == "U18":
                u18_review_started.set()
            return {"approved": True, "findings": [], "issues": []}

    study.run(
        data,
        clients=(PipelinedGen(), PipelinedRev()),
        verify=lambda *_: None,
        select_workers=2,
        review_workers=2,
    )
    assert u18_review_started.is_set()
    assert events.index("review_start:U18") < events.index("select_done:U19")
    for unit in ("U18", "U19"):
        assert study.state(data, study.StudyRelease("series", unit, versions[unit]))["status"] == "published"


def test_pipelined_minor_revision_loops_back_without_deadlock(release_case, monkeypatch):
    """Multi-unit pipelined run where U18 loops review->select-rev1->review-rev1 while U19 passes directly."""
    import threading

    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18", "U19"), apply=True)

    lock = threading.Lock()
    gen_counts = {"U18": 0, "U19": 0}
    rev_counts = {"U18": 0, "U19": 0}

    class LoopGen:
        model = "gpt"

        def generate_json(self, system, payload, schema):
            doc = json.loads(payload)
            unit = doc["sections"][0]["passage"].rsplit("-", 1)[-1]
            with lock:
                gen_counts[unit] += 1
                idx = gen_counts[unit]
            chapter = 19 if unit == "U18" else 20
            last = 30 if unit == "U18" else 34
            verse = 13 if unit == "U18" else 25
            title = "修正後標題" if idx > 1 else f"初版-{unit}"
            return {"entries": [{
                "id": f"topic-{unit}", "title": title, "intro": "",
                "verses": [verse, verse], "nodes": ["C1"], "positions": [1, 1],
                "section": f"mat-{chapter}-1-{last}-series-{unit}", "extension_of": "",
            }]}

    class LoopRev:
        model = "neon"

        def generate_json(self, system, payload, schema):
            doc = json.loads(payload)
            unit = doc["source"]["sections"][0]["passage"].rsplit("-", 1)[-1]
            with lock:
                rev_counts[unit] += 1
                idx = rev_counts[unit]
            if unit == "U18" and idx == 1:
                return {"approved": False, "findings": [{"severity": "minor", "detail": "標題局部微調"}], "issues": []}
            return {"approved": True, "findings": [], "issues": []}

    study.run(
        data,
        clients=(LoopGen(), LoopRev()),
        verify=lambda *_: None,
        select_workers=2,
        review_workers=2,
    )
    assert gen_counts == {"U18": 2, "U19": 1}
    assert rev_counts == {"U18": 2, "U19": 1}
    assert study.state(data, study.StudyRelease("series", "U18", versions["U18"]))["status"] == "published"
    assert study.state(data, study.StudyRelease("series", "U19", versions["U19"]))["status"] == "published"


def test_phase_select_then_phase_review_replays_without_recalling_generator(release_case, monkeypatch):
    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18"), apply=True)
    gen, rev = pair(19, "U18", 30, 13)
    release = study.StudyRelease("series", "U18", versions["U18"])

    study.run(data, clients=(gen, rev), verify=lambda *_: None, phase="select")
    assert [len(gen.calls), len(rev.calls)] == [1, 0]
    assert study.state(data, release)["status"] == "selected"

    study.run(data, clients=(gen, rev), verify=lambda *_: None, phase="review")
    assert [len(gen.calls), len(rev.calls)] == [1, 1]
    assert study.state(data, release)["status"] == "published"


def test_series_filter_limits_execution_to_selected_series(release_case, monkeypatch):
    data, versions, _ = release_case
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, request(versions, "U18"), apply=True)
    gen, rev = pair(19, "U18", 30, 13)
    release = study.StudyRelease("series", "U18", versions["U18"])

    study.run(data, clients=(gen, rev), verify=lambda *_: None, series_filter=["other-series"])
    assert [len(gen.calls), len(rev.calls)] == [0, 0]
    assert study.state(data, release)["status"] == "queued"

    study.run(data, clients=(gen, rev), verify=lambda *_: None, series_filter=["series"])
    assert [len(gen.calls), len(rev.calls)] == [1, 1]
    assert study.state(data, release)["status"] == "published"


def test_study_clients_wait_on_quota_wraps_both_clients(monkeypatch):
    from backend.pipeline.series_unit_pipeline import QuotaWaitingClient

    gen, rev = study.study_clients(study.REVIEW_MODEL, wait_on_quota=True)
    assert isinstance(gen, QuotaWaitingClient)
    assert isinstance(rev, QuotaWaitingClient)
    assert gen.model == "gpt-6.1-sol"
    assert rev.model == study.REVIEW_MODEL
    cloned_gen, cloned_rev = study._clone_clients_for_thread((gen, rev), wait_on_quota=True)
    assert isinstance(cloned_gen, QuotaWaitingClient)
    assert isinstance(cloned_rev, QuotaWaitingClient)
    assert cloned_gen is not gen and cloned_rev is not rev


def test_romans_ruxin_render_preserves_audio_source_and_check_public_uses_release_source(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    data = tmp_path / "web/data"
    spec = data / "unit_argument_series/ruxin-rom-1/segmentation.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({
        "series": "Ruxin 羅馬書釋經",
        "sources": [{"lecture": "L1", "source_id": "rom-lec-1"}],
        "units": [{"unit_id": "U01", "passage": "羅1:16-17", "ranges": ["L1-S1"]}],
    }))
    root = listening.preview_root(data)
    root.mkdir()
    text = "福音本是神的大能"
    obj = {
        "sub_unit": "U01", "title": "福音與神的義", "source": "Ruxin",
        "chapter": "rom-1-1-32", "files": {"semantic-eval": "sha"},
        "playback": {"selection_preview": True, "sections": [{"sermons": [{
            "source_id": "rom-lec-1", "transcript_id": "rom-lec-1", "media_url": "/audio/rom1.mp3",
            "slides": [{"at": 2, "title": text}], "stretches": [{"start": 2, "end": 10}],
            "transcript": [{"at": 2, "end": 10, "text": text}],
        }]}]},
    }
    version = listening.digest(obj)
    (root / (version + ".json")).write_text(json.dumps({**obj, "version": version}))
    graph = {
        "change_set_id": "rev",
        "sentences": [{"source_id": "rom-lec-1", "text": text, "sentence_id": "1"}],
        "nodes": {"C1": {"at": [1]}},
        "edges": [],
    }
    monkeypatch.setattr(listening, "reviewed_media", lambda *_: None)
    monkeypatch.setattr(inputs, "chapter", lambda book, n: {str(i): f"羅1:{i}" for i in range(1, 33)})
    monkeypatch.setattr(inputs, "_read_unit_from_db", lambda *_: graph)

    gen = SavedModel("gpt", {"entries": [{
        "id": "rom-1-16", "title": "福音為何是神的大能？", "intro": "聽講者解釋羅 1:16-17。",
        "verses": [16, 17], "nodes": ["C1"], "positions": [1, 1],
        "section": "rom-1-1-32-ruxin-rom-1-U01", "extension_of": "",
    }]})
    rev = SavedModel("neon", {"approved": True, "findings": [], "issues": []})
    monkeypatch.setattr(study, "wake", lambda *_: None)
    listening.publish_request(data, {
        "series": "ruxin-rom-1", "whole": True, "previous": {},
        "selected": {"U01": version}, "study": {"U01": None},
    }, apply=True)

    # First run publishes study object; capture public render HTML with Node renderer.
    study.run(data, clients=(gen, rev), verify=lambda *_: (_ for _ in ()).throw(ValueError("wait render")))
    release = study.StudyRelease("ruxin-rom-1", "U01", version)
    assert study.state(data, release)["status"] == "verifying"

    rendered_html = subprocess.check_output([
        "node", "--input-type=module", "-e",
        """import {renderScriptureStudy} from './web/private/scripture-study/render.mjs';
        process.stdout.write(await renderScriptureStudy('web/private', process.argv[1]));""",
        str(listening.preview_root(data) / "published"),
    ], cwd=Path(__file__).resolve().parents[2], text=True)

    # Verify rendered JSON includes ROM chapter and preserves audio_source="Ruxin".
    import re
    packet_match = re.search(r'<script id="study-passages" type="application/json">(.*?)</script>', rendered_html, re.S)
    assert packet_match
    passages = json.loads(packet_match[1])
    rom_parts = [p for p in passages if p["book"]["code"] == "ROM" and p["chapter"] == 1]
    assert len(rom_parts) == 1
    assert rom_parts[0]["entries"][0]["audio_source"] == "Ruxin"

    # Now verify check_public queries original-audio with source="Ruxin" (not hardcoded NYSC).
    requested_params = []

    class Reader:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, path, params=None):
            requested_params.append((path, params))
            if path == "/resources/scripture-study":
                return study.httpx.Response(200, text=rendered_html, request=study.httpx.Request("GET", study.PUBLIC_URL + path))
            assert path == "/api/public/original-audio/rom-1-1-32"
            assert params == {"source": "Ruxin"}
            payload = {"sections": [{
                "passage": "rom-1-1-32-ruxin-rom-1-U01",
                "study_version": version,
                "sermons": [{
                    "source_id": "rom-lec-1",
                    "media_url": "/audio/rom1.mp3",
                    "stretches": [{"start": 2, "end": 10}],
                }],
            }]}
            return study.httpx.Response(200, json=payload, request=study.httpx.Request("GET", study.PUBLIC_URL + path))

    monkeypatch.setattr(study.httpx, "Client", Reader)
    study.run(data)
    assert study.state(data, release)["status"] == "published"
    assert ("/api/public/original-audio/rom-1-1-32", {"source": "Ruxin"}) in requested_params


def test_completed_preview_series_stages_study_before_human_publish(tmp_path, monkeypatch):
    data = tmp_path / "web/data"
    sdir = data / "unit_argument_series/ruxin-rom-staged"
    sdir.mkdir(parents=True)
    (sdir / "segmentation.json").write_text(json.dumps({
        "series": "Ruxin 羅馬書預覽",
        "sources": [{"lecture": "L1", "source_id": "rom-lec-1"}],
        "units": [{"unit_id": "U01", "passage": "羅1:16-17", "ranges": ["L1-S1"]}],
    }))
    root = listening.preview_root(data)
    root.mkdir()
    text = "福音本是神的大能"
    obj = {
        "sub_unit": "U01", "title": "福音與神的義", "source": "Ruxin",
        "chapter": "rom-1-1-32", "files": {"semantic-eval": "sha"},
        "playback": {"selection_preview": True, "sections": [{"sermons": [{
            "source_id": "rom-lec-1", "transcript_id": "rom-lec-1", "media_url": "/audio/rom1.mp3",
            "slides": [{"at": 2, "title": text}], "stretches": [{"start": 2, "end": 10}],
            "transcript": [{"at": 2, "end": 10, "text": text}],
        }]}]},
    }
    version = listening.digest(obj)
    (root / (version + ".json")).write_text(json.dumps({**obj, "version": version}))

    orch_dir = sdir / "slides-orchestrator"
    orch_dir.mkdir(parents=True)
    (orch_dir / "queue.json").write_text(json.dumps({"series_id": "ruxin-rom-staged", "status": "completed"}))
    (orch_dir / "state.json").write_text(json.dumps({
        "units": {"U01": {"preview": {"version": version}}},
    }))

    graph = {
        "change_set_id": "rev",
        "sentences": [{"source_id": "rom-lec-1", "text": text, "sentence_id": "1"}],
        "nodes": {"C1": {"at": [1]}},
        "edges": [],
    }
    monkeypatch.setattr(listening, "reviewed_media", lambda *_: None)
    monkeypatch.setattr(inputs, "chapter", lambda book, n: {str(i): f"羅1:{i}" for i in range(1, 33)})
    monkeypatch.setattr(inputs, "_read_unit_from_db", lambda *_: graph)

    gen = SavedModel("gpt", {"entries": [{
        "id": "rom-1-16", "title": "福音為何是神的大能？", "intro": "聽講者解釋羅 1:16-17。",
        "verses": [16, 17], "nodes": ["C1"], "positions": [1, 1],
        "section": "rom-1-1-32-ruxin-rom-staged-U01", "extension_of": "",
    }]})
    rev = SavedModel("gemini", {"approved": True, "findings": [], "issues": []})

    study.run(data, clients=(gen, rev), verify=lambda *_: None)

    release = study.StudyRelease("ruxin-rom-staged", "U01", version)
    assert study.state(data, release)["status"] == "staged"
    assert inputs.study_path(data, "ruxin-rom-staged", version).is_file()
    assert listening.catalog(data) == {}  # never auto-publishes to public catalog

    # Human publish later promotes listening + pre-staged study in one atomic switch.
    inv = listening.inventory(data)
    assert inv[0]["units"][0]["choices"][0]["study_ready"] is True
    assert listening.promote(data, "ruxin-rom-staged", {"U01": version}, whole=True, previous={}, apply=True) == 1
    assert "study" in listening.catalog(data)["ruxin-rom-staged"]["U01"]


def test_inputs_fingerprint_ignores_graph_edge_order():
    from backend.pipeline.scripture_study_automatic import _inputs_fingerprint

    edge_a = {"from_id": "C01", "to_id": "C02", "relation": "supports", "reason": "r1", "at": [1, 2]}
    edge_b = {"from_id": "C03", "to_id": "C04", "relation": "contrasts", "reason": "r2", "at": [5]}
    base = {"snapshot": "v1", "scope": {"unit": "U02"}, "graph": {"nodes": [], "edges": [edge_a, edge_b]}, "audio": {}, "verses": {}}
    reordered = {"snapshot": "v1", "scope": {"unit": "U02"}, "graph": {"nodes": [], "edges": [edge_b, edge_a]}, "audio": {}, "verses": {}}
    assert _inputs_fingerprint(base) == _inputs_fingerprint(reordered)


def test_series_study_status_summarizes_catalog_and_status(tmp_path):
    from backend.pipeline import scripture_study_automatic as study

    data = tmp_path / "data"
    dest = study.preview_root(data) / "published"
    dest.mkdir(parents=True, exist_ok=True)
    series = "達拉斯聖道教會：羅馬書釋經（二）羅 5–6"
    v1 = "a" * 64
    v2 = "b" * 64
    study.write_json(
        dest / "catalog.json",
        {
            series: {
                "U01": {"version": v1, "study": "s1"},
                "U02": {"version": v2},
            }
        },
    )
    study.write_json(study.StudyRelease(series, "U01", v1).directory(data) / "status.json", {"status": "published"})
    study.write_json(study.StudyRelease(series, "U02", v2).directory(data) / "status.json", {"status": "no_entries"})

    summary = study.series_study_status(data, [series, "dallas-romans-2"], unit_count=2)
    assert summary is not None
    assert summary["status"] == "published"
    assert summary["done_count"] == 2
    assert summary["published_count"] == 1
    assert summary["no_entries_count"] == 1

    study.write_json(study.StudyRelease(series, "U02", v2).directory(data) / "status.json", {"status": "review_required"})
    summary2 = study.series_study_status(data, [series], unit_count=2)
    assert summary2["status"] == "needs_attention"
    assert summary2["needs_attention_count"] == 1

    study.write_json(study.StudyRelease(series, "U02", v2).directory(data) / "status.json", {"status": "call_unresolved"})
    summary3 = study.series_study_status(data, [series], unit_count=2)
    assert summary3["status"] == "needs_attention"
    assert summary3["needs_attention_count"] == 1

    study.write_json(study.StudyRelease(series, "U02", v2).directory(data) / "status.json", {"status": "retry_pending"})
    summary4 = study.series_study_status(data, [series], unit_count=2)
    assert summary4["status"] == "queued"
    assert summary4["queued_count"] == 1

    # Once a staged study has been promoted into published catalog.json (`study` key present),
    # series_study_status must report "published" even if status.json still says "staged".
    study.write_json(
        dest / "catalog.json",
        {
            series: {
                "U01": {"version": v1, "study": "s1"},
                "U02": {"version": v2, "study": "s2"},
            }
        },
    )
    study.write_json(study.StudyRelease(series, "U01", v1).directory(data) / "status.json", {"status": "staged"})
    study.write_json(study.StudyRelease(series, "U02", v2).directory(data) / "status.json", {"status": "staged_published"})
    summary5 = study.series_study_status(data, [series], unit_count=2)
    assert summary5["status"] == "published"
    assert summary5["published_count"] == 2
    assert summary5["staged_count"] == 0


def test_compile_passage_error_triggers_single_self_repair(release_case, monkeypatch):
    data, versions, _ = release_case
    bad_entry = {"id": "topic", "title": "一題", "intro": "", "verses": [13, 99],
                 "nodes": ["C1"], "positions": [1, 1], "section": "mat-19-1-30-series-U18", "extension_of": ""}
    good_entry = {**bad_entry, "verses": [13, 13]}
    gen = SequenceModel("gpt", [{"entries": [bad_entry]}, {"entries": [good_entry]}])
    rev = SequenceModel("neon", [{"approved": True, "findings": [], "issues": []}])
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=(gen, rev), verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    assert study.state(data, release)["status"] == "published"
    assert [len(gen.calls), len(rev.calls)] == [2, 1]
    assert "verse outside passage" in gen.calls[1]["revision_feedback"]["major_issues"][0]


def test_minor_only_after_rev1_gets_final_rev2_polish(release_case, monkeypatch):
    data, versions, _ = release_case
    entry = {"id": "topic", "title": "一題", "intro": "", "verses": [13, 13],
             "nodes": ["C1"], "positions": [1, 1], "section": "mat-19-1-30-series-U18", "extension_of": ""}
    rev1 = {**entry, "title": "修訂一"}
    rev2 = {**entry, "title": "修訂二"}
    gen = SequenceModel("gpt", [{"entries": [entry]}, {"entries": [rev1]}, {"entries": [rev2]}])
    rev = SequenceModel("neon", [
        {"approved": False, "findings": [{"severity": "major", "detail": "主問題"}], "issues": []},
        {"approved": False, "findings": [{"severity": "minor", "detail": "小微調"}], "issues": []},
        {"approved": True, "findings": [], "issues": []},
    ])
    monkeypatch.setattr(study, "wake", lambda path: study.run(path, clients=(gen, rev), verify=lambda *_: None))
    listening.publish_request(data, request(versions, "U18"), apply=True)
    release = study.StudyRelease("series", "U18", versions["U18"])
    assert study.state(data, release)["status"] == "published"
    assert [len(gen.calls), len(rev.calls)] == [3, 3]
