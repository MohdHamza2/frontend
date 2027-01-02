"""Environment-based configuration. Every value can be overridden via env var or backend/.env."""
import secrets
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: str = "./data"
    database_url: str = ""  # default: sqlite file inside data_dir; set a postgresql+psycopg:// URL in production
    qdrant_url: str = ""  # empty = embedded on-disk Qdrant inside data_dir
    qdrant_api_key: str = ""

    jwt_secret: str = ""  # empty = generated once and persisted in data_dir/jwt.secret
    jwt_ttl_minutes: int = 720
    cookie_secure: bool = False  # set true behind HTTPS
    public_url: str = ""  # the address people open, e.g. https://rag.example.com: single sign-on redirects go there
    # Single sign-on (OpenID Connect), see app/sso.py. On when issuer, client id and public_url are set.
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""  # empty for a public client (PKCE is always used)
    oidc_scopes: str = "openid email profile"
    oidc_label: str = "Sign in with SSO"
    oidc_auto_provision: bool = True  # create an account, with oidc_default_role, at a first sign-in; only when oidc_allowed_domains says whose
    oidc_default_role: str = "viewer"  # viewer or editor; admins are made by an admin
    oidc_allowed_domains: str = ""  # comma-separated email domains that may sign in and get an account; "*" = any address the provider vouches for; empty = existing accounts only
    oidc_require_verified_email: bool = True
    secrets_key: str = ""  # encrypts connector passwords and tokens; empty = derived from the session secret (changing either makes them unreadable)
    connector_allowed_hosts: str = ""  # comma-separated hosts on your own network a connector may reach (a database, a self-hosted wiki); public hosts need no entry
    storage_encryption_key: str = ""  # Fernet key; when set, stored originals are encrypted at rest
    cors_origins: str = "http://localhost:3000"
    # Sign-up creates a new organization. The first one is always allowed (first run); after that only when this is true.
    allow_registration: bool = False
    bootstrap_admin_email: str = ""  # optional first-run admin (dev convenience, never hardcoded)
    bootstrap_admin_password: str = ""

    # LLM: any OpenAI-compatible endpoint (Ollama, OpenAI, Groq, vLLM, LiteLLM ...)
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen3:8b"
    llm_reasoning_effort: str = "none"  # sent as reasoning_effort when non-empty (disables qwen3 thinking)
    llm_timeout: int = 300
    llm_price_in: float = 0.0  # USD per 1M prompt tokens (0 for local models)
    llm_price_out: float = 0.0
    vision_model: str = ""  # optional VLM on the same endpoint, e.g. gemma3:27b

    # Embeddings / reranker (fastembed ONNX, CPU). embed_base_url switches dense to an OpenAI-compatible API.
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_base_url: str = ""
    sparse_model: str = "Qdrant/bm25"
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # Entailment model (app/trust.py) that reads each claim of an answer against its sources, as "repo[@revision][:file.onnx]".
    # The default is 600 MB and takes about 1.7 s for a six-claim answer on 4 threads; ":onnx/model_int8.onnx" after the
    # same name is 150 MB and three times faster, and less accurate (benchmarks/RESULTS_CLAIMS.md). Empty: word-overlap check.
    nli_model: str = "onnx-community/ModernBERT-base-nli-ONNX@257f45d1807508f060b054de8bd22ce03640ddd3"
    nli_support: float = 0.85  # a claim is supported from this calibrated probability up; below, it is shown for checking
    nli_contradiction: float = 0.9  # a source contradicts a claim from this probability up

    # Image search (app/providers.py embed_images): pictures get a CLIP vector of their own, so a question can find a photo,
    # chart or diagram that has no readable text. Off by default: two more models (about 600 MB) and about 0.1 s a picture.
    visual_search: bool = False
    # Older versions of a document that stay searchable for "as of" questions (app/temporal.py). Each kept version costs its
    # share of the index; 0 drops a version's index the moment a newer one replaces it, as before.
    history_versions: int = 3
    # Audio and video (app/parsing.py): a Whisper model size for faster-whisper (tiny, base, small, medium), or empty to refuse these files.
    # Needs requirements-audio.txt; without the package the file types are not offered.
    transcribe_model: str = "small"
    transcribe_max_minutes: int = 60  # longer recordings are refused: decoded audio is held in memory (about 6 MB a minute at its peak)
    speakers: bool = True  # label who speaks ("Speaker 2: ...") when sherpa-onnx is installed (requirements-audio.txt); two models, 32 MB, fetched once
    speaker_threshold: float = 0.5  # clustering distance: lower hears more speakers, higher merges them
    speaker_min_seconds: float = 5.0  # a speaker heard for less than this in a whole recording is folded into the nearest one (0: off); benchmarks/RESULTS_SPEAKERS.md
    video_frames: int = 24  # changing frames of a video read as pictures (OCR, and a caption with VISION_MODEL); 0 reads the sound track only
    # Knowledge health reports (app/health.py)
    health_report_hours: int = 168  # how often a workspace gets a scheduled report, for organizations with a webhook on knowledge.report
    health_max_documents: int = 2000  # newest documents compared for disagreements in one report
    health_max_passages: int = 5000  # passages with figures whose neighbours are looked up
    health_same_topic: float = 0.6  # similarity above which two passages are compared sentence by sentence
    health_same_question: float = 0.82  # similarity above which two refused questions count as the same question
    nli_same_subject: float = 0.5  # share of the shorter text's content words the other must contain before a contradiction counts
    health_confirm_floor: float = 0.5  # pairs the entailment model scores from here up are put to the language model, surest first, and reported only if it agrees (0: no second reader)
    health_confirm_pairs: int = 40  # at most this many such questions to the language model per workspace and hour
    health_contradiction: float = 0.98  # only without the second reader: the entailment-model score from which a pair is reported. On a real corpus of 5,000 documents that alone reported separate studies as contradictions
    health_deep_pairs: int = 20  # passage pairs put to the language model in a deep report
    health_budget_s: int = 300  # seconds a report may spend comparing passages; it then reports how far it got
    clip_text_model: str = "Qdrant/clip-ViT-B-32-text"
    clip_vision_model: str = "Qdrant/clip-ViT-B-32-vision"
    visual_min_score: float = 0.28  # question-to-picture similarity below which a picture is not shown: keeps 82% of true matches, shows a picture for 6% of unrelated questions (benchmarks/RESULTS_VISUAL.md)
    max_upload_mb: int = 50
    # Reverse proxies between the client and this API (the bundled frontend counts as one). 0 = clients connect directly.
    trusted_proxy_hops: int = 0
    rate_limit_per_min: int = 300
    ingest_workers: int = 2
    # Threads each local model uses for one call. The library default (one per core) was measured at 5x the CPU for no gain:
    # reranking 30 passages took 523 ms and 10 s of CPU, against 493 ms and 2 s of CPU with 4. 0 = library default.
    model_threads: int = 4
    sso_local_providers: bool = False  # development only: a provider an organization adds may also be on this machine (http://localhost) or a private address
    agent_budget_seconds: int = 120  # an agent run takes no new step after this long (it also has at most 5 tool steps, and SQL stops after 5 s)
    graph_builds_per_hour: int = 20  # per organization: a graph costs one model call per chunk and does not count against the query quota
    pdf_tables: str = "ruled"  # off | ruled (tables drawn with lines, cheap) | docling (also tables without lines: needs requirements-docling.txt, seconds per page)
    db_pool_size: int = 10  # with db_max_overflow: connections one process may hold; at least the request threads (40)
    db_max_overflow: int = 30
    # Searches and answers in flight per API process. Model calls run one at a time in a process, so more only queue;
    # past this, a request waits up to busy_wait_seconds and is then refused with 503 instead of queueing without limit.
    max_busy_requests: int = 8
    busy_wait_seconds: float = 3
    # False when a separate `python -m app.worker` process runs the jobs (the compose stack); True runs them inside the API process.
    workers_inline: bool = True
    job_max_seconds: int = 7200  # a job running longer than this is hung: its lease is no longer renewed and another worker takes it
    job_lease_seconds: int = 120  # a job whose worker has not renewed its lease for this long is taken over by another worker
    worker_metrics_port: int = 9100
    redis_url: str = ""  # shared rate limits and concurrency slots for more than one API replica; empty = kept in this process
    ingest_max_attempts: int = 3

    @property
    def data(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{(self.data / 'app.db').as_posix()}"

    @property
    def secret(self) -> str:
        if self.jwt_secret:
            return self.jwt_secret
        f = self.data / "jwt.secret"
        if not f.exists():
            f.write_text(secrets.token_urlsafe(48))
        return f.read_text().strip()


settings = Settings()

# Retrieval defaults; a workspace can override any key (see Workspace.settings).
DEFAULT_RETRIEVAL = {
    "mode": "hybrid",  # hybrid | dense | sparse
    "top_k": 6,
    "candidate_k": 30,
    "rerank": True,
    "rewrite": True,  # rewrite follow-ups into standalone questions using chat history
    "expand": False,  # multi-query expansion
    "hyde": False,
    "decompose": False,
    "dynamic_k": True,
    "parent_child": True,
    "graph": False,
    "visual": True,  # also search pictures by what they show; only where VISUAL_SEARCH is on
    "graph_two_hop": False,  # also follow the entities the first step leads to (multi-hop questions)
    "graph_resolve": True,  # treat "Dr. Ines Varga", "I. Varga" and "Varga, Ines" as one entity (app/graph.py)
    "min_confidence": 0.0,  # an answer whose confidence is below this is marked as below the workspace's reliability cut (0: off; an evaluation run proposes values)
    "min_score": 0.002,  # rerank probability below which evidence is dropped (calibrated on benchmarks/, see docs)
    "exclude_suspicious": True,
    "chunk_strategy": "auto",  # auto | recursive | fixed | semantic | section | page
    "chunk_size": 800,
    "chunk_overlap": 120,
    "llm_model": "",
}
