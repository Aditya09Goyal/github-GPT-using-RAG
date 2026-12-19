import csv
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("eval_script", ROOT / "scripts" / "eval.py")
ev = importlib.util.module_from_spec(_spec)
sys.modules["eval_script"] = ev  # dataclasses look their module up in sys.modules
_spec.loader.exec_module(ev)


def test_rank_metrics():
    retrieved = ["a.py", "b.py", "c.py", "b.py"]
    assert ev.first_hit_rank(retrieved, ["c.py", "z.py"], k=8) == 3
    assert ev.hit_at_k(retrieved, ["c.py"], k=8) == 1.0
    assert ev.hit_at_k(retrieved, ["c.py"], k=2) == 0.0  # outside top-k
    assert ev.reciprocal_rank(retrieved, ["b.py", "c.py"], k=8) == pytest.approx(0.5)
    assert ev.reciprocal_rank(retrieved, ["z.py"], k=8) == 0.0
    assert ev.file_recall(retrieved, ["a.py", "c.py", "z.py", "z.py"], k=8) == pytest.approx(2 / 3)
    assert ev.file_recall(retrieved, [], k=8) == 0.0
    assert ev.mean([]) is None and ev.mean([1, 0, 0.5]) == 0.5


@pytest.mark.parametrize(
    "reply, score",
    [
        ('{"score": 4, "reason": "minor omission"}', 4),
        ('```json\n{"score": 5, "reason": "ok"}\n```', 5),
        ('Thinking... {"note": 1} final: {"score": 2, "reason": "wrong"}', 2),
        ("Score: 3 — partially right", 3),
        ('{"score": 9}', None),
        ("no idea", None),
    ],
)
def test_parse_judge_reply(reply, score):
    assert ev.parse_judge_reply(reply)[0] == score


def test_bundled_questions_file_is_valid():
    sets = ev.load_questions(ev.DEFAULT_QUESTIONS)
    assert sets
    for s in sets:
        assert 20 <= len(s.questions) <= 60
        for q in s.questions:
            assert q.question.strip() and q.reference_answer.strip()
            assert all(not f.startswith("/") for f in q.expected_files)


def test_bundled_ground_truth_files_exist_in_this_repo():
    # the bundled set is about this repository, so every expected file must exist here
    repo_root = ROOT.parent
    for s in ev.load_questions(ev.DEFAULT_QUESTIONS):
        if "github-GPT-using-RAG" in s.repo_url:
            for q in s.questions:
                for f in q.expected_files:
                    assert (repo_root / f).is_file(), f"{q.id}: {f}"


def test_load_questions_rejects_bad_files(tmp_path):
    bad = {"repos": [{"repo_url": "u", "collection_name": "c", "questions": [
        {"id": "x", "question": "q", "expected_files": ["a"]},
        {"id": "x", "question": "q2", "expected_files": ["b"]},
    ]}]}  # fmt: skip
    p = tmp_path / "q.json"
    p.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="Duplicate"):
        ev.load_questions(p)


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")
def test_end_to_end_run_writes_csvs(tmp_path, monkeypatch):
    # real retrieval (fake embedder) + stubbed answer / judge LLMs
    from tests.test_hybrid_search_db import NOISE, TARGETS, FakeEmbeddings
    from app.services import rag_chain, vectorstore
    from sqlalchemy import text

    fake = FakeEmbeddings()
    monkeypatch.setattr(vectorstore, "get_embedding_model", lambda: fake)
    with vectorstore._engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS langchain_pg_embedding, langchain_pg_collection CASCADE"))
    vectorstore._stores.clear()
    vectorstore._hybrid_ready = False
    vectorstore._hybrid_failed_at = 0.0
    vectorstore.add_chunks_to_store(NOISE + TARGETS, "evalrepo")

    monkeypatch.setattr(rag_chain, "get_overview", lambda name: None)
    monkeypatch.setattr(rag_chain, "generate_answer", lambda q, docs, h: f"answer from {docs[0].metadata['source']}")
    monkeypatch.setattr(ev, "make_judge", lambda model, effort, **kw: (lambda q, a, ctx="": (5 if "useAuth" in a else 2, "stub", 1.0)))

    questions = {"repos": [{"repo_url": "https://github.com/x/y", "collection_name": "evalrepo", "questions": [
        {"id": "q1", "question": "Where is useAuth defined?", "expected_files": ["src/hooks/useAuth.ts"], "reference_answer": "r"},
        {"id": "q2", "question": "what is MAX_FILE_BYTES", "expected_files": ["server/config.py"], "reference_answer": "r"},
    ]}]}  # fmt: skip
    qfile = tmp_path / "questions.json"
    qfile.write_text(json.dumps(questions))
    out = tmp_path / "results"

    assert ev.main(["--questions", str(qfile), "--out-dir", str(out), "--mode", "both", "--label", "test"]) == 0
    assert ev.main(["--questions", str(qfile), "--out-dir", str(out), "--mode", "hybrid", "--retrieval-only"]) == 0

    with (out / "summary.csv").open() as f:
        summary = list(csv.DictReader(f))
    assert [r["mode"] for r in summary] == ["vector", "hybrid", "hybrid"]
    hybrid = summary[1]
    assert float(hybrid["hit_at_k"]) == 1.0 and float(hybrid["mrr"]) == 1.0
    assert hybrid["judged"] == "2" and float(hybrid["judge_mean"]) == pytest.approx(3.5)
    assert summary[2]["judged"] == "0" and summary[2]["judge_mean"] == ""

    per_q = sorted(out.glob("*_evalrepo_hybrid.csv"))[0]
    with per_q.open() as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["first_hit_rank"] == "1"
    assert rows[0]["retrieved"].startswith("src/hooks/useAuth.ts#L3-L6")


def test_this_repo_excludes_its_own_answer_key():
    sets = ev.load_questions(ev.DEFAULT_QUESTIONS)
    own = [s for s in sets if "github-GPT-using-RAG" in s.repo_url]
    assert own and own[0].exclude_files == ["backend-v2/eval/questions.json"]
    assert (ROOT.parent / own[0].exclude_files[0]).is_file()
    assert all(not s.exclude_files for s in sets if s not in own)  # other repos are scored as they are


def test_excluding_drops_only_those_files_and_keeps_top_k(monkeypatch):
    from langchain_core.documents import Document

    from app.services import rag_chain

    calls = []

    def fake_retrieve(query, collection_name, top_k=None, **kwargs):
        calls.append(top_k)
        order = ["key.json", "a.py", "key.json", "b.py", "c.py", "d.py", "e.py", "f.py", "g.py", "h.py"]
        return [Document(page_content=p, metadata={"source": p}) for p in order][:top_k]

    monkeypatch.setattr(rag_chain, "retrieve_relevant_chunks", fake_retrieve)
    with ev.excluding(["key.json"]):
        docs = rag_chain.retrieve_relevant_chunks("q", "repo", top_k=6, mode="hybrid")
    assert [d.metadata["source"] for d in docs] == ["a.py", "b.py", "c.py", "d.py", "e.py", "f.py"]
    assert calls == [6 + ev.EXCLUDE_HEADROOM]
    assert rag_chain.retrieve_relevant_chunks is fake_retrieve  # restored afterwards

    with ev.excluding([]):  # nothing to exclude: untouched
        assert rag_chain.retrieve_relevant_chunks is fake_retrieve


# ---------------------------------------------------------------- held-out set

HELDOUT = ROOT / "eval" / "heldout.json"


def test_heldout_set_is_valid_and_separate_from_the_tuning_set():
    held = ev.load_questions(HELDOUT)
    tuned = ev.load_questions(ev.DEFAULT_QUESTIONS)
    assert held
    for s in held:
        assert s.ref, "a held-out repo must be pinned to a tag"
        assert 20 <= len(s.questions) <= 60
        for q in s.questions:
            assert q.question.strip() and q.reference_answer.strip() and q.tags
            assert all(not f.startswith("/") for f in q.expected_files)
    # a repo used while tuning can't be held out, and ids must not collide across the two files
    assert not {s.repo_url for s in held} & {s.repo_url for s in tuned}
    held_ids = {q.id for s in held for q in s.questions}
    assert not held_ids & {q.id for s in tuned for q in s.questions}


# ---------------------------------------------------------------- rate limits, sampling, resume


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("Rate limit reached ... on tokens per minute (TPM): Limit 8000. Please try again in 7.5s. Need more", 7.5),
        ("Please try again in 2m59.56s.", 179.56),
        ("Please try again in 1h2m3s", 3723.0),
        ("please try again in 330ms", 0.33),
        ("Error code: 429 - too many requests", None),
    ],
)
def test_rate_limit_wait_reads_groq_messages(text, seconds):
    assert ev.rate_limit_wait(text) == seconds


def _failing(errors, result="ok"):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        if calls["n"] <= len(errors):
            raise RuntimeError(errors[calls["n"] - 1])
        return result

    return fn, calls


def test_with_retries_waits_out_a_per_minute_limit():
    slept = []
    tpm = "Error code: 429 - Rate limit reached on tokens per minute (TPM). Please try again in 2.5s."
    fn, calls = _failing([tpm, tpm])
    assert ev.with_retries(fn, "answer", sleep=slept.append) == "ok"
    assert calls["n"] == 3 and slept == [3.5, 3.5]  # the time Groq asked for, plus a second


@pytest.mark.parametrize(
    "error",
    [
        "Error code: 429 - Rate limit reached on tokens per day (TPD): Limit 200000. Please try again in 5m10s.",
        "Error code: 429 - Rate limit reached on requests per day (RPD). Please try again in 30s.",
        "Error code: 429 - Rate limit reached. Please try again in 12m0s.",  # too long to wait
    ],
)
def test_with_retries_stops_on_a_limit_that_wont_reset_soon(error):
    slept = []
    fn, calls = _failing([error])
    with pytest.raises(ev.RateLimitStop):
        ev.with_retries(fn, "judge", sleep=slept.append)
    assert calls["n"] == 1 and slept == []


def test_with_retries_backs_off_on_other_errors_then_gives_up():
    slept = []
    fn, calls = _failing(["boom"] * 10)
    with pytest.raises(RuntimeError, match="boom"):
        ev.with_retries(fn, "answer", attempts=3, sleep=slept.append)
    assert calls["n"] == 3 and slept == [2, 4]


def test_sample_questions_is_spread_out_and_deterministic():
    items = list(range(36))
    picked = ev.sample_questions(items, 8)
    assert picked == [0, 4, 9, 13, 18, 22, 27, 31]
    assert picked == ev.sample_questions(items, 8)
    assert ev.sample_questions(items, 0) == items and ev.sample_questions(items, 50) == items
    assert len(set(ev.sample_questions(items, 36))) == 36


def test_stopped_run_resumes_without_repeating_questions(tmp_path, monkeypatch):
    from langchain_core.documents import Document

    from app.core.config import settings
    from app.services import rag_chain, vectorstore

    docs = [Document(page_content="code", metadata={"source": "a.py", "start_line": 1, "end_line": 9})]
    asked = []
    quota = {"left": 2}  # the "daily limit" allows two answers, then resets for the resumed run

    def fake_answer(question, docs, history):
        if quota["left"] == 0:
            raise RuntimeError("Error code: 429 - Rate limit reached on tokens per day (TPD). Please try again in 41m.")
        quota["left"] -= 1
        asked.append(question)
        return "answer"

    monkeypatch.setattr(vectorstore, "collection_exists", lambda name: True)
    monkeypatch.setattr(rag_chain, "prepare_context", lambda q, c, h, **kw: ([], docs))
    monkeypatch.setattr(rag_chain, "generate_answer", fake_answer)
    monkeypatch.setattr(ev, "make_judge", lambda model, effort, **kw: (lambda q, a, ctx="": (4, "stub", 1.0)))
    fallbacks_before = settings.llm_fallback_models

    questions = {"repos": [{"repo_url": "https://github.com/x/y", "collection_name": "repo", "questions": [
        {"id": f"q{i}", "question": f"question {i}?", "expected_files": ["a.py"], "reference_answer": "r"}
        for i in range(1, 5)
    ]}]}  # fmt: skip
    qfile = tmp_path / "questions.json"
    qfile.write_text(json.dumps(questions))
    out = tmp_path / "results"
    args = ["--questions", str(qfile), "--out-dir", str(out), "--mode", "hybrid"]

    assert ev.main(args) == 3  # stopped by the daily limit after two questions
    assert settings.llm_fallback_models == fallbacks_before  # settings restored after the run
    per_q = list(out.glob("*_repo_hybrid.csv"))
    assert len(per_q) == 1
    run_id = per_q[0].name.split("_")[0]
    with per_q[0].open(encoding="utf-8") as f:
        assert [r["question_id"] for r in csv.DictReader(f)] == ["q1", "q2"]

    quota["left"] = 10
    assert ev.main(args + ["--resume", run_id]) == 0
    assert asked == ["question 1?", "question 2?", "question 3?", "question 4?"]  # none asked twice
    with per_q[0].open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["question_id"] for r in rows] == ["q1", "q2", "q3", "q4"]
    with (out / "summary.csv").open(encoding="utf-8") as f:
        summary = list(csv.DictReader(f))
    assert [r["label"] for r in summary] == [" (partial)", ""]
    assert [r["judged"] for r in summary] == ["2", "4"] and float(summary[1]["judge_correct_rate"]) == 1.0
    assert summary[1]["answer_model"] == settings.llm_model  # pinned: no fallback model in the mix

    assert ev.main(args + ["--resume", "not-a-run"]) == 2


def test_eval_pins_the_answer_model_while_it_runs(monkeypatch):
    from app.core.config import settings
    from app.services import rag_chain

    seen = {}

    def fake_run(args):
        seen["fallbacks"] = rag_chain.fallback_models()
        seen["extra"] = settings.fallback_llm_model
        return 0

    monkeypatch.setattr(settings, "llm_fallback_models", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "fallback_llm_model", "some/other-model")
    monkeypatch.setattr(ev, "_run", fake_run)
    assert ev.main(["--retrieval-only"]) == 0
    assert seen == {"fallbacks": [], "extra": None}
    assert settings.llm_fallback_models == "openai/gpt-oss-20b" and settings.fallback_llm_model == "some/other-model"

    assert ev.main(["--retrieval-only", "--allow-fallback"]) == 0
    assert seen["fallbacks"] == ["openai/gpt-oss-20b"]
