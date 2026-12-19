from pydantic import BaseModel, Field, field_validator

# Only public GitHub repo URLs: https://github.com/owner/repo (optional .git or trailing /)
GITHUB_URL_PATTERN = r"^https://github\.com/[\w.-]+/[\w.-]+?(\.git)?/?$"

# Safe collection names: 3-63 chars, letters/digits/-/_ , must start and end with a letter or digit.
# This also stops names like "../../app" from being used as a folder path on the server.
COLLECTION_NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,61}[a-zA-Z0-9]$"

# A branch, tag or full 40-character commit SHA. Git allows more characters in ref names; this is
# the safe subset real repos use. It can never start with "-" (so it can't be read as a git option).
REF_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,99}$"


class IndexRepoRequest(BaseModel):
    """
    What the client sends to index a new GitHub repo.
    """

    repo_url: str = Field(
        ...,
        max_length=200,
        pattern=GITHUB_URL_PATTERN,
        description="Full GitHub repo URL, e.g. https://github.com/owner/repo",
    )
    ref: str | None = Field(
        None,
        pattern=REF_PATTERN,
        description="Branch, tag or full commit SHA to index. Empty = the default branch.",
    )
    collection_name: str | None = Field(
        None,
        description="Ignored — the server builds the name from repo_url (+ ref)",
    )
    force: bool = Field(
        False,
        description="Re-index even if this repo is already indexed (only changed files are re-embedded)",
    )

    @field_validator("ref", mode="before")
    @classmethod
    def _blank_ref_is_default_branch(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @field_validator("ref")
    @classmethod
    def _valid_git_ref(cls, v):
        if v is None:
            return v
        if ".." in v or v.endswith((".lock", "/", ".")) or "//" in v or "@{" in v:
            raise ValueError("not a valid branch, tag or commit name")
        return v


class IndexJobStatus(BaseModel):
    """
    Progress of a background indexing job (returned by POST /repos and GET /repos/{name}/status).
    """

    collection_name: str
    repo_url: str
    ref: str | None = None
    status: str  # queued | running | done | failed
    stage: str
    files: int
    chunks: int
    embedded: int
    error: str | None = None
    started_at: float
    commit_sha: str | None = None  # the exact commit that was indexed
