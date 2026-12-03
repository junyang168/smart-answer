"""Phase C: Role-tagged constrained synthesis, D3 mechanical verifier, and Extractive Fallback.

Consumes an immutable ``AnswerEvidenceBundle`` produced by ``argument_layer_search`` and enforces:
1. Deterministic abstention for ``unanswered`` / ``insufficient_evidence`` (zero LLM fabrication).
2. Role-tagged constrained JSON synthesis for ``answered`` / ``partial``.
3. Deterministic D3 mechanical verification (5 hard checks):
   - All cited IDs exist in the unit's bundle
   - Every substantive statement carries >= 1 valid citation
   - No ``opposed_positions`` (``external_position``) ID cited as professor's positive conclusion
   - Mandatory coverage of all ``qualifies`` neighbors attached to core claims
   - Status consistency (``partial`` requires non-empty ``boundary_note``)
4. Max 1 automatic retry with explicit violation feedback -> Extractive Fallback if still failing.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from backend.pipeline import argument_review
from backend.pipeline.argument_layer_search import ArgumentLayerSearchEngine, run_eval_m1_m3

ROLE_LABELS = {
    "primary_exegesis": "主講釋經",
    "secondary_passage": "重點對照經文",
    "incidental_citation": "其他講道中的順帶引用佐證",
    "topic_only": "主題論證",
}

DEFAULT_SYNTHESIS_MODEL = "gpt-6.2-sol"
DEFAULT_REASONING_EFFORT = "low"

SYNTHESIS_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["editorial_guide", "boundary_note", "unit_cards"],
    "properties": {
        "editorial_guide": {"type": "string"},
        "boundary_note": {"type": "string"},
        "unit_cards": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["unit_key", "conclusions", "evidence", "qualifiers", "opposed_positions"],
                "properties": {
                    "unit_key": {"type": "string"},
                    "conclusions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "citations"],
                            "properties": {
                                "text": {"type": "string"},
                                "citations": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "citations"],
                            "properties": {
                                "text": {"type": "string"},
                                "citations": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                    "qualifiers": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "citations"],
                            "properties": {
                                "text": {"type": "string"},
                                "citations": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                    "opposed_positions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "citations"],
                            "properties": {
                                "text": {"type": "string"},
                                "citations": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
            },
        },
    },
}


def _local_id(object_id: str) -> str:
    """Extract local node ID suffix (e.g. ``UA-...-U09-C005`` -> ``C005``)."""
    return object_id.rsplit("-", 1)[-1]


def _unit_node_maps(unit: dict[str, Any]) -> dict[str, Any]:
    """Build lookup tables for a single unit in an ``AnswerEvidenceBundle``."""
    valid_full: set[str] = set()
    local_to_full: dict[str, str] = {}
    opposed_full: set[str] = set()
    core_claim_full: set[str] = set()
    node_by_full: dict[str, dict[str, Any]] = {}

    for col_key in ("claims", "questions", "evidence_steps", "observations", "opposed_positions"):
        for item in unit.get(col_key) or []:
            oid = str(item["object_id"])
            valid_full.add(oid)
            local_to_full[_local_id(oid)] = oid
            local_to_full[oid] = oid
            node_by_full[oid] = item
            if col_key == "opposed_positions":
                opposed_full.add(oid)
            if col_key == "claims" and item.get("role") == "core":
                core_claim_full.add(oid)

    # Required qualifiers: the qualifying node (from_id) of any 'qualifies' edge targeting a core claim
    required_qualifiers: set[str] = set()
    for e in unit.get("edges") or []:
        if e.get("relation_type") != "qualifies":
            continue
        fid = str(e["from_id"])
        tid = str(e["to_id"])
        if tid in core_claim_full and fid in valid_full and fid not in opposed_full:
            required_qualifiers.add(fid)

    return {
        "valid_full": valid_full,
        "local_to_full": local_to_full,
        "opposed_full": opposed_full,
        "core_claim_full": core_claim_full,
        "required_qualifiers": required_qualifiers,
        "node_by_full": node_by_full,
    }


def _resolve_citation(raw_cid: str, local_to_full: dict[str, str]) -> Optional[str]:
    cleaned = str(raw_cid or "").strip().strip("[]")
    return local_to_full.get(cleaned)


def verify_d3_answer(
    bundle: dict[str, Any],
    structured_answer: dict[str, Any],
) -> list[str]:
    """Run all 5 deterministic D3 checks. Returns a list of violation strings (empty = PASS)."""
    violations: list[str] = []
    status = str(bundle.get("answer_status") or "")

    if not isinstance(structured_answer, dict):
        return ["output_not_json_object"]

    if status == "partial":
        bnote = str(structured_answer.get("boundary_note") or "").strip()
        if len(bnote) < 6:
            violations.append("status_consistency: partial answer must provide a non-empty boundary_note explaining the gap")

    bundle_units = {u["unit_key"]: u for u in (bundle.get("units") or [])}
    cards = structured_answer.get("unit_cards")
    if not isinstance(cards, list) or not cards:
        if status in {"answered", "partial"} and bundle_units:
            violations.append("missing_unit_cards: answered/partial response must include at least one unit_card")
        return violations

    seen_units: set[str] = set()
    for idx, card in enumerate(cards):
        if not isinstance(card, dict):
            violations.append(f"card[{idx}]: not a JSON object")
            continue
        ukey = str(card.get("unit_key") or "")
        if ukey not in bundle_units:
            violations.append(f"card[{idx}]: unit_key {ukey!r} is not in AnswerEvidenceBundle")
            continue
        seen_units.add(ukey)
        maps = _unit_node_maps(bundle_units[ukey])
        local_to_full = maps["local_to_full"]
        opposed_full = maps["opposed_full"]
        req_quals = maps["required_qualifiers"]

        cited_in_qualifiers: set[str] = set()
        cited_anywhere_in_card: set[str] = set()

        for section in ("conclusions", "evidence", "qualifiers", "opposed_positions"):
            items = card.get(section) or []
            if not isinstance(items, list):
                violations.append(f"{ukey}.{section}: must be a list")
                continue
            for j, item in enumerate(items):
                if not isinstance(item, dict):
                    violations.append(f"{ukey}.{section}[{j}]: must be an object with text and citations")
                    continue
                text = str(item.get("text") or "").strip()
                cits = item.get("citations") or []
                if not text:
                    continue
                # Rule 2: no ungrounded substantive statement
                if not isinstance(cits, list) or not cits:
                    violations.append(f"{ukey}.{section}[{j}]: missing citations for substantive statement")
                    continue
                for raw_cid in cits:
                    full_id = _resolve_citation(raw_cid, local_to_full)
                    # Rule 1: citation existence in bundle
                    if not full_id:
                        violations.append(
                            f"{ukey}.{section}[{j}]: citation {raw_cid!r} does not exist in unit {ukey} bundle"
                        )
                        continue
                    cited_anywhere_in_card.add(full_id)
                    if section == "qualifiers":
                        cited_in_qualifiers.add(full_id)
                    # Rule 3: attribution isolation — opposed_positions cannot be cited as professor's positive stance
                    if section in {"conclusions", "qualifiers"} and full_id in opposed_full:
                        violations.append(
                            f"{ukey}.{section}[{j}]: opposed position {_local_id(full_id)} cannot be cited in {section}"
                        )

        # Rule 4: mandatory qualifier coverage on core claims
        missing_quals = sorted(
            _local_id(qid)
            for qid in req_quals
            if qid not in cited_in_qualifiers
        )
        if missing_quals:
            violations.append(
                f"{ukey}.qualifiers: omitted mandatory qualifies nodes attached to core claims: {missing_quals}"
            )

    # Ensure top-1 unit from bundle is present in unit_cards
    top_ukey = (bundle.get("units") or [{}])[0].get("unit_key")
    if top_ukey and top_ukey not in seen_units:
        violations.append(f"missing_top_unit: top ranked unit {top_ukey} must be included in unit_cards")

    return violations


def build_extractive_fallback(bundle: dict[str, Any]) -> dict[str, Any]:
    """Deterministically build a D3-compliant structured answer directly from the bundle."""
    status = str(bundle.get("answer_status") or "insufficient_evidence")
    units = bundle.get("units") or []

    if status in {"unanswered", "insufficient_evidence"}:
        open_qs: list[str] = []
        for u in units:
            for q in u.get("questions") or []:
                if q.get("answer_state") == "open":
                    open_qs.append(f"{u['unit_key']} {_local_id(q['object_id'])}：{q['text']}")
        if status == "unanswered":
            guide = "現有已整理的講道論證層記錄了此問題，但標記為尚未回答（open），系統不以一般神學知識代答。"
        else:
            guide = "現有已整理的講道論證層（2011 / 2012 / 2014 三個系列）未涵蓋此經文或主題，系統不以一般聖經知識補答。"
        boundary = (
            "待研究問題：" + "；".join(open_qs)
            if open_qs
            else f"缺口原因：{bundle.get('status_reason') or status}"
        )
        return {
            "editorial_guide": guide,
            "boundary_note": boundary,
            "unit_cards": [],
        }

    cards: list[dict[str, Any]] = []
    for u in units:
        maps = _unit_node_maps(u)
        req_quals = maps["required_qualifiers"]
        conclusions = [
            {"text": c["text"], "citations": [_local_id(c["object_id"])]}
            for c in (u.get("claims") or [])
            if c.get("role") == "core" and c["object_id"] not in req_quals
        ]
        if not conclusions:
            conclusions = [
                {"text": c["text"], "citations": [_local_id(c["object_id"])]}
                for c in (u.get("claims") or [])[:3]
            ]
        evidence = [
            {"text": ev["text"], "citations": [_local_id(ev["object_id"])]}
            for ev in (u.get("evidence_steps") or []) + (u.get("observations") or [])
            if ev["object_id"] not in req_quals
        ][:8]
        qualifiers = [
            {"text": maps["node_by_full"][qid]["text"], "citations": [_local_id(qid)]}
            for qid in sorted(req_quals)
            if qid in maps["node_by_full"]
        ]
        opposed = [
            {"text": p["text"], "citations": [_local_id(p["object_id"])]}
            for p in (u.get("opposed_positions") or [])
        ]
        cards.append(
            {
                "unit_key": u["unit_key"],
                "conclusions": conclusions,
                "evidence": evidence,
                "qualifiers": qualifiers,
                "opposed_positions": opposed,
            }
        )

    role_summary = "、".join(
        f"{u['unit_key']}（{ROLE_LABELS.get(u['passage_match_role'], u['passage_match_role'])}）"
        for u in units
    )
    guide = f"（編輯導引・結構化抽取輸出）共在 {len(units)} 個單元找到相關論證：{role_summary}。以下按單元並列呈現，不做跨講合併。"
    boundary = ""
    if status == "partial":
        if bundle.get("status_reason") == "only_incidental_citation_no_primary_exegesis":
            boundary = "現有已整理語料沒有針對此段經文的逐節主講釋經，以下僅為教授講解其他經文時順帶引用作佐證的論述。"
        else:
            boundary = "現有講道僅部分回答此問題，其餘未決處系統不以一般知識補齊。"

    return {
        "editorial_guide": guide,
        "boundary_note": boundary,
        "unit_cards": cards,
    }


def build_synthesis_prompt(
    bundle: dict[str, Any],
    *,
    prior_violations: Optional[list[str]] = None,
) -> str:
    """Build role-tagged constrained synthesis prompt strictly scoped to ``bundle``."""
    status = bundle["answer_status"]
    unit_blocks: list[str] = []
    for u in bundle.get("units") or []:
        maps = _unit_node_maps(u)
        req_quals = maps["required_qualifiers"]
        role_zh = ROLE_LABELS.get(u["passage_match_role"], u["passage_match_role"])
        lines = [
            f"=== UNIT {u['unit_key']} | 角色: {role_zh} | 主講經文: {u.get('primary_passage') or '無'} | 標題: {u.get('unit_title') or ''} | 狀態: {u['review_status']} ===",
            "[教授主張]",
        ]
        for c in u.get("claims") or []:
            tag = " [必引限定]" if c["object_id"] in req_quals else ""
            lines.append(f"  - {_local_id(c['object_id'])}{tag}: {c['text']}")
        lines.append("[論據與觀察]")
        for ev in (u.get("evidence_steps") or []) + (u.get("observations") or []):
            tag = " [必引限定]" if ev["object_id"] in req_quals else ""
            lines.append(f"  - {_local_id(ev['object_id'])}{tag}: {ev['text']}")
        if u.get("questions"):
            lines.append("[原課堂問題]")
            for q in u["questions"]:
                lines.append(f"  - {_local_id(q['object_id'])} ({q.get('answer_state')}): {q['text']}")
        if req_quals:
            lines.append("[限定條件（qualifies 邊，必須全部在 qualifiers 區塊引用）]")
            for qid in sorted(req_quals):
                node = maps["node_by_full"].get(qid)
                if node:
                    lines.append(f"  - {_local_id(qid)}: {node['text']}")
        if u.get("opposed_positions"):
            lines.append("[教授反駁的外方立場（external_position，嚴禁寫成教授立場）]")
            for p in u["opposed_positions"]:
                lines.append(f"  - {_local_id(p['object_id'])}: {p['text']}")
        unit_blocks.append("\n".join(lines))

    retry_block = ""
    if prior_violations:
        retry_block = (
            "\n\n【重要：上一版輸出未通過 D3 機械驗票，請修正以下所有違規項目】\n"
            + "\n".join(f"- {v}" for v in prior_violations)
        )

    return f"""你是王守仁教授聖經講論文庫的忠實問答整理器。你只能根據下方提供的 AnswerEvidenceBundle 作答，嚴禁加入任何教授未講的外部聖經或神學知識。

使用者問題：{bundle['query']}
程式鎖定之回答狀態：{status}（原因：{bundle.get('status_reason')}）

嚴格規則：
1. 只能輸出合法 JSON，結構為：
   {{
     "editorial_guide": "一兩句編輯導引，說明命中了幾個單元及各自切入角度，不強行把不同單元合併成單一黃金結論",
     "boundary_note": "回答邊界與語料缺口說明（當狀態為 partial 時必填，須明說缺口或僅為順帶引用）",
     "unit_cards": [
       {{
         "unit_key": "必須完全符合下方 UNIT 的 unit_key",
         "conclusions": [{{"text": "教授在此單元的直接結論", "citations": ["C001"]}}],
         "evidence": [{{"text": "支撐此結論的經文/原文/例子論據", "citations": ["N1"]}}],
         "qualifiers": [{{"text": "限定條件或自我修正", "citations": ["C010"]}}],
         "opposed_positions": [{{"text": "教授所反駁的外方立場", "citations": ["N3"]}}]
       }}
     ]
   }}
2. 每條 text 的 citations 陣列必須至少包含 1 個該 UNIT 內實際存在的本地 ID（如 "C001", "N5"），不得引用其他單元或不存在的 ID。
3. 標有「教授反駁的外方立場」的 ID 只能放進 opposed_positions，嚴禁放進 conclusions 或 qualifiers。
4. 標有 [必引限定] 或列於「限定條件」區塊的所有 ID，必須全部出現在對應單元的 qualifiers 陣列的 citations 中，不可遺漏。
5. 至少必須包含排第 1 的單元，並按並列順序整理相關單元。

以下為本次鎖定的證據包：
{chr(10).join(unit_blocks)}{retry_block}
"""


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object found in model output")
    return json.loads(text[start : end + 1])


def _default_codex_llm(
    prompt: str,
    model: str = DEFAULT_SYNTHESIS_MODEL,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> str:
    from dotenv import load_dotenv
    from backend.pipeline.codex_subscription_client import CodexSubscriptionClient

    load_dotenv(".env")
    client = CodexSubscriptionClient(model=model, reasoning_effort=reasoning_effort)
    data = client.generate_json(
        "你是王守仁教授聖經講論文庫的忠實問答整理器。只能根據輸入的 AnswerEvidenceBundle 作答，嚴禁引入外部知識，嚴格遵守引用與歸屬規則。",
        prompt,
        SYNTHESIS_RESPONSE_SCHEMA,
        timeout_seconds=120,
    )
    return json.dumps(data, ensure_ascii=False)


def _default_gemini_llm(prompt: str, model: str = "gemini-2.5-flash") -> str:
    from google.genai import types
    from backend.api.gemini_client import gemini_client

    cfg = types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.1,
        thinking_config=types.ThinkingConfig(thinking_budget=0),
    )
    resp = gemini_client.generate_raw(
        model=model,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text=prompt)])],
        config=cfg,
    )
    return resp.text or ""


def _call_synthesis_model(
    prompt: str,
    model: str = DEFAULT_SYNTHESIS_MODEL,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> str:
    if model.startswith("gemini-"):
        return _default_gemini_llm(prompt, model=model)
    return _default_codex_llm(prompt, model=model, reasoning_effort=reasoning_effort)


def render_answer_markdown(
    bundle: dict[str, Any],
    structured: dict[str, Any],
    *,
    d3_fallback: bool = False,
) -> str:
    """Render verified structured answer to readable Chinese Markdown with numbered citations."""
    lines: list[str] = []
    status = bundle["answer_status"]
    status_zh = {
        "answered": "現有資料足以回答",
        "partial": "現有資料只能部分回答",
        "unanswered": "現有語料未回答（待研究問題）",
        "insufficient_evidence": "現有語料未涵蓋此問題",
    }.get(status, status)
    scope_tag = "內部候選資料（candidate，未經正式審核）" if bundle["access_scope"] == "internal" else "公開已審核資料"

    lines.append(f"**回答狀態**：{status_zh} ｜ **範圍**：{scope_tag}")
    if d3_fallback:
        lines.append("> ⚠️ 本題觸發 D3 機械驗票降級（Extractive Fallback），以下直接呈現經驗證之結構化證據。")
    lines.append("")
    if structured.get("editorial_guide"):
        lines.append(f"**導引**：{structured['editorial_guide']}")
        lines.append("")
    if structured.get("boundary_note"):
        lines.append(f"**回答邊界**：{structured['boundary_note']}")
        lines.append("")

    units_by_key = {u["unit_key"]: u for u in (bundle.get("units") or [])}
    cit_index: dict[tuple[str, str], int] = {}
    cit_list: list[tuple[int, str, str, str]] = []

    def _num(ukey: str, local_id: str) -> str:
        key = (ukey, local_id)
        if key not in cit_index:
            idx = len(cit_list) + 1
            cit_index[key] = idx
            u = units_by_key.get(ukey, {})
            maps = _unit_node_maps(u) if u else {"local_to_full": {}, "node_by_full": {}}
            full_id = maps["local_to_full"].get(local_id, local_id)
            node = maps["node_by_full"].get(full_id, {})
            cit_list.append((idx, ukey, local_id, str(node.get("text") or "")[:60]))
        return f"[{cit_index[key]}]"

    for card in structured.get("unit_cards") or []:
        ukey = card["unit_key"]
        u = units_by_key.get(ukey, {})
        role_zh = ROLE_LABELS.get(u.get("passage_match_role", ""), "")
        lines.append(
            f"### {ukey} — {u.get('unit_title') or ''}（{role_zh}｜主講經文：{u.get('primary_passage') or '無'}｜狀態：`{u.get('review_status')}`）"
        )
        for label, sec in (
            ("結論主張", "conclusions"),
            ("論據與觀察", "evidence"),
            ("限定條件", "qualifiers"),
            ("教授反駁的外方立場", "opposed_positions"),
        ):
            items = card.get(sec) or []
            if not items:
                continue
            lines.append(f"- **{label}**：")
            for it in items:
                nums = "".join(_num(ukey, c) for c in (it.get("citations") or []))
                lines.append(f"  - {it['text']} {nums}")
        lines.append("")

    if bundle.get("overflow_units"):
        ov = "、".join(
            f"{o['unit_key']}（{o.get('unit_title') or o.get('primary_passage') or ''}）"
            for o in bundle["overflow_units"][:6]
        )
        lines.append(f"**其他相關單元索引**：{ov}")
        lines.append("")

    if cit_list:
        lines.append("**引用節點對照**：")
        for idx, ukey, lid, preview in cit_list:
            lines.append(f"- [{idx}] `{ukey}` / `{lid}`：{preview}")

    return "\n".join(lines).strip()


def synthesize_grounded_answer(
    bundle: dict[str, Any],
    *,
    llm_fn: Optional[Callable[[str], str]] = None,
    model: str = DEFAULT_SYNTHESIS_MODEL,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> dict[str, Any]:
    """Synthesize a D3-verified answer from ``bundle`` with max 1 retry -> Extractive Fallback."""
    status = bundle["answer_status"]

    # Deterministic abstention without LLM call for unanswered / insufficient_evidence
    if status in {"unanswered", "insufficient_evidence"}:
        structured = build_extractive_fallback(bundle)
        return {
            "bundle_id": bundle["bundle_id"],
            "bundle_sha256": bundle["bundle_sha256"],
            "answer_status": status,
            "status_reason": bundle["status_reason"],
            "d3_passed": True,
            "d3_attempts": 0,
            "d3_fallback": False,
            "d3_violations": [],
            "structured_answer": structured,
            "markdown": render_answer_markdown(bundle, structured, d3_fallback=False),
        }

    call_llm = llm_fn or (lambda p: _call_synthesis_model(p, model=model, reasoning_effort=reasoning_effort))
    prior_violations: Optional[list[str]] = None
    last_violations: list[str] = []

    for attempt in (1, 2):
        prompt = build_synthesis_prompt(bundle, prior_violations=prior_violations)
        try:
            raw = call_llm(prompt)
            structured = _extract_json_object(raw)
            violations = verify_d3_answer(bundle, structured)
        except Exception as exc:
            violations = [f"llm_or_json_error: {type(exc).__name__}: {exc}"]
            structured = {}

        if not violations:
            return {
                "bundle_id": bundle["bundle_id"],
                "bundle_sha256": bundle["bundle_sha256"],
                "answer_status": status,
                "status_reason": bundle["status_reason"],
                "d3_passed": True,
                "d3_attempts": attempt,
                "d3_fallback": False,
                "d3_violations": [],
                "structured_answer": structured,
                "markdown": render_answer_markdown(bundle, structured, d3_fallback=False),
            }
        prior_violations = violations
        last_violations = violations

    # Both attempts failed -> Extractive Fallback
    fallback = build_extractive_fallback(bundle)
    return {
        "bundle_id": bundle["bundle_id"],
        "bundle_sha256": bundle["bundle_sha256"],
        "answer_status": status,
        "status_reason": bundle["status_reason"],
        "d3_passed": False,
        "d3_attempts": 2,
        "d3_fallback": True,
        "d3_violations": last_violations,
        "structured_answer": fallback,
        "markdown": render_answer_markdown(bundle, fallback, d3_fallback=True),
    }


def run_full_eval(
    engine: ArgumentLayerSearchEngine,
    eval_key_path: Path,
    *,
    llm_fn: Optional[Callable[[str], str]] = None,
    model: str = DEFAULT_SYNTHESIS_MODEL,
) -> dict[str, Any]:
    """Run full M1-M4 eval (retrieval + closure + 3-state gate + synthesis + D3 verification)."""
    m1_m3 = run_eval_m1_m3(engine, eval_key_path)
    key_data = json.loads(Path(eval_key_path).read_text(encoding="utf-8"))
    cases = key_data.get("cases") or []

    first_pass = 0
    retry_pass = 0
    fallbacks = 0
    synth_cases = 0
    qa_reports: list[dict[str, Any]] = []

    import sys
    for c in cases:
        bundle = engine.build_evidence_bundle(c["question"])
        res = synthesize_grounded_answer(bundle, llm_fn=llm_fn, model=model)
        print(
            f"[eval] {c['id']} status={res['answer_status']} d3_passed={res['d3_passed']} attempts={res['d3_attempts']} fallback={res['d3_fallback']}",
            file=sys.stderr,
            flush=True,
        )
        if res["d3_attempts"] > 0:
            synth_cases += 1
            if res["d3_passed"] and res["d3_attempts"] == 1:
                first_pass += 1
            elif res["d3_passed"] and res["d3_attempts"] == 2:
                retry_pass += 1
            else:
                fallbacks += 1
        qa_reports.append(
            {
                "id": c["id"],
                "answer_status": res["answer_status"],
                "d3_passed": res["d3_passed"],
                "d3_attempts": res["d3_attempts"],
                "d3_fallback": res["d3_fallback"],
                "d3_violations": res["d3_violations"],
                "markdown_preview": res["markdown"][:280],
            }
        )

    m1_m3["metrics"]["M4_d3_first_pass_rate"] = round(first_pass / synth_cases, 4) if synth_cases else 1.0
    m1_m3["metrics"]["M4_d3_first_pass_hits"] = f"{first_pass}/{synth_cases}"
    m1_m3["metrics"]["M4_d3_retry_pass_hits"] = f"{retry_pass}/{synth_cases}"
    m1_m3["metrics"]["M4_d3_fallback_count"] = fallbacks
    m1_m3["metrics"]["M4_d3_fallback_rate"] = round(fallbacks / synth_cases, 4) if synth_cases else 0.0
    m1_m3["qa_cases"] = qa_reports
    return m1_m3


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", default=None)
    parser.add_argument("--eval-key", type=Path, default=None)
    parser.add_argument("--model", default=DEFAULT_SYNTHESIS_MODEL)
    parser.add_argument("--scope", choices=("internal", "public"), default="internal")
    args = parser.parse_args(argv)

    with argument_review.connect() as conn:
        engine = ArgumentLayerSearchEngine.from_connection(conn, access_scope=args.scope)

    if args.eval_key:
        report = run_full_eval(engine, args.eval_key, model=args.model)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.query:
        bundle = engine.build_evidence_bundle(args.query)
        res = synthesize_grounded_answer(bundle, model=args.model)
        print(res["markdown"])
        return 0
    parser.error("specify --query or --eval-key")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
