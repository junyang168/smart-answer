import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import backend.api.sc_api.transcript_review_router as tr_router
from backend.api.sc_api.transcript_review import ReviewError, ReviewStore
from backend.pipeline.argument_source import (
    SCHEMA_VERSION,
    build_argument_source_package,
    project_argument_source,
)
from backend.pipeline.slide_change_pilot import save_json


def _setup_sermon(tmp_path: Path, *, with_slides: bool = True, confirmed: bool = True) -> Path:
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)
    save_json(data_root / "config" / "sermon.json", [
        {"item": "S 200607", "title": "羅馬書", "assigned_to": "user@example.com", "assignment_epoch": 1}
    ])
    rows = [
        {"index": "sub-1", "text": "## 揀選的真義", "type": "subtitle"},
        {"index": "71", "text": "神集體的揀選，是為了救恩。", "type": "content"},
        {"index": "97", "text": "因他們的過失，救恩臨到外邦人。", "type": "content"},
    ]
    save_json(data_root / "script_review" / "S 200607.json", rows)
    script_sha = hashlib.sha256((data_root / "script_review" / "S 200607.json").read_bytes()).hexdigest()

    review_dir = data_root / "transcript_review" / "S 200607"
    review_dir.mkdir(parents=True)
    context = {
        "schema_version": "transcript-review-context.v1",
        "script_sha256": script_sha,
        "revision": 0,
        "paragraph_bindings": {
            "71": {"start_ms": 140000, "end_ms": 232000, "source_paragraph_id": "71"},
            "97": {"start_ms": 232000, "end_ms": 453000, "source_paragraph_id": "97"},
        },
        "visual_assets": {},
        "occurrences": {},
        "groups": [],
        "reviews": {},
    }
    if with_slides:
        asset_dir = review_dir / "assets" / "a1"
        asset_dir.mkdir(parents=True)
        (asset_dir / "original.png").write_bytes(b"png-bytes")
        svg_text = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="854" height="480" viewBox="0 0 854 480">'
            '<rect x="0" y="0" width="854" height="480" fill="#FFFFFF"/>'
            '<text id="tr_0" fill="#111827"><tspan x="10" y="20">ἡ ἐκλογή</tspan></text>'
            '</svg>'
        )
        (asset_dir / "reconstruction.svg").write_text(svg_text, encoding="utf-8")
        img_sha = hashlib.sha256((asset_dir / "original.png").read_bytes()).hexdigest()
        svg_sha = hashlib.sha256((asset_dir / "reconstruction.svg").read_bytes()).hexdigest()
        context["visual_assets"]["a1"] = {
            "visible_text": "ἡ ἐκλογή",
            "image": "transcript_review/S 200607/assets/a1/original.png",
            "image_sha256": img_sha,
            "svg_path": "transcript_review/S 200607/assets/a1/reconstruction.svg",
            "svg_sha256": svg_sha,
            "content": {"text_regions": []},
        }
        context["occurrences"] = {
            "c-01": {"asset_id": "a1", "time_ms": 147840, "capture_ms": 147840},
            "c-02": {"asset_id": "a1", "time_ms": 235000, "capture_ms": 235000},
        }
        context["groups"] = [
            {"id": "g-c-01", "member_ids": ["c-01"], "slide_id": "c-01", "before_paragraph_id": "71", "hidden": False, "reason": "說明集體揀選", "needs_review": False},
            {"id": "g-c-02", "member_ids": ["c-02"], "slide_id": "c-02", "before_paragraph_id": "97", "hidden": True, "reason": "pure_scripture_only", "needs_review": False},
        ]
        if confirmed:
            context["reviews"]["g:g-c-01"] = {"decision": "confirmed", "sha256": "x", "actor": "user@example.com"}

    save_json(review_dir / "context.json", context)
    return data_root


def test_argument_source_handles_no_slides(tmp_path):
    root = _setup_sermon(tmp_path, with_slides=False)
    pkg = build_argument_source_package(root, "S 200607")
    assert pkg["schema_version"] == SCHEMA_VERSION
    assert [p["paragraph_id"] for p in pkg["paragraphs"]] == ["71", "97"]
    assert pkg["visual_blocks"] == []
    assert pkg["visual_source_attestations"] == {}
    proj = project_argument_source(pkg)
    assert len(proj.spoken_rows) == 2 and proj.visual_blocks == ()


def test_argument_source_enforces_confirmation_gate_and_excludes_hidden(tmp_path):
    root = _setup_sermon(tmp_path, with_slides=True, confirmed=False)
    strict_pkg = build_argument_source_package(root, "S 200607", require_confirmed_visuals=True)
    assert strict_pkg["stats"] == {
        "paragraph_count": 2,
        "admitted_visual_count": 0,
        "pending_visual_count": 1,
        "excluded_hidden_count": 1,
    }
    assert strict_pkg["visual_source_attestations"] == {}

    confirmed_root = _setup_sermon(tmp_path / "confirmed", with_slides=True, confirmed=True)
    pkg = build_argument_source_package(confirmed_root, "S 200607", require_confirmed_visuals=True)
    assert pkg["stats"]["admitted_visual_count"] == 1
    assert pkg["stats"]["excluded_hidden_count"] == 1
    block = pkg["visual_blocks"][0]
    assert block["before_paragraph_id"] == "71"
    assert block["source_modality"] == "visual"
    assert pkg["visual_source_attestations"] == {block["locator"]: block["svg_sha256"]}
    proj = project_argument_source(pkg)
    assert len(proj.visual_blocks) == 1
    assert proj.visual_blocks[0].binding_kind == "sidecar_svg"


def test_argument_source_rejects_tampered_svg(tmp_path):
    root = _setup_sermon(tmp_path, with_slides=True, confirmed=True)
    svg_path = root / "transcript_review/S 200607/assets/a1/reconstruction.svg"
    svg_path.write_text("<svg>tampered</svg>", encoding="utf-8")
    with pytest.raises(ReviewError, match="雜湊驗證失敗"):
        build_argument_source_package(root, "S 200607")


def test_argument_source_http_endpoint(tmp_path, monkeypatch):
    root = _setup_sermon(tmp_path, with_slides=True, confirmed=True)
    monkeypatch.setattr(tr_router, "authenticated_actor", lambda req, body=b"": "user@example.com")
    monkeypatch.setattr(ReviewStore, "permissions", lambda self, actor: {"read"})
    app = FastAPI()
    app.include_router(tr_router.create_review_router(root))
    client = TestClient(app)
    res = client.get("/argument_source/S%20200607")
    assert res.status_code == 200
    body = res.json()
    assert body["schema_version"] == SCHEMA_VERSION
    assert body["stats"]["admitted_visual_count"] == 1


@pytest.mark.parametrize("confirmed", [True, False])
def test_unit_generation_pairs_each_api_image_with_its_own_lecture(tmp_path, confirmed):
    import json
    import shutil

    from backend.pipeline import claim_unit_argument as argument
    from backend.pipeline import claim_unit_plan as plan
    from backend.pipeline import evidence_refresh as artifacts
    from backend.pipeline import series_unit_pipeline as pipeline
    from backend.pipeline import series_unit_segmentation as seg
    from backend.pipeline import unit_argument_load as loader

    root = _setup_sermon(tmp_path, confirmed=confirmed)
    item = "S 200607"
    (root / "config" / "sermon_series.json").write_text(json.dumps([{"id": "series", "sermons": ["other", item]}]))
    rows = [{"index": "71", "text": "上一講的問題。"}]
    save_json(root / "script_review" / "other.json", rows)
    save_json(root / "transcript_review" / "other" / "context.json", {
        "script_sha256": hashlib.sha256((root / "script_review" / "other.json").read_bytes()).hexdigest()})
    script = root / "script_review" / f"{item}.json"
    rows = json.loads(script.read_bytes())
    rows[1]["text"] = "選民~~已刪~~的問題。"
    save_json(script, rows)
    path = root / "transcript_review" / item / "context.json"
    context = json.loads(path.read_bytes())
    # A repeat of the same diagram is still a distinct event.
    context["groups"].append(dict(context["groups"][0], id="repeat"))
    if confirmed:
        context["reviews"]["g:repeat"] = context["reviews"]["g:g-c-01"]
    context["script_sha256"] = hashlib.sha256(script.read_bytes()).hexdigest()
    save_json(path, context)

    title, specs = pipeline.discover_lecture_specs("series", root, snapshot_dir=tmp_path / "frozen",
                                                  require_confirmed_visuals=confirmed)
    series = seg.load_series(title, specs)
    assert [p.text for p in series.lectures[1].paragraphs][:1] == ["選民\n的問題。"]
    manifests = seg.compile_unit_manifests(series, {"units": [{"unit_id": "U01",
        "ranges": ["L1-S0001", "L2-S0001"]}]}, tmp_path / "units")
    shutil.rmtree(root)  # All subsequent stages must work from the frozen API responses.
    unit_dir = manifests["U01"].parent

    class Transport:
        backend, model, reasoning_effort = "codex_subscription", "fake", "medium"
        last_usage, last_raw_response = {}, ""
        tasks = []

        def _verify_chatgpt_login(self):
            pass

        def generate_json(self, system, user, schema, *, image_paths=None):
            request = json.loads(user)["items"]
            task = request["task"]
            self.tasks.append(task)
            if task == "creation_unit_plan":
                assert image_paths is None
                return {"runs": [{"first": 1, "group": "G", "question": "揀選？"}], "questions": []}
            slides = request["slide_images"]
            assert len(image_paths) == len(slides) == 2
            assert len({s["locator"] for s in slides}) == 2
            assert request["slide_paragraphs"] == [dict(source_id=item, paragraph="S0001",
                                                       paragraph_id="71", text="選民\n的問題。")]
            for slide, image in zip(slides, image_paths, strict=True):
                raw = image.read_bytes()
                assert raw.startswith(b"\x89PNG") and hashlib.sha256(raw).hexdigest() == slide["png_sha256"]
                assert slide["source_id"] == item and slide["before_paragraph_id"] == "71"
            if task == "creation_claims":
                return {"candidates": []}
            assert task == "creation_unit_connections" and "claims" in request
            return dict(new_nodes=[dict(id="N1", kind="evidence", statement="圖上用語", at=[2])],
                        edges=[], question_states=[], gaps=[])

    transport = Transport()
    ports = artifacts.Models(transport, unit_dir)
    plan.run(manifests["U01"], unit_dir, ports)
    argument.run(unit_dir, unit_dir, ports)
    argument.run(unit_dir, unit_dir, ports)
    assert transport.tasks == ["creation_unit_plan", "creation_claims", "creation_unit_connections"]
    candidate = json.loads((unit_dir / "unit-argument.json").read_bytes())
    assert [s["modality"] for s in candidate["sentences"]] == ["spoken", "visual", "visual", "spoken", "spoken"]
    if confirmed:
        package = loader.unit_argument_to_package(candidate, series_id="series", unit_id="U01")
        loader.validate_merged_package(package, native_relations=True)
        evidence = package["evidence_steps"][0]
        fragment = next(f for f in package["source_fragments"] if f["fragment_id"] == evidence["source_fragment_id"])
        assert fragment["source_modality"] == "visual" and fragment["source_segment_index"] == "71"
        assert fragment["verbatim_excerpt"].startswith("<svg") and fragment["source_id"] == item
    else:
        with pytest.raises(ValueError, match="offline preview"):
            loader.unit_argument_to_package(candidate, series_id="series", unit_id="U01")


def test_project_slide_source_package_keeps_only_admitted_material():
    from backend.pipeline.argument_source import project_slide_source_package
    from backend.pipeline.slide_change_pilot import object_sha

    def sha(data):
        return hashlib.sha256(data).hexdigest()

    png = b"\x89PNG\r\n\x1a\nexample"
    asset = {"href": "/assets/a1", "sha256": sha(png), "mime_type": "image/png"}
    passage = "教授的講解"
    identity = {"item": "sermon", "group_id": "g1", "asset_id": "a1"}
    source = dict(identity, time_ms=1000, capture_ms=1200, before_paragraph_id="71",
                  paragraph_bindings=[
                      {"paragraph_id": "71", "text": passage, "text_sha256": sha(passage.encode()),
                       "role": "layout_anchor_only"},
                      {"paragraph_id": "97", "text": passage, "text_sha256": sha(passage.encode()),
                       "role": "aligned_paragraph_candidate"},
                  ], material_sha256="material-sha", image_sha256=sha(png))
    markdown = "【綠】誤用聖經【/綠】"
    events = [
        dict(source, event_id="text", input_form="reviewed_markdown",
             markdown={"text": markdown, "sha256": sha(markdown.encode())},
             png_asset=dict(asset, href="/assets/text-must-not-be-fetched"),
             svg_path="historical/slide.svg"),
        dict(source, event_id="diagram", input_form="original_png", png_asset=asset),
        dict(source, event_id="empty-spoken", input_form="original_png",
             paragraph_bindings=[{"paragraph_id": "1318", "text": "\n", "text_sha256": sha(b"\n"),
                                  "role": "aligned_paragraph_candidate"}],
             png_asset=dict(asset, href="/assets/no-visible-speech-must-not-be-fetched")),
        dict(source, event_id="layout-only", input_form="reviewed_markdown",
             paragraph_bindings=source["paragraph_bindings"][:1],
             markdown={"text": markdown, "sha256": sha(markdown.encode())}),
        dict(source, event_id="legacy", kind="legacy", input_form="original_png",
             png_asset=dict(asset, href="/assets/legacy-must-stay-on-svg-path")),
    ]
    pending = dict(identity, event_id="unresolved", source_version="editor-v1", status="pending_human")
    pkg = {"schema_version": "slide-source-package.v1", "item": "sermon", "editor_version": "editor-v1",
           "events": events, "events_sha256": object_sha(events), "pending_events": [pending]}
    reads = []

    def read_png(href):
        reads.append(href)
        return png

    def project():
        return project_slide_source_package(pkg, item="sermon", editor_version="editor-v1",
                                            visible_paragraphs={"71": passage, "97": passage, "1318": "\n"}, read_png=read_png)

    projected = project()
    text, diagram = projected["events"]
    assert reads == ["/assets/a1"]
    assert text["markdown"] == markdown and "png" not in text and "png_asset" not in text
    assert "svg_path" not in text
    assert diagram["png"] == png and "markdown" not in diagram
    assert [b["paragraph_id"] for b in text["paragraph_bindings"]] == ["97"]
    assert projected["pending_events"] == [pending]
    assert projected["unbound_events"] == [{
        "item": "sermon", "event_id": "empty-spoken", "time_ms": 1000,
        "material_sha256": "material-sha", "status": "no_visible_explanation",
    }, {
        "item": "sermon", "event_id": "layout-only", "time_ms": 1000,
        "material_sha256": "material-sha", "status": "no_visible_explanation",
    }]

    reads.clear()
    pending["markdown"] = events[0]["markdown"]
    with pytest.raises(ValueError, match="invalid pending slide"):
        project()
    assert reads == []
    del pending["markdown"]

    events[0]["markdown"]["text"] += "變更"
    with pytest.raises(ValueError, match="manifest hash mismatch"):
        project()
    pkg["events_sha256"] = object_sha(events)
    with pytest.raises(ValueError, match="Markdown hash mismatch"):
        project()
    assert reads == []
