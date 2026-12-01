import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


path = Path(__file__).resolve().parents[1] / "scripts/course-template-generator/import-production-chapter-titles.py"
spec = importlib.util.spec_from_file_location("chapter_title_import", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def course(course_id, title="Units and Measurements"):
    sections = []
    for index, subject in enumerate(module.SUBJECTS, 1):
        name = title if index == 1 else subject + " chapter"
        sections.extend([
            {"id": index, "name": subject, "component": None, "modules": [{
                "modname": "subsection", "name": name, "instance": index,
                "customdata": '{"sectionid": "%s"}' % (index + 10),
            }]},
            {"id": index + 10, "name": name, "component": "mod_subsection", "itemid": index, "modules": []},
        ])
    return {"course": {"id": course_id, "shortname": "JM-C11-OTS-EN"}, "contents": sections}


class ProductionChapterImportTests(unittest.TestCase):
    def test_title_only_sources_and_variant_mismatch(self):
        snapshot = {"5": course(5), "20": course(20)}
        with tempfile.TemporaryDirectory() as temp, patch.object(module, "COURSES", {("jee-main", 11): (5, 20)}):
            files, counts = module.build_files(snapshot, Path(temp))
            self.assertEqual(3, counts[("jee-main", 11)])
            self.assertIn(Path(temp) / "jee-main/class11/physics/units-and-measurements.yaml", files)
            chapter = next(value for value in files.values() if value["title"] == "Units and Measurements")
            self.assertTrue(chapter["placeholder"])
            self.assertEqual([], chapter["topics"])
            snapshot["20"] = course(20, "Different title")
            with self.assertRaisesRegex(ValueError, "differ"):
                module.build_files(snapshot, Path(temp))

    def test_broken_subsection_is_rejected(self):
        data = course(5)
        data["contents"][1]["itemid"] = 999
        with self.assertRaisesRegex(ValueError, "subsection"):
            module.chapter_titles(data)


if __name__ == "__main__":
    unittest.main()
