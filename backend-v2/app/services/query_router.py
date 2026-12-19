"""
Sorts questions into three kinds and picks a retrieval plan for each — with rules, not an LLM call,
so routing adds no latency:

  symbol        names an exact identifier or file: `useAuth`, MAX_FILE_BYTES, app/core/auth.py, get_user()
                → fewer, more precise chunks (keyword matches dominate), compact overview
  architecture  asks about the whole project: structure, architecture, tech stack, "what does this repo do"
                → the FULL overview (file list + README) plus the usual chunks
  concept       everything else ("how does login work?")
                → the usual number of chunks, compact overview
"""

import re
from dataclasses import dataclass
from typing import Literal

from app.core.config import settings

RouteKind = Literal["symbol", "concept", "architecture"]

_ARCHITECTURE = re.compile(
    r"\b(architecture|architectural|structure[ds]?|structured|layout|folders?|director(?:y|ies)|"
    r"overview|organi[sz]ed|organi[sz]ation|tech(?:nology)?\s*stack|stack|high[\s-]level|big\s+picture|"
    r"components|modules|main\s+parts|dependencies|libraries|frameworks?|who\s+(?:made|wrote|built|created|maintains)|"
    r"contributors?|what\s+(?:is|does)\s+(?:this|the)\s+(?:project|repo|repository|codebase|app|library)|"
    r"purpose\s+of\s+(?:this|the)\s+(?:project|repo|repository|codebase))\b",
    re.IGNORECASE,
)

# Identifier-looking tokens: backticks, camelCase / PascalCase with an inner capital, snake_case,
# dotted names, paths / file names with an extension, calls like foo().
_BACKTICKS = re.compile(r"`[^`\n]+`")
_CAMEL = re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b|\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b")
_SNAKE = re.compile(r"\b[A-Za-z0-9]+_[A-Za-z0-9_]+\b")
_DOTTED = re.compile(r"\b[A-Za-z_]\w+\.[A-Za-z_]\w+\b")  # settings.database_url (not "e.g")
_PATH = re.compile(r"[\w.-]+/[\w./-]+|\b[\w-]+\.(?:py|js|jsx|ts|tsx|java|go|rs|rb|php|cs|cpp|c|h|json|ya?ml|toml|md|sql|sh)\b")
_CALL = re.compile(r"\b[A-Za-z_]\w*\(\)")
_ALL_CAPS = re.compile(r"\b[A-Z][A-Z0-9]{2,}\b")  # PORT, HTTP — weak signal, only used together with code words
_CODE_WORDS = re.compile(r"\b(variable|constant|function|method|class|env|setting|config|defined|value|set)\b", re.I)


@dataclass(frozen=True)
class Route:
    kind: RouteKind
    top_k: int
    full_overview: bool


def classify(question: str) -> RouteKind:
    q = question.strip()
    has_identifier = bool(
        _BACKTICKS.search(q)
        or _CAMEL.search(q)
        or _SNAKE.search(q)
        or _DOTTED.search(q)
        or _PATH.search(q)
        or _CALL.search(q)
        or (_ALL_CAPS.search(q) and _CODE_WORDS.search(q))
    )
    if has_identifier:
        return "symbol"
    if _ARCHITECTURE.search(q):
        return "architecture"
    return "concept"


def route_for(question: str, top_k: int | None = None) -> Route:
    """The retrieval plan for a question. top_k overrides the configured size for normal questions."""
    k = top_k or settings.retriever_top_k
    kind = classify(question)
    if kind == "symbol":
        return Route(kind, min(settings.top_k_symbol, k), full_overview=False)
    if kind == "architecture":
        return Route(kind, k, full_overview=True)
    return Route(kind, k, full_overview=False)
