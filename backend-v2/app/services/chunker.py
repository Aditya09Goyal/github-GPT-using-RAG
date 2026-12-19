import hashlib
import json
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

from app.core.config import settings
from app.core.logging import get_logger
from app.services import code_chunker

logger = get_logger(__name__)

# Bump when chunk boundaries or chunk text change: repos indexed with another version are fully
# re-indexed (their old chunks can't be reused by incremental re-indexing).
#   1 = character splitter (before tree-sitter)
#   2 = tree-sitter chunks with scope header, file hashes, notebooks
CHUNKER_VERSION = 2

MAX_NOTEBOOK_TEXT = 300_000  # characters of cell text kept from one notebook


@dataclass
class Chunk:
    """
    A single chunk of text, plus metadata about where it came from.
    Metadata matters a lot later — it's how we tell the user *which file*
    an answer was pulled from.
    """

    text: str
    source_path: str
    chunk_index: int
    # 1-based, inclusive line range of the chunk in the original file (None for synthetic chunks
    # like the repo overview, notebooks, or if the piece couldn't be located in the file).
    start_line: int | None = None
    end_line: int | None = None
    file_hash: str | None = None  # sha256 of the whole file — lets re-indexing skip unchanged files
    scope: str | None = None  # e.g. "class Flask > function wsgi_app"
    symbols: list[str] = field(default_factory=list)  # names defined in this chunk


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_file_safely(path: Path) -> str | None:
    """
    Reads a file as text. Returns None (instead of crashing) if the file
    can't be decoded as text — some repo files are secretly binary despite
    having an allowed extension, or use unusual encodings.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as e:
        logger.warning(f"Skipping unreadable file {path}: {e}")
        return None


def notebook_to_text(raw: str) -> tuple[str, bool] | None:
    """
    A Jupyter notebook as plain text: code cells as code, markdown cells as comments,
    outputs dropped. Returns (text, is_python) or None if it isn't a valid notebook.
    """
    try:
        nb = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return None
    meta = nb.get("metadata") or {}
    lang = ((meta.get("kernelspec") or {}).get("language") or (meta.get("language_info") or {}).get("name") or "python")
    is_python = str(lang).lower() == "python"
    comment = "#" if is_python else "//"

    parts: list[str] = []
    for cell in nb["cells"]:
        if not isinstance(cell, dict):
            continue
        src = cell.get("source", "")
        text = "".join(src) if isinstance(src, list) else str(src)
        if not text.strip():
            continue
        if cell.get("cell_type") == "markdown":
            parts.append(f"{comment} %% [markdown]\n" + "\n".join(f"{comment} {line}".rstrip() for line in text.splitlines()))
        elif cell.get("cell_type") == "code":
            parts.append(f"{comment} %%\n{text.rstrip()}")
    return "\n\n".join(parts)[:MAX_NOTEBOOK_TEXT], is_python


# Code-aware splitting for languages without a tree-sitter grammar (and the fallback for all):
# cut at class / function boundaries instead of in the middle of them.
LANGUAGE_BY_EXT = {
    ".py": Language.PYTHON,
    ".js": Language.JS,
    ".jsx": Language.JS,
    ".ts": Language.TS,
    ".tsx": Language.TS,
    ".java": Language.JAVA,
    ".go": Language.GO,
    ".rs": Language.RUST,
    ".c": Language.C,
    ".h": Language.C,
    ".cpp": Language.CPP,
    ".hpp": Language.CPP,
    ".cs": Language.CSHARP,
    ".kt": Language.KOTLIN,
    ".php": Language.PHP,
    ".rb": Language.RUBY,
    ".swift": Language.SWIFT,
    ".scala": Language.SCALA,
    ".lua": Language.LUA,
    ".md": Language.MARKDOWN,
    ".html": Language.HTML,
    # single-file components: <template> / <script> / <style> blocks split like HTML
    ".vue": Language.HTML,
    ".svelte": Language.HTML,
    # Dart reads close enough to Java for splitting (class / void / final at line starts)
    ".dart": Language.JAVA,
}

_splitters: dict = {}


def _splitter_for(ext: str) -> RecursiveCharacterTextSplitter:
    lang = LANGUAGE_BY_EXT.get(ext.lower())
    if lang not in _splitters:
        if lang is None:
            _splitters[lang] = RecursiveCharacterTextSplitter(
                chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap
            )
        else:
            _splitters[lang] = RecursiveCharacterTextSplitter.from_language(
                lang,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
            )
    return _splitters[lang]


def locate_pieces(content: str, pieces: list[str], overlap: int) -> list[tuple[int, int] | None]:
    """
    Finds the (start_line, end_line) of each split piece in the original file, 1-based and inclusive.
    The splitter only strips whitespace from its pieces, so each one is an exact substring of the file,
    and pieces come out in file order. Searching forward from (previous end - overlap) keeps repeated
    code (e.g. identical boilerplate blocks) mapped to the right occurrence.
    """
    line_starts = [0] + [m.end() for m in re.finditer("\n", content)]

    def line_of(offset: int) -> int:
        return bisect_right(line_starts, offset)  # offset 0 → line 1

    ranges: list[tuple[int, int] | None] = []
    prev_start, prev_end = -1, 0
    for piece in pieces:
        if not piece:
            ranges.append(None)
            continue
        pos = -1
        # 1) where the next piece should start, 2) anywhere after the previous piece, 3) anywhere
        for start in (max(prev_start + 1, prev_end - overlap), prev_start + 1, 0):
            pos = content.find(piece, max(start, 0))
            if pos != -1:
                break
        if pos == -1:
            ranges.append(None)
            continue
        end = pos + len(piece)
        ranges.append((line_of(pos), line_of(end - 1)))
        prev_start, prev_end = pos, end
    return ranges


def header(relative_path: str, scope: tuple[str, ...] | str | None) -> str:
    """
    First line of every chunk. The path makes questions that name a file match its chunks; the scope
    ("class Flask > function wsgi_app") gives a method cut out of a big class its context back.
    """
    if isinstance(scope, tuple):
        scope = " > ".join(scope)
    return f"File: {relative_path}" + (f" · in {scope}" if scope else "")


def split_text_pieces(content: str, ext: str, with_lines: bool = True) -> list[tuple[str, int | None, int | None]]:
    """The plain (character) splitter: [(text, start_line, end_line)]."""
    pieces = _splitter_for(ext).split_text(content)
    if not with_lines:
        return [(p, None, None) for p in pieces]
    ranges = locate_pieces(content, pieces, settings.chunk_overlap)
    return [(p, r[0] if r else None, r[1] if r else None) for p, r in zip(pieces, ranges)]


def chunk_file(path: Path, repo_root: Path) -> list[Chunk]:
    """Chunks for one file (empty list for unreadable / empty files)."""
    content = read_file_safely(path)
    if content is None or not content.strip():
        return []
    relative_path = path.relative_to(repo_root).as_posix()
    digest = file_hash(path)
    ext = path.suffix.lower()

    with_lines = True
    if ext == ".ipynb":
        converted = notebook_to_text(content)
        if converted is None:
            return []
        content, is_python = converted
        ext = ".py" if is_python else ".txt"
        with_lines = False  # lines of the converted text aren't lines of the .ipynb file
        if not content.strip():
            return []

    chunks: list[Chunk] = []
    code = code_chunker.chunk_code(content, ext, settings.chunk_size)
    if code is not None:
        for i, piece in enumerate(code):
            chunks.append(
                Chunk(
                    text=f"{header(relative_path, piece.scope)}\n{piece.text}",
                    source_path=relative_path,
                    chunk_index=i,
                    start_line=piece.start_line if with_lines else None,
                    end_line=piece.end_line if with_lines else None,
                    file_hash=digest,
                    scope=" > ".join(piece.scope) or None,
                    symbols=piece.symbols,
                )
            )
        return chunks

    for i, (piece, start, end) in enumerate(split_text_pieces(content, ext, with_lines)):
        chunks.append(
            Chunk(
                text=f"{header(relative_path, None)}\n{piece}",
                source_path=relative_path,
                chunk_index=i,
                start_line=start,
                end_line=end,
                file_hash=digest,
            )
        )
    return chunks


def chunk_files(file_paths: list[Path], repo_root: Path) -> list[Chunk]:
    """
    Reads each file and splits it into chunks: along the syntax tree for languages tree-sitter knows
    (functions and classes stay whole), with the code-aware character splitter for everything else.
    Each chunk starts with a "File: path" header line and records the line range it covers, so
    answers can cite e.g. auth.py · L12–40.
    Stops early once max_chunks is passed — the caller rejects such repos.
    """
    all_chunks: list[Chunk] = []
    for path in file_paths:
        all_chunks.extend(chunk_file(path, repo_root))
        if len(all_chunks) > settings.max_chunks:
            break
    logger.info(f"Created {len(all_chunks)} chunks from {len(file_paths)} files")
    return all_chunks
