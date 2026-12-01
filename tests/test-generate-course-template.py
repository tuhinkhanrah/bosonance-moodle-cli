import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "generate_course_template", Path(__file__).resolve().parents[1] / "scripts/course-template-generator/generate-course-template.py")
templates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(templates)


class CourseTemplateTests(unittest.TestCase):
    def index(self, class_level=11, exam="jee-main"):
        asset = {"path": "chapters/tutorial.html", "sha256": "a" * 64}
        chapters = []
        for subject in templates.SUBJECTS[exam]:
            chapters.append({
                "id": f"{exam}:syllabus:class{class_level}:{subject}:stable-key",
                "exam": exam, "source_set": "syllabus", "class": class_level, "subject": subject,
                "chapter_key": "stable-key", "title": "Reviewed title", "order": 1,
                "placeholder": False, "source": dict(asset, path=f"{subject}/source.yaml"),
                "issues": [], "variants": [{
                    "languages": ["english"], "status": "ready", "issues": [],
                    "tutorials": {"html": asset, "pdf": dict(asset, path="chapters/tutorial.pdf")},
                    "question_files": [dict(asset, path="chapters/questions.xml", question_count=2)],
                    "question_count": 2, "missing_question_files": [],
                    "target_questions": 2, "generation_status": "completed",
                }],
            })
        return {"schema_version": 1, "document_type": "chapter-index", "chapters": chapters}

    def test_ready_chapters_create_deterministic_proposal_without_moodle_ids_or_grading(self):
        index = self.index()
        result = templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        self.assertEqual("ready-for-review", result["status"])
        self.assertEqual(result, templates.generate_template(index, "jee-main", "syllabus", 11, ["english"]))
        self.assertFalse(result["course"]["visible"])
        self.assertEqual([], result["assessments"])
        chapter = result["subjects"][0]["chapters"][0]
        self.assertNotIn("grade", chapter)
        self.assertNotIn("courseid", result["course"])
        index["chapters"][0]["title"] = "Corrected title"
        changed = templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        self.assertEqual(chapter["idnumber"], changed["subjects"][0]["chapters"][0]["idnumber"])

    def test_completed_actual_count_may_differ_from_requested_target(self):
        index = self.index()
        index["chapters"][0]["variants"][0]["target_questions"] = 120
        result = templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        chapter = result["subjects"][0]["chapters"][0]
        self.assertEqual("ready", chapter["status"])
        self.assertEqual(2, chapter["question_count"])
        self.assertEqual(120, chapter["target_questions"])

    def test_title_case_preserves_acronyms_scientific_labels_and_punctuation_rules(self):
        cases = {
            "UNITS AND MEASUREMENT": "Units and Measurement",
            "Cell: the unit of life": "Cell: The Unit of Life",
            "p-block elements": "p-block Elements",
            "NCERT Exemplar (b)": "NCERT Exemplar (b)",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(expected, templates.moodle_title_case(source))
        with self.assertRaisesRegex(ValueError, "Title Case"):
            templates.validate_moodle_display_name("UNITS AND MEASUREMENT", "Chapter")

    def test_generated_course_has_stable_title_case_category_path_and_labels(self):
        result = templates.generate_template(self.index(), "jee-main", "syllabus", 11, ["english"])
        self.assertEqual([
            {
                "identity": "online-test-series",
                "idnumber": "bcm:category:22475eef72ce70ac8e9b5892dd4804fe",
                "name": "Online Test Series",
            },
            {
                "identity": "exam:jee-main",
                "idnumber": "bcm:category:af6933171c36754a7c276d7ed7d21ed0",
                "name": "🛠️JEE Main",
            },
            {
                "identity": "class:jee-main:11",
                "idnumber": "bcm:category:5338463861bea5d696bf5feba1e1cc5f",
                "name": "🟢Class 11",
            },
        ], result["course"]["category_path"])
        self.assertEqual("Reviewed Title", result["subjects"][0]["chapters"][0]["title"])

    def test_category_path_matches_production_names_for_every_exam_and_class(self):
        exam_names = {
            "neet-ug": "🩺NEET (UG)",
            "jee-main": "🛠️JEE Main",
            "jee-advanced": "🚀JEE Advanced",
            "wbjee": "⚙️WBJEE",
        }
        class_names = {11: "🟢Class 11", 12: "🟣Class 12"}
        for exam, exam_name in exam_names.items():
            for class_level, class_name in class_names.items():
                with self.subTest(exam=exam, class_level=class_level):
                    path = templates.default_category_path(exam, class_level)
                    self.assertEqual(
                        [
                            ("online-test-series", "Online Test Series"),
                            (f"exam:{exam}", exam_name),
                            (f"class:{exam}:{class_level}", class_name),
                        ],
                        [(node["identity"], node["name"]) for node in path],
                    )
                    self.assertTrue(all(
                        node["idnumber"] == templates.external_id("category", node["identity"])
                        for node in path
                    ))

    def test_placeholder_and_missing_content_require_draft_and_are_never_dropped(self):
        index = self.index()
        index["chapters"][0]["placeholder"] = True
        index["chapters"][0]["variants"][0].update(
            status="incomplete", question_files=[], question_count=0, missing_question_files=["planned.xml"])
        with self.assertRaisesRegex(ValueError, "not ready"):
            templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        result = templates.generate_template(index, "jee-main", "syllabus", 11, ["english"], True)
        self.assertEqual(3, len(result["subjects"]))
        self.assertEqual(["planned.xml"], result["subjects"][0]["chapters"][0]["missing_question_files"])
        self.assertTrue(any("placeholder-syllabus" in issue for issue in result["issues"]))

    def test_chapter_order_uses_index_weights_not_input_order_or_title(self):
        index = self.index()
        first = index["chapters"][0]
        second = copy.deepcopy(first)
        first.update(id="jee-main:syllabus:class11:physics:z", chapter_key="z", title="First", order=1)
        second.update(id="jee-main:syllabus:class11:physics:a", chapter_key="a", title="Second", order=2)
        index["chapters"].insert(0, second)
        result = templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        self.assertEqual(["First", "Second"], [chapter["title"] for chapter in result["subjects"][0]["chapters"]])

    def test_class12_mocks_are_explicitly_unresolved_not_silently_omitted(self):
        result = templates.generate_template(self.index(12), "jee-main", "syllabus", 12, ["english"], True)
        self.assertEqual({"full-length-mocks", "previous-year-mocks"},
                         {item["kind"] for item in result["assessments"]})
        with self.assertRaisesRegex(ValueError, "unresolved-assessment"):
            templates.generate_template(self.index(12), "jee-main", "syllabus", 12, ["english"])
        with self.assertRaisesRegex(ValueError, "Class 12"):
            templates.generate_template(self.index(), "jee-main", "syllabus", 11, ["english"], True, [])

    def test_duplicate_chapters_and_unsupported_language_are_rejected(self):
        index = self.index()
        index["chapters"].append(copy.deepcopy(index["chapters"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            templates.generate_template(index, "jee-main", "syllabus", 11, ["english"], True)
        with self.assertRaisesRegex(ValueError, "combination"):
            templates.generate_template(self.index(exam="jee-advanced"), "jee-advanced", "syllabus", 11,
                                        ["english", "bengali"], True)

    def test_missing_subjects_and_unsafe_artifacts_are_not_ready(self):
        index = self.index()
        index["chapters"].pop()
        with self.assertRaisesRegex(ValueError, "missing-subject:mathematics"):
            templates.generate_template(index, "jee-main", "syllabus", 11, ["english"])
        index["chapters"][0]["variants"][0]["question_files"][0]["path"] = "../outside.xml"
        with self.assertRaisesRegex(ValueError, "safe relative paths"):
            templates.generate_template(index, "jee-main", "syllabus", 11, ["english"], True)

    def test_language_variant_must_be_indexed_explicitly_even_for_drafts(self):
        with self.assertRaisesRegex(ValueError, "requested language variant"):
            templates.generate_template(self.index(), "jee-main", "syllabus", 11, ["english", "bengali"], True)

    def test_cli_writes_identical_yaml_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            index = root / "index.json"
            index.write_text(json.dumps(self.index()), encoding="utf-8")
            first, second = root / "first.yaml", root / "second.yaml"
            args = ["--index", str(index), "--exam", "jee-main", "--source-set", "syllabus",
                    "--class-level", "11"]
            self.assertEqual(0, templates.main(args + ["--output", str(first)]))
            self.assertEqual(0, templates.main(args + ["--output", str(second)]))
            content = first.read_bytes()
            self.assertEqual(content, second.read_bytes())
            self.assertEqual(1, templates.main(args + ["--output", str(first)]))
            self.assertEqual(content, first.read_bytes())

    def exemplar(self, subject):
        key = f"class11:{subject}:keep302"
        path = key.replace(":", "/") + "_neet_ug_english.xml"
        return {"status": "ready", "mapping_status": "matched", "issues": [],
                "sources": [{"id": key, "title": "Exemplar chapter",
                             "source": {"path": key.replace(":", "/") + ".pdf", "sha256": "a" * 64}}],
                "question_count": 3,
                "question_files": [{"path": path, "sha256": "b" * 64, "source_id": key,
                                    "status": "ready", "question_count": 3,
                                    "checkpoint": {"path": path.removesuffix(".xml") + ".extract.json",
                                                   "sha256": "c" * 64}}]}

    def test_exemplar_is_a_separate_stable_quiz_without_grade_or_class11_full_mocks(self):
        index = self.index(exam="neet-ug")
        for chapter in index["chapters"]:
            chapter["variants"][0]["exemplar"] = self.exemplar(chapter["subject"])
        result = templates.generate_template(index, "neet-ug", "syllabus", 11, ["english"])
        chapter = result["subjects"][0]["chapters"][0]
        quiz = chapter["exemplar_quiz"]
        self.assertEqual(3, quiz["question_count"])
        self.assertNotEqual(chapter["quiz_idnumber"], quiz["idnumber"])
        self.assertNotIn("grade", quiz)
        self.assertEqual([], result["assessments"])
        index["chapters"][0]["title"] = "Renamed chapter"
        changed = templates.generate_template(index, "neet-ug", "syllabus", 11, ["english"])
        self.assertEqual(quiz["idnumber"], changed["subjects"][0]["chapters"][0]["exemplar_quiz"]["idnumber"])

    def test_exemplar_review_and_missing_assets_require_draft_not_silent_ready(self):
        index = self.index(exam="neet-ug")
        value = self.exemplar("physics")
        value.update(status="incomplete", mapping_status="review-required", issues=["mapping-needs-review"])
        value["question_files"][0]["status"] = "incomplete"
        index["chapters"][0]["variants"][0]["exemplar"] = value
        with self.assertRaisesRegex(ValueError, "mapping-needs-review"):
            templates.generate_template(index, "neet-ug", "syllabus", 11, ["english"])
        draft = templates.generate_template(index, "neet-ug", "syllabus", 11, ["english"], True)
        self.assertEqual("review-required", draft["subjects"][0]["chapters"][0]["exemplar_quiz"]["mapping_status"])

    def test_exemplar_cannot_substitute_another_language(self):
        value = self.exemplar("physics")
        with self.assertRaisesRegex(ValueError, "language mismatch"):
            templates.exemplar_quiz(value, "neet-ug:ncert:class11:physics:keph101", ["english", "bengali"])


if __name__ == "__main__":
    unittest.main()
