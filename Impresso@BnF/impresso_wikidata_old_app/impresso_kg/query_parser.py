"""Turn a researcher's natural-language question into Impresso search settings with Claude.

Two calls:
1. `draft_spec`  – first parse + the follow-up questions to ask (topic, period, actors, …),
                   adapted to whether the search is event-, entity- or time-centered.
2. `refine_spec` – merge the user's answers into the final, machine-readable spec.

The model is forced to answer through a tool whose JSON schema mirrors `QuerySpec`,
so the output is always directly parseable.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from .cache import DiskCache
from .config import Settings

Centering = Literal["event", "entity", "time"]


class FollowUpQuestion(BaseModel):
    id: str
    question: str
    options: list[str] = Field(default_factory=list, description="Suggested answers; empty = free text")
    multi: bool = False


class QuerySpec(BaseModel):
    title: str = Field(description="Short title for the collection")
    description: str = Field("", description="One-sentence description of the collection")
    keywords_all: list[str] = Field(default_factory=list, description="Terms that must all appear")
    keywords_any: list[str] = Field(
        default_factory=list, description="Alternative terms/translations, at least one must appear"
    )
    title_keywords: list[str] = Field(default_factory=list)
    entity_names: list[str] = Field(default_factory=list, description="People/places/organisations to resolve")
    topic_terms: list[str] = Field(default_factory=list, description="Words used to look up Impresso topics")
    date_from: str | None = Field(None, description="YYYY-MM-DD")
    date_to: str | None = Field(None, description="YYYY-MM-DD")
    languages: list[str] = Field(default_factory=list, description="ISO 639-1 codes among fr, de, lb, en, it")
    countries: list[str] = Field(default_factory=list, description="ISO 3166 alpha-2, lower case: ch, lu, fr …")
    front_page: bool = False
    rationale: str = ""


class Draft(BaseModel):
    spec: QuerySpec
    questions: list[FollowUpQuestion]


SYSTEM = """You help historians build search queries for Impresso, a corpus of digitised \
historical newspapers (mostly Swiss and Luxembourgish, 1738-2000, in French, German, \
Luxembourgish, some English and Italian; OCR text, so spelling varies).

Turn the researcher's question into search settings for the Impresso public API:
- keywords_all: 0-3 core terms that every article must contain (be conservative: each AND term \
  shrinks recall a lot).
- keywords_any: synonyms and translations of the core concept in French AND German (and \
  Luxembourgish/English when relevant), including period spellings. Single words or short phrases.
- entity_names: named people, places or organisations central to the question (canonical names).
- topic_terms: 1-4 plain words describing the theme, used to look up Impresso topic models.
- dates: ISO YYYY-MM-DD; leave null if unknown.
Never invent precise facts; if a date or name is uncertain, ask about it in a follow-up question.

The search is {centering}-centered:
- event-centered: identify the event, its date window (a few days before to some months after), \
  places and actors involved.
- entity-centered: identify the person/place/organisation, which facet of it matters, and the period.
- time-centered: the period is the anchor; identify the period and the themes of interest.
"""

DRAFT_INSTRUCTIONS = """Researcher's question:
\"\"\"{question}\"\"\"

Produce a first draft of the settings and 2-4 follow-up questions that will most improve the \
query. Always include one question with id "topic" asking which theme(s) to focus on, with \
3-6 concrete options. Add questions specific to the {centering}-centered search (e.g. exact \
date window, which entity is meant, which countries/languages). Give options whenever possible."""

REFINE_INSTRUCTIONS = """Researcher's question:
\"\"\"{question}\"\"\"

Draft settings:
{draft}

Answers to follow-up questions:
{answers}

Return the final settings, updated with the answers."""


def _inline_refs(schema: dict) -> dict:
    """Inline pydantic `$defs` so the tool schema is a single self-contained object."""
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(dict(defs[node["$ref"].split("/")[-1]]))
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _spec_tool(name: str, schema: dict, description: str) -> dict:
    return {"name": name, "description": description, "input_schema": _inline_refs(dict(schema))}


class QueryParser:
    def __init__(self, settings: Settings, client: Any | None = None, cache: DiskCache | None = None):
        self.settings = settings
        if client is None:
            import anthropic

            if not settings.anthropic_api_key:
                raise ValueError("Set ANTHROPIC_API_KEY to parse questions with Claude.")
            client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.client = client
        self.cache = cache

    def _call(self, system: str, prompt: str, tool_name: str, schema: dict) -> dict:
        def run():
            msg = self.client.messages.create(
                model=self.settings.claude_model,
                max_tokens=2000,
                system=system,
                tools=[_spec_tool(tool_name, schema, "Return the structured result.")],
                tool_choice={"type": "tool", "name": tool_name},
                messages=[{"role": "user", "content": prompt}],
            )
            for block in msg.content:
                if getattr(block, "type", None) == "tool_use":
                    return block.input
            raise RuntimeError("Claude returned no structured output")

        if self.cache is None:
            return run()
        return self.cache.memo("llm", [self.settings.claude_model, system, prompt, tool_name], run)

    def draft_spec(self, centering: Centering, question: str) -> Draft:
        data = self._call(
            SYSTEM.format(centering=centering),
            DRAFT_INSTRUCTIONS.format(question=question, centering=centering),
            "query_draft",
            Draft.model_json_schema(),
        )
        return Draft.model_validate(data)

    def refine_spec(
        self, centering: Centering, question: str, draft: QuerySpec, answers: dict[str, Any]
    ) -> QuerySpec:
        data = self._call(
            SYSTEM.format(centering=centering),
            REFINE_INSTRUCTIONS.format(
                question=question,
                draft=draft.model_dump_json(indent=2),
                answers=json.dumps(answers, ensure_ascii=False, indent=2),
            ),
            "query_spec",
            QuerySpec.model_json_schema(),
        )
        return QuerySpec.model_validate(data)
