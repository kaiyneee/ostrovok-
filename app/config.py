import os
from dataclasses import dataclass


def _env(name: str, default: str = "") -> str:
    # Empty submission-template values preserve the runtime defaults.
    return os.getenv(name) or default


@dataclass(frozen=True)
class Settings:
    llm_base_url: str = _env("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    llm_api_key: str = _env("LLM_API_KEY", _env("OPENROUTER_API_KEY"))
    llm_model: str = _env("LLM_MODEL", "openai/gpt-6-luna")
    llm_timeout: float = float(_env("LLM_TIMEOUT", "45"))
    llm_max_tokens: int = int(_env("LLM_MAX_TOKENS", "1600"))
    llm_max_steps: int = int(_env("LLM_MAX_STEPS", "6"))
    llm_reasoning_effort: str = _env("LLM_REASONING_EFFORT", "low")
    llm_session_budget_usd: float = float(_env("LLM_SESSION_BUDGET_USD", "0.25"))
    llm_input_usd_per_million: float = float(_env("LLM_INPUT_USD_PER_MILLION", "0.10"))
    llm_output_usd_per_million: float = float(_env("LLM_OUTPUT_USD_PER_MILLION", "0.50"))
    database_path: str = _env("DATABASE_PATH", "var/shturman.sqlite3")
    database_url: str = _env("DATABASE_URL")
    data_dir: str = _env("DATA_DIR", "data")

    def __post_init__(self):
        if not 1 <= self.llm_max_steps <= 12 or not 64 <= self.llm_max_tokens <= 8192:
            raise ValueError("LLM_MAX_STEPS: 1..12; LLM_MAX_TOKENS: 64..8192")
        if self.llm_timeout <= 0 or self.llm_session_budget_usd <= 0:
            raise ValueError("Таймаут и бюджет должны быть положительными")
        if min(self.llm_input_usd_per_million, self.llm_output_usd_per_million) < 0:
            raise ValueError("Цены токенов не могут быть отрицательными")


settings = Settings()
