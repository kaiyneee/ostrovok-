"""Replaceable catalog boundary; no LLM, HTTP or application-state dependency."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Protocol


class CatalogProvider(Protocol):
    def load(self) -> dict:
        """Return origins, destinations and explicit provenance metadata."""
        ...


class SyntheticCatalogProvider:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else Path(__file__).parent.parent / "data" / "catalog.json"
        self._catalog: dict | None = None

    def load(self) -> dict:
        if self._catalog is None:
            self._catalog = json.loads(self.path.read_text(encoding="utf-8"))
        return deepcopy(self._catalog)
