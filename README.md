<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:26215C,50:534AB7,100:D85A30&height=230&section=header&text=GitHub-GPT&fontSize=68&fontColor=ffffff&animation=fadeIn&fontAlignY=36&desc=Chat%20with%20any%20GitHub%20repository%20%E2%80%94%20answers%20grounded%20in%20real%20code&descAlignY=58&descSize=17" width="100%" alt="GitHub-GPT banner"/>

<a href="https://github-gpt-using-rag.vercel.app">
<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=500&size=20&duration=3000&pause=900&color=7F77DD&center=true&vCenter=true&width=760&lines=Hybrid+search+(full-text+%2B+vector)+fused+with+RRF;Syntax-tree+chunks+%C2%B7+any+branch%2C+tag+or+commit;Answers+cite+the+exact+lines+they+used+%5B1%5D+%5B2%5D;Runs+on+a+512+MB+free-tier+server" alt="Typing summary"/>
</a>

<br/>

<a href="https://github-gpt-using-rag.vercel.app"><img src="https://img.shields.io/badge/Live_demo-github--gpt--using--rag.vercel.app-534AB7?style=for-the-badge&logo=vercel&logoColor=white" alt="Live demo"/></a>

<br/>

<img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python"/>
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI"/>
<img src="https://img.shields.io/badge/LangChain-1C3C3C?style=flat-square&logo=langchain&logoColor=white" alt="LangChain"/>
<img src="https://img.shields.io/badge/PostgreSQL-pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL + pgvector"/>
<img src="https://img.shields.io/badge/Groq-gpt--oss--120b-F55036?style=flat-square" alt="Groq"/>
<img src="https://img.shields.io/badge/React-18-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React"/>
<img src="https://img.shields.io/badge/TypeScript-5-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript"/>
<img src="https://img.shields.io/badge/Tailwind-3-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" alt="Tailwind"/>
<img src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker"/>
<img src="https://img.shields.io/badge/tests-266-1D9E75?style=flat-square&logo=pytest&logoColor=white" alt="266 tests"/>

<br/><br/>

**[In numbers](#in-numbers)** · **[Problem](#problem)** · **[Approach](#approach)** · **[Architecture](#architecture)** · **[Decisions & trade-offs](#decisions)** · **[Limits](#limits)** · **[Run it](#run-it)**

</div>

---

<a id="in-numbers"></a>

## 📊 In numbers

<div align="center">

<table>
<tr>
<td align="center"><img src="https://img.shields.io/badge/11-tree--sitter_grammars-534AB7?style=for-the-badge" alt="11 tree-sitter grammars"/></td>
<td align="center"><img src="https://img.shields.io/badge/384-dim_embeddings-534AB7?style=for-the-badge" alt="384 dimensions"/></td>
<td align="center"><img src="https://img.shields.io/badge/2-search_signals_fused-534AB7?style=for-the-badge" alt="2 search signals"/></td>
</tr>
<tr>
<td align="center"><img src="https://img.shields.io/badge/8%2C000-chunks_per_repo-D85A30?style=for-the-badge" alt="8000 chunks"/></td>
<td align="center"><img src="https://img.shields.io/badge/~400_MB-peak_RAM-D85A30?style=for-the-badge" alt="400 MB peak RAM"/></td>
<td align="center"><img src="https://img.shields.io/badge/₹0-monthly_cost-D85A30?style=for-the-badge" alt="zero cost"/></td>
</tr>
<tr>
<td align="center"><img src="https://img.shields.io/badge/266-automated_tests-1D9E75?style=for-the-badge" alt="266 tests"/></td>
<td align="center"><img src="https://img.shields.io/badge/170-eval_questions_·_5_repos-1D9E75?style=for-the-badge" alt="170 eval questions on 5 repos, 36 held out"/></td>
<td align="center"><img src="https://img.shields.io/badge/5%2F5-identifier_queries_rank_1-1D9E75?style=for-the-badge" alt="5 of 5 identifier queries rank 1"/></td>
</tr>
</table>

</div>

> **TL;DR** — Paste a public GitHub URL (optionally a branch, tag or commit), GitHub-GPT clones it, splits the code along its **syntax tree** (tree-sitter), embeds it into Postgres + pgvector and answers questions with **hybrid search** (keyword + meaning, fused with Reciprocal Rank Fusion), optionally re-ranked by a cross-encoder. Every answer cites **only the chunks it actually used**, with **line ranges pinned to the exact commit** that was indexed. Re-indexing embeds **only the files that changed**. Built to run entirely on free tiers (Render 512 MB, Neon, Groq, Vercel).

<div align="center">
<img width="959" alt="GitHub-GPT chat" src="https://github.com/user-attachments/assets/2ad6c2a1-13d0-43af-ad5d-bc9400100deb" />
<br/>
<img width="640" alt="GitHub-GPT indexing" src="https://github.com/user-attachments/assets/0e888339-6d3d-44f4-92b9-61233324b401" />
</div>

> ⏳ The backend runs on Render's free tier. A scheduled GitHub Action keeps it awake from 07:30 to 01:30 IST; outside those hours it sleeps after 15 minutes idle, so the first request can take ~50 s.

---

<a id="problem"></a>

## 🎯 The problem

Reading an unfamiliar codebase is slow. `grep` only finds exact words, and a general LLM has never seen *your* repository — so it guesses. Even typical "chat with your code" demos have three quiet failures:

| Failure | What the user sees |
| :-- | :-- |
| 🔍 **Vector search misses identifiers** | Ask about `useAuth` or `MAX_FILE_BYTES` and get vaguely related files instead of the definition |
| 🧾 **"Sources" are just the top-k results** | 8 files are listed even when the answer used one of them |
| 🕰️ **Citations drift** | Links point at `HEAD`; after one new commit, "auth.py L12–40" highlights different code |

<a id="approach"></a>

## 💡 The approach

```mermaid
flowchart LR
    P1["Identifiers missed"]:::prob --> S1["Hybrid search<br/>full-text + vector + RRF"]:::sol
    P2["Fake sources"]:::prob --> S2["Numbered chunks<br/>keep only cited ones"]:::sol
    P3["Citation drift"]:::prob --> S3["Store commit SHA<br/>links use it, not HEAD"]:::sol
    P4["Off-topic questions"]:::prob --> S4["Relevance gate<br/>keyword hit or distance ≤ 0.8"]:::sol
    classDef prob fill:#FAECE7,stroke:#D85A30,color:#4A1B0C
    classDef sol fill:#E1F5EE,stroke:#1D9E75,color:#04342C
```

## ✅ Results

| Area | Before | After |
| :-- | :-- | :-- |
| Exact identifier lookup | vector similarity only | **5 / 5** identifier questions (`useAuth`, `PORT`, `MAX_FILE_BYTES`, `RouteOptimizer`, "route optimizer") rank the right file **#1** in integration tests |
| Sources shown | always the top **8** retrieved | **only the chunks the answer cited** (fallback to all if the model cites none) |
| Off-topic question | **8** random chunks sent to the LLM | **0** chunks — the model says it isn't in the repo |
| Citation links | `HEAD` (drift after any commit) | the **exact indexed commit SHA** |
| Indexing jobs | in-memory queue: lost on restart, one process only | **Postgres table** with heartbeats: survive restarts, crashed jobs retried once, any number of workers (advisory-lock claims) |
| Re-index after a new commit | everything re-embedded | **only changed files** embedded; unchanged chunks copied in SQL; same commit → nothing to do |
| Chunk boundaries | character splitter (functions cut mid-body) | **tree-sitter** syntax tree: whole functions / classes, with `in class X` scope and symbol names |
| Login token | JWT in `localStorage` (readable by any XSS), no logout on the server | **HttpOnly cookie** + CSRF header, sign-out revokes every token (token version) |
| Abuse | no limits | **per-user rate limits** (slowapi), 256 KB body cap, 4,000-char questions |
| Stuck `git clone` | no timeout | killed after **120 s** |
| GitHub API budget | **60** req/h unauthenticated | **5,000** req/h with a free token |
| Lockfile noise | `package-lock.json` was **~75 %** of a JS repo's chunks | lockfiles, minified and > 200 KB files skipped |
| Tests and changelogs outranking code | `test/res.send.js` and `History.md` ranked above `lib/response.js`: Express Hit@1 **32 %** | weighted ×0.5 unless the question is about tests / changes: Express Hit@1 **68 %**, requests **58 → 81 %** |
| Chat history | only in one browser | **saved per user in Postgres** — follows you to any device |
| Cold starts | every visit after 15 min idle (~50 s) | a free scheduled ping keeps the server awake 18 h a day |

*Observed example: a 32-file repo (Video-Call-WebRTC) indexed into **257 chunks**; a streamed answer took **~4 s** end to end.*

---

<a id="architecture"></a>

## 🏗️ Architecture

```mermaid
flowchart LR
    U(("User")):::user --> FE["React 18 + Vite<br/>Vercel"]:::fe
    FE -- "OAuth redirect" --> GH["GitHub OAuth"]:::ext
    GH -- "code" --> BE
    FE -- "same-origin /api/* (Vercel rewrite)<br/>HttpOnly cookie · /repos · /chat/stream (SSE)" --> BE["FastAPI + index worker<br/>Render · Docker · 512 MB"]:::be
    BE -- "git clone + REST API" --> GHR[("GitHub")]:::ext
    BE -- "vectors · full-text · users · job queue" --> DB[("Neon Postgres<br/>+ pgvector")]:::db
    BE -- "prompt + numbered context" --> LLM["Groq<br/>gpt-oss-120b / 20b"]:::ext
    FE -- "file view at indexed commit" --> RAW["raw.githubusercontent.com"]:::ext
    classDef user fill:#F1EFE8,stroke:#888780,color:#2C2C2A
    classDef fe fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef be fill:#FAECE7,stroke:#D85A30,color:#4A1B0C
    classDef db fill:#E1F5EE,stroke:#1D9E75,color:#04342C
    classDef ext fill:#E6F1FB,stroke:#378ADD,color:#042C53
```

### Indexing pipeline (background worker, once per repo)

```mermaid
flowchart TD
    A["POST /repos (+ optional ref)<br/>server derives name: owner-repo[-ref]-hash"]:::step --> Q{{"Postgres job queue ≤ 20<br/>heartbeats · 1 job at a time"}}:::gate
    Q --> S{"Size check via GitHub API<br/>fails closed, ≤ 150 MB"}:::gate
    S -->|ok| C["Shallow clone of the branch / tag / commit<br/>--depth 1 · 120 s timeout"]:::step
    S -->|unknown or too big| X["Job failed<br/>clear message"]:::fail
    C --> SHA{"Same commit already indexed?"}:::gate
    SHA -->|yes| D["Done — nothing to embed"]:::step
    SHA -->|no| F["Filter files<br/>33 extensions + notebooks · skip symlinks<br/>skip lockfiles · ≤ 200 KB"]:::step
    F --> H["sha256 per file<br/>unchanged → copy old chunks in SQL"]:::step
    H --> K["Changed files → tree-sitter chunks<br/>whole functions / classes · ≤ 1000 chars<br/>+ line ranges + File: path · in scope"]:::step
    K --> O["+ overview chunk<br/>description · contributors · file tree"]:::step
    O --> E["Embed in batches of 64<br/>arctic-embed-xs · 384-dim · 512 tokens · ONNX"]:::step
    E --> T[("name__tmp")]:::db
    T -->|"atomic rename in 1 transaction"| L[("live collection")]:::db
    classDef step fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef gate fill:#FAEEDA,stroke:#BA7517,color:#412402
    classDef fail fill:#FCEBEB,stroke:#E24B4A,color:#501313
    classDef db fill:#E1F5EE,stroke:#1D9E75,color:#04342C
```

### Question answering (one request)

```mermaid
sequenceDiagram
    autonumber
    participant U as React app
    participant API as FastAPI
    participant DB as Postgres + pgvector
    participant LLM as Groq
    U->>API: POST /chat/stream (question + last 10 messages)
    opt Follow-up like "where is it called?"
        API->>LLM: rewrite with gpt-oss-20b
        LLM-->>API: standalone question
    end
    API->>API: route: symbol (k=6) · concept (k=8) · architecture (k=8 + full overview)
    API->>DB: one SQL query: full-text top 40 + vector top 40, RRF (k=60)
    DB-->>API: top k (or 20 for the reranker) + vector distances
    opt Reranker on (separate-worker deployments)
        API->>API: cross-encoder re-scores 20, keeps k
    end
    API->>API: relevance gate, number chunks [1]..[n]
    API-->>U: SSE "sources" (retrieved)
    API->>LLM: overview + numbered chunks fenced as untrusted (gpt-oss-120b, fallbacks)
    LLM-->>API: tokens with [n] markers
    API-->>U: SSE "token" ... (streamed)
    API->>API: parse [n] (ignoring code), keep cited chunks
    API-->>U: SSE "sources" (cited only) + "done"
```

### Pipeline at a glance

| Stage | Implementation | Key number |
| :-- | :-- | :-- |
| Ingestion | `git` CLI shallow clone, `GIT_TERMINAL_PROMPT=0`, commit via `git rev-parse HEAD` | 120 s timeout |
| Filtering | allow-list of extensions + `README`, `LICENSE`, `Dockerfile`, `Makefile`; notebooks converted to code + markdown cells; symlinks and paths outside the repo skipped | 33 extensions · 200 KB max |
| Chunking | **tree-sitter** syntax tree (functions / classes / methods kept whole, scope + symbol names stored); `RecursiveCharacterTextSplitter.from_language()` fallback; exact 1-based line ranges | 11 grammars · ≤ 1000 chars |
| Overview | GitHub API (repo, top contributors, languages) + file tree + README head, always in context — in full for structure questions, compacted (folder counts, 600-char README) for the rest | 20 contributors · 200 files · 1,500 chars |
| Embedding | `snowflake-arctic-embed-xs` via **fastembed** (ONNX Runtime, 1 thread), query prefix on questions | 384-dim · 512-token window · ~400 MB peak |
| Storage | `langchain-postgres` PGVector + generated `tsvector` column with GIN index | 1 shared collection per repo |
| Routing | rules, no LLM call: identifiers → fewer, precise chunks; structure questions → full overview | symbol 6 · concept 8 · architecture 8 |
| Retrieval | full-text (`ts_rank`, identifier-aware) ∪ cosine (`<=>`), fused by **RRF** | 40 + 40 candidates → top k |
| Re-ranking | `ms-marco-MiniLM-L-6-v2` cross-encoder (ONNX); auto-on only when indexing runs in a separate worker | 20 candidates → top k |
| Relevance gate | keep a chunk if it matched a keyword **or** cosine distance ≤ 0.8 | 0.8 cut-off |
| Query rewriting | `gpt-oss-20b`, only when the question refers back to the chat | 0 extra calls for standalone questions |
| Generation | `gpt-oss-120b`, temperature 0.2, low reasoning effort; on 429 / outage falls back to `gpt-oss-20b` (+ optional OpenAI-compatible provider) | streamed via SSE |
| Citations | `[n]` markers parsed (brackets inside code ignored), overlapping ranges merged per file | only cited chunks shown |
| Memory | last 6 messages, ≤ 1,500 chars each, old `[n]` markers stripped | 6 × 1,500 |

---

<a id="decisions"></a>

## ⚖️ Engineering decisions & trade-offs

Each decision below is written as **context → decision → trade-off**. Click to expand.

<details>
<summary><b>1 · Hybrid search with Reciprocal Rank Fusion</b> — instead of vector search only</summary>

- **Context:** embeddings understand *"how does login work?"* but blur exact names like `useAuth`; keyword search is the opposite.
- **Decision:** run Postgres full-text search and pgvector cosine search in **one SQL query** (40 candidates each) and merge with RRF: `score = Σ 1 / (60 + rank)`. The tsvector splits `camelCase`, `snake_case`, dotted names and paths so identifiers match.
- **Why RRF:** it only uses ranks, so cosine distance and `ts_rank` (completely different scales) never have to be calibrated against each other. `k = 60` is the constant from the original RRF paper.
- **Trade-off:** `ts_rank` is not true BM25 (no inverse-document-frequency), and two lists cost a slightly heavier query. Falls back to vector-only if no keywords remain or the hybrid query fails.
</details>

<details>
<summary><b>2 · Verified citations</b> — show what the answer used, not what was retrieved</summary>

- **Context:** listing all top-8 chunks as "sources" overstates grounding.
- **Decision:** number chunks `[1]…[n]` in the prompt, instruct the model to cite after each sentence, parse the markers after generation (ignoring brackets inside code, so `arr[2]` isn't a citation) and send a second `sources` event with only cited chunks.
- **Trade-off:** relies on the model following instructions; if it cites nothing, all retrieved chunks are shown so the user never sees an empty list. Next step: verify each cited chunk actually supports its sentence.
</details>

<details>
<summary><b>3 · Commit-pinned citations</b> — instead of linking to <code>HEAD</code></summary>

- **Context:** the index is a snapshot; links to `HEAD` drift as soon as the repo changes.
- **Decision:** record the SHA right after cloning, store it per repo (`user_repos.commit_sha`), and build every GitHub/raw link and the file-cache key from it.
- **Trade-off:** answers reflect the indexed version, not the latest — by design. The migration is backward compatible: old rows (`NULL`) fall back to `HEAD` until re-indexed.
</details>

<details>
<summary><b>4 · Relevance gate</b> — top-k always returns k results</summary>

- **Context:** "How do I bake a cake?" still retrieved 8 chunks, inviting made-up answers.
- **Decision:** keep a chunk only if it matched a keyword of the question **or** its cosine distance is ≤ 0.8 (configurable).
- **Trade-off:** too strict drops useful chunks, too loose lets noise in. 0.8 is a starting value; vector distances are logged per chunk so it can be tuned against the evaluation set.
</details>

<details>
<summary><b>5 · The job queue is a Postgres table</b> — instead of an in-memory queue</summary>

- **Context:** an in-memory queue loses every job on a restart (Render restarts free services often), and two processes would each run their own queue — two repos embedding at once is an out-of-memory crash on 512 MB.
- **Decision:** `index_jobs` in the same Postgres. Claiming runs under `pg_advisory_xact_lock` (a transaction-scoped lock, so it works through Neon's connection pooler) and allows at most 1 running job across **all** processes. Workers send a heartbeat every 15 s; a job with no heartbeat for 3 minutes is retried once, then failed with a clear "probably too big" message. The worker runs inside the API (one free service) or as `python -m app.worker`.
- **Trade-off:** workers poll; the in-API worker is woken instantly by jobs queued in its own process and otherwise checks every 10 minutes, so Neon can still suspend an idle database.
</details>

<details>
<summary><b>6 · Fail closed</b> — when in doubt, don't proceed</summary>

- **Size check:** if GitHub can't confirm the repo size (rate limit, missing or private repo), indexing stops instead of treating it as 0 MB and risking an out-of-memory crash.
- **Clone:** hard 120 s timeout, credential prompts disabled, half-downloaded folders deleted.
- **Secrets:** `JWT_SECRET` has no default and must be ≥ 32 characters — the server refuses to boot without a real one.
- **Trade-off:** a few more "try again later" messages in exchange for never silently doing the unsafe thing.
</details>

<details>
<summary><b>7 · Server-side collection naming</b> — never trust the client with a storage key</summary>

- **Context:** names were built in the browser as `owner-repo`, so `foo/bar-baz` and `foo-bar/baz` both became `foo-bar-baz` — a second user could get another repo's answers, or overwrite it with a re-index.
- **Decision:** the server derives `slug + "-" + sha256("owner/repo")[:8]` (e.g. `foo-bar-baz-cd6ffb27`) and ignores any client-sent name. GitHub names are case-insensitive, so the canonical form is lowercased.
- **Trade-off:** names are less pretty; repos indexed under old names need one re-add.
</details>

<details>
<summary><b>8 · Symlink-safe ingestion</b> — a repo must not read the server</summary>

- **Context:** git preserves symlinks. A file `notes.txt → /proc/self/environ` would have been indexed, putting the server's own API keys and database URL into the vector store — reproduced with a test repo.
- **Decision:** skip symlinks and any path whose resolved location is outside the clone.
- **Trade-off:** none worth mentioning — legitimate repos rarely rely on symlinked source files.
</details>

<details>
<summary><b>9 · Atomic re-index (blue-green swap)</b></summary>

- New vectors go into `<name>__tmp`; one SQL transaction deletes the old collection and renames the temp one. Users keep chatting with the old index during a re-index, and a crash never exposes a half-built index.
- **Trade-off:** needs double the storage for that repo while re-indexing.
</details>

<details>
<summary><b>10 · pgvector on Postgres</b> — instead of Pinecone / Chroma</summary>

- One database holds vectors, full-text index and user data → hybrid search in a single round trip and transactional swaps; free on Neon and survives redeploys (free hosts have no persistent disk).
- **Trade-off:** dedicated vector databases scale approximate search to millions of vectors better. Here search is an **exact scan** per repo (≤ 8,000 chunks) — perfect recall and fast enough. At scale: HNSW index + per-repo partitioning (a `WHERE collection = …` filter after approximate search can return fewer than k results).
</details>

<details>
<summary><b>11 · Local ONNX embeddings</b> — instead of PyTorch or an embedding API</summary>

- `snowflake-arctic-embed-xs` via fastembed on CPU with ONNX Runtime: same size and RAM as the previous `all-MiniLM-L6-v2` (384 dims, measured +132 MB vs +130 MB) but a **512-token** input window instead of 256, so a whole 1,000-character chunk is embedded, not just its first half. Questions get the model's query prefix.
- **Rejected:** code-specific models (e.g. jina-embeddings-v2-base-code, 0.64 GB) don't fit next to the API in 512 MB; bge-small was 2× slower to index for the same size.
- **Migration:** each collection records the model that built it. A repo indexed with the old model is re-indexed automatically the first time someone asks about it (the user sees a short "upgrading" message).
- **Trade-off:** still a general-purpose model; hybrid search and syntax-tree chunks (scope + symbol names in every chunk) cover much of the gap for code.
</details>

<details>
<summary><b>12 · Smaller choices</b></summary>

- **Query condensation only when needed** — saves an LLM call (~0.5–2 s) on standalone questions; risk: the heuristic can miss a follow-up.
- **Overview chunk always in context** — answers "what is this project / who built it", which no single code chunk can.
- **Shared vectors, per-user links** — a public repo is embedded once for everyone; `user_repos` keeps workspaces separate.
- **Login in an HttpOnly cookie** — page JavaScript can never read it; the frontend keeps only the public profile (login, name, avatar) as a display hint and confirms it with `/auth/me`. Every JWT carries a `ver` claim; sign-out bumps the user's version, revoking all their tokens on every device.
- **SSE over WebSockets** — one-way token stream over plain HTTP; `EventSource` can't POST, so the stream is parsed manually from `fetch`. A comment line is sent first so proxies see the first byte at once.
- **LLM fallbacks** — Groq's rate limits are per model, so a 429 on `gpt-oss-120b` retries the same prompt on `gpt-oss-20b`, then on an optional OpenAI-compatible provider.
</details>

<details>
<summary><b>13 · Syntax-tree chunking</b> — instead of a character splitter</summary>

- **Context:** a character splitter cuts functions in half, so a retrieved chunk often has the signature but not the body (or the reverse), and a method cut out of a class loses which class it belongs to.
- **Decision:** parse each file with **tree-sitter** (11 grammars, installed as individual wheels — no runtime downloads) and pack whole definitions into chunks of ≤ 1,000 characters; definitions that are too big are split along their children (a class into its methods), and every chunk records its scope (`class Flask > function wsgi_app`) and the names it defines. The header line `File: app.py · in class Flask` goes into the embedded text. A coverage check guarantees no byte of the file is lost; any file that fails it falls back to the old splitter.
- **Trade-off:** more code and 11 small native packages; languages without a grammar still use the character splitter.
</details>

<details>
<summary><b>14 · Incremental re-index</b> — embed only what changed</summary>

- Every chunk stores the sha256 of its file; each collection stores its embedding model, chunker version and commit. On re-index, chunks of byte-identical files are copied — embedding included — with one `INSERT … SELECT` inside Postgres, and only new or changed files are chunked and embedded. Same commit → done in seconds. The result is still built in `__tmp` and swapped in atomically.
- **Trade-off:** a change of model or chunker version forces a full re-index (detected automatically).
</details>

<details>
<summary><b>15 · Reranker on only where it fits</b> — measured, not assumed</summary>

- **Measured peak RAM of one process:** API + embedding model while indexing ≈ **400 MB**; API + embedding model + reranker, chat only ≈ **410 MB**; all of that **while indexing** ≈ **510–610 MB** — over Render's 512 MB.
- **Decision:** `RERANKER_ENABLED` defaults to *auto*: on when indexing runs in a separate worker (`RUN_INDEXER_IN_API=false`), off when the single free service does both. `true` forces it on for 1 GB+ instances.
- **Effect** (3 external repos, 106 questions, same indexes): before the test-file weighting (decision 17) it lifted **Hit@1 55.6 % → 63.8 %** and **MRR 0.68 → 0.72**. With the weighting, hybrid search alone already reaches **Hit@1 76.3 %**, and the reranker adds little: **Hit@1 76.3 % → 77.2 %**, MRR about equal (0.84), file recall **90.7 % → 86.9 %**. The cross-encoder is trained on web text, so it is good at picking the best chunk but occasionally buries a right file that keyword search ranked high. Fusing its order with the hybrid order (RRF) was tried and was worse on MRR for all three repos, so it was dropped.
</details>

<details>
<summary><b>16 · Same-origin API through a Vercel rewrite</b> — so the cookie works everywhere</summary>

- **Context:** the frontend (vercel.app) and backend (onrender.com) are different sites; Safari and Firefox block third-party cookies, so an HttpOnly login cookie set by the backend would never be sent.
- **Decision:** `frontend/vercel.json` rewrites `/api/*` to the backend, and the backend's public URL becomes `https://<frontend>/api`. The cookie is first-party, `SameSite=Lax`, scoped to `/api`; unsafe requests must also carry `X-Requested-With: ghgpt` (CSRF). The same proxy exists in `vite.config.ts` for local development.
- **Trade-off:** one extra hop through Vercel's edge, and the GitHub OAuth callback URL moves to the frontend domain.
</details>

<details>
<summary><b>17 · Test files and changelogs rank lower</b> — found by the eval, not guessed</summary>

- **Context:** on Express, the right file was ranked first for only **32 %** of questions. Per-question results showed why: `test/res.status.js` repeats `res.status` far more often than `lib/response.js`, which implements it, and `History.md` mentions every API. Keyword search rewards that repetition.
- **Decision:** in the hybrid SQL, the fused score of test files (`test/`, `tests/`, `__tests__/`, `*.test.*`, `*.spec.*`, `test_*.py`, `*_test.go`) and changelogs (`History.md`, `CHANGELOG`, `NEWS` …) is multiplied by **0.5** (`TEST_FILE_WEIGHT`, `CHANGELOG_WEIGHT`), and the reranker applies the same weight to its probability. A question that mentions tests, specs, versions or changes keeps them at full weight.
- **Effect** (hybrid, no reranker): Express Hit@1 **32.4 % → 67.6 %**, Hit@5 **76.5 % → 97.1 %**, MRR **0.48 → 0.80**; requests Hit@1 **58.3 % → 80.6 %**; Flask **75.0 % → 80.6 %**; nothing got worse. No expected answer in the 134 questions is a test or changelog file.
- **Trade-off:** the weight was picked on this eval set (0.5 and 0.7 were tried; 0.5 was equal or better everywhere), so these numbers are optimistic; a question about a test that doesn't say "test" now finds it lower.
- **Checked on held-out data** (decision 20): on axios, written after the weight was frozen, switching the weight off drops Hit@8 from **50.0 % to 41.7 %** and file recall from 41.7 % to 36.6 %. The gain carries over to a repo it was never tuned on, and only 1 of the 234 chunks retrieved there was a test file.
</details>

<details>
<summary><b>18 · Chat history saved on the server</b> — not only in one browser</summary>

- **Decision:** a `chats` table holds one JSON document per (user, repo). The frontend saves a chat ~1 s after an answer finishes (or a 👍/👎), never mid-stream, and loads it when the repo is opened. `localStorage` stays as a cache; changes the server hasn't confirmed are flagged, so a reload or an asleep server never loses them. Old chats from before this change are uploaded the first time.
- **Rules:** only the owner can read or write a chat, only for repos in their list; ≤ 60 messages × 20,000 chars, trimmed by the client to fit the 256 KB body cap; 60 saves / min; removing a repo deletes its chat.
- **Trade-off:** last write wins — two tabs answering at the same moment keep only the later chat.
</details>

<details>
<summary><b>19 · Free keep-alive, and API docs only on localhost</b></summary>

- **Keep-alive:** `.github/workflows/keep-alive.yml` pings `/health` every 5 minutes from 02:00 to 19:59 UTC. `/health` never touches the database, so Neon still suspends when idle. About 18 h a day ≈ 560 of Render's 750 free hours a month; the job never fails (a sleeping backend is only a warning), so it sends no e-mails.
- **API docs:** `/docs`, `/redoc` and `/openapi.json` are on only when `BACKEND_URL` is on localhost (`API_DOCS=true/false` forces it), so production doesn't hand out a map of every endpoint.
</details>

<details>
<summary><b>20 · A held-out eval set</b> — the honest number</summary>

- **Context:** every setting (RRF, k, routing, the 0.5 weight, the reranker) was chosen by looking at results on `eval/questions.json`, so those scores are partly fitted to it.
- **Decision:** `eval/heldout.json` holds **36** questions about [axios](https://github.com/axios/axios) v1.22.0 (JavaScript, a large `tests/` folder, a 2,000-line changelog, docs in four languages), written **after** the settings were frozen at commit `7e81054` and run once. It is only for reporting: a setting changed because of it would make it tuning data, and a new held-out set would be needed. A test checks it never shares a repo or question id with the tuning set.
- **Result:** Hit@1 **16.7 %**, Hit@8 **50.0 %** (hybrid, as on the live site), far below the tuned repos. The per-question results show why: **29 of the 36 top-ranked chunks are prose** (the English docs, `README.md`, pre-release notes, the migration guide and threat model) and only 6 are source, which explain each feature in plain words that match the question better than the code. Test files are no longer the problem.
- **Answers:** judged by an LLM, **63.9 %** of held-out answers are correct (78.1 % on the tuned repos), with 81.0 % of their claims supported by the retrieved text. Of the 18 questions where the source file wasn't retrieved, **8 were still answered correctly** from the docs, so retrieval alone understates quality here, but the gap to the tuned repos is real.
- **Trade-off:** weighting docs down would likely help, but it has to be shown on a *new* held-out repo, not this one.
</details>

### Trade-offs at a glance

| Chose | Over | Gained | Gave up |
| :-- | :-- | :-- | :-- |
| Hybrid + RRF | vector only | exact identifiers + concepts | slightly heavier SQL |
| Exact vector scan | HNSW index | 100 % recall, no tuning | doesn't scale to millions of chunks |
| Local arctic-embed-xs (ONNX) | embedding API / code model | ₹0, fits 512 MB, 512-token window | general-purpose, not code-trained |
| Postgres job queue | in-memory / Redis queue | survives restarts, multi-worker, no new service | polling, a few extra queries |
| JWT + token version | server sessions | one cached lookup, sign-out everywhere | other processes see a sign-out within 30 s |
| Reranker auto-off on 512 MB | always on | no out-of-memory crashes | better ordering only on separate-worker setups |
| tree-sitter chunks | character splitter | whole functions, scope in every chunk | 11 native grammar packages |
| Commit pinning | always latest code | stable line citations | needs re-index for new code |
| Prompt-based citations | post-hoc verification | simple, cheap | trusts the model's markers |
| Test / changelog weight 0.5 | all files equal | implementation ranks above its tests | test questions must say "test" |
| Chats in Postgres | `localStorage` only | history on every device | one small write per answer |

---

## 🛡️ Security hardening

| Threat | Fix |
| :-- | :-- |
| Malicious symlink reads server secrets | symlinks and out-of-repo paths skipped |
| Two repos colliding into one index / cross-user overwrite | server-side `owner/repo` + SHA-256 naming |
| Huge repo crashes the 512 MB server | size check fails closed, file / chunk caps |
| Stuck clone or credential prompt blocks the pipeline | 120 s timeout, `GIT_TERMINAL_PROMPT=0` |
| Forgotten env var makes tokens forgeable | `JWT_SECRET` required, ≥ 32 chars |
| Path tricks in collection names / git option injection via `ref` | strict name and ref patterns (never starting with `-`), `--` before every URL, server-generated names |
| Token theft through XSS | token only in an **HttpOnly** cookie; answers can't load images, and only github.com links are clickable |
| CSRF on the cookie | `SameSite=Lax` + required `X-Requested-With` header on unsafe methods |
| Login CSRF (attacker's account forced on a victim) | OAuth `state` signed **and** bound to a nonce cookie in the browser that started the login |
| Stolen token stays valid after sign-out | `ver` claim + per-user token version; sign-out revokes all tokens; 4-hour lifetime |
| One user burning the shared LLM quota | slowapi per-user limits: chat 10/min · 150/day, indexing 5/min · 30/day, login 20/min per IP |
| Huge request bodies | 256 KB body cap (413), 4,000-char questions, ≤ 20 history messages |
| Error messages leaking internals | generic message + request id (`X-Request-ID`); full traceback only in the server log |
| Probing which repos are indexed | job status only for users who requested / have the repo; others get 404 |
| Reading other users' chats | a chat is read and written only by its owner, only for repos in their list; size-capped, 60 saves / min |
| A ready-made map of every endpoint | `/docs`, `/redoc`, `/openapi.json` off in production (on for localhost only) |
| Prompt injection from repository files | repo text fenced as untrusted data the model must never obey; the fence can't be closed from inside a file |

---

<a id="limits"></a>

## 📏 Limits & performance

| Limit | Value |
| :-- | --: |
| Repo size (checked before cloning) | 150 MB |
| Clone timeout | 120 s |
| Indexable files | 1,500 |
| Chunks per repo | 8,000 |
| File size | 200 KB |
| Queued indexing jobs | 20 (1 running at a time, all processes) |
| Retrieved chunks | 8 (6 for identifier questions) + overview |
| Relevance cut-off (cosine distance) | 0.8 |
| Chat memory | 6 messages × 1,500 chars |
| JWT lifetime | 4 h |
| Chat rate limit | 10 / min · 150 / day per user |
| Request body · question | 256 KB · 4,000 chars |
| Saved chat per repo | last 60 messages (≤ 200 KB) |
| Peak RAM while indexing (reranker auto-off) | ~400 MB of 512 MB |

```mermaid
pie showData
    title Chunks in one JS repo before lockfile filtering (measured during development)
    "package-lock.json" : 75
    "Actual source + docs" : 25
```

---

## 🧰 Tech stack

| Layer | Technology |
| :-- | :-- |
| Frontend | React 18, TypeScript 5, Vite 5, Tailwind CSS 3, react-markdown + remark-gfm, highlight.js, lucide-react |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic v2 + pydantic-settings, slowapi, Postgres job queue + worker |
| RAG | LangChain (`text-splitters`, `core` LCEL, `postgres`, `groq`, `openai` for the optional fallback), tree-sitter |
| Search | PostgreSQL + pgvector (Neon) + Postgres full-text search, SQLAlchemy + psycopg 3 |
| Embeddings | `snowflake-arctic-embed-xs` via fastembed (ONNX, no PyTorch); `ms-marco-MiniLM-L-6-v2` cross-encoder for re-ranking |
| LLM | Groq — `openai/gpt-oss-120b` (answers), `openai/gpt-oss-20b` (query rewriting) |
| Auth | GitHub OAuth 2.0, PyJWT (HS256) in an HttpOnly cookie, token versions for revocation |
| Testing | pytest — unit tests + Postgres/pgvector integration tests; retrieval eval script |
| Hosting | Vercel · Render (Docker) · Neon — auto-deploy on push to `main` |

---

## 🧪 Testing & evaluation

```bash
cd backend-v2
python -m pytest -q tests                                     # 196 tests, no network or DB
TEST_DATABASE_URL=postgresql://... python -m pytest -q tests  # + 24 Postgres/pgvector integration tests (throwaway DB!)

cd ../frontend
npm test                                                      # 46 Vitest tests (chat sync, citations, URLs, login redirect)
```

Covered: line-range mapping, citations, the keyword-query builder, hybrid search + RRF, the relevance gate, query routing, tree-sitter chunking and notebooks, the reranker and LLM fallbacks, the job queue (claims, parallel limit, crash recovery), incremental re-indexing (only changed files embedded, a failed re-index keeps the old index), cookie auth / CSRF / token revocation, OAuth state binding, rate limits, body limits, error hiding, access control, prompt-injection fencing, saved chats (ownership, limits, sync rules), test-file weighting and gpt-oss citation markers.

**Retrieval evaluation** — `eval/questions.json` holds **134** hand-written questions with the files that contain each answer and a reference answer: 28 about this repository, and 106 about three external projects the pipeline was never tuned on — [requests](https://github.com/psf/requests) v2.34.2, [express](https://github.com/expressjs/express) v5.3.0 and [flask](https://github.com/pallets/flask) 3.1.3, pinned to tags so the ground truth never drifts. `scripts/eval.py` runs them through the real pipeline and reports **Hit@1 / Hit@5 / Hit@k**, **MRR** and **file recall**, broken down by question route and tag; with an LLM it also judges correctness and **faithfulness** (share of the answer's claims supported by the retrieved code). This repository contains its own question file, which repeats every question word for word, so that one file is left out of this repo's results (`exclude_files`) — otherwise it ranks first for every question.

| Repo (k = 8) | Hit@1 | Hit@5 | MRR | File recall |
| :-- | --: | --: | --: | --: |
| this repo — hybrid | 60.7 % | 92.9 % | 0.74 | 82.1 % |
| this repo — hybrid + reranker | 57.1 % | 92.9 % | 0.74 | 81.5 % |
| requests — hybrid | 80.6 % | 88.9 % | 0.85 | 87.3 % |
| requests — hybrid + reranker | 77.8 % | 100 % | 0.86 | 91.7 % |
| express — hybrid | 67.6 % | 97.1 % | 0.80 | 89.0 % |
| express — hybrid + reranker | 70.6 % | 82.4 % | 0.76 | 81.6 % |
| flask — hybrid | 80.6 % | 100 % | 0.89 | 95.8 % |
| flask — hybrid + reranker | 83.3 % | 94.4 % | 0.89 | 87.5 % |

*Retrieval only, measured locally on the same indexes (arctic-embed-xs + tree-sitter chunks), with test files and changelogs weighted ×0.5 (decision 17). Before that weighting, hybrid search scored Hit@1 58.3 % on requests, 32.4 % on express and 75.0 % on flask. The live site runs without the reranker (decision 15).*

**Held-out set** — these repos shaped the settings, so the numbers above are optimistic. `eval/heldout.json` has **36** questions about [axios](https://github.com/axios/axios) v1.22.0, written after every setting was frozen and run once, with nothing changed afterwards (decision 20):

| axios, held out (k = 8) | Hit@1 | Hit@5 | Hit@8 | MRR | File recall |
| :-- | --: | --: | --: | --: | --: |
| hybrid (live site) | 16.7 % | 44.4 % | 50.0 % | 0.28 | 41.7 % |
| hybrid + reranker | 19.4 % | 47.2 % | 55.6 % | 0.30 | 49.1 % |
| hybrid, test/changelog weight off | 13.9 % | 41.7 % | 41.7 % | 0.24 | 36.6 % |

*Much lower than on the tuned repos: on axios the docs and `README.md` take the top places (29 of 36 rank-1 chunks are prose, 6 are source). The test-file weighting still helps (+8.3 points Hit@8), and the reranker adds a little.*

**Answer quality (LLM-judged)** — retrieval scores say nothing about whether the *answer* is right, so each answer is also graded against the reference answer, on 1–5 (correct = 4 or 5), together with **faithfulness**: the share of its claims that the retrieved code supports. Answers come from `openai/gpt-oss-120b` (as on the live site, hybrid search, no reranker); the grader is a different model family, `qwen/qwen3.8-27b`, so no model grades its own answers.

| Set | Questions | Correct (≥ 4) | Mean score | Faithfulness | Source file in top 8 |
| :-- | --: | --: | --: | --: | --: |
| this repo | 8 | 87.5 % | 3.88 | 82.5 % | 87.5 % |
| requests | 8 | 62.5 % | 3.88 | 71.1 % | 75.0 % |
| express | 8 | 75.0 % | 4.25 | 88.7 % | 100 % |
| flask | 8 | 87.5 % | 4.38 | 88.3 % | 100 % |
| **tuned repos, total** | **32** | **78.1 %** | **4.09** | **82.7 %** | 90.6 % |
| **axios, held out** | **36** | **63.9 %** | **3.81** | **81.0 %** | 50.0 % |

*8 questions per tuned repo (`--sample 8`, spread evenly over each set) and all 36 held-out questions, run in December 2026 within Groq's free daily limits. With 8 questions per repo, one question moves a repo's figure by 12.5 points, so compare the totals. Of the 7 wrong answers on the tuned repos, 5 were partial (score 3); the 2 scored 1 both followed a retrieval miss: one said it couldn't see the code, the other (about `requests.help`) claimed the module doesn't exist. On axios, 8 of the 18 questions whose source file was missed were still answered correctly from the docs, and no answer scored 1.*

```bash
python scripts/eval.py --index --retrieval-only              # index missing repos, then score (no LLM calls)
python scripts/eval.py --retrieval-only --no-rerank          # A/B the reranker
python scripts/eval.py --questions eval/heldout.json --index --retrieval-only --no-rerank   # held-out set
python scripts/eval.py --sample 8 --judge-model <another model>          # + answers judged by an LLM
python scripts/eval.py --sample 8 --judge-model <another model> --resume <run id>   # after a daily limit
```

For judged runs, every answer comes from `LLM_MODEL`: the app's 429 fallback to another model is off, so a run never mixes two models. A per-minute rate limit is waited out. A daily limit stops the run cleanly, and `--resume` continues it later without asking any question twice. `--sample N` picks N questions spread evenly over each set, the same ones every time. Judging with a different model than the one answering avoids a model grading its own answers, and on Groq it uses a separate daily token budget.

---

<a id="run-it"></a>

## 🚀 Run it locally

<details>
<summary><b>Setup (≈ 10 minutes)</b></summary>

**Prerequisites:** Python 3.12+, Node.js 18+, Git, a free [Neon](https://neon.tech) database, a free [Groq](https://console.groq.com/keys) API key, a GitHub OAuth App.

```bash
git clone https://github.com/Aditya09Goyal/github-GPT-using-RAG.git
cd github-GPT-using-RAG
```

**Database (once)** — in the Neon SQL editor: `CREATE EXTENSION IF NOT EXISTS vector;`

**GitHub OAuth App** — https://github.com/settings/applications/new · Homepage `http://localhost:3000` · Callback `http://localhost:3000/api/auth/github/callback` (through the Vite proxy, so the login cookie is first-party)

**Backend**

```bash
cd backend-v2
cp .env.example .env            # fill in values below
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)
pip install uv && uv pip install -r pyproject.toml
uvicorn app.main:app --reload --reload-dir app --port 8000
```

**Frontend** (new terminal)

```bash
cd frontend
cp .env.example .env            # VITE_API_BASE_URL=/api  (proxied to http://localhost:8000)
npm install
npm run dev                     # http://localhost:3000
```

Generate a JWT secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`
</details>

<details>
<summary><b>Environment variables</b></summary>

| Variable | Required | Purpose |
| :-- | :-: | :-- |
| `GROQ_API_KEY` | ✅ | LLM |
| `DATABASE_URL` | ✅ | Neon connection string (direct, non-pooled) |
| `JWT_SECRET` | ✅ | signs login tokens — **no default**, ≥ 32 chars |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | ✅ | OAuth App |
| `BACKEND_URL` | ✅ | the backend **as the browser sees it**: `http://localhost:3000/api` locally, `https://<frontend>/api` in production (OAuth callback + cookie path) |
| `FRONTEND_URL` | ✅ | where users land after login |
| `CORS_ORIGINS` | ✅ | allowed frontend origins (comma-separated; only needed for direct, non-proxied calls) |
| `GITHUB_TOKEN` | recommended | classic token, no scopes — GitHub API 60 → 5,000 req/h |
| `RUN_INDEXER_IN_API` | – | `true` (default): one service does everything; `false`: run `python -m app.worker` separately (turns the reranker on) |
| `RERANKER_ENABLED` | – | empty = auto (see decision 15), `true` / `false` to force |
| `API_DOCS` | – | empty = auto: `/docs` on when `BACKEND_URL` is localhost, off in production; `true` / `false` to force |
| `FALLBACK_LLM_BASE_URL` / `_API_KEY` / `_MODEL` | – | optional OpenAI-compatible provider used if every Groq model fails |
| `RATE_LIMIT_STORAGE_URI` | – | `memory://` (default, per process); `redis://…` to share limits across instances |
| `VITE_API_BASE_URL` | – (frontend) | default `/api`; only set a full URL if you can't proxy |

**Tunables** (override via env): `CHUNK_SIZE`=1000 · `CHUNK_OVERLAP`=200 · `RETRIEVER_TOP_K`=8 · `TOP_K_SYMBOL`=6 · `SEARCH_MODE`=hybrid · `RRF_K`=60 · `HYBRID_CANDIDATES`=40 · `RERANK_CANDIDATES`=20 · `MAX_VECTOR_DISTANCE`=0.8 · `HISTORY_MAX_MESSAGES`=6 · `HISTORY_MAX_CHARS`=1500 · `MAX_REPO_MB`=150 · `MAX_FILES`=1500 · `MAX_CHUNKS`=8000 · `EMBED_BATCH_SIZE`=64 · `JWT_EXPIRE_HOURS`=4 · `RATE_LIMIT_CHAT`=10/minute;150/day · `RATE_LIMIT_INDEX`=5/minute;30/day · `RATE_LIMIT_CHAT_SAVE`=60/minute · `TEST_FILE_WEIGHT`=0.5 · `CHANGELOG_WEIGHT`=0.5 · `MAX_REQUEST_BYTES`=256000

Local and production need **separate OAuth Apps** (a callback URL is bound to one host). Never commit `.env`.
</details>

<details>
<summary><b>API reference</b></summary>

| Method | Endpoint | Auth | Description |
| :-- | :-- | :-: | :-- |
| `GET` | `/health` | – | liveness |
| `GET` | `/auth/github/login` | – | redirect to GitHub |
| `GET` | `/auth/github/callback` | – | OAuth callback → sets the HttpOnly login cookie → frontend `/#login=ok` |
| `GET` | `/auth/me` | login | current user |
| `POST` | `/auth/logout` | – | revokes all the user's tokens, clears the cookie (`204`) |
| `GET` | `/repos` | login | caller's repos (incl. `ref`, `commit_sha`) |
| `POST` | `/repos` | login | add / index (optional `ref`: branch, tag or full SHA; `force` = re-index changed files) → `202` + job |
| `GET` | `/repos/{name}/status` | login | `queued · running · done · failed`, progress — only for requesters / owners |
| `DELETE` | `/repos/{name}` | login | remove from caller's list (vectors deleted when unreferenced) |
| `POST` | `/chat` | login | answer + cited sources (JSON) |
| `POST` | `/chat/stream` | login | SSE: `sources` → `token`… → `sources` (cited) → `done` |
| `GET` | `/chats/{name}` | login | your saved chat with this repo (`{"messages": [...]}`) |
| `PUT` | `/chats/{name}` | login | replace your saved chat (`{"messages": [...]}`, ≤ 60; empty list deletes it) |

Interactive docs (`/docs`) are served only when the API runs on localhost.

"login" = the browser's cookie (unsafe methods also need `X-Requested-With: ghgpt`) **or** `Authorization: Bearer <token>` for scripts.

```bash
curl -X POST $API/repos -H "Authorization: Bearer $JWT" -H "Content-Type: application/json" \
  -d '{"repo_url":"https://github.com/pallets/flask","ref":"3.1.3"}'
# 202 → {"collection_name":"pallets-flask-3-1-3-4d48cffb","status":"queued",...}
```

Status codes: `202` accepted · `401` not signed in / expired / signed out · `403` repo not in your list or missing CSRF header · `404` job/collection not found · `409` still indexing (delete) or being upgraded to the new embedding model (chat) · `413` body too large · `422` invalid body · `429` rate limit (with `Retry-After`) · `503` indexing queue full. Every response carries `X-Request-ID`.
</details>

<details>
<summary><b>Deployment</b></summary>

| Part | Platform | Settings |
| :-- | :-- | :-- |
| Database | Neon (free) | `CREATE EXTENSION vector;` — tables and migrations are created automatically on startup |
| Backend | Render (free, Docker) | `backend-v2/Dockerfile`, health check `/health`, all backend env vars; `BACKEND_URL=https://github-gpt-using-rag.vercel.app/api` |
| Frontend | Vercel (free) | root `frontend`, preset Vite; `frontend/vercel.json` rewrites `/api/*` to the Render URL; `VITE_API_BASE_URL` unset (defaults to `/api`) |
| OAuth | GitHub OAuth App (production) | callback `https://github-gpt-using-rag.vercel.app/api/auth/github/callback` |
| Worker (optional) | a second service, same image | command `python -m app.worker`, same env vars; set `RUN_INDEXER_IN_API=false` on the API (turns the reranker on) |
| Keep-alive | GitHub Actions (free for public repos) | `.github/workflows/keep-alive.yml` pings `/health` every 5 min, 02:00–19:59 UTC — nothing to configure |

Push to `main` → Render and Vercel redeploy. Both models are downloaded at Docker build time, so startup is fast. Tables and migrations are created on startup; repos indexed with the old embedding model re-index themselves the first time someone asks about them.
</details>

<details>
<summary><b>Project structure</b></summary>

```
github-GPT-using-RAG/
├── .github/workflows/keep-alive.yml   # pings the free backend so it doesn't sleep
├── backend-v2/
│   ├── app/
│   │   ├── main.py                # FastAPI app, lifespan (migrations, worker), middleware, routers
│   │   ├── worker.py              # indexing worker (in the API or `python -m app.worker`)
│   │   ├── core/                  # config, auth (cookie JWT + CSRF), rate limits, errors + request ids, db
│   │   ├── api/
│   │   │   ├── routes_auth.py     # GitHub OAuth login / callback / me
│   │   │   ├── routes_repo.py     # repos: index (queue), status, list, remove
│   │   │   ├── routes_chat.py     # /chat and /chat/stream (SSE)
│   │   │   └── routes_history.py  # saved chats: GET / PUT /chats/{name}
│   │   ├── schemas/               # request / response models
│   │   └── services/
│   │       ├── github_loader.py   # clone a branch / tag / commit with timeout, symlink-safe filtering
│   │       ├── code_chunker.py    # tree-sitter chunks: whole definitions, scope, symbols
│   │       ├── chunker.py         # file → chunks (+ notebooks, fallback splitter, file hashes)
│   │       ├── indexer.py         # one job: clone → reuse unchanged files → embed → atomic swap
│   │       ├── jobs.py            # Postgres job queue (advisory-lock claims, heartbeats)
│   │       ├── overview.py        # repo overview chunk (full / compact)
│   │       ├── embeddings.py      # fastembed (ONNX) singleton + query prefix
│   │       ├── vectorstore.py     # pgvector, full-text column, hybrid SQL (RRF), chunk copy, atomic swap
│   │       ├── query_router.py    # symbol / concept / architecture routes
│   │       ├── retriever.py       # keyword query, hybrid search, relevance gate, rerank
│   │       ├── reranker.py        # cross-encoder (auto-on where RAM allows)
│   │       ├── rag_chain.py       # condense → route → retrieve → fenced prompt → LLM (+ fallbacks) → cited sources
│   │       ├── chats.py           # saved chat history (one JSON row per user + repo)
│   │       ├── users.py           # token versions (sign-out everywhere)
│   │       └── user_repos.py      # per-user repo list + indexed commit / ref
│   ├── eval/questions.json        # 134 evaluation questions on 4 repos (used for tuning)
│   ├── eval/heldout.json          # 36 held-out questions on axios (report only, never tuned on)
│   ├── scripts/                   # eval.py (Hit@k, MRR, recall, faithfulness), download_models.py
│   ├── tests/                     # 220 pytest tests (24 need Postgres)
│   └── Dockerfile
└── frontend/
    ├── vercel.json                # /api/* → backend (same-origin cookie)
    └── src/
    ├── App.tsx                    # layout, auth (cookie + /auth/me), chat streaming, re-index
    ├── api/client.ts              # typed client, job polling, SSE parser
    ├── lib/                       # auth, repo URLs (commit-pinned), chat sync, file cache, storage
    │   └── __tests__/             # 46 Vitest tests
    └── components/                # IndexPanel, ChatView, Citations, Sidebar, FileView, Markdown
```
</details>

---

## 🚧 Known limitations

- Public repositories only (any branch, tag or commit).
- The reranker is off on the single 512 MB service (it only fits with a separate worker). With the test-file weighting it adds ~1 point of Hit@1 on the tuned repos, and on the held-out set +2.8 points Hit@1 and +7.4 points file recall.
- Rate limits are counted per process (`memory://`); several API instances need `RATE_LIMIT_STORAGE_URI=redis://…`.
- A separate worker polls the queue every 5 s, which keeps a Neon database awake; the in-API worker only checks every 10 minutes when idle.
- Citations rely on the model emitting `[n]` markers (gpt-oss's own `【1†L5-L9】` style is converted to `[1]`); the 0.8 relevance cut-off isn't tuned on the eval set yet.
- Settings were tuned on `eval/questions.json`, so its numbers are optimistic. On the held-out axios set retrieval finds the source file in the top 8 for only half the questions: docs and the README outrank the code on documentation-heavy repos (decision 20).
- The keep-alive covers 18 h a day; at night the first visit still waits for a cold start. GitHub pauses scheduled workflows after 60 days without a commit.
- The embedding model is general-purpose, not code-trained (code models don't fit in 512 MB).
- Prompt injection is mitigated (fenced untrusted content, no images, GitHub-only links), not impossible — the pipeline is read-only with no tools, which limits the impact.
- The evaluation questions and reference answers were written by one team; answers are graded by an LLM, not by people, on a sample (68 of 170 questions), and not in CI.
- When retrieval misses, the model usually says it can't see the code, but it can overclaim: once it said a module doesn't exist because it wasn't retrieved.

## 🗺️ Roadmap

- [x] **Cross-encoder re-ranking** — 20 candidates → top k (auto-on where RAM allows)
- [x] **AST chunking (tree-sitter)** with scope and symbol names as metadata
- [x] **Incremental re-index** — per-file hashes, unchanged chunks copied
- [x] **Per-user rate limits** (slowapi, sliding window)
- [x] **Persistent job queue** (Postgres) + multiple workers
- [x] **Branch / tag / commit selection**
- [x] **Chat history on the server** — follows the user to any device
- [x] **Frontend tests** (Vitest) and a free keep-alive for the backend
- [x] **Held-out eval set** — written after tuning, run once (decision 20)
- [ ] **Docs vs code weighting** for documentation-heavy repos, validated on a new held-out repo
- [ ] **Code-specific embeddings** once a small enough model exists, compared on the eval set
- [ ] **GitHub webhooks** — re-index on push
- [ ] **Agent mode** — LLM tools to open files, grep and list directories
- [ ] **Private repos** via OAuth `repo` scope (per-user collections)
- [ ] **Eval in CI** — fail a PR if Hit@k drops; LLM tracing (Langfuse)

---

## 👥 Contributors

| Name | GitHub |
| :-- | :-- |
| Aditya Goyal | [@Aditya09Goyal](https://github.com/Aditya09Goyal) |
| Satvik Vansh | [@satvikxvansh](https://github.com/satvikxvansh) |

<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:26215C,50:534AB7,100:D85A30&height=120&section=footer" width="100%" alt="footer"/>

</div>
