"""Step 3 – relationship paths between Wikidata entities, read from DBpedia.

Wikidata QIDs are mapped to DBpedia resources through `owl:sameAs`, then we look for
  * direct links      A –p→ B  (either direction)
  * 2-hop paths       A –p1– M –p2– B (any direction on each hop)
using only DBpedia ontology properties (dbo:*) and skipping the wikiPage* link noise.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Iterable

import requests

from .cache import DiskCache

log = logging.getLogger(__name__)

DBO = "http://dbpedia.org/ontology/"
DBR = "http://dbpedia.org/resource/"
WD = "http://www.wikidata.org/entity/"

PREFIXES = f"""PREFIX dbo: <{DBO}>
PREFIX dbr: <{DBR}>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
"""

# dbo properties that are technically in the ontology but carry no semantic relation
EXCLUDED_PROPS = {
    "abstract", "thumbnail", "wikiPageWikiLink", "wikiPageRedirects", "wikiPageDisambiguates",
    "wikiPageExternalLink", "wikiPageID", "wikiPageRevisionID", "wikiPageLength",
    "wikiPageOutDegree", "wikiPageInterLanguageLink", "wikiPageUsesTemplate", "soundRecording",
    "depiction", "individualisedGnd", "viafId", "lccn", "orcidId", "isniId", "bnfId",
}


def _prop_filter(var: str) -> str:
    excl = ", ".join(f"dbo:{p}" for p in sorted(EXCLUDED_PROPS))
    return (
        f'FILTER(STRSTARTS(STR({var}), "{DBO}") && '
        f'!STRSTARTS(STR({var}), "{DBO}wikiPage") && {var} NOT IN ({excl}))'
    )


@dataclass(frozen=True)
class Edge:
    subject: str  # DBpedia resource URI
    predicate: str  # dbo property URI
    object: str

    @property
    def prop(self) -> str:
        return self.predicate.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Path:
    source: str  # DBpedia URI of the first entity
    target: str  # DBpedia URI of the second entity
    edges: tuple[Edge, ...]  # 1 edge (direct) or 2 edges (via a middle node)

    @property
    def length(self) -> int:
        return len(self.edges)

    @property
    def middle(self) -> str | None:
        if self.length == 1:
            return None
        nodes = {self.edges[0].subject, self.edges[0].object} & {self.edges[1].subject, self.edges[1].object}
        return next(iter(nodes - {self.source, self.target}), None)


def short(uri: str) -> str:
    return uri.rsplit("/", 1)[-1].replace("_", " ")


class DBpedia:
    def __init__(
        self,
        endpoint: str = "https://dbpedia.org/sparql",
        cache: DiskCache | None = None,
        timeout: int = 120,
        session: requests.Session | None = None,
    ):
        self.endpoint = endpoint
        self.cache = cache
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = "impresso-kg/0.1 (research prototype)"

    # ------------------------------------------------------------------ low level
    def select(self, query: str, attempts: int = 4) -> list[dict[str, str]]:
        def run():
            for i in range(attempts):
                try:
                    r = self.session.post(
                        self.endpoint,
                        data={"query": PREFIXES + query, "format": "application/sparql-results+json"},
                        timeout=self.timeout,
                    )
                    r.raise_for_status()
                    return [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]
                except (requests.RequestException, ValueError) as exc:
                    if i == attempts - 1:
                        raise
                    log.warning("DBpedia query failed (%s), retrying", exc)
                    time.sleep(3 * (i + 1))

        if self.cache is None:
            return run()
        return self.cache.memo("sparql", [self.endpoint, query], run)

    # ------------------------------------------------------------------ mapping
    def map_wikidata(self, qids: Iterable[str], batch: int = 60) -> dict[str, str]:
        """QID -> DBpedia resource URI (redirects are followed; the richest resource wins)."""
        qids = list(dict.fromkeys(q for q in qids if q))
        candidates: dict[str, set[str]] = {}
        for i in range(0, len(qids), batch):
            values = " ".join(f"<{WD}{q}>" for q in qids[i : i + batch])
            rows = self.select(
                f"""SELECT ?wd ?r ?red WHERE {{
                  VALUES ?wd {{ {values} }}
                  ?r owl:sameAs ?wd . FILTER(STRSTARTS(STR(?r), "{DBR}"))
                  OPTIONAL {{ ?r dbo:wikiPageRedirects ?red }}
                }}"""
            )
            for row in rows:
                q = row["wd"].rsplit("/", 1)[-1]
                candidates.setdefault(q, set()).add(row.get("red") or row["r"])
        # several candidates (e.g. a person and their house): keep the one with most dbo facts
        ambiguous = sorted({u for c in candidates.values() if len(c) > 1 for u in c})
        size: dict[str, int] = {}
        for i in range(0, len(ambiguous), batch):
            values = " ".join(f"<{u}>" for u in ambiguous[i : i + batch])
            for row in self.select(
                f"""SELECT ?r (COUNT(?o) AS ?n) WHERE {{ VALUES ?r {{ {values} }} ?r ?p ?o .
                  FILTER(STRSTARTS(STR(?p), "{DBO}")) }} GROUP BY ?r"""
            ):
                size[row["r"]] = int(row["n"])
        return {q: max(sorted(c), key=lambda u: size.get(u, 0)) for q, c in candidates.items()}

    def to_wikidata(self, uris: Iterable[str], batch: int = 60) -> dict[str, str]:
        """DBpedia URI -> QID (used for middle nodes of 2-hop paths)."""
        uris = sorted(set(uris))
        out: dict[str, str] = {}
        for i in range(0, len(uris), batch):
            values = " ".join(f"<{u}>" for u in uris[i : i + batch])
            for row in self.select(
                f"""SELECT ?r ?wd WHERE {{ VALUES ?r {{ {values} }} ?r owl:sameAs ?wd .
                  FILTER(STRSTARTS(STR(?wd), "{WD}")) }}"""
            ):
                out[row["r"]] = row["wd"].rsplit("/", 1)[-1]
        return out

    def persons(self, uris: Iterable[str], batch: int = 80) -> set[str]:
        uris = sorted(set(uris))
        out: set[str] = set()
        for i in range(0, len(uris), batch):
            values = " ".join(f"<{u}>" for u in uris[i : i + batch])
            out |= {r["r"] for r in self.select(f"SELECT ?r WHERE {{ VALUES ?r {{ {values} }} ?r a dbo:Person }}")}
        return out

    # ------------------------------------------------------------------ paths
    def direct_relations(self, uris: list[str], batch: int = 40) -> list[Path]:
        uris = list(dict.fromkeys(uris))
        all_values = " ".join(f"<{u}>" for u in uris)
        paths: set[Path] = set()
        for i in range(0, len(uris), batch):
            chunk = " ".join(f"<{u}>" for u in uris[i : i + batch])
            rows = self.select(
                f"""SELECT DISTINCT ?a ?p ?b WHERE {{
                  VALUES ?a {{ {chunk} }} VALUES ?b {{ {all_values} }}
                  ?a ?p ?b . FILTER(?a != ?b) {_prop_filter("?p")}
                }}"""
            )
            for r in rows:
                a, b = sorted((r["a"], r["b"]))
                paths.add(Path(a, b, (Edge(r["a"], r["p"], r["b"]),)))
        return sorted(paths, key=lambda p: (p.source, p.target, p.edges[0].predicate))

    def two_hop_paths(
        self,
        uris: list[str],
        max_per_pair: int = 5,
        max_middle_degree: int | None = 2000,
        limit_per_query: int = 1000,
        progress: Callable[[int, int], None] | None = None,
    ) -> list[Path]:
        """For every unordered pair (A, B): A –p1– M –p2– B.

        `max_middle_degree` drops hub nodes (countries, big cities, "Catholic Church" …) that
        connect almost everything and produce uninformative paths.
        """
        uris = sorted(dict.fromkeys(uris))
        paths: list[Path] = []
        per_pair: dict[tuple[str, str], int] = {}
        for n, a in enumerate(uris):
            others = uris[n + 1 :]
            if progress:
                progress(n + 1, len(uris))
            if not others:
                continue
            for j in range(0, len(others), 40):
                values_b = " ".join(f"<{u}>" for u in others[j : j + 40])
                rows = self.select(
                    f"""SELECT DISTINCT ?p1 ?d1 ?m ?p2 ?d2 ?b WHERE {{
                      VALUES ?a {{ <{a}> }} VALUES ?b {{ {values_b} }}
                      {{ ?a ?p1 ?m . BIND("out" AS ?d1) }} UNION {{ ?m ?p1 ?a . BIND("in" AS ?d1) }}
                      {{ ?m ?p2 ?b . BIND("out" AS ?d2) }} UNION {{ ?b ?p2 ?m . BIND("in" AS ?d2) }}
                      FILTER(isIRI(?m) && STRSTARTS(STR(?m), "{DBR}") && ?m != ?a && ?m != ?b)
                      {_prop_filter("?p1")} {_prop_filter("?p2")}
                    }} LIMIT {limit_per_query}"""
                )
                for r in rows:
                    key = (a, r["b"])
                    if per_pair.get(key, 0) >= max_per_pair:
                        continue
                    e1 = Edge(a, r["p1"], r["m"]) if r["d1"] == "out" else Edge(r["m"], r["p1"], a)
                    e2 = Edge(r["m"], r["p2"], r["b"]) if r["d2"] == "out" else Edge(r["b"], r["p2"], r["m"])
                    paths.append(Path(a, r["b"], (e1, e2)))
                    per_pair[key] = per_pair.get(key, 0) + 1
        if max_middle_degree:
            hubs = self._hubs({p.middle for p in paths if p.middle}, max_middle_degree)
            paths = [p for p in paths if p.middle not in hubs]
        return paths

    def _hubs(self, nodes: set[str], max_degree: int, batch: int = 60) -> set[str]:
        nodes_l = sorted(nodes)
        hubs: set[str] = set()
        for i in range(0, len(nodes_l), batch):
            values = " ".join(f"<{u}>" for u in nodes_l[i : i + batch])
            rows = self.select(
                f"""SELECT ?m (COUNT(?s) AS ?deg) WHERE {{
                  VALUES ?m {{ {values} }} ?s ?p ?m . FILTER(STRSTARTS(STR(?p), "{DBO}"))
                  FILTER(!STRSTARTS(STR(?p), "{DBO}wikiPage"))
                }} GROUP BY ?m"""
            )
            hubs |= {r["m"] for r in rows if int(r["deg"]) > max_degree}
        return hubs

    # ------------------------------------------------------------------ labels
    def labels(self, uris: Iterable[str], langs: tuple[str, ...] = ("en", "fr", "de")) -> dict[str, dict[str, str]]:
        """URI -> {lang: label}; works for resources and dbo properties."""
        uris = sorted(set(uris))
        out: dict[str, dict[str, str]] = {}
        # one query per language: the flattened JSON bindings drop the language tag
        for lang in langs:
            for i in range(0, len(uris), 80):
                values = " ".join(f"<{u}>" for u in uris[i : i + 80])
                rows = self.select(
                    f"""SELECT ?u ?l WHERE {{ VALUES ?u {{ {values} }} ?u rdfs:label ?l .
                      FILTER(LANG(?l) = "{lang}") }}"""
                )
                for r in rows:
                    out.setdefault(r["u"], {})[lang] = r["l"]
        return out


def pairs(items: list[str]) -> list[tuple[str, str]]:
    return list(combinations(sorted(set(items)), 2))
