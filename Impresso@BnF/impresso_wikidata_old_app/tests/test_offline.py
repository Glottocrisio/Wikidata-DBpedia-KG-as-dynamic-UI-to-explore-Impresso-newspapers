from pathlib import Path as FsPath

import pytest

from impresso_kg.cache import DiskCache
from impresso_kg.collection_builder import build_collection, lookup_candidates, spec_to_params
from impresso_kg.config import Settings
from impresso_kg.evidence import EntityNames, EvidenceConfig, best_passage, split_sentences
from impresso_kg.graph import build_graph, export_graphml, export_json, to_pyvis_html
from impresso_kg.impresso_api import SearchParams
from impresso_kg.kg_entities import collect_entities, fetch_articles
from impresso_kg.pipeline import KGResult, build_names, find_paths, run_evidence
from impresso_kg.query_parser import QueryParser, QuerySpec
from impresso_kg.verbalize import verbalize

from .fakes import FakeAnthropic, FakeAPI, FakeDBpedia


# ------------------------------------------------------------------ search params
def test_search_params_build_valid_impresso_filters():
    from impresso.resources.search import SearchResource

    p = SearchParams(
        terms_all=["grève"], terms_any=["ouvriers", "Streik"], entity_ids=["a", "b"],
        newspaper_ids=["GDL"], date_from="1918-11-01", date_to="1918-11-30", languages=["fr", "de"],
    )
    kw = p.to_kwargs()
    filters = SearchResource._build_filters(None, kw.pop("term"), **kw)
    types = [f.type for f in filters]
    assert types.count("string") == 2 and "entity" in types and "daterange" in types
    assert "media_source" in types and "language" in types


# ------------------------------------------------------------------ Claude parsing
def test_query_parser_draft_and_refine(tmp_path):
    spec = {"title": "Grève générale 1918", "keywords_all": ["grève"], "keywords_any": ["Generalstreik"],
            "date_from": "1918-11-01", "date_to": "1918-12-31", "topic_terms": ["grève"]}
    fake = FakeAnthropic([
        {"spec": spec, "questions": [{"id": "topic", "question": "Which theme?", "options": ["army", "workers"]}]},
        {**spec, "countries": ["ch"]},
    ])
    parser = QueryParser(Settings(anthropic_api_key="x"), client=fake, cache=DiskCache(tmp_path / "c.sqlite"))
    draft = parser.draft_spec("event", "How was the 1918 general strike reported?")
    assert draft.questions[0].id == "topic"
    final = parser.refine_spec("event", "q", draft.spec, {"topic": "workers"})
    assert final.countries == ["ch"]
    call = fake.calls[0]
    assert call["tool_choice"]["name"] == "query_draft"
    assert "$ref" not in str(call["tools"][0]["input_schema"])
    # cached: a second identical draft does not hit the model
    parser.draft_spec("event", "How was the 1918 general strike reported?")
    assert len(fake.calls) == 2


# ------------------------------------------------------------------ collection + entities
def test_collection_and_ocr_filter():
    api = FakeAPI()
    spec = QuerySpec(title="t", keywords_any=["Napoléon"], entity_names=["Napoléon"], topic_terms=["guerre"])
    cand = lookup_candidates(api, spec)
    assert cand.entities["Napoléon"] and cand.topics
    params = spec_to_params(spec, ["aida-nap3"], ["tm-fr-1"])
    col, items = build_collection(api, spec, params)
    assert col["id"] == "col-1" and len(api.created[0][2]) == 3  # collection keeps all items

    arts = fetch_articles(api, SearchParams(collection_id="col-1"), ["GDL"], min_ocr=0.9)
    assert arts.total_fetched == 3 and len(arts.items) == 2 and arts.dropped_low_ocr == 1
    assert api.searches[-1].newspaper_ids == ["GDL"] and api.searches[-1].collection_id == "col-1"

    ents = collect_entities(api, arts.items)
    assert ents[0].label == "Napoléon III" and ents[0].n_articles == 2
    assert {e.wikidata_id for e in ents} == {"Q7721", "Q7729", "Q161851"}


# ------------------------------------------------------------------ evidence
def test_verbalize_and_passage():
    st = verbalize("child", {"fr": "Louis Bonaparte"}, {"fr": "Napoléon III"}, langs=("fr", "de"))
    assert st[0].text == "Napoléon III est le fils de Louis Bonaparte"
    s = EntityNames("u1", {"fr": "Napoléon III"}, type="person")
    o = EntityNames("u2", {"fr": "Louis Bonaparte"}, type="person")
    s.build_variants(); o.build_variants()
    text = "Hier soir à Paris. L'empereur NAPOLEON III, fils de Louis Bonaparte, est arrivé. Fin."
    sent, hs, ho, cues, score = best_passage(text, s, o, ["fils"])
    assert hs and ho and "fils" in cues and "Louis Bonaparte" in sent
    assert len(split_sentences("A. B. C.")) == 3


def test_full_pipeline_offline(tmp_path):
    api, db = FakeAPI(), FakeDBpedia()
    arts = fetch_articles(api, SearchParams(collection_id="col-1"), None, 0.9)
    ents = collect_entities(api, arts.items)
    qid_to_uri, paths = find_paths(db, ents, two_hop=True)
    assert len(paths) == 3
    names, prop_labels = build_names(api, db, ents, qid_to_uri, paths)
    kg = KGResult(ents, qid_to_uri, names, paths, prop_labels)
    cfg = EvidenceConfig(top_k=5, langs=("fr",))
    run_evidence(api, kg, SearchParams(collection_id="col-1"), cfg, cache=DiskCache(tmp_path / "c.sqlite"))

    # low-OCR article never appears as evidence
    assert all(h.ocr > 0.9 for h in kg.hits)
    by_strategy = {r["strategy"]: r for r in kg.comparison}
    assert set(by_strategy) == {"semantic_collection", "semantic_corpus", "semantic_comention"}
    assert by_strategy["semantic_collection"]["edges_with_evidence"] == 2
    assert by_strategy["semantic_collection"]["coverage"] == 1.0

    g = build_graph(kg)
    assert g.number_of_edges() == 2  # the 2-hop path reuses the two direct edges
    assert all(d["evidence"] > 0 for *_, d in g.edges(data=True))
    assert "Napoleon III" in to_pyvis_html(g)
    assert '"strategy_comparison"' in export_json(kg, g)
    assert "graphml" in export_graphml(g)
