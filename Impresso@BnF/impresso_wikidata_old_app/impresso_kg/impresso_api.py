"""Thin, retry-aware wrapper around the official `impresso` Python client.

All functions return plain dicts/lists so that the rest of the project (and the tests)
do not depend on the client's container classes.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .config import Settings

log = logging.getLogger(__name__)

PAGE_SIZE = 100


# --------------------------------------------------------------------------- connection
def connect(settings: Settings, token: str | None = None):
    """Connect to the Impresso public API without the interactive prompt.

    The token comes from the argument or from IMPRESSO_TOKEN; it is the token generated
    on https://dev.impresso-project.ch/datalab/token (dev host by default).
    """
    from impresso.client import ImpressoClient
    from impresso.util.token import get_jwt_status

    token = token or settings.impresso_token
    if not token:
        raise ValueError(
            "No Impresso token. Generate one at https://dev.impresso-project.ch/datalab/token "
            "and set IMPRESSO_TOKEN (or paste it in the app)."
        )
    status, _ = get_jwt_status(token)
    if status != "valid":
        raise ValueError(f"The Impresso token is {status}. Generate a new one in the Datalab.")
    return ImpressoClient(api_url=settings.impresso_api_url, api_bearer_token=token)


def with_retry(fn: Callable[[], Any], attempts: int = 5, base_delay: float = 2.0) -> Any:
    """Retry on rate limits / transient server errors with exponential back-off."""
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # the client raises different error types per version
            msg = str(exc)
            transient = any(code in msg for code in ("429", "502", "503", "504", "Timeout", "timed out"))
            if not transient or i == attempts - 1:
                raise
            delay = base_delay * (2**i)
            log.warning("Impresso API transient error (%s); retrying in %.0fs", msg[:80], delay)
            time.sleep(delay)


# --------------------------------------------------------------------------- search params
@dataclass
class SearchParams:
    """Settings understood by `client.search.find` (a subset, all optional)."""

    terms_all: list[str] = field(default_factory=list)  # every term must appear
    terms_any: list[str] = field(default_factory=list)  # at least one of these must appear
    title_terms: list[str] = field(default_factory=list)
    entity_ids: list[str] = field(default_factory=list)  # Impresso entity ids (AND)
    mentions: list[str] = field(default_factory=list)  # entity surface forms (OR)
    topic_ids: list[str] = field(default_factory=list)  # OR
    newspaper_ids: list[str] = field(default_factory=list)  # OR
    languages: list[str] = field(default_factory=list)  # OR
    countries: list[str] = field(default_factory=list)  # OR
    collection_id: str | None = None
    date_from: str | None = None  # YYYY-MM-DD
    date_to: str | None = None
    front_page: bool | None = None

    def to_kwargs(self) -> dict[str, Any]:
        from impresso import AND, OR, DateRange

        def or_(xs):
            return xs[0] if len(xs) == 1 else OR(*xs)

        def and_(xs):
            return xs[0] if len(xs) == 1 else AND(*xs)

        kw: dict[str, Any] = {}
        # `term` accepts AND/OR term sets; chaining them with `&` combines both constraints.
        if self.terms_all and self.terms_any:
            kw["term"] = AND(*self.terms_all) & OR(*self.terms_any)
        elif self.terms_all:
            kw["term"] = and_(self.terms_all)
        elif self.terms_any:
            kw["term"] = or_(self.terms_any)
        if self.title_terms:
            kw["title"] = or_(self.title_terms)
        if self.entity_ids:
            kw["entity_id"] = and_(self.entity_ids)
        if self.mentions:
            kw["mention"] = or_(self.mentions)
        if self.topic_ids:
            kw["topic_id"] = or_(self.topic_ids)
        if self.newspaper_ids:
            kw["media_source_id"] = or_(self.newspaper_ids)
        if self.languages:
            kw["language"] = or_(self.languages)
        if self.countries:
            kw["country"] = or_(self.countries)
        if self.collection_id:
            kw["collection_id"] = self.collection_id
        if self.date_from or self.date_to:
            kw["date_range"] = DateRange(self.date_from or "1700-01-01", self.date_to or "2030-12-31")
        if self.front_page:
            kw["front_page"] = True
        return kw


# --------------------------------------------------------------------------- helpers on items
def ocr_quality(item: dict) -> float | None:
    return (item.get("semanticEnrichments") or {}).get("ocrQuality")


def passes_ocr(item: dict, threshold: float) -> bool:
    q = ocr_quality(item)
    return q is not None and q > threshold


def item_text(item: dict) -> str:
    t = item.get("text") or {}
    return t.get("content") or t.get("snippet") or ""


def item_title(item: dict) -> str:
    return (item.get("text") or {}).get("title") or ""


def item_language(item: dict) -> str | None:
    return (item.get("text") or {}).get("langCode")


def item_media(item: dict) -> tuple[str | None, str | None]:
    m = item.get("meta") or {}
    return m.get("mediaId"), m.get("mediaTitle")


def item_entities(item: dict) -> list[dict]:
    """Linked named entities of a content item: [{id, label, count, type}]."""
    ne = (item.get("semanticEnrichments") or {}).get("namedEntities") or {}
    out = []
    for key, typ in (("persons", "person"), ("locations", "location"), ("organisations", "organisation")):
        for e in ne.get(key) or []:
            if e.get("id"):
                out.append({**e, "type": typ})
    return out


# --------------------------------------------------------------------------- API facade
class ImpressoAPI:
    def __init__(self, client):
        self.client = client

    # ---- search
    def count(self, params: SearchParams) -> int:
        res = with_retry(lambda: self.client.search.find(limit=1, **params.to_kwargs()))
        return res.total

    def search(
        self,
        params: SearchParams,
        max_items: int = 1000,
        with_text: bool = True,
        progress: Callable[[int, int], None] | None = None,
        order_by: str | None = None,
    ) -> list[dict]:
        kwargs = params.to_kwargs()
        items: list[dict] = []
        offset = 0
        total = None
        while len(items) < max_items:
            res = with_retry(
                lambda: self.client.search.find(
                    limit=min(PAGE_SIZE, max_items - len(items)),
                    offset=offset,
                    with_text_contents=with_text,
                    order_by=order_by,
                    **kwargs,
                )
            )
            page = res.raw.get("data", [])
            total = res.total if total is None else total
            items.extend(page)
            offset += len(page)
            if progress:
                progress(len(items), min(total, max_items))
            if not page or offset >= total:
                break
        return items

    def facet(self, facet: str, params: SearchParams, limit: int = 100) -> list[dict]:
        res = with_retry(
            lambda: self.client.search.facet(facet=facet, order_by="count", limit=limit, **params.to_kwargs())
        )
        out = []
        for b in res.raw.get("data", []):
            item = b.get("item") or {}
            label = b.get("label") or item.get("name") or item.get("title") or b.get("value")
            out.append({"id": b.get("value"), "label": label, "count": b.get("count", 0)})
        return out

    # ---- lookup resources
    def find_topics(self, term: str, limit: int = 10) -> list[dict]:
        res = with_retry(lambda: self.client.topics.find(term=term, limit=limit))
        out = []
        for t in res.raw.get("data", []):
            words = ", ".join(w["w"] for w in (t.get("words") or [])[:8])
            out.append(
                {"id": t["id"], "language": t.get("language"), "words": words, "count": t.get("contentItemsCount")}
            )
        return out

    def find_entities(self, term: str, entity_type: str | None = None, limit: int = 10) -> list[dict]:
        res = with_retry(
            lambda: self.client.entities.find(term=term, entity_type=entity_type, resolve=True, limit=limit)
        )
        return res.raw.get("data", [])

    def find_media_sources(self, term: str | None = None, limit: int = 50) -> list[dict]:
        res = with_retry(lambda: self.client.media_sources.find(term=term, type="newspaper", limit=limit))
        return res.raw.get("data", [])

    def resolve_entities(self, entity_ids: Iterable[str], batch: int = 50) -> dict[str, dict]:
        """Impresso entity id -> {id, label, type, wikidataId, totalContentItems}."""
        from impresso import OR

        ids = list(dict.fromkeys(entity_ids))
        out: dict[str, dict] = {}
        for i in range(0, len(ids), batch):
            chunk = ids[i : i + batch]
            sel = chunk[0] if len(chunk) == 1 else OR(*chunk)
            res = with_retry(lambda: self.client.entities.find(entity_id=sel, limit=len(chunk)))
            for e in res.raw.get("data", []):
                out[e["id"]] = e
        return out

    def entities_by_wikidata(self, qids: Iterable[str], batch: int = 50) -> dict[str, dict]:
        """QID -> Impresso entity (the one with most mentions when several share the QID)."""
        from impresso import OR

        qids = list(dict.fromkeys(q for q in qids if q))
        out: dict[str, dict] = {}
        for i in range(0, len(qids), batch):
            chunk = qids[i : i + batch]
            sel = chunk[0] if len(chunk) == 1 else OR(*chunk)
            res = with_retry(lambda: self.client.entities.find(wikidata_id=sel, limit=100))
            for e in res.raw.get("data", []):
                q = e.get("wikidataId")
                if q and (q not in out or (e.get("totalMentions") or 0) > (out[q].get("totalMentions") or 0)):
                    out[q] = e
        return out

    def get_content_item(self, item_id: str) -> dict:
        res = with_retry(lambda: self.client.content_items.get(item_id))
        return res.raw

    # ---- collections
    def create_collection(self, title: str, description: str, item_ids: list[str], batch: int = 100) -> dict:
        col = with_retry(lambda: self.client.collections.create(title=title, description=description)).raw
        for i in range(0, len(item_ids), batch):
            chunk = item_ids[i : i + batch]
            with_retry(lambda: self.client.collections.add_items(col["id"], chunk))
        return col

    def list_collections(self, limit: int = 50) -> list[dict]:
        res = with_retry(lambda: self.client.collections.find(limit=limit))
        return res.raw.get("data", [])

    # ---- semantic search
    def embed_text(self, text: str) -> str:
        return with_retry(lambda: self.client.tools.embed_text(text=text, target="text"))

    def semantic_search(
        self, embedding: str, params: SearchParams, limit: int = 20, with_text: bool = True
    ) -> list[dict]:
        res = with_retry(
            lambda: self.client.search.find(
                embedding=embedding, limit=limit, with_text_contents=with_text, **params.to_kwargs()
            )
        )
        return res.raw.get("data", [])
