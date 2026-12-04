"""Argument-Layer-grounded Search, Directed Subgraph Closure, and AnswerEvidenceBundle builder.

Implements Phase B of ``docs/wang-knowledge-platform/40-qa-search/argument_layer_qa_search_design_v1.md``:
- Normalized Traditional/Simplified text folding (OpenCC s2t)
- 3-tier Scripture range parsing (Arabic + Chinese numerals, primary/secondary/incidental roles)
- 5-collection hybrid recall (Scripture overlap + CJK bigram/ASCII BM25 + optional embeddings via RRF)
- Directed asymmetric subgraph closure over ``wang_knowledge.edges`` (100% qualifies/refutes closure)
- Pre-generation 3-state abstention gate & immutable SHA-bound ``AnswerEvidenceBundle``
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from opencc import OpenCC

from backend.api.scripture import chinese_number
from backend.api.sermon_search.bible_refs import ALIAS_TO_BOOK, BOOKS
from backend.pipeline import argument_review

SEMANTIC_COLLECTIONS = (
    "claims",
    "questions",
    "evidence_steps",
    "observations",
    "position_nodes",
)

_S2T = OpenCC("s2t")

# Build book alias regex sorted longest-first, including Traditional & Simplified aliases.
_BOOK_ALIASES: dict[str, str] = {}
for _osis, _zh, _aliases in BOOKS:
    for _a in _aliases:
        _BOOK_ALIASES[_S2T.convert(_a).lower()] = _osis
        _BOOK_ALIASES[_a.lower()] = _osis

_SORTED_BOOK_PAT = "|".join(re.escape(k) for k in sorted(_BOOK_ALIASES, key=len, reverse=True))
_ZH_NUM_CHARS = "零一二三四五六七八九十百兩两"
_NUM_PAT = rf"(?:\d{{1,3}}|[{_ZH_NUM_CHARS}]{{1,4}})"
_DASH_PAT = r"[-–—~至到]"

# Matches book + chapter (+ optional verse / range), supporting both Arabic and Chinese numerals.
# Examples: 太11:12, 馬太福音 11 章 12 節, 太十六13–23, 林前十二至十四章, 申24:1–4, 徒15
_SCRIPTURE_RE = re.compile(
    rf"(?P<book>{_SORTED_BOOK_PAT})\s*"
    rf"(?P<ch1>{_NUM_PAT})\s*"
    rf"(?:"
    rf"(?:[:：]|章)\s*(?P<v1>{_NUM_PAT})?\s*(?:節|节)?"
    rf"(?:\s*{_DASH_PAT}\s*(?:(?P<ch2>{_NUM_PAT})\s*(?:[:：]|章)\s*)?(?P<v2>{_NUM_PAT})\s*(?:章|節|节)?)?"
    rf"|"
    rf"(?P<bare_v1>\d{{1,3}})(?:\s*{_DASH_PAT}\s*(?P<bare_v2>\d{{1,3}}))?"
    rf"|"
    rf"\s*{_DASH_PAT}\s*(?P<ch_range_end>{_NUM_PAT})\s*章?"
    rf")?",
    re.IGNORECASE,
)

# Short single-char book aliases that frequently collide with ordinary Chinese prose unless
# followed immediately by a chapter/verse indicator.
_AMBIGUOUS_SINGLE_CHAR_BOOKS = frozenset(
    {"出", "民", "申", "書", "书", "士", "得", "拉", "尼", "斯", "伯", "詩", "诗",
     "箴", "傳", "传", "歌", "賽", "赛", "耶", "哀", "結", "结", "但", "何", "珥",
     "摩", "俄", "拿", "彌", "弥", "鴻", "鸿", "哈", "番", "該", "该", "亞", "亚",
     "瑪", "玛", "可", "路", "約", "约", "徒", "羅", "罗", "加", "弗", "腓", "西",
     "多", "門", "门", "來", "来", "雅", "猶", "犹", "啟", "启"}
)


def normalize_text(text: str) -> str:
    """Fold Simplified -> Traditional and lowercase ASCII for uniform matching."""
    if not text:
        return ""
    return _S2T.convert(text).lower().strip()


def _parse_int(token: Optional[str]) -> Optional[int]:
    if not token:
        return None
    t = token.strip()
    if t.isdigit():
        return int(t)
    val = chinese_number(t)
    return int(val) if val is not None else None


@dataclass(frozen=True)
class ScriptureRange:
    book: str
    start_ch: int
    start_v: int
    end_ch: int
    end_v: int

    def overlaps(self, other: "ScriptureRange") -> bool:
        if self.book != other.book:
            return False
        s1 = (self.start_ch, self.start_v)
        e1 = (self.end_ch, self.end_v)
        s2 = (other.start_ch, other.start_v)
        e2 = (other.end_ch, other.end_v)
        return s1 <= e2 and s2 <= e1

    def to_dict(self) -> dict[str, Any]:
        return {
            "book": self.book,
            "start_ch": self.start_ch,
            "start_v": self.start_v,
            "end_ch": self.end_ch,
            "end_v": self.end_v,
        }


def extract_scripture_ranges(text: str, *, strict_single_char: bool = True) -> list[ScriptureRange]:
    """Extract normalized ScriptureRange objects from Chinese/English text."""
    if not text:
        return []
    folded = _S2T.convert(text)
    results: list[ScriptureRange] = []
    seen: set[ScriptureRange] = set()

    for m in _SCRIPTURE_RE.finditer(folded):
        raw_book = m.group("book")
        book = _BOOK_ALIASES.get(raw_book.lower())
        if not book:
            continue
        raw_span = m.group(0)
        # Guard against single-char prose collisions like "可以三", "約有一", "傳一"
        if strict_single_char and len(raw_book) == 1 and raw_book in _AMBIGUOUS_SINGLE_CHAR_BOOKS:
            if not any(ch in raw_span for ch in (":", "：", "章", "節", "节")) and not re.search(r"\d", raw_span):
                continue
            # Also require digit or 章/節/: for single-char aliases
            if not re.search(r"[:：章節节\d]", raw_span[1:]):
                continue

        ch1 = _parse_int(m.group("ch1"))
        if ch1 is None or ch1 <= 0 or ch1 > 150:
            continue

        v1 = _parse_int(m.group("v1"))
        ch2 = _parse_int(m.group("ch2"))
        v2 = _parse_int(m.group("v2"))
        bare_v1 = _parse_int(m.group("bare_v1"))
        bare_v2 = _parse_int(m.group("bare_v2"))
        ch_range_end = _parse_int(m.group("ch_range_end"))

        if bare_v1 is not None:
            # e.g., 太十六13–23
            start_ch, start_v = ch1, bare_v1
            end_ch = ch1
            end_v = bare_v2 if bare_v2 is not None else bare_v1
        elif ch_range_end is not None:
            # e.g., 太5–7 or 林前十二至十四章
            start_ch, start_v = ch1, 1
            end_ch, end_v = max(ch1, ch_range_end), 999
        elif v1 is not None:
            start_ch, start_v = ch1, v1
            if ch2 is not None:
                end_ch = ch2
                end_v = v2 if v2 is not None else 999
            elif v2 is not None:
                end_ch, end_v = ch1, v2
            else:
                end_ch, end_v = ch1, v1
        elif v2 is not None and "章" in raw_span:
            # e.g., 太5章–7章
            start_ch, start_v = ch1, 1
            end_ch, end_v = max(ch1, v2), 999
        else:
            # Whole chapter reference (e.g., 徒15, 林前7, 馬太福音25章)
            # For single-char ambiguous books, avoid bare "可1" matching "可一個人"
            if strict_single_char and len(raw_book) == 1 and raw_book in _AMBIGUOUS_SINGLE_CHAR_BOOKS:
                if not re.search(r"[:：章\d]", raw_span[1:]):
                    continue
            start_ch, start_v, end_ch, end_v = ch1, 1, ch1, 999

        if start_v <= 0:
            start_v = 1
        if end_v <= 0:
            end_v = 999
        if (end_ch, end_v) < (start_ch, start_v):
            end_ch, end_v = start_ch, start_v

        sr = ScriptureRange(book, start_ch, start_v, end_ch, end_v)
        if sr not in seen:
            seen.add(sr)
            results.append(sr)

    return results


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WORD_TOKEN_RE = re.compile(
    r"[a-z0-9_ēōūāī\u0370-\u03ff\u1f00-\u1fff\u0590-\u05ff]+",
    re.IGNORECASE,
)


def _strip_diacritics(token: str) -> str:
    """Fold Greek/Hebrew/Latin accents & breathings (e.g. βιασταὶ -> βιασται, mēpote -> mepote)."""
    decomposed = unicodedata.normalize("NFD", token)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
_STOP_BIGRAMS = frozenset(
    {
        "教授", "什麼", "怎麼", "如何", "為什", "意思", "這個", "那個",
        "我們", "他們", "自己", "可以", "不是", "沒有", "就是", "因為", "所以",
        "關於", "問題", "解釋", "釋經", "聖經", "講道", "福音", "馬太", "太福",
        "裡面", "這裡", "那裡", "一個", "這些", "那些", "是否", "有沒有", "哪些",
        "以及", "還是", "或者", "應該", "應當", "怎樣", "看待", "理解",
        "經文", "系列", "三個", "綜合", "地位", "具體", "前提",
        "今天", "現在", "當時", "以後", "以前", "時候", "地方", "這樣", "那樣",
        "如果", "雖然", "但是", "因此", "不過", "其實", "而且", "有些", "很多",
        "非常", "比較", "必須", "已經", "一直", "一定", "可能", "好像", "是不是",
    }
)


def tokenize_for_bm25(text: str) -> list[str]:
    """Produce CJK bigrams + diacritic-folded Latin/Greek/Hebrew tokens after s2t folding."""
    norm = normalize_text(text)
    tokens: list[str] = []
    # Latin / Greek / Hebrew word tokens (e.g. inclusio, mēpote, βιασταὶ, βιάζεται)
    for m in _WORD_TOKEN_RE.finditer(norm):
        tok = _strip_diacritics(m.group(0))
        if len(tok) >= 2:
            tokens.append(tok)
    # Strip inline quotation marks so 「神」字 / 「天」 still form CJK bigrams with neighbors
    cjk_norm = re.sub(r"[「」『』\"'“”‘’]", "", norm)
    # Contiguous CJK runs -> overlapping bigrams (and single char if length 1)
    run: list[str] = []
    for ch in cjk_norm:
        if _CJK_RE.match(ch):
            run.append(ch)
        else:
            if len(run) == 1:
                tokens.append(run[0])
            elif len(run) >= 2:
                for i in range(len(run) - 1):
                    bg = run[i] + run[i + 1]
                    if bg not in _STOP_BIGRAMS:
                        tokens.append(bg)
            run = []
    if len(run) == 1:
        tokens.append(run[0])
    elif len(run) >= 2:
        for i in range(len(run) - 1):
            bg = run[i] + run[i + 1]
            if bg not in _STOP_BIGRAMS:
                tokens.append(bg)
    return tokens


def _node_text(collection: str, payload: dict[str, Any]) -> str:
    if collection == "questions":
        return str(payload.get("text") or "")
    if collection == "position_nodes":
        return str(payload.get("title") or "")
    return str(payload.get("statement") or "")


def _unit_key_from_object_id(object_id: str) -> Optional[str]:
    """Parse ``UA-{series_id}-{unit_id}-{local_id}`` -> ``{series_id}/{unit_id}``."""
    m = re.match(r"^UA-(.+?)-(U\d+)-", object_id)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}"


class ArgumentLayerSearchEngine:
    """In-memory indexed reader over ``wang_knowledge`` (PostgreSQL-backed)."""

    def __init__(
        self,
        *,
        units: dict[str, dict[str, Any]],
        nodes: dict[str, dict[str, Any]],
        edges: list[dict[str, Any]],
        fragments: dict[str, dict[str, Any]],
        documents: dict[str, dict[str, Any]],
        access_scope: str = "internal",
    ) -> None:
        self.access_scope = access_scope
        self.units = units
        self.nodes = nodes
        self.edges = edges
        self.fragments = fragments
        self.documents = documents

        # Build adjacency lists over edges
        self.out_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.in_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            self.out_edges[e["from_id"]].append(e)
            self.in_edges[e["to_id"]].append(e)

        # Precompute normalized scripture ranges per unit and per node
        self.unit_primary_ranges: dict[str, list[ScriptureRange]] = {}
        self.unit_secondary_ranges: dict[str, list[ScriptureRange]] = {}
        for ukey, umeta in units.items():
            self.unit_primary_ranges[ukey] = extract_scripture_ranges(
                str(umeta.get("primary_passage") or ""), strict_single_char=False
            )
            sec: list[ScriptureRange] = []
            for sp in umeta.get("secondary_passages") or []:
                sec.extend(extract_scripture_ranges(str(sp), strict_single_char=False))
            self.unit_secondary_ranges[ukey] = sec

        self.node_scripture_ranges: dict[str, list[ScriptureRange]] = {}
        self.unit_nodes: dict[str, list[str]] = defaultdict(list)

        # Build BM25 index over all 5 semantic node collections
        self._doc_tokens: dict[str, Counter[str]] = {}
        self._doc_len: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._topic_terms_norm: dict[str, set[str]] = {}

        for oid, node in nodes.items():
            ukey = node["unit_key"]
            if ukey:
                self.unit_nodes[ukey].append(oid)
            payload = node["payload"]
            txt = _node_text(node["collection"], payload)
            topics = [str(t) for t in (payload.get("topic_terms") or [])]
            refs_raw = [str(r) for r in (payload.get("scripture_refs") or [])]

            ranges: list[ScriptureRange] = []
            for r in refs_raw:
                ranges.extend(extract_scripture_ranges(r, strict_single_char=False))
            ranges.extend(extract_scripture_ranges(txt, strict_single_char=True))
            # Deduplicate preserving order
            dedup_ranges: list[ScriptureRange] = []
            seen_r: set[ScriptureRange] = set()
            for r in ranges:
                if r not in seen_r:
                    seen_r.add(r)
                    dedup_ranges.append(r)
            self.node_scripture_ranges[oid] = dedup_ranges

            combined = f"{txt} {' '.join(topics)}"
            toks = tokenize_for_bm25(combined)
            counts = Counter(toks)
            self._doc_tokens[oid] = counts
            self._doc_len[oid] = sum(counts.values())
            for tok in counts:
                self._df[tok] += 1
            self._topic_terms_norm[oid] = {normalize_text(t) for t in topics if t}

        self._num_docs = max(1, len(nodes))
        self._avg_dl = sum(self._doc_len.values()) / self._num_docs if nodes else 1.0

    @classmethod
    def from_connection(cls, conn: Any, *, access_scope: str = "internal") -> "ArgumentLayerSearchEngine":
        if access_scope not in {"internal", "public"}:
            raise ValueError(f"unsupported access_scope: {access_scope!r}")

        # Load active unit change_sets
        cs_rows = conn.execute(
            """
            SELECT change_set_id, metadata
              FROM wang_knowledge.change_sets cs
             WHERE source_kind = 'unit_argument_v1'
               AND status = 'applied'
               AND NOT EXISTS (
                   SELECT 1 FROM wang_knowledge.change_sets r
                    WHERE r.status = 'applied'
                      AND r.metadata->>'replaces' = cs.change_set_id
               )
            """
        ).fetchall()
        units: dict[str, dict[str, Any]] = {}
        for cs_id, meta in cs_rows:
            m = dict(meta or {})
            ukey = str(m.get("unit_key") or "")
            if not ukey:
                continue
            units[ukey] = {
                "unit_key": ukey,
                "change_set_id": str(cs_id),
                "series_id": m.get("series_id"),
                "unit_id": m.get("unit_id"),
                "unit_title": m.get("unit_title"),
                "raw_passage": m.get("raw_passage"),
                "primary_passage": m.get("primary_passage"),
                "secondary_passages": list(m.get("secondary_passages") or []),
                "ruling": m.get("ruling"),
            }

        perm_sql = ""
        if access_scope == "public":
            perm_sql = " AND review_status = 'approved' AND visibility = 'public'"

        obj_rows = conn.execute(
            f"""
            SELECT collection, object_id, review_status, visibility, content_sha256, payload
              FROM wang_knowledge.objects
             WHERE retired_at IS NULL
               AND collection IN (
                   'claims', 'questions', 'evidence_steps', 'observations',
                   'position_nodes', 'source_fragments', 'source_documents'
               )
               {perm_sql}
            """
        ).fetchall()

        nodes: dict[str, dict[str, Any]] = {}
        fragments: dict[str, dict[str, Any]] = {}
        documents: dict[str, dict[str, Any]] = {}
        for col, oid, status, vis, sha, payload in obj_rows:
            p = dict(payload or {})
            if col == "source_fragments":
                fragments[str(oid)] = {
                    "fragment_id": str(oid),
                    "review_status": str(status),
                    "visibility": str(vis),
                    "content_sha256": str(sha).strip(),
                    "payload": p,
                }
            elif col == "source_documents":
                documents[str(oid)] = {
                    "source_id": str(oid),
                    "review_status": str(status),
                    "visibility": str(vis),
                    "content_sha256": str(sha).strip(),
                    "payload": p,
                }
            else:
                ukey = _unit_key_from_object_id(str(oid))
                if ukey and ukey not in units:
                    continue
                nodes[str(oid)] = {
                    "object_id": str(oid),
                    "collection": str(col),
                    "unit_key": ukey,
                    "review_status": str(status),
                    "visibility": str(vis),
                    "content_sha256": str(sha).strip(),
                    "payload": p,
                }

        edge_perm_sql = " AND review_status = 'approved'" if access_scope == "public" else ""
        edge_rows = conn.execute(
            f"""
            SELECT edge_collection, edge_id, from_id, to_id, relation_type, review_status, payload
              FROM wang_knowledge.edges
             WHERE retired_at IS NULL
               {edge_perm_sql}
            """
        ).fetchall()
        edges: list[dict[str, Any]] = []
        for ecol, eid, fid, tid, rtype, status, payload in edge_rows:
            # Strict permission closure: drop any edge whose endpoint is not visible.
            if str(fid) not in nodes or str(tid) not in nodes:
                continue
            edges.append(
                {
                    "edge_collection": str(ecol),
                    "edge_id": str(eid),
                    "from_id": str(fid),
                    "to_id": str(tid),
                    "relation_type": str(rtype),
                    "review_status": str(status),
                    "reason": str((payload or {}).get("reason") or ""),
                }
            )

        return cls(
            units=units,
            nodes=nodes,
            edges=edges,
            fragments=fragments,
            documents=documents,
            access_scope=access_scope,
        )

    def _bm25_scores(self, query: str) -> dict[str, float]:
        q_tokens = tokenize_for_bm25(query)
        if not q_tokens:
            return {}
        q_norm = normalize_text(query)
        q_counts = Counter(q_tokens)
        k1 = 1.5
        b = 0.75
        scores: dict[str, float] = {}
        for oid, doc_tf in self._doc_tokens.items():
            dl = self._doc_len[oid]
            score = 0.0
            for tok, qf in q_counts.items():
                tf = doc_tf.get(tok, 0)
                if tf <= 0:
                    continue
                df = self._df.get(tok, 0)
                idf = math.log(1.0 + (self._num_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * (dl / self._avg_dl))
                score += idf * (tf * (k1 + 1.0) / denom) * (1.0 + 0.2 * min(qf - 1, 3))
            # Exact topic_term hit bonus
            for term in self._topic_terms_norm.get(oid, ()):
                if len(term) >= 2 and term in q_norm:
                    score += 3.5
            if score > 0:
                scores[oid] = score
        return scores

    def _classify_unit_passage_role(
        self, ukey: str, q_refs: Sequence[ScriptureRange]
    ) -> tuple[str, list[str]]:
        """Return (passage_match_role, matched_node_ids_by_scripture)."""
        if not q_refs:
            return "topic_only", []

        matched_nodes: list[str] = []
        for oid in self.unit_nodes.get(ukey, ()):
            n_refs = self.node_scripture_ranges.get(oid, ())
            if any(qr.overlaps(nr) for qr in q_refs for nr in n_refs):
                matched_nodes.append(oid)

        prim_ranges = self.unit_primary_ranges.get(ukey, ())
        if any(qr.overlaps(pr) for qr in q_refs for pr in prim_ranges):
            return "primary_exegesis", matched_nodes

        sec_ranges = self.unit_secondary_ranges.get(ukey, ())
        if any(qr.overlaps(sr) for qr in q_refs for sr in sec_ranges):
            return "secondary_passage", matched_nodes

        if matched_nodes:
            return "incidental_citation", matched_nodes

        return "topic_only", []

    def directed_closure(
        self,
        anchor_ids: Sequence[str],
        *,
        down_depth: int = 4,
        up_depth: int = 2,
    ) -> tuple[set[str], set[str], list[dict[str, Any]]]:
        """Directed asymmetric subgraph closure over ``wang_knowledge.edges``.

        Returns ``(core_node_ids, context_node_ids, selected_edges)``.
        - ``answers``: bidirectional between Question and answering nodes.
        - ``supports`` / ``illustrates``: recursive downstream (premises/evidence/examples)
          up to ``down_depth``; upstream (ancestor conclusions) up to ``up_depth`` WITHOUT
          expanding sibling branches of ancestors.
        - ``qualifies`` & ``refutes``: 100% mandatory closure (including multi-hop qualifies chains)
          on every node in the core branch.
        - ``contextualizes``: bounded 1-hop context neighbors (kept separate in ``context_node_ids``).
        """
        anchors = [oid for oid in anchor_ids if oid in self.nodes]
        if not anchors:
            return set(), set(), []

        core: set[str] = set(anchors)

        # 1. Bidirectional answers expansion from anchors (e.g., Question <-> Claim/EvidenceStep)
        ans_frontier = set(core)
        while ans_frontier:
            nxt: set[str] = set()
            for nid in ans_frontier:
                for e in self.in_edges.get(nid, ()):
                    if e["relation_type"] == "answers" and e["from_id"] not in core:
                        core.add(e["from_id"])
                        nxt.add(e["from_id"])
                for e in self.out_edges.get(nid, ()):
                    if e["relation_type"] == "answers" and e["to_id"] not in core:
                        core.add(e["to_id"])
                        nxt.add(e["to_id"])
            ans_frontier = nxt

        # 2a. Downstream supports/illustrates (Y --[supports/illustrates]--> X), recursive up to down_depth
        down_frontier = set(core)
        for _ in range(down_depth):
            nxt = set()
            for nid in down_frontier:
                for e in self.in_edges.get(nid, ()):
                    if e["relation_type"] in {"supports", "illustrates"} and e["from_id"] not in core:
                        core.add(e["from_id"])
                        nxt.add(e["from_id"])
            if not nxt:
                break
            down_frontier = nxt

        # 2b. Upstream supports/illustrates (X --[supports/illustrates]--> P), up to up_depth,
        # NEVER expanding P's other children (no sibling explosion!).
        up_frontier = set(anchors)
        for _ in range(up_depth):
            nxt = set()
            for nid in up_frontier:
                for e in self.out_edges.get(nid, ()):
                    if e["relation_type"] in {"supports", "illustrates"} and e["to_id"] not in core:
                        core.add(e["to_id"])
                        nxt.add(e["to_id"])
            if not nxt:
                break
            up_frontier = nxt

        # 3. Mandatory 100% qualifies (multi-hop) and refutes closure on all core nodes
        q_frontier = set(core)
        while q_frontier:
            nxt = set()
            for nid in q_frontier:
                for e in self.in_edges.get(nid, ()):
                    if e["relation_type"] in {"qualifies", "refutes"} and e["from_id"] not in core:
                        core.add(e["from_id"])
                        nxt.add(e["from_id"])
                for e in self.out_edges.get(nid, ()):
                    if e["relation_type"] in {"qualifies", "refutes"} and e["to_id"] not in core:
                        core.add(e["to_id"])
                        nxt.add(e["to_id"])
            q_frontier = nxt

        # Pull direct supports/illustrates evidence for newly added qualifies/refutes nodes (1 hop down)
        for nid in list(core):
            for e in self.in_edges.get(nid, ()):
                if e["relation_type"] in {"supports", "illustrates"}:
                    if e["from_id"] in self.nodes and self.nodes[e["from_id"]]["collection"] in {
                        "evidence_steps",
                        "observations",
                    }:
                        core.add(e["from_id"])

        # 4. Bounded 1-hop contextualizes neighbors
        context: set[str] = set()
        for nid in list(core):
            for e in self.in_edges.get(nid, ()):
                if e["relation_type"] == "contextualizes" and e["from_id"] not in core:
                    context.add(e["from_id"])
            for e in self.out_edges.get(nid, ()):
                if e["relation_type"] == "contextualizes" and e["to_id"] not in core:
                    context.add(e["to_id"])

        # Pull downstream evidence_steps/observations (up to 2 hops) for context claims so
        # chains like example -> evidence -> context_claim stay grounded without sibling explosion.
        ctx_ev_frontier = {
            nid for nid in context if self.nodes[nid]["collection"] == "claims"
        }
        for _ in range(2):
            nxt: set[str] = set()
            for nid in ctx_ev_frontier:
                for e in self.in_edges.get(nid, ()):
                    if e["relation_type"] in {"supports", "illustrates"}:
                        src_id = e["from_id"]
                        if (
                            src_id not in core
                            and src_id not in context
                            and self.nodes[src_id]["collection"] in {"evidence_steps", "observations"}
                        ):
                            context.add(src_id)
                            nxt.add(src_id)
            if not nxt:
                break
            ctx_ev_frontier = nxt

        all_nodes = core | context
        selected_edges = [
            e for e in self.edges if e["from_id"] in all_nodes and e["to_id"] in all_nodes
        ]
        return core, context, selected_edges

    def build_evidence_bundle(
        self,
        query: str,
        *,
        top_units: int = 4,
        rrf_k: int = 60,
        min_bm25_score: float = 5.5,
    ) -> dict[str, Any]:
        """Execute hybrid recall + directed closure + pre-generation 3-state gate."""
        q_refs = extract_scripture_ranges(query, strict_single_char=True)
        q_norm = normalize_text(query)
        bm25 = self._bm25_scores(query)

        # Guard imperative creative-writing requests (e.g. "幫我寫一篇禱告詞") that are not
        # asking what Dr. Wang taught.
        if re.search(r"(幫我|請|替我)寫一篇", q_norm) and not q_refs:
            return self._finalize_bundle(
                query=query,
                answer_status="insufficient_evidence",
                status_reason="non_corpus_creative_request",
                units_payload=[],
                overflow_units=[],
            )

        # Rank Channel 2 (BM25)
        bm25_ranked = sorted(bm25.items(), key=lambda kv: kv[1], reverse=True)
        bm25_rank = {oid: idx + 1 for idx, (oid, _) in enumerate(bm25_ranked[:60])}
        max_bm25 = bm25_ranked[0][1] if bm25_ranked else 0.0

        # Evaluate Scripture channel per unit
        unit_roles: dict[str, str] = {}
        scripture_node_boost: dict[str, float] = {}
        for ukey in self.units:
            role, matched_nids = self._classify_unit_passage_role(ukey, q_refs)
            unit_roles[ukey] = role
            if role == "primary_exegesis":
                for nid in matched_nids:
                    scripture_node_boost[nid] = 3.0
            elif role == "secondary_passage":
                for nid in matched_nids:
                    scripture_node_boost[nid] = 1.8
            elif role == "incidental_citation":
                for nid in matched_nids:
                    scripture_node_boost[nid] = 1.0

        scripture_ranked = sorted(scripture_node_boost.items(), key=lambda kv: kv[1], reverse=True)
        scripture_rank = {oid: idx + 1 for idx, (oid, _) in enumerate(scripture_ranked[:60])}

        # Combine node scores via RRF
        candidate_nids = set(bm25_rank.keys()) | set(scripture_rank.keys())
        node_rrf: dict[str, float] = {}
        for oid in candidate_nids:
            s = 0.0
            if oid in bm25_rank:
                s += 1.0 / (rrf_k + bm25_rank[oid])
            if oid in scripture_rank:
                s += (1.5 if scripture_node_boost[oid] >= 3.0 else 1.0) / (rrf_k + scripture_rank[oid])
            node_rrf[oid] = s

        # Out-of-corpus check:
        # 1) Query mentions a specific scripture passage, ZERO units match it, and BM25 is weak
        has_any_scripture_match = any(
            role in {"primary_exegesis", "secondary_passage", "incidental_citation"}
            for role in unit_roles.values()
        )
        # Group candidate nodes by unit
        unit_node_hits: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for oid, rrf_score in node_rrf.items():
            ukey = self.nodes[oid]["unit_key"]
            if not ukey:
                continue
            # Filter noisy low-BM25 tail when not matched by scripture
            if oid not in scripture_rank and bm25.get(oid, 0.0) < min_bm25_score:
                continue
            unit_node_hits[ukey].append((oid, rrf_score))

        # Check if query is specifically asking for exegesis of a scripture passage
        is_passage_exegesis_query = bool(q_refs) and (
            any(kw in q_norm for kw in ("解釋", "釋經", "怎麼講", "講什麼", "意思"))
            or len(re.sub(r"[\s，。？！?!]", "", query)) <= 12
        )

        # If query asks about a specific scripture passage (e.g. Mt 25) that has ZERO scripture matches
        # anywhere in the corpus, abstain immediately rather than answering from a different chapter.
        if is_passage_exegesis_query and q_refs and not has_any_scripture_match:
            return self._finalize_bundle(
                query=query,
                answer_status="insufficient_evidence",
                status_reason="query_scripture_not_in_corpus",
                units_payload=[],
                overflow_units=[],
            )

        # If a multi-term query has no scripture refs and lexical signal is weak
        # (e.g. off-topic "今天達拉斯的天氣怎麼樣" matching only 1 stray bigram), abstain.
        # Single rare terms (e.g. "βιασταὶ", "mepote") pass as long as max_bm25 >= min_bm25_score.
        q_toks = tokenize_for_bm25(query)
        if not q_refs and len(q_toks) >= 3 and max_bm25 < 8.5:
            return self._finalize_bundle(
                query=query,
                answer_status="insufficient_evidence",
                status_reason="weak_lexical_match_off_topic",
                units_payload=[],
                overflow_units=[],
            )

        if not unit_node_hits:
            return self._finalize_bundle(
                query=query,
                answer_status="insufficient_evidence",
                status_reason="no_matching_argument_nodes",
                units_payload=[],
                overflow_units=[],
            )

        # Score and rank units
        role_priority = {
            "primary_exegesis": 3,
            "secondary_passage": 2,
            "incidental_citation": 1,
            "topic_only": 0,
        }
        unit_scores: list[tuple[str, int, float]] = []
        for ukey, hits in unit_node_hits.items():
            hits.sort(key=lambda kv: kv[1], reverse=True)
            # Combine max node RRF + pure BM25 peak so a single bullseye node beats 5 generic hits.
            max_bm25_in_unit = max((bm25.get(oid, 0.0) for oid, _ in hits), default=0.0)
            top_hit_node = self.nodes.get(hits[0][0], {})
            is_bare_open_hit = (
                top_hit_node.get("collection") == "questions"
                and top_hit_node.get("payload", {}).get("answer_state") == "open"
                and not any(self.nodes.get(oid, {}).get("collection") == "claims" for oid, _ in hits)
            )
            top_sum = hits[0][1] + 0.25 * sum(sc for _, sc in hits[1:5]) + 0.0015 * max_bm25_in_unit
            if is_bare_open_hit:
                top_sum *= 0.65
            role = unit_roles.get(ukey, "topic_only")
            prio = (
                role_priority[role]
                if is_passage_exegesis_query
                else (2 if role in {"primary_exegesis", "secondary_passage"} else (1 if role == "incidental_citation" else 0))
            )
            unit_scores.append((ukey, prio, top_sum))

        unit_scores.sort(key=lambda item: (item[1], item[2]), reverse=True)

        selected_units = unit_scores[:top_units]
        overflow_scores = unit_scores[top_units:]

        units_payload: list[dict[str, Any]] = []
        q_tok_set = set(tokenize_for_bm25(query))
        for rank_idx, (ukey, _prio, _sc) in enumerate(selected_units, start=1):
            hits = sorted(unit_node_hits[ukey], key=lambda kv: kv[1], reverse=True)
            role = unit_roles.get(ukey, "topic_only")
            umeta = self.units[ukey]
            title_toks = set(tokenize_for_bm25(str(umeta.get("unit_title") or "")))
            title_overlap = len(q_tok_set & title_toks) >= 2
            anchors = [oid for oid, _ in hits[:4]]
            if rank_idx == 1 and title_overlap:
                # Broad unit-title question: include major root claims of this unit (claims with
                # multiple qualifiers/supports and no outgoing supports) that also matched the query.
                hit_set = {oid for oid, _ in hits}
                for oid in self.unit_nodes.get(ukey, ()):
                    if oid in anchors or oid not in hit_set:
                        continue
                    if self.nodes[oid]["collection"] != "claims":
                        continue
                    in_deg = sum(
                        1 for e in self.in_edges.get(oid, ())
                        if e["relation_type"] in {"supports", "qualifies"}
                    )
                    out_sup = sum(
                        1 for e in self.out_edges.get(oid, ())
                        if e["relation_type"] == "supports"
                    )
                    if in_deg >= 2 and out_sup == 0:
                        anchors.append(oid)
            if role == "primary_exegesis":
                for oid, _ in hits:
                    if oid in scripture_rank and oid not in anchors:
                        anchors.append(oid)

            core_ids, ctx_ids, sel_edges = self.directed_closure(anchors)
            all_ids = core_ids | ctx_ids

            by_col: dict[str, list[dict[str, Any]]] = defaultdict(list)
            frag_ids: set[str] = set()
            doc_ids: set[str] = set()
            for nid in sorted(all_ids):
                n = self.nodes[nid]
                p = n["payload"]
                entry = {
                    "object_id": nid,
                    "collection": n["collection"],
                    "role": "core" if nid in core_ids else "context",
                    "is_anchor": nid in anchors,
                    "text": _node_text(n["collection"], p),
                    "review_status": n["review_status"],
                    "source_fragment_ids": list(p.get("source_fragment_ids") or []),
                    "at": list(p.get("at") or []),
                }
                if n["collection"] == "questions":
                    entry["answer_state"] = p.get("answer_state")
                if n["collection"] == "claims":
                    entry["scripture_refs"] = list(p.get("scripture_refs") or [])
                    entry["topic_terms"] = list(p.get("topic_terms") or [])
                if n["collection"] == "position_nodes":
                    entry["attribution"] = p.get("attribution", "external_position")
                by_col[n["collection"]].append(entry)
                for fid in p.get("source_fragment_ids") or []:
                    if fid in self.fragments:
                        frag_ids.add(fid)

            frags_out: list[dict[str, Any]] = []
            for fid in sorted(frag_ids):
                f = self.fragments[fid]
                fp = f["payload"]
                sid = str(fp.get("source_id") or "")
                if sid in self.documents:
                    doc_ids.add(sid)
                frags_out.append(
                    {
                        "fragment_id": fid,
                        "source_id": sid,
                        "paragraph_key": fp.get("paragraph_key"),
                        "verbatim_excerpt": fp.get("verbatim_excerpt"),
                        "source_sha256": fp.get("source_sha256"),
                    }
                )

            docs_out = [
                {
                    "source_id": sid,
                    "title": self.documents[sid]["payload"].get("title"),
                    "source_type": self.documents[sid]["payload"].get("source_type"),
                    "source_body_sha256": self.documents[sid]["payload"].get("source_body_sha256"),
                }
                for sid in sorted(doc_ids)
            ]

            umeta = self.units[ukey]
            review_statuses = {self.nodes[nid]["review_status"] for nid in all_ids}
            unit_review_status = "approved" if review_statuses == {"approved"} else "candidate"
            units_payload.append(
                {
                    "unit_key": ukey,
                    "unit_title": umeta.get("unit_title"),
                    "primary_passage": umeta.get("primary_passage"),
                    "secondary_passages": umeta.get("secondary_passages") or [],
                    "passage_match_role": role,
                    "change_set_id": umeta.get("change_set_id"),
                    "review_status": unit_review_status,
                    "relevance_rank": rank_idx,
                    "anchor_node_ids": anchors,
                    "core_node_ids": sorted(core_ids),
                    "context_node_ids": sorted(ctx_ids),
                    "claims": by_col["claims"],
                    "questions": by_col["questions"],
                    "evidence_steps": by_col["evidence_steps"],
                    "observations": by_col["observations"],
                    "opposed_positions": by_col["position_nodes"],
                    "edges": sel_edges,
                    "source_fragments": frags_out,
                    "source_documents": docs_out,
                }
            )

        overflow_units = [
            {
                "unit_key": ukey,
                "unit_title": self.units[ukey].get("unit_title"),
                "primary_passage": self.units[ukey].get("primary_passage"),
                "passage_match_role": unit_roles.get(ukey, "topic_only"),
                "relevance_rank": idx,
            }
            for idx, (ukey, _, _) in enumerate(overflow_scores, start=top_units + 1)
        ]

        # Pre-generation 3-state gate
        answer_status, status_reason = self._decide_answer_status(
            units_payload=units_payload,
            is_passage_exegesis_query=is_passage_exegesis_query,
            q_refs=q_refs,
            bm25=bm25,
        )

        return self._finalize_bundle(
            query=query,
            answer_status=answer_status,
            status_reason=status_reason,
            units_payload=units_payload,
            overflow_units=overflow_units,
        )

    def _decide_answer_status(
        self,
        *,
        units_payload: list[dict[str, Any]],
        is_passage_exegesis_query: bool,
        q_refs: Sequence[ScriptureRange],
        bm25: Optional[dict[str, float]] = None,
    ) -> tuple[str, str]:
        if not units_payload:
            return "insufficient_evidence", "no_units_selected"

        bm25 = bm25 or {}

        # 1) Passage exegesis query with ONLY incidental citations (no primary or secondary passage)
        if is_passage_exegesis_query and q_refs:
            roles = {u["passage_match_role"] for u in units_payload}
            if "primary_exegesis" not in roles and "secondary_passage" not in roles:
                if "incidental_citation" in roles:
                    return "partial", "only_incidental_citation_no_primary_exegesis"

        # Inspect top unit's anchor questions vs substantive claims across all selected units
        top_unit = units_payload[0]
        top_anchor_qs = [q for q in top_unit["questions"] if q["is_anchor"]]
        top_primary_anchor = top_unit["anchor_node_ids"][0] if top_unit["anchor_node_ids"] else None

        # Check if the #1 anchor is an open question: only override to answered if another unit
        # has a genuinely strong answering claim (not just a weak shared keyword).
        if top_primary_anchor:
            for q in top_anchor_qs:
                if q["object_id"] == top_primary_anchor and q.get("answer_state") == "open":
                    open_score = bm25.get(top_primary_anchor, 0.0)
                    other_strong_claim = False
                    for u in units_payload[1:]:
                        for cl in u["claims"]:
                            if bm25.get(cl["object_id"], 0.0) >= max(0.75 * open_score, 10.0):
                                other_strong_claim = True
                                break
                        if other_strong_claim:
                            break
                    if not other_strong_claim:
                        return "unanswered", f"top_anchor_question_open:{q['object_id']}"

        # Check if top anchor question(s) are partly_answered
        if top_anchor_qs:
            states = {q.get("answer_state") for q in top_anchor_qs}
            if "partly_answered" in states and "answered" not in states:
                return "partial", "anchor_question_partly_answered"

        # Verify at least one unit has substantive claims or answering evidence
        has_substantive = any(
            u["claims"] or any(e["relation_type"] == "answers" for e in u["edges"])
            for u in units_payload
        )
        if not has_substantive:
            return "unanswered", "no_substantive_claims_or_answers"

        return "answered", "substantive_argument_subgraph_found"

    def _finalize_bundle(
        self,
        *,
        query: str,
        answer_status: str,
        status_reason: str,
        units_payload: list[dict[str, Any]],
        overflow_units: list[dict[str, Any]],
    ) -> dict[str, Any]:
        body = {
            "query": query,
            "access_scope": self.access_scope,
            "answer_status": answer_status,
            "status_reason": status_reason,
            "units": units_payload,
            "overflow_units": overflow_units,
        }
        sha = hashlib.sha256(
            json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "bundle_id": f"AEB-{sha[:12]}",
            "bundle_sha256": sha,
            **body,
        }


def run_eval_m1_m3(
    engine: ArgumentLayerSearchEngine,
    eval_key_path: Path,
) -> dict[str, Any]:
    """Run mechanical M1 (recall), M2 (qualifies/refutes closure), and M3 (3-state gate) eval."""
    key_data = json.loads(Path(eval_key_path).read_text(encoding="utf-8"))
    cases = key_data.get("cases") or []

    total_req_units = 0
    hit_req_units = 0
    total_req_nodes = 0
    hit_req_nodes = 0
    total_qr_nodes = 0
    hit_qr_nodes = 0
    status_matches = 0
    role_checks = 0
    role_passes = 0

    case_reports: list[dict[str, Any]] = []
    for c in cases:
        bundle = engine.build_evidence_bundle(c["question"])
        got_units = [u["unit_key"] for u in bundle["units"]]
        got_unit_set = set(got_units)
        got_nodes: set[str] = set()
        for u in bundle["units"]:
            got_nodes.update(u["core_node_ids"])
            got_nodes.update(u["context_node_ids"])

        req_units = list(c.get("required_units") or [])
        req_nodes = list(c.get("required_nodes") or [])
        req_qr = list(c.get("required_qualifies_or_refutes") or [])

        u_hits = [u for u in req_units if u in got_unit_set]
        u_miss = [u for u in req_units if u not in got_unit_set]
        n_hits = [n for n in req_nodes if n in got_nodes]
        n_miss = [n for n in req_nodes if n not in got_nodes]
        # M2 measures qualifies/refutes closure among hit units
        qr_in_hit_units = [
            n for n in req_qr if (_unit_key_from_object_id(n) in got_unit_set)
        ]
        qr_hits = [n for n in qr_in_hit_units if n in got_nodes]
        qr_miss = [n for n in qr_in_hit_units if n not in got_nodes]

        total_req_units += len(req_units)
        hit_req_units += len(u_hits)
        total_req_nodes += len(req_nodes)
        hit_req_nodes += len(n_hits)
        total_qr_nodes += len(qr_in_hit_units)
        hit_qr_nodes += len(qr_hits)

        st_ok = bundle["answer_status"] == c["expected_status"]
        if st_ok:
            status_matches += 1

        role_ok: Optional[bool] = None
        if "expected_top_primary_unit" in c:
            role_checks += 1
            exp_top = c["expected_top_primary_unit"]
            if exp_top is None:
                role_ok = all(u["passage_match_role"] != "primary_exegesis" for u in bundle["units"])
            else:
                role_ok = bool(
                    bundle["units"]
                    and bundle["units"][0]["unit_key"] == exp_top
                    and bundle["units"][0]["passage_match_role"] == "primary_exegesis"
                )
            if role_ok:
                role_passes += 1

        case_reports.append(
            {
                "id": c["id"],
                "dimension": c["dimension"],
                "expected_status": c["expected_status"],
                "got_status": bundle["answer_status"],
                "status_ok": st_ok,
                "status_reason": bundle["status_reason"],
                "got_units": [
                    {
                        "unit_key": u["unit_key"],
                        "role": u["passage_match_role"],
                        "core_count": len(u["core_node_ids"]),
                        "ctx_count": len(u["context_node_ids"]),
                    }
                    for u in bundle["units"]
                ],
                "missed_units": u_miss,
                "missed_nodes": n_miss,
                "missed_qualifies_or_refutes": qr_miss,
                "role_ok": role_ok,
            }
        )

    return {
        "eval_version": key_data.get("version"),
        "total_cases": len(cases),
        "metrics": {
            "M1_unit_recall": round(hit_req_units / total_req_units, 4) if total_req_units else 1.0,
            "M1_unit_hits": f"{hit_req_units}/{total_req_units}",
            "M1_node_recall": round(hit_req_nodes / total_req_nodes, 4) if total_req_nodes else 1.0,
            "M1_node_hits": f"{hit_req_nodes}/{total_req_nodes}",
            "M2_qualifies_refutes_closure": round(hit_qr_nodes / total_qr_nodes, 4) if total_qr_nodes else 1.0,
            "M2_qr_hits": f"{hit_qr_nodes}/{total_qr_nodes}",
            "M3_status_accuracy": round(status_matches / len(cases), 4) if cases else 1.0,
            "M3_status_hits": f"{status_matches}/{len(cases)}",
            "passage_role_hits": f"{role_passes}/{role_checks}",
        },
        "cases": case_reports,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", default=None, help="Run a single query and print AnswerEvidenceBundle")
    parser.add_argument("--eval-key", type=Path, default=None, help="Run M1-M3 mechanical eval against a key JSON")
    parser.add_argument("--scope", choices=("internal", "public"), default="internal")
    args = parser.parse_args(argv)

    with argument_review.connect() as conn:
        engine = ArgumentLayerSearchEngine.from_connection(conn, access_scope=args.scope)

    if args.eval_key:
        report = run_eval_m1_m3(engine, args.eval_key)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.query:
        bundle = engine.build_evidence_bundle(args.query)
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
        return 0
    parser.error("specify --query or --eval-key")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
