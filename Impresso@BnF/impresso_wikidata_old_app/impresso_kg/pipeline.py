"""Glue between the steps: entities -> DBpedia paths -> evidence -> graph.

Usable from the Streamlit app, a notebook, or `python -m impresso_kg.cli`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .dbpedia import DBpedia, Path, short
from .evidence import EntityNames, EvidenceConfig, EvidenceFinder, EvidenceHit, compare_strategies, edge_key
from .impresso_api import ImpressoAPI, SearchParams
from .kg_entities import KGEntity

Progress = Callable[[str, int, int], None]


@dataclass
class KGResult:
    entities: list[KGEntity]
    qid_to_uri: dict[str, str]
    names: dict[str, EntityNames]
    paths: list[Path]
    prop_labels: dict[str, dict[str, str]]
    hits: list[EvidenceHit] = field(default_factory=list)
    comparison: list[dict] = field(default_factory=list)


def find_paths(
    dbpedia: DBpedia,
    entities: list[KGEntity],
    two_hop: bool = True,
    max_per_pair: int = 5,
    max_middle_degree: int | None = 2000,
    progress: Progress | None = None,
) -> tuple[dict[str, str], list[Path]]:
    qid_to_uri = dbpedia.map_wikidata(e.wikidata_id for e in entities)
    uris = list(dict.fromkeys(qid_to_uri.values()))
    if progress:
        progress("direct relations", 0, 1)
    paths = dbpedia.direct_relations(uris)
    if two_hop:
        paths += dbpedia.two_hop_paths(
            uris,
            max_per_pair=max_per_pair,
            max_middle_degree=max_middle_degree,
            progress=(lambda i, n: progress("2-hop paths", i, n)) if progress else None,
        )
    return qid_to_uri, paths


def build_names(
    api: ImpressoAPI | None,
    dbpedia: DBpedia,
    entities: list[KGEntity],
    qid_to_uri: dict[str, str],
    paths: list[Path],
    langs: tuple[str, ...] = ("fr", "de", "en"),
) -> tuple[dict[str, EntityNames], dict[str, dict[str, str]]]:
    """Names for every node on the paths + labels of every property used."""
    nodes = {n for p in paths for e in p.edges for n in (e.subject, e.object)}
    props = {e.predicate for p in paths for e in p.edges}
    labels = dbpedia.labels(nodes | props, langs=tuple(dict.fromkeys(langs + ("en",))))

    uri_to_entity = {qid_to_uri[e.wikidata_id]: e for e in entities if e.wikidata_id in qid_to_uri}

    # middle nodes are not in the collection: look them up in Impresso by their QID
    middle = sorted(nodes - set(uri_to_entity))
    middle_impresso: dict[str, dict] = {}
    if api is not None and middle:
        uri_to_qid = dbpedia.to_wikidata(middle)
        by_qid = api.entities_by_wikidata(uri_to_qid.values())
        middle_impresso = {u: by_qid[q] for u, q in uri_to_qid.items() if q in by_qid}

    persons = dbpedia.persons(middle) if middle else set()
    names: dict[str, EntityNames] = {}
    for uri in nodes:
        by_lang = dict(labels.get(uri, {})) or {"en": short(uri)}
        ent = uri_to_entity.get(uri)
        extra: list[str] = []
        if ent is not None:
            by_lang.setdefault("en", ent.label)
            extra = [ent.label] + [sf for sf, n in ent.surface_forms.most_common(5)]
            en = EntityNames(uri, by_lang, ent.impresso_id, ent.type)
        else:
            info = middle_impresso.get(uri, {})
            en = EntityNames(uri, by_lang, info.get("id"), info.get("type"))
            if info.get("label"):
                extra.append(info["label"])
        if en.type is None and uri in persons:
            en.type = "person"
        en.build_variants(extra)
        names[uri] = en
    prop_labels = {p: labels.get(p, {}) for p in props}
    return names, prop_labels


def run_evidence(
    api: ImpressoAPI,
    result: KGResult,
    scope: SearchParams,
    config: EvidenceConfig,
    selected_paths: list[Path] | None = None,
    cache=None,
    progress: Callable[[int, int], None] | None = None,
) -> KGResult:
    paths = selected_paths if selected_paths is not None else result.paths
    finder = EvidenceFinder(
        api, result.names, result.prop_labels, scope, config, cache=cache
    )
    result.hits = finder.run(paths, progress=progress)
    edges = list(dict.fromkeys(edge_key(e) for p in paths for e in p.edges))
    result.comparison = compare_strategies(result.hits, edges, finder.calls, finder.seconds)
    return result
