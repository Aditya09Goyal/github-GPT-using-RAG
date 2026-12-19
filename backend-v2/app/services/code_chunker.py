"""
Syntax-aware chunking with tree-sitter.

The character splitter cut code wherever 1000 characters ran out — often in the middle of a function.
Here the file is parsed into its syntax tree and split along it:
  - a function / class / any node that fits in chunk_size stays whole;
  - small neighbours (imports, short functions) are packed together up to chunk_size;
  - only nodes that are too big are opened up, and their children are packed the same way;
  - comments stay with the code they describe (the node right after them);
  - every chunk knows where it sits: "class Flask > function wsgi_app", and which symbols it defines.

Safety net: if the result doesn't cover every non-whitespace character of the file exactly once
(unexpected grammar behaviour), this returns None and the caller falls back to the plain splitter.
"""

from __future__ import annotations

import importlib
import re
import threading
from bisect import bisect_right
from dataclasses import dataclass, field

from app.core.logging import get_logger

logger = get_logger(__name__)

# extension → (python module of the grammar, function returning the language pointer)
GRAMMARS: dict[str, tuple[str, str]] = {
    ".py": ("tree_sitter_python", "language"),
    ".js": ("tree_sitter_javascript", "language"),
    ".jsx": ("tree_sitter_javascript", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".java": ("tree_sitter_java", "language"),
    ".go": ("tree_sitter_go", "language"),
    ".rs": ("tree_sitter_rust", "language"),
    ".c": ("tree_sitter_c", "language"),
    ".h": ("tree_sitter_c", "language"),
    ".cpp": ("tree_sitter_cpp", "language"),
    ".hpp": ("tree_sitter_cpp", "language"),
    ".cs": ("tree_sitter_c_sharp", "language"),
    ".rb": ("tree_sitter_ruby", "language"),
    ".php": ("tree_sitter_php", "language_php"),
}

# Node types that define something with a name, across the supported grammars.
DEFINITION_TYPES = frozenset(
    {
        # Python
        "function_definition", "class_definition", "decorated_definition",
        # JavaScript / TypeScript
        "function_declaration", "generator_function_declaration", "class_declaration",
        "abstract_class_declaration", "method_definition", "interface_declaration",
        "type_alias_declaration", "enum_declaration", "internal_module",
        # Java / C#
        "method_declaration", "constructor_declaration", "record_declaration",
        "struct_declaration", "namespace_declaration", "annotation_type_declaration",
        # Go
        "type_declaration",
        # Rust
        "function_item", "impl_item", "struct_item", "enum_item", "trait_item", "mod_item", "macro_definition",
        # C / C++
        "struct_specifier", "class_specifier", "namespace_definition", "enum_specifier",
        # Ruby
        "method", "singleton_method", "class", "module",
        # PHP
        "trait_declaration",
    }
)  # fmt: skip

# `const handler = () => {...}` — a variable holding a function counts as a definition
VARIABLE_DECLARATIONS = frozenset({"lexical_declaration", "variable_declaration"})
FUNCTION_VALUES = frozenset({"arrow_function", "function_expression", "function", "class", "generator_function"})

NAME_NODE_TYPES = frozenset(
    {"identifier", "field_identifier", "type_identifier", "qualified_identifier", "destructor_name",
     "operator_name", "property_identifier", "constant", "name"}
)  # fmt: skip

MAX_SYMBOLS = 12
MIN_CHUNK_BYTES = 120  # smaller pieces (a lone "}" or decorator) are merged into a neighbour


@dataclass
class Span:
    start: int  # byte offsets into the file
    end: int
    scope: tuple[str, ...]
    nodes: list = field(default_factory=list)


@dataclass
class CodePiece:
    text: str
    start_line: int  # 1-based, inclusive
    end_line: int
    scope: tuple[str, ...]
    symbols: list[str]


_parsers: dict[str, object] = {}
_parsers_lock = threading.Lock()


def _parser_for(ext: str):
    """A tree-sitter parser for this extension, or None (no grammar installed / unsupported language)."""
    spec = GRAMMARS.get(ext)
    if spec is None:
        return None
    with _parsers_lock:
        if ext in _parsers:
            return _parsers[ext]
        try:
            import tree_sitter

            module = importlib.import_module(spec[0])
            parser = tree_sitter.Parser(tree_sitter.Language(getattr(module, spec[1])()))
        except Exception as e:  # noqa: BLE001 — a missing grammar just means the plain splitter is used
            logger.warning(f"No tree-sitter grammar for {ext} ({e}) — using the plain splitter")
            parser = None
        _parsers[ext] = parser
        return parser


def supports(ext: str) -> bool:
    return _parser_for(ext) is not None


def _text(node, src: bytes, limit: int = 80) -> str:
    return " ".join(src[node.start_byte : node.end_byte].decode("utf-8", "replace").split())[:limit]


def _assigned_function(node):
    """`app.use = function use(fn) {...}` / `exports.x = () => {}` → the assignment node, else None."""
    if node.type != "expression_statement":
        return None
    for c in node.named_children:
        if c.type == "assignment_expression":
            right = c.child_by_field_name("right")
            if right is not None and right.type in FUNCTION_VALUES and c.child_by_field_name("left") is not None:
                return c
    return None


def _is_definition(node) -> bool:
    if node.type in DEFINITION_TYPES:
        return True
    if _assigned_function(node) is not None:
        return True
    if node.type in VARIABLE_DECLARATIONS:
        return any(
            c.type == "variable_declarator" and (v := c.child_by_field_name("value")) is not None and v.type in FUNCTION_VALUES
            for c in node.named_children
        )
    return False


def definition_name(node, src: bytes) -> str | None:
    """The name a definition node defines (function, class, method, struct, impl target, ...)."""
    if node.type == "decorated_definition":
        inner = node.child_by_field_name("definition")
        return definition_name(inner, src) if inner is not None else None
    assigned = _assigned_function(node)
    if assigned is not None:
        return _text(assigned.child_by_field_name("left"), src)
    if node.type in VARIABLE_DECLARATIONS:
        for c in node.named_children:
            if c.type == "variable_declarator":
                v = c.child_by_field_name("value")
                n = c.child_by_field_name("name")
                if v is not None and v.type in FUNCTION_VALUES and n is not None:
                    return _text(n, src)
        return None
    n = node.child_by_field_name("name")
    if n is not None:
        return _text(n, src)
    # C / C++: the name is buried in a chain of declarators (pointer_declarator → function_declarator → identifier)
    d = node.child_by_field_name("declarator")
    for _ in range(8):
        if d is None:
            break
        if d.type in NAME_NODE_TYPES:
            return _text(d, src)
        nxt = d.child_by_field_name("declarator")
        if nxt is None:
            nxt = next((c for c in d.named_children if c.type in NAME_NODE_TYPES), None)
        d = nxt
    # Rust `impl Trait for Type` / `impl Type`
    t = node.child_by_field_name("type")
    if t is not None:
        trait = node.child_by_field_name("trait")
        return f"{_text(trait, src)} for {_text(t, src)}" if trait is not None else _text(t, src)
    # Go `type X struct {...}`
    for c in node.named_children:
        if c.type in ("type_spec", "type_alias"):
            n = c.child_by_field_name("name")
            if n is not None:
                return _text(n, src)
    return None


def _kind(node) -> str:
    t = node.type
    if t == "decorated_definition":
        inner = node.child_by_field_name("definition")
        t = inner.type if inner is not None else t
    for word, kind in (
        ("class", "class"), ("interface", "interface"), ("struct", "struct"), ("enum", "enum"),
        ("trait", "trait"), ("impl", "impl"), ("namespace", "module"), ("module", "module"),
        ("mod_item", "module"), ("type", "type"), ("macro", "macro"), ("record", "record"),
    ):  # fmt: skip
        if word in t:
            return kind
    return "function"


def _label(node, src: bytes) -> str | None:
    name = definition_name(node, src)
    return f"{_kind(node)} {name}" if name else None


def _symbols(nodes, src: bytes) -> list[str]:
    """Names defined inside these nodes (outer first), e.g. a class and its methods."""
    found: list[str] = []

    def walk(node, depth: int) -> None:
        if len(found) >= MAX_SYMBOLS or depth > 4:
            return
        if _is_definition(node):
            name = definition_name(node, src)
            if name and name not in found:
                found.append(name)
        for c in node.named_children:
            walk(c, depth + 1)

    for n in nodes:
        walk(n, 0)
    return found[:MAX_SYMBOLS]


def _is_comment(node) -> bool:
    return "comment" in node.type


def _units(children) -> list[list]:
    """
    Groups children so comments travel with the code they describe:
    a comment on the same line as the previous node stays with it (`x = 1  # note`),
    other comments attach to the next node (docblocks, JSDoc, `// explains the function below`).
    """
    units: list[list] = []
    pending: list = []
    for c in children:
        if _is_comment(c):
            if not pending and units and c.start_point[0] == units[-1][-1].end_point[0]:
                units[-1].append(c)
            else:
                pending.append(c)
            continue
        units.append(pending + [c])
        pending = []
    if pending:
        units.append(pending)
    return units


class _Splitter:
    def __init__(self, src: bytes, max_bytes: int):
        self.src = src
        self.max = max_bytes

    def split(self, node, scope: tuple[str, ...]) -> list[Span]:
        if node.end_byte - node.start_byte <= self.max:
            return [Span(node.start_byte, node.end_byte, scope, [node])]

        inner_scope = scope
        if _is_definition(node):
            label = _label(node, self.src)
            if label:
                inner_scope = scope + (label,)

        if not node.children:  # one giant token (a long string literal) — cut it by lines
            return self.by_lines(node.start_byte, node.end_byte, inner_scope)

        spans: list[Span] = []
        cur: Span | None = None
        for unit in _units(node.children):
            u_start, u_end = unit[0].start_byte, unit[-1].end_byte
            if u_end - u_start > self.max:
                if cur:
                    spans.append(cur)
                    cur = None
                *comments, big = unit
                if _is_comment(big):  # only comments, and too many of them
                    spans.extend(self.by_lines(u_start, u_end, inner_scope))
                    continue
                sub = self.split(big, inner_scope)
                if comments:
                    c_start = comments[0].start_byte
                    if sub and sub[0].end - c_start <= self.max:
                        sub[0] = Span(c_start, sub[0].end, sub[0].scope, comments + sub[0].nodes)
                    else:
                        spans.extend(self.by_lines(c_start, comments[-1].end_byte, inner_scope))
                spans.extend(sub)
            elif cur is not None and u_end - cur.start <= self.max:
                cur.end = u_end
                cur.nodes.extend(unit)
            else:
                if cur:
                    spans.append(cur)
                cur = Span(u_start, u_end, inner_scope, list(unit))
        if cur:
            spans.append(cur)
        return spans

    def by_lines(self, start: int, end: int, scope: tuple[str, ...]) -> list[Span]:
        """Packs whole lines into pieces of at most max bytes; a single over-long line is cut."""
        spans: list[Span] = []
        piece_start = start
        pos = start
        while pos < end:
            nl = self.src.find(b"\n", pos, end)
            line_end = end if nl == -1 else nl + 1
            if line_end - piece_start > self.max and pos > piece_start:
                spans.append(Span(piece_start, pos, scope))
                piece_start = pos
            while line_end - piece_start > self.max:  # one line longer than max
                spans.append(Span(piece_start, piece_start + self.max, scope))
                piece_start += self.max
            pos = line_end
        if piece_start < end:
            spans.append(Span(piece_start, end, scope))
        return spans


def _merge_tiny(spans: list[Span], max_bytes: int) -> list[Span]:
    """
    A lone closing brace, decorator or short preamble is merged into a neighbour, if the result stays near
    max size. The merged piece keeps the neighbour's scope: it holds almost all of the text.
    """
    limit = int(max_bytes * 1.25)
    out: list[Span] = []
    i = 0
    while i < len(spans):
        s = spans[i]
        if s.end - s.start < MIN_CHUNK_BYTES:
            if out and s.end - out[-1].start <= limit:
                out[-1] = Span(out[-1].start, s.end, out[-1].scope, out[-1].nodes + s.nodes)
                i += 1
                continue
            if i + 1 < len(spans) and spans[i + 1].end - s.start <= limit:
                nxt = spans[i + 1]
                spans[i + 1] = Span(s.start, nxt.end, nxt.scope, s.nodes + nxt.nodes)
                i += 1
                continue
        out.append(s)
        i += 1
    return out


def _covers_exactly(src: bytes, spans: list[Span]) -> bool:
    """Every non-whitespace byte of the file is inside exactly one span."""
    pos = 0
    for s in spans:
        if s.start < pos or s.end < s.start:
            return False
        if src[pos : s.start].strip():
            return False
        pos = s.end
    return not src[pos:].strip()


def chunk_code(content: str, ext: str, max_bytes: int) -> list[CodePiece] | None:
    """
    Splits source code along its syntax tree. Returns None when this file can't be split this way
    (no grammar, parse failure, or the coverage check fails) — the caller then uses the plain splitter.
    """
    parser = _parser_for(ext)
    if parser is None:
        return None
    src = content.encode("utf-8")
    try:
        tree = parser.parse(src)
        splitter = _Splitter(src, max_bytes)
        spans = _merge_tiny(splitter.split(tree.root_node, ()), max_bytes)
    except Exception as e:  # noqa: BLE001 — never let one odd file stop indexing
        logger.warning(f"tree-sitter failed on a {ext} file ({e}) — using the plain splitter")
        return None
    if not spans or not _covers_exactly(src, spans):
        logger.warning(f"tree-sitter chunks didn't cover a {ext} file exactly — using the plain splitter")
        return None

    line_starts = [0] + [m.end() for m in re.finditer(b"\n", src)]  # byte offset of each line

    def line_of(offset: int) -> int:
        return bisect_right(line_starts, offset)  # offset 0 → line 1

    pieces: list[CodePiece] = []
    for s in spans:
        raw = src[s.start : s.end]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw) - len(raw.rstrip())
        start, end = s.start + lead, s.end - trail
        if end <= start:
            continue
        pieces.append(
            CodePiece(
                text=src[start:end].decode("utf-8", "replace"),
                start_line=line_of(start),
                end_line=line_of(end - 1),
                scope=s.scope,
                symbols=_symbols(s.nodes, src),
            )
        )
    return pieces
