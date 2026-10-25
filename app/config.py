import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY") or os.getenv("OPENROUTER_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "openai/gpt-6-luna")
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "45"))
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "1600"))
    llm_max_steps: int = int(os.getenv("LLM_MAX_STEPS", "6"))
    llm_reasoning_effort: str = os.getenv("LLM_REASONING_EFFORT", "low")
    llm_session_budget_usd: float = float(os.getenv("LLM_SESSION_BUDGET_USD", "0.25"))
    database_path: str = os.getenv("DATABASE_PATH", "var/shturman.sqlite3")
    travelpayouts_token: str = os.getenv("TRAVELPAYOUTS_TOKEN", "")
    yandex_rasp_key: str = os.getenv("YANDEX_RASP_API_KEY", "")
    data_dir: str = os.getenv("DATA_DIR", "data")


settings = Settings()
