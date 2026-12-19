import json
import re
import urllib.request
from collections import Counter
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger

# Special "file" name for the repo overview chunk (defined in vectorstore, re-exported here).
# It is always added to the LLM context, but never shown as a source chip.
from app.services.vectorstore import OVERVIEW_SOURCE  # noqa: F401 — re-exported for rag_chain / indexer

logger = get_logger(__name__)

README_NAMES = ("README.md", "readme.md", "Readme.md", "README", "README.txt")
MAX_LISTED_FILES = 200
COMPACT_README_CHARS = 600
COMPACT_ROOT_FILES = 15


def github_api(path: str):
    """
    Small GitHub REST call. Uses GITHUB_TOKEN when set (5000 req/h instead of 60).
    Returns None on any error — the overview just skips that part.
    """
    req = urllib.request.Request(f"https://api.github.com{path}", headers={"Accept": "application/vnd.github+json"})
    if settings.github_token:
        req.add_header("Authorization", f"Bearer {settings.github_token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read().decode())
    except Exception as e:
        logger.warning(f"GitHub API {path} failed: {e}")
        return None


def owner_repo(repo_url: str) -> tuple[str, str]:
    m = re.match(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", repo_url)
    return (m.group(1), m.group(2)) if m else ("", "")


def build_overview(repo_url: str, repo_path: Path, files: list[Path], ref: str | None = None) -> str:
    """
    One text block describing the whole repo: GitHub description, contributors,
    languages, the file list and the start of the README.
    Answers "who made this?", "what is this project?", "what's the folder structure?"
    — questions that no single code chunk can answer.
    """
    owner, name = owner_repo(repo_url)
    lines = [f"REPOSITORY OVERVIEW: {owner}/{name}", f"URL: {repo_url}"]
    if ref:
        lines.append(f"Indexed version: {ref}")

    meta = github_api(f"/repos/{owner}/{name}") or {}
    if meta.get("description"):
        lines.append(f"Description: {meta['description']}")
    if meta.get("topics"):
        lines.append(f"Topics: {', '.join(meta['topics'])}")
    if meta:
        lines.append(f"Stars: {meta.get('stargazers_count', 0)} · Forks: {meta.get('forks_count', 0)} · Default branch: {meta.get('default_branch', '')}")
    lines.append(f"Owner: {owner}")

    contributors = github_api(f"/repos/{owner}/{name}/contributors?per_page=20") or []
    if isinstance(contributors, list) and contributors:
        lines.append(
            "Contributors (by number of commits): "
            + ", ".join(f"{c.get('login')} ({c.get('contributions')} commits)" for c in contributors)
        )

    languages = github_api(f"/repos/{owner}/{name}/languages") or {}
    if isinstance(languages, dict) and languages:
        lines.append(f"Languages: {', '.join(languages.keys())}")

    paths = sorted(p.relative_to(repo_path).as_posix() for p in files)
    lines.append(f"Files ({len(paths)}):")
    lines.extend(f"- {p}" for p in paths[:MAX_LISTED_FILES])
    if len(paths) > MAX_LISTED_FILES:
        lines.append(f"- … and {len(paths) - MAX_LISTED_FILES} more")

    for rn in README_NAMES:
        readme = repo_path / rn
        if readme.exists():
            try:
                text = readme.read_text(encoding="utf-8", errors="ignore").strip()
                lines.append(f"README (start):\n{text[:1500]}")
            except OSError:
                pass
            break

    return "\n".join(lines)


_FILES_HEADER = re.compile(r"^Files \((\d+)\):$")


def compact_overview(text: str) -> str:
    """
    The overview without its long file list: for most questions the folder layout is enough, and the
    full list (up to 200 paths) costs hundreds of tokens on every question. The file list becomes
    "Top-level folders: src/ (40 files), tests/ (21 files) · Root files: README.md, setup.py" and the
    README excerpt is shortened. Structure / architecture questions still get the full overview.
    """
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        m = _FILES_HEADER.match(lines[i])
        if not m:
            if lines[i] == "README (start):" or lines[i].startswith("README (start):"):
                readme = "\n".join(lines[i:])
                head, _, body = readme.partition("\n")
                if len(body) > COMPACT_README_CHARS:
                    body = body[:COMPACT_README_CHARS].rstrip() + " …"
                out.append(head + ("\n" + body if body else ""))
                break
            out.append(lines[i])
            i += 1
            continue

        total = int(m.group(1))
        i += 1
        listed: list[str] = []
        while i < len(lines) and lines[i].startswith("- "):
            entry = lines[i][2:]
            if not entry.startswith("… and "):
                listed.append(entry)
            i += 1
        folders = Counter(p.split("/", 1)[0] for p in listed if "/" in p)
        root_files = [p for p in listed if "/" not in p]
        summary = f"Files: {total}"
        if folders:
            summary += " · Top-level folders: " + ", ".join(f"{d}/ ({n} files)" for d, n in folders.most_common())
        if root_files:
            more = len(root_files) - COMPACT_ROOT_FILES
            summary += " · Root files: " + ", ".join(root_files[:COMPACT_ROOT_FILES]) + (f" … +{more}" if more > 0 else "")
        out.append(summary)
    return "\n".join(out)
