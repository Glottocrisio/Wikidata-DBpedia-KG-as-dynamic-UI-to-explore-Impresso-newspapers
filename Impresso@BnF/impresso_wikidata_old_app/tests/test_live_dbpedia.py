"""Live test against the public DBpedia endpoint: `pytest -m network`."""

import pytest

from impresso_kg.dbpedia import DBpedia

pytestmark = pytest.mark.network


def test_napoleon_family_paths():
    db = DBpedia()
    m = db.map_wikidata(["Q7721", "Q7729", "Q72"])
    assert m["Q7721"].endswith("/Napoleon_III") and m["Q72"].endswith("/Zurich")  # redirect followed
    direct = db.direct_relations(list(m.values()))
    props = {(p.edges[0].prop) for p in direct}
    assert props & {"child", "parent"}
