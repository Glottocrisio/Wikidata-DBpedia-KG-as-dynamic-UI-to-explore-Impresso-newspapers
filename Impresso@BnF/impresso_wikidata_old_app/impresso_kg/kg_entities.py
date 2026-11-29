"""Step 2 – select high-quality articles and collect their Wikidata-linked entities."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .impresso_api import ImpressoAPI, SearchParams, item_entities, passes_ocr


@dataclass
class KGEntity:
    impresso_id: str
    label: str
    type: str
    wikidata_id: str | None
    articles: set[str] = field(default_factory=set)
    mentions: int = 0
    surface_forms: Counter = field(default_factory=Counter)

    @property
    def n_articles(self) -> int:
        return len(self.articles)


@dataclass
class ArticleSet:
    items: list[dict]  # articles that passed the OCR threshold
    dropped_low_ocr: int
    total_fetched: int


def fetch_articles(
    api: ImpressoAPI,
    base: SearchParams,
    newspaper_ids: list[str] | None,
    min_ocr: float,
    max_items: int = 2000,
    progress: Callable[[int, int], None] | None = None,
) -> ArticleSet:
    """Articles of the collection (`base` is usually SearchParams(collection_id=…)),
    optionally restricted to some newspapers (none selected = all newspapers),
    keeping only those with OCR quality > `min_ocr`."""
    from dataclasses import replace

    params = replace(base, newspaper_ids=list(newspaper_ids or []) or base.newspaper_ids)
    items = api.search(params, max_items=max_items, with_text=True, progress=progress)
    good = [it for it in items if passes_ocr(it, min_ocr)]
    return ArticleSet(items=good, dropped_low_ocr=len(items) - len(good), total_fetched=len(items))


def collect_entities(api: ImpressoAPI, articles: list[dict]) -> list[KGEntity]:
    """Aggregate linked entities over the articles and resolve their Wikidata ids."""
    by_id: dict[str, KGEntity] = {}
    for art in articles:
        for e in item_entities(art):
            ent = by_id.get(e["id"])
            if ent is None:
                ent = by_id[e["id"]] = KGEntity(e["id"], e.get("label") or e["id"], e["type"], None)
            ent.articles.add(art["id"])
            ent.mentions += e.get("count") or 1

    _add_surface_forms(articles, by_id)

    resolved = api.resolve_entities(by_id.keys())
    for eid, ent in by_id.items():
        info = resolved.get(eid) or {}
        ent.wikidata_id = info.get("wikidataId")
        ent.label = info.get("label") or ent.label
        if info.get("type"):
            ent.type = info["type"]
    out = [e for e in by_id.values() if e.wikidata_id]
    out.sort(key=lambda e: (e.n_articles, e.mentions), reverse=True)
    return out


def _add_surface_forms(articles: list[dict], by_id: dict[str, KGEntity]) -> None:
    """Mentions carry surface forms but no entity id; attach them to entities whose label
    shares a token with the surface form (good enough to enrich name matching later)."""
    by_token: dict[str, list[KGEntity]] = defaultdict(list)
    for ent in by_id.values():
        for tok in ent.label.lower().split():
            if len(tok) > 2:
                by_token[tok].append(ent)
    for art in articles:
        mentions = (art.get("semanticEnrichments") or {}).get("mentions") or {}
        for group in mentions.values():
            for m in group or []:
                sf = (m.get("surfaceForm") or "").strip()
                for tok in sf.lower().split():
                    for ent in by_token.get(tok, []):
                        if art["id"] in ent.articles:
                            ent.surface_forms[sf] += 1
