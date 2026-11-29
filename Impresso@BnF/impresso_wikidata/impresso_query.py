"""Impresso semantic search (method 4 of the reference notebook) and inspection of its hits."""

import html
import io
import os
import re
from dataclasses import dataclass

import pandas as pd
import streamlit as st
from impresso import AND, OR
from impresso.client import ImpressoClient

from parallel import run_parallel
from wikidata import QID_RE, RELATIONS, chunks

API_URL = os.getenv("IMPRESSO_API_URL", "https://dev.impresso-project.ch/public-api/v1")
WEB_APP_URL = os.getenv("IMPRESSO_WEB_APP_URL", "https://dev.impresso-project.ch/app")
RESULTS_PER_QUERY = 10
FULLTEXT_TOP_N = 1         # hits whose full text is fetched to pick evidence sentences (~20 s each)
MAX_EDGE_QUERIES = 8       # per-edge subgraph mode: one embedding + one search per edge
PARALLEL_QUERIES = 4       # concurrent Impresso requests (per-edge searches, full texts)
GENERIC_TEMPLATE = "{s} — {p} — {o}."


class ImpressoConfigError(Exception):
    pass


def default_token():
    # Token from .streamlit/secrets.toml or the environment, used when none is typed in the sidebar
    try:
        token = st.secrets.get("IMPRESSO_TOKEN")
    except Exception:  # no secrets.toml
        token = None
    return token or os.getenv("IMPRESSO_TOKEN")


@st.cache_resource(show_spinner=False)
def _client(api_url, token):
    return ImpressoClient(api_url=api_url, api_bearer_token=token)


def get_client():
    # The token and API URL typed in the sidebar (kept in this browser session only), else the defaults
    token = st.session_state.get("impresso_token", "").strip() or default_token()
    if not token:
        raise ImpressoConfigError("No Impresso token: enter yours in the sidebar.")
    return _client(st.session_state.get("impresso_api_url", "").strip() or API_URL, token)


def _any(ids):
    return ids[0] if len(ids) == 1 else OR(ids)


@st.cache_data(show_spinner=False, persist="disk")
def _entities_by_wikidata(qids):
    return get_client().entities.find(wikidata_id=_any(list(qids)), limit=100).raw


def impresso_entities(qids):
    # Map QID -> Impresso entity record, for the QIDs that Impresso has linked at least once
    found = {}
    for chunk in chunks(sorted({q for q in qids if q}), 50):
        for e in _entities_by_wikidata(tuple(chunk))["data"]:
            qid = e.get("wikidataId")
            if qid and e.get("totalContentItems", 0) > found.get(qid, {}).get("totalContentItems", -1):
                found[qid] = e
    return found


@st.cache_data(show_spinner=False, persist="disk")
def _entities_by_id(entity_ids):
    return get_client().entities.find(entity_id=_any(list(entity_ids)), limit=len(entity_ids)).raw


def wikidata_ids(entity_ids):
    # Impresso entity id -> QID. Ids that already are QIDs need no request.
    out = {e: e for e in entity_ids if QID_RE.match(e)}
    for chunk in chunks(sorted(set(entity_ids) - set(out)), 50):
        for e in _entities_by_id(tuple(chunk))["data"]:
            if e.get("wikidataId"):
                out[e["id"]] = e["wikidataId"]
    return out


@st.cache_data(show_spinner=False, persist="disk")
def _embed(text):
    return get_client().tools.embed_text(text, target="text")


@st.cache_data(show_spinner=False, persist="disk")
def _semantic_search(entity_ids, entity_op, embedding_text, limit):
    # Hits ranked by semantic similarity to `embedding_text`, among the content items mentioning
    # all (AND) or any (OR) of `entity_ids`; no entity filter when `entity_ids` is empty
    kwargs = {"embedding": _embed(embedding_text), "limit": limit}
    if entity_ids:
        kwargs["entity_id"] = AND(list(entity_ids)) if entity_op == "AND" else OR(list(entity_ids))
    return get_client().search.find(**kwargs).raw


@st.cache_data(show_spinner=False, persist="disk")
def get_fulltext(content_item_id):
    res = get_client().content_items.get(content_item_id).raw
    return (res.get("text") or {}).get("content") or ""


def article_url(content_item_id):
    issue_id, article_id = content_item_id.rsplit("-", 1)
    return f"{WEB_APP_URL}/issue/{issue_id}/view?articleId={article_id}"


# --------------------------------------------------------------------------- queries
@dataclass(frozen=True)
class Statement:
    # One relation to verbalise: subject and object are {"qid", "label", "labels"}
    subject: dict
    object: dict
    property_label: str
    pid: str | None = None   # Wikidata property, when the relation comes from Wikidata

    def sentence(self):
        s, o = self.subject["label"], self.object["label"]
        template = RELATIONS.get(self.pid, {}).get("template")
        return template.format(s=s, o=o) if template else GENERIC_TEMPLATE.format(s=s, p=self.property_label, o=o)

    def keywords(self):
        return RELATIONS.get(self.pid, {}).get("keywords") or []


@dataclass(frozen=True)
class SemanticQuery:
    """Method 4: rank by similarity to the verbalised statement(s), filtered on the linked entities."""
    title: str
    sentences: tuple
    entity_qids: tuple           # entities required in the articles (only those linked in Impresso are used)
    entity_op: str = "AND"
    subject_labels: tuple = ()   # for the evidence sentences and the hint, as in the notebook
    object_labels: tuple = ()
    keywords: tuple = ()

    @property
    def embedding_text(self):
        return " ".join(self.sentences)


def statement_query(st_):
    # The notebook's D_semantic query for one statement: the subject's entity filter + the verbalised statement
    return SemanticQuery(title=f"{st_.subject['label']} — {st_.property_label} → {st_.object['label']}",
                         sentences=(st_.sentence(),), entity_qids=tuple(q for q in [st_.subject["qid"]] if q),
                         subject_labels=tuple(st_.subject["labels"]), object_labels=tuple(st_.object["labels"]),
                         keywords=tuple(st_.keywords()))


def subgraph_query(statements, nodes, entity_op, seed_qid):
    # Combined mode: all statements in one embedding, all selected entities as the filter
    sentences = tuple(s.sentence() for s in statements) or (", ".join(n["label"] for n in nodes) + ".",)
    others = [n for n in nodes if n.get("qid") != seed_qid]
    return SemanticQuery(title=f"Subgraph: {len(nodes)} entities, {len(statements)} relations",
                         sentences=sentences, entity_qids=tuple(n["qid"] for n in nodes if n.get("qid")),
                         entity_op=entity_op,
                         subject_labels=tuple(lb for n in nodes if n.get("qid") == seed_qid for lb in n["labels"]),
                         object_labels=tuple(lb for n in others for lb in n["labels"]),
                         keywords=tuple(k for s in statements for k in s.keywords()))


def unigram(label):
    """The one word that stands for an entity: its last capitalised word, leaving out parentheses and regnal
    numbers ("Bataille d'Aboukir (1799)" → Aboukir, "Napoléon Ier" → Napoléon, "Révolution française" → Révolution)."""
    words = re.findall(r"\b[^\W\d_]+(?:-[^\W\d_]+)*", re.sub(r"\(.*?\)", "", label)) or label.split()
    return next((w for w in reversed(words) if w[0].isupper() and not re.fullmatch(r"[IVXLCDM]+|Ier|Ire", w)), words[-1])


def search_bar_text(groups, op):
    """Query for the Impresso search bar: one word per entity, joined by AND within a group, the groups by `op`.
    A group is a list of {"qid", "label"}; an entity is named as in Impresso when it is linked there."""
    try:
        linked = impresso_entities([n.get("qid") for group in groups for n in group])
    except Exception:  # e.g. no token yet: the labels of the graph are good enough to show the query
        linked = {}
    clauses = {}  # by set of words: two relationships can link the same pair, in either direction
    for group in groups:
        # Two entities can share a word (Napoléon Ier, Napoléon II)
        terms = list(dict.fromkeys(unigram(linked.get(n.get("qid"), {}).get("label") or n["label"]) for n in group))
        clauses.setdefault(frozenset(terms), " AND ".join(terms))
    clauses = list(clauses.values())
    return clauses[0] if len(clauses) == 1 else f" {op} ".join(f"({c})" if " AND " in c else c for c in clauses)


def run_query(query, limit=RESULTS_PER_QUERY):
    """Run one SemanticQuery. Entities not linked in Impresso are dropped from the filter; with none left
    the search runs over the whole corpus."""
    linked = impresso_entities(query.entity_qids)
    entity_ids = tuple(linked[q]["id"] for q in query.entity_qids if q in linked)
    res = _semantic_search(entity_ids, query.entity_op, query.embedding_text, limit)
    return {"query": query, "total": res["pagination"]["total"], "hits": [_hit(item) for item in res["data"]],
            "filter": [linked[q].get("label") or q for q in query.entity_qids if q in linked],
            "unlinked": [q for q in query.entity_qids if q not in linked]}


def run_per_statement(statements, merge_op, limit=RESULTS_PER_QUERY):
    """Per-edge mode: one method-4 query per statement, merged by reciprocal rank fusion.
    OR keeps every hit, AND only the hits returned for every statement."""
    searched = statements[:MAX_EDGE_QUERIES]
    done = dict(run_parallel(lambda i: run_query(statement_query(searched[i]), limit), range(len(searched)),
                             PARALLEL_QUERIES))
    for run in done.values():
        if isinstance(run, Exception):
            raise run
    runs = [done[i] for i in range(len(searched))]
    score, hits, seen_in = {}, {}, {}
    for run in runs:
        for rank, hit in enumerate(run["hits"], 1):
            score[hit["id"]] = score.get(hit["id"], 0) + 1 / (60 + rank)
            hits.setdefault(hit["id"], hit)
            seen_in[hit["id"]] = seen_in.get(hit["id"], 0) + 1
    keep = [i for i in hits if merge_op == "OR" or seen_in[i] == len(runs)]
    merged = sorted(keep, key=lambda i: -score[i])[:limit]
    query = SemanticQuery(title=f"Subgraph, one query per relation ({merge_op} of {len(runs)})",
                          sentences=tuple(r["query"].sentences[0] for r in runs),
                          entity_qids=tuple(q for r in runs for q in r["query"].entity_qids), entity_op=merge_op,
                          subject_labels=tuple(lb for r in runs for lb in r["query"].subject_labels),
                          object_labels=tuple(lb for r in runs for lb in r["query"].object_labels),
                          keywords=tuple(k for r in runs for k in r["query"].keywords))
    return {"query": query, "total": len(merged), "hits": [hits[i] for i in merged],
            "filter": sorted({f for r in runs for f in r["filter"]}),
            "unlinked": sorted({q for r in runs for q in r["unlinked"]}),
            "skipped": max(0, len(statements) - MAX_EDGE_QUERIES)}


# --------------------------------------------------------------------------- hits
def _hit(item):
    text, meta = item.get("text") or {}, item.get("meta") or {}
    named = (item.get("semanticEnrichments") or {}).get("namedEntities") or {}
    return {"id": item["id"], "date": (meta.get("date") or "")[:10], "newspaper": meta.get("mediaTitle"),
            "lang": text.get("langCode"), "title": text.get("title"),
            "fragments": [m["fragment"] for m in text.get("matches") or []],
            "snippet": text.get("snippet"), "url": article_url(item["id"]),
            "entities": [{**e, "type": kind} for kind in ("persons", "locations", "organisations")
                         for e in named.get(kind) or [] if e.get("id")]}


def linked_entities(hits, exclude_qids, limit):
    """Entities linked in the hits, with their QIDs, most frequent first: [{qid, label, impresso_id, n_articles}]."""
    counts = {}
    for hit in hits:
        for e in hit["entities"]:
            c = counts.setdefault(e["id"], {"impresso_id": e["id"], "label": e.get("label") or e["id"],
                                            "n_articles": 0, "mentions": 0})
            c["n_articles"] += 1
            c["mentions"] += e.get("count") or 1
    qids = wikidata_ids(list(counts))
    best = {}
    for i, c in sorted(counts.items(), key=lambda kv: (-kv[1]["n_articles"], -kv[1]["mentions"])):
        if qids.get(i) and qids[i] not in exclude_qids:
            best.setdefault(qids[i], {**c, "qid": qids[i]})
    return list(best.values())[:limit]


def name_tokens(labels):
    return {t.lower() for label in labels for t in re.findall(r"\w+", label) if len(t) > 3}


def has_keyword(words, keywords):
    # Prefix match only for longer keywords, so that "né" does not match "nécessaire"
    return any(w == k or (len(k) >= 5 and w.startswith(k)) for w in words for k in keywords)


def best_sentences(text, query, n=2):
    # Sentences that best mention the object (2 pts), the subject (1 pt) and a relation word (1 pt)
    obj, subj = name_tokens(query.object_labels), name_tokens(query.subject_labels)
    keywords = [k.lower() for k in query.keywords]

    def score(sentence):
        words = {w.lower() for w in re.findall(r"\w+", sentence)}
        return 2 * bool(words & obj) + bool(words & subj) + has_keyword(words, keywords)

    scored = sorted(((score(s), s) for s in re.split(r"(?<=[.!?;])\s+", text)), key=lambda x: -x[0])
    return [f"[{sc}] {s[:400]}" for sc, s in scored[:n] if sc > 0]


def strip_tags(fragment):
    return re.sub(r"</?em>", "", fragment)


def hint(pieces, query):
    # Crude sorting aid, not a quality measure: does one piece of evidence hold the object and a relation word?
    obj, keywords = name_tokens(query.object_labels), [k.lower() for k in query.keywords]
    best = ""
    for piece in pieces:
        words = {w.lower() for w in re.findall(r"\w+", strip_tags(piece))}
        has_obj, has_kw = bool(words & obj), has_keyword(words, keywords)
        if has_obj and (has_kw or not keywords):
            return "object + relation"
        best = best or ("object only" if has_obj else "keyword only" if has_kw else "")
    return best


def evidence_sentences(hit_ids, query):
    # hit id -> best sentences of its full text (empty when the full text could not be read), read in parallel
    found = run_parallel(lambda hit_id: best_sentences(get_fulltext(hit_id), query), hit_ids, PARALLEL_QUERIES)
    return {hit_id: [] if isinstance(s, Exception) else s for hit_id, s in found}


def results_to_excel(run, sentences):
    # The results as an .xlsx file: one row per hit (as the notebook's annotation export) and the query on a 2nd sheet
    q = run["query"]
    rows = [{"rank": rank, "date": h["date"], "newspaper": h["newspaper"], "lang": h["lang"], "title": h["title"],
             "hint": hint(h["fragments"] + sentences.get(h["id"], []), q),
             "evidence": " || ".join(strip_tags(e).strip() for e in (h["fragments"] or sentences.get(h["id"])
                                                             or [h["snippet"] or ""])),
             "linked entities": "; ".join(f"{e.get('label') or e['id']} ({e['id']})" for e in h["entities"]),
             "url": h["url"], "id": h["id"], "manual_label": ""}
            for rank, h in enumerate(run["hits"], 1)]
    query = [("query", q.title), ("embedded statement(s)", " ".join(q.sentences)),
             ("entity filter", f" {q.entity_op} ".join(run["filter"]) or "none (whole corpus)"),
             ("not linked in Impresso", ", ".join(run["unlinked"])), ("total", run["total"])]
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="results", index=False)
        pd.DataFrame(query, columns=["field", "value"]).to_excel(writer, sheet_name="query", index=False)
    return out.getvalue()


def fmt(piece):
    return html.escape(piece).replace("&lt;em&gt;", "<mark>").replace("&lt;/em&gt;", "</mark>")


def hit_html(hit, sentences, query):
    # One hit as in the notebook's inspection view: link (date · newspaper), language, title, hint, evidence
    evidence = (hit["fragments"] or sentences or [hit["snippet"] or ""])[:3]
    return (f"<a href='{html.escape(hit['url'])}' target='_blank'>{hit['date']} · "
            f"{html.escape(hit['newspaper'] or '')}</a> [{hit['lang']}] <b>{html.escape(hit['title'] or '')}</b> "
            f"<small><i>{hint(hit['fragments'] + sentences, query)}</i></small><ul>"
            + "".join(f"<li><small>{fmt(e)}</small></li>" for e in evidence) + "</ul>")
