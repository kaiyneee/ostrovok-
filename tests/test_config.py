"""Startup contracts for a blank environment template, in fresh interpreters."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "llm_base_url": "https://openrouter.ai/api/v1",
    "llm_model": "openai/gpt-6-luna",
    "llm_timeout": 45.0,
    "llm_max_tokens": 1600,
    "llm_max_steps": 6,
    "llm_reasoning_effort": "low",
    "llm_session_budget_usd": 0.25,
    "llm_input_usd_per_million": 0.10,
    "llm_output_usd_per_million": 0.50,
    "database_path": "var/shturman.sqlite3",
    "database_url": "",
    "data_dir": "data",
}

STARTUP = """
import json
import os
from pathlib import Path
from fastapi.testclient import TestClient
from app.config import settings
from app.main import app

fields = json.loads(os.environ['STARTUP_TEST_FIELDS'])
values = {field: getattr(settings, field) for field in fields}
with TestClient(app) as client:
    health = client.get('/health')
    index = client.get('/')
    result = {'settings': values, 'key_present': bool(settings.llm_api_key),
              'key_matches_expected': settings.llm_api_key == os.environ['STARTUP_EXPECTED_KEY'],
              'health_status': health.status_code, 'health': health.json(),
              'index_status': index.status_code,
              'database_created': Path(settings.database_path).is_file()}
print(json.dumps(result))
"""


class EnvironmentStartupTests(unittest.TestCase):
    def template_environment(self):
        keys = []
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                keys.append(line.partition("=")[0].strip())
        self.assertTrue(keys, "The blank environment template must list supported settings")
        return dict.fromkeys(keys, "")

    def start(self, overrides, *, expected_key=""):
        # Never inherit API keys, database URLs or application settings from the
        # developer's shell. The child imports app.config for the first time.
        environment = {name: value for name, value in os.environ.items()
                       if name in {"PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "WINDIR"}}
        environment.update({"PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
                            "STARTUP_TEST_FIELDS": json.dumps(list(DEFAULTS)),
                            "STARTUP_EXPECTED_KEY": expected_key})
        environment.update(overrides)
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-c", STARTUP], cwd=directory,
                                    env=environment, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, f"Startup failed:\n{result.stderr}")
        return json.loads(result.stdout)

    def assert_started(self, result, *, key_present):
        self.assertEqual(result["health_status"], 200)
        self.assertEqual(result["health"]["status"], "ok")
        self.assertEqual(result["health"]["model_configured"], key_present)
        self.assertEqual(result["key_present"], key_present)
        self.assertTrue(result["key_matches_expected"])
        self.assertEqual(result["index_status"], 200)
        self.assertTrue(result["database_created"])

    def test_blank_template_and_absent_variables_start_with_the_same_defaults(self):
        blank = self.start(self.template_environment())
        absent = self.start({})
        self.assert_started(blank, key_present=False)
        self.assert_started(absent, key_present=False)
        self.assertEqual(blank["settings"], DEFAULTS)
        self.assertEqual(blank, absent)

    def test_nonempty_environment_overrides_defaults_at_real_app_startup(self):
        environment = self.template_environment()
        environment.update({
            "LLM_BASE_URL": "https://model.test.invalid/v1/",
            "LLM_MODEL": "startup-fixture-model",
            "LLM_API_KEY": "non-secret-startup-fixture",
            "LLM_TIMEOUT": "12.5",
            "LLM_MAX_TOKENS": "512",
            "LLM_MAX_STEPS": "3",
            "LLM_REASONING_EFFORT": "medium",
            "LLM_SESSION_BUDGET_USD": "0.05",
            "LLM_INPUT_USD_PER_MILLION": "0.2",
            "LLM_OUTPUT_USD_PER_MILLION": "0.7",
            "DATABASE_PATH": "custom-storage/session.sqlite3",
            "DATA_DIR": str(ROOT / "data"),
        })
        result = self.start(environment, expected_key="non-secret-startup-fixture")
        self.assert_started(result, key_present=True)
        self.assertEqual(result["settings"], {
            **DEFAULTS,
            "llm_base_url": "https://model.test.invalid/v1",
            "llm_model": "startup-fixture-model",
            "llm_timeout": 12.5,
            "llm_max_tokens": 512,
            "llm_max_steps": 3,
            "llm_reasoning_effort": "medium",
            "llm_session_budget_usd": 0.05,
            "llm_input_usd_per_million": 0.2,
            "llm_output_usd_per_million": 0.7,
            "database_path": "custom-storage/session.sqlite3",
            "data_dir": str(ROOT / "data"),
        })

    def test_blank_primary_key_uses_nonempty_openrouter_fallback_without_a_request(self):
        environment = self.template_environment()
        environment.update({"LLM_API_KEY": "", "OPENROUTER_API_KEY": "non-secret-fallback-fixture"})
        result = self.start(environment, expected_key="non-secret-fallback-fixture")
        self.assert_started(result, key_present=True)
        self.assertEqual(result["settings"], DEFAULTS)


if __name__ == "__main__":
    unittest.main()
