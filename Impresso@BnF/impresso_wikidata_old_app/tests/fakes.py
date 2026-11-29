"""Offline stand-ins for the Impresso API, Claude and DBpedia used in tests."""

from __future__ import annotations

from types import SimpleNamespace

from impresso_kg.dbpedia import Edge, Path
from impresso_kg.impresso_api import SearchParams


def article(aid, text, ocr, persons=(), lang="fr", media="GDL", date="1870-07-20T00:00:00Z"):
    return {
        "id": aid,
        "meta": {"mediaId": media, "mediaTitle": media, "date": date},
        "text": {"title": text[:30], "content": text, "langCode": lang},
        "semanticEnrichments": {
            "ocrQuality": ocr,
            "namedEntities": {"persons": [{"id": pid, "label": lab, "count": 1} for pid, lab in persons]},
            "mentions": {"persons": [{"surfaceForm": lab} for _, lab in persons]},
        },
    }


NAP3 = ("aida-nap3", "Napoléon III")
LOUIS = ("aida-louis", "Louis Bonaparte")
HORT = ("aida-hort", "Hortense de Beauharnais")

ARTICLES = [
    article("GDL-1870-07-20-a-i0001", "Napoléon III est le fils de Louis Bonaparte. L'empereur partit hier.", 0.97, [NAP3, LOUIS]),
    article("GDL-1870-07-21-a-i0002", "La reine Hortense de Beauharnais, mère de Napoléon III, est morte.", 0.95, [NAP3, HORT]),
    article("GDL-1870-07-22-a-i0003", "Nouvelles de Paris. Louis Bonaparte n'est plus.", 0.6, [LOUIS]),  # bad OCR
]

ENTITIES = {
    "aida-nap3": {"id": "aida-nap3", "label": "Napoléon III", "type": "person", "wikidataId": "Q7721", "totalMentions": 900},
    "aida-louis": {"id": "aida-louis", "label": "Louis Bonaparte", "type": "person", "wikidataId": "Q7729", "totalMentions": 90},
    "aida-hort": {"id": "aida-hort", "label": "Hortense de Beauharnais", "type": "person", "wikidataId": "Q161851", "totalMentions": 40},
}


class FakeAPI:
    """Mimics impresso_kg.impresso_api.ImpressoAPI."""

    def __init__(self, articles=ARTICLES):
        self.articles = articles
        self.searches: list[SearchParams] = []
        self.created: list[tuple] = []

    def count(self, params):
        return len(self.articles)

    def search(self, params, max_items=1000, with_text=True, progress=None, order_by=None):
        self.searches.append(params)
        items = self.articles[:max_items]
        if progress:
            progress(len(items), len(items))
        return items

    def facet(self, facet, params, limit=100):
        return [{"id": "GDL", "label": "Gazette de Lausanne", "count": 3}]

    def find_topics(self, term, limit=10):
        return [{"id": "tm-fr-1", "language": "fr", "words": "guerre, armée", "count": 10}]

    def find_entities(self, term, entity_type=None, limit=10):
        return [e for e in ENTITIES.values() if term.lower() in e["label"].lower()]

    def resolve_entities(self, ids, batch=50):
        return {i: ENTITIES[i] for i in ids if i in ENTITIES}

    def entities_by_wikidata(self, qids, batch=50):
        return {e["wikidataId"]: e for e in ENTITIES.values() if e["wikidataId"] in set(qids)}

    def create_collection(self, title, description, item_ids, batch=100):
        self.created.append((title, description, list(item_ids)))
        return {"id": "col-1", "title": title}

    def get_content_item(self, item_id):
        return next(a for a in self.articles if a["id"] == item_id)

    def embed_text(self, text):
        return "emb:" + text

    def semantic_search(self, embedding, params, limit=20, with_text=True):
        return self.articles[:limit]


URI = {
    "Q7721": "http://dbpedia.org/resource/Napoleon_III",
    "Q7729": "http://dbpedia.org/resource/Louis_Bonaparte",
    "Q161851": "http://dbpedia.org/resource/Hortense_de_Beauharnais",
}
DBO = "http://dbpedia.org/ontology/"


class FakeDBpedia:
    def map_wikidata(self, qids):
        return {q: URI[q] for q in qids if q in URI}

    def direct_relations(self, uris):
        return [
            Path(URI["Q7729"], URI["Q7721"], (Edge(URI["Q7729"], DBO + "child", URI["Q7721"]),)),
            Path(URI["Q161851"], URI["Q7721"], (Edge(URI["Q161851"], DBO + "child", URI["Q7721"]),)),
        ]

    def two_hop_paths(self, uris, **kw):
        return [
            Path(
                URI["Q161851"],
                URI["Q7729"],
                (
                    Edge(URI["Q161851"], DBO + "child", URI["Q7721"]),
                    Edge(URI["Q7729"], DBO + "child", URI["Q7721"]),
                ),
            )
        ]

    def labels(self, uris, langs=("en",)):
        out = {}
        for u in uris:
            if u.startswith(DBO):
                out[u] = {"en": "child", "fr": "enfant", "de": "Kind"}
            else:
                out[u] = {"en": u.rsplit("/", 1)[-1].replace("_", " ")}
        return out

    def to_wikidata(self, uris):
        inv = {v: k for k, v in URI.items()}
        return {u: inv[u] for u in uris if u in inv}

    def persons(self, uris):
        return set(uris)


class FakeAnthropic:
    """Returns a scripted tool_use block for each call."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        data = self.payloads.pop(0)
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=data)])
