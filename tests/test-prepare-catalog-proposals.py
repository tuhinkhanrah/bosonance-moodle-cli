import html
import importlib.util
import copy
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "catalog_proposals", ROOT / "scripts/course-catalog/prepare-catalog-proposals.py")
proposals = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proposals)
PLAN_SPEC = importlib.util.spec_from_file_location("role_planner", ROOT / "scripts/course-lifecycle-manager/moodle-template-plan.py")
planner = importlib.util.module_from_spec(PLAN_SPEC)
PLAN_SPEC.loader.exec_module(planner)
MANAGER_SPEC = importlib.util.spec_from_file_location("role_manager", ROOT / "scripts/course-lifecycle-manager/manage-moodle-courses.py")
manager = importlib.util.module_from_spec(MANAGER_SPEC)
MANAGER_SPEC.loader.exec_module(manager)


class PrepareCatalogProposalsTests(unittest.TestCase):
    def role_path(self, proposal):
        course = proposal["course"]
        return (proposals.builder.SITE / "course-templates/proposals"
                / proposals.ROLES[course["role"]] / (course["shortname"] + ".json"))

    def test_class11_english_offering_resolves_complete_subject_and_assessment_layouts(self):
        catalog = proposals.builder.read_json(proposals.builder.SITE / proposals.builder.CATALOG)
        output = {p["course"]["id"]: p for p in proposals.prepare(proposals.builder.SITE)}
        hub = next(c for c in catalog["courses"] if c["role"] == "hub"
                   and c["exam"] == "neet-ug" and c["language"] == "english"
                   and c["subscription_class"] == "class11")
        self.assertEqual(2, hub["duration_years"])
        targets = {*hub["subject_course_ids"], hub["assessment_course_id"]}
        self.assertEqual(7, len(targets))
        self.assertEqual(targets, {link["target_course_id"] for link in catalog["enrolment_links"]
                                   if link["source_course_id"] == hub["id"]})
        self.assertEqual(targets, {identity for section in output[hub["id"]]["sections"]
                                   for identity in section["course_ids"]})
        question_types, question_types_hash = planner.load_question_type_catalog(
            ROOT.parent / "academic-content-pipeline/src/academic_content_pipeline/resources/catalogs/question-types.yaml")
        selections = set()
        chapter_counts = {11: 0, 12: 0}
        for identity in sorted(targets):
            proposal = output[identity]
            course = proposal["course"]
            self.assertEqual(("neet-ug", "english"), (course["exam"], course["language"]))
            normalized, _ = planner.load_proposal(self.role_path(proposal))
            structure, structure_hash = planner.load_structure_template(
                proposals.builder.SITE / "course-templates/structures" / (course["role"] + ".yaml"))
            desired = planner.build_course_structure(
                normalized, structure, question_types, structure_hash, question_types_hash)
            self.assertEqual(identity, desired["course_identity"])
            if course["role"] == "subject":
                selections.add((course["curriculum_class"], course["subject"]))
                self.assertEqual("chapter-groups", desired["layout"])
                self.assertEqual([chapter["id"] for subject in normalized["subjects"]
                                  for chapter in subject["chapters"]],
                                 desired["section_order"])
                expected_group_titles = ["Chapter Notes/Tutorials", "Chapter Practice/Mock Tests"]
                if course["exam"] == "neet-ug":
                    expected_group_titles.append("NCERT Exemplar Test")
                self.assertTrue(all(
                    [group["title"] for group in chapter["groups"]] == expected_group_titles
                    for chapter in desired["sections"]))
                self.assertEqual([], desired["assessment_sections"])
                self.assertEqual([], normalized["assessments"])
                chapters = normalized["subjects"][0]["chapters"]
                self.assertTrue(chapters)
                chapter_counts[course["curriculum_class"]] += len(chapters)
            else:
                self.assertEqual("assessment", course["role"])
                self.assertIsNone(course["curriculum_class"])
                self.assertEqual([], normalized["subjects"])
                self.assertEqual({"full-length-mock-tests", "previous-year-papers"},
                                 {section["id"] for section in desired["assessment_sections"]})
                self.assertEqual(18, sum(len(section["files"]) for section in normalized["assessments"]))
        self.assertEqual({(level, subject) for level in (11, 12)
                          for subject in ("biology", "chemistry", "physics")}, selections)
        self.assertEqual({11: 43, 12: 38}, chapter_counts)
        sample = next(c for c in catalog["courses"] if c["role"] == "sample"
                      and c["exam"] == "neet-ug" and c["language"] == "english")
        self.assertNotIn(sample["id"], targets)
        self.assertFalse(any(sample["id"] in (link["source_course_id"], link["target_course_id"])
                             for link in catalog["enrolment_links"]))

    def test_role_subject_is_loadable_without_aliasing_course_or_broadening_subject(self):
        source = next(p for p in proposals.prepare(proposals.builder.SITE)
                      if p["course"]["role"] == "subject" and p["course"]["curriculum_class"] == 12)
        normalized, _ = planner.load_proposal(self.role_path(source))
        self.assertEqual(source["course"]["id"], normalized["course"]["id"])
        self.assertEqual(source["sections"], normalized["subjects"])
        self.assertEqual([], normalized["assessments"])
        identity = manager.course_identity_match(normalized["course"]["id"])
        self.assertTrue(manager.chapter_belongs_to_course(source["sections"][0]["chapters"][0]["id"], identity))
        self.assertFalse(manager.chapter_belongs_to_course("neet-ug:ncert:class12:mathematics:example", identity))
        other_subject = "physics" if normalized["course"]["subject"] != "physics" else "chemistry"
        self.assertFalse(manager.chapter_belongs_to_course(
            f"neet-ug:ncert:class12:{other_subject}:example", identity))
        structure, structure_hash = planner.load_structure_template(
            proposals.builder.SITE / "course-templates/structures/subject.yaml")
        catalog, catalog_hash = planner.load_question_type_catalog(
            ROOT.parent / "academic-content-pipeline/src/academic_content_pipeline/resources/catalogs/question-types.yaml")
        desired = planner.build_course_structure(normalized, structure, catalog, structure_hash, catalog_hash)
        self.assertEqual("chapter-groups", desired["layout"])
        self.assertEqual([chapter["id"] for chapter in normalized["subjects"][0]["chapters"]],
                         desired["section_order"])
        self.assertEqual([], desired["assessment_sections"])
        target = {key: normalized["course"][key] for key in ("idnumber", "fullname", "shortname", "format")}
        target.update(id=4, visible=0, idnumber="legacy-course")
        with self.assertRaisesRegex(ValueError, "exact catalog"):
            planner.build_plan(normalized, {"issues": [], "chapters": []},
                               {"course": target, "contents": []}, 4)
        target.update(
            idnumber=normalized["course"]["idnumber"],
            fullname=html.escape(normalized["course"]["fullname"]),
            shortname=normalized["course"]["shortname"],
        )
        checked_chapters = []
        for chapter in normalized["subjects"][0]["chapters"]:
            checked_chapters.append({
                "id": chapter["id"],
                "tutorials": [{"path": asset["path"], "status": "verified"}
                              for asset in chapter["tutorials"].values()],
                "question_files": [dict(asset, status="verified") for asset in chapter["question_files"]],
                "available_question_count": chapter["question_count"],
                "exemplar_quiz": {
                    "mapping_status": chapter["exemplar_quiz"]["mapping_status"],
                    "question_files": [dict(asset, status="verified")
                                       for asset in chapter["exemplar_quiz"]["question_files"]],
                    "available_question_count": chapter["exemplar_quiz"]["question_count"],
                },
            })
        inspection = {"issues": [], "chapters": checked_chapters,
                      "template_sha256": "a" * 64, "limitations": []}
        plan = planner.build_plan(normalized, inspection,
                                  {"course": target, "contents": []}, 4)
        self.assertEqual(normalized["course"]["idnumber"], plan["target"]["course"]["idnumber"])

    def test_assessment_projection_has_no_class_gate_and_rebinds_only_new_paper_identity(self):
        source = next(p for p in proposals.prepare(proposals.builder.SITE)
                      if p["course"]["role"] == "assessment" and p["course"]["exam"] == "neet-ug"
                      and p["course"]["language"] == "english")
        normalized, _ = planner.load_proposal(self.role_path(source))
        self.assertIsNone(normalized["course"]["class"])
        self.assertEqual(("neet-ug", "english"), manager.assessment_course_parts(normalized["course"]["id"]))
        for original, projected in zip(source["sections"], normalized["assessments"]):
            for old, new in zip(original["papers"], projected["files"]):
                self.assertNotEqual(old["identity"], new["identity"])
                self.assertEqual({k: v for k, v in old.items() if k != "identity"},
                                 {k: v for k, v in new.items() if k != "identity"})
        with self.assertRaises(manager.ApiError):
            manager.assessment_course_parts("bosonance-course-neet-ug-class11-english-online")

    def test_subject_content_plan_binds_content_to_chapter_group_subsections(self):
        course_identity = "bosonance-course-neet-ug-ncert-class11-biology-english-online"
        chapter_id = "neet-ug:ncert:class11:biology:kebo101"
        language = "english"
        chapter_title = "The Living World"
        module_identity = chapter_id + ":" + language
        tutorial_paths = {"html": "tutorial.html", "pdf": "tutorial.pdf"}
        tutorials = {
            role: {
                "path": path,
                "idnumber": planner.generator.external_id("tutorial", module_identity + ":" + role),
            }
            for role, path in tutorial_paths.items()
        }
        chapter_identity = planner.generator.external_id("chapter", module_identity)
        question_path = "kebo101_standard_mcq.xml"
        question = {"path": question_path, "question_count": 1}
        chapter = {
            "id": chapter_id, "title": chapter_title, "idnumber": chapter_identity,
            "quiz_idnumber": planner.generator.external_id("quiz", module_identity),
            "tutorials": tutorials, "question_files": [question],
        }
        proposal = {
            "course": {
                "id": course_identity, "role": "subject", "exam": "neet-ug",
                "languages": ["english"], "subject": "biology",
            },
            "subjects": [{"id": "biology", "title": "Biology", "chapters": [chapter]}],
        }
        digest = "a" * 64
        checked = {
            "id": chapter_id,
            "tutorials": [
                {"path": path, "role": role, "status": "verified",
                 "expected_sha256": digest, "actual_sha256": digest}
                for role, path in tutorial_paths.items()
            ],
            "question_files": [{"path": question_path, "status": "verified",
                                "expected_sha256": "b" * 64, "question_count": 1}],
            "available_question_count": 1,
        }
        sections = [{"id": 20, "number": 1, "name": chapter_title, "visible": 0,
                     "component": "", "itemid": 0}]
        modules = []
        groups = {}
        group_sections = {"notes": 21, "practice": 22, "exemplar": 23}
        group_titles = {
            "notes": "Chapter Notes/Tutorials", "practice": "Chapter Practice/Mock Tests",
            "exemplar": "NCERT Exemplar Test",
        }
        for index, groupid in enumerate(("notes", "practice", "exemplar"), 1):
            instanceid = 100 + index
            groupcmid = 30 + index
            groupidentity = planner.generator.external_id("group", module_identity + ":" + groupid)
            groups[groupid] = (groupcmid, groupidentity)
            sections.append({"id": group_sections[groupid], "number": index + 1,
                             "name": group_titles[groupid], "visible": 0,
                             "component": "mod_subsection", "itemid": instanceid})
            modules.append({
                "id": groupcmid, "module": "subsection", "instanceid": instanceid,
                "sectionid": 20, "contextid": 200 + index, "idnumber": groupidentity,
                "name": group_titles[groupid], "visible": 0, "deletioninprogress": 0,
            })
        for index, (role, path) in enumerate(tutorial_paths.items(), 1):
            cmid = 40 + index
            modules.append({
                "id": cmid, "module": "resource", "instanceid": cmid,
                "sectionid": group_sections["notes"], "contextid": 300 + index,
                "idnumber": tutorials[role]["idnumber"],
                "name": f"{chapter_title} ({role.upper()})", "visible": 0, "deletioninprogress": 0,
            })
        question_identity = planner.generator.external_id(
            "quiz-pattern", module_identity + ":standard_mcq")
        modules.append({
            "id": 50, "module": "quiz", "instanceid": 50, "sectionid": group_sections["practice"],
            "contextid": 350, "idnumber": question_identity, "name": "Standard MCQ",
            "visible": 0, "deletioninprogress": 0,
        })
        snapshot = {
            "site_url": "http://localhost", "course_identity": course_identity,
            "course": {"id": 42, "idnumber": course_identity, "shortname": "pilot", "fullname": "Pilot",
                       "format": "topics", "visible": 0},
            "enrolmentcount": 0, "subjects": [],
            "chaptersections": [{"identity": chapter_identity, "sectionid": 20}],
            "sections": sections, "modules": modules,
            "files": [
                {"id": index, "cmid": 40 + index, "filename": Path(tutorial_paths[role]).name,
                 "sha256": digest}
                for index, role in enumerate(tutorial_paths, 1)
            ],
            "quizzes": [], "warnings": [], "snapshotsha256": "c" * 64,
        }
        inspection = {
            "issues": [], "chapters": [checked], "template_sha256": "d" * 64, "limitations": [],
        }
        plan = planner.build_managed_content_plan(
            proposal, inspection, snapshot,
            question_types=[{"name": "standard_mcq", "display_name": "Standard MCQ"}],
        )
        self.assertEqual("chapter-groups", plan["layout"])
        chapter_result = plan["chapters"][0]["chapters"][0]
        self.assertEqual(20, chapter_result["chaptersectionid"])
        self.assertIsNone(chapter_result["chaptercmid"])
        group_ops = {op["group_id"]: op for op in plan["operations"]
                     if op["kind"] == "chapter-group-subsection"}
        self.assertEqual({"notes", "practice", "exemplar"}, set(group_ops))
        for groupid, (cmid, identity) in groups.items():
            self.assertEqual("keep-verified-managed", group_ops[groupid]["action"])
            self.assertEqual(cmid, group_ops[groupid]["resolved_id"])
            self.assertEqual(identity, group_ops[groupid]["identity"])
        content_ops = [op for op in plan["operations"]
                       if op["kind"] in ("tutorial-resource", "pattern-quiz")]
        self.assertEqual(3, len(content_ops))
        self.assertTrue(all(op["parent_cmid"] == groups[
            "notes" if op["kind"] == "tutorial-resource" else "practice"][0] for op in content_ops))

    def test_edited_role_snapshot_is_not_silently_trusted(self):
        source = next(p for p in proposals.prepare(proposals.builder.SITE) if p["course"]["role"] == "subject")
        edited = copy.deepcopy(source)
        edited["sections"][0]["chapters"][0]["title"] = "Unreviewed replacement"
        with self.assertRaisesRegex(ValueError, "differs"):
            planner.load_role_proposal(self.role_path(source), edited, proposals.builder.json_bytes(edited))

    def test_subject_sources_preserve_exact_chapters_and_provenance(self):
        output = proposals.prepare(proposals.builder.SITE)
        sources = proposals.load_sources(proposals.builder.SITE)
        self.assertEqual(110, len(output))
        for item in output:
            course = item["course"]
            if course["role"] != "subject":
                continue
            key = course["exam"], course["curriculum_class"], tuple(course["languages"]), course["source_set"]
            path, data, original = sources[key]
            expected = [s for s in original["subjects"] if s["id"] == course["subject"]]
            self.assertEqual(expected, item["sections"])
            self.assertEqual(proposals.builder.digest(data), item["sources"][0]["sha256"])
            self.assertIn("source-assets-require-fresh-inspection", item["issues"])

    def test_hubs_and_assessments_not_class12_gated_and_samples_explicit(self):
        output = proposals.prepare(proposals.builder.SITE)
        hubs = [p for p in output if p["course"]["role"] == "hub"]
        self.assertEqual({"class11", "class12", "class12-plus"},
                         {p["course"]["subscription_class"] for p in hubs})
        for hub in hubs:
            self.assertEqual(7, sum(len(section["course_ids"]) for section in hub["sections"]))
        assessment = next(p for p in output if p["course"]["role"] == "assessment"
                          and p["course"]["exam"] == "neet-ug" and p["course"]["language"] == "english")
        self.assertEqual(18, sum(len(section["papers"]) for section in assessment["sections"]))
        self.assertIsNone(assessment["course"]["curriculum_class"])
        for sample in [p for p in output if p["course"]["role"] == "sample"]:
            self.assertEqual(3, len(sample["sections"]))
            self.assertTrue(all(section["selected_assets"] == [] for section in sample["sections"]))


if __name__ == "__main__":
    unittest.main()
