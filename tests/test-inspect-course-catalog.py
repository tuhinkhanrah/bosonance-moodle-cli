import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "catalog_inspection", ROOT / "scripts/course-catalog/inspect-course-catalog.py")
inspection = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inspection)
builder = inspection.builder


class CatalogInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        config_data = (builder.SITE / builder.CONFIG).read_bytes()
        config = builder.read_config(builder.SITE / builder.CONFIG)
        catalog = builder.make_catalog(config)
        files = builder.render_files(catalog)
        catalog["config_sha256"] = builder.digest(config_data)
        catalog["html_sha256"] = {name: builder.digest(data) for name, data in files.items()}
        files[str(builder.CONFIG)] = config_data
        files[str(builder.CATALOG)] = builder.json_bytes(catalog)
        builder.write_files(self.root, files)

    def test_snapshot_reports_content_blockers_not_readiness(self):
        result = inspection.inspect_snapshot(self.root)
        self.assertFalse(result["content_ready"])
        self.assertEqual(80, len(result["blockers"]))
        self.assertEqual({"subject", "assessment", "sample"},
                         {item["role"] for item in result["blockers"]})

    def test_tampered_graph_is_rejected_even_with_valid_json(self):
        path = self.root / builder.CATALOG
        catalog = json.loads(path.read_text())
        catalog["enrolment_links"][0]["method"] = "other"
        path.write_bytes(builder.json_bytes(catalog))
        with self.assertRaisesRegex(ValueError, "differs"):
            inspection.inspect_snapshot(self.root)

    def test_tampered_html_and_manifest_are_rejected(self):
        path = self.root / builder.CATALOG
        catalog = json.loads(path.read_text())
        name = next(iter(catalog["html_sha256"]))
        html = self.root / name
        html.write_bytes(b"modified")
        catalog["html_sha256"][name] = builder.digest(b"modified")
        path.write_bytes(builder.json_bytes(catalog))
        with self.assertRaisesRegex(ValueError, "HTML differs"):
            inspection.inspect_snapshot(self.root)


if __name__ == "__main__":
    unittest.main()
