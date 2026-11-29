"""Cytoscape.js graphs for the Wikidata and DBpedia zones.

`graph_component/` is a small Streamlit component: it returns the ids of the selected nodes and
edges, so clicks reach Python, and has zoom and export buttons. The graph is only rebuilt when its
elements change, so zoom, pan and selection live in the browser between reruns; the app mirrors the
selection in st.session_state.
"""

import json
from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component("cytoscape_graph", path=str(Path(__file__).parent / "graph_component"))


def cytoscape(elements, stylesheet, layout, selection_type, key, height=560, selected=None, export_name=None,
              export_json=None):
    # `selected`: element ids to select from Python (None leaves the user's selection as it is)
    # `export_name`: file name, without extension, of the PNG and JSON exports (None hides their buttons)
    return _component(elements=elements, stylesheet=stylesheet, layout=layout, selectionType=selection_type,
                      height=height, selected=selected, exportName=export_name, exportJson=export_json, key=key,
                      default={"nodes": [], "edges": []})

SEED_COLOR, LINKED_COLOR, MIDDLE_COLOR, OBJECT_COLOR = "#1f3b73", "#2a9d8f", "#a8a8a8", "#5c7cba"
SELECTED_COLOR = "#e4572e"

_BASE_STYLE = [
    {"selector": "node", "style": {"label": "data(label)", "font-size": 9, "text-wrap": "wrap",
                                   "text-max-width": 90, "width": 18, "height": 18,
                                   "background-color": OBJECT_COLOR, "text-valign": "bottom"}},
    {"selector": "edge", "style": {"label": "data(label)", "font-size": 7, "color": "#555",
                                   "text-rotation": "autorotate", "curve-style": "bezier",
                                   "target-arrow-shape": "triangle", "width": 1.5,
                                   "line-color": "#c5c5c5", "target-arrow-color": "#c5c5c5"}},
    {"selector": "node.seed", "style": {"background-color": SEED_COLOR, "width": 34, "height": 34,
                                        "font-size": 12, "font-weight": "bold"}},
    {"selector": "edge:selected", "style": {"width": 4, "line-color": SELECTED_COLOR,
                                            "target-arrow-color": SELECTED_COLOR, "color": SELECTED_COLOR,
                                            "font-size": 10, "z-index": 10}},
    {"selector": "node:selected", "style": {"border-width": 3, "border-color": SELECTED_COLOR}},
]
DBPEDIA_STYLE = _BASE_STYLE + [
    {"selector": "node.linked", "style": {"background-color": LINKED_COLOR, "width": 24, "height": 24,
                                          "shape": "round-rectangle"}},
    {"selector": "node.intermediate", "style": {"background-color": MIDDLE_COLOR, "width": 12, "height": 12,
                                                "font-size": 8, "color": "#666"}},
    {"selector": "node.disconnected", "style": {"opacity": 0.4}},
]
def legend(max_hops):
    return (f"<span style='color:{SEED_COLOR}'>●</span> seed &nbsp; "
            f"<span style='color:{LINKED_COLOR}'>■</span> linked in the results &nbsp; "
            f"<span style='color:{MIDDLE_COLOR}'>●</span> intermediate (DBpedia) &nbsp; "
            f"faded: no path within {max_hops} hops")


def edge_id(statement):
    return f"{statement['pid']}|{statement['object_qid']}"


def wikidata_elements(graph):
    # Seed + one node per object; edge ids are "pid|object QID". Only edges can be selected.
    nodes = {graph["qid"]: {"data": {"id": graph["qid"], "label": graph["label"]}, "classes": "seed",
                            "selectable": False}}
    edges = []
    for s in graph["statements"]:
        nodes.setdefault(s["object_qid"], {"data": {"id": s["object_qid"], "label": s["object_label"]},
                                           "selectable": False})
        edges.append({"data": {"id": edge_id(s), "source": graph["qid"],
                               "target": s["object_qid"], "label": s["property_label"]}})
    return list(nodes.values()) + edges


def wikidata_graph(graph, key, selected_edge):
    return cytoscape(wikidata_elements(graph), _BASE_STYLE, key=key, selection_type="single",
                     layout={"name": "concentric", "minNodeSpacing": 40, "animate": False},
                     selected=[selected_edge] if selected_edge else [])


def wikidata_rows(graph, selected_edge):
    # The same relationships as a table (list view); "searched" marks the one behind the current results
    return [{"searched": "▶" if edge_id(s) == selected_edge else "", "relationship": s["property_label"],
             "object": s["object_label"], "property": s["pid"], "object QID": s["object_qid"]}
            for s in graph["statements"]]


def dbpedia_elements(graph):
    # Node ids are "n<i>" (DBpedia URIs are not valid Cytoscape selectors), edge ids "e<i>"
    ids = {n["uri"]: f"n{i}" for i, n in enumerate(graph["nodes"])}
    nodes = [{"data": {"id": ids[n["uri"]], "label": n["label"]},
              "classes": n["kind"] + ("" if n["connected"] else " disconnected")} for n in graph["nodes"]]
    edges = [{"data": {"id": f"e{i}", "source": ids[e["subject"]], "target": ids[e["object"]], "label": e["label"]}}
             for i, e in enumerate(graph["edges"])]
    return nodes + edges


def selected_subgraph(graph, selection):
    """(nodes, edges) of the DBpedia graph chosen by the user: the selected edges, the edges between
    selected nodes, and every endpoint of those edges."""
    nodes = {f"n{i}": n for i, n in enumerate(graph["nodes"])}
    edges = {f"e{i}": e for i, e in enumerate(graph["edges"])}
    chosen = {nodes[i]["uri"] for i in selection.get("nodes", []) if i in nodes}
    picked = [edges[i] for i in selection.get("edges", []) if i in edges]
    picked += [e for e in graph["edges"] if e["subject"] in chosen and e["object"] in chosen and e not in picked]
    chosen |= {u for e in picked for u in (e["subject"], e["object"])}
    return [n for n in graph["nodes"] if n["uri"] in chosen], picked


def dbpedia_graph(graph, key, export_name):
    return cytoscape(dbpedia_elements(graph), DBPEDIA_STYLE, key=key, selection_type="additive",
                     layout={"name": "fcose", "animate": False, "nodeRepulsion": 9000, "idealEdgeLength": 90},
                     export_name=export_name, export_json=json.dumps(graph, ensure_ascii=False, indent=2))
