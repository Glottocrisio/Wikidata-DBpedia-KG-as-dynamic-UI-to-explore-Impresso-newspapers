"""Step 4 – find newspaper passages that state a DBpedia relation, with semantic search.

For each edge  s --prop--> o  we verbalise the relation ("X est le fils de Y"),
embed the statement with Impresso's text-embedding tool and run an embedding search.
Hits are checked sentence by sentence: a passage is *evidence* when one sentence
(or two adjacent sentences) names both entities; relation cue words raise the score.

Three semantic-search scopes are compared:
  semantic_collection – embedding search inside the collection (and selected newspapers)
  semantic_corpus     – embedding search over the whole Impresso corpus
  semantic_comention  – embedding search restricted to articles where Impresso linked
                        BOTH entities (needs Impresso ids for both ends of the edge)
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from statistics import mean
from typing import Callable

from .cache import DiskCache
from .dbpedia import Edge, Path
from .impresso_api import (
    ImpressoAPI,
    SearchParams,
    item_language,
    item_media,
    item_text,
    item_title,
    ocr_quality,
    passes_ocr,
)
from .verbalize import cues_for, verbalize

STRATEGIES = ("semantic_collection", "semantic_corpus", "semantic_comention")
WEB_APP = "https://impresso-project.ch/app"


# ----------------------------------------------------------------------------- names
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("ſ", "s").lower()
    return re.sub(r"[^\w\s]", " ", text)


@dataclass
class EntityNames:
    """Every way an entity can be written in the newspapers."""

    uri: str
    by_lang: dict[str, str]  # display name per language (statement generation)
    impresso_id: str | None = None
    type: str | None = None
    variants: set[str] = field(default_factory=set)  # normalised forms to match in text

    def build_variants(self, extra: list[str] | None = None) -> None:
        names = set(self.by_lang.values()) | set(extra or [])
        for n in names:
            n = re.sub(r"\(.*?\)", "", n).strip()  # "Zurich (canton)" -> "Zurich"
            norm = " ".join(normalize(n).split())
            if len(norm) > 2:
                self.variants.add(norm)
            toks = norm.split()
            # surnames are how people are usually referred to in the press
            if self.type == "person" and len(toks) > 1 and len(toks[-1]) > 3:
                self.variants.add(toks[-1])

    def found_in(self, norm_text: str) -> bool:
        padded = f" {norm_text} "
        return any(f" {v} " in padded for v in self.variants)


# ----------------------------------------------------------------------------- results
@dataclass
class EvidenceHit:
    edge: str  # "s|prop|o" key
    strategy: str
    statement: str
    lang: str
    rank: int
    article_id: str
    title: str
    newspaper: str | None
    date: str | None
    ocr: float | None
    sentence: str
    has_subject: bool
    has_object: bool
    cue_hits: list[str]
    score: float
    url: str

    @property
    def is_evidence(self) -> bool:
        return self.has_subject and self.has_object


def edge_key(e: Edge) -> str:
    return f"{e.subject}|{e.prop}|{e.object}"


_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÀ-Ý«\"])")


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    sents = [s for s in _SENT_SPLIT.split(text) if s]
    # very long OCR "sentences" (missing punctuation) are cut in ~60-word windows
    out = []
    for s in sents:
        words = s.split()
        for i in range(0, len(words), 60):
            out.append(" ".join(words[i : i + 60]))
    return out


def best_passage(
    text: str, subj: EntityNames, obj: EntityNames, cues: list[str]
) -> tuple[str, bool, bool, list[str], float]:
    """Pick the sentence (or pair of adjacent sentences) that best expresses the relation."""
    sents = split_sentences(text)
    if not sents:
        return "", False, False, [], 0.0
    windows = sents + [f"{a} {b}" for a, b in zip(sents, sents[1:])]
    best = ("", False, False, [], -1.0)
    cue_set = {normalize(c).strip() for c in cues}
    for i, w in enumerate(windows):
        norm = " ".join(normalize(w).split())
        hs, ho = subj.found_in(norm), obj.found_in(norm)
        toks = set(norm.split())
        hits = sorted(c for c in cue_set if c and c in toks)
        pair_penalty = 0.25 if i >= len(sents) else 0.0  # prefer a single sentence
        score = 2.0 * hs + 2.0 * ho + (3.0 if hs and ho else 0.0) + min(len(hits), 3) - pair_penalty
        if score > best[4]:
            best = (w, hs, ho, hits, score)
    return best


# ----------------------------------------------------------------------------- finder
@dataclass
class EvidenceConfig:
    top_k: int = 10
    langs: tuple[str, ...] = ("fr", "de")
    strategies: tuple[str, ...] = STRATEGIES
    min_ocr: float = 0.9
    fetch_full_text: bool = True


class EvidenceFinder:
    def __init__(
        self,
        api: ImpressoAPI,
        names: dict[str, EntityNames],  # DBpedia URI -> names
        prop_labels: dict[str, dict[str, str]],  # dbo property URI -> {lang: label}
        scope: SearchParams,
        config: EvidenceConfig,
        cache: DiskCache | None = None,
    ):
        self.api = api
        self.names = names
        self.prop_labels = prop_labels
        self.scope = scope  # the collection (+ selected newspapers)
        self.cfg = config
        self.cache = cache
        self.calls: dict[str, int] = defaultdict(int)
        self.seconds: dict[str, float] = defaultdict(float)
        self._texts: dict[str, str] = {}

    # ---- helpers
    def _embed(self, text: str) -> str:
        if self.cache is None:
            return self.api.embed_text(text)
        return self.cache.memo("embed", text, lambda: self.api.embed_text(text))

    def _scope(self, strategy: str, s: EntityNames, o: EntityNames, lang: str) -> SearchParams | None:
        if strategy == "semantic_collection":
            return self.scope
        if strategy == "semantic_corpus":
            return SearchParams(languages=[lang])
        if strategy == "semantic_comention":
            if not (s.impresso_id and o.impresso_id):
                return None
            return SearchParams(entity_ids=[s.impresso_id, o.impresso_id])
        raise ValueError(strategy)

    def _text(self, item: dict) -> str:
        text = item_text(item)
        if len(text) < 300 and self.cfg.fetch_full_text:
            if item["id"] not in self._texts:
                try:
                    self._texts[item["id"]] = item_text(self.api.get_content_item(item["id"])) or text
                except Exception:
                    self._texts[item["id"]] = text
            text = self._texts[item["id"]]
        return text

    # ---- main
    def find_for_edge(self, edge: Edge) -> list[EvidenceHit]:
        s, o = self.names.get(edge.subject), self.names.get(edge.object)
        if s is None or o is None:
            return []
        labels = self.prop_labels.get(edge.predicate, {})
        statements = verbalize(edge.prop, s.by_lang, o.by_lang, labels, self.cfg.langs)
        cues = cues_for(edge.prop, labels)
        hits: list[EvidenceHit] = []
        for st in statements:
            emb = self._embed(st.text)
            for strategy in self.cfg.strategies:
                params = self._scope(strategy, s, o, st.lang)
                if params is None:
                    continue
                t0 = time.time()
                results = self.api.semantic_search(emb, params, limit=self.cfg.top_k)
                self.seconds[strategy] += time.time() - t0
                self.calls[strategy] += 1
                for rank, item in enumerate(results, 1):
                    if not passes_ocr(item, self.cfg.min_ocr):
                        continue
                    sent, hs, ho, cue_hits, score = best_passage(self._text(item), s, o, cues)
                    media_id, media_title = item_media(item)
                    issue, art = item["id"].rsplit("-", 1) if "-" in item["id"] else (item["id"], "")
                    hits.append(
                        EvidenceHit(
                            edge=edge_key(edge),
                            strategy=strategy,
                            statement=st.text,
                            lang=item_language(item) or st.lang,
                            rank=rank,
                            article_id=item["id"],
                            title=item_title(item),
                            newspaper=media_title or media_id,
                            date=(item.get("meta") or {}).get("date"),
                            ocr=ocr_quality(item),
                            sentence=sent,
                            has_subject=hs,
                            has_object=ho,
                            cue_hits=cue_hits,
                            score=score,
                            url=f"{WEB_APP}/issue/{issue}/view?articleId={art}",
                        )
                    )
        return hits

    def run(self, paths: list[Path], progress: Callable[[int, int], None] | None = None) -> list[EvidenceHit]:
        edges = list(dict.fromkeys(e for p in paths for e in p.edges))
        out: list[EvidenceHit] = []
        for i, e in enumerate(edges, 1):
            out.extend(self.find_for_edge(e))
            if progress:
                progress(i, len(edges))
        return out


# ----------------------------------------------------------------------------- comparison
def compare_strategies(
    hits: list[EvidenceHit], edges: list[str], calls: dict[str, int], seconds: dict[str, float]
) -> list[dict]:
    """One row per strategy: coverage, precision@k, rank of first evidence, cost."""
    rows = []
    by_strategy: dict[str, list[EvidenceHit]] = defaultdict(list)
    for h in hits:
        by_strategy[h.strategy].append(h)
    for strategy in sorted(set(calls) | set(by_strategy)):
        hs = by_strategy.get(strategy, [])
        per_edge: dict[str, list[EvidenceHit]] = defaultdict(list)
        for h in hs:
            per_edge[h.edge].append(h)
        attempted = len(per_edge) or 0
        covered = [e for e, lst in per_edge.items() if any(x.is_evidence for x in lst)]
        first_ranks = [min(x.rank for x in lst if x.is_evidence) for e, lst in per_edge.items() if e in covered]
        with_cue = [e for e, lst in per_edge.items() if any(x.is_evidence and x.cue_hits for x in lst)]
        rows.append(
            {
                "strategy": strategy,
                "edges_total": len(edges),
                "edges_with_results": attempted,
                "edges_with_evidence": len(covered),
                "edges_with_evidence_and_cue": len(with_cue),
                "coverage": round(len(covered) / len(edges), 3) if edges else 0.0,
                "precision_at_k": round(sum(x.is_evidence for x in hs) / len(hs), 3) if hs else 0.0,
                "mean_rank_first_evidence": round(mean(first_ranks), 2) if first_ranks else None,
                "api_calls": calls.get(strategy, 0),
                "seconds": round(seconds.get(strategy, 0.0), 1),
            }
        )
    return rows


def hits_to_records(hits: list[EvidenceHit]) -> list[dict]:
    return [{**asdict(h), "is_evidence": h.is_evidence} for h in hits]
