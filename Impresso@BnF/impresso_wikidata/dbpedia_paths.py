"""Relationship paths between DBpedia resources, found from Wikidata QIDs.

QIDs are mapped to DBpedia through `owl:sameAs` (redirects followed). Between the seed and each
linked entity we look for the shortest paths of at most `max_hops` hops (3 by default), any direction on each
hop, using only DBpedia ontology properties (dbo:*) and skipping the wikiPage* link noise. The pairs are
searched in parallel.
"""

import os
import time
from dataclasses import dataclass

import httpx
import streamlit as st

from parallel import run_parallel

ENDPOINT = os.getenv("DBPEDIA_ENDPOINT", "https://dbpedia.org/sparql")
HEADERS = {"User-Agent": "ImpressoDatathonBot/0.1 (https://impresso-project.ch; BCUL datathon) python-httpx"}
DBO = "http://dbpedia.org/ontology/"
DBR = "http://dbpedia.org/resource/"
WD = "http://www.wikidata.org/entity/"
PREFIXES = f"PREFIX dbo: <{DBO}>\nPREFIX owl: <http://www.w3.org/2002/07/owl#>\n" \
           "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"

# dbo properties that are in the ontology but carry no semantic relation
EXCLUDED_PROPS = ["abstract", "thumbnail", "soundRecording", "depiction", "individualisedGnd", "viafId",
                  "lccn", "orcidId", "isniId", "bnfId"]
DEFAULT_MAX_HOPS = 3
MAX_HOPS_LIMIT = 6
PARALLEL_QUERIES = 6   # concurrent path searches (the public endpoint allows a few parallel connections per IP)
PATHS_PER_PAIR = 5
PATH_TIMEOUT_S = 45    # budget for all the queries of one (seed, linked entity) pair
# Middle nodes linked from more resources than this (countries, big cities…) connect almost
# everything and make uninformative paths
MAX_MIDDLE_DEGREE = 2000


class DBpediaError(Exception):
    pass


@dataclass(frozen=True)
class Edge:
    subject: str    # DBpedia resource URI
    predicate: str  # dbo property URI
    object: str


def short(uri):
    return uri.rsplit("/", 1)[-1].replace("_", " ")


def _prop_filter(var):
    excluded = ", ".join(f"dbo:{p}" for p in EXCLUDED_PROPS)
    return (f'FILTER(STRSTARTS(STR({var}), "{DBO}") && !STRSTARTS(STR({var}), "{DBO}wikiPage") '
            f'&& {var} NOT IN ({excluded}))')


def _node_filter(var, *others):
    distinct = "".join(f" && {var} != {o}" for o in others)
    return f'FILTER(isIRI({var}) && STRSTARTS(STR({var}), "{DBR}"){distinct})'


@st.cache_data(show_spinner=False, persist="disk")
def sparql(query, _timeout_s=60):
    # Virtuoso's own `timeout` (ms) returns the partial results found so far instead of failing
    r = httpx.post(ENDPOINT, data={"query": PREFIXES + query, "format": "application/sparql-results+json",
                                   "timeout": str(int(_timeout_s * 1000))},
                   headers=HEADERS, timeout=_timeout_s + 10)
    r.raise_for_status()
    return [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]


def _values(uris):
    return " ".join(f"<{u}>" for u in uris)


def map_wikidata(qids):
    # QID -> DBpedia resource URI. With several candidates (e.g. a person and their house) keep the richest one.
    qids = sorted(set(qids))
    if not qids:
        return {}
    candidates = {}
    for row in sparql(f"""SELECT ?wd ?r ?red WHERE {{
          VALUES ?wd {{ {_values(WD + q for q in qids)} }}
          ?r owl:sameAs ?wd . FILTER(STRSTARTS(STR(?r), "{DBR}"))
          OPTIONAL {{ ?r dbo:wikiPageRedirects ?red }} }}"""):
        candidates.setdefault(row["wd"].rsplit("/", 1)[-1], set()).add(row.get("red") or row["r"])
    ambiguous = sorted({u for c in candidates.values() if len(c) > 1 for u in c})
    size = {}
    if ambiguous:
        for row in sparql(f"""SELECT ?r (COUNT(?o) AS ?n) WHERE {{ VALUES ?r {{ {_values(ambiguous)} }}
              ?r ?p ?o . FILTER(STRSTARTS(STR(?p), "{DBO}")) }} GROUP BY ?r"""):
            size[row["r"]] = int(row["n"])
    return {q: max(sorted(c), key=lambda u: size.get(u, 0)) for q, c in candidates.items()}


def to_wikidata(uris):
    # DBpedia URI -> QID (for the intermediate nodes of the paths)
    uris = sorted(set(uris))
    if not uris:
        return {}
    rows = sparql(f"""SELECT ?r ?wd WHERE {{ VALUES ?r {{ {_values(uris)} }} ?r owl:sameAs ?wd .
          FILTER(STRSTARTS(STR(?wd), "{WD}")) }}""")
    return {row["r"]: row["wd"].rsplit("/", 1)[-1] for row in rows}


def _hop(a, p, b, d):
    # One hop between ?a and ?b in either direction; ?d records which one was found
    return f'{{ {a} {p} {b} . BIND("out" AS {d}) }} UNION {{ {b} {p} {a} . BIND("in" AS {d}) }}'


def _paths_of_length(source, target, n_hops, timeout_s):
    nodes = [f"<{source}>"] + [f"?m{i}" for i in range(1, n_hops)] + [f"<{target}>"]
    patterns = [_hop(nodes[i], f"?p{i}", nodes[i + 1], f"?d{i}") for i in range(n_hops)]
    filters = [_prop_filter(f"?p{i}") for i in range(n_hops)]
    middles = nodes[1:-1]
    filters += [_node_filter(m, nodes[0], nodes[-1], *middles[:i]) for i, m in enumerate(middles)]
    variables = " ".join(f"?p{i} ?d{i}" for i in range(n_hops)) + " " + " ".join(middles)
    rows = sparql(f"SELECT DISTINCT {variables} WHERE {{ {' '.join(patterns)} {' '.join(filters)} }} "
                  f"LIMIT {PATHS_PER_PAIR * 20}", timeout_s)
    paths = []
    for r in rows:
        uris = [source] + [r[m[1:]] for m in middles] + [target]
        paths.append(tuple(Edge(uris[i], r[f"p{i}"], uris[i + 1]) if r[f"d{i}"] == "out"
                           else Edge(uris[i + 1], r[f"p{i}"], uris[i]) for i in range(n_hops)))
    return paths


def _hubs(nodes, timeout_s):
    nodes = sorted(nodes)
    if not nodes:
        return set()
    rows = sparql(f"""SELECT ?m (COUNT(?s) AS ?deg) WHERE {{ VALUES ?m {{ {_values(nodes)} }} ?s ?p ?m .
          FILTER(STRSTARTS(STR(?p), "{DBO}") && !STRSTARTS(STR(?p), "{DBO}wikiPage")) }} GROUP BY ?m""", timeout_s)
    return {r["m"] for r in rows if int(r["deg"]) > MAX_MIDDLE_DEGREE}


@st.cache_data(show_spinner=False, persist="disk")
def shortest_paths(source, target, max_hops=DEFAULT_MAX_HOPS):
    # The shortest paths (at most PATHS_PER_PAIR, at most `max_hops`) from `source` to `target`, as edge tuples.
    # Paths through hub nodes are dropped; if only those exist, the next length is tried.
    # Raises httpx.TimeoutException when the PATH_TIMEOUT_S budget runs out (failures are not cached).
    deadline = time.monotonic() + PATH_TIMEOUT_S

    def remaining():
        left = deadline - time.monotonic()
        if left < 1:
            raise httpx.TimeoutException("path search budget exhausted")
        return left

    for n_hops in range(1, max_hops + 1):
        paths = _paths_of_length(source, target, n_hops, remaining())
        if n_hops > 1 and paths:
            middles = {u for p in paths for e in p for u in (e.subject, e.object)} - {source, target}
            hubs = _hubs(middles, remaining())
            paths = [p for p in paths if not ({e.subject for e in p} | {e.object for e in p}) & hubs]
        if paths:
            return paths[:PATHS_PER_PAIR]
    return []


def labels(uris, langs=("fr", "en", "de")):
    # URI -> label in the first available language (French first, as in the notebook); resources and properties
    uris = sorted(set(uris))
    out = {}
    for i in range(0, len(uris), 80):
        rows = sparql(f"""SELECT ?u ?l ?lang WHERE {{ VALUES ?u {{ {_values(uris[i:i + 80])} }} ?u rdfs:label ?l .
              FILTER(LANG(?l) IN ({", ".join(f'"{lang}"' for lang in langs)})) BIND(LANG(?l) AS ?lang) }}""")
        by_lang = {}
        for r in rows:
            by_lang.setdefault(r["u"], {})[r.get("lang") or ""] = r["l"]
        out.update({u: next((ls[lang] for lang in langs if lang in ls), short(u)) for u, ls in by_lang.items()})
    return {u: out.get(u, short(u)) for u in uris}


def enriched_graph(seed, linked, max_hops=DEFAULT_MAX_HOPS, progress=None):
    """Seed, linked entities and every intermediate node on the shortest seed -> linked paths.

    `seed` is {qid, label, labels}, `linked` a list of {qid, label}. Returns {nodes, edges, status} where
    each node has uri, qid, label, labels, kind (seed / linked / intermediate) and connected."""
    uris = map_wikidata([seed["qid"]] + [e["qid"] for e in linked])
    if seed["qid"] not in uris:
        raise DBpediaError(f"{seed['label']} ({seed['qid']}) has no DBpedia resource.")
    seed_uri = uris[seed["qid"]]
    nodes = {seed_uri: {"uri": seed_uri, "qid": seed["qid"], "label": seed["label"], "labels": seed["labels"],
                        "kind": "seed"}}
    status = {}
    for e in linked:
        if e["qid"] not in uris:
            status[e["qid"]] = "no DBpedia resource"
        elif uris[e["qid"]] != seed_uri:
            nodes.setdefault(uris[e["qid"]], {"uri": uris[e["qid"]], "qid": e["qid"], "label": e["label"],
                                              "labels": [e["label"]], "kind": "linked"})
    targets = [u for u, n in nodes.items() if n["kind"] == "linked"]
    edges = set()
    if progress:
        progress(0, len(targets), "")
    found = run_parallel(lambda uri: shortest_paths(seed_uri, uri, max_hops), targets, PARALLEL_QUERIES)
    for done, (uri, paths) in enumerate(found, 1):
        if progress:
            progress(done, len(targets), nodes[uri]["label"])
        if isinstance(paths, httpx.TimeoutException):
            status[nodes[uri]["qid"]] = f"timed out after {PATH_TIMEOUT_S} s"
        elif isinstance(paths, Exception):
            status[nodes[uri]["qid"]] = f"DBpedia error: {paths}"
        else:
            status[nodes[uri]["qid"]] = (f"{len(paths)} path(s) of {len(paths[0])} hop(s)" if paths
                                         else f"no path within {max_hops} hops")
            for path in paths:
                for edge in path:
                    edges.add(edge)
                    for u in (edge.subject, edge.object):
                        nodes.setdefault(u, {"uri": u, "qid": None, "kind": "intermediate"})

    middles = [u for u, n in nodes.items() if n["kind"] == "intermediate"]
    lookups = {"labels": lambda: labels(middles + [e.predicate for e in edges]), "qids": lambda: to_wikidata(middles)}
    found = dict(run_parallel(lambda name: lookups[name](), list(lookups), 2))
    names, qids = [{} if isinstance(found[k], Exception) else found[k] for k in ("labels", "qids")]
    for u in middles:
        name = names.get(u, short(u))
        nodes[u].update(label=name, labels=[name], qid=qids.get(u))
    for p in {e.predicate for e in edges}:
        # Some properties are "labelled" with a whole description sentence: show their name instead
        if len(names.get(p, "")) > 40:
            names[p] = short(p)
    connected = {e.subject for e in edges} | {e.object for e in edges}
    for n in nodes.values():
        n["connected"] = n["kind"] == "seed" or n["uri"] in connected
    return {"nodes": list(nodes.values()),
            "edges": [{"subject": e.subject, "predicate": e.predicate, "object": e.object,
                       "label": names.get(e.predicate, short(e.predicate))}
                      for e in sorted(edges, key=lambda e: (e.subject, e.predicate, e.object))],
            "status": status}
