import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import yaml


ROOT = Path(__file__).resolve().parents[1]
SITE_ROOT = ROOT.parent / "bosonance-moodle-site"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "course-lifecycle-manager" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


planner = load("test_template_planner", "moodle-template-plan.py")
manager = load("test_template_manager", "manage-moodle-courses.py")


class TemplatePlanTests(unittest.TestCase):
    def test_subject_pattern_quizzes_use_catalog_names_and_stable_identities(self):
        structure, digest = planner.load_structure_template(
            SITE_ROOT / "course-templates/structures/subject.yaml")
        chapter_id = "neet-ug:ncert:class11:biology:chapter-1"
        proposal = {
            "course": {"id": "test-subject", "exam": "neet-ug", "class": 11,
                       "languages": ["english"], "role": "subject", "subject": "biology"},
            "subjects": [{"id": "biology", "chapters": [{
                "id": chapter_id, "idnumber": "bcm:chapter:test", "title": "Chapter 1", "tutorials": {},
                "question_files": [
                    {"path": "chapter_standard_mcq.xml", "question_count": 2},
                    {"path": "chapter_assertion_reason.xml", "question_count": 3},
                    {"path": "chapter_statement_based_5.xml", "question_count": 4},
                    {"path": "chapter_statement_based_6.xml", "question_count": 5},
                ],
            }]}],
            "issues": [],
        }
        catalog = [{"name": "assertion_reason", "display_name": "Assertion Reason"},
                   {"name": "standard_mcq", "display_name": "Standard Pattern"},
                   {"name": "statement-based-5", "display_name": "Five-Statement MCQ"},
                   {"name": "statement-based-6", "display_name": "Six-Statement MCQ"},
                   {"name": "unused", "display_name": "Unused"}]
        plan = planner.build_course_structure(proposal, structure, catalog, digest, "catalog-hash")
        practice = next(group for group in plan["sections"][0]["groups"] if group["id"] == "practice")
        quizzes = practice["activities"]
        self.assertEqual(["Standard Pattern", "Assertion Reason", "Five-Statement MCQ", "Six-Statement MCQ"],
                         [quiz["title"] for quiz in quizzes])
        self.assertEqual(["standard_mcq", "assertion_reason", "statement-based-5", "statement-based-6"],
                         [quiz["question_type"] for quiz in quizzes])
        self.assertEqual(["question-pattern-quizzes"] * 4, [quiz["id"] for quiz in quizzes])
        self.assertEqual(
            [planner.generator.external_id("quiz-pattern", chapter_id + ":english:" + name)
             for name in ("standard_mcq", "assertion_reason", "statement-based-5", "statement-based-6")],
            [quiz["idnumber"] for quiz in quizzes],
        )
        legacy = copy.deepcopy(structure)
        legacy["chapter_groups"][1]["activities"] = ["standard-mcq", "other-question-type-quizzes"]
        legacy["activities"] = [item for item in legacy["activities"] if item["id"] != "question-pattern-quizzes"]
        legacy["activities"].extend([
            {"id": "standard-mcq", "module": "quiz", "title": "Standard MCQ"},
            {"id": "other-question-type-quizzes", "module": "quiz",
             "title_template": "{catalog.display_name}"},
        ])
        catalog[1]["display_name"] = "Standard MCQ"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy-subject.yaml"
            path.write_text(yaml.safe_dump(legacy), encoding="utf-8")
            loaded, legacy_hash = planner.load_structure_template(path)
        old = planner.build_course_structure(proposal, loaded, catalog, legacy_hash, "catalog-hash")
        new = planner.build_course_structure(proposal, structure, catalog, digest, "catalog-hash")
        old_quizzes = old["sections"][0]["groups"][1]["activities"]
        new_quizzes = new["sections"][0]["groups"][1]["activities"]
        self.assertEqual(
            [{key: value for key, value in quiz.items() if key != "id"} for quiz in old_quizzes],
            [{key: value for key, value in quiz.items() if key != "id"} for quiz in new_quizzes],
        )

    def test_subject_pattern_quiz_definition_must_use_catalog_title(self):
        structure = yaml.safe_load(
            (SITE_ROOT / "course-templates/structures/subject.yaml").read_text(encoding="utf-8"))
        next(item for item in structure["activities"]
             if item["id"] == "question-pattern-quizzes")["title_template"] = "Generic quiz"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "subject.yaml"
            path.write_text(yaml.safe_dump(structure), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "catalog-named"):
                planner.load_structure_template(path)

    def test_legacy_multi_statement_source_keeps_its_quiz_identity(self):
        structure, digest = planner.load_structure_template(
            SITE_ROOT / "course-templates/structures/subject.yaml")
        chapter_id = "neet-ug:ncert:class11:biology:chapter-1"
        proposal = {
            "course": {"id": "test-subject", "exam": "neet-ug", "class": 11,
                       "languages": ["english"], "role": "subject", "subject": "biology"},
            "subjects": [{"id": "biology", "chapters": [{
                "id": chapter_id, "idnumber": "bcm:chapter:test", "title": "Chapter 1", "tutorials": {},
                "question_files": [{"path": "chapter_statement_based_multi.xml", "question_count": 3},
                                   {"path": "chapter_match_list_multichoice.xml", "question_count": 2}],
            }]}],
            "issues": [],
        }
        catalog = [{"name": "statement-based-5", "display_name": "Five-Statement MCQ"},
                   {"name": "statement-based-6", "display_name": "Six-Statement MCQ"},
                   {"name": "match-list-multichoice", "display_name": "Match/List MCQ"}]
        plan = planner.build_course_structure(proposal, structure, catalog, digest, "catalog-hash")
        quizzes = plan["sections"][0]["groups"][1]["activities"]
        self.assertEqual(["statement-based-multi", "match-list-multichoice"],
                         [quiz["question_type"] for quiz in quizzes])
        quiz = quizzes[0]
        self.assertEqual("statement-based-multi", quiz["question_type"])
        self.assertEqual("Multi-Statement MCQ", quiz["title"])
        self.assertEqual(planner.generator.external_id(
            "quiz-pattern", chapter_id + ":english:statement-based-multi"), quiz["idnumber"])

    def managed_snapshot(self, proposal):
        sections = []
        modules, subjects = [], [{"key": "shared:physics", "sectionid": 10}]
        subjects = []
        index = 0
        for subject_index, subject in enumerate(proposal["subjects"], 1):
            parent_id = 9 + subject_index
            subjects.append({"key": "shared:" + subject["id"], "sectionid": parent_id})
            sections.append({"id": parent_id, "number": subject_index, "name": subject["title"],
                             "visible": 0, "component": "", "itemid": 0})
            for chapter in subject["chapters"]:
                index += 1
                cmid, subsectionid = 20 + index, 30 + index
                sections.append({"id": subsectionid, "number": subject_index + index, "name": chapter["title"],
                                 "visible": 0, "component": "mod_subsection", "itemid": 100 + index})
                modules.append({"id": cmid, "module": "subsection", "instanceid": 100 + index,
                                "sectionid": parent_id, "contextid": 200 + index,
                                "idnumber": "bcm:shared-chapter:" + chapter["id"],
                                "name": chapter["title"], "visible": 0, "deletioninprogress": 0})
        return {"site_url": "http://localhost", "course_identity": proposal["course"]["id"],
                "course": {"id": 3, "idnumber": "pilot", "categoryid": 1, "shortname": "pilot",
                           "fullname": "Pilot", "format": "topics", "visible": 0, "lang": ""},
                "enrolmentcount": 0, "subjects": subjects, "chaptersections": [],
                "sections": sections, "modules": modules,
                "files": [], "quizzes": [], "warnings": [], "snapshotsha256": "a" * 64}

    def test_managed_plan_resolves_subjects_but_requires_review_of_shared_chapter_parents(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts, proposal, inspection = self.inspect(Path(temp))
            result = planner.build_managed_content_plan(
                proposal, inspection, self.managed_snapshot(proposal))
            self.assertTrue(result["readonly"])
            self.assertFalse(result["apply_supported"])
            self.assertFalse(result["adoption_performed"])
            self.assertEqual(3, result["summary"]["keep-verified-managed"])
            self.assertEqual(3, result["summary"]["review-shared-chapter-reuse"])
            self.assertEqual(6, result["summary"]["conditional-create"])
            self.assertEqual(3, result["summary"]["conditional-empty-shell"])
            tutorials = [op for op in result["operations"] if op["kind"] == "tutorial-resource"]
            quizzes = [op for op in result["operations"] if op["kind"] == "primary-quiz"]
            self.assertTrue(all(op["action"] == "conditional-create" for op in tutorials))
            self.assertTrue(all(op["action"] == "conditional-empty-shell"
                                and op["population"] == "blocked-until-shared-bank-import-audits-and-mark-review"
                                for op in quizzes))
            self.assertEqual(0, sum(op["kind"] == "exemplar-quiz" for op in result["operations"]))

    def test_managed_plan_splits_question_types_and_orders_standard_first(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            for chapter in inspection["chapters"]:
                subject = chapter["subject"]
                chapter["question_files"][0]["path"] = subject + "_standard_mcq.xml"
            inspection["chapters"][0]["question_files"].append({
                "path": "physics_assertion_reason.xml", "status": "verified", "question_count": 1,
                "expected_sha256": "b" * 64,
            })
            question_types = [
                {"name": "assertion_reason", "display_name": "Assertion Reason"},
                {"name": "standard_mcq", "display_name": "Standard MCQ"},
            ]
            result = planner.build_managed_content_plan(
                proposal, inspection, self.managed_snapshot(proposal), question_types=question_types)
            chapter_id = proposal["subjects"][0]["chapters"][0]["id"]
            quizzes = [op for op in result["operations"]
                       if op["kind"] == "pattern-quiz" and op["source_chapter_id"] == chapter_id]
            self.assertEqual(["standard_mcq", "assertion_reason"],
                             [op["question_type"] for op in quizzes])
            self.assertTrue(all(len(op["question_files"]) == 1 for op in quizzes))
            self.assertTrue(all(op["identity"].startswith("bcm:quiz-pattern:") for op in quizzes))
            self.assertFalse(any(op["kind"] == "primary-quiz" for op in result["operations"]))

    def test_managed_plan_uses_current_catalog_names_and_normalized_filenames(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            for chapter in inspection["chapters"]:
                chapter["question_files"][0]["path"] = chapter["subject"] + "_conceptual_mcq.xml"
            inspection["chapters"][0]["question_files"].append({
                "path": "physics_calculation_mcq.xml", "status": "verified", "question_count": 1,
                "expected_sha256": "b" * 64,
            })
            catalog_path = Path(temp) / "question-types.yaml"
            catalog_path.write_text(
                "question-types:\n"
                "  - name: conceptual-mcq\n    display-name: Conceptual MCQ\n"
                "  - name: calculation-mcq\n    display-name: Calculation MCQ\n",
                encoding="utf-8",
            )
            question_types, _ = planner.load_question_type_catalog(catalog_path)
            result = planner.build_managed_content_plan(
                proposal, inspection, self.managed_snapshot(proposal), question_types=question_types)
            chapter_id = proposal["subjects"][0]["chapters"][0]["id"]
            quizzes = [op for op in result["operations"]
                       if op["kind"] == "pattern-quiz" and op["source_chapter_id"] == chapter_id]
            self.assertEqual(["conceptual-mcq", "calculation-mcq"], [op["question_type"] for op in quizzes])

    def test_managed_plan_blocks_unverified_tutorial_and_never_adopts_namesakes(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.managed_snapshot(proposal)
            snapshot["modules"].append({"id": 50, "module": "resource", "instanceid": 9, "sectionid": 31,
                "contextid": 250, "idnumber": "unmanaged", "name": "Reviewed chapter (HTML)",
                "visible": 0, "deletioninprogress": 0})
            snapshot["files"].append({"id": 1, "cmid": 50, "filearea": "content", "itemid": 0,
                "filepath": "/", "filename": "old.html", "filesize": 1, "contenthash": "a" * 40,
                "sha256": "b" * 64})
            inspection["chapters"][0]["tutorials"][0]["status"] = "checksum-mismatch"
            result = planner.build_managed_content_plan(proposal, inspection, snapshot)
            first = next(op for op in result["operations"] if op["kind"] == "tutorial-resource")
            self.assertEqual("blocked", first["action"])
            snapshot["modules"][0]["idnumber"] = "unmanaged-chapter"
            second = planner.build_managed_content_plan(proposal, inspection, snapshot)
            candidate = next(op for op in second["operations"] if op["kind"] == "chapter-subsection")
            self.assertEqual("review-existing", candidate["action"])
            self.assertEqual([21], candidate["candidate_ids"])

    def test_managed_plan_exemplar_requires_verified_mapping_and_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, checkpoint = self.attach_exemplar(path, root)
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            snapshot = self.managed_snapshot(proposal)
            result = planner.build_managed_content_plan(proposal, inspection, snapshot)
            exemplar = next(op for op in result["operations"] if op["kind"] == "exemplar-quiz")
            self.assertEqual("conditional-empty-shell", exemplar["action"])
            self.assertEqual(1, exemplar["verified_question_count"])
            self.assertEqual(proposal["subjects"][0]["chapters"][0]["exemplar_quiz"]["idnumber"],
                             exemplar["identity"])
            checkpoint.write_text('{"status":"changed"}')
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            blocked = planner.build_managed_content_plan(proposal, inspection, snapshot)
            self.assertEqual("blocked", next(op for op in blocked["operations"]
                                             if op["kind"] == "exemplar-quiz")["action"])

    def test_primary_content_cli_inspects_exemplar_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, _ = self.attach_exemplar(path, root)
            proposal, _ = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            snapshot = self.managed_snapshot(proposal)
            output = root / "content-plan.json"
            with patch.object(manager, "MoodleClient"), \
                    patch.object(manager, "validate_managed", return_value=snapshot), \
                    contextlib.redirect_stdout(io.StringIO()):
                manager.main([
                    "--url", "http://localhost", "plan-primary-content", "--course-id", "3",
                    "--expected-idnumber", "pilot", "--template", str(path),
                    "--source-root", str(sources), "--artifact-root", str(artifacts),
                    "--exemplar-source-root", str(extra_sources),
                    "--exemplar-artifact-root", str(extra_outputs), "--output", str(output),
                ])
            result = json.loads(output.read_text())
            exemplar = next(op for op in result["operations"] if op["kind"] == "exemplar-quiz")
            self.assertEqual("conditional-empty-shell", exemplar["action"])
            self.assertEqual(1, exemplar["verified_question_count"])

    def test_managed_plan_proposes_update_only_for_exact_tutorial_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.managed_snapshot(proposal)
            initial = planner.build_managed_content_plan(proposal, inspection, snapshot)
            tutorial = next(op for op in initial["operations"] if op["kind"] == "tutorial-resource")
            chapter = next(op for op in initial["operations"] if op["kind"] == "chapter-subsection"
                           and op["identity"] == tutorial["parent_identity"])
            snapshot["modules"].append({"id": 80, "module": "resource", "instanceid": 90,
                "sectionid": chapter["child_section_id"], "contextid": 280,
                "idnumber": tutorial["identity"], "name": tutorial["name"],
                "visible": 0, "deletioninprogress": 0})
            snapshot["files"].append({"id": 1, "cmid": 80, "filearea": "content", "itemid": 0,
                "filepath": "/", "filename": "old.html", "filesize": 1, "contenthash": "a" * 40,
                "sha256": "b" * 64})
            result = planner.build_managed_content_plan(proposal, inspection, snapshot)
            update = next(op for op in result["operations"]
                          if op["kind"] == "tutorial-resource" and op["identity"] == tutorial["identity"])
            self.assertEqual("update-proposed", update["action"])
            self.assertEqual(1, result["summary"]["update-proposed"])
            self.assertEqual(80, update["resolved_id"])
            self.assertEqual([80], update["candidate_ids"])
            self.assertEqual({"filename": "old.html", "sha256": "b" * 64}, update["current_file"])
            snapshot["modules"][-1]["idnumber"] = "unmanaged"
            review = planner.build_managed_content_plan(proposal, inspection, snapshot)
            candidate = next(op for op in review["operations"]
                             if op["kind"] == "tutorial-resource" and op["identity"] == tutorial["identity"])
            self.assertEqual("review-existing", candidate["action"])

    def test_managed_plan_resolves_explicitly_mapped_native_identities(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.managed_snapshot(proposal)
            for module, subject in zip(snapshot["modules"], proposal["subjects"]):
                module["managedidentity"] = subject["chapters"][0]["idnumber"]
                module["idnumber"] = "external-" + str(module["id"])
            initial = planner.build_managed_content_plan(proposal, inspection, snapshot)
            chapter = next(op for op in initial["operations"] if op["kind"] == "chapter-subsection")
            self.assertEqual("keep-verified-managed", chapter["action"])
            tutorial = next(op for op in initial["operations"] if op["kind"] == "tutorial-resource"
                            and op["parent_identity"] == chapter["identity"])
            snapshot["modules"].append({"id": 80, "module": "resource", "instanceid": 90,
                "sectionid": chapter["child_section_id"], "contextid": 280, "idnumber": "external-resource",
                "managedidentity": tutorial["identity"], "name": tutorial["name"], "visible": 0,
                "deletioninprogress": 0})
            snapshot["files"].append({"id": 1, "cmid": 80, "filearea": "content", "itemid": 0,
                "filepath": "/", "filename": "old.html", "filesize": 1, "contenthash": "a" * 40,
                "sha256": "b" * 64})
            result = planner.build_managed_content_plan(proposal, inspection, snapshot)
            update = next(op for op in result["operations"]
                          if op["kind"] == "tutorial-resource" and op["identity"] == tutorial["identity"])
            self.assertEqual("update-proposed", update["action"])
            self.assertEqual(80, update["resolved_id"])
            self.assertEqual("external-resource", snapshot["modules"][-1]["idnumber"])

    def test_managed_plan_recognizes_exact_empty_tutorial_shell(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.managed_snapshot(proposal)
            initial = planner.build_managed_content_plan(proposal, inspection, snapshot)
            tutorial = next(op for op in initial["operations"] if op["kind"] == "tutorial-resource")
            chapter = next(op for op in initial["operations"] if op["kind"] == "chapter-subsection"
                           and op["identity"] == tutorial["parent_identity"])
            snapshot["modules"].append({"id": 80, "module": "resource", "instanceid": 90,
                "sectionid": chapter["child_section_id"], "contextid": 280,
                "idnumber": tutorial["identity"], "name": tutorial["name"],
                "visible": 0, "deletioninprogress": 0})
            result = planner.build_managed_content_plan(proposal, inspection, snapshot)
            operation = next(op for op in result["operations"]
                             if op["kind"] == "tutorial-resource" and op["identity"] == tutorial["identity"])
            self.assertEqual("fill-empty-shell", operation["action"])
            self.assertEqual(80, operation["resolved_id"])
            self.assertEqual([80], operation["candidate_ids"])

    def test_reviewed_title_reference_resolves_ocr_or_missing_titles_without_editing_proposal(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.managed_snapshot(proposal)
            chapter = proposal["subjects"][0]["chapters"][0]
            original = chapter["title"]
            chapter["title"] = None
            result = planner.build_managed_content_plan(
                proposal, inspection, snapshot, {chapter["id"]: original}, "b" * 64)
            operation = next(op for op in result["operations"]
                             if op["kind"] == "chapter-subsection" and op["source_chapter_id"] == chapter["id"])
            self.assertIsNone(chapter["title"])
            self.assertEqual(original, operation["name"])
            self.assertIsNone(operation["proposal_title"])
            self.assertEqual("reviewed-reference", operation["title_source"])
            self.assertEqual("review-shared-chapter-reuse", operation["action"])
            self.assertEqual("b" * 64, result["title_reference_sha256"])

    def bank_inventory(self, name="Question 1", **question_changes):
        question = {"questionid": 12, "entryid": 20, "categoryid": 2, "version": 3, "name": name,
                    "qtype": "multichoice", "status": "ready", "timemodified": 10, **question_changes}
        return {
            "schema_version": 1, "document_type": "moodle-shared-bank-inventory", "readonly": True,
            "site_url": "http://localhost",
            "bank": {"courseid": 4, "cmid": 8, "contextid": 25, "instance": 2, "name": "Shared", "modname": "qbank"},
            "categories": [{"categoryid": 1, "parentid": 0, "name": "top", "entrycount": 0},
                           {"categoryid": 2, "parentid": 1, "name": "english", "entrycount": 1}],
            "questions": [question],
        }

    def test_shared_bank_candidates_preserve_versions_and_do_not_plan_population(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            proposal = yaml.safe_load(path.read_text())
            chapter = proposal["subjects"][0]["chapters"][0]
            raw = (b'<quiz><question type="category"><category><text>$module$/top/english</text></category></question>'
                   b'<question type="multichoice"><name><text>Question 1</text></name></question></quiz>')
            (artifacts / "physics.xml").write_bytes(raw)
            chapter["question_files"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
            path.write_text(yaml.safe_dump(proposal))
            bank = self.bank_inventory()
            proposal, inspection = planner.inspect_template(path, sources, artifacts, bank_inventory=bank)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            primary = next(item for item in result["operations"] if item["kind"] == "quiz-shell")
            plan = primary["question_files"][0]["shared_bank_plan"]
            self.assertEqual("review-existing", plan["status"])
            self.assertEqual({"questionid": 12, "entryid": 20, "version": 3, "categoryid": 2},
                             plan["questions"][0]["candidate"])
            self.assertEqual(25, primary["question_bank"]["contextid"])
            self.assertTrue(primary["population"].startswith("not-planned"))
            self.assertFalse(result["apply_supported"])
            bank["questions"][0]["version"] = 4
            _, changed = planner.inspect_template(path, sources, artifacts, bank_inventory=bank)
            self.assertNotEqual(result["planhash"], planner.build_plan(proposal, changed, self.snapshot(), 3)["planhash"])

    def test_shared_bank_matching_is_category_qualified_and_blocks_ambiguity_or_not_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            raw = (b'<quiz><question type="category"><category><text>$module$/top/english</text></category></question>'
                   b'<question type="multichoice"><name><text>Question 1</text></name></question></quiz>')
            (root / "questions.xml").write_bytes(raw)
            record = {"path": "questions.xml", "sha256": hashlib.sha256(raw).hexdigest()}
            bank = self.bank_inventory()
            for status in ("draft", "hidden"):
                bank["questions"][0]["status"] = status
                result = planner.plan_bank_file(record, root, planner.bank_lookup(bank))
                self.assertEqual("blocked", result["status"])
            bank = self.bank_inventory(qtype="match")
            self.assertEqual("blocked", planner.plan_bank_file(record, root, planner.bank_lookup(bank))["status"])
            bank = self.bank_inventory()
            bank["categories"][1]["name"] = "english_bengali"
            self.assertEqual("needs-import", planner.plan_bank_file(record, root, planner.bank_lookup(bank))["status"])
            bank = self.bank_inventory()
            bank["questions"].append(dict(bank["questions"][0], entryid=21, questionid=13))
            self.assertEqual("blocked", planner.plan_bank_file(record, root, planner.bank_lookup(bank))["status"])
            (root / "questions.xml").write_bytes(b"changed")
            self.assertEqual("blocked", planner.plan_bank_file(record, root, planner.bank_lookup(bank))["status"])

    def test_moodle_matching_xml_uses_native_match_bank_type_without_changing_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            raw = (b'<quiz><question type="category"><category><text>$module$/top/english</text></category></question>'
                   b'<question type="matching"><name><text>Question 1</text></name></question></quiz>')
            (root / "matching.xml").write_bytes(raw)
            record = {"path": "matching.xml", "sha256": hashlib.sha256(raw).hexdigest()}
            plan = planner.plan_bank_file(record, root, planner.bank_lookup(self.bank_inventory(qtype="match")))
            self.assertEqual("review-existing", plan["status"])
            self.assertEqual("matching", plan["questions"][0]["xml_qtype"])
            self.assertEqual("match", plan["questions"][0]["qtype"])
            self.assertEqual(raw, (root / "matching.xml").read_bytes())

    def fixture(self, root, class_level=11):
        sources, artifacts = root / "sources", root / "artifacts"
        sources.mkdir()
        artifacts.mkdir()

        def asset(directory, name, raw, **extra):
            (directory / name).write_bytes(raw)
            return {"path": name, "sha256": hashlib.sha256(raw).hexdigest(), **extra}

        chapters = []
        for subject in ("physics", "chemistry", "biology"):
            source = asset(sources, subject + ".md", b"# Reviewed Chapter\n")
            html = asset(artifacts, subject + ".html", b"<html>Tutorial</html>")
            pdf = asset(artifacts, subject + ".pdf", b"%PDF-1.4 fixture")
            xml = asset(artifacts, subject + ".xml",
                        b'<quiz><question type="category"/><question type="multichoice"/></quiz>', question_count=1)
            chapters.append({
                "id": f"neet-ug:ncert:class{class_level}:{subject}:stable-key", "exam": "neet-ug", "source_set": "ncert",
                "class": class_level, "subject": subject, "chapter_key": "stable-key", "title": "Reviewed Chapter",
                "order": 1, "placeholder": False, "source": source, "issues": [],
                "variants": [{"languages": ["english"], "issues": ["unverified-source:legacy-artifact"],
                              "status": "incomplete", "tutorials": {"html": html, "pdf": pdf},
                              "question_files": [xml], "question_count": 1, "target_questions": 2,
                              "generation_status": "in_progress", "missing_question_files": ["pending.xml"]}],
            })
        index = {"schema_version": 1, "document_type": "chapter-index", "chapters": chapters}
        (root / "index.json").write_text(json.dumps(index))
        proposal = planner.generator.generate_template(index, "neet-ug", "ncert", class_level, ["english"], True)
        path = root / "template.yaml"
        path.write_text(yaml.safe_dump(proposal), encoding="utf-8")
        return path, sources, artifacts

    def snapshot(self):
        return {
            "course": {"id": 3, "idnumber": "sandbox", "fullname": "Disposable course",
                       "shortname": "sandbox", "visible": 0, "format": "topics", "categoryid": 1},
            "contents": [{"id": 1, "section": 0, "name": "General", "component": None, "modules": []},
                         {"id": 2, "section": 1, "name": "New section", "component": None, "modules": []}],
        }

    def inspect(self, root):
        path, sources, artifacts = self.fixture(root)
        proposal, inspection = planner.inspect_template(path, sources, artifacts)
        return path, sources, artifacts, proposal, inspection

    def test_proposal_validation_requires_stable_category_path_and_title_case(self):
        with tempfile.TemporaryDirectory() as temp:
            path, _, _ = self.fixture(Path(temp))
            proposal = yaml.safe_load(path.read_text())
            proposal["course"]["category_path"][0]["idnumber"] = "unstable"
            path.write_text(yaml.safe_dump(proposal))
            with self.assertRaisesRegex(ValueError, "category"):
                planner.load_proposal(path)
            proposal["course"]["category_path"][0]["idnumber"] = planner.generator.external_id(
                "category", proposal["course"]["category_path"][0]["identity"])
            proposal["subjects"][0]["chapters"][0]["title"] = "Reviewed chapter"
            path.write_text(yaml.safe_dump(proposal))
            with self.assertRaisesRegex(ValueError, "Title Case"):
                planner.load_proposal(path)

    def attach_exemplar(self, path, root):
        source_root, output_root = root / "exemplar-sources", root / "exemplar-outputs"
        source_id = "class11:physics:keep302"
        pdf = source_root / "class11/physics/keep302.pdf"
        xml = output_root / "class11/physics/keep302_neet_ug_english.xml"
        checkpoint = xml.with_suffix(".extract.json")
        pdf.parent.mkdir(parents=True)
        xml.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF Exemplar source")
        xml.write_bytes(b'<quiz><question type="multichoice"/></quiz>')
        checkpoint.write_text('{"status":"completed"}')

        def record(file, directory, **extra):
            return {"path": file.relative_to(directory).as_posix(), "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                    **extra}

        proposal = yaml.safe_load(path.read_text())
        chapter = proposal["subjects"][0]["chapters"][0]
        value = {"status": "ready", "mapping_status": "matched", "issues": [],
                 "sources": [{"id": source_id, "title": "Exemplar Chapter", "source": record(pdf, source_root)}],
                 "question_count": 1,
                 "question_files": [record(xml, output_root, source_id=source_id, status="ready", question_count=1,
                                           checkpoint=record(checkpoint, output_root))]}
        chapter["exemplar_quiz"] = planner.generator.exemplar_quiz(value, chapter["id"], ["english"])
        path.write_text(yaml.safe_dump(proposal))
        return source_root, output_root, checkpoint

    def test_partial_verified_assets_are_planned_with_provenance_warnings(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            self.assertEqual(3, len(inspection["chapters"]))
            self.assertEqual({"propose-create": 15, "review-existing": 0, "skip": 0}, result["summary"])
            self.assertFalse(result["apply_supported"])
            self.assertTrue(any("unverified-source" in issue for issue in result["issues"]))
            quizzes = [item for item in result["operations"] if item["kind"] == "quiz-shell"]
            self.assertTrue(all(item["available_question_count"] == 1 for item in quizzes))
            self.assertTrue(all(item["population"].startswith("not-planned") for item in quizzes))
            self.assertEqual(["pending.xml"], result["chapter_inventory"][0]["missing_question_files"])

    def test_missing_and_checksum_changed_files_are_skipped_not_blocking_other_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            (artifacts / "physics.html").unlink()
            (artifacts / "chemistry.pdf").write_bytes(b"%PDF- changed")
            proposal, inspection = planner.inspect_template(path, sources, artifacts)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            self.assertEqual(2, result["summary"]["skip"])
            self.assertEqual(13, result["summary"]["propose-create"])
            self.assertTrue(any(issue.endswith(":missing") for issue in result["issues"]))
            self.assertTrue(any(issue.endswith(":checksum-mismatch") for issue in result["issues"]))

    def test_placeholders_never_plan_content_creates(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            data = yaml.safe_load(path.read_text())
            data["subjects"][0]["chapters"][0]["placeholder"] = True
            path.write_text(yaml.safe_dump(data))
            proposal, inspection = planner.inspect_template(path, sources, artifacts)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            self.assertEqual(4, result["summary"]["skip"])

    def test_existing_names_are_review_candidates_never_keep_or_adopt(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.snapshot()
            snapshot["contents"].extend([
                {"id": 4, "section": 2, "name": "Physics", "component": None, "modules": [
                    {"id": 5, "modname": "subsection", "name": "Reviewed Chapter",
                     "instance": 10, "customdata": '{"sectionid":"6"}'}]},
                {"id": 6, "section": 3, "name": "Reviewed Chapter", "component": "mod_subsection", "itemid": 10, "modules": [
                    {"id": 7, "modname": "resource", "name": "Reviewed Chapter (HTML)"},
                    {"id": 8, "modname": "quiz", "name": "Legacy quiz"}]},
            ])
            result = planner.build_plan(proposal, inspection, snapshot, 3)
            self.assertEqual(4, result["summary"]["review-existing"])
            self.assertTrue(all(item["action"] not in ("keep", "update", "delete") for item in result["operations"]))

    def test_native_module_order_is_preserved_and_bound_to_plan_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, _, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.snapshot()
            snapshot["contents"][1]["modules"] = [
                {"id": 9, "modname": "resource", "name": "First"},
                {"id": 4, "modname": "resource", "name": "Second"},
            ]
            result = planner.build_plan(proposal, inspection, snapshot, 3)
            section = next(item for item in result["target"]["sections"] if item["id"] == snapshot["contents"][1]["id"])
            self.assertEqual([9, 4], [item["id"] for item in section["modules"]])
            snapshot["contents"][1]["modules"].reverse()
            self.assertNotEqual(result["planhash"], planner.build_plan(proposal, inspection, snapshot, 3)["planhash"])

    def test_planhash_is_stable_but_changes_with_target_or_source_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts, proposal, inspection = self.inspect(Path(temp))
            snapshot = self.snapshot()
            first = planner.build_plan(proposal, inspection, snapshot, 3)
            reordered = copy.deepcopy(snapshot)
            reordered["contents"].reverse()
            self.assertEqual(first, planner.build_plan(proposal, inspection, reordered, 3))
            snapshot["contents"][1]["name"] = "Changed section"
            self.assertNotEqual(first["planhash"], planner.build_plan(proposal, inspection, snapshot, 3)["planhash"])
            (sources / "physics.md").write_text("changed source")
            proposal, changed = planner.inspect_template(path, sources, artifacts)
            self.assertNotEqual(first["planhash"], planner.build_plan(proposal, changed, self.snapshot(), 3)["planhash"])

    def test_rejects_traversal_and_symlink_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            data = yaml.safe_load(path.read_text())
            data["subjects"][0]["chapters"][0]["source"]["path"] = "../outside.md"
            path.write_text(yaml.safe_dump(data))
            with self.assertRaisesRegex(ValueError, "safe relative"):
                planner.inspect_template(path, sources, artifacts)
            data["subjects"][0]["chapters"][0]["source"]["path"] = "physics.md"
            path.write_text(yaml.safe_dump(data))
            outside = Path(temp) / "outside.html"
            outside.write_text("<html>outside</html>")
            (artifacts / "physics.html").unlink()
            (artifacts / "physics.html").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "escapes"):
                planner.inspect_template(path, sources, artifacts)

    def test_rejects_duplicate_yaml_and_inconsistent_stable_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            original = path.read_text()
            path.write_text(original + "\nschema_version: 1\n")
            with self.assertRaisesRegex(ValueError, "distinct"):
                planner.load_proposal(path)
            path.write_text(original)
            data = yaml.safe_load(original)
            data["subjects"][0]["chapters"][0]["idnumber"] = "fabricated"
            path.write_text(yaml.safe_dump(data))
            with self.assertRaisesRegex(ValueError, "stable module"):
                planner.load_proposal(path)

    def test_invalid_exam_type_and_class11_mock_are_explicit_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            path, _, _ = self.fixture(Path(temp))
            data = yaml.safe_load(path.read_text())
            original = copy.deepcopy(data)
            data["course"]["exam"] = ["neet-ug"]
            path.write_text(yaml.safe_dump(data))
            with self.assertRaisesRegex(ValueError, "course identity"):
                planner.load_proposal(path)
            original["assessments"].append({"kind": "full-length-mocks", "status": "unresolved", "files": []})
            path.write_text(yaml.safe_dump(original))
            with self.assertRaisesRegex(ValueError, "Class 11 mock"):
                planner.load_proposal(path)

    def test_assessment_template_roundtrip_and_source_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, sources, artifacts = self.fixture(root, 12)
            previous, mock = root / "previous", root / "mocks"
            previous.mkdir()
            mock.mkdir()
            def paper(path, category):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f'<quiz><question type="category"><category><text>$module$/top/{category}'
                                '</text></category></question><question type="multichoice">'
                                '<defaultgrade>4</defaultgrade></question></quiz>')
            p1 = previous / "previous-year-question-bank/neet-ug/2024/a_neet_ug_english.xml"
            p2 = previous / "previous-year-question-bank/neet-ug/2025/b_neet_ug_english.xml"
            m1, m2 = mock / "one.xml", mock / "two.xml"
            paper(p1, "previous-year-question-bank/neet-ug/2024/paper/english")
            paper(p2, "previous-year-question-bank/neet-ug/2025/paper/english")
            paper(m1, "full-length-mock-papers/neet-ug/2025/english/test_001/full_paper")
            paper(m2, "full-length-mock-papers/neet-ug/2025/english/test_002/full_paper")
            inventory = manager.assessment_inventory(previous, mock, [m2, m1], "neet-ug:ncert:class12:english")
            inventory_path = root / "inventory.json"
            inventory_path.write_text(json.dumps(inventory))
            template = root / "complete.yaml"
            arguments = ["--index", str(root / "index.json"), "--exam", "neet-ug",
                         "--source-set", "ncert", "--class-level", "12", "--draft",
                         "--assessment-inventory", str(inventory_path), "--output", str(template)]
            self.assertEqual(0, planner.generator.main(arguments))
            proposal, unchecked = planner.inspect_template(template, sources, artifacts)
            self.assertEqual(["full-length-mocks", "previous-year-mocks"],
                             [entry["kind"] for entry in proposal["assessments"]])
            self.assertEqual(["2024", "2025"],
                             [entry["name"] for entry in proposal["assessments"][1]["files"]])
            self.assertEqual(["two.xml", "one.xml"], [entry["path"] for entry in proposal["assessments"][0]["files"]])
            self.assertEqual(["unchecked"] * 4, [entry["status"] for entry in unchecked["assessments"]])
            self.assertIn("assessment-files:unchecked:explicit-roots-required", unchecked["issues"])
            _, verified = planner.inspect_template(template, sources, artifacts, previous_root=previous, mock_root=mock)
            self.assertEqual(["verified"] * 4, [entry["status"] for entry in verified["assessments"]])
            output = root / "derived.json"
            with contextlib.redirect_stdout(io.StringIO()):
                manager.main(["assessment-inventory", "--template", str(template),
                              "--previous-root", str(previous), "--mock-root", str(mock), "--output", str(output)])
            derived = json.loads(output.read_text())
            self.assertEqual(inventory["assets"], derived["assets"])
            self.assertEqual(hashlib.sha256(template.read_bytes()).hexdigest(), derived["template_sha256"])
            self.assertEqual(derived, manager.load_assessment_inventory(output))
            wrong_course = arguments.copy()
            wrong_course[wrong_course.index("ncert")] = "other"
            wrong_course[-1] = str(root / "wrong.yaml")
            self.assertEqual(1, planner.generator.main(wrong_course))
            tampered = copy.deepcopy(inventory)
            tampered["inventoryhash"] = "0" * 64
            inventory_path.write_text(json.dumps(tampered))
            self.assertEqual(1, planner.generator.main(arguments[:-1] + [str(root / "tampered.yaml")]))
            inventory_path.write_text(json.dumps(inventory))
            data = yaml.safe_load(template.read_text())
            files = data["assessments"][1]["files"]
            files.reverse()
            template.write_text(yaml.safe_dump(data))
            self.assertEqual(["2025", "2024"],
                             [item["name"] for item in planner.load_proposal(template)[0]["assessments"][1]["files"]])
            files.reverse()
            files[0]["name"] = "2023"
            template.write_text(yaml.safe_dump(data))
            with self.assertRaisesRegex(ValueError, "assessment"):
                planner.load_proposal(template)
            files[0]["name"] = "2024"
            files.append(copy.deepcopy(files[0]))
            template.write_text(yaml.safe_dump(data))
            with self.assertRaisesRegex(ValueError, "sequence|distinct"):
                planner.load_proposal(template)
            files.pop()
            template.write_text(yaml.safe_dump(data))
            p1.write_text(p1.read_text().replace("<defaultgrade>4", "<defaultgrade>3"))
            with self.assertRaisesRegex(ValueError, "changed"):
                planner.inspect_template(template, sources, artifacts, previous_root=previous, mock_root=mock)
            self.assertEqual(1, planner.generator.main(arguments[:-1] + [str(root / "stale.yaml")]))
            with self.assertRaisesRegex(manager.ApiError, "changed"):
                manager.main(["assessment-inventory", "--template", str(template),
                              "--previous-root", str(previous), "--mock-root", str(mock),
                              "--output", str(root / "stale.json")])

    def test_xml_entities_and_wrong_question_counts_are_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            xml = root / "questions.xml"
            raw = b'<!DOCTYPE quiz [<!ENTITY unsafe "text">]><quiz><question type="multichoice"/></quiz>'
            xml.write_bytes(raw)
            record = {"path": xml.name, "sha256": hashlib.sha256(raw).hexdigest(), "question_count": 1}
            self.assertEqual("unsupported-xml-entities", planner.check_asset(record, root, "questions")["status"])
            raw = b"<quiz/>"
            xml.write_bytes(raw)
            record["sha256"] = hashlib.sha256(raw).hexdigest()
            self.assertEqual("invalid-question-inventory", planner.check_asset(record, root, "questions")["status"])

    def test_html_preflight_checks_local_images_css_and_reports_rendering_gaps(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pages").mkdir()
            (root / "images").mkdir()
            (root / "styles").mkdir()
            image = root / "images" / "diagram.png"
            image.write_bytes(b"image")
            background = root / "images" / "background.png"
            background.write_bytes(b"background")
            (root / "styles" / "theme.css").write_text(
                "body { background: url('../images/background.png'); }", encoding="utf-8")
            raw = (b'<html><head><link rel="stylesheet" href="../styles/theme.css"></head><body>'
                   b'<img src="../images/diagram.png" alt="diagram" '
                   b'srcset="data:image/png;base64,AAAA 1x, ../images/diagram.png 2x">'
                   b'<span>\\(x + 1\\)</span><svg></svg></body></html>')
            html = root / "pages" / "lesson.html"
            html.write_bytes(raw)
            record = {"path": "pages/lesson.html", "sha256": hashlib.sha256(raw).hexdigest()}
            result = planner.check_asset(record, root, "html")
            self.assertEqual("verified", result["status"])
            self.assertEqual(1, result["formula_reference_count"])
            self.assertEqual("not-rendered", result["formula_rendering_status"])
            self.assertEqual(2, result["diagram_reference_count"])
            verified = {item["path"] for item in result["linked_assets"] if item["status"] == "verified"}
            self.assertEqual({"images/diagram.png", "images/background.png", "styles/theme.css"}, verified)

    def test_html_preflight_blocks_missing_or_escaping_local_references(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "assets"
            root.mkdir()
            html = root / "lesson.html"
            for reference, expected in (("missing.png", "missing-linked-asset"),
                                        ("../../outside.png", "unsafe-linked-asset")):
                raw = f'<html><img src="{reference}"></html>'.encode()
                html.write_bytes(raw)
                record = {"path": html.name, "sha256": hashlib.sha256(raw).hexdigest()}
                self.assertEqual(expected, planner.check_asset(record, root, "html")["status"])

    def test_broken_html_dependency_is_reported_and_skipped_in_course_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            raw = b'<html><img src="missing-diagram.png"></html>'
            (artifacts / "physics.html").write_bytes(raw)
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data["subjects"][0]["chapters"][0]["tutorials"]["html"]["sha256"] = hashlib.sha256(raw).hexdigest()
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            proposal, inspection = planner.inspect_template(path, sources, artifacts)
            html = next(item for item in inspection["chapters"][0]["tutorials"] if item["role"] == "html")
            self.assertEqual("missing-linked-asset", html["status"])
            self.assertTrue(any("missing-linked-asset" in issue for issue in inspection["issues"]))
            plan = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            operation = next(item for item in plan["operations"]
                             if item["kind"] == "tutorial-resource" and item["asset"]["role"] == "html")
            self.assertEqual("skip", operation["action"])
            self.assertEqual("missing-linked-asset", operation["reason"])

    def test_html_preflight_bounds_linked_css_size(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            css = root / "theme.css"
            with css.open("wb") as stream:
                stream.truncate(5 * 1024 * 1024 + 1)
            raw = b'<html><link rel="stylesheet" href="theme.css"></html>'
            (root / "lesson.html").write_bytes(raw)
            record = {"path": "lesson.html", "sha256": hashlib.sha256(raw).hexdigest()}
            result = planner.check_asset(record, root, "html")
            self.assertEqual("invalid-linked-asset", result["status"])
            self.assertEqual("too-large", result["linked_assets"][0]["status"])

    def test_site_home_visible_courses_and_broken_links_are_rejected(self):
        snapshot = self.snapshot()
        with self.assertRaises(ValueError):
            planner.normalize_target(snapshot, 1)
        snapshot["course"]["visible"] = 1
        with self.assertRaisesRegex(ValueError, "hidden topics"):
            planner.normalize_target(snapshot, 3)
        snapshot["course"]["visible"] = 0
        snapshot["contents"][1]["modules"] = [
            {"id": 5, "modname": "subsection", "name": "Broken", "customdata": '{"sectionid":99}'}]
        with self.assertRaisesRegex(ValueError, "missing section"):
            planner.normalize_target(snapshot, 3)

    def test_native_planning_accepts_blank_legacy_idnumber_without_adopting(self):
        snapshot = self.snapshot()
        snapshot["course"]["idnumber"] = ""
        target = planner.normalize_target(snapshot, 3)
        self.assertEqual("", target["course"]["idnumber"])

    def test_subsection_cannot_point_to_an_unrelated_top_level_section(self):
        snapshot = self.snapshot()
        snapshot["contents"][1]["modules"] = [
            {"id": 5, "modname": "subsection", "name": "Incorrect link", "instance": 5,
             "customdata": '{"sectionid":1}'}]
        with self.assertRaisesRegex(ValueError, "inconsistent delegated section"):
            planner.normalize_target(snapshot, 3)

    def test_cli_inspection_needs_no_credentials_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            output = Path(temp) / "report.json"
            args = ["inspect-template", "--template", str(path), "--source-root", str(sources),
                    "--artifact-root", str(artifacts), "--output", str(output)]
            with patch.dict(os.environ, {}, clear=True), patch("urllib.request.OpenerDirector.open") as network:
                with contextlib.redirect_stdout(io.StringIO()):
                    manager.main(args)
                network.assert_not_called()
                with self.assertRaisesRegex(manager.ApiError, "File exists"):
                    manager.main(args)
            self.assertTrue(json.loads(output.read_text())["readonly"])

    def test_exemplar_sources_are_explicit_and_checkpoint_drift_skips_only_exemplar(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, checkpoint = self.attach_exemplar(path, root)
            with self.assertRaisesRegex(ValueError, "exemplar-source-root"):
                planner.inspect_template(path, sources, artifacts)
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            exemplar = next(item for item in result["operations"] if item["kind"] == "exemplar-quiz-shell")
            self.assertEqual("propose-create", exemplar["action"])
            self.assertEqual(1, exemplar["available_question_count"])
            checkpoint.write_text('{"status":"changed"}')
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            exemplar = next(item for item in result["operations"] if item["kind"] == "exemplar-quiz-shell")
            self.assertEqual("skip", exemplar["action"])
            self.assertEqual(15, result["summary"]["propose-create"])
            self.assertEqual("dependency-unverified", exemplar["question_files"][0]["status"])

    def test_review_required_exemplar_is_not_planned_even_when_bytes_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, _ = self.attach_exemplar(path, root)
            data = yaml.safe_load(path.read_text())
            quiz = data["subjects"][0]["chapters"][0]["exemplar_quiz"]
            quiz.update(status="incomplete", mapping_status="review-required", issues=["Review required"])
            path.write_text(yaml.safe_dump(data))
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            self.assertEqual("skip", next(i for i in result["operations"] if i["kind"] == "exemplar-quiz-shell")["action"])

    def test_changed_ncert_source_invalidates_only_its_exemplar_mapping_dependency(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, _ = self.attach_exemplar(path, root)
            (sources / "physics.md").write_text("changed chapter source")
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            result = planner.build_plan(proposal, inspection, self.snapshot(), 3)
            self.assertEqual("skip", next(i for i in result["operations"] if i["kind"] == "exemplar-quiz-shell")["action"])
            self.assertEqual(15, result["summary"]["propose-create"])

    def test_existing_exemplar_quiz_is_not_a_primary_quiz_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            extra_sources, extra_outputs, _ = self.attach_exemplar(path, root)
            proposal, inspection = planner.inspect_template(path, sources, artifacts, extra_sources, extra_outputs)
            snapshot = self.snapshot()
            snapshot["contents"].extend([
                {"id": 4, "section": 2, "name": "Physics", "component": None, "modules": [
                    {"id": 5, "modname": "subsection", "name": "Reviewed Chapter",
                     "instance": 10, "customdata": '{"sectionid":"6"}'}]},
                {"id": 6, "section": 3, "name": "Reviewed Chapter", "component": "mod_subsection", "itemid": 10,
                 "modules": [{"id": 7, "modname": "quiz", "name": "NCERT Exemplar Mock"}]},
            ])
            result = planner.build_plan(proposal, inspection, snapshot, 3)
            primary = next(i for i in result["operations"] if i["kind"] == "quiz-shell")
            extra = next(i for i in result["operations"] if i["kind"] == "exemplar-quiz-shell")
            self.assertEqual([], primary["candidate_ids"])
            self.assertEqual([7], extra["candidate_ids"])
            self.assertEqual("review-existing", extra["action"])

    def test_cli_plan_only_allows_readonly_remote_https_comparison(self):
        with tempfile.TemporaryDirectory() as temp:
            path, sources, artifacts = self.fixture(Path(temp))
            args = ["plan-template", "--template", str(path), "--source-root", str(sources),
                    "--artifact-root", str(artifacts), "--course-id", "3"]
            snapshot = self.snapshot()
            responses = [io.BytesIO(json.dumps({"courses": [snapshot["course"]], "warnings": []}).encode()),
                         io.BytesIO(json.dumps(snapshot["contents"]).encode())]
            with patch.dict(os.environ, {"MOODLE_TOKEN": "test-token"}, clear=True):
                with patch("urllib.request.OpenerDirector.open", side_effect=responses) as network:
                    with contextlib.redirect_stdout(io.StringIO()) as stdout:
                        manager.main(["--url", "http://localhost", *args])
                    functions = [parse_qs(call.args[0].data.decode())["wsfunction"][0]
                                 for call in network.call_args_list]
                    self.assertEqual(["core_course_get_courses_by_field", "core_course_get_contents"], functions)
                    result = json.loads(stdout.getvalue())
                    self.assertFalse(result["apply_supported"])
                remote_responses = [
                    io.BytesIO(json.dumps({"courses": [snapshot["course"]], "warnings": []}).encode()),
                    io.BytesIO(json.dumps(snapshot["contents"]).encode()),
                ]
                with patch("urllib.request.OpenerDirector.open", side_effect=remote_responses) as network:
                    with contextlib.redirect_stdout(io.StringIO()) as stdout:
                        manager.main(["--url", "https://bosonance.com", *args])
                    self.assertEqual(2, network.call_count)
                    self.assertFalse(json.loads(stdout.getvalue())["apply_supported"])

    def test_cli_inspection_includes_structure_template_order_and_catalog_titles(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            proposal = yaml.safe_load(path.read_text(encoding="utf-8"))
            for subject in proposal["subjects"]:
                chapter = subject["chapters"][0]
                question = chapter["question_files"][0]
                old_path = artifacts / question["path"]
                new_name = subject["id"] + "_english_standard_mcq.xml"
                old_path.rename(artifacts / new_name)
                question["path"] = new_name
            path.write_text(yaml.safe_dump(proposal), encoding="utf-8")
            catalog = root / "mcq-types.yaml"
            catalog.write_text(
                "mcq_types:\n  - name: standard_mcq\n    display_name: Standard MCQ\n",
                encoding="utf-8",
            )
            args = [
                "inspect-template", "--template", str(path), "--source-root", str(sources),
                "--artifact-root", str(artifacts), "--structure-template",
                str(SITE_ROOT / "course-templates" / "legacy" / "moodle-course-structure.yaml"),
                "--mcq-types", str(catalog),
            ]
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                manager.main(args)
            result = json.loads(stdout.getvalue())
            desired = result["desired_structure"]
            self.assertEqual(["biology", "physics", "chemistry"], desired["section_order"])
            chapter = desired["sections"][0]["chapters"][0]
            self.assertEqual(
                ["html-tutorial", "pdf-tutorial", "standard-mcq"],
                [activity["id"] for activity in chapter["activities"]],
            )
            self.assertEqual("Standard MCQ", chapter["activities"][-1]["title"])

    def test_reconciliation_cli_rechecks_existing_course_and_refuses_changed_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            proposal = yaml.safe_load(path.read_text(encoding="utf-8"))
            for subject in proposal["subjects"]:
                question = subject["chapters"][0]["question_files"][0]
                new_name = subject["id"] + "_english_standard_mcq.xml"
                (artifacts / question["path"]).rename(artifacts / new_name)
                question["path"] = new_name
            path.write_text(yaml.safe_dump(proposal), encoding="utf-8")
            catalog = root / "mcq-types.yaml"
            catalog.write_text("mcq_types:\n  - name: standard_mcq\n    display_name: Standard MCQ\n")
            snapshot = {"course": {"id": 3, "idnumber": "", "categoryid": 2, "shortname": "legacy",
                                   "fullname": "Legacy", "format": "topics", "visible": 1, "lang": ""},
                        "sections": [], "modules": [], "subjects": [], "chaptersections": [],
                        "files": [], "quizzes": [],
                        "enrolmentcount": 2, "warnings": [], "snapshotsha256": "a" * 64}
            output = root / "report.json"
            args = ["--url", "http://localhost", "reconcile-course", "--course-id", "3",
                    "--expected-idnumber", "", "--template", str(path), "--source-root", str(sources),
                    "--artifact-root", str(artifacts), "--structure-template",
                    str(SITE_ROOT / "course-templates" / "legacy" / "moodle-course-structure.yaml"),
                    "--mcq-types", str(catalog), "--output", str(output)]
            with patch.object(manager, "MoodleClient") as client, contextlib.redirect_stdout(io.StringIO()):
                client.return_value.call.side_effect = [snapshot, copy.deepcopy(snapshot)]
                manager.main(args)
                report = json.loads(output.read_text())
                self.assertTrue(report["readonly"])
                self.assertEqual(2, report["enrolmentcount"])
                self.assertFalse(report["apply_supported"])
                self.assertEqual(2, client.return_value.call.call_count)
                changed = copy.deepcopy(snapshot)
                changed["enrolmentcount"] = 3
                client.return_value.call.side_effect = [snapshot, changed]
                args[-1] = str(root / "changed.json")
                with self.assertRaisesRegex(manager.ApiError, "changed during reconciliation"):
                    manager.main(args)
                self.assertFalse(Path(args[-1]).exists())

    def test_mapping_review_cli_rechecks_target_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reconciliation = load("test_reconciliation_cli", "moodle-course-reconciliation.py")
            snapshot = {"course": {"id": 3, "idnumber": "", "categoryid": 2, "shortname": "legacy",
                                   "fullname": "Legacy", "format": "topics", "visible": 1, "lang": ""},
                        "sections": [{"id": 10, "number": 1, "name": "Physics", "visible": 1,
                                      "component": "", "itemid": 0}],
                        "modules": [], "subjects": [], "chaptersections": [], "files": [], "quizzes": [],
                        "enrolmentcount": 2, "warnings": [], "snapshotsha256": "a" * 64}
            inspection = {"course": {"id": "test"}, "template_sha256": "b" * 64,
                          "desired_structure": {"sections": [{"id": "physics", "title": "Physics",
                                                                "chapters": []}], "assessment_sections": []},
                          "chapters": [], "issues": []}
            report_path, selection_path, output = root / "report.json", root / "selection.json", root / "map.json"
            report_path.write_text(json.dumps(reconciliation.build_report(inspection, snapshot, "http://localhost")))
            selection_path.write_text(json.dumps({"items": [
                {"kind": "section", "identity": "physics", "target_id": 10}]}))
            args = ["--url", "http://localhost", "review-reconciliation-map", "--course-id", "3",
                    "--expected-idnumber", "", "--report", str(report_path), "--selection", str(selection_path),
                    "--output", str(output)]
            with patch.object(manager, "MoodleClient") as client, contextlib.redirect_stdout(io.StringIO()):
                client.return_value.call.side_effect = [snapshot, copy.deepcopy(snapshot)]
                manager.main(args)
                self.assertEqual(2, client.return_value.call.call_count)
                original = output.read_text()
                self.assertFalse(json.loads(original)["apply_supported"])
                client.return_value.call.side_effect = [snapshot, copy.deepcopy(snapshot)]
                with self.assertRaises(manager.ApiError):
                    manager.main(args)
                self.assertEqual(original, output.read_text())
                changed = copy.deepcopy(snapshot)
                changed["enrolmentcount"] += 1
                client.return_value.call.side_effect = [snapshot, changed]
                args[-1] = str(root / "changed.json")
                with self.assertRaisesRegex(manager.ApiError, "changed during mapping review"):
                    manager.main(args)
                self.assertFalse(Path(args[-1]).exists())
                args[args.index("--expected-idnumber") + 1] = "wrong"
                client.return_value.call.side_effect = [snapshot]
                with self.assertRaisesRegex(manager.ApiError, "idnumber differs"):
                    manager.main(args)
                self.assertFalse(Path(args[-1]).exists())

    def test_module_adoption_cli_requires_review_and_explicit_apply_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reconciliation = load("test_reconciliation_adoption", "moodle-course-reconciliation.py")
            snapshot = {"course": {"id": 3, "idnumber": "", "categoryid": 2, "shortname": "legacy",
                                   "fullname": "Legacy", "format": "topics", "visible": 0, "lang": ""},
                        "sections": [{"id": 10, "number": 1, "name": "Physics", "visible": 0,
                                      "component": "", "itemid": 0},
                                     {"id": 11, "number": 2, "name": "Chapter", "visible": 0,
                                      "component": "mod_subsection", "itemid": 100}],
                        "modules": [{"id": 20, "module": "subsection", "instanceid": 100, "sectionid": 10,
                                     "contextid": 30, "idnumber": "external-id", "name": "Chapter",
                                     "visible": 0, "deletioninprogress": 0}],
                        "subjects": [], "chaptersections": [], "files": [], "quizzes": [],
                        "enrolmentcount": 0, "warnings": [],
                        "snapshotsha256": "a" * 64}
            chapterid = "bcm:chapter:" + "c" * 32
            inspection = {"course": {"id": "neet-ug:ncert:class11:english"}, "template_sha256": "b" * 64,
                          "desired_structure": {"sections": [{"id": "physics", "title": "Physics", "chapters": [
                              {"id": "chapter", "title": "Chapter", "idnumber": chapterid, "activities": []}]}],
                              "assessment_sections": []}, "chapters": [{"id": "chapter"}], "issues": []}
            report = reconciliation.build_report(inspection, snapshot, "http://localhost")
            review = reconciliation.review_mapping(report, snapshot, {"items": [
                {"kind": "section", "identity": "physics", "target_id": 10},
                {"kind": "chapter", "identity": chapterid, "target_id": 20}]}, "http://localhost")
            path, output = root / "mapping.json", root / "preview.json"
            path.write_text(json.dumps(review))
            args = ["--url", "http://localhost", "module-adoption", "--mapping-review", str(path),
                    "--identity", chapterid, "--output", str(output)]
            result = {"dryrun": True, "planhash": "d" * 64, "action": "adopt", "courseid": 3,
                      "identity": chapterid, "cmid": 20, "modname": "subsection", "parentidentity": "physics",
                      "nativeidnumber": "external-id", "sectionid": 10, "templatehash": "b" * 64}
            with patch.object(manager, "MoodleClient") as client, contextlib.redirect_stdout(io.StringIO()):
                client.return_value.call.side_effect = [snapshot, result]
                manager.main(args)
                self.assertEqual("external-id", json.loads(output.read_text())["result"]["nativeidnumber"])
                self.assertEqual("a" * 64, client.return_value.call.call_args.kwargs["snapshotsha256"])
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    manager.main(args + ["--apply"])

    def test_cli_shared_bank_plan_revalidates_global_bank_without_site_home_contents(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, sources, artifacts = self.fixture(root)
            bank = self.bank_inventory()
            bank["bank"]["courseid"] = 1
            bank_path = root / "bank.json"
            bank_path.write_text(json.dumps(bank))
            args = ["--url", "http://localhost", "plan-template", "--template", str(path),
                    "--source-root", str(sources), "--artifact-root", str(artifacts), "--course-id", "3",
                    "--shared-bank-inventory", str(bank_path)]
            snapshot = self.snapshot()
            discovery = {"schema_version": 1, "document_type": "moodle-shared-bank-discovery",
                         "readonly": True, "site_url": "http://localhost", "courseid": 1, "banks": [bank["bank"]]}
            responses = [io.BytesIO(json.dumps({"courses": [snapshot["course"]], "warnings": []}).encode()),
                         io.BytesIO(json.dumps(snapshot["contents"]).encode()),
                         io.BytesIO(json.dumps(discovery).encode())]
            with patch.dict(os.environ, {"MOODLE_TOKEN": "course-token", "MOODLE_QBANK_TOKEN": "bank-token"}, clear=True):
                with patch("urllib.request.OpenerDirector.open", side_effect=responses) as network:
                    with contextlib.redirect_stdout(io.StringIO()) as stdout:
                        manager.main(args)
                    fields = [parse_qs(call.args[0].data.decode()) for call in network.call_args_list]
                    self.assertEqual(["core_course_get_courses_by_field", "core_course_get_contents",
                                      "local_bosonanceqbank_get_bank"], [f["wsfunction"][0] for f in fields])
                    self.assertEqual(["bank-token"], fields[-1]["wstoken"])
                    self.assertFalse(json.loads(stdout.getvalue())["apply_supported"])
                discovery["banks"][0]["contextid"] += 1
                responses = [io.BytesIO(json.dumps({"courses": [snapshot["course"]], "warnings": []}).encode()),
                             io.BytesIO(json.dumps(snapshot["contents"]).encode()),
                             io.BytesIO(json.dumps(discovery).encode())]
                with patch("urllib.request.OpenerDirector.open", side_effect=responses), self.assertRaisesRegex(
                        manager.ApiError, "identity changed"):
                    manager.main(args)


if __name__ == "__main__":
    unittest.main()
