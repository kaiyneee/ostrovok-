import json
import tempfile
import unittest
from pathlib import Path

from app.catalog import SyntheticCatalogProvider


class CatalogProviderTests(unittest.TestCase):
    def test_loaded_catalog_is_isolated_from_consumer_changes(self):
        catalog = {"origins": [{"name": "Проверочный город"}], "destinations": [], "metadata": {"data_source": "synthetic"}}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "catalog.json"
            source.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
            provider = SyntheticCatalogProvider(source)
            first = provider.load()
            first["origins"][0]["name"] = "Изменено одним сеансом"
            first["metadata"]["data_source"] = "real"

            self.assertEqual(provider.load(), catalog)
            self.assertEqual(json.loads(source.read_text(encoding="utf-8")), catalog)


if __name__ == "__main__":
    unittest.main()
