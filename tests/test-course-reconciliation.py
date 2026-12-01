import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "course_reconciliation", ROOT / "scripts/course-lifecycle-manager/moodle-course-reconciliation.py")
reconciliation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconciliation)


class ReconciliationTests(unittest.TestCase):
    def fixture(self):
        chapter = {"id": "chapter", "title": "Chapter", "idnumber": "bcm:chapter:test",
                   "activities": [
                       {"id": "html-tutorial", "title": "HTML", "module": "resource",
                        "idnumber": "bcm:tutorial:test", "source": "chapter.html"},
                       {"id": "standard-mcq", "title": "Standard MCQ", "module": "quiz",
                        "idnumber": "bcm:quiz:test", "question_count": 2, "question_type": "standard_mcq"}]}
        inspection = {"course": {"id": "neet-ug:ncert:class11:english"}, "template_sha256": "a" * 64,
                      "desired_structure": {"sections": [{"id": "physics", "title": "Physics",
                                                           "chapters": [chapter]}], "assessment_sections": []},
                      "chapters": [{"id": "chapter", "tutorials": [
                          {"path": "chapter.html", "status": "verified", "expected_sha256": "b" * 64}]}],
                      "issues": ["unverified-source"]}
        sections = [{"id": 10, "number": 1, "name": "Physics", "visible": 1, "component": "", "itemid": 0},
                    {"id": 11, "number": 2, "name": "Chapter", "visible": 1,
                     "component": "mod_subsection", "itemid": 101}]
        modules = [{"id": 20, "module": "subsection", "instanceid": 101, "sectionid": 10, "contextid": 30,
                    "idnumber": "", "name": "Chapter", "visible": 1, "deletioninprogress": 0},
                   {"id": 21, "module": "resource", "instanceid": 102, "sectionid": 11, "contextid": 31,
                    "idnumber": "", "name": "Chapter (HTML)", "visible": 1, "deletioninprogress": 0},
                   {"id": 22, "module": "quiz", "instanceid": 103, "sectionid": 11, "contextid": 32,
                    "idnumber": "", "name": "Standard MCQ", "visible": 1, "deletioninprogress": 0}]
        quiz = {"cmid": 22, "id": 103, "grade": 8, "sumgrades": 8, "behaviour": "deferredfeedback",
                "attemptcount": 3, "slots": []}
        file = {"id": 1, "cmid": 21, "filearea": "content", "itemid": 0, "filepath": "/",
                "filename": "old.html", "filesize": 1, "contenthash": "c" * 40, "sha256": "d" * 64}
        snapshot = {"course": {"id": 4, "idnumber": "", "visible": 1, "format": "topics"},
                    "sections": sections, "modules": modules, "subjects": [], "chaptersections": [],
                    "files": [file], "quizzes": [quiz],
                    "enrolmentcount": 5, "warnings": [], "snapshotsha256": "e" * 64}
        return inspection, snapshot

    def test_existing_course_candidates_remain_unapproved_and_show_differences(self):
        inspection, snapshot = self.fixture()
        report = reconciliation.build_report(inspection, snapshot, "https://example.test/")
        self.assertFalse(report["apply_supported"])
        self.assertEqual(5, report["enrolmentcount"])
        self.assertEqual(3, report["quiz_attempt_count"])
        self.assertTrue(all(op["status"] == "review-candidate" for op in report["operations"]))
        resource = report["operations"][2]
        self.assertFalse(resource["candidates"][0]["source_bytes_match"])
        self.assertEqual("b" * 64, resource["expected"]["sha256"])
        self.assertEqual("not-verified", report["operations"][3]["candidates"][0]["question_integrity"])
        expected = report.pop("reporthash")
        self.assertEqual(expected, hashlib.sha256(json.dumps(
            report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest())

    def test_ambiguity_wrong_parent_and_unmatched_content_are_not_adopted(self):
        inspection, snapshot = self.fixture()
        snapshot["modules"].append({**snapshot["modules"][2], "id": 23, "instanceid": 104, "contextid": 33})
        snapshot["modules"].append({**snapshot["modules"][1], "id": 24, "instanceid": 105, "contextid": 34,
                                    "name": "Other", "idnumber": "bcm:tutorial:test", "sectionid": 10})
        snapshot["modules"].append({**snapshot["modules"][1], "id": 25, "instanceid": 106, "contextid": 35,
                                    "name": "Extra"})
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        self.assertEqual("ambiguous", report["operations"][2]["status"])
        self.assertIn("different-parent", report["operations"][2]["candidates"][1]["match"])
        self.assertEqual("ambiguous", report["operations"][3]["status"])
        self.assertEqual([25], [m["id"] for m in report["unmatched_modules"]])

    def test_missing_parent_does_not_claim_children_are_missing(self):
        inspection, snapshot = self.fixture()
        snapshot["sections"] = []
        snapshot["modules"] = []
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        self.assertEqual("missing", report["operations"][0]["status"])
        self.assertTrue(all(op["status"] == "parent-unresolved" for op in report["operations"][1:]))
        changed = copy.deepcopy(snapshot)
        changed["enrolmentcount"] += 1
        self.assertNotEqual(report["reporthash"],
                            reconciliation.build_report(inspection, changed, "https://example.test")["reporthash"])

    def test_explicit_mappings_validate_hierarchy_without_adoption(self):
        inspection, snapshot = self.fixture()
        snapshot["modules"][2]["name"] = "Custom legacy name"
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        selection = {"items": [{"kind": "section", "identity": "physics", "target_id": 10},
                               {"kind": "chapter", "identity": "bcm:chapter:test", "target_id": 20},
                               {"kind": "activity", "identity": "bcm:quiz:test", "target_id": 22}]}
        mapping = reconciliation.review_mapping(report, snapshot, selection, "https://example.test")
        self.assertFalse(mapping["adoption_performed"])
        self.assertFalse(mapping["apply_supported"])
        self.assertEqual("Custom legacy name", mapping["items"][0]["actual"]["record"]["name"])
        self.assertEqual(3, mapping["items"][0]["actual"]["quiz"]["attemptcount"])
        invalid = copy.deepcopy(selection)
        invalid["items"][0]["target_id"] = 11
        with self.assertRaisesRegex(ValueError, "ordinary non-general"):
            reconciliation.review_mapping(report, snapshot, invalid, "https://example.test")
        invalid = copy.deepcopy(selection)
        invalid["items"].pop(1)
        with self.assertRaisesRegex(ValueError, "selected chapter"):
            reconciliation.review_mapping(report, snapshot, invalid, "https://example.test")
        invalid = copy.deepcopy(selection)
        invalid["items"].append({"kind": "activity", "identity": "bcm:tutorial:test", "target_id": 22})
        with self.assertRaisesRegex(ValueError, "target IDs must be unique"):
            reconciliation.review_mapping(report, snapshot, invalid, "https://example.test")
        stale = copy.deepcopy(snapshot)
        stale["snapshotsha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "current course"):
            reconciliation.review_mapping(report, stale, selection, "https://example.test")

    def test_mapping_rejects_wrong_module_and_parent_and_tampered_report(self):
        inspection, snapshot = self.fixture()
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        selection = {"items": [{"kind": "section", "identity": "physics", "target_id": 10},
                               {"kind": "chapter", "identity": "bcm:chapter:test", "target_id": 20},
                               {"kind": "activity", "identity": "bcm:quiz:test", "target_id": 21}]}
        with self.assertRaisesRegex(ValueError, "module type"):
            reconciliation.review_mapping(report, snapshot, selection, "https://example.test")
        selection["items"][2]["target_id"] = 22
        snapshot["modules"][2]["sectionid"] = 10
        with self.assertRaisesRegex(ValueError, "exact child section"):
            reconciliation.review_mapping(report, snapshot, selection, "https://example.test")
        report["operations"][0]["expected"]["name"] = "Changed"
        with self.assertRaisesRegex(ValueError, "report changed"):
            reconciliation.review_mapping(report, snapshot, selection, "https://example.test")

    def test_mapping_rejects_malformed_report_with_valid_checksum(self):
        inspection, snapshot = self.fixture()
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        report["operations"] = [{"kind": "chapter", "expected": {"identity": "test"}}]
        del report["reporthash"]
        report["reporthash"] = hashlib.sha256(json.dumps(
            report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        with self.assertRaisesRegex(ValueError, "chapter parent"):
            reconciliation.review_mapping(report, snapshot, {"items": [
                {"kind": "chapter", "identity": "test", "target_id": 20}]}, "https://example.test")

    def test_module_adoption_uses_reviewed_target_and_preserves_native_identity(self):
        inspection, snapshot = self.fixture()
        snapshot["modules"][1]["idnumber"] = "external-resource"
        report = reconciliation.build_report(inspection, snapshot, "https://example.test")
        mapping = reconciliation.review_mapping(report, snapshot, {"items": [
            {"kind": "section", "identity": "physics", "target_id": 10},
            {"kind": "chapter", "identity": "bcm:chapter:test", "target_id": 20},
            {"kind": "activity", "identity": "bcm:tutorial:test", "target_id": 21},
        ]}, "https://example.test")
        params = reconciliation.module_adoption_parameters(mapping, snapshot, "https://example.test", "bcm:tutorial:test")
        self.assertEqual(21, params["cmid"])
        self.assertEqual("bcm:chapter:test", params["parentidentity"])
        self.assertEqual("external-resource", mapping["items"][0]["actual"]["record"]["idnumber"])
        changed = copy.deepcopy(snapshot)
        changed["snapshotsha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "current course"):
            reconciliation.module_adoption_parameters(mapping, changed, "https://example.test", "bcm:tutorial:test")
        mapping["items"][0]["target_id"] = 22
        with self.assertRaisesRegex(ValueError, "review changed"):
            reconciliation.module_adoption_parameters(mapping, snapshot, "https://example.test", "bcm:tutorial:test")


if __name__ == "__main__":
    unittest.main()
