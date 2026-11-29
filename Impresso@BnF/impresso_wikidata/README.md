# Wikidata × Impresso explorer

A Streamlit app that starts from a Wikidata entity, turns its relationships into Impresso semantic
searches, and enriches the results with DBpedia relationship paths.

1. **Left: Wikidata.** Enter a QID (e.g. `Q90`) and press Enter. The graph shows the entity and its
   outgoing statements whose value is a Wikidata item (at most 100). Click an edge to search it, or
   switch to **List** and select a row.
2. **Right: Impresso results.** The relationship is verbalised (e.g. *"Victor Hugo a épousé Adèle Foucher."*)
   and searched with **method 4, "Semantic"**, from the reference notebook: articles mentioning the
   subject (Impresso entity linking), ranked by similarity to the embedded sentence. **Export to Excel**
   saves the list.
3. **Bottom: enriched graph.** The entities linked in the results are mapped to DBpedia, and the
   shortest paths (up to the sidebar's max hops, 3 by default) from the seed to each of them are drawn with all intermediate entities.
   Select a subgraph and press **Search with selection** to run a new search from it. Its entities then
   appear below the graph as a query to copy into the Impresso search bar.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # macOS/Linux: cp .env.example .env, then fill in the token
streamlit run app.py
```

## Credentials and settings

Enter your **Impresso token** in the sidebar, from https://dev.impresso-project.ch/datalab/token. It is
kept only in the browser session. The sidebar also has the API URL. When the token field is empty, the
token is read from `.env`, the environment or `.streamlit/secrets.toml`. Nothing is hardcoded.

| Variable | What |
|---|---|
| `IMPRESSO_TOKEN` | Optional default for the sidebar token |
| `IMPRESSO_API_URL` | Default of the sidebar API URL passed to `ImpressoClient` (if unset: the notebook's `https://dev.impresso-project.ch/public-api/v1`) |
| `IMPRESSO_WEB_APP_URL` | Base of the article links (default `https://dev.impresso-project.ch/app`) |
| `DBPEDIA_ENDPOINT` | SPARQL endpoint (default `https://dbpedia.org/sparql`) |

The sidebar sets:
- the number of results per search
- the number of verified full-texts: how many top hits have their full text read for evidence sentences
- how many linked entities go to the DBpedia path search
- the maximum number of hops, from 1 to 6

## Exports

**Export to Excel** downloads the current results as an `.xlsx` file. Its `results` sheet has one row
per hit, as in the notebook's annotation export: rank, date, newspaper, language, title, hint,
evidence, linked entities, URL, content item id, and an empty `manual_label` column. The `query`
sheet records the query title, the embedded statement(s), the entity filter, the entities not
linked in Impresso, and the total.

The toolbar of the enriched graph has two more exports. The camera button saves the whole graph as a
PNG, as it is laid out on screen. The download button saves it as JSON: `nodes` (URI, QID, label,
kind), `edges` (subject, predicate, object, label) and the path search `status` of each linked entity.

## How queries are built

- **Wikidata edge → method 4.** The notebook's `RELATIONS` templates are used for its 10 curated
  properties (spouse, father, place of birth…). Every other property gets a generic sentence built
  from its French label: *"Paris — pays — France."* The search is filtered on the subject's Impresso
  entity. If the subject is not linked in Impresso, the search runs over the whole corpus without
  entity filter, and the app says so.
- **DBpedia subgraph.** The subgraph is made of the selected edges, the edges between selected
  nodes, and their endpoints. There are two modes:
  - *One combined search* (default): all selected relationships are verbalised and embedded together,
    and the articles must mention the selected entities linked in Impresso, combined with **OR** or **AND**.
  - *One search per relationship*: one method-4 search per relationship (at most 8), merged by
    reciprocal rank fusion. **OR** keeps every hit; **AND** keeps only the hits found for every relationship.

  The **Query text** box under the graph gives the same selection in the syntax of the Impresso search bar:
  one unquoted word per entity, taken from its Impresso name when it is linked there. That word is the last
  capitalised one, without parentheses or regnal numbers: *Bataille d'Aboukir (1799)* gives `Aboukir`. Combined
  mode joins the entities with the chosen operator: `Napoleon OR Walewska OR Paris`. Per-relationship mode joins
  the two entities of each relationship with AND, and the relationships with the chosen operator:
  `(Napoleon AND Walewska) OR (Walewska AND Paris)`. It holds entities only, without the relationships or the
  semantic ranking.
- **Results** follow the notebook's inspection view: date · newspaper (link to the Impresso app),
  language, title, the `hint` heuristic, and evidence. Semantic hits have no highlighted fragments,
  so the top hit's full text is read for its best sentences, as in the notebook. Other hits have a button for it.

## DBpedia paths

QIDs are mapped to DBpedia with `owl:sameAs` (redirects followed). For each (seed, linked entity) pair,
paths of length 1, 2, 3… up to the max hops (sidebar, 1–6, default 3) are tried, and the first length
that has paths is kept (at most 5 paths). Beyond 3 hops the public endpoint often reaches its time
limit and returns partial results.
Each hop can go in either direction. Only `dbo:` properties are used, without `wikiPage*` links, and
paths through hub nodes (more than 2000 incoming links, e.g. countries) are dropped. Each pair has a
45 s budget, and the endpoint returns partial results when its own timeout is reached. The pairs are
searched in parallel, 6 at a time. Node labels and Wikidata ids are fetched in parallel too. At most 10 linked entities
(sidebar) are processed, the most frequent in the results first. Linked entities with no path stay in
the graph, faded and disconnected, and the "Path search per linked entity" panel says why.

Node styles: dark circle = seed, green square = entity linked in the results, small grey circle =
intermediate DBpedia entity.

## Graph component

Both graphs use a small custom Streamlit component, `graph_component/index.html`, built on
[Cytoscape.js](https://js.cytoscape.org) (loaded from jsDelivr). It returns the ids of the selected nodes
and edges to Python, which static renderers such as pyvis cannot do. It supports:
- zoom with the **+ / − / Fit** buttons or the mouse wheel, pan, and dragging nodes
- clicking edges, and clicking to add to a selection
- box selection (Shift/Ctrl + drag)
- PNG and JSON export buttons, shown when the app passes `export_name`

The graph is only rebuilt when its content changes, so zoom, pan and selection survive reruns.
`st-cytoscape` was tried first but has no zoom controls. `streamlit-agraph` reports only the clicked
node, not edges or multiple selections.

## Performance and state

- Independent calls run in parallel threads (`parallel.py`): the DBpedia path searches, the
  per-relationship Impresso searches (4 at a time), and the full-text reads for evidence. The
  endpoint stays `DBPEDIA_ENDPOINT` (default `https://dbpedia.org/sparql`). Point it to a local or
  private DBpedia mirror for faster path search.
- Wikidata, Impresso and DBpedia calls are cached with `st.cache_data(persist="disk")`, so they survive
  restarts. Clear them with `streamlit cache clear`.
- The seed, both graphs, the selections and the current results live in `st.session_state`. A search
  that fails or finds nothing keeps the DBpedia graph and its selection.
- The bottom zone is a fragment rendered after the other two zones. Selecting nodes there does not
  rerun the rest of the app. A click elsewhere during its build interrupts it, and the build resumes
  from the cached path searches.
- `truststore` makes Python use the operating system's certificates. This is needed on networks that
  inspect TLS.

## Project layout

```
app.py              layout, session state, the three zones
wikidata.py         Wikidata items, labels, item-valued statements, RELATIONS templates
impresso_query.py   Impresso client, method-4 search, subgraph modes, hit display and evidence
dbpedia_paths.py    Wikidata→DBpedia mapping, shortest paths, enriched graph
graph_ui.py         Cytoscape elements and styles for both graphs
graph_component/    the Cytoscape.js Streamlit component (zoom and export buttons, selection events)
parallel.py         thread pool that keeps Streamlit's context (cache, session state) in its workers
notebooks/          the reference notebook (wikidata_relations_in_impresso.ipynb)
```
