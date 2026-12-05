import os

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .constants import (
    DEFAULT_APP_ENV,
    DEFAULT_CLASSIFIER_MODEL_ID,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MEMORY_TTL,
    DEFAULT_MODEL_ID,
    DEFAULT_PORT,
    DEFAULT_REGION,
    DEFAULT_TEMPERATURE,
    PREFIX_AIMS,
    PREFIX_SESSION,
)


class Settings(BaseSettings):
    # Deployment environment namespace. Cloud Run must set this explicitly so
    # shared resources such as Redis and GCS cannot cross-pollute environments.
    APP_ENV: str = ""

    # Commit SHA baked in via the Dockerfile's GIT_SHA build arg (passed by the
    # deploy workflow from GITHUB_SHA); .git isn't copied into the image, so
    # this can't be read at runtime via `git rev-parse`.
    GIT_SHA: str = "unknown"

    # GCP Configuration
    PROJECT_ID: str | None = None
    REGION: str = DEFAULT_REGION
    VERTEX_LOCATION: str | None = None

    # Model Configuration
    MODEL_ID: str = DEFAULT_MODEL_ID
    TEMPERATURE: float = DEFAULT_TEMPERATURE
    MAX_TOKENS: int = DEFAULT_MAX_TOKENS
    MODEL_FALLBACKS: list[str] = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]
    AUTO_CONTINUE_ON_MAX_TOKENS: bool = True
    MAX_CONTINUATIONS: int = 2
    SUPPRESS_VERTEXAI_DEPRECATION: bool = True
    VALIDATE_MODEL_ON_STARTUP: bool = True

    # Continuation strategy tuning
    CONTINUE_TAIL_CHARS: int = 500
    CONTINUE_INSTRUCTION_ENABLED: bool = True
    MIN_CONTINUE_GROWTH: int = 10

    # Transport flag (REST vs SDK — currently always REST via genai SDK)
    USE_VERTEX_REST: bool = True

    # App Settings
    PORT: int = DEFAULT_PORT
    LOG_LEVEL: str = "INFO"
    DEBUG_MODE: bool = False
    ALLOWED_ORIGINS: list[str] = []

    # Logging configuration
    LOG_REQUEST_BODY_MAX: int = 1024
    LOG_HEADERS: bool = False
    LOG_RESPONSE_PREVIEW_MAX: int = 512
    EXPOSE_UPSTREAM_ERROR: bool = False

    # AIMS Coaching configuration
    AIMS_COACHING_ENABLED: bool = True
    AIMS_COACHING_DEFAULT: bool = False
    AIMS_CLASSIFIER_MODEL_ID: str = DEFAULT_CLASSIFIER_MODEL_ID
    # None sends no ThinkingConfig, leaving the model's own reasoning budget. This is what
    # production already runs, and a benchmark on 2026-08-29 says keep it.
    #
    # Measured on gemini-3.6-flash over 38 labelled turns from the transcript replay
    # suites (scripts/benchmark_classifier_configs.py), plus 76 blind, position-swapped
    # pairwise judgements of the coaching output against
    # docs/aims/classification-scoring-rules.md:
    #   "minimal" is ~32% faster end to end (mean turn 16.6s -> 11.4s) and ties on 74/76
    #   classification and 72/76 score judgements. But every non-tie went the same way:
    #   default won 2 classification and 4 score-calibration verdicts, "minimal" won none.
    #   "minimal" over-scores — awarding 3 where the rubric caps at 2 — and in one case
    #   credited autonomy support the clinician never gave. Material coaching errors ran
    #   4/38 cases for "minimal" against 1/38 for default.
    # For a tool whose whole output is the score and the coaching note, that trade is not
    # worth 5 seconds. Revisit if latency becomes the binding constraint.
    AIMS_CLASSIFIER_THINKING_LEVEL: str | None = None
    AIMS_CLASSIFIER_THINKING_BUDGET: int | None = None
    AIMS_CLASSIFY_CONTEXT_TURNS: int = 6
    AIMS_CLASSIFY_MAX_CONCERNS: int = 3

    # Per-call tuning for the latency/cost-sensitive JSON tasks. These were read with
    # os.getenv inside AimsCoachingHandler, so /config and /diagnostics could not see them
    # and they were untyped. AIMS_ENDGAME_TEMPERATURE and AIMS_ENDGAME_MAX_TOKENS are
    # deliberately absent: they were assigned and never read, because endgame detection
    # moved into ClassifierService.detect_endgame's shared classify call.
    AIMS_CLASSIFY_TEMPERATURE: float = 0.1
    AIMS_CLASSIFY_MAX_TOKENS: int = 4096
    AIMS_CLASSIFY_BUDGET_S: float = 60.0
    # None means "derive from MAX_TOKENS at call time" — see AimsCoachingHandler.
    AIMS_REPLY_MAX_TOKENS: int | None = None
    # Gates the deterministic engine in app/aims_engine.py. Off in every deployed
    # environment; see docs/aims/README.md before turning it on.
    AIMS_HEURISTIC_FALLBACK_ENABLED: bool = False

    # Storage and Archiving
    SESSIONS_BUCKET_NAME: str | None = "aimsbot-chat-sessions"
    REPORTS_BUCKET_NAME: str | None = "aimsbot-bug-reports"

    # Memory and Session configuration
    MEMORY_ENABLED: bool = True
    MEMORY_MAX_TURNS: int = DEFAULT_MAX_TURNS
    MEMORY_TTL_SECONDS: int = DEFAULT_MEMORY_TTL
    MEMORY_BACKEND: str = "memory"  # memory or redis
    MEMORY_PERSIST_PATH: str | None = None
    REDIS_URL: str | None = None
    REDIS_HOST: str | None = None
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str | None = None
    REDIS_PREFIX: str | None = None

    # Session cookie configuration
    SESSION_COOKIE_NAME: str = "sessionId"
    SESSION_COOKIE_SECURE: bool = False
    SESSION_COOKIE_SAMESITE: str = "lax"
    SESSION_COOKIE_MAX_AGE: int | None = None

    # Chainlit specific UI configuration
    CHAINLIT_AUTH_SECRET: str | None = None
    CHAINLIT_COACH_DEFAULT: bool | None = None
    BACKEND_URL: str | None = None
    CHAINLIT_HTTP_TIMEOUT: float = 15.0
    AIMSBOT_INTERNAL_API_TOKEN: str | None = None
    ENABLE_PASSWORD_AUTH: bool = False

    # Session and Persona overrides
    FIXED_SESSION_ID: str | None = None
    SESSION_ID: str | None = None
    PERSONA_INDEX: int | None = None
    CHARACTER_SYSTEM: str | None = None
    SCENE_OBJECTIVES: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @field_validator("APP_ENV", mode="before")
    @classmethod
    def validate_app_env(cls, v):
        if not v:
            if os.getenv("K_SERVICE"):
                raise ValueError("APP_ENV must be set to one of local, staging, or prod in Cloud Run.")
            return DEFAULT_APP_ENV
        env = str(v).strip().lower()
        allowed = {"local", "staging", "prod"}
        if env not in allowed:
            raise ValueError(f"APP_ENV must be one of {sorted(allowed)}; got {env!r}.")
        return env

    @property
    def redis_key_prefix(self) -> str:
        if self.REDIS_PREFIX:
            return self.REDIS_PREFIX
        return f"{PREFIX_AIMS}:{self.APP_ENV}:{PREFIX_SESSION}:"

    @property
    def redis_fallback_prefixes(self) -> list[str]:
        if self.REDIS_PREFIX:
            return []
        if self.APP_ENV == "prod":
            return [f"{PREFIX_AIMS}:{PREFIX_SESSION}:"]
        return []

    @property
    def gcs_object_prefix(self) -> str:
        return f"env={self.APP_ENV}"

    def gcs_path(self, *parts: str) -> str:
        clean_parts = [part.strip("/") for part in parts if part]
        return "/".join([self.gcs_object_prefix, *clean_parts])

    @field_validator("PROJECT_ID", mode="before")
    @classmethod
    def validate_project_id(cls, v):
        if not v:
            # 1. Check common environment variables
            v = os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT") or os.getenv("GCP_PROJECT_ID")

        if not v:
            # 2. Try to get it from Google Auth default (if available)
            # noinspection PyBroadException
            try:
                import google.auth
                _, project = google.auth.default()
                v = project
            except Exception:
                # Log debug message for visibility if google.auth failed
                # This is common in environments without ADC or service accounts
                pass
        return v

    @field_validator("REGION", mode="before")
    @classmethod
    def validate_region(cls, v):
        if not v:
            # Fallback to common region environment variables
            v = os.getenv("GOOGLE_CLOUD_REGION") or os.getenv("GCP_REGION") or os.getenv("REGION")
        return v or "us-central1"

    # noinspection PyUnusedLocal
    @field_validator("VERTEX_LOCATION", mode="before")
    @classmethod
    def validate_vertex_location(cls, v, info):
        if v:
            return v
        return os.getenv("VERTEX_LOCATION") or "global"

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def validate_allowed_origins(cls, v):
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v or []

    @field_validator("MODEL_FALLBACKS", mode="before")
    @classmethod
    def validate_model_fallbacks(cls, v):
        if isinstance(v, str):
            return [m.strip() for m in v.split(",") if m.strip()]
        return v or ["gemini-3.5-flash", "gemini-3.5-flash-lite"]

    @field_validator("AIMS_HEURISTIC_FALLBACK_ENABLED", mode="before")
    @classmethod
    def validate_heuristic_fallback_enabled(cls, v):
        """Preserve the exact coercion this flag had as an os.getenv read.

        The legacy expression was
        ``os.getenv(...).strip().lower() not in {"0", "false", "no", "off"}``,
        so it stripped whitespace and treated any unrecognised value as True. Pydantic's
        own bool parsing does neither — it rejects " false " and "maybe" outright — and a
        ValidationError here would fail startup on a value that used to work.
        """
        if isinstance(v, bool) or v is None:
            return v
        return str(v).strip().lower() not in {"0", "false", "no", "off"}

    @field_validator("AIMS_CLASSIFIER_THINKING_LEVEL", mode="before")
    @classmethod
    def validate_classifier_thinking_level(cls, v):
        if v is None:
            return None
        level = str(v).strip().lower()
        if level in {"", "none", "off", "false", "0"}:
            return None
        allowed = {"minimal", "low", "medium", "high"}
        if level not in allowed:
            raise ValueError(
                f"AIMS_CLASSIFIER_THINKING_LEVEL must be one of {sorted(allowed)}; got {v!r}."
            )
        return level

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def validate_log_level(cls, v):
        if isinstance(v, str):
            return v.upper()
        return v or "INFO"

    @field_validator("SESSION_COOKIE_MAX_AGE", mode="before")
    @classmethod
    def validate_cookie_max_age(cls, v, info):
        if v is not None:
            return v
        ttl = info.data.get("MEMORY_TTL_SECONDS", 3600)
        return ttl if ttl > 0 else 30*24*60*60

settings = Settings()

# Default prompt fragments to avoid circular imports or missing definitions
DEFAULT_CHARACTER = (
    "You are roleplaying as a person in a clinical setting. "
    "Maintain your character and respond naturally to the clinician."
)

DEFAULT_SCENE = (
    "You are in a medical clinic for a routine visit. "
    "The clinician is here to discuss health and recommendations."
)
