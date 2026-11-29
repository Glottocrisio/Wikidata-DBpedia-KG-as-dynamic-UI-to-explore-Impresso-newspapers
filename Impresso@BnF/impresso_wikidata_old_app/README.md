# impresso-kg

Build a knowledge graph from an [Impresso](https://impresso-project.ch) collection: the
Wikidata-linked entities of the articles are connected through **DBpedia relationship paths**
(direct and 2-hop), and every relation is searched back in the newspapers with **Impresso's
semantic (embedding) search** to find passages such as *"Napoléon III, fils de Louis Bonaparte…"*.

```
question ──Claude──▶ search settings ──▶ Impresso collection
                                              │  newspaper(s) (none = all) · OCR > 0.9
                                              ▼
                              linked entities ──▶ Wikidata QIDs ──owl:sameAs──▶ DBpedia
                                                                                  │ direct + 2-hop dbo:* paths
                                                                                  ▼
                 Impresso semantic search (3 scopes compared) ◀── "X est le fils de Y"
                                              │
                                              ▼
                     knowledge graph + evidence passages + strategy comparison
```

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in the two keys
streamlit run app.py
```

| Variable | What |
|---|---|
| `IMPRESSO_TOKEN` | Token generated at **https://dev.impresso-project.ch/datalab/token** (you can also paste it in the app's sidebar). |
| `IMPRESSO_API_URL` | Defaults to the dev public API `https://dev.impresso-project.ch/public-api/v1`. Use `https://impresso-project.ch/public-api/v1` with a production token. |
| `ANTHROPIC_API_KEY` | Used to parse the research question. Without it, settings can be typed by hand. |
| `CLAUDE_MODEL` | Default `claude-sonnet-5-5`. |
| `MIN_OCR_QUALITY` | Default `0.9`; only articles with OCR quality strictly above it enter the graph. |
| `DBPEDIA_ENDPOINT` | Default `https://dbpedia.org/sparql`. |

## The five steps of the app

1. **Question.** Choose *event-*, *entity-* or *time-centered*, type the question. Claude drafts
   the search settings and asks 2–4 follow-up questions (always one about the topic, plus
   date window / which entity / countries depending on the centering). The answers are merged
   into the final settings.
2. **Collection.** Settings are editable (AND terms, OR terms incl. FR/DE variants, title terms,
   dates, languages, countries). Named entities and topic words are looked up in Impresso so
   you pick the exact entity and topic ids. Count, then create a private collection
   (or reuse one of yours).
3. **Newspapers & entities.** Pick newspapers from the collection's facet; none selected means
   all. Articles are read, those with OCR ≤ 0.9 are dropped, and their linked entities are
   aggregated and resolved to Wikidata. Choose which entities to connect.
4. **DBpedia paths.** QIDs are mapped to DBpedia (redirects followed), then direct links and
   2-hop paths are queried using `dbo:` properties only (wikiPage* links excluded). Hub middle
   nodes (default > 2000 incoming links, e.g. countries) are skipped.
5. **Evidence.** Each edge is verbalised in the article languages (templates for ~35 common
   properties, DBpedia property labels otherwise), embedded with `tools.embed_text`, and
   searched. Passages are split into sentences; one sentence (or two adjacent ones) naming
   **both** entities counts as evidence, relation cue words (*fils, Sohn, épousé, geboren…*)
   raise the score. Results: comparison table, interactive graph (green = found in the press),
   evidence table with links to the Impresso app, JSON / GraphML / CSV exports.

### Comparing semantic-search scopes

| Scope | Search restricted to |
|---|---|
| `semantic_collection` | the collection (+ selected newspapers) |
| `semantic_corpus` | the whole Impresso corpus, in the statement's language |
| `semantic_comention` | articles where Impresso linked **both** entities (also for 2-hop middle nodes when Impresso knows them) |

Reported per scope: relations with evidence (coverage), share of returned articles that contain
evidence (precision@k), mean rank of the first evidence, number of API calls and time.
The scope design leaves room to plug in further Impresso tools (keyword search, text reuse)
as new strategies in `impresso_kg/evidence.py`.

## Using it from Python / a notebook

```python
from impresso_kg.config import get_settings
from impresso_kg.impresso_api import ImpressoAPI, SearchParams, connect
from impresso_kg.kg_entities import fetch_articles, collect_entities
from impresso_kg.dbpedia import DBpedia
from impresso_kg.pipeline import KGResult, find_paths, build_names, run_evidence
from impresso_kg.evidence import EvidenceConfig

s = get_settings()
api = ImpressoAPI(connect(s))
scope = SearchParams(collection_id="<your collection id>", newspaper_ids=["GDL"])
arts = fetch_articles(api, scope, None, s.min_ocr_quality)
ents = collect_entities(api, arts.items)[:30]
db = DBpedia(s.dbpedia_endpoint)
qid_to_uri, paths = find_paths(db, ents)
names, labels = build_names(api, db, ents, qid_to_uri, paths)
kg = run_evidence(api, KGResult(ents, qid_to_uri, names, paths, labels), scope, EvidenceConfig())
kg.comparison
```

## Project layout

```
app.py                         Streamlit wizard
impresso_kg/config.py          settings (dev Datalab by default)
impresso_kg/impresso_api.py    retrying wrapper over impresso-py (search, facets, collections, embeddings)
impresso_kg/query_parser.py    Claude → structured search settings + follow-up questions
impresso_kg/collection_builder.py
impresso_kg/kg_entities.py     OCR filter, entity aggregation, Wikidata resolution
impresso_kg/dbpedia.py         Wikidata→DBpedia mapping, direct & 2-hop paths, labels
impresso_kg/verbalize.py       relation → FR/DE/EN statements and cue words
impresso_kg/evidence.py        semantic search, sentence matching, strategy comparison
impresso_kg/pipeline.py        orchestration
impresso_kg/graph.py           networkx graph, pyvis view, exports
tests/                         offline tests (fakes) + `pytest -m network` live DBpedia test
```

## Notes and limits

- The Impresso API has no OCR-quality filter, so the 0.9 threshold is applied on the
  `ocrQuality` field of each returned article.
- Impresso fills new collections asynchronously; step 3 can read from the step-2 query while
  the collection is still filling.
- Full text is only returned for content your token may read; when only a snippet comes back,
  the article is fetched individually.
- Results of SPARQL, embeddings and Claude calls are cached in `~/.cache/impresso_kg`.
- The public DBpedia endpoint is slow for large entity sets: 2-hop search is one query per
  entity, so start with 20–40 entities.
