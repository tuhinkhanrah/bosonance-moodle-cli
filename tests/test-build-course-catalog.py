import copy
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("course_catalog", ROOT / "scripts/course-catalog/build-course-catalog.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class CopyParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "li", "h1", "h2", "h3"}:
            self.active.append((tag, []))

    def handle_data(self, data):
        if self.active:
            self.active[-1][1].append(data)

    def handle_endtag(self, tag):
        if self.active and self.active[-1][0] == tag:
            name, parts = self.active.pop()
            self.blocks.append((name, "".join(parts)))


class CourseCatalogTests(unittest.TestCase):
    def setUp(self):
        self.config = builder.read_config(builder.SITE / builder.CONFIG)
        self.catalog = builder.make_catalog(self.config)

    def test_all_hubs_access_both_classes_and_assessments_without_duplicate_subjects(self):
        courses = self.catalog["courses"]
        hubs = [r for r in courses if r["role"] == "hub"]
        self.assertEqual(30, len(hubs))
        self.assertEqual(60, len([r for r in courses if r["role"] == "subject"]))
        self.assertEqual(10, len([r for r in courses if r["role"] == "assessment"]))
        targets_by_variant = {}
        for hub in hubs:
            self.assertEqual([11, 12], hub["curriculum_classes"])
            self.assertEqual(2 if hub["subscription_class"] == "class11" else 1, hub["duration_years"])
            targets = {*hub["subject_course_ids"], hub["assessment_course_id"]}
            self.assertEqual(7, len(targets))
            key = hub["exam"], hub["language"], hub["delivery_profile"]
            self.assertEqual(targets_by_variant.setdefault(key, targets), targets)
        self.assertEqual(210, len(self.catalog["enrolment_links"]))

    def test_samples_combine_subjects_without_subscription_access(self):
        samples = [r for r in self.catalog["courses"] if r["role"] == "sample"]
        self.assertEqual(10, len(samples))
        for sample in samples:
            self.assertEqual(3, len(sample["subject_sections"]))
            self.assertEqual([], sample["selected_assets"])
            self.assertNotIn("subject_course_ids", sample)
            self.assertFalse(any(e["source_course_id"] == sample["id"] for e in self.catalog["enrolment_links"]))
        subjects = {r["subject"] for r in self.catalog["courses"] if r["role"] == "subject" and r["exam"] == "neet-ug"}
        self.assertEqual({"biology", "physics", "chemistry"}, subjects)

    def test_complete_html_and_resolved_navigation_require_exact_numeric_mapping(self):
        files = builder.render_files(self.catalog)
        self.assertEqual(286, len(files))
        for record in self.catalog["categories"] + self.catalog["courses"]:
            self.assertTrue(builder.KEBAB.fullmatch(record["id"]))
            self.assertEqual(record["id"], record["idnumber"])
            self.assertIn(record["description_file"], files)
            if "shortname" in record:
                self.assertTrue(builder.KEBAB.fullmatch(record["shortname"]))
                self.assertIn(record["general_file"], files)
        mapping = {kind: {r["id"]: i for i, r in enumerate(self.catalog[kind], 1)} for kind in ("categories", "courses")}
        resolved = builder.resolve_files(files, self.catalog, mapping)
        self.assertTrue(any(b"/course/view.php?id=" in html for html in resolved.values()))
        self.assertTrue(any(b"/course/index.php?categoryid=" in html for html in resolved.values()))
        self.assertFalse(any(b"{{" in html for html in resolved.values()))
        first = next(iter(mapping["courses"]))
        del mapping["courses"][first]
        with self.assertRaisesRegex(ValueError, "exactly"):
            builder.resolve_files(files, self.catalog, mapping)

    def test_role_descriptions_explain_chapter_groups_and_class_independent_assessments(self):
        files = builder.render_files(self.catalog)
        neet_subject = next(course for course in self.catalog["courses"]
                            if course["role"] == "subject" and course["exam"] == "neet-ug")
        neet_html = files[neet_subject["description_file"]].decode("utf-8")
        neet_general = files[neet_subject["general_file"]].decode("utf-8")
        self.assertIn("Notes/Tutorials subsection", neet_general)
        self.assertIn("Chapter Practice/Mock Tests", neet_general)
        self.assertIn("NCERT Exemplar chapter tests", neet_html)
        self.assertIn("Question types and marks follow the source questions", neet_html)
        self.assertIn("published chapter list for current syllabus coverage", neet_html)
        self.assertIn("Chapter-wise practice tests", neet_html)
        self.assertIn("Chapter-wise mock tests", neet_html)
        self.assertIn("Unlimited test attempts", neet_html)
        self.assertNotIn("50+", neet_html)

        jee_subject = next(course for course in self.catalog["courses"]
                           if course["role"] == "subject" and course["exam"] == "jee-main")
        jee_html = files[jee_subject["description_file"]].decode("utf-8")
        self.assertNotIn("NCERT Exemplar", jee_html)

        assessment = next(course for course in self.catalog["courses"]
                          if course["role"] == "assessment" and course["exam"] == "neet-ug")
        assessment_html = files[assessment["description_file"]].decode("utf-8")
        self.assertIn("Included with Class 11, Class 12 and Class 12+ subscriptions", assessment_html)
        self.assertIn("50+ full-length mock tests", assessment_html)
        self.assertIn("planned collection, not a verified published count", assessment_html)
        self.assertNotIn("NCERT Exemplar", assessment_html)
        self.assertNotIn("Chapter-wise", assessment_html)

        hub = next(course for course in self.catalog["courses"]
                   if course["role"] == "hub" and course["subscription_class"] == "class11")
        hub_html = files[hub["description_file"]].decode("utf-8")
        self.assertIn("2-year access to all three subjects across Class 11 and Class 12", hub_html)
        self.assertIn("Open full mocks and previous-year papers", hub_html)
        self.assertIn("50+ mocks is the planned collection", hub_html)
        self.assertEqual(1, hub_html.count("<li>Step-by-step test solutions</li>"))

    def test_feature_copy_is_compact_semantic_and_independent_of_theme(self):
        files = builder.render_files(self.catalog)
        for path, data in files.items():
            with self.subTest(path=path):
                text = data.decode("utf-8")
                parser = CopyParser()
                parser.feed(text)
                self.assertIn("bosonance-catalog", text)
                self.assertIn('<ul class="bosonance-list" role="list">', text)
                self.assertNotIn("<h1", text)
                self.assertNotIn("<script", text)
                self.assertNotIn('style="', text)
                paragraphs = [value for tag, value in parser.blocks if tag == "p"]
                self.assertLessEqual(len(paragraphs), 3)
                self.assertTrue(all(len(value.split()) <= 22 for value in paragraphs), paragraphs)
                items = [value for tag, value in parser.blocks if tag == "li"]
                self.assertTrue(all(len(value.split()) <= 14 for value in items), items)
                word_count = sum(len(value.split()) for _, value in parser.blocks)
                self.assertLessEqual(word_count, 275 if path.endswith("general.html") else 240)
                self.assertNotIn("Offline CBT", text)
                self.assertNotIn("Classroom sessions", text)

    def test_categories_and_language_variants_keep_their_own_scope(self):
        files = builder.render_files(self.catalog)
        for category in self.catalog["categories"]:
            text = files[category["description_file"]].decode("utf-8")
            parts = Path(category["path"]).relative_to(builder.CATEGORIES).parts
            with self.subTest(category=category["id"]):
                if "neet-ug" not in parts:
                    self.assertNotIn("NCERT Exemplar", text)
                if parts[0] == "free-sample-pack":
                    self.assertIn("Limited preview", text)
                    self.assertNotIn("50+", text)
                    self.assertNotIn("Unlimited test attempts", text)
                if "subject-learning" in parts:
                    self.assertIn("Chapter-wise practice tests", text)
                    self.assertNotIn("50+", text)
                if "exam-assessments" in parts:
                    self.assertIn("50+ full-length mock tests", text)
                    self.assertNotIn("Chapter-wise", text)
        for course in self.catalog["courses"]:
            text = files[course["description_file"]].decode("utf-8")
            with self.subTest(course=course["id"]):
                parser = CopyParser()
                parser.feed(text)
                contexts = [value for tag, value in parser.blocks if tag == "p"]
                self.assertIn(builder.LANGUAGES[course["language"]], contexts[0])
                if course["role"] == "sample":
                    self.assertNotIn("50+", text)
                    self.assertNotIn("Unlimited test attempts", text)
                    self.assertIn("Limited preview only", text)
                if course["exam"] != "neet-ug":
                    self.assertNotIn("NCERT Exemplar", text)

    def test_future_delivery_variants_do_not_change_existing_course_ids(self):
        old_ids = {r["id"] for r in self.catalog["courses"]}
        future = copy.deepcopy(self.config)
        future["active_delivery_profiles"] += ["online-cbt", "online-cbt-classroom"]
        catalog = builder.make_catalog(future)
        self.assertLessEqual(old_ids, {r["id"] for r in catalog["courses"]})
        self.assertEqual(10, len([r for r in catalog["courses"] if r["role"] == "sample"]))
        self.assertTrue(any(r["features"]["classroom"] for r in catalog["courses"]))
        self.assertFalse(any(r["features"]["classroom"] for r in self.catalog["courses"]))

    def test_cross_language_access_duplicate_ids_and_durations_are_rejected(self):
        bad = copy.deepcopy(self.catalog)
        hub = next(r for r in bad["courses"] if r["role"] == "hub")
        hub["assessment_course_id"] = next(r["id"] for r in bad["courses"]
                                         if r["role"] == "assessment" and r["language"] != hub["language"])
        with self.assertRaisesRegex(ValueError, "match exam, language"):
            builder.validate_catalog(bad)
        bad = copy.deepcopy(self.config)
        bad["exams"].append(copy.deepcopy(bad["exams"][0]))
        with self.assertRaisesRegex(ValueError, "distinct"):
            builder.make_catalog(bad)
        bad = copy.deepcopy(self.config)
        bad["subscriptions"][0]["duration_years"] = 1
        with self.assertRaisesRegex(ValueError, "duration"):
            builder.make_catalog(bad)

    def test_enrolment_method_and_target_roles_are_checked(self):
        bad = copy.deepcopy(self.catalog)
        bad["enrolment_links"][0]["method"] = "self-enrol"
        with self.assertRaisesRegex(ValueError, "course-meta-link"):
            builder.validate_catalog(bad)
        bad = copy.deepcopy(self.catalog)
        hub = next(r for r in bad["courses"] if r["role"] == "hub")
        target = next(r for r in bad["courses"] if r["id"] == hub["subject_course_ids"][0])
        target["role"] = "assessment"
        with self.assertRaisesRegex(ValueError, "three subjects"):
            builder.validate_catalog(bad)

    def test_existing_outputs_and_symlinks_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            builder.write_files(root, {"one.html": b"one"})
            with self.assertRaises(FileExistsError):
                builder.write_files(root, {"two.html": b"two", "one.html": b"replacement"})
            self.assertFalse((root / "two.html").exists())
            self.assertEqual(b"one", (root / "one.html").read_bytes())
            with self.assertRaisesRegex(ValueError, "escapes"):
                builder.write_files(root, {"../outside.html": b"outside"})

    def test_authored_yaml_rejects_duplicate_and_non_string_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.yaml"
            for content in ("schema_version: 1\nschema_version: 2\n", "1: invalid-key\n"):
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "distinct strings"):
                        builder.read_config(path)


if __name__ == "__main__":
    unittest.main()
