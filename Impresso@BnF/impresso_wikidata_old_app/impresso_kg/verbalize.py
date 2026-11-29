"""Turn a DBpedia edge into natural-language statements ("X is the son of Y")
in the languages of the newspapers, used as queries for semantic search and
as cue words to locate the evidence sentence inside an article."""

from __future__ import annotations

from dataclasses import dataclass

# Templates read "{s} <relation> {o}" where the edge is s --prop--> o.
TEMPLATES: dict[str, dict[str, str]] = {
    "child": {"en": "{o} is the child of {s}", "fr": "{o} est le fils de {s}", "de": "{o} ist der Sohn von {s}"},
    "parent": {"en": "{s} is the child of {o}", "fr": "{s} est le fils de {o}", "de": "{s} ist der Sohn von {o}"},
    "spouse": {"en": "{s} is married to {o}", "fr": "{s} a épousé {o}", "de": "{s} ist verheiratet mit {o}"},
    "partner": {"en": "{s} and {o} were partners", "fr": "{s} était le compagnon de {o}", "de": "{s} war der Partner von {o}"},
    "relative": {"en": "{s} is a relative of {o}", "fr": "{s} est parent de {o}", "de": "{s} ist verwandt mit {o}"},
    "relation": {"en": "{s} is related to {o}", "fr": "{s} est parent de {o}", "de": "{s} ist verwandt mit {o}"},
    "sibling": {"en": "{s} is the brother of {o}", "fr": "{s} est le frère de {o}", "de": "{s} ist der Bruder von {o}"},
    "birthPlace": {"en": "{s} was born in {o}", "fr": "{s} est né à {o}", "de": "{s} wurde in {o} geboren"},
    "deathPlace": {"en": "{s} died in {o}", "fr": "{s} est mort à {o}", "de": "{s} ist in {o} gestorben"},
    "restingPlace": {"en": "{s} is buried in {o}", "fr": "{s} est enterré à {o}", "de": "{s} wurde in {o} begraben"},
    "residence": {"en": "{s} lived in {o}", "fr": "{s} habitait à {o}", "de": "{s} wohnte in {o}"},
    "successor": {"en": "{o} succeeded {s}", "fr": "{o} a succédé à {s}", "de": "{o} war der Nachfolger von {s}"},
    "predecessor": {"en": "{o} preceded {s}", "fr": "{s} a succédé à {o}", "de": "{s} war der Nachfolger von {o}"},
    "monarch": {"en": "{s} served under {o}", "fr": "{s} a servi sous {o}", "de": "{s} diente unter {o}"},
    "primeMinister": {"en": "{s} served under prime minister {o}", "fr": "{s} sous le premier ministre {o}", "de": "{s} unter Premierminister {o}"},
    "president": {"en": "{s} served under president {o}", "fr": "{s} sous le président {o}", "de": "{s} unter Präsident {o}"},
    "leader": {"en": "{o} led {s}", "fr": "{o} dirigeait {s}", "de": "{o} leitete {s}"},
    "leaderName": {"en": "{o} led {s}", "fr": "{o} dirigeait {s}", "de": "{o} leitete {s}"},
    "commander": {"en": "{o} commanded in {s}", "fr": "{o} commandait lors de {s}", "de": "{o} befehligte in {s}"},
    "party": {"en": "{s} is a member of {o}", "fr": "{s} est membre du {o}", "de": "{s} ist Mitglied der {o}"},
    "almaMater": {"en": "{s} studied at {o}", "fr": "{s} a étudié à {o}", "de": "{s} studierte an der {o}"},
    "employer": {"en": "{s} worked for {o}", "fr": "{s} travaillait pour {o}", "de": "{s} arbeitete für {o}"},
    "founder": {"en": "{o} founded {s}", "fr": "{o} a fondé {s}", "de": "{o} gründete {s}"},
    "foundedBy": {"en": "{o} founded {s}", "fr": "{o} a fondé {s}", "de": "{o} gründete {s}"},
    "owner": {"en": "{o} owns {s}", "fr": "{o} possède {s}", "de": "{o} besitzt {s}"},
    "headquarter": {"en": "{s} is based in {o}", "fr": "{s} a son siège à {o}", "de": "{s} hat seinen Sitz in {o}"},
    "location": {"en": "{s} is located in {o}", "fr": "{s} se trouve à {o}", "de": "{s} befindet sich in {o}"},
    "place": {"en": "{s} took place in {o}", "fr": "{s} a eu lieu à {o}", "de": "{s} fand in {o} statt"},
    "country": {"en": "{s} is in {o}", "fr": "{s} se trouve en {o}", "de": "{s} liegt in {o}"},
    "capital": {"en": "{o} is the capital of {s}", "fr": "{o} est la capitale de {s}", "de": "{o} ist die Hauptstadt von {s}"},
    "influenced": {"en": "{s} influenced {o}", "fr": "{s} a influencé {o}", "de": "{s} beeinflusste {o}"},
    "influencedBy": {"en": "{o} influenced {s}", "fr": "{o} a influencé {s}", "de": "{o} beeinflusste {s}"},
    "doctoralAdvisor": {"en": "{o} was the doctoral advisor of {s}", "fr": "{o} était le directeur de thèse de {s}", "de": "{o} war Doktorvater von {s}"},
    "author": {"en": "{o} wrote {s}", "fr": "{o} a écrit {s}", "de": "{o} schrieb {s}"},
}

# Cue words that make a sentence more likely to express the relation (all languages mixed).
CUES: dict[str, list[str]] = {
    "child": ["fils", "fille", "enfant", "sohn", "tochter", "kind", "son", "daughter", "père", "mère", "vater", "mutter"],
    "parent": ["fils", "fille", "père", "mère", "sohn", "tochter", "vater", "mutter", "son", "father", "mother"],
    "spouse": ["épouse", "époux", "femme", "mari", "mariage", "épousé", "gattin", "gatte", "frau", "gemahl", "heirat", "wife", "husband", "married"],
    "sibling": ["frère", "soeur", "sœur", "bruder", "schwester", "brother", "sister"],
    "birthPlace": ["né", "née", "naissance", "geboren", "geburt", "born"],
    "deathPlace": ["mort", "décédé", "décès", "meurt", "gestorben", "starb", "tod", "died", "death"],
    "restingPlace": ["enterré", "inhumé", "funérailles", "begraben", "beerdigt", "buried"],
    "successor": ["successeur", "succède", "nachfolger", "succeeded", "successor"],
    "predecessor": ["prédécesseur", "succède", "vorgänger", "nachfolger", "predecessor"],
    "party": ["parti", "membre", "partei", "mitglied", "party", "member"],
    "almaMater": ["étudié", "université", "études", "studierte", "universität", "studied", "university"],
    "foundedBy": ["fondé", "fondateur", "gegründet", "gründer", "founded", "founder"],
    "founder": ["fondé", "fondateur", "gegründet", "gründer", "founded", "founder"],
    "commander": ["commandant", "commandait", "général", "befehlshaber", "befehligte", "commander"],
    "capital": ["capitale", "hauptstadt", "capital"],
}


@dataclass
class Statement:
    lang: str
    text: str
    prop: str


def _fallback(s: str, o: str, prop_labels: dict[str, str], lang: str) -> str:
    label = prop_labels.get(lang) or prop_labels.get("en")
    if not label or len(label) > 40:  # some dbo "labels" are full definitions
        label = None
    if lang == "fr":
        return f"{s} : {label} {o}" if label else f"{s} et {o}"
    if lang == "de":
        return f"{s}: {label} {o}" if label else f"{s} und {o}"
    return f"{s}: {label} {o}" if label else f"{s} and {o}"


def verbalize(
    prop: str,
    subject_names: dict[str, str],
    object_names: dict[str, str],
    prop_labels: dict[str, str] | None = None,
    langs: tuple[str, ...] = ("fr", "de", "en"),
) -> list[Statement]:
    """`subject_names`/`object_names`: {lang: name} (falls back to 'en' or any name)."""
    out = []
    for lang in langs:
        s = subject_names.get(lang) or subject_names.get("en") or next(iter(subject_names.values()), "")
        o = object_names.get(lang) or object_names.get("en") or next(iter(object_names.values()), "")
        tpl = TEMPLATES.get(prop, {}).get(lang)
        text = tpl.format(s=s, o=o) if tpl else _fallback(s, o, prop_labels or {}, lang)
        out.append(Statement(lang, text, prop))
    return out


def cues_for(prop: str, prop_labels: dict[str, str] | None = None) -> list[str]:
    words = list(CUES.get(prop, []))
    for label in (prop_labels or {}).values():
        if len(label) <= 40:
            words += [w.lower() for w in label.split() if len(w) > 3]
    return sorted(set(words))
