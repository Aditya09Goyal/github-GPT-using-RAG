"""
Retrieval + answer evaluation for the RAG pipeline.

Runs every question in eval/questions.json through the REAL pipeline (rag_chain.prepare_context →
generate_answer — the same code the /chat endpoints use) and measures:
  - Hit@1 / Hit@5    a chunk from an expected file is ranked first / in the top 5 (= Recall@5)  (retrieval)
  - Hit@k            ... in everything retrieved (up to k)                                       (retrieval)
  - MRR              1 / rank of the first chunk from an expected file                           (retrieval)
  - File recall@k    share of the expected files found in the top k                             (retrieval)
  - Judge score      1-5 from an LLM judge comparing the answer with the reference answer
                     (correct = score >= 4)                                                      (generation)
  - Faithfulness     share of the answer's factual claims that the RETRIEVED code supports
                     (same judge call; catches answers that are right but not grounded)          (generation)
Results are also broken down by question tag and by route (symbol / concept / architecture).

The question sets pin each repo to a tag or commit ("ref"), so the ground truth never drifts.

Results go to CSV for before/after tracking:
  eval/results/<run_id>_<collection>_<mode>.csv   one row per question
  eval/results/summary.csv                        one row per (run, repo, mode) — appended, never overwritten

Run from backend-v2 (venv active, .env filled in):
  python scripts/eval.py --index --retrieval-only          # index missing repos first, then score retrieval
  python scripts/eval.py                                   # hybrid search, answers + judge
  python scripts/eval.py --retrieval-only --no-rerank --label "no reranker"   # A/B the reranker
  python scripts/eval.py --mode both --retrieval-only      # fast & free: vector vs hybrid retrieval
  python scripts/eval.py --mode vector --label before      # baseline
  python scripts/eval.py --mode hybrid --label after
  python scripts/eval.py --repo aditya09goyal-github-gpt-using-rag --limit 5 --sleep 2
  python scripts/eval.py --questions eval/heldout.json --index --retrieval-only    # the held-out set (report only)
  python scripts/eval.py --sample 8 --judge-model <other model>   # answers + judge on 8 questions per repo
  python scripts/eval.py --sample 8 --judge-model <other model> --resume 20261220-101500   # after a daily limit

Answers always come from LLM_MODEL (the app's 429 fallback is switched off unless --allow-fallback), so a
run never mixes two models. A per-minute rate limit is waited out; a daily one stops the run cleanly, and
--resume RUN_ID continues it later with the same arguments. Judging with a different model than LLM_MODEL
avoids a model grading its own answers, and on Groq it uses a separate daily token budget.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_QUESTIONS = ROOT / "eval" / "questions.json"
DEFAULT_RESULTS = ROOT / "eval" / "results"
CORRECT_THRESHOLD = 4  # judge score (1-5) that counts as a correct answer

T = TypeVar("T")


# ---------------------------------------------------------------- metrics (pure, unit-tested)


def first_hit_rank(retrieved: Sequence[str], expected: Sequence[str], k: int) -> int | None:
    """1-based rank of the first retrieved chunk whose file is expected, within the top k."""
    wanted = set(expected)
    for rank, path in enumerate(retrieved[:k], start=1):
        if path in wanted:
            return rank
    return None


def hit_at_k(retrieved: Sequence[str], expected: Sequence[str], k: int) -> float:
    return 1.0 if first_hit_rank(retrieved, expected, k) else 0.0


def reciprocal_rank(retrieved: Sequence[str], expected: Sequence[str], k: int) -> float:
    rank = first_hit_rank(retrieved, expected, k)
    return 1.0 / rank if rank else 0.0


def file_recall(retrieved: Sequence[str], expected: Sequence[str], k: int) -> float:
    if not expected:
        return 0.0
    return len(set(retrieved[:k]) & set(expected)) / len(set(expected))


def parse_judge_reply(text: str) -> tuple[int | None, str]:
    """
    Pulls {"score": 1-5, "reason": "..."} out of the judge's reply, tolerating code fences
    or extra prose around the JSON. Returns (None, raw text) if no usable score is found.
    """
    for candidate in re.findall(r"\{.*?\}", text, flags=re.DOTALL)[::-1] or [text]:
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        score = data.get("score") if isinstance(data, dict) else None
        if isinstance(score, (int, float)) and 1 <= score <= 5:
            return int(round(score)), str(data.get("reason", "")).strip()
    m = re.search(r"score\W{0,5}([1-5])\b", text, flags=re.IGNORECASE)
    if m:
        return int(m.group(1)), text.strip()[:500]
    return None, text.strip()[:500]


def parse_faithfulness(text: str) -> float | None:
    """
    supported_claims / total_claims from the judge's JSON reply (None if missing or invalid).
    An answer with no factual claims (e.g. "it's not in the code") counts as fully faithful.
    """
    for candidate in re.findall(r"\{.*?\}", text, flags=re.DOTALL)[::-1]:
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        sup, tot = data.get("supported_claims"), data.get("total_claims")
        if isinstance(sup, (int, float)) and isinstance(tot, (int, float)) and 0 <= sup <= tot:
            return 1.0 if tot == 0 else round(sup / tot, 4)
    return None


def mean(values: Sequence[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


# ---------------------------------------------------------------- questions file


@dataclass
class Question:
    id: str
    question: str
    expected_files: list[str]
    reference_answer: str = ""
    tags: list[str] = field(default_factory=list)


@dataclass
class RepoSet:
    repo_url: str
    collection_name: str
    questions: list[Question]
    ref: str | None = None
    # Files never counted as retrieved, e.g. a repo's own copy of this question set: it contains every
    # question word for word, so it would rank first for all of them (the answer key leaking into the test).
    exclude_files: list[str] = field(default_factory=list)


def default_collection_name(repo_url: str, ref: str | None) -> str:
    """The name the server gives this repo (+ ref) — the same function the API uses."""
    from app.services.indexer import collection_name_for

    return collection_name_for(repo_url, ref)


def load_questions(path: Path) -> list[RepoSet]:
    data = json.loads(path.read_text(encoding="utf-8"))
    sets: list[RepoSet] = []
    seen_ids: set[str] = set()
    for repo in data["repos"]:
        ref = repo.get("ref") or None
        questions = []
        for q in repo["questions"]:
            if q["id"] in seen_ids:
                raise ValueError(f"Duplicate question id: {q['id']}")
            if not q.get("expected_files"):
                raise ValueError(f"Question {q['id']} has no expected_files")
            seen_ids.add(q["id"])
            questions.append(
                Question(
                    id=q["id"],
                    question=q["question"],
                    expected_files=list(q["expected_files"]),
                    reference_answer=q.get("reference_answer", ""),
                    tags=list(q.get("tags", [])),
                )
            )
        name = repo.get("collection_name") or default_collection_name(repo["repo_url"], ref)
        sets.append(RepoSet(repo["repo_url"], name, questions, ref, list(repo.get("exclude_files", []))))
    return sets


# ---------------------------------------------------------------- LLM judge

JUDGE_PROMPT = """You are grading an AI assistant's answer to a question about a code repository.

Question:
{question}

Reference answer (written by a developer who knows the code — treat it as ground truth):
{reference}

Files that contain the answer: {expected_files}

Code the assistant was given (retrieved from the repository):
<retrieved>
{context}
</retrieved>

Assistant's answer:
{answer}

Task 1 — correctness. Grade how correct and complete the answer is compared with the reference:
5 = fully correct and complete (extra correct detail is fine)
4 = correct, with minor omissions
3 = partially correct: some key facts right, some missing or vague
2 = mostly wrong or missing the point, with little correct content
1 = wrong, made up, or says it doesn't know
Penalise statements that contradict the reference. Do not reward length or style.

Task 2 — faithfulness. Split the answer into its factual claims about the repository. Count how many
are directly supported by the retrieved code above (not by the reference, not by general knowledge).

Reply with JSON only:
{{"score": <1-5>, "supported_claims": <int>, "total_claims": <int>, "reason": "<one sentence>"}}"""

MAX_JUDGE_CONTEXT_CHARS = 12000


JUDGE_MAX_TOKENS = 800  # the reply is one JSON line; some Groq models reject any max_tokens over 1000/min


def make_judge(model: str, effort: str | None, max_tokens: int = JUDGE_MAX_TOKENS):
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_groq import ChatGroq

    from app.core.config import settings

    extra = {"reasoning_effort": effort} if effort and "gpt-oss" in model else {}
    llm = ChatGroq(model=model, groq_api_key=settings.groq_api_key, temperature=0, max_tokens=max_tokens, **extra)
    chain = ChatPromptTemplate.from_template(JUDGE_PROMPT) | llm | StrOutputParser()

    def judge(q: Question, answer: str, context: str = "") -> tuple[int | None, str, float | None]:
        reply = chain.invoke(
            {
                "question": q.question,
                "reference": q.reference_answer or "(none given — judge against the expected files' purpose)",
                "expected_files": ", ".join(q.expected_files),
                "context": context[:MAX_JUDGE_CONTEXT_CHARS] or "(nothing was retrieved)",
                "answer": answer,
            }
        )
        score, reason = parse_judge_reply(reply)
        return score, reason, parse_faithfulness(reply)

    return judge


class RateLimitStop(Exception):
    """The provider's limit won't reset soon (daily quota, or a wait over MAX_RATE_LIMIT_WAIT): stop the run."""


MAX_RATE_LIMIT_WAIT = 180.0  # seconds; a longer "try again in ..." means a daily limit — stop and resume later


def _is_rate_limit(text: str) -> bool:
    return "429" in text or "rate limit" in text.lower() or "rate_limit" in text.lower()


def rate_limit_wait(text: str) -> float | None:
    """Seconds from Groq's 'Please try again in 1h2m3.5s' / '7.5s' / '330ms' (None if not stated)."""
    m = re.search(r"try again in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", text, flags=re.IGNORECASE)
    if not m:
        return None
    unit_seconds = {"ms": 0.001, "h": 3600, "m": 60, "s": 1}
    return round(
        sum(float(n) * unit_seconds[u.lower()] for n, u in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", m.group(1), flags=re.I)),
        3,
    )


def with_retries(fn: Callable[[], T], what: str, attempts: int = 6, sleep: Callable[[float], None] = time.sleep) -> T:
    """
    Retries provider errors. A rate limit waits as long as the provider asks (Groq's per-minute token
    limit is hit often on the free tier); a daily limit, or a wait over MAX_RATE_LIMIT_WAIT, raises
    RateLimitStop so the run ends cleanly and can be resumed with --resume. Other errors back off 2s, 4s, 8s ...
    """
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — any provider error is retried the same way
            text = str(e)
            wait: float = 2 ** (i + 1)
            if _is_rate_limit(text):
                asked = rate_limit_wait(text)
                daily = re.search(r"per day|\bTPD\b|\bRPD\b", text) is not None
                if daily or (asked is not None and asked > MAX_RATE_LIMIT_WAIT):
                    raise RateLimitStop(f"{what}: {text[:300]}") from e
                wait = (asked if asked is not None else wait) + 1
            if i == attempts - 1:
                raise
            print(f"    ! {what} failed ({text[:120]}) — retrying in {wait:.0f}s", file=sys.stderr)
            sleep(wait)
    raise AssertionError("unreachable")


def sample_questions(questions: list[T], n: int) -> list[T]:
    """n questions spread evenly over the set (deterministic, so --resume picks the same ones)."""
    if n <= 0 or n >= len(questions):
        return list(questions)
    return [questions[i * len(questions) // n] for i in range(n)]


_FLOAT_FIELDS = ("hit_at_1", "hit_at_5", "hit_at_k", "reciprocal_rank", "file_recall", "faithfulness", "retrieve_ms", "answer_ms")
_INT_FIELDS = ("first_hit_rank", "judge_score", "judge_correct", "chunks_with_lines")


def load_done_rows(path: Path) -> list[dict]:
    """Rows of an earlier (interrupted) run that finished without error, with numbers parsed back."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if not r.get("error")]
    for r in rows:
        for key in _FLOAT_FIELDS:
            r[key] = float(r[key]) if r.get(key) not in (None, "") else None
        for key in _INT_FIELDS:
            r[key] = int(float(r[key])) if r.get(key) not in (None, "") else ""
        for key in ("faithfulness", "retrieve_ms", "answer_ms"):
            if r[key] is None:
                r[key] = "" if key == "faithfulness" else None
    return rows


# ---------------------------------------------------------------- run


CSV_FIELDS = [
    "run_id", "timestamp", "label", "mode", "k", "collection", "question_id", "tags", "route", "question",
    "expected_files", "retrieved", "first_hit_rank", "hit_at_1", "hit_at_5", "hit_at_k", "reciprocal_rank",
    "file_recall", "chunks_with_lines", "answer", "judge_score", "judge_correct", "faithfulness",
    "judge_reason", "retrieve_ms", "answer_ms", "error",
]  # fmt: skip

SUMMARY_FIELDS = [
    "run_id", "timestamp", "label", "mode", "k", "reranker", "collection", "questions", "hit_at_1", "hit_at_5",
    "hit_at_k", "mrr", "file_recall", "judge_mean", "judge_correct_rate", "faithfulness_mean", "judged",
    "errors", "avg_retrieve_ms", "avg_answer_ms", "judge_model", "answer_model",
]  # fmt: skip


def _fmt_chunk(meta: dict) -> str:
    path = meta.get("source", "?")
    if meta.get("start_line") is not None:
        return f"{path}#L{meta['start_line']}-L{meta['end_line']}"
    return path


# Extra results fetched when files are excluded, so dropping theirs still leaves top_k chunks.
# top_k (≤ 8) + 12 stays within the reranker's 20 candidates, so the order of the rest is unchanged.
EXCLUDE_HEADROOM = 12


@contextmanager
def excluding(files: Sequence[str]) -> Iterator[None]:
    """
    While active, retrieval behaves exactly as in the app, except chunks from `files` are left out
    (their places are taken by the next results, as if those files weren't indexed).
    """
    if not files:
        yield
        return
    from app.core.config import settings
    from app.services import rag_chain

    skip = set(files)
    original = rag_chain.retrieve_relevant_chunks

    def without_excluded(query, collection_name, top_k=None, **kwargs):
        k = top_k or settings.retriever_top_k
        docs = original(query, collection_name, top_k=k + EXCLUDE_HEADROOM, **kwargs)
        return [d for d in docs if d.metadata.get("source") not in skip][:k]

    rag_chain.retrieve_relevant_chunks = without_excluded
    try:
        yield
    finally:
        rag_chain.retrieve_relevant_chunks = original


def evaluate_repo(
    repo: RepoSet, mode: str, args, judge, run_id: str, timestamp: str, done: list[dict] | None = None
) -> tuple[list[dict], bool]:
    """Returns (rows, stopped): stopped = a rate limit ended the run early (rows hold what finished)."""
    if repo.exclude_files:
        print(f"  (not counted as results: {', '.join(repo.exclude_files)})")
    with excluding(repo.exclude_files):
        return _evaluate_repo(repo, mode, args, judge, run_id, timestamp, done or [])


def selected_questions(repo: RepoSet, args) -> list[Question]:
    if getattr(args, "sample", 0):
        return sample_questions(repo.questions, args.sample)
    return repo.questions[: args.limit] if args.limit else repo.questions


def _evaluate_repo(
    repo: RepoSet, mode: str, args, judge, run_id: str, timestamp: str, done: list[dict]
) -> tuple[list[dict], bool]:
    from app.services.rag_chain import generate_answer, prepare_context
    from app.services.overview import OVERVIEW_SOURCE

    questions = selected_questions(repo, args)
    wanted = {q.id for q in questions}
    finished = {r["question_id"]: r for r in done if r["question_id"] in wanted}
    if finished:
        print(f"  (resuming: {len(finished)} of {len(questions)} questions already done)")
    rows = []
    for n, q in enumerate(questions, start=1):
        if q.id in finished:
            rows.append(finished[q.id])
            continue
        row = {
            "run_id": run_id, "timestamp": timestamp, "label": args.label, "mode": mode, "k": args.k,
            "collection": repo.collection_name, "question_id": q.id, "tags": ";".join(q.tags),
            "question": q.question, "expected_files": ";".join(q.expected_files), "error": "",
        }  # fmt: skip
        try:
            t0 = time.perf_counter()
            history, docs = prepare_context(
                q.question, repo.collection_name, None, mode=mode, top_k=args.k, rerank=not args.no_rerank
            )
            row["retrieve_ms"] = round(1000 * (time.perf_counter() - t0))

            chunks = [d for d in docs if d.metadata.get("source") != OVERVIEW_SOURCE][: args.k]
            retrieved = [d.metadata.get("source", "") for d in chunks]
            rank = first_hit_rank(retrieved, q.expected_files, args.k)
            from app.services.query_router import classify

            row.update(
                route=classify(q.question),
                retrieved=";".join(_fmt_chunk(d.metadata) for d in chunks),
                first_hit_rank=rank or "",
                hit_at_1=hit_at_k(retrieved, q.expected_files, 1),
                hit_at_5=hit_at_k(retrieved, q.expected_files, 5),
                hit_at_k=hit_at_k(retrieved, q.expected_files, args.k),
                reciprocal_rank=round(reciprocal_rank(retrieved, q.expected_files, args.k), 4),
                file_recall=round(file_recall(retrieved, q.expected_files, args.k), 4),
                chunks_with_lines=sum(1 for d in chunks if d.metadata.get("start_line") is not None),
            )

            if not args.retrieval_only:
                t1 = time.perf_counter()
                answer = with_retries(lambda: generate_answer(q.question, docs, history), "answer")
                row["answer_ms"] = round(1000 * (time.perf_counter() - t1))
                row["answer"] = answer
                if judge:
                    from app.services.rag_chain import format_context

                    context = format_context(chunks)
                    score, reason, faithful = with_retries(lambda: judge(q, answer, context), "judge")
                    row["judge_score"] = score if score is not None else ""
                    row["judge_correct"] = "" if score is None else int(score >= CORRECT_THRESHOLD)
                    row["faithfulness"] = "" if faithful is None else faithful
                    row["judge_reason"] = reason
        except RateLimitStop as e:
            print(f"\n  ! rate limit that won't reset soon — stopping ({str(e)[:200]})", file=sys.stderr)
            return rows, True  # this question is left out, so --resume asks it again
        except Exception as e:  # noqa: BLE001 — record and keep going, one bad question shouldn't kill the run
            row["error"] = f"{type(e).__name__}: {e}"[:500]

        status = "ERR" if row["error"] else ("hit " if row.get("hit_at_k") else "MISS")
        extra = f" judge={row['judge_score']}" if row.get("judge_score") not in (None, "") else ""
        rank_txt = f"rank={row.get('first_hit_rank') or '-'}"
        print(f"  [{mode:6}] {n:>2}/{len(questions)} {q.id:<10} {status} {rank_txt:<8}{extra}  {q.question[:60]}")
        rows.append(row)
        if args.sleep:
            time.sleep(args.sleep)
    return rows, False


def summarize(rows: list[dict], base: dict) -> dict:
    ok = [r for r in rows if not r["error"]]
    judged = [r for r in ok if r.get("judge_score") not in (None, "")]
    faithful = [r["faithfulness"] for r in ok if r.get("faithfulness") not in (None, "")]
    return {
        **base,
        "questions": len(rows),
        "hit_at_1": mean([r["hit_at_1"] for r in ok if "hit_at_1" in r]),
        "hit_at_5": mean([r["hit_at_5"] for r in ok if "hit_at_5" in r]),
        "hit_at_k": mean([r["hit_at_k"] for r in ok]),
        "mrr": mean([r["reciprocal_rank"] for r in ok]),
        "file_recall": mean([r["file_recall"] for r in ok]),
        "judge_mean": mean([r["judge_score"] for r in judged]),
        "judge_correct_rate": mean([r["judge_correct"] for r in judged]),
        "faithfulness_mean": mean(faithful),
        "judged": len(judged),
        "errors": len(rows) - len(ok),
        "avg_retrieve_ms": mean([r["retrieve_ms"] for r in ok if r.get("retrieve_ms") is not None]),
        "avg_answer_ms": mean([r["answer_ms"] for r in ok if r.get("answer_ms") is not None]),
    }


def write_csv(path: Path, fields: list[str], rows: list[dict], append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or not append
    with path.open("a" if append else "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def previous_summary(path: Path, collection: str, mode: str, run_id: str) -> dict | None:
    """Latest earlier summary row for the same repo + mode, to print a before/after delta."""
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["collection"] == collection and r["mode"] == mode and r["run_id"] != run_id]
    return rows[-1] if rows else None


def print_summary(s: dict, prev: dict | None) -> None:
    def cell(key: str, pct: bool = True) -> str:
        v = s.get(key)
        if v is None:
            return "—"
        txt = f"{100 * v:5.1f}%" if pct else f"{v:4.2f}"
        if prev and prev.get(key) not in (None, ""):
            d = v - float(prev[key])
            txt += f" ({'+' if d >= 0 else ''}{100 * d:.1f})" if pct else f" ({'+' if d >= 0 else ''}{d:.2f})"
        return txt

    print(
        f"\n  {s['collection']} · {s['mode']} · {s['questions']} questions"
        + (f" · {s['errors']} errors" if s["errors"] else "")
        + (f"   (Δ vs run {prev['run_id']} '{prev['label']}')" if prev else "")
    )
    print(f"    Hit@1        {cell('hit_at_1')}")
    print(f"    Hit@5        {cell('hit_at_5')}   (= Recall@5)")
    print(f"    Hit@{s['k']:<3}       {cell('hit_at_k')}")
    print(f"    MRR@{s['k']:<3}       {cell('mrr', pct=False)}")
    print(f"    File recall  {cell('file_recall')}")
    if s["judged"]:
        print(f"    Judge mean   {cell('judge_mean', pct=False)} / 5   correct (≥{CORRECT_THRESHOLD}): {cell('judge_correct_rate')}")
        print(f"    Faithfulness {cell('faithfulness_mean')}")


def breakdown(rows: list[dict], key: str) -> dict[str, dict]:
    """Hit@5 / MRR per tag or per route — shows WHICH kind of question fails."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r["error"]:
            continue
        values = r.get(key, "").split(";") if key == "tags" else [r.get(key, "")]
        for v in values:
            if v:
                groups.setdefault(v, []).append(r)
    return {
        g: {"n": len(rs), "hit_at_5": mean([r["hit_at_5"] for r in rs]), "mrr": mean([r["reciprocal_rank"] for r in rs])}
        for g, rs in sorted(groups.items())
    }


def print_breakdown(rows: list[dict]) -> None:
    for key, title in (("route", "by route"), ("tags", "by tag")):
        groups = breakdown(rows, key)
        if groups:
            print(f"    {title}: " + " · ".join(f"{g} {100 * v['hit_at_5']:.0f}% (n={v['n']})" for g, v in groups.items()))


def index_missing(repo: RepoSet) -> bool:
    """Indexes the repo through the real queue + indexer (as the app would), synchronously."""
    from app.services import jobs
    from app.services.indexer import run_index

    print(f"  indexing {repo.repo_url}{f' @ {repo.ref}' if repo.ref else ''} …")
    from app.services import user_repos, users

    jobs.ensure_table()
    user_repos.ensure_table()  # a fresh database has none of the app's tables yet
    users.ensure_table()
    jobs.enqueue(repo.collection_name, repo.repo_url, repo.ref, "__eval__")
    job = jobs.claim_next(jobs.worker_id())
    if job is None:
        print("  ! another indexing job is running — try again later", file=sys.stderr)
        return False
    with jobs.Heartbeat(job.collection_name):
        run_index(job)
    done = jobs.get_job(job.collection_name)
    if done and done.status != "done":
        print(f"  ! indexing failed: {done.error}", file=sys.stderr)
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    from app.core.config import settings

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    p.add_argument("--out-dir", type=Path, default=DEFAULT_RESULTS)
    p.add_argument("--mode", choices=["hybrid", "vector", "both"], default=settings.search_mode)
    p.add_argument("--k", type=int, default=settings.retriever_top_k, help="top-k chunks retrieved and scored (default: RETRIEVER_TOP_K)")
    p.add_argument("--repo", action="append", help="only this collection_name (repeatable)")
    pick = p.add_mutually_exclusive_group()
    pick.add_argument("--limit", type=int, default=0, help="only the first N questions per repo")
    pick.add_argument("--sample", type=int, default=0, help="N questions per repo, spread evenly over the set (deterministic)")
    p.add_argument("--resume", metavar="RUN_ID", help="continue a run that a rate limit stopped (same other arguments)")
    p.add_argument(
        "--allow-fallback", action="store_true",
        help="let a 429 switch the answer to the fallback models, as the app does (off: every answer is from LLM_MODEL)",
    )  # fmt: skip
    p.add_argument("--label", default="", help="free text saved with the run, e.g. 'before hybrid'")
    p.add_argument("--retrieval-only", action="store_true", help="skip answer generation and judging (fast, no LLM calls)")
    p.add_argument("--no-rerank", action="store_true", help="skip the cross-encoder (to measure what it adds)")
    p.add_argument("--index", action="store_true", help="index repos that aren't indexed yet before scoring them")
    p.add_argument("--no-judge", action="store_true", help="generate answers but don't judge them")
    p.add_argument("--judge-model", default=settings.llm_model)
    p.add_argument("--judge-effort", default="medium", help="reasoning_effort for gpt-oss judges (low|medium|high)")
    p.add_argument("--judge-max-tokens", type=int, default=JUDGE_MAX_TOKENS, help="cap on the judge reply (raise it for a gpt-oss judge with high effort)")
    p.add_argument("--sleep", type=float, default=0.0, help="seconds to wait between questions (Groq rate limits)")
    args = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252, which can't print Δ / …
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    from app.services import rag_chain

    changed = ("reranker_enabled", "llm_fallback_models", "fallback_llm_model")
    saved = {key: getattr(settings, key) for key in changed}
    # The eval runs on your machine, not the 512 MB server: measure WITH the reranker unless told not to
    # (on the server it is auto-off while indexing shares the process — see settings.reranker_enabled).
    settings.reranker_enabled = not args.no_rerank
    if not args.allow_fallback:
        # The app falls back to another model on a 429; in an eval that would mix two models' answers
        # under one label. Pin LLM_MODEL, and let with_retries wait out the rate limit instead.
        settings.llm_fallback_models = ""
        settings.fallback_llm_model = None
    rag_chain._llm = None  # rebuilt from the settings above on first use
    try:
        return _run(args)
    finally:  # leave the process as it was (matters when main() is called from tests)
        for key, value in saved.items():
            setattr(settings, key, value)
        rag_chain._llm = None


def _run(args) -> int:
    from app.core.config import settings
    from app.services import reranker
    from app.services.vectorstore import collection_exists

    repo_sets = load_questions(args.questions)
    if args.repo:
        repo_sets = [r for r in repo_sets if r.collection_name in set(args.repo)]
    if not repo_sets:
        print("No matching repos in the questions file.", file=sys.stderr)
        return 2

    modes = ["vector", "hybrid"] if args.mode == "both" else [args.mode]
    judge = None if args.retrieval_only or args.no_judge else make_judge(args.judge_model, args.judge_effort, max_tokens=args.judge_max_tokens)

    now = datetime.now(timezone.utc)
    if args.resume and not re.fullmatch(r"\d{8}-\d{6}", args.resume):
        print(f"--resume expects a run id like 20261220-101500, got {args.resume!r}", file=sys.stderr)
        return 2
    run_id = args.resume or now.strftime("%Y%m%d-%H%M%S")
    timestamp = now.isoformat(timespec="seconds")
    summary_path = args.out_dir / "summary.csv"
    print(f"Eval run {run_id}  modes={','.join(modes)}  k={args.k}  judge={'off' if not judge else args.judge_model}")

    any_ran = False
    stopped = False
    for repo in repo_sets:
        if stopped:
            break
        if not collection_exists(repo.collection_name):
            if not (args.index and index_missing(repo)):
                print(f"\n! '{repo.collection_name}' isn't indexed — run with --index, or add {repo.repo_url} in the app. Skipping.", file=sys.stderr)
                continue
        print(f"\n{repo.repo_url}  ({repo.collection_name})")
        for mode in modes:
            csv_path = args.out_dir / f"{run_id}_{repo.collection_name}_{mode}.csv"
            done = load_done_rows(csv_path) if args.resume else []
            rows, stopped = evaluate_repo(repo, mode, args, judge, run_id, timestamp, done)
            any_ran = True
            write_csv(csv_path, CSV_FIELDS, rows)
            if stopped:
                print(f"    partial: {len(rows)} of {len(selected_questions(repo, args))} questions done", file=sys.stderr)

            base = {
                "run_id": run_id, "timestamp": timestamp, "mode": mode, "k": args.k,
                "label": args.label + (" (partial)" if stopped else ""),
                "reranker": settings.reranker_model if reranker.enabled() else "",
                "collection": repo.collection_name, "judge_model": args.judge_model if judge else "",
                "answer_model": "" if args.retrieval_only
                else settings.llm_model + (" + fallbacks" if args.allow_fallback else ""),
            }  # fmt: skip
            summary = summarize(rows, base)
            prev = previous_summary(summary_path, repo.collection_name, mode, run_id)
            write_csv(summary_path, SUMMARY_FIELDS, [summary], append=True)
            print_summary(summary, prev)
            print_breakdown(rows)

            missing_lines = sum(1 for r in rows if not r["error"] and r.get("chunks_with_lines") == 0)
            if missing_lines:
                print(f"    note: {missing_lines} questions retrieved chunks without line numbers — re-index the repo to get them.")
            if stopped:
                break

    if any_ran:
        print(f"\nPer-question results: {args.out_dir}/{run_id}_*.csv\nRun summaries:        {summary_path}")
    if stopped:
        print(
            f"\nStopped early by a rate limit. When it resets, run the same command with --resume {run_id}"
            " (finished questions are kept; a resumed run appends a new, more complete summary row).",
            file=sys.stderr,
        )
        return 3
    return 0 if any_ran else 1


if __name__ == "__main__":
    sys.exit(main())
