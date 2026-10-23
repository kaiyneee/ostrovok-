import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "gpt-6-luna")
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "60"))
    travelpayouts_token: str = os.getenv("TRAVELPAYOUTS_TOKEN", "")
    yandex_rasp_key: str = os.getenv("YANDEX_RASP_API_KEY", "")
    data_dir: str = os.getenv("DATA_DIR", "data")


settings = Settings()
