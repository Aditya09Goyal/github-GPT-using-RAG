"""
Unit tests for the retrieval pipeline pieces (no database, no network, no model downloads):
query routing, compact overview, syntax-tree chunking, notebooks, reranking, LLM fallbacks,
git clone commands and collection naming.
"""

import json
from pathlib import Path

import pytest
from langchain_core.documents import Document

from app.core.config import settings
from app.services import code_chunker, reranker
from app.services.chunker import chunk_file, header, notebook_to_text
from app.services.github_loader import clone_commands
from app.services.indexer import collection_name_for
from app.services.overview import COMPACT_README_CHARS, compact_overview
from app.services.query_router import classify, route_for

# ------------------------------------------------------------------ query routing


@pytest.mark.parametrize(
    "question, kind",
    [
        ("What does `useAuth` return?", "symbol"),
        ("Where is MAX_FILE_BYTES used?", "symbol"),
        ("What does getUserById do?", "symbol"),
        ("Explain app/core/auth.py", "symbol"),
        ("What is settings.database_url?", "symbol"),
        ("Who calls build_overview()?", "symbol"),
        ("Which env variable sets the PORT?", "symbol"),
        ("What is the architecture of this project?", "architecture"),
        ("What's the tech stack?", "architecture"),
        ("Who are the contributors?", "architecture"),
        ("What does this repo do?", "architecture"),
        ("How does login work?", "concept"),
        ("How are errors handled, e.g. when the database is down?", "concept"),
        ("Why is the HTTP client retried?", "concept"),
    ],
)
def test_classify(question, kind):
    assert classify(question) == kind


def test_route_sizes(monkeypatch):
    monkeypatch.setattr(settings, "retriever_top_k", 8)
    monkeypatch.setattr(settings, "top_k_symbol", 6)
    assert route_for("Where is `foo_bar` defined?").top_k == 6
    assert route_for("Where is `foo_bar` defined?", top_k=4).top_k == 4  # never more than asked for
    r = route_for("Describe the folder structure")
    assert r.kind == "architecture" and r.full_overview and r.top_k == 8
    assert route_for("How does caching work?", top_k=12).top_k == 12


# ------------------------------------------------------------------ overview


def _overview(n_src=40, readme_len=2000):
    files = [f"src/m{i}.py" for i in range(n_src)] + ["tests/test_a.py", "README.md", "setup.py"]
    lines = [
        "REPOSITORY OVERVIEW: foo/bar",
        "URL: https://github.com/foo/bar",
        "Description: A thing",
        f"Files ({len(files) + 5}):",
        *[f"- {p}" for p in sorted(files)],
        "- … and 5 more",
        "README (start):\n" + "r" * readme_len,
    ]
    return "\n".join(lines)


def test_compact_overview_summarises_files_and_shortens_readme():
    full = _overview()
    compact = compact_overview(full)
    assert "Description: A thing" in compact
    assert "Files: 48 · Top-level folders: src/ (40 files), tests/ (1 files) · Root files: README.md, setup.py" in compact
    assert "- src/m1.py" not in compact
    readme = compact.split("README (start):\n", 1)[1]
    assert readme == "r" * COMPACT_README_CHARS + " …"
    assert len(compact) < len(full) / 3


def test_compact_overview_leaves_text_without_file_list_alone():
    text = "REPOSITORY OVERVIEW: foo/bar\nURL: u\nOwner: foo"
    assert compact_overview(text) == text


# ------------------------------------------------------------------ syntax-tree chunking

PY = '''"""Module docstring."""
import os


def helper(x):
    """Doubles x."""
    return x * 2


class Big:
    """A class that is too big for one chunk."""

''' + "\n".join(
    f'''    def method_{i}(self, value):
        """Method number {i} does a few things with the value."""
        result = helper(value) + {i}
        if result > 100:
            return result - {i}
        return result
''' for i in range(12)
) + '''

CONSTANT = 3
'''


def _check_pieces(src: str, pieces):
    lines = src.split("\n")
    previous_end = 0
    for p in pieces:
        assert 1 <= p.start_line <= p.end_line
        assert p.start_line > previous_end  # in order, no overlap
        previous_end = p.end_line
        assert p.text == "\n".join(lines[p.start_line - 1 : p.end_line]).strip()
    covered = "".join(p.text for p in pieces)
    assert "".join(src.split()) == "".join(covered.split())  # nothing lost


def test_python_is_cut_along_definitions():
    pieces = code_chunker.chunk_code(PY, ".py", 1000)
    assert pieces is not None and len(pieces) >= 3  # whole methods are packed together up to the size limit
    _check_pieces(PY, pieces)
    assert all(len(p.text.encode()) <= 1000 * 1.25 for p in pieces)
    # methods cut out of the big class keep the class as their scope
    in_class = [p for p in pieces if p.scope == ("class Big",)]
    assert in_class and any("method_5" in p.symbols for p in in_class)
    # no method is split across two chunks
    for i in range(12):
        holders = [p for p in pieces if f"def method_{i}(" in p.text]
        assert len(holders) == 1 and f"return result - {i}" in holders[0].text
    assert any("helper" in p.symbols for p in pieces)


JS = """const express = require('express');

app.use = function use(fn) {
  var offset = 0;
  var path = '/';
  return this;
};

exports.handler = async (req, res) => {
  res.send('ok');
};

class Router {
  get(path) { return path; }
}
"""


def test_javascript_assigned_functions_are_named():
    pieces = code_chunker.chunk_code(JS, ".js", 1000)
    assert pieces is not None
    _check_pieces(JS, pieces)
    symbols = {s for p in pieces for s in p.symbols}
    assert {"app.use", "exports.handler", "Router"} <= symbols


@pytest.mark.parametrize("ext", [".ts", ".tsx", ".go", ".rs", ".java", ".c", ".cpp", ".cs", ".rb", ".php"])
def test_grammars_load(ext):
    assert code_chunker.supports(ext)


def test_unknown_language_falls_back():
    assert code_chunker.chunk_code("just some text", ".txt", 1000) is None


def test_chunk_file_headers_and_metadata(tmp_path: Path):
    (tmp_path / "pkg").mkdir()
    f = tmp_path / "pkg" / "mod.py"
    f.write_text(PY, encoding="utf-8")
    chunks = chunk_file(f, tmp_path)
    assert chunks and all(c.text.startswith("File: pkg/mod.py") for c in chunks)
    assert len({c.file_hash for c in chunks}) == 1 and len(chunks[0].file_hash) == 64
    method = next(c for c in chunks if "def method_3(" in c.text)
    assert method.text.startswith("File: pkg/mod.py · in class Big\n") and method.scope == "class Big"
    assert header("a.py", ("class A", "function f")) == "File: a.py · in class A > function f"


# ------------------------------------------------------------------ notebooks

NOTEBOOK = {
    "metadata": {"kernelspec": {"language": "python"}},
    "cells": [
        {"cell_type": "markdown", "source": ["# Training\n", "We train the model here."]},
        {"cell_type": "code", "source": ["def train(model):\n", "    return model.fit()\n"],
         "outputs": [{"output_type": "stream", "text": ["SECRET_OUTPUT_TEXT"]}]},
        {"cell_type": "code", "source": []},
    ],
}  # fmt: skip


def test_notebook_to_text_keeps_cells_drops_outputs():
    text, is_python = notebook_to_text(json.dumps(NOTEBOOK))
    assert is_python
    assert "# %% [markdown]\n# # Training\n# We train the model here." in text
    assert "# %%\ndef train(model):\n    return model.fit()" in text
    assert "SECRET_OUTPUT_TEXT" not in text
    assert notebook_to_text("not json") is None and notebook_to_text("[1, 2]") is None


def test_notebook_chunks_have_no_line_numbers(tmp_path: Path):
    f = tmp_path / "train.ipynb"
    f.write_text(json.dumps(NOTEBOOK), encoding="utf-8")
    chunks = chunk_file(f, tmp_path)
    assert chunks and all(c.start_line is None and c.end_line is None for c in chunks)
    assert any("train" in c.symbols for c in chunks)


# ------------------------------------------------------------------ reranker


class _LengthScorer:
    def rerank(self, query, texts, batch_size=8):
        return [float(len(t)) for t in texts]


def _docs():
    return [Document(page_content="x" * n, metadata={"source": f"f{n}.py"}) for n in (3, 10, 1, 7)]


def test_rerank_orders_by_cross_encoder_score(monkeypatch):
    monkeypatch.setattr(reranker, "get_reranker", lambda: _LengthScorer())
    out = reranker.rerank("q", _docs(), top_k=2)
    assert [d.metadata["source"] for d in out] == ["f10.py", "f7.py"]
    assert out[0].metadata["retrieval"] == {"rerank_score": 10.0, "fused_rank": 2}


def test_rerank_keeps_fused_order_when_off_or_broken(monkeypatch):
    monkeypatch.setattr(reranker, "get_reranker", lambda: None)
    assert [d.metadata["source"] for d in reranker.rerank("q", _docs(), 3)] == ["f3.py", "f10.py", "f1.py"]

    class Broken:
        def rerank(self, *a, **k):
            raise RuntimeError("onnx exploded")

    monkeypatch.setattr(reranker, "get_reranker", lambda: Broken())
    assert [d.metadata["source"] for d in reranker.rerank("q", _docs(), 2)] == ["f3.py", "f10.py"]


def test_reranker_disabled_by_config():
    assert settings.reranker_model == ""  # conftest
    assert reranker.get_reranker() is None and not reranker.enabled()


def test_retriever_fetches_more_candidates_when_reranking(monkeypatch):
    from app.services import retriever

    seen = {}

    def fake_search(collection, query, ts_query, k, **weights):
        seen["k"] = k
        return [Document(page_content=f"chunk {i}", metadata={"source": f"f{i}.py"}) for i in range(k)]

    monkeypatch.setattr(retriever, "hybrid_search", fake_search)
    monkeypatch.setattr(retriever, "similarity_search", lambda c, q, k: fake_search(c, q, None, k))
    monkeypatch.setattr(retriever.reranker, "get_reranker", lambda: _LengthScorer())
    monkeypatch.setattr(retriever.reranker, "enabled", lambda: True)
    monkeypatch.setattr(settings, "rerank_candidates", 20)
    out = retriever.retrieve_relevant_chunks("how does x work", "c", top_k=5, rerank=True)
    assert seen["k"] >= 20 and len(out) == 5
    out = retriever.retrieve_relevant_chunks("how does x work", "c", top_k=5, rerank=False)
    assert seen["k"] == 5 and len(out) == 5


# ------------------------------------------------------------------ test files / changelogs rank lower


@pytest.mark.parametrize(
    "path, kind",
    [
        ("test/res.send.js", "test"),
        ("tests/test_api.py", "test"),
        ("src/__tests__/App.test.tsx", "test"),
        ("pkg/server_test.go", "test"),
        ("spec/models/user_spec.rb", "test"),
        ("web/button.spec.ts", "test"),
        ("test_utils.py", "test"),
        ("History.md", "log"),
        ("CHANGELOG.md", "log"),
        ("docs/changes.rst", "log"),
        ("NEWS", "log"),
        # real code, even with "test" in the name
        ("lib/response.js", "code"),
        ("src/flask/testing.py", "code"),
        ("app/contest.py", "code"),
        ("src/latest_news.py", "code"),
        ("lib/history_api.js", "code"),
    ],
)
def test_file_weight_classifies_paths(path, kind):
    from app.services.vectorstore import file_weight

    assert file_weight(path, 0.3, 0.6) == {"test": 0.3, "log": 0.6, "code": 1.0}[kind]


@pytest.mark.parametrize(
    "question, tests_kept, changes_kept",
    [
        ("How does res.send handle ETags?", False, False),
        ("How does test_cli_runner work?", True, False),
        ("Which unit tests cover login?", True, False),
        ("What changed in version 5?", False, True),
        ("Is this function deprecated?", False, True),
        ("How is the latest release built?", False, True),
        ("Explain the contest module", False, False),  # "contest" is not "test"
    ],
)
def test_questions_about_tests_or_changes_keep_full_weight(monkeypatch, question, tests_kept, changes_kept):
    from app.services import retriever

    monkeypatch.setattr(settings, "test_file_weight", 0.5)
    monkeypatch.setattr(settings, "changelog_weight", 0.4)
    assert retriever.file_weights(question) == (1.0 if tests_kept else 0.5, 1.0 if changes_kept else 0.4)


def test_retriever_passes_the_weights_to_search_and_reranker(monkeypatch):
    from app.services import retriever

    seen = {}

    def fake_search(collection, query, ts_query, k, **weights):
        seen.update(weights)
        paths = ["test/a.js", "lib/a.js", "History.md", "lib/b.js"]
        return [Document(page_content="same", metadata={"source": p}) for p in paths]

    class SameScore:
        def rerank(self, query, texts, batch_size=8):
            return [2.0] * len(texts)

    monkeypatch.setattr(retriever, "hybrid_search", fake_search)
    monkeypatch.setattr(retriever.reranker, "get_reranker", lambda: SameScore())
    monkeypatch.setattr(retriever.reranker, "enabled", lambda: True)
    monkeypatch.setattr(settings, "test_file_weight", 0.5)
    monkeypatch.setattr(settings, "changelog_weight", 0.5)
    out = retriever.retrieve_relevant_chunks("how does a work", "c", top_k=4, rerank=True)
    assert seen == {"test_weight": 0.5, "changelog_weight": 0.5}
    # equal cross-encoder scores: real code first, then the weighted files (stable order)
    assert [d.metadata["source"] for d in out] == ["lib/a.js", "lib/b.js", "test/a.js", "History.md"]
    out = retriever.retrieve_relevant_chunks("which tests cover a", "c", top_k=4, rerank=True)
    assert seen["test_weight"] == 1.0
    assert [d.metadata["source"] for d in out][:3] == ["test/a.js", "lib/a.js", "lib/b.js"]


def test_rerank_without_weights_is_unchanged(monkeypatch):
    monkeypatch.setattr(reranker, "get_reranker", lambda: _LengthScorer())
    plain = reranker.rerank("q", _docs(), top_k=4)
    same = reranker.rerank("q", _docs(), top_k=4, weight=lambda path: 1.0)
    assert [d.metadata["source"] for d in plain] == [d.metadata["source"] for d in same]


# ------------------------------------------------------------------ LLM fallbacks


def test_fallback_chain(monkeypatch):
    from langchain_core.runnables import RunnableWithFallbacks
    from langchain_groq import ChatGroq
    from langchain_openai import ChatOpenAI

    from app.services import rag_chain

    monkeypatch.setattr(settings, "llm_model", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "llm_fallback_models", " openai/gpt-oss-20b, openai/gpt-oss-120b ,qwen/qwen3-32b,openai/gpt-oss-20b")
    assert rag_chain.fallback_models() == ["openai/gpt-oss-20b", "qwen/qwen3-32b"]
    llm = rag_chain.build_llm()
    assert isinstance(llm, RunnableWithFallbacks)
    assert [m.model_name for m in llm.fallbacks] == ["openai/gpt-oss-20b", "qwen/qwen3-32b"]
    assert llm.runnable.max_retries == 1

    monkeypatch.setattr(settings, "fallback_llm_base_url", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(settings, "fallback_llm_api_key", "sk-test")
    monkeypatch.setattr(settings, "fallback_llm_model", "meta-llama/llama-3.3-70b-instruct")
    llm = rag_chain.build_llm()
    assert isinstance(llm.fallbacks[-1], ChatOpenAI) and len(llm.fallbacks) == 3

    monkeypatch.setattr(settings, "llm_fallback_models", "")
    monkeypatch.setattr(settings, "fallback_llm_base_url", None)
    assert isinstance(rag_chain.build_llm(), ChatGroq)


# ------------------------------------------------------------------ git + naming


def test_clone_commands():
    dest = Path("/tmp/x")
    url = "https://github.com/foo/bar"
    assert clone_commands(url, dest, None) == [
        ["clone", "--depth", "1", "--single-branch", "--no-tags", "--", url, str(dest)]
    ]
    (cmd,) = clone_commands(url, dest, "v1.2.3")
    assert cmd[cmd.index("--branch") + 1] == "v1.2.3" and cmd.index("--branch") < cmd.index("--")
    sha = "0123456789abcdef0123456789abcdef01234567"
    init, fetch, checkout = clone_commands(url, dest, sha)
    assert init[0] == "init" and fetch[-2:] == [url, sha] and "--" in fetch and checkout[-1] == "FETCH_HEAD"


def test_collection_names():
    plain = collection_name_for("https://github.com/Foo/Bar-Baz")
    assert plain == collection_name_for("https://github.com/foo/bar-baz.git")
    assert plain.startswith("foo-bar-baz-") and len(plain) == len("foo-bar-baz-") + 8
    tagged = collection_name_for("https://github.com/foo/bar-baz", "v2.0")
    assert tagged.startswith("foo-bar-baz-v2-0-") and tagged != plain
    assert collection_name_for("https://github.com/foo/bar-baz", "V2.0") != tagged  # refs are case-sensitive


def test_reranker_is_auto_off_when_indexing_shares_the_process(monkeypatch):
    monkeypatch.setattr(settings, "reranker_model", "Xenova/ms-marco-MiniLM-L-6-v2")
    monkeypatch.setattr(settings, "reranker_enabled", None)
    monkeypatch.setattr(settings, "run_indexer_in_api", True)
    assert not reranker.enabled()  # API + indexing + reranker don't fit in 512 MB
    monkeypatch.setattr(settings, "run_indexer_in_api", False)
    assert reranker.enabled()  # separate worker: the API process has room for it
    monkeypatch.setattr(settings, "reranker_enabled", False)
    assert not reranker.enabled()
    monkeypatch.setattr(settings, "reranker_enabled", True)
    monkeypatch.setattr(settings, "run_indexer_in_api", True)
    assert reranker.enabled()  # forced on (1 GB+ instances)
    monkeypatch.setattr(settings, "reranker_model", "")
    assert not reranker.enabled()
