"""Impresso × Wikidata/DBpedia knowledge-graph explorer (Streamlit wizard).

Run:  streamlit run app.py
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from impresso_kg.cache import DiskCache
from impresso_kg.collection_builder import build_collection, lookup_candidates, spec_to_params
from impresso_kg.config import DEV_DATALAB_URL, get_settings
from impresso_kg.dbpedia import DBpedia, short
from impresso_kg.evidence import STRATEGIES, EvidenceConfig, hits_to_records
from impresso_kg.graph import build_graph, export_graphml, export_json, to_pyvis_html
from impresso_kg.impresso_api import ImpressoAPI, SearchParams, connect
from impresso_kg.kg_entities import collect_entities, fetch_articles
from impresso_kg.pipeline import KGResult, build_names, find_paths, run_evidence
from impresso_kg.query_parser import QueryParser, QuerySpec

st.set_page_config(page_title="Impresso KG", page_icon="🗞️", layout="wide")

settings = get_settings()
cache = DiskCache(Path(settings.cache_dir) / "cache.sqlite")
ss = st.session_state

STEPS = ["1 · Question", "2 · Collection", "3 · Newspapers & entities", "4 · DBpedia paths", "5 · Evidence"]
ss.setdefault("step", 0)


def go(step: int) -> None:
    ss.step = step
    st.rerun()


def csv_list(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


# ============================================================================ sidebar
with st.sidebar:
    st.header("Connection")
    st.caption(f"Impresso Datalab (dev): {DEV_DATALAB_URL}")
    token = st.text_input(
        "Impresso API token",
        value=settings.impresso_token or "",
        type="password",
        help="Generate it at https://dev.impresso-project.ch/datalab/token",
    )
    settings.impresso_api_url = st.text_input("Public API URL", settings.impresso_api_url)
    anth_key = st.text_input("Anthropic API key", value=settings.anthropic_api_key or "", type="password")
    settings.claude_model = st.text_input("Claude model", settings.claude_model)
    settings.min_ocr_quality = st.slider("Minimum OCR quality", 0.5, 1.0, settings.min_ocr_quality, 0.01)
    if st.button("Connect", type="primary", width="stretch"):
        try:
            ss.api = ImpressoAPI(connect(settings, token))
            settings.anthropic_api_key = anth_key or settings.anthropic_api_key
            ss.parser = QueryParser(settings, cache=cache) if settings.anthropic_api_key else None
            st.success("Connected to Impresso")
            if ss.parser is None:
                st.warning("No Anthropic key: you can still fill the search settings by hand.")
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))
    st.divider()
    choice = st.radio("Step", range(len(STEPS)), format_func=lambda i: STEPS[i], index=ss.step)
    if choice != ss.step:
        ss.step = choice
        st.rerun()

st.title("Impresso knowledge graph")
st.caption("Collection → newspapers → Wikidata entities → DBpedia relation paths → textual evidence")

api: ImpressoAPI | None = ss.get("api")
if api is None:
    st.info("Enter your Impresso token in the sidebar and press **Connect**.")
    st.stop()

# ============================================================================ step 1
if ss.step == 0:
    st.subheader("What do you want to study?")
    centering = st.radio(
        "The search is …",
        ["event", "entity", "time"],
        format_func={"event": "Event-centered", "entity": "Entity-centered", "time": "Time-centered"}.get,
        horizontal=True,
        key="centering",
    )
    examples = {
        "event": "How did the Swiss press report the 1918 general strike?",
        "entity": "How was Henri Dunant portrayed in Geneva newspapers?",
        "time": "What did Luxembourg newspapers write about emigration in the 1880s?",
    }
    question = st.text_area("Your question", key="question", placeholder=examples[centering], height=90)

    if st.button("Analyse question", disabled=not question or ss.get("parser") is None):
        with st.spinner("Claude is reading your question…"):
            ss.draft = ss.parser.draft_spec(centering, question)
            ss.answers = {}

    if ss.get("parser") is None:
        st.caption("Without an Anthropic key, go straight to step 2 and type the settings yourself.")
        if st.button("Fill settings by hand →"):
            ss.spec = QuerySpec(title="My collection")
            go(1)

    draft = ss.get("draft")
    if draft:
        st.markdown("#### A few questions to narrow it down")
        answers = {}
        for q in draft.questions:
            other_key = f"other_{q.id}"
            if q.options and q.multi:
                sel = st.multiselect(q.question, q.options, key=f"q_{q.id}")
                other = st.text_input("Other", key=other_key, label_visibility="collapsed", placeholder="Other…")
                answers[q.id] = {"question": q.question, "answer": sel + ([other] if other else [])}
            elif q.options:
                sel = st.radio(q.question, q.options + ["Other"], key=f"q_{q.id}", horizontal=True)
                other = st.text_input("Other", key=other_key, label_visibility="collapsed", placeholder="Other…")
                answers[q.id] = {"question": q.question, "answer": other if sel == "Other" else sel}
            else:
                answers[q.id] = {"question": q.question, "answer": st.text_input(q.question, key=f"q_{q.id}")}
        with st.expander("First draft of the search settings"):
            st.json(draft.spec.model_dump())
        if st.button("Refine and continue →", type="primary"):
            with st.spinner("Refining the search settings…"):
                ss.spec = ss.parser.refine_spec(ss.centering, ss.question, draft.spec, answers)
            go(1)

# ============================================================================ step 2
elif ss.step == 1:
    spec: QuerySpec | None = ss.get("spec")
    if spec is None:
        st.warning("Start with step 1.")
        st.stop()
    st.subheader("Search settings")
    if spec.rationale:
        st.caption(spec.rationale)
    c1, c2 = st.columns(2)
    with c1:
        spec.title = st.text_input("Collection title", spec.title)
        spec.keywords_all = csv_list(st.text_input("All of these terms (AND)", ", ".join(spec.keywords_all)))
        spec.keywords_any = csv_list(st.text_area("Any of these terms (OR)", ", ".join(spec.keywords_any)))
        spec.title_keywords = csv_list(st.text_input("Terms in the title", ", ".join(spec.title_keywords)))
    with c2:
        spec.date_from = st.text_input("From (YYYY-MM-DD)", spec.date_from or "") or None
        spec.date_to = st.text_input("To (YYYY-MM-DD)", spec.date_to or "") or None
        spec.languages = csv_list(st.text_input("Languages", ", ".join(spec.languages)))
        spec.countries = csv_list(st.text_input("Countries", ", ".join(spec.countries)))
        spec.entity_names = csv_list(st.text_input("Entities to look up", ", ".join(spec.entity_names)))
        spec.topic_terms = csv_list(st.text_input("Topic words", ", ".join(spec.topic_terms)))
    use_kw = st.checkbox("Use keywords", value=True, help="Untick to rely only on entities, topics and dates.")

    if st.button("Look up entities and topics in Impresso"):
        with st.spinner("Searching Impresso entities and topics…"):
            ss.candidates = lookup_candidates(api, spec)

    entity_ids: list[str] = []
    topic_ids: list[str] = []
    cand = ss.get("candidates")
    if cand:
        st.markdown("##### Entities (required in every article)")
        for name, options in cand.entities.items():
            labels = {"": "— don't filter —"} | {
                o["id"]: f"{o.get('label')} · {o.get('type')} · {o.get('wikidataId') or 'no QID'} · "
                f"{o.get('totalContentItems') or '?'} articles"
                for o in options
            }
            pick = st.selectbox(name, list(labels), format_func=labels.get, key=f"ent_{name}")
            if pick:
                entity_ids.append(pick)
        if cand.topics:
            st.markdown("##### Topics (any of them)")
            tlabels = {t["id"]: f"[{t['language']}] {t['words']}" for t in cand.topics}
            topic_ids = st.multiselect("Topics", list(tlabels), format_func=tlabels.get)

    params = spec_to_params(spec, entity_ids, topic_ids, use_keywords=use_kw)
    ss.query_params = params
    c1, c2, c3 = st.columns([1, 1, 2])
    if c1.button("Count matching articles"):
        with st.spinner("Counting…"):
            ss.count = api.count(params)
    if "count" in ss:
        c2.metric("Matching articles", f"{ss.count:,}")
    max_items = c3.number_input("Max articles in the collection", 50, 20000, 2000, 50)

    if st.button("Create the collection →", type="primary"):
        bar = st.progress(0.0, "Collecting article ids…")
        col, items = build_collection(
            api, spec, params, max_items=int(max_items), progress=lambda i, n: bar.progress(i / max(n, 1))
        )
        ss.collection = col
        st.success(f"Collection **{col.get('title')}** created with {len(items)} articles (id `{col['id']}`).")
        st.caption("Impresso fills collections asynchronously: it can take a few minutes before all items show.")

    with st.expander("…or use one of your existing collections"):
        if st.button("List my collections"):
            ss.my_collections = api.list_collections()
        cols = ss.get("my_collections") or []
        if cols:
            pick = st.selectbox(
                "Collection", cols, format_func=lambda c: f"{c.get('title')} ({c.get('totalItems', '?')} items)"
            )
            if st.button("Use this collection"):
                ss.collection = pick
    if ss.get("collection") and st.button("Next: newspapers →"):
        go(2)

# ============================================================================ step 3
elif ss.step == 2:
    col = ss.get("collection")
    if not col:
        st.warning("Create or select a collection in step 2.")
        st.stop()
    st.subheader(f"Collection: {col.get('title')}")
    source = st.radio(
        "Read articles from",
        ["collection", "query"],
        format_func={
            "collection": "the saved collection",
            "query": "the step-2 query (use while the collection is still filling)",
        }.get,
        horizontal=True,
        disabled=ss.get("query_params") is None,
    )
    base = SearchParams(collection_id=col["id"]) if source == "collection" else ss.query_params
    ss.base_params = base

    if st.button("List newspapers in this collection"):
        with st.spinner("Reading newspaper facet…"):
            ss.newspapers = api.facet("newspaper", base, limit=200)
    papers = ss.get("newspapers") or []
    plabels = {p["id"]: f"{p['label']} ({p['count']})" for p in papers}
    ss.newspaper_ids = st.multiselect(
        "Newspaper(s) for the knowledge graph — leave empty to use all", list(plabels), format_func=plabels.get
    )
    max_articles = st.number_input("Max articles to read", 50, 20000, 2000, 50)

    if st.button("Read articles and extract entities", type="primary"):
        bar = st.progress(0.0, "Reading articles…")
        arts = fetch_articles(
            api, base, ss.newspaper_ids, settings.min_ocr_quality, int(max_articles),
            progress=lambda i, n: bar.progress(i / max(n, 1)),
        )
        ss.articles = arts
        with st.spinner("Resolving Wikidata ids of the linked entities…"):
            ss.entities = collect_entities(api, arts.items)
    arts = ss.get("articles")
    if arts:
        c1, c2, c3 = st.columns(3)
        c1.metric("Articles read", arts.total_fetched)
        c2.metric(f"OCR > {settings.min_ocr_quality}", len(arts.items))
        c3.metric("Dropped (low OCR)", arts.dropped_low_ocr)
    ents = ss.get("entities")
    if ents:
        df = pd.DataFrame(
            [
                {"use": i < 25, "label": e.label, "type": e.type, "wikidata": e.wikidata_id,
                 "articles": e.n_articles, "mentions": e.mentions, "impresso_id": e.impresso_id}
                for i, e in enumerate(ents)
            ]
        )
        st.markdown(f"**{len(ents)} entities with a Wikidata id.** Pick the ones to connect "
                    "(pairs grow quadratically: 20–40 is a good start).")
        edited = st.data_editor(df, hide_index=True, width="stretch", disabled=list(df.columns[1:]))
        ss.selected_entities = [e for e, use in zip(ents, edited["use"]) if use]
        if st.button(f"Next: DBpedia paths for {len(ss.selected_entities)} entities →", type="primary"):
            go(3)

# ============================================================================ step 4
elif ss.step == 3:
    ents = ss.get("selected_entities")
    if not ents:
        st.warning("Select entities in step 3.")
        st.stop()
    st.subheader("Relationship paths in DBpedia")
    c1, c2, c3 = st.columns(3)
    two_hop = c1.checkbox("Include 2-hop paths", True)
    max_pp = c2.number_input("Max 2-hop paths per pair", 1, 50, 5)
    hub = c3.number_input("Skip middle nodes with more incoming links than", 100, 100000, 2000, 100)
    if st.button("Find paths", type="primary"):
        db = DBpedia(settings.dbpedia_endpoint, cache=cache)
        bar = st.progress(0.0, "Mapping Wikidata → DBpedia…")
        qid_to_uri, paths = find_paths(
            db, ents, two_hop, int(max_pp), int(hub), progress=lambda s, i, n: bar.progress(i / max(n, 1), s)
        )
        bar.progress(1.0, "Collecting labels…")
        names, prop_labels = build_names(api, db, ents, qid_to_uri, paths)
        ss.kg = KGResult(ents, qid_to_uri, names, paths, prop_labels)
        unmapped = [e.label for e in ents if e.wikidata_id not in qid_to_uri]
        if unmapped:
            st.caption(f"Not in DBpedia: {', '.join(unmapped[:20])}{'…' if len(unmapped) > 20 else ''}")
    kg: KGResult | None = ss.get("kg")
    if kg:
        name = lambda u: kg.names[u].by_lang.get("en", short(u)) if u in kg.names else short(u)  # noqa: E731
        rows = []
        for i, p in enumerate(kg.paths):
            rows.append(
                {
                    "use": p.length == 1 or i < 150,
                    "hops": p.length,
                    "from": name(p.source),
                    "path": "  ·  ".join(f"{name(e.subject)} —{e.prop}→ {name(e.object)}" for e in p.edges),
                    "to": name(p.target),
                }
            )
        st.markdown(f"**{sum(p.length == 1 for p in kg.paths)} direct relations, "
                    f"{sum(p.length == 2 for p in kg.paths)} 2-hop paths.**")
        if rows:
            edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
                                    disabled=["hops", "from", "path", "to"])
            ss.selected_paths = [p for p, use in zip(kg.paths, edited["use"]) if use]
            n_edges = len({e for p in ss.selected_paths for e in p.edges})
            if st.button(f"Next: search evidence for {n_edges} relations →", type="primary"):
                go(4)

# ============================================================================ step 5
elif ss.step == 4:
    kg = ss.get("kg")
    paths = ss.get("selected_paths")
    if not kg or not paths:
        st.warning("Find and select paths in step 4.")
        st.stop()
    st.subheader("Textual evidence in Impresso (semantic search)")
    c1, c2, c3 = st.columns(3)
    strategies = c1.multiselect("Search scopes to compare", list(STRATEGIES), list(STRATEGIES))
    langs = c2.multiselect("Statement languages", ["fr", "de", "en", "lb"], ["fr", "de"])
    top_k = c3.number_input("Results per search", 3, 50, 10)
    base = ss.get("base_params") or SearchParams(collection_id=ss.collection["id"])
    scope = SearchParams(**{**base.__dict__, "newspaper_ids": ss.get("newspaper_ids") or base.newspaper_ids})

    if st.button("Search evidence", type="primary"):
        cfg = EvidenceConfig(top_k=int(top_k), langs=tuple(langs), strategies=tuple(strategies),
                             min_ocr=settings.min_ocr_quality)
        bar = st.progress(0.0, "Searching…")
        run_evidence(api, kg, scope, cfg, selected_paths=paths, cache=cache,
                     progress=lambda i, n: bar.progress(i / max(n, 1), f"relation {i}/{n}"))

    if kg.comparison:
        st.markdown("#### Which search works best?")
        st.dataframe(pd.DataFrame(kg.comparison), hide_index=True, width="stretch")
        st.caption("coverage = share of relations with ≥1 passage naming both entities · "
                   "precision@k = share of returned articles that contain such a passage")

        sub_paths = KGResult(kg.entities, kg.qid_to_uri, kg.names, paths, kg.prop_labels, kg.hits, kg.comparison)
        g = build_graph(sub_paths)
        st.markdown("#### Knowledge graph")
        st.caption("green = relation found in the newspapers · dots = collection entities · diamonds = DBpedia middle nodes")
        graph_html = to_pyvis_html(g)  # newspaper text inside is HTML-escaped in graph.py
        if hasattr(st, "iframe"):
            st.iframe(graph_html, height=680)
        else:  # older Streamlit
            components.html(graph_html, height=680, scrolling=False)

        st.markdown("#### Evidence passages")
        recs = pd.DataFrame(hits_to_records(kg.hits))
        if not recs.empty:
            only = st.checkbox("Only passages naming both entities", True)
            view = recs[recs.is_evidence] if only else recs
            view = view.sort_values(["score", "rank"], ascending=[False, True])
            st.dataframe(
                view[["strategy", "statement", "sentence", "newspaper", "date", "ocr", "rank", "score", "url"]],
                hide_index=True, width="stretch",
                column_config={"url": st.column_config.LinkColumn("article")},
            )
        c1, c2, c3 = st.columns(3)
        c1.download_button("Graph + evidence (JSON)", export_json(sub_paths, g), "impresso_kg.json")
        c2.download_button("Graph (GraphML)", export_graphml(g), "impresso_kg.graphml")
        c3.download_button("Evidence (CSV)", recs.to_csv(index=False), "evidence.csv")
