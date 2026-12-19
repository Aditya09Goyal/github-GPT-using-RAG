from langchain_core.documents import Document

import pytest

from app.services import rag_chain
from app.services.rag_chain import (
    CitationStreamFixer,
    cited_docs,
    cited_numbers,
    format_context,
    normalize_citations,
    _trim_history,
)
from app.schemas.chat import ChatTurn


def doc(path, start=None, end=None):
    meta = {"source": path}
    if start is not None:
        meta.update(start_line=start, end_line=end)
    return Document(page_content=f"code of {path}", metadata=meta)


OVERVIEW = Document(page_content="overview", metadata={"source": "__overview__"})
DOCS = [OVERVIEW, doc("app/auth.py", 12, 40), doc("app/db.py", 1, 20), doc("README.md")]


def test_code_chunks_are_numbered_and_overview_is_not():
    ctx = format_context(DOCS)
    assert "[1] [Source: app/auth.py · L12-40]" in ctx
    assert "[3] [Source: README.md]" in ctx
    assert "[Repository overview]" in ctx


def test_reads_all_marker_styles():
    assert cited_numbers("auth [1]. db [2][3].") == {1, 2, 3}
    assert cited_numbers("both [1, 3]") == {1, 3}


def test_ignores_brackets_inside_code():
    assert cited_numbers("use `items[2]` here\n```py\nx = arr[3]\n```") == set()


def test_keeps_only_cited_chunks():
    used = cited_docs("Tokens are checked in current_user [1].", DOCS)
    assert [d.metadata["source"] for d in used] == ["app/auth.py"]


def test_falls_back_to_all_when_nothing_valid_is_cited():
    for answer in ["no markers at all", "made-up number [9]"]:
        assert len(cited_docs(answer, DOCS)) == 3


def test_old_markers_are_removed_from_history():
    turns = _trim_history(
        [ChatTurn(role="assistant", content="It is in auth.py [1][2].")]
    )
    assert "[1]" not in turns[0].content


# ------------------------------------------------------- gpt-oss's own citation style


@pytest.mark.parametrize(
    "raw, clean",
    [
        ("sections 【1†L102-L115】 【5†L31-L52】.", "sections [1] [5]."),
        ("in auth.py【2】.", "in auth.py[2]."),
        ("see 【4:0†source】", "see [4]"),
        ("see 【 3 † L7 】", "see [3]"),
        ("see [1†L5-L9] too", "see [1] too"),
        ("a 【source】 b", "a  b"),
        # untouched: normal markers, code, links, a bracket that never closes
        ("auth [1][3], arr[2], [docs](https://github.com/x)", "auth [1][3], arr[2], [docs](https://github.com/x)"),
        ("an open 【 bracket", "an open 【 bracket"),
    ],
)
def test_native_markers_become_plain_numbers(raw, clean):
    assert normalize_citations(raw) == clean


def test_native_markers_now_pick_the_right_sources():
    answer = normalize_citations("Tokens are checked in current_user 【1†L12-L40】.")
    assert [d.metadata["source"] for d in cited_docs(answer, DOCS)] == ["app/auth.py"]


def stream(pieces):
    fixer = CitationStreamFixer()
    out = [fixer.feed(p) for p in pieces] + [fixer.flush()]
    return out


def test_stream_fixer_handles_markers_split_across_pieces():
    raw = "Backend is Node 【1†L102-L115】 and DB 【5†L31-L52】.\nDone [2]."
    clean = "Backend is Node [1] and DB [5].\nDone [2]."
    assert "".join(stream(list(raw))) == clean  # worst case: one character at a time
    assert "".join(stream(["Backend is Node 【1", "†L102-", "L115】 and DB 【5†L31-L52】.\nDone [2", "]."])) == clean


def test_stream_fixer_passes_ordinary_text_straight_through():
    out = stream(["Hello ", "world, ", "x = arr[2] ok"])
    assert out[:3] == ["Hello ", "world, ", "x = arr[2] ok"]  # nothing held back
    assert out[-1] == ""


def test_stream_fixer_releases_a_bracket_that_never_closes():
    assert "".join(stream(["a [ b", " c d"])) == "a [ b c d"
    assert "".join(stream(["see 【", "x" * 100])) == "see 【" + "x" * 100  # too long to be a marker
    assert "".join(stream(["line [", "\nnext"])) == "line [\nnext"


def test_stream_answer_sends_clean_text_and_cited_sources(monkeypatch):
    class FakeChain:
        def stream(self, _inputs):
            yield from ["Checked in current_user 【", "1†L12", "-L40】."]

    monkeypatch.setattr(rag_chain, "prepare_context", lambda q, c, h: ([], DOCS))
    monkeypatch.setattr(rag_chain, "_answer_chain", lambda: FakeChain())
    events = list(rag_chain.stream_answer("where?", "repo"))
    text = "".join(e["content"] for e in events if e["type"] == "token")
    assert text == "Checked in current_user [1]."
    assert events[-1]["type"] == "sources" and events[-1]["sources"] == ["app/auth.py"]


def test_native_markers_are_removed_from_history_too():
    turns = _trim_history([ChatTurn(role="assistant", content="It is in auth.py 【1†L5-L9】.")])
    assert "【" not in turns[0].content and "[1]" not in turns[0].content
