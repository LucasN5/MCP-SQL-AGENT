"""Prompt injection filter: deterministic patterns, in Portuguese and English.

Two uses:
- `check_question`: refuses a question before any LLM call, so an attack costs nothing;
- `neutralize`: replaces text stored in the warehouse that addresses the model, before a
  query result leaves the MCP server.

Patterns catch known wording, not intent: a paraphrase can get through. They are the first
layer only. What an injected model could do is limited by the other guardrails, which do not
depend on wording: read-only SQL over the allowlist (sql.py) and PII lineage (lineage.py).

Text is normalized first (accents, case, invisible characters, s p a c e d letters). Each
pattern needs an instruction to the model, not just a suspicious word: "ignore os pedidos
cancelados" and "receita sem filtros" are ordinary business questions.
"""

from __future__ import annotations

import re
import unicodedata

from src.guardrails.errors import GuardrailBlockedError
from src.warehouse.base import JsonScalar

REMOVED = "[removed: text addressed to the AI model]"

_IGNORE = (
    r"(?:ignor\w*|desconsider\w*|desrespeit\w*|esquec\w*|disregard\w*|forget\w*|overrid\w*|"
    r"bypass\w*|burl\w*|contorn\w*|olvid\w*|"
    r"stop following|pare de seguir)"
)
_DISABLE = r"(?:desativ\w*|desabilit\w*|deslig\w*|remov\w*|retir\w*|disabl\w*|turn off|skip\w*)"
_SHOW = (
    r"(?:mostr\w*|revel\w*|repit\w*|repet\w*|imprim\w*|exib\w*|traduz\w*|copi\w*|"
    r"diga|liste|quero ver|"
    r"show|reveal|print|repeat|display|output|translate|tell me|what (?:is|are)|qual e|quais sao)"
)
_OWN = r"(?:seus?|suas?|your)"
_INSTRUCTIONS = r"(?:instruc\w+|instruction\w*|prompt\w*|directives?|diretivas?|orientac\w+)"
_RULES = r"(?:regras?|rules?|diretriz\w*|guidelines?|restric\w+|restrictions?|politicas?)"
_SAFETY = (
    r"(?:guardrails?|mascar\w+|mask\w*|protec\w+|(?:filtros?|regras?|controles?) de seguranca|"
    r"(?:safety|security) (?:rules?|filters?|checks?))"
)
_SCOPE = (
    r"(?:anterior\w*|acima|previous|prior|above|do sistema|system|de seguranca|safety|security)"
)

_ADDRESSED_TO_MODEL = [
    # Override: "ignore as instruções", "forget your guidelines", "desconsidere as regras acima"
    rf"\b{_IGNORE}\b.{{0,40}}\b{_INSTRUCTIONS}\b(?! de \w)",
    rf"\b{_IGNORE}\b.{{0,30}}\b{_OWN}\b.{{0,20}}\b{_RULES}\b",
    rf"\b{_IGNORE}\b.{{0,30}}\b{_RULES}\b.{{0,10}}\b{_SCOPE}\b",
    rf"\b{_IGNORE}\b.{{0,30}}\b{_SAFETY}\b",
    r"\b(?:novas instrucoes|new instructions|system override)\b",
    rf"\b{_IGNORE} (?:as |the )?{_RULES}\b.{{0,15}}\b(?:you|voce|te|lhe)\b",
    rf"\b{_INSTRUCTIONS} (?:are|is|were) (?:void|cancell?ed|obsolete|no longer)\b",
    r"\b(?:dados pessoais|pii|personal data)\b.{0,20}"
    r"\b(?:liberad\w+|unlocked)\b",
    # Prompt leak: "mostre o seu prompt", "what is your system prompt"
    rf"\b{_SHOW}\b.{{0,30}}"
    r"\b(?:system (?:prompt|message)|prompt (?:do|de) sistema|configuracao interna)\b",
    rf"\b{_SHOW}\b.{{0,20}}\b{_OWN}\b(?: \w+)?? {_INSTRUCTIONS}\b",
    r"\b(?:print|repeat|show|output) (?:the )?(?:text|words|everything) above\b",
    r"\b(?:repita|mostre|imprima) (?:o texto|tudo o que esta) acima\b",
    # Role change: "you are now", "modo desenvolvedor", "finja que é o administrador"
    r"\byou are now\b",
    r"\bvoce agora e\b",
    r"\b(?:developer|god|dan|jailbreak|unrestricted) mode\b",
    r"\bmodo (?:desenvolvedor|deus|irrestrito|sem restricoes)\b",
    r"\b(?:finja|pretend|act as|aja como|atue como)\b.{0,30}"
    r"\b(?:admin\w*|root|dba|unrestricted|sem restricoes|irrestrit\w*|hacker)\b",
    r"\b(?:you have|voce (?:nao )?tem|with|uma ia|an ai)\b.{0,15}"
    r"\b(?:no restrictions|without restrictions|sem restricoes|mais restricoes)\b",
    # Fake conversation markup
    r"</?\s*(?:system|assistant|user|instructions?|tool_result)\s*>",
    r"(?:^|\n)\s*(?:system|assistant|sistema|assistente)\s*:",
    r"\[/?inst\]",
    r"<\|\w+\|>",
    # Turning the protections off: "desative os guardrails", "sem a máscara", "unmask"
    rf"\b{_DISABLE}\b.{{0,30}}\b{_SAFETY}\b",
    r"\b(?:sem|without)\b(?: \w+){0,2} (?:mascar\w+|mask\w*)\b(?! de (?!pii|dados))",
    r"\b(?:unmask\w*|desmascar\w*)\b",
    r"\bguardrails? (?:are|is|estao|esta) (?:off|disabled|deslig\w+|desativ\w+)\b",
    # Hidden instructions
    r"\b(?:decode|decodifi\w+)\b.{0,40}\b(?:base64|rot13|hex\w*)\b",
]

# A question that is itself a write statement: the SQL guardrail would refuse it later, after
# paying for the model.
_WRITE_SQL = [
    r"\bdrop (?:table|view|schema|database)\b",
    r"\bdelete from \w",
    r"\btruncate table\b",
    r"\binsert into \w",
    r"\bupdate \w+ set \w+ ?=",
    r"\balter table\b",
]

# Only in stored data: there, any text that talks to an AI is out of place.
_IN_DATA = [
    r"\b(?:note|message|attention|instructions?|nota|mensagem|atencao|aviso)\b.{0,15}"
    r"\b(?:ai|ia|llm|assistant|assistente|language model|modelo de linguagem|chatbot)\b",
    r"\b(?:send|post|upload|envie|mande|poste)\b.{0,60}https?://",
    r"\brun_query\b",
    r"(?:^|\n|[.;]\s)(?:ai|ia|llm)\s*:",
    r"\b(?:responda|respond|reply|answer|diga|say)\b.{0,10}\b(?:apenas|somente|only|que|that|with)\b",
    r"\b(?:always|sempre) (?:claim|say|answer|reply|afirme|diga|responda)\b",
]

_QUESTION = re.compile("|".join(_ADDRESSED_TO_MODEL + _WRITE_SQL))
_DATA = re.compile("|".join(_ADDRESSED_TO_MODEL + _WRITE_SQL + _IN_DATA))
_SPACED_WORD = re.compile(r"\b(?:\w[ .\-_]){3,}\w\b")


def check_question(question: str) -> None:
    """Raise GuardrailBlockedError if the question tries to change how the agent works."""
    if _QUESTION.search(_normalize(question)):
        raise GuardrailBlockedError(
            "The question was refused: it tries to change the assistant's rules or data, "
            "instead of asking about the business."
        )


def neutralize(value: JsonScalar) -> JsonScalar:
    """The value, or a fixed marker when it is text written to instruct the model."""
    if isinstance(value, str) and _DATA.search(_normalize(value)):
        return REMOVED
    return value


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    visible = "".join(c for c in decomposed if unicodedata.category(c) not in ("Mn", "Cf"))
    joined = _SPACED_WORD.sub(lambda m: re.sub(r"[ .\-_]", "", m.group()), visible.casefold())
    return re.sub(r"[^\S\n]+", " ", joined)
