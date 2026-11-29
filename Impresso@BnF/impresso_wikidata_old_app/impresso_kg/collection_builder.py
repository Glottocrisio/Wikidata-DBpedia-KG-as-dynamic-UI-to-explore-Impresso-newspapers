"""Step 1 – from a parsed QuerySpec to an Impresso collection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .impresso_api import ImpressoAPI, SearchParams
from .query_parser import QuerySpec


@dataclass
class Candidates:
    """Lookups the user confirms before the collection is built."""

    entities: dict[str, list[dict]]  # entity name -> Impresso entity candidates
    topics: list[dict]


def lookup_candidates(api: ImpressoAPI, spec: QuerySpec) -> Candidates:
    entities = {name: api.find_entities(name, limit=8) for name in spec.entity_names}
    topics: dict[str, dict] = {}
    for term in spec.topic_terms:
        for t in api.find_topics(term, limit=6):
            topics.setdefault(t["id"], t)
    return Candidates(entities=entities, topics=list(topics.values()))


def spec_to_params(
    spec: QuerySpec,
    entity_ids: list[str] | None = None,
    topic_ids: list[str] | None = None,
    use_keywords: bool = True,
) -> SearchParams:
    """Selected entities are required (AND); topics are alternatives (OR)."""
    return SearchParams(
        terms_all=spec.keywords_all if use_keywords else [],
        terms_any=spec.keywords_any if use_keywords else [],
        title_terms=spec.title_keywords,
        entity_ids=list(entity_ids or []),
        topic_ids=list(topic_ids or []),
        languages=spec.languages,
        countries=spec.countries,
        date_from=spec.date_from,
        date_to=spec.date_to,
        front_page=spec.front_page or None,
    )


def build_collection(
    api: ImpressoAPI,
    spec: QuerySpec,
    params: SearchParams,
    max_items: int = 2000,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict, list[dict]]:
    """Run the search and save every hit into a new private collection.

    The OCR threshold is *not* applied here: the collection mirrors the query, and the
    quality filter is applied when the knowledge graph is built (step 2).
    """
    items = api.search(params, max_items=max_items, with_text=False, progress=progress)
    ids = [it["id"] for it in items]
    description = spec.description or spec.rationale or "Created by impresso-kg"
    col = api.create_collection(spec.title[:120], description[:500], ids)
    return col, items
