"""Explore a Wikidata entity through Impresso.

Left: the entity's Wikidata relationships; clicking one runs a semantic (method 4) Impresso search.
Right: the results. Bottom: DBpedia paths from the entity to the entities linked in the results;
a selected subgraph can be searched in turn.

Run: streamlit run app.py
"""

import truststore

truststore.inject_into_ssl()  # use the OS certificate store, as browsers do

from dotenv import load_dotenv

load_dotenv()  # before the imports below, which read their settings from the environment

import html
import json

import httpx
import streamlit as st

import dbpedia_paths
import graph_ui
import impresso_query as iq
import wikidata

st.set_page_config(page_title="Wikidata × Impresso", layout="wide")
ss = st.session_state

EMPTY_SELECTION = {"nodes": [], "edges": []}
DEFAULTS = {
    "seed_qid": None,      # current seed entity
    "wd_graph": None,      # its Wikidata graph (left zone)
    "wd_widget": 0,        # bumped to give the left graph a fresh component
    "selected_edge": None,  # id of the clicked Wikidata edge
    "pending": None,       # search to run on this rerun: (kind, *args)
    "last_search": None,   # the last search run, for Retry
    "run": None,           # current Impresso results (right zone)
    "run_error": None,
    "graph_run": None,     # last results with hits: the DBpedia graph is built from them
    "sentences": {},       # hit id -> evidence sentences from its full text
    "db_graph": None,      # enriched DBpedia graph (bottom zone)
    "db_source": None,     # (seed, linked QIDs) the DBpedia graph was built from
    "db_error": None,
    "db_status": {},
    "db_widget": 0,        # bumped to give the bottom graph a fresh component (clears its selection)
    "selection": EMPTY_SELECTION,
}
for k, v in DEFAULTS.items():
    ss.setdefault(k, v)

ss.setdefault("impresso_api_url", iq.API_URL)
with st.sidebar:
    st.header("Impresso")
    st.text_input("Impresso token", type="password", key="impresso_token",
                  help="From https://dev.impresso-project.ch/datalab/token. Kept in this browser session only; "
                       "when empty, IMPRESSO_TOKEN from .env or secrets.toml is used.")
    if not ss.impresso_token.strip() and not iq.default_token():
        st.warning("Enter your Impresso token to run searches.")
    st.text_input("Impresso API URL", key="impresso_api_url")
    st.header("Settings")
    limit = st.slider("Results per search", 5, 30, iq.RESULTS_PER_QUERY)
    fulltext_n = st.slider("Number of verified full-texts", 0, 5, iq.FULLTEXT_TOP_N,
                           help="Semantic hits have no highlighted fragments; reading the full text takes ~20 s per hit.")
    max_linked = st.slider("Linked entities sent to DBpedia path search", 3, 20, 10)
    max_hops = st.slider("Max hops between the seed and a linked entity", 1, dbpedia_paths.MAX_HOPS_LIMIT,
                         dbpedia_paths.DEFAULT_MAX_HOPS,
                         help="Shortest paths are searched up to this length (3 suggested). Beyond 3 hops the public "
                              "DBpedia endpoint often hits the time limit and returns only partial results.")
    st.caption(f"Path searches run {dbpedia_paths.PARALLEL_QUERIES} at a time, "
               f"{dbpedia_paths.PATH_TIMEOUT_S} s per pair.")


def load_seed():
    ss.seed_qid = ss.qid_input.strip().upper() or None
    for k in ("wd_graph", "selected_edge", "pending", "last_search", "run", "run_error", "graph_run", "db_graph",
              "db_source", "db_error"):
        ss[k] = None
    ss.sentences, ss.db_status, ss.selection = {}, {}, EMPTY_SELECTION
    ss.wd_widget += 1
    ss.db_widget += 1


def qid_input():
    st.text_input("Wikidata QID", key="qid_input", on_change=load_seed, placeholder="e.g. Q90",
                  help="Press Enter to load the entity. This resets the results and the DBpedia graph.")


def node_ref(qid, label, labels):
    return {"qid": qid, "label": label, "labels": labels}


def statement_of(graph, edge_id):
    s = next(s for s in graph["statements"] if graph_ui.edge_id(s) == edge_id)
    return iq.Statement(subject=node_ref(graph["qid"], graph["label"], graph["labels"]),
                        object=node_ref(s["object_qid"], s["object_labels"][0], s["object_labels"]),
                        property_label=s["property_label"], pid=s["pid"])


# --------------------------------------------------------------------------- left: Wikidata
def left_zone():
    st.subheader("Wikidata relationships")
    if not ss.seed_qid:
        qid_input()
        st.caption("Enter a Wikidata QID, e.g. Q90 (Paris) or Q517 (Napoleon), and press Enter.")
        return
    try:
        with st.spinner(f"Loading {ss.seed_qid} from Wikidata…"):
            ss.wd_graph = wikidata.seed_graph(ss.seed_qid)
    except wikidata.WikidataError as exc:
        ss.wd_graph = None
        st.error(str(exc))
    except httpx.HTTPError as exc:
        ss.wd_graph = None
        st.error(f"Wikidata request failed: {exc}")
    graph = ss.wd_graph
    if graph and not graph["statements"]:
        st.info(f"{graph['label']} ({graph['qid']}) has no statement whose value is a Wikidata item.")
    elif graph:
        view = st.segmented_control("View", ["Graph", "List"], default="Graph", key="wd_view",
                                    label_visibility="collapsed") or "Graph"
        if view == "Graph":
            selection = graph_ui.wikidata_graph(graph, f"wd-{ss.wd_widget}", ss.selected_edge) or EMPTY_SELECTION
            edge = next(iter(selection["edges"]), None)
            how = "click an edge to search it in Impresso · zoom with + / − or the mouse wheel, drag to pan or move nodes"
        else:
            event = st.dataframe(graph_ui.wikidata_rows(graph, ss.selected_edge), key=f"wd-list-{ss.wd_widget}",
                                 on_select="rerun", selection_mode="single-row", hide_index=True, height=560,
                                 use_container_width=True)
            rows = event.selection.rows
            edge = graph_ui.edge_id(graph["statements"][rows[0]]) if rows else None
            how = "select a row to search it in Impresso"
        if edge and edge != ss.selected_edge:
            ss.selected_edge = edge
            ss.pending = ("statement", statement_of(graph, edge))
        st.caption(f"**{html.escape(graph['label'])}** ({graph['qid']}) · {len(graph['statements'])} "
                   f"relationships (max {wikidata.MAX_EDGES}) · {how}")
    qid_input()


# --------------------------------------------------------------------------- right: Impresso results
def execute(kind, *args):
    if kind == "statement":
        return iq.run_query(iq.statement_query(args[0]), limit)
    if kind == "combined":
        statements, nodes, op = args
        return iq.run_query(iq.subgraph_query(statements, nodes, op, ss.seed_qid), limit)
    statements, op = args
    return iq.run_per_statement(statements, op, limit)


def read_fulltext(hit_id, query):
    try:
        ss.sentences[hit_id] = iq.best_sentences(iq.get_fulltext(hit_id), query)
    except Exception as exc:  # the full text is optional evidence: keep the snippet
        ss.sentences[hit_id] = []
        st.toast(f"Full text of {hit_id} unavailable: {exc}")


def run_pending():
    ss.last_search = ss.pending
    kind, *args = ss.pending
    try:
        with st.spinner("Running the semantic search on Impresso…"):
            ss.run, ss.run_error, ss.sentences = execute(kind, *args), None, {}
    except iq.ImpressoConfigError as exc:
        ss.run_error = str(exc)
    except json.JSONDecodeError:
        ss.run_error = (f"The Impresso API URL ({ss.impresso_api_url.strip() or iq.API_URL}) answered with a web page "
                        "instead of JSON. Use the public API URL, e.g. https://dev.impresso-project.ch/public-api/v1, "
                        "in the sidebar.")
    except Exception as exc:
        ss.run_error = f"Impresso request failed: {exc}"
    ss.pending = None
    if ss.run_error:
        return
    # A search that failed or found nothing keeps the DBpedia graph and its selection, to change them and search again
    if ss.run["hits"]:
        ss.graph_run = ss.run
    to_read = [hit["id"] for hit in ss.run["hits"][:fulltext_n] if not hit["fragments"]]
    if to_read:
        with st.spinner(f"Reading the full text of the top {len(to_read)} hit(s)…"):
            ss.sentences.update(iq.evidence_sentences(to_read, ss.run["query"]))


def show_results(run):
    q = run["query"]
    st.markdown(f"**{html.escape(q.title)}**")
    st.markdown("Embedded: " + " ".join(f"<i>{html.escape(s)}</i>" for s in q.sentences), unsafe_allow_html=True)
    if run["filter"]:
        st.caption(f"Articles mentioning {f' {q.entity_op} '.join(run['filter'])} (Impresso entity linking), "
                   "ranked by semantic similarity.")
    else:
        st.warning("No entity of this query is linked in Impresso: the semantic search ran over the whole corpus, "
                   "without entity filter.")
    if run["unlinked"]:
        st.caption("Not linked in Impresso, left out of the filter: " + ", ".join(run["unlinked"]))
    if run.get("skipped"):
        st.caption(f"{run['skipped']} relations beyond the first {iq.MAX_EDGE_QUERIES} were not searched.")
    count, export = st.columns([3, 2], vertical_alignment="center")
    count.markdown(f"**{run['total']:,} results** · showing {len(run['hits'])}")
    if not run["hits"]:
        st.info("No results for this query.")
        return
    export.download_button("Export to Excel", iq.results_to_excel(run, ss.sentences),
                           file_name=f"impresso_results_{ss.seed_qid or 'query'}.xlsx", icon=":material/download:",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           help="One row per result (date, newspaper, title, evidence, link, linked entities), "
                                "with an empty manual_label column for annotation; the query is on a second sheet.")
    with st.container(height=640):
        for rank, hit in enumerate(run["hits"], 1):
            sentences = ss.sentences.get(hit["id"], [])
            st.markdown(f"**{rank}.** " + iq.hit_html(hit, sentences, q), unsafe_allow_html=True)
            if not hit["fragments"] and hit["id"] not in ss.sentences:
                st.button("Best sentences from the full text", key=f"ft-{hit['id']}",
                          on_click=read_fulltext, args=(hit["id"], q))


def right_zone():
    st.subheader("Impresso results")
    if ss.pending:
        run_pending()
    if ss.run_error:
        st.error(ss.run_error)
        if ss.last_search and st.button("Retry", key="retry_search", help="Run the same search again, e.g. after entering a token."):
            ss.pending, ss.run_error = ss.last_search, None
            st.rerun()
    elif ss.run:
        show_results(ss.run)
    else:
        st.info("Click a relationship in the Wikidata graph to search it in Impresso.")


# --------------------------------------------------------------------------- bottom: DBpedia
def clear_selection():
    ss.selection = EMPTY_SELECTION
    ss.db_widget += 1


def build_dbpedia(seed, linked, source):
    # A rerun (e.g. a click elsewhere) interrupts the build; `db_source` is only set once it is complete, so the
    # next run resumes it, quickly since the path searches already done are cached
    bar = st.progress(0.0, text="Mapping entities to DBpedia…")

    def progress(done, n, label):
        text = (f"Path searches {done}/{n} (≤ {max_hops} hops)" + (f", last: {seed['label']} → {label}" if label else "")
                if done < n else "Labelling the graph…")
        bar.progress(done / n if n else 1.0, text=text)

    try:
        ss.db_graph = dbpedia_paths.enriched_graph(seed, linked, max_hops, progress)
        ss.db_status, ss.db_error = ss.db_graph["status"], None
    except dbpedia_paths.DBpediaError as exc:
        ss.db_graph, ss.db_error = None, str(exc)
    except httpx.HTTPError as exc:
        ss.db_graph, ss.db_error = None, f"DBpedia request failed: {exc}"
    ss.db_source = source
    ss.selection = EMPTY_SELECTION
    ss.db_widget += 1
    bar.empty()


def search_selection(nodes, edges, mode, op):
    by_uri = {n["uri"]: n for n in ss.db_graph["nodes"]}
    statements = [iq.Statement(subject=node_ref(by_uri[e["subject"]]["qid"], by_uri[e["subject"]]["label"],
                                                by_uri[e["subject"]]["labels"]),
                               object=node_ref(by_uri[e["object"]]["qid"], by_uri[e["object"]]["label"],
                                               by_uri[e["object"]]["labels"]),
                               property_label=e["label"]) for e in edges]
    refs = [node_ref(n["qid"], n["label"], n["labels"]) for n in nodes]
    ss.pending = ("combined", statements, refs, op) if mode == "combined" else ("per_edge", statements, op)
    # The results no longer come from the clicked Wikidata edge. Fresh widgets are needed, not just a cleared
    # selected_edge: the old ones would report that edge again and left_zone would replace this search with it.
    ss.selected_edge = None
    ss.wd_widget += 1


def enriched_graph():
    graph, run = ss.wd_graph, ss.graph_run
    if not graph or not run:
        st.info("Appears once a search has returned results.")
        return
    seed = node_ref(graph["qid"], graph["label"], graph["labels"])
    try:
        linked = iq.linked_entities(run["hits"], {graph["qid"]}, max_linked)
    except Exception as exc:
        st.error(f"Could not resolve the linked entities to Wikidata: {exc}")
        return
    if not linked:
        st.info("No entity with a Wikidata QID is linked in these results.")
        return
    source = (graph["qid"], tuple(e["qid"] for e in linked), max_hops)
    if ss.db_source != source:
        build_dbpedia(seed, linked, source)
    if ss.db_error:
        st.error(ss.db_error)
        if st.button("Retry", key="retry_dbpedia"):
            ss.db_source = None
            st.rerun(scope="fragment")
        return

    db = ss.db_graph
    st.markdown(graph_ui.legend(max_hops), unsafe_allow_html=True)
    ss.selection = graph_ui.dbpedia_graph(db, key=f"db-{ss.db_widget}",
                                          export_name=f"dbpedia_graph_{graph['qid']}") or EMPTY_SELECTION
    nodes, edges = graph_ui.selected_subgraph(db, ss.selection)
    st.caption(f"Selected: {len(nodes)} entities, {len(edges)} relationships · click to toggle, "
               "Shift/Ctrl + drag to box-select")
    c1, c2, c3, c4 = st.columns([3, 2, 2, 2])
    mode = c1.radio("Query", ["combined", "per relationship"], horizontal=True, key="sub_mode",
                    format_func={"combined": "One combined search",
                                 "per relationship": "One search per relationship"}.get,
                    help="Combined: all selected relationships are embedded together, and the articles must "
                         "mention the selected entities linked in Impresso. Per relationship: one method-4 search "
                         "per relationship, results merged.")
    op = c2.radio("Combine with", ["OR", "AND"], horizontal=True, key="sub_op",
                  help="Combined: entity filter. Per relationship: OR keeps every hit, AND only the hits found "
                       "for every relationship.")
    disabled = not nodes or (mode == "per relationship" and not edges)
    if c3.button("Search with selection", type="primary", disabled=disabled):
        search_selection(nodes, edges, mode, op)
        st.rerun()  # the whole app: the right zone runs the search, then this graph is rebuilt
    c4.button("Clear selection", on_click=clear_selection, disabled=not nodes)
    with st.expander("Path search per linked entity"):
        labels = {e["qid"]: e["label"] for e in linked}
        for qid, status in ss.db_status.items():
            st.markdown(f"- {html.escape(labels.get(qid, qid))} ({qid}): {status}")


def query_text():
    # Taken from the search itself, not from ss.run: it must also show when the search failed or found nothing
    kind, *args = ss.last_search or (None,)
    if kind == "combined":
        _, nodes, op = args
        groups = [[node] for node in nodes]
    elif kind == "per_edge":
        statements, op = args
        groups = [[statement.subject, statement.object] for statement in statements[:iq.MAX_EDGE_QUERIES]]
    else:
        return
    st.markdown("**Query text**")
    st.code(iq.search_bar_text(groups, op), language=None, wrap_lines=True)
    st.caption("Copy it with the icon at the top right of the box and paste it into the Impresso search bar. "
               "It names the entities only: the relationships and the semantic ranking of this app are not part of it.")


@st.fragment
def bottom_zone():
    st.subheader("Enriched graph: DBpedia paths to the entities linked in the results")
    enriched_graph()
    query_text()


left, right = st.columns([3, 2], gap="medium")
with left:
    left_zone()
with right:
    right_zone()
st.divider()
bottom_zone()
