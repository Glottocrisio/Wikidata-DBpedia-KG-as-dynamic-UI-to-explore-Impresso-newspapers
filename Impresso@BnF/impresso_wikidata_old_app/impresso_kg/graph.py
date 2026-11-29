"""Knowledge-graph assembly, interactive HTML view and exports."""

from __future__ import annotations

import html
import json
from collections import defaultdict

import networkx as nx

from .dbpedia import short
from .evidence import EvidenceHit, edge_key
from .pipeline import KGResult

COLORS = {"person": "#c2410c", "location": "#0f766e", "organisation": "#4338ca", None: "#6b7280"}


def build_graph(result: KGResult) -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    in_collection = {result.qid_to_uri.get(e.wikidata_id): e for e in result.entities}
    evidence: dict[str, list[EvidenceHit]] = defaultdict(list)
    for h in result.hits:
        if h.is_evidence:
            evidence[h.edge].append(h)

    for uri, names in result.names.items():
        ent = in_collection.get(uri)
        g.add_node(
            uri,
            label=names.by_lang.get("en") or short(uri),
            type=names.type or "",
            in_collection=ent is not None,
            n_articles=ent.n_articles if ent else 0,
            wikidata=ent.wikidata_id if ent else "",
            impresso_id=names.impresso_id or "",
        )
    for p in result.paths:
        for e in p.edges:
            k = edge_key(e)
            if g.has_edge(e.subject, e.object, key=k):
                continue
            ev = evidence.get(k, [])
            g.add_edge(
                e.subject,
                e.object,
                key=k,
                prop=e.prop,
                hop="direct" if p.length == 1 else "2-hop",
                evidence=len(ev),
                best_sentence=max(ev, key=lambda h: h.score).sentence if ev else "",
            )
    return g


def to_pyvis_html(g: nx.MultiDiGraph, height: str = "650px") -> str:
    from pyvis.network import Network

    net = Network(height=height, width="100%", directed=True, notebook=False, cdn_resources="remote")
    net.barnes_hut(gravity=-6000, spring_length=160)
    for n, d in g.nodes(data=True):
        size = 10 + min(d.get("n_articles", 0), 40) if d.get("in_collection") else 7
        net.add_node(
            n,
            label=d["label"],
            title=html.escape(f"{d['label']}\n{d.get('wikidata') or ''}\narticles: {d.get('n_articles', 0)}"),
            color=COLORS.get(d.get("type") or None, COLORS[None]),
            size=size,
            shape="dot" if d.get("in_collection") else "diamond",
        )
    for u, v, d in g.edges(data=True):
        has_ev = d["evidence"] > 0
        net.add_edge(
            u,
            v,
            label=d["prop"],
            title=html.escape(d["best_sentence"][:300]) or "no textual evidence found",
            color="#16a34a" if has_ev else "#9ca3af",
            width=3 if has_ev else 1,
            dashes=d["hop"] == "2-hop" and not has_ev,
        )
    return net.generate_html()


def export_json(result: KGResult, g: nx.MultiDiGraph) -> str:
    from .evidence import hits_to_records

    return json.dumps(
        {
            "nodes": [{"id": n, **d} for n, d in g.nodes(data=True)],
            "edges": [{"source": u, "target": v, "key": k, **d} for u, v, k, d in g.edges(keys=True, data=True)],
            "paths": [
                {"source": p.source, "target": p.target, "edges": [edge_key(e) for e in p.edges]} for p in result.paths
            ],
            "evidence": hits_to_records(result.hits),
            "strategy_comparison": result.comparison,
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )


def export_graphml(g: nx.MultiDiGraph) -> str:
    import io

    buf = io.BytesIO()
    nx.write_graphml(g, buf)
    return buf.getvalue().decode()
