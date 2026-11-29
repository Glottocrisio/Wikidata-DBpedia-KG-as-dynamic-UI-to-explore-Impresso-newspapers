"""Wikidata items, labels and item-valued statements (logic of the reference notebook)."""

import re

import httpx
import streamlit as st

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
# Wikimedia answers 403 to requests without a descriptive User-Agent
WIKIDATA_HEADERS = {"User-Agent": "ImpressoDatathonBot/0.1 (https://impresso-project.ch; BCUL datathon) python-httpx"}
LANGS = ["fr", "de", "en", "mul"]
MAX_EDGES = 100
QID_RE = re.compile(r"^Q[1-9]\d*$")

# Item-valued Wikidata properties with the words a newspaper would use for them.
#   keywords: words (fr/de/en) expressing the relation in an article. None when the object label itself
#             carries the relation (a work title, a position).
#   template: French sentence embedded for the semantic search ({s} = subject, {o} = object).
# English "son" is left out on purpose: it is also the French possessive.
RELATIONS = {
    "P26": {"label": "spouse",
            "keywords": ["épouse", "épousa", "épousé", "mari", "femme", "mariage", "veuve",
                         "Gattin", "Gemahlin", "Frau", "heiratete", "vermählt", "Witwe",
                         "wife", "married", "husband", "widow"],
            "template": "{s} a épousé {o}."},
    "P22": {"label": "father",
            "keywords": ["père", "fils", "fille", "Vater", "Sohn", "Tochter", "father", "daughter"],
            "template": "{o} est le père de {s}."},
    "P25": {"label": "mother",
            "keywords": ["mère", "fils", "fille", "Mutter", "Sohn", "Tochter", "mother", "daughter"],
            "template": "{o} est la mère de {s}."},
    "P40": {"label": "child",
            "keywords": ["fils", "fille", "enfant", "père", "Sohn", "Tochter", "Kind", "Vater",
                         "child", "daughter", "father"],
            "template": "{o} est l'enfant de {s}."},
    "P3373": {"label": "sibling",
              "keywords": ["frère", "sœur", "Bruder", "Schwester", "brother", "sister"],
              "template": "{o} est le frère ou la sœur de {s}."},
    "P19": {"label": "place of birth",
            "keywords": ["né", "naquit", "naissance", "natif", "geboren", "Geburtsort", "Geburt",
                         "born", "birthplace", "native"],
            "template": "{s} est né à {o}."},
    "P20": {"label": "place of death",
            "keywords": ["mort", "mourut", "décédé", "décès", "gestorben", "starb", "Tod", "died", "death"],
            "template": "{s} est mort à {o}."},
    "P69": {"label": "educated at",
            "keywords": ["étudia", "étudiant", "études", "élève", "studierte", "Student", "Studium",
                         "Schüler", "studied", "student"],
            "template": "{s} a fait ses études à {o}."},
    "P800": {"label": "notable work", "keywords": None, "template": "{s} est l'auteur de {o}."},
    "P39": {"label": "position held", "keywords": None, "template": "{s} fut {o}."},
}
# Curated properties come first, so that the edge cap keeps them
PROPERTY_PRIORITY = ["P26", "P19", "P800", "P22", "P25", "P40", "P20", "P3373", "P69", "P39"]


class WikidataError(Exception):
    pass


def chunks(items, size):
    items = list(items)
    return [items[i:i + size] for i in range(0, len(items), size)]


@st.cache_data(show_spinner=False, persist="disk")
def _get_entities(ids, props):
    params = {"action": "wbgetentities", "ids": ids, "props": props,
              "languages": "|".join(LANGS), "format": "json"}
    return httpx.get(WIKIDATA_API, params=params, headers=WIKIDATA_HEADERS, timeout=60).raise_for_status().json()


def wikidata_entities(ids, props):
    # Wikidata items or properties with labels (fr/de/en/mul) and the requested props, 50 ids per request
    out = {}
    for chunk in chunks(sorted(set(ids)), 50):
        res = _get_entities("|".join(chunk), props)
        if "error" in res:
            raise WikidataError(res["error"].get("info", "Wikidata error"))
        out.update(res["entities"])
    return out


def labels_of(item):
    # Distinct labels of a Wikidata item, French first
    labels = item.get("labels", {})
    return list(dict.fromkeys(labels[lang]["value"] for lang in LANGS if lang in labels))


def clean_label(label):
    # Characters such as quotes or parentheses would be read as query syntax by Impresso's search
    return re.sub(r"[^\w\s'.-]", " ", label).strip()


def item_statements(item):
    # (pid, object QID) of the non-deprecated, item-valued claims, curated properties first, capped at MAX_EDGES
    claims = item.get("claims", {})
    order = {p: i for i, p in enumerate(PROPERTY_PRIORITY)}
    rows = []
    for pid in sorted(claims, key=lambda p: (order.get(p, len(order)), int(p[1:]))):
        for claim in claims[pid]:
            value = claim["mainsnak"].get("datavalue", {}).get("value")
            if claim.get("rank") != "deprecated" and isinstance(value, dict) and str(value.get("id", "")).startswith("Q"):
                rows.append((pid, value["id"]))
    return list(dict.fromkeys(rows))[:MAX_EDGES]


def seed_graph(qid):
    """The seed item and its outgoing item-valued statements, with labels for every item and property."""
    qid = qid.strip().upper()
    if not QID_RE.match(qid):
        raise WikidataError(f"“{qid}” is not a Wikidata QID (expected something like Q90).")
    found = wikidata_entities([qid], props="labels|claims")
    # A redirected QID comes back under its target id
    seed = found.get(qid) or next(iter(found.values()), {})
    if not seed or "missing" in seed:
        raise WikidataError(f"{qid} does not exist on Wikidata.")
    statements = item_statements(seed)
    others = wikidata_entities([o for _, o in statements] + [p for p, _ in statements], props="labels")

    def label(entity_id):
        labels = labels_of(others.get(entity_id, {}))
        return labels[0] if labels else entity_id

    seed_labels = labels_of(seed) or [seed["id"]]
    return {
        "qid": seed["id"],
        "label": seed_labels[0],
        "labels": seed_labels,
        "statements": [{"pid": pid, "property_label": label(pid), "object_qid": o, "object_label": label(o),
                        "object_labels": [clean_label(lb) for lb in labels_of(others.get(o, {}))] or [o]}
                       for pid, o in statements],
    }
