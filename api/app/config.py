"""Runtime settings, all from environment variables (see api/.env.example)."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv() -> None:
    """Load api/.env for local runs. Real environment variables (Render) always win."""
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for raw in env.read_text(encoding="utf-8").splitlines():
            if "=" in raw and not raw.lstrip().startswith("#"):
                k, v = raw.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_dotenv()


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    # LLM: any OpenAI-compatible provider. groq (default) | deepinfra | fake (scripted offline stand-in).
    llm_provider: str = os.getenv("LLM_PROVIDER", "groq")
    deepinfra_api_key: str = os.getenv("DEEPINFRA_API_KEY", "")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "")          # empty = provider default (see services/llm.py)
    llm_base_url: str = os.getenv("LLM_BASE_URL", "")    # empty = provider default
    llm_timeout_s: float = float(os.getenv("LLM_TIMEOUT_S", "15"))
    # Reasoning models (gpt-oss): keep thinking short so the first spoken word stays fast.
    llm_reasoning_effort: str = os.getenv("LLM_REASONING_EFFORT", "low")

    # Embeddings (Gemini). Without a key, recall falls back to full-text only.
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    embed_model: str = os.getenv("EMBED_MODEL", "gemini-embedding-001")
    embed_dims: int = int(os.getenv("EMBED_DIMS", "768"))  # must match vector(768) in the schema
    # Vector-side relevance gate for recall. Measured on gemini-embedding-001 (768 dims) with
    # scripts/check_recall.py: real complaints >= 0.68, off-topic lines <= 0.61.
    recall_min_similarity: float = float(os.getenv("RECALL_MIN_SIMILARITY", "0.65"))
    embed_timeout_s: float = float(os.getenv("EMBED_TIMEOUT_S", "1.0"))

    # Web research (HITL, Tavily). Without a key the app never offers an internet search.
    tavily_api_key: str = os.getenv("TAVILY_API_KEY", "")
    research_timeout_s: float = float(os.getenv("RESEARCH_TIMEOUT_S", "8"))

    # Supabase. Without SUPABASE_URL the API runs on an in-memory copy of the seed data.
    supabase_url: str = os.getenv("SUPABASE_URL", "").rstrip("/")
    # new-style secret key (sb_secret_...) or a legacy service_role JWT; either works
    supabase_service_key: str = os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

    # Web
    cors_origins: list[str] = field(default_factory=lambda: _list("CORS_ORIGINS", "http://localhost:5173"))
    garage_name: str = os.getenv("GARAGE_NAME", "Raju Auto Works")
    default_mechanic_id: str = os.getenv("DEFAULT_MECHANIC_ID", "00000000-0000-0000-0000-000000000001")
    default_labour_inr: int = int(os.getenv("DEFAULT_LABOUR_INR", "150"))

    # Abuse limits (audit C7). JOB_TOKEN_SECRET must be set (and stable) in production so job
    # tokens survive restarts; without it a random per-process secret is used.
    job_token_secret: str = os.getenv("JOB_TOKEN_SECRET", "")
    jobs_per_ip_per_hour: int = int(os.getenv("JOBS_PER_IP_PER_HOUR", "30"))
    turns_per_ip_per_minute: int = int(os.getenv("TURNS_PER_IP_PER_MINUTE", "40"))
    # The repair-memory and jobs lists have no login: only for synthetic demo data. Set false for
    # anything holding real customers until those screens sit behind authentication.
    demo_lists: bool = os.getenv("DEMO_LISTS", "true").lower() in ("1", "true", "yes")
    record_write_timeout_s: float = float(os.getenv("RECORD_WRITE_TIMEOUT_S", "4"))
    max_turns_per_job: int = int(os.getenv("MAX_TURNS_PER_JOB", "120"))
    max_active_jobs: int = int(os.getenv("MAX_ACTIVE_JOBS", "300"))
    job_idle_ttl_s: int = int(os.getenv("JOB_IDLE_TTL_S", "10800"))  # evict from memory after 3 h idle


settings = Settings()
