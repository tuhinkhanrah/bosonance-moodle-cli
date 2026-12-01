import importlib.util
import base64
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from urllib.parse import parse_qs
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "course-lifecycle-manager"
spec = importlib.util.spec_from_file_location("manage_moodle_courses", SCRIPTS / "manage-moodle-courses.py")
manage_moodle_courses = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manage_moodle_courses)
ApiError = manage_moodle_courses.ApiError
MoodleClient = manage_moodle_courses.MoodleClient


class CourseCatalogTests(unittest.TestCase):
    def test_completed_course_verification_checks_audited_slots_and_snapshot_stability(self):
        identity = "neet-ug:ncert:class11:english"
        course = {"id": 42, "idnumber": "bcm:course:" + "a" * 32, "categoryid": 2,
                  "shortname": "course", "fullname": "Course", "format": "topics", "visible": 0, "lang": ""}
        activities = [
            {"idnumber": "html", "module": "resource", "title": "HTML"},
            {"idnumber": "pdf", "module": "resource", "title": "PDF"},
            {"idnumber": "quiz", "module": "quiz", "title": "Quiz"},
        ]
        desired = {"document_type": "moodle-course-structure-plan", "readonly": True,
                   "course_identity": identity, "section_order": ["biology"],
                   "sections": [{"id": "biology", "title": "Biology",
                                 "chapters": [{"idnumber": "chapter", "title": "Chapter",
                                               "activities": activities}]}],
                   "assessment_sections": []}
        template = "b" * 64
        structure_plan = {"schema_version": 1, "document_type": "moodle-template-dry-run",
                          "readonly": True, "apply_supported": False, "template_sha256": template,
                          "desired_structure": desired, "target": {"course": {"id": 42}}}
        structure_plan["planhash"] = hashlib.sha256(json.dumps(
            structure_plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        chapter = "neet-ug:ncert:class11:biology:kebo101"
        operations = [{"kind": "tutorial-resource", "identity": role, "source_chapter_id": chapter, "role": role}
                      for role in ("html", "pdf")]
        operations.append({"kind": "pattern-quiz", "identity": "quiz", "source_chapter_id": chapter})
        plan = {"course_identity": identity, "template_sha256": template, "site_url": "http://localhost",
                "target": course, "chapters": [{"chapters": [{"chapter_id": chapter}]}], "operations": operations}
        modules = [{"id": cmid, "module": kind, "instanceid": cmid, "sectionid": 1,
                    "contextid": cmid, "idnumber": name, "name": name, "visible": 0, "deletioninprogress": 0}
                   for cmid, kind, name in [(10, "resource", "html"), (11, "resource", "pdf"), (12, "quiz", "quiz")]]
        files = [{"id": cmid, "cmid": cmid, "filearea": "content", "itemid": 0, "filepath": "/",
                  "filename": role, "filesize": 1, "contenthash": "c" * 40, "sha256": "d" * 64}
                 for cmid, role in [(10, "html"), (11, "pdf")]]
        slot = {"id": 100, "slot": 1, "page": 1, "maxmark": 4.0, "referencekind": "pinned",
                "entryid": 200, "version": 1, "questionid": 300, "questionstatus": "ready", "sourcecontextid": 50}
        quiz = {"cmid": 12, "id": 12, "grade": 4.0, "sumgrades": 4.0, "behaviour": "deferredfeedback",
                "attemptcount": 0, "slots": [slot]}
        snapshot = {"course": course, "enrolmentcount": 0, "subjects": [], "chaptersections": [],
                    "sections": [], "modules": modules,
                    "files": files, "quizzes": [quiz], "warnings": [], "snapshotsha256": "e" * 64}
        expected = [{"questionid": 300, "qtype": "multichoice", "maxmark": 4.0}]
        qresult = {"dryrun": True, "planhash": "f" * 64, "quizcmid": 12, "action": "keep",
                   "questioncount": 1, "totalmarks": 4.0, "questions": [
                       {**expected[0], "entryid": 200, "version": 1, "slot": 1, "slotid": 100}]}

        class FakeClient:
            def __init__(self, observed):
                self.observed = observed
            def call(self, name, **parameters):
                if name == "inspect_managed":
                    return copy.deepcopy(self.observed)
                if name == "course_structure":
                    return {"dryrun": True, "planhash": "f" * 64, "courseid": 42,
                            "action": "keep", "operations": [], "blockers": []}
                if name == "primary_tutorial_resource":
                    role = parameters["role"]
                    return {"dryrun": True, "planhash": "f" * 64, "courseid": 42, "chaptercmid": 5,
                            "resourcecmid": 10 if role == "html" else 11, "action": "keep",
                            "role": role, "sha256": "d" * 64}
                if name == "primary_bank_quiz":
                    return copy.deepcopy(qresult)
                if name == "assessment_quiz":
                    result = copy.deepcopy(qresult)
                    result["quizcmid"] = 13
                    result["questions"][0].update(questionid=301, entryid=201, slotid=101)
                    return result
                raise AssertionError(name)

        def tutorial_source(_plan, _root, _chapter, role, _base, _course, _shared, _native):
            return {"parameters": {"courseid": 42, "chaptercmid": 5, "role": role, "sha256": "d" * 64},
                    "expected_action": "keep", "expected_resourcecmid": 10 if role == "html" else 11}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            structure_path, content_path = root / "structure.json", root / "content.json"
            structure_path.write_text(json.dumps(structure_plan), encoding="utf-8")
            content_path.write_text(json.dumps(plan), encoding="utf-8")
            with patch.object(manage_moodle_courses, "pattern_quiz_manifests",
                              return_value={"standard_mcq": [[{"chapter_id": chapter, "import_results": ["audit"]}]]}), \
                    patch.object(manage_moodle_courses, "primary_tutorial_source", side_effect=tutorial_source), \
                    patch.object(manage_moodle_courses, "primary_quiz_source",
                                 return_value={"parameters": {"quizidnumber": "quiz"},
                                               "expected_questions": expected}):
                args = ("http://localhost", 42, structure_path, content_path, root / "mapping.json",
                        None, None, None, root, None, 50, 60, 30)
                report = manage_moodle_courses.verify_course_content(FakeClient(snapshot), *args)
                self.assertEqual((2, 1, 0), (report["resources"], report["pattern_quizzes"],
                                             report["assessment_quizzes"]))
                mapped = copy.deepcopy(snapshot)
                for module in mapped["modules"]:
                    module["managedidentity"] = module["idnumber"]
                    module["idnumber"] = "external-" + str(module["id"])
                mapped_report = manage_moodle_courses.verify_course_content(FakeClient(mapped), *args)
                self.assertEqual(2, mapped_report["resources"])
                bad = copy.deepcopy(snapshot)
                bad["quizzes"][0]["slots"][0]["questionid"] = 301
                with self.assertRaisesRegex(ApiError, "slots differ"):
                    manage_moodle_courses.verify_course_content(FakeClient(bad), *args)
                bad = copy.deepcopy(snapshot)
                bad["files"][0]["sha256"] = "0" * 64
                with self.assertRaisesRegex(ApiError, "tutorial resource"):
                    manage_moodle_courses.verify_course_content(FakeClient(bad), *args)
                with self.assertRaisesRegex(ApiError, "Class 11"):
                    manage_moodle_courses.verify_course_content(
                        FakeClient(snapshot), *args[:6], root / "inventory.json", root / "assessment.json", *args[8:])
                identity12 = "neet-ug:ncert:class12:english"
                desired["course_identity"] = identity12
                desired["section_order"] += ["full-length-mock-tests", "previous-year-papers"]
                desired["assessment_sections"] = [
                    {"id": "full-length-mock-tests", "title": "Mock", "activities": [
                        {"module": "quiz", "idnumber": "assessment", "title": "Mock 1"}]},
                    {"id": "previous-year-papers", "title": "Previous", "activities": []}]
                structure_plan.pop("planhash")
                structure_plan["planhash"] = hashlib.sha256(json.dumps(
                    structure_plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                structure_path.write_text(json.dumps(structure_plan), encoding="utf-8")
                plan["course_identity"] = identity12
                content_path.write_text(json.dumps(plan), encoding="utf-8")
                assessment_snapshot = copy.deepcopy(snapshot)
                assessment_snapshot["subjects"] = [{"key": "assessment:full-length-mock-tests", "sectionid": 20},
                                                    {"key": "assessment:previous-year-papers", "sectionid": 21}]
                assessment_snapshot["modules"].append(
                    {"id": 13, "module": "quiz", "instanceid": 13, "sectionid": 20, "contextid": 13,
                     "idnumber": "assessment", "name": "Mock 1", "visible": 0, "deletioninprogress": 0})
                assessment_slot = {**slot, "id": 101, "entryid": 201, "questionid": 301}
                assessment_snapshot["quizzes"].append({**quiz, "cmid": 13, "id": 13, "slots": [assessment_slot]})
                assessment_mapping = root / "assessments.json"
                assessment_mapping.write_text(json.dumps(
                    {"items": [{"identity": "assessment", "import_result": "audit"}]}), encoding="utf-8")
                native = [{"id": 20, "modules": [{"id": 13}]}, {"id": 21, "modules": []}]
                assessment_source = {"parameters": {"quizidnumber": "assessment", "quizname": "Mock 1"},
                                     "expected_questions": [{"questionid": 301, "qtype": "multichoice",
                                                             "maxmark": 4.0}]}
                args12 = (*args[:6], root / "inventory.json", assessment_mapping, *args[8:])
                with patch.object(manage_moodle_courses, "assessment_quiz_source", return_value=assessment_source):
                    report = manage_moodle_courses.verify_course_content(
                        FakeClient(assessment_snapshot), *args12, native_contents=lambda: native)
                    self.assertEqual(1, report["assessment_quizzes"])
                    native[0]["modules"] = []
                    with self.assertRaisesRegex(ApiError, "Assessment quiz order"):
                        manage_moodle_courses.verify_course_content(
                            FakeClient(assessment_snapshot), *args12, native_contents=lambda: native)

    def test_course_structure_plan_is_bound_to_course_and_reviewed_hash(self):
        desired = {
            "document_type": "moodle-course-structure-plan", "readonly": True,
            "course_identity": "neet-ug:ncert:class12:english",
            "section_order": ["biology", "full-length-mock-tests"],
            "sections": [{
                "id": "biology", "title": "Biology",
                "chapters": [{
                    "idnumber": "bcm:chapter:" + "a" * 32, "title": "Cell",
                    "activities": [{"idnumber": "bcm:tutorial:" + "b" * 32,
                                    "module": "resource", "title": "Cell (HTML)"}],
                }],
            }],
            "assessment_sections": [{"id": "full-length-mock-tests",
                                     "title": "Full Length Mock Tests"}],
        }
        plan = {
            "schema_version": 1, "document_type": "moodle-template-dry-run", "readonly": True,
            "apply_supported": False, "template_sha256": "c" * 64, "desired_structure": desired,
            "target": {"course": {"id": 42, "idnumber": "bcm:course:" + "d" * 32}},
        }
        plan["planhash"] = hashlib.sha256(json.dumps(
            plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            source = manage_moodle_courses.load_course_structure_plan(path, 42)
            self.assertEqual("c" * 64, source["templatehash"])
            self.assertEqual(plan["planhash"], source["templateplanhash"])
            payload = json.loads(source["desiredjson"])
            self.assertEqual(["biology"], [section["id"] for section in payload["sections"]])
            self.assertEqual("Full Length Mock Tests", payload["assessment_sections"][0]["title"])
            with self.assertRaisesRegex(ApiError, "exact target course"):
                manage_moodle_courses.load_course_structure_plan(path, 43)
            plan["desired_structure"]["sections"][0]["title"] = "Changed"
            path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "plan changed"):
                manage_moodle_courses.load_course_structure_plan(path, 42)

    def test_chapter_group_structure_round_trips_to_plugin_payload(self):
        desired = {
            "document_type": "moodle-course-structure-plan", "readonly": True,
            "course_identity": "bosonance-course-neet-ug-ncert-class11-biology-english-online",
            "role": "subject", "layout": "chapter-groups",
            "section_order": ["neet-ug:ncert:class11:biology:kebo101"],
            "sections": [{
                "id": "neet-ug:ncert:class11:biology:kebo101", "title": "The Living World",
                "idnumber": "bcm:chapter:" + "a" * 32,
                "groups": [{
                    "id": "notes", "title": "Chapter Notes/Tutorials",
                    "idnumber": "bcm:group:" + "b" * 32,
                    "activities": [{"idnumber": "bcm:tutorial:" + "c" * 32,
                                    "module": "resource", "title": "HTML"}],
                }, {
                    "id": "practice", "title": "Chapter Practice/Mock Tests",
                    "idnumber": "bcm:group:" + "d" * 32, "activities": [],
                }, {
                    "id": "exemplar", "title": "NCERT Exemplar Test",
                    "idnumber": "bcm:group:" + "e" * 32,
                    "activities": [{"idnumber": "bcm:exemplar-quiz:" + "f" * 32,
                                    "module": "quiz", "title": "NCERT Exemplar Mock"}],
                }],
            }],
            "assessment_sections": [],
        }
        plan = {
            "schema_version": 1, "document_type": "moodle-template-dry-run", "readonly": True,
            "apply_supported": False, "template_sha256": "c" * 64, "desired_structure": desired,
            "target": {"course": {"id": 42, "idnumber": "bosonance-course-neet-ug-ncert-class11-biology-english-online"}},
        }
        plan["planhash"] = hashlib.sha256(json.dumps(
            plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            source = manage_moodle_courses.load_course_structure_plan(path, 42)
        payload = json.loads(source["desiredjson"])
        self.assertEqual("chapter-groups", payload["layout"])
        self.assertEqual(desired["course_identity"], payload["course_identity"])
        self.assertEqual(["notes", "practice", "exemplar"],
                         [group["id"] for group in payload["sections"][0]["groups"]])
        self.assertEqual("bcm:exemplar-quiz:" + "f" * 32,
                         payload["sections"][0]["groups"][2]["activities"][0]["idnumber"])

    def test_course_structure_response_requires_reviewed_hash_for_apply(self):
        preview = {
            "dryrun": True, "planhash": "e" * 64, "courseid": 42,
            "action": "apply", "operations": ["create-section"], "blockers": [],
        }
        self.assertIs(preview, manage_moodle_courses.validate_course_structure_result(
            preview, True, 42))
        applied = {**preview, "dryrun": False, "action": "applied"}
        self.assertIs(applied, manage_moodle_courses.validate_course_structure_result(
            applied, False, 42, "e" * 64))
        with self.assertRaisesRegex(ApiError, "inconsistent"):
            manage_moodle_courses.validate_course_structure_result(applied, False, 42, "f" * 64)

    def managed_delete_result(self, dryrun=True):
        return {
            "dryrun": dryrun, "planhash": "e" * 64, "courseid": 42,
            "courseidnumber": "bcm:course:example", "targettype": "module", "targetid": 52,
            "targetname": "Chapter PDF", "targetidnumber": "bcm:tutorial:pdf",
            "targetmodule": "resource", "modulecount": 1, "sectioncount": 3,
            "enrolmentcount": 0, "attemptcount": 0,
            "requiresacknowledgement": False, "action": "delete",
        }

    def managed_delete_parameters(self):
        return {
            "courseid": 42, "courseidnumber": "bcm:course:example", "targettype": "module",
            "targetid": 52, "targetname": "Chapter PDF", "targetidnumber": "bcm:tutorial:pdf",
            "targetmodule": "resource", "allowpopulated": False,
        }

    def test_managed_delete_result_binds_exact_target_and_review_hash(self):
        parameters = self.managed_delete_parameters()
        preview = self.managed_delete_result()
        self.assertIs(preview, manage_moodle_courses.validate_managed_delete_result(
            preview, True, parameters))
        applied = self.managed_delete_result(dryrun=False)
        self.assertIs(applied, manage_moodle_courses.validate_managed_delete_result(
            applied, False, parameters, "e" * 64))
        with self.assertRaisesRegex(ApiError, "reviewed plan hash"):
            manage_moodle_courses.validate_managed_delete_result(
                applied, False, parameters, "f" * 64)
        wrong_target = {**preview, "targetid": 53}
        with self.assertRaisesRegex(ApiError, "invalid managed deletion"):
            manage_moodle_courses.validate_managed_delete_result(wrong_target, True, parameters)

    def test_delete_managed_cli_previews_and_applies_only_after_fresh_hash_match(self):
        preview = self.managed_delete_result()
        applied = self.managed_delete_result(dryrun=False)
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            output = Path(temp) / "delete.json"
            client.return_value.call.side_effect = [preview, applied]
            manage_moodle_courses.main([
                "--url", "http://localhost", "delete-managed",
                "--course-id", "42", "--course-idnumber", "bcm:course:example",
                "--target-type", "module", "--target-id", "52", "--target-name", "Chapter PDF",
                "--target-idnumber", "bcm:tutorial:pdf", "--target-module", "resource",
                "--apply", "--expected-plan", "e" * 64, "--confirm-delete",
                "--backup-confirmed", "--exclusive", "--output", str(output),
            ])
            self.assertEqual(2, client.return_value.call.call_count)
            self.assertEqual("managed_delete", client.return_value.call.call_args_list[0].args[0])
            self.assertEqual({**self.managed_delete_parameters(), "dryrun": True, "expectedhash": ""},
                             client.return_value.call.call_args_list[0].kwargs)
            self.assertEqual("e" * 64, client.return_value.call.call_args_list[1].kwargs["expectedhash"])
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertFalse(report["readonly"])
            self.assertEqual(preview, report["preview"])
            self.assertEqual(applied, report["result"])
            self.assertEqual(0o600, output.stat().st_mode & 0o777)

    def test_delete_managed_cli_refuses_apply_when_fresh_preview_hash_changed(self):
        preview = {**self.managed_delete_result(), "planhash": "a" * 64}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            output = Path(temp) / "delete.json"
            client.return_value.call.return_value = preview
            with self.assertRaisesRegex(ApiError, "no deletion was attempted"):
                manage_moodle_courses.main([
                    "--url", "http://localhost", "delete-managed",
                    "--course-id", "42", "--course-idnumber", "bcm:course:example",
                    "--target-type", "module", "--target-id", "52", "--target-name", "Chapter PDF",
                    "--target-idnumber", "bcm:tutorial:pdf", "--target-module", "resource",
                    "--apply", "--expected-plan", "e" * 64, "--confirm-delete",
                    "--backup-confirmed", "--exclusive", "--output", str(output),
                ])
            client.return_value.call.assert_called_once()
            self.assertFalse(output.exists())

    def test_delete_managed_cli_requires_populated_acknowledgement_before_apply(self):
        preview = {**self.managed_delete_result(), "requiresacknowledgement": True}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            output = Path(temp) / "delete.json"
            client.return_value.call.return_value = preview
            with self.assertRaisesRegex(ApiError, "preview and apply with --allow-populated"):
                manage_moodle_courses.main([
                    "--url", "http://localhost", "delete-managed",
                    "--course-id", "42", "--course-idnumber", "bcm:course:example",
                    "--target-type", "module", "--target-id", "52", "--target-name", "Chapter PDF",
                    "--target-idnumber", "bcm:tutorial:pdf", "--target-module", "resource",
                    "--apply", "--expected-plan", "e" * 64, "--confirm-delete",
                    "--backup-confirmed", "--exclusive", "--output", str(output),
                ])
            client.return_value.call.assert_called_once()
            self.assertFalse(output.exists())

    def test_course_structure_cli_previews_and_writes_private_report(self):
        source = {
            "templatehash": "a" * 64, "templateplanhash": "b" * 64,
            "courseidentity": "neet-ug:ncert:class12:english",
            "desiredjson": '{"course_identity":"neet-ug:ncert:class12:english","sections":[],"assessment_sections":[]}',
        }
        response = {
            "dryrun": True, "planhash": "e" * 64, "courseid": 42,
            "action": "apply", "operations": ["create-section:biology"], "blockers": [],
        }
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_structure_plan", return_value=source), \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            output = Path(temp) / "preview.json"
            client.return_value.call.return_value = response
            manage_moodle_courses.main([
                "--url", "http://localhost", "course-structure", "--plan", str(Path(temp) / "plan.json"),
                "--course-id", "42", "--output", str(output),
            ])
            client.return_value.call.assert_called_once_with(
                "course_structure", courseid=42, templatehash="a" * 64,
                desiredjson='{"course_identity":"neet-ug:ncert:class12:english","sections":[],"assessment_sections":[]}',
                dryrun=True, expectedhash="")
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertTrue(report["readonly"])
            self.assertEqual(source["courseidentity"], report["course_identity"])
            self.assertEqual(response, report["result"])
            self.assertEqual(0o600, output.stat().st_mode & 0o777)

    def primary_structure_fixtures(self, root):
        course_identity = "neet-ug:ncert:class11:english"
        chapter_id = "neet-ug:ncert:class11:physics:keph101"
        module_identity = chapter_id + ":english"
        content = b"<quiz><question type=\"multichoice\"><name><text>Q</text></name></question></quiz>"
        artifact_root = root / "artifacts"
        artifact_root.mkdir()
        (artifact_root / "question.xml").write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        proposal = {
            "course": {"id": course_identity, "idnumber": "bcm:course:" + "a" * 32,
                       "fullname": "NEET Class 11 (English)",
                       "languages": ["english"]},
            "subjects": [{
                "id": "physics", "title": "Physics", "chapters": [{
                    "id": chapter_id, "title": "Units and Measurements", "placeholder": False,
                    "idnumber": "bcm:chapter:" + hashlib.sha256(
                        module_identity.encode()).hexdigest()[:32],
                    "quiz_idnumber": "bcm:quiz:" + hashlib.sha256(
                        module_identity.encode()).hexdigest()[:32],
                }],
            }],
        }
        chapter = proposal["subjects"][0]["chapters"][0]
        plan = {
            "schema_version": 1, "document_type": "moodle-template-dry-run", "readonly": True,
            "apply_supported": False, "template_sha256": "b" * 64,
            "target": {"course": {"id": 5, "idnumber": proposal["course"]["idnumber"],
                "fullname": proposal["course"]["fullname"], "shortname": "NEET-C11-EN-LOCAL",
                "visible": 0, "format": "topics"}},
            "operations": [
                {"key": course_identity + ":physics", "kind": "subject-section", "name": "Physics",
                 "action": "propose-create", "candidate_ids": []},
                {"key": chapter["idnumber"], "kind": "chapter-subsection", "name": chapter["title"],
                 "parent": course_identity + ":physics", "action": "propose-create", "candidate_ids": []},
                {"key": chapter["quiz_idnumber"], "kind": "quiz-shell",
                 "name": chapter["title"] + " - Chapter Quiz", "parent": chapter["idnumber"],
                 "action": "propose-create", "candidate_ids": [],
                 "question_files": [{"path": "question.xml", "expected_sha256": digest,
                                     "question_count": 1, "status": "verified"}],
                 "available_question_count": 1},
            ],
        }
        plan["planhash"] = hashlib.sha256(json.dumps(
            plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        template_path = root / "template.yaml"
        template_path.write_text("reviewed", encoding="utf-8")
        return proposal, plan, plan_path, template_path, artifact_root, chapter_id

    def test_primary_chapter_source_requires_intact_eligible_native_plan(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal:
            proposal, plan, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            load_proposal.return_value = (proposal, "b" * 64)
            source = manage_moodle_courses.primary_chapter_source(
                plan_path, template_path, root, chapter_id, 5)
            self.assertEqual(chapter_id, source["parameters"]["chapterid"])
            self.assertEqual(plan["planhash"], source["planhash"])
            self.assertEqual("bcm:quiz:" + hashlib.sha256(
                (chapter_id + ":english").encode()).hexdigest()[:32], source["parameters"]["quizidnumber"])

            plan["operations"][1]["action"] = "review-existing"
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "not eligible"):
                manage_moodle_courses.primary_chapter_source(plan_path, template_path, root, chapter_id, 5)

    def test_primary_chapter_source_binds_preceding_chapters_from_template(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal:
            proposal, _, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            previous = "bcm:chapter:" + "f" * 32
            proposal["subjects"][0]["chapters"].insert(0, {"id": "previous", "idnumber": previous})
            load_proposal.return_value = (proposal, "b" * 64)
            source = manage_moodle_courses.primary_chapter_source(
                plan_path, template_path, root, chapter_id, 5)
            self.assertEqual([previous], source["parameters"]["previouschapters"])

    def test_primary_chapter_source_requires_explicit_legacy_idnumber(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal:
            proposal, plan, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            load_proposal.return_value = (proposal, "b" * 64)
            plan["target"]["course"]["idnumber"] = ""
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            for native in (None, "wrong"):
                with self.assertRaisesRegex(ApiError, "do not match"):
                    manage_moodle_courses.primary_chapter_source(plan_path, template_path, root, chapter_id, 5, native)
            source = manage_moodle_courses.primary_chapter_source(plan_path, template_path, root, chapter_id, 5, "")
            self.assertEqual(chapter_id, source["parameters"]["chapterid"])

    def test_primary_chapter_cli_forwards_legacy_id_for_plan_validation(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            proposal, plan, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            load_proposal.return_value = (proposal, "b" * 64)
            plan["target"]["course"]["idnumber"] = ""
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            chapter = proposal["subjects"][0]["chapters"][0]
            client.return_value.call.return_value = {
                "dryrun": True, "planhash": "c" * 64, "courseid": 5, "subjectsectionid": 0,
                "chaptercmid": 0, "quizcmid": 0, "chapterid": chapter_id,
                "chapteridnumber": chapter["idnumber"], "quizidnumber": chapter["quiz_idnumber"],
                "action": "create", "currenttitle": "", "currentquizname": "",
            }
            manage_moodle_courses.main([
                "--url", "http://localhost", "primary-chapter-structure", "--plan", str(plan_path),
                "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                "--course-id", "5", "--native-idnumber", "", "--output", str(Path(temp) / "preview.json"),
            ])
            self.assertEqual("primary_chapter", client.return_value.call.call_args.args[0])

    def test_primary_chapter_batch_reviews_order_and_journals_partial_failure(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            proposal, plan, plan_path, template_path, root, first_id = self.primary_structure_fixtures(Path(temp))
            first = proposal["subjects"][0]["chapters"][0]
            second = copy.deepcopy(first)
            second["id"] = first_id.replace("keph101", "keph102")
            second["title"] = "Motion in a Straight Line"
            module_hash = hashlib.sha256((second["id"] + ":english").encode()).hexdigest()[:32]
            second["idnumber"], second["quiz_idnumber"] = "bcm:chapter:" + module_hash, "bcm:quiz:" + module_hash
            proposal["subjects"][0]["chapters"].append(second)
            chapter_op = copy.deepcopy(plan["operations"][1])
            chapter_op.update(key=second["idnumber"], name=second["title"])
            quiz_op = copy.deepcopy(plan["operations"][2])
            quiz_op.update(key=second["quiz_idnumber"], name=second["title"] + " - Chapter Quiz",
                           parent=second["idnumber"])
            plan["operations"].extend([chapter_op, quiz_op])
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            load_proposal.return_value = (proposal, "b" * 64)
            common = ["--url", "http://localhost", "primary-chapter-batch", "--plan", str(plan_path),
                      "--template", str(template_path), "--artifact-root", str(root),
                      "--chapter-ids", first_id, second["id"], "--course-id", "5"]
            review_path = Path(temp) / "review.json"
            manage_moodle_courses.main(common + ["--output", str(review_path)])
            review = json.loads(review_path.read_text(encoding="utf-8"))
            self.assertEqual([first["idnumber"]], review["operations"][1]["parameters"]["previouschapters"])
            client.return_value.call.assert_not_called()

            unexpected = True
            def response(function, **kwargs):
                is_second = kwargs["chapterid"] == second["id"]
                dryrun = kwargs["dryrun"]
                existing = is_second and unexpected and dryrun
                return {"dryrun": dryrun, "planhash": "c" * 64, "courseid": 5,
                        "subjectsectionid": 7 if is_second or not dryrun else 0,
                        "chaptercmid": 44 if existing else (10 if is_second else 8) if not dryrun else 0,
                        "quizcmid": (11 if is_second else 9) if not dryrun else 0, "chapterid": kwargs["chapterid"],
                        "chapteridnumber": kwargs["chapteridnumber"], "quizidnumber": kwargs["quizidnumber"],
                        "action": "create", "currenttitle": kwargs["title"] if existing or not dryrun else "",
                        "currentquizname": kwargs["title"] + " - Chapter Quiz" if not dryrun else ""}

            client.return_value.call.side_effect = response
            journal_path = Path(temp) / "journal.jsonl"
            with self.assertRaisesRegex(ApiError, "differs from the reviewed native candidates"):
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(journal_path)])
            events = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(["start", "pending", "completed", "pending"], [event["event"] for event in events])
            self.assertEqual(3, client.return_value.call.call_count)
            unexpected = False
            success_path = Path(temp) / "success.jsonl"
            manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                "--output", str(success_path)])
            events = [json.loads(line) for line in success_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(["start", "pending", "completed", "pending", "completed", "complete"],
                             [event["event"] for event in events])
            review["operations"][1]["parameters"]["title"] = "Unreviewed Change"
            review_path.write_text(json.dumps(review), encoding="utf-8")
            calls_before = client.return_value.call.call_count
            with self.assertRaisesRegex(ApiError, "differ from the exact reviewed scope"):
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(Path(temp) / "tampered.jsonl")])
            self.assertEqual(calls_before, client.return_value.call.call_count)
            self.assertFalse((Path(temp) / "tampered.jsonl").exists())
            review["operations"][1]["parameters"]["title"] = second["title"]
            review["schema_version"] = True
            review_path.write_text(json.dumps(review), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "differ from the exact reviewed scope"):
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(Path(temp) / "wrong-type.jsonl")])
            self.assertEqual(calls_before, client.return_value.call.call_count)
            with self.assertRaisesRegex(ApiError, "template order"):
                manage_moodle_courses.primary_chapter_batch_scope(
                    plan_path, template_path, root, [second["id"], first_id], 5, "http://localhost")

    def test_batch_review_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "review.json"
            path.write_text('{"batchhash":"a","batchhash":"a"}', encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "duplicate JSON keys"):
                manage_moodle_courses.verify_batch_review(path, {"batchhash": "a"}, "a")

    def test_primary_chapter_source_accepts_reviewed_bilingual_class12_plan(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal:
            proposal, plan, plan_path, template_path, root, _ = self.primary_structure_fixtures(Path(temp))
            course_id = "wbjee:syllabus:class12:english+bengali"
            chapter_id = "wbjee:syllabus:class12:mathematics:some-special-series"
            module_hash = hashlib.sha256((chapter_id + ":english+bengali").encode()).hexdigest()[:32]
            proposal["course"].update(id=course_id, idnumber="bcm:course:" + hashlib.sha256(
                course_id.encode()).hexdigest()[:32], fullname="WBJEE - Class 12 (English + Bengali)",
                languages=["english", "bengali"])
            subject = proposal["subjects"][0]
            subject.update(id="mathematics", title="Mathematics")
            chapter = subject["chapters"][0]
            chapter.update(id=chapter_id, title="Some Special Series",
                           idnumber="bcm:chapter:" + module_hash, quiz_idnumber="bcm:quiz:" + module_hash)
            plan["target"]["course"].update(idnumber=proposal["course"]["idnumber"],
                                             fullname=proposal["course"]["fullname"])
            plan["operations"][0].update(key=course_id + ":mathematics", name="Mathematics")
            plan["operations"][1].update(key=chapter["idnumber"], name=chapter["title"],
                                         parent=course_id + ":mathematics")
            plan["operations"][2].update(key=chapter["quiz_idnumber"], name=chapter["title"] + " - Chapter Quiz",
                                         parent=chapter["idnumber"])
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            load_proposal.return_value = (proposal, "b" * 64)
            source = manage_moodle_courses.primary_chapter_source(
                plan_path, template_path, root, chapter_id, 5)
            self.assertEqual(chapter["idnumber"], source["parameters"]["chapteridnumber"])
            chapter["placeholder"] = True
            with self.assertRaisesRegex(ApiError, "Placeholder"):
                manage_moodle_courses.primary_chapter_source(plan_path, template_path, root, chapter_id, 5)

    def test_primary_chapter_cli_previews_remote_https_and_writes_private_report(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            proposal, _, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            load_proposal.return_value = (proposal, "b" * 64)
            out = Path(temp) / "preview.json"
            client.return_value.call.return_value = {
                "dryrun": True, "planhash": "c" * 64, "courseid": 5,
                "subjectsectionid": 0, "chaptercmid": 0, "quizcmid": 0, "chapterid": chapter_id,
                "chapteridnumber": proposal["subjects"][0]["chapters"][0]["idnumber"],
                "quizidnumber": proposal["subjects"][0]["chapters"][0]["quiz_idnumber"], "action": "create",
                "currenttitle": "", "currentquizname": "",
            }
            manage_moodle_courses.main([
                "--url", "http://localhost", "primary-chapter-structure", "--plan", str(plan_path),
                "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                "--course-id", "5", "--output", str(out),
            ])
            client.return_value.call.assert_called_once_with(
                "primary_chapter", courseid=5, templatehash="b" * 64, chapterid=chapter_id,
                title="Units and Measurements",
                chapteridnumber=proposal["subjects"][0]["chapters"][0]["idnumber"],
                quizidnumber=proposal["subjects"][0]["chapters"][0]["quiz_idnumber"],
                previouschapters=[],
                dryrun=True, expectedhash="", allowupdate=False)
            self.assertEqual(0o600, out.stat().st_mode & 0o777)
            client.return_value.call.reset_mock()
            with self.assertRaisesRegex(ApiError, "Primary chapter structure failed"):
                manage_moodle_courses.main([
                    "--url", "http://localhost", "primary-chapter-structure", "--plan", str(plan_path),
                    "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                    "--course-id", "5", "--output", str(out), "--apply", "--expected-plan", "c" * 64,
                    "--backup-confirmed", "--exclusive", "--approve-update",
                ])
            client.return_value.call.assert_not_called()
            with self.assertRaises(SystemExit):
                manage_moodle_courses.main([
                    "--url", "http://localhost", "primary-chapter-structure", "--plan", str(plan_path),
                    "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                    "--course-id", "5", "--output", str(Path(temp) / "invalid.json"), "--approve-update",
                ])
            client.return_value.call.assert_not_called()
            remote_output = Path(temp) / "remote.json"
            manage_moodle_courses.main([
                "--url", "https://example.com", "primary-chapter-structure", "--plan", str(plan_path),
                "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                "--course-id", "5", "--output", str(remote_output),
            ])
            self.assertTrue(remote_output.exists())

    def test_primary_chapter_update_response_is_case_only_and_has_owned_ids(self):
        parameters = {"courseid": 5, "chapterid": "chapter", "chapteridnumber": "chapter-id",
                      "quizidnumber": "quiz-id", "title": "Units and Measurements"}
        result = {"dryrun": True, "planhash": "c" * 64, "courseid": 5, "subjectsectionid": 58,
                  "chaptercmid": 100, "quizcmid": 101, "chapterid": "chapter", "chapteridnumber": "chapter-id",
                  "quizidnumber": "quiz-id", "currenttitle": "UNITS AND MEASUREMENTS",
                  "currentquizname": "UNITS AND MEASUREMENTS - Chapter quiz", "action": "update"}
        self.assertEqual(result, manage_moodle_courses.validate_primary_chapter(result, True, parameters, ""))
        for change in ({"currenttitle": "Different"}, {"quizcmid": 0}):
            with self.subTest(change=change), self.assertRaises(ApiError):
                manage_moodle_courses.validate_primary_chapter({**result, **change}, True, parameters, "")
        quiz_only = {**result, "currenttitle": parameters["title"],
                     "currentquizname": parameters["title"] + " - Chapter quiz"}
        self.assertEqual(quiz_only, manage_moodle_courses.validate_primary_chapter(quiz_only, True, parameters, ""))
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_primary_chapter({**quiz_only, "action": "keep"}, True, parameters, "")

    def test_primary_chapter_update_apply_forwards_explicit_approval(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal") as load_proposal, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            proposal, _, plan_path, template_path, root, chapter_id = self.primary_structure_fixtures(Path(temp))
            load_proposal.return_value = (proposal, "b" * 64)
            chapter = proposal["subjects"][0]["chapters"][0]
            client.return_value.call.return_value = {
                "dryrun": False, "planhash": "c" * 64, "courseid": 5, "subjectsectionid": 58,
                "chaptercmid": 100, "quizcmid": 101, "chapterid": chapter_id,
                "chapteridnumber": chapter["idnumber"], "quizidnumber": chapter["quiz_idnumber"],
                "currenttitle": chapter["title"], "currentquizname": chapter["title"] + " - Chapter Quiz",
                "action": "update",
            }
            manage_moodle_courses.main([
                "--url", "http://localhost", "primary-chapter-structure", "--plan", str(plan_path),
                "--template", str(template_path), "--artifact-root", str(root), "--chapter-id", chapter_id,
                "--course-id", "5", "--output", str(Path(temp) / "apply.json"), "--apply",
                "--expected-plan", "c" * 64, "--backup-confirmed", "--exclusive", "--approve-update",
            ])
            self.assertTrue(client.return_value.call.call_args.kwargs["allowupdate"])

    def test_course_shell_cli_preview_binds_exact_template_and_private_result(self):
        proposal = self.shell_proposal()
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal", return_value=(proposal, "b" * 64)), \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            out = Path(temp) / "preview.json"
            categories = []
            parentid, parentidentity = 0, ""
            for index, node in enumerate(proposal["course"]["category_path"], 8):
                categories.append({**node, "parentidentity": parentidentity, "parentid": parentid,
                                   "categoryid": index, "action": "keep"})
                parentid, parentidentity = index, node["identity"]
            client.return_value.call.return_value = {
                "dryrun": True, "planhash": "c" * 64, "courseid": 0, "action": "create", "categoryid": parentid,
                "categories": categories,
                "identity": proposal["course"]["id"], "idnumber": proposal["course"]["idnumber"],
                "templatehash": "b" * 64, "fullname": "New", "shortname": "NEET-C11",
                "currentfullname": "", "currentshortname": ""}
            args = ["--url", "http://localhost", "course-shell", "--new", "--template", "proposal.yaml",
                    "--shortname", "NEET-C11", "--output", str(out)]
            manage_moodle_courses.main(args)
            client.return_value.call.assert_called_once_with(
                "course_shell", categorypath=proposal["course"]["category_path"], courseid=0,
                identity=proposal["course"]["id"],
                idnumber=proposal["course"]["idnumber"], fullname="New", shortname="NEET-C11",
                templatehash="b" * 64, dryrun=True, expectedhash="", allowupdate=False)
            self.assertEqual(0o600, out.stat().st_mode & 0o777)
            result = json.loads(out.read_text())["result"]
            self.assertEqual("c" * 64, result["planhash"])
            bad_chain = json.loads(json.dumps(result))
            bad_chain["categories"][1]["parentid"] = 999
            with self.assertRaisesRegex(ApiError, "category entry"):
                manage_moodle_courses.validate_course_shell(
                    bad_chain, True, client.return_value.call.call_args.kwargs)
            bad_root = json.loads(json.dumps(result))
            bad_root["categories"][0]["parentid"] = 7
            with self.assertRaisesRegex(ApiError, "category entry"):
                manage_moodle_courses.validate_course_shell(
                    bad_root, True, client.return_value.call.call_args.kwargs)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manage_moodle_courses.main(args + ["--apply"])
            remote_args = ["--url", "https://example.com", *args[2:]]
            remote_args[remote_args.index("--output") + 1] = str(Path(temp) / "remote.json")
            manage_moodle_courses.main(remote_args)

    def test_course_adoption_cli_requires_explicit_review_and_category_mapping(self):
        proposal = self.shell_proposal()
        categorypath = [{"categoryid": index, "name": node["name"]}
                        for index, node in enumerate(proposal["course"]["category_path"], 8)]
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal", return_value=(proposal, "b" * 64)), \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            out = Path(temp) / "preview.json"
            client.return_value.call.return_value = {
                "dryrun": True, "planhash": "c" * 64, "action": "adopt", "courseid": 5,
                "identity": proposal["course"]["id"], "nativeidnumber": "", "fullname": "Existing",
                "shortname": "EXISTING", "proposedfullname": "New", "templatehash": "b" * 64,
                "categorypath": categorypath, "modulecount": 2, "sectioncount": 4,
            }
            args = ["--url", "http://localhost", "course-adoption", "--template", "proposal.yaml",
                    "--course-id", "5", "--native-idnumber", "", "--category-id", "8",
                    "--category-id", "9", "--category-id", "10", "--output", str(out)]
            manage_moodle_courses.main(args)
            parameters = client.return_value.call.call_args.kwargs
            self.assertEqual(categorypath, parameters["categorypath"])
            self.assertEqual("", parameters["nativeidnumber"])
            self.assertFalse(parameters["approve"])
            self.assertEqual(0o600, out.stat().st_mode & 0o777)
            self.assertEqual("c" * 64, json.loads(out.read_text())["result"]["planhash"])
            bad = dict(client.return_value.call.return_value, categorypath=list(reversed(categorypath)))
            with self.assertRaisesRegex(ApiError, "invalid course adoption"):
                manage_moodle_courses.validate_course_adoption(bad, True, parameters)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manage_moodle_courses.main(args + ["--apply"])
            remote_args = ["--url", "https://example.com", *args[2:]]
            remote_args[remote_args.index("--output") + 1] = str(Path(temp) / "remote.json")
            manage_moodle_courses.main(remote_args)
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
            MoodleClient("https://example.com", "test-token").call("course_adoption", dryrun=False)

    def test_subject_adoption_binds_proposal_and_requires_approval(self):
        proposal = self.shell_proposal()
        proposal["subjects"] = [{"id": "physics", "title": "Physics"}]
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal", return_value=(proposal, "b" * 64)), \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            out = Path(temp) / "subject-preview.json"
            client.return_value.call.return_value = {
                "dryrun": True, "planhash": "c" * 64, "action": "adopt", "courseid": 5, "sectionid": 7,
                "identity": proposal["course"]["id"], "subjectkey": "physics", "name": "Physics",
                "templatehash": "b" * 64, "modulecount": 0,
            }
            args = ["--url", "http://localhost", "subject-adoption", "--template", "proposal.yaml",
                    "--course-id", "5", "--section-id", "7", "--subject", "physics", "--output", str(out)]
            manage_moodle_courses.main(args)
            parameters = client.return_value.call.call_args.kwargs
            self.assertEqual(proposal["course"]["id"], parameters["identity"])
            self.assertEqual(0o600, out.stat().st_mode & 0o777)
            bad = dict(client.return_value.call.return_value, sectionid=8)
            with self.assertRaisesRegex(ApiError, "invalid subject adoption"):
                manage_moodle_courses.validate_subject_adoption(bad, True, parameters, "Physics")
            populated = dict(client.return_value.call.return_value, modulecount=1)
            with self.assertRaisesRegex(ApiError, "invalid subject adoption"):
                manage_moodle_courses.validate_subject_adoption(populated, True, parameters, "Physics")
            client.return_value.call.return_value = populated
            populated_args = args + ["--allow-populated"]
            populated_args[populated_args.index("--output") + 1] = str(Path(temp) / "populated.json")
            manage_moodle_courses.main(populated_args)
            self.assertTrue(client.return_value.call.call_args.kwargs["allowpopulated"])
            client.return_value.call.return_value["modulecount"] = 0
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manage_moodle_courses.main(args + ["--apply"])
            remote_args = ["--url", "https://example.com", *args[2:]]
            remote_args[remote_args.index("--output") + 1] = str(Path(temp) / "remote.json")
            manage_moodle_courses.main(remote_args)
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
            MoodleClient("https://example.com", "test-token").call("subject_adoption", dryrun=False)

    def test_adoption_transport_accepts_populated_flag_and_gates_remote_module_writes(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", side_effect=[io.BytesIO(b"{}"), io.BytesIO(b"{}")]) as request:
            client.call("subject_adoption", allowpopulated=True)
            self.assertEqual(["1"], parse_qs(request.call_args.args[0].data.decode())["allowpopulated"])
            client.call("module_adoption", snapshotsha256="a" * 64, dryrun=True)
        remote = MoodleClient("https://example.com", "test-token")
        with patch.dict("os.environ", {}, clear=True), patch.object(remote.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                remote.call("module_adoption", dryrun=False)
            request.assert_not_called()

    def test_module_unmap_requires_exact_mapping_and_explicit_approval(self):
        identity = "bcm:tutorial:" + "a" * 32
        with tempfile.TemporaryDirectory() as temp, patch.object(manage_moodle_courses, "MoodleClient") as client, \
                contextlib.redirect_stdout(io.StringIO()):
            output = Path(temp) / "unmap.json"
            args = ["--url", "http://localhost", "module-unmap", "--course-id", "5",
                    "--course-identity", "neet-ug:ncert:class11:english", "--expected-course-idnumber", "",
                    "--identity", identity, "--cmid", "7", "--native-idnumber", "legacy", "--output", str(output)]
            client.return_value.call.return_value = {"dryrun": True, "planhash": "b" * 64, "courseid": 5,
                                                     "identity": identity, "cmid": 7, "nativeidnumber": "legacy"}
            manage_moodle_courses.main(args)
            self.assertEqual("legacy", client.return_value.call.call_args.kwargs["nativeidnumber"])
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manage_moodle_courses.main(args + ["--apply"])

    def test_course_shell_rejects_bad_response_and_remote_transport(self):
        validate = manage_moodle_courses.validate_course_shell
        params = {"courseid": 0, "categorypath": [{"identity": "root", "idnumber": "id", "name": "Root"}],
                  "identity": "identity", "idnumber": "id",
                  "templatehash": "b" * 64, "fullname": "New", "shortname": "Short"}
        with self.assertRaisesRegex(ApiError, "invalid course shell"):
            validate({"dryrun": False, "planhash": "a" * 64, "courseid": 0, "action": "create"}, False, params)
        params["courseid"] = 4
        with self.assertRaisesRegex(ApiError, "invalid course shell"):
            validate({"dryrun": True, "planhash": "a" * 64, "courseid": 3, "action": "keep"}, True, params)
        client = MoodleClient("https://example.com", "test-token")
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
            client.call("course_shell", dryrun=False)

    def test_remote_course_writes_require_exact_environment_allowlist(self):
        client = MoodleClient("https://courses.example.org", "test-token")
        with patch.dict("os.environ", {}, clear=True), patch.object(client.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                client.call("course_shell", dryrun=False)
            request.assert_not_called()

        with patch.dict("os.environ", {"MOODLE_WRITE_HOSTS": "other.example.org, courses.example.org"}), \
                patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            self.assertEqual({}, client.call("course_shell", dryrun=False))
            request.assert_called_once()

        subdomain = MoodleClient("https://sub.courses.example.org", "test-token")
        with patch.dict("os.environ", {"MOODLE_WRITE_HOSTS": "courses.example.org"}), \
                patch.object(subdomain.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                subdomain.call("course_shell", dryrun=False)
            request.assert_not_called()

        with self.assertRaisesRegex(ApiError, "exact hostnames"):
            manage_moodle_courses.require_remote_write_allowed("https://courses.example.org", "*.example.org")

    def test_managed_deletion_transport_is_a_gated_remote_write(self):
        client = MoodleClient("https://courses.example.org", "test-token")
        with patch.dict("os.environ", {}, clear=True), patch.object(client.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                client.call("managed_delete", dryrun=False)
            request.assert_not_called()
        with patch.dict("os.environ", {}, clear=True), \
                patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            self.assertEqual({}, client.call("managed_delete", dryrun=True))
            request.assert_called_once()

    def shell_catalog(self):
        nodes = self.shell_proposal()["course"]["category_path"]
        categories = [{"id": 7, "parent": 0, "name": "Category 1", "idnumber": "", "visible": 1,
                       "depth": 1, "path": "/7"}]
        parent = 0
        for index, node in enumerate(nodes, 8):
            categories.append({"id": index, "parent": parent, "name": node["name"],
                               "idnumber": node["idnumber"], "visible": 1, "depth": index - 7,
                               "path": "/" + "/".join(str(value) for value in range(8, index + 1))})
            parent = index
        return {
            "categories": categories,
            "courses": [{"id": 2, "categoryid": parent, "shortname": "EXISTING", "fullname": "Old",
                         "idnumber": "bcm:course:" + "a" * 32, "visible": 0, "lang": ""}],
        }

    def shell_proposal(self):
        identities = [
            ("online-test-series", "Online Test Series"),
            ("exam:neet-ug", "🩺NEET (UG)"),
            ("class:neet-ug:11", "🟢Class 11"),
        ]
        return {"course": {"id": "neet-ug:ncert:class11:english", "fullname": "New",
                           "idnumber": "bcm:course:" + "a" * 32,
                           "category_path": [{"identity": identity,
                               "idnumber": "bcm:category:" + hashlib.sha256(identity.encode()).hexdigest()[:32],
                               "name": name} for identity, name in identities]}}

    def test_shell_planning_requires_explicit_target_and_never_adopts(self):
        proposal, catalog = self.shell_proposal(), self.shell_catalog()
        build = manage_moodle_courses.build_course_shell_plan
        blocked = build(proposal, "b" * 64, catalog, "http://localhost", "NEW", None)
        self.assertEqual("blocked", blocked["action"])
        self.assertEqual([{"id": 2, "fields": ["idnumber"]}], blocked["conflicts"])
        plan = build(proposal, "b" * 64, catalog, "http://localhost", "EXISTING", 2)
        self.assertEqual("review-update", plan["action"])
        self.assertEqual({"current": "Old", "proposed": "New"}, plan["differences"]["fullname"])
        self.assertTrue(all(node["action"] == "keep" for node in plan["category_path"]))
        self.assertFalse(plan["apply_supported"])
        self.assertFalse(plan["adoption_performed"])
        catalog["courses"][0]["idnumber"] = ""
        self.assertEqual("blocked", build(proposal, "b" * 64, catalog, "http://localhost",
                                          "EXISTING", 2)["action"])

    def test_shell_category_path_plans_missing_nodes_and_blocks_unmanaged_namesakes(self):
        proposal, catalog = self.shell_proposal(), self.shell_catalog()
        catalog["categories"] = catalog["categories"][:1]
        catalog["courses"] = []
        plan = manage_moodle_courses.build_course_shell_plan(
            proposal, "b" * 64, catalog, "http://localhost", "NEW", None)
        self.assertEqual("review-create", plan["action"])
        self.assertEqual(["create"] * 3, [node["action"] for node in plan["category_path"]])
        self.assertEqual(0, plan["desired"]["categoryid"])
        catalog["categories"].append({
            "id": 8, "parent": 0, "name": proposal["course"]["category_path"][0]["name"].lower(),
            "idnumber": "", "visible": 1, "depth": 1, "path": "/8",
        })
        blocked = manage_moodle_courses.build_course_shell_plan(
            proposal, "b" * 64, catalog, "http://localhost", "NEW", None)
        self.assertEqual("blocked", blocked["action"])
        self.assertIn({"id": 8, "fields": ["unmanaged-category-name-match"]}, blocked["conflicts"])

    def test_shell_plan_detects_collisions_and_invalid_targets(self):
        proposal, catalog = self.shell_proposal(), self.shell_catalog()
        build = manage_moodle_courses.build_course_shell_plan
        catalog["courses"][0]["idnumber"] = "other"
        result = build(proposal, "b" * 64, catalog, "http://localhost", "existing", None)
        self.assertEqual([{"id": 2, "fields": ["shortname"]}], result["conflicts"])
        with self.assertRaisesRegex(ApiError, "visible catalog"):
            build(proposal, "b" * 64, catalog, "http://localhost", "NEW", 99)
        with self.assertRaisesRegex(ApiError, "non-site-home"):
            build(proposal, "b" * 64, catalog, "http://localhost", "NEW", 1)
        available = build(proposal, "b" * 64, catalog, "http://localhost", "NEW", None)
        self.assertEqual("review-create", available["action"])
        self.assertEqual(0, available["desired"]["visible"])
        catalog["courses"][0].update(idnumber=proposal["course"]["idnumber"], visible=1)
        blocked = build(proposal, "b" * 64, catalog, "http://localhost", "EXISTING", 2)
        self.assertIn({"id": 2, "fields": ["target-not-hidden"]}, blocked["conflicts"])

    def test_shell_cli_writes_private_report_and_never_calls_write(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "load_course_proposal",
                             return_value=(self.shell_proposal(), "b" * 64)), \
                patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
            out = Path(temp) / "shell.json"
            client.return_value.call.return_value = self.shell_catalog()
            manage_moodle_courses.main(["--url", "http://localhost", "plan-course-shell", "--new",
                                        "--template", "proposal.yaml",
                                        "--shortname", "NEW", "--output", str(out)])
            client.return_value.call.assert_called_once_with("list_catalog")
            self.assertEqual("blocked", json.loads(out.read_text())["action"])
            self.assertEqual(0o600, out.stat().st_mode & 0o777)
            client.return_value.call.reset_mock()
            with self.assertRaisesRegex(ApiError, "planning failed"):
                manage_moodle_courses.main(["--url", "http://localhost", "plan-course-shell", "--new",
                                            "--template", "proposal.yaml",
                                            "--shortname", "NEW", "--output", str(out)])
            client.return_value.call.assert_not_called()
            remote = Path(temp) / "remote.json"
            manage_moodle_courses.main(["--url", "https://example.com", "plan-course-shell", "--new",
                                        "--template", "proposal.yaml",
                                        "--shortname", "NEW", "--output", str(remote)])
            self.assertTrue(remote.exists())

    def managed_result(self):
        return {"course": {"id": 4, "idnumber": "explicit:target", "categoryid": 1, "shortname": "TARGET",
                           "fullname": "Existing target", "format": "topics", "visible": 0, "lang": ""},
                "enrolmentcount": 0, "subjects": [], "chaptersections": [],
                "sections": [], "modules": [], "files": [],
                "quizzes": [], "warnings": [], "snapshotsha256": "a" * 64}

    def test_managed_inspection_mapping_roundtrip_is_read_only_and_private(self):
        with tempfile.TemporaryDirectory() as temp:
            output, mapping = Path(temp) / "inspection.json", Path(temp) / "mapping.json"
            proposal = {"course": {"id": "neet-ug:ncert:class11:english"}}
            with patch.object(manage_moodle_courses, "MoodleClient") as client, \
                    patch.object(manage_moodle_courses, "load_course_proposal", return_value=(proposal, "b" * 64)), \
                    patch("builtins.print"):
                client.return_value.call.return_value = self.managed_result()
                manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed", "--course-id", "4",
                    "--expected-idnumber", "explicit:target", "--template", "reviewed.yaml",
                    "--mapping-output", str(mapping), "--output", str(output)])
                client.return_value.call.assert_called_once_with("inspect_managed", courseid=4)
                report = json.loads(output.read_text())
                self.assertFalse(report["adoption_performed"])
                self.assertFalse(report["apply_supported"])
                self.assertEqual(0o600, mapping.stat().st_mode & 0o777)
                self.assertEqual(0o600, output.stat().st_mode & 0o777)
                client.return_value.call.reset_mock()
                manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed",
                    "--target-mapping", str(mapping), "--template", "reviewed.yaml",
                    "--output", str(Path(temp) / "repeat.json")])
                client.return_value.call.assert_called_once_with("inspect_managed", courseid=4)
                document = json.loads(mapping.read_text())
                document["site_url"] = "https://other.example"
                mapping.write_text(json.dumps(document))
                client.return_value.call.reset_mock()
                with self.assertRaisesRegex(ApiError, "wrong-site"):
                    manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed",
                        "--target-mapping", str(mapping), "--template", "reviewed.yaml",
                        "--output", str(Path(temp) / "wrong.json")])
                client.return_value.call.assert_not_called()
                document["site_url"] = "http://localhost"
                document["template_sha256"] = "c" * 64
                mapping.write_text(json.dumps(document))
                with self.assertRaisesRegex(ApiError, "stale"):
                    manage_moodle_courses.load_target_mapping(mapping, "http://localhost", proposal, "b" * 64)

    def test_managed_inspection_refuses_wrong_target_and_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "result.json"
            with patch.object(manage_moodle_courses, "MoodleClient") as client:
                client.return_value.call.return_value = self.managed_result()
                with self.assertRaisesRegex(ApiError, "idnumber differs"):
                    manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed", "--course-id", "4",
                        "--expected-idnumber", "different", "--output", str(out)])
                self.assertEqual("", out.read_text())
                client.return_value.call.reset_mock()
                with self.assertRaises(ApiError):
                    manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed", "--course-id", "4",
                        "--expected-idnumber", "explicit:target", "--output", str(out)])
                client.return_value.call.assert_not_called()

    def test_managed_inspection_requires_explicit_identity_before_request(self):
        with patch.object(manage_moodle_courses, "MoodleClient") as client, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed",
                "--course-id", "4", "--output", "unused.json"])
        client.return_value.call.assert_not_called()

    def test_managed_inspection_accepts_an_explicitly_blank_legacy_idnumber_without_adoption(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            result = self.managed_result()
            result["course"]["idnumber"] = ""
            client.return_value.call.return_value = result
            out = Path(temp) / "legacy.json"
            manage_moodle_courses.main(["--url", "http://localhost", "inspect-managed", "--course-id", "4",
                "--expected-idnumber", "", "--output", str(out)])
            client.return_value.call.assert_called_once_with("inspect_managed", courseid=4)
            self.assertFalse(json.loads(out.read_text())["adoption_performed"])

    def test_managed_inspection_rejects_foreign_quiz_modules_and_invalid_resource_hashes(self):
        result = self.managed_result()
        result["quizzes"] = [{"cmid": 99, "id": 3, "grade": 0, "sumgrades": 0,
                             "behaviour": "deferredfeedback", "attemptcount": 0, "slots": []}]
        with self.assertRaisesRegex(ApiError, "does not belong"):
            manage_moodle_courses.validate_managed(result, 4)
        result["quizzes"] = []
        result["files"] = [{"id": 1, "cmid": 99, "filearea": "content", "itemid": 0, "filepath": "/",
                            "filename": "guide.html", "filesize": 1, "contenthash": "a" * 40, "sha256": "bad"}]
        with self.assertRaisesRegex(ApiError, "resource identity or hash"):
            manage_moodle_courses.validate_managed(result, 4)

    def chapter_result(self):
        return {"dryrun": True, "planhash": "a" * 64, "courseid": 4, "subjectsectionid": 0,
                "chaptercmid": 0, "quizcmid": 0, "quizname": "NCERT Exemplar - Motion", "action": "create"}

    def test_chapter_cli_uses_reviewed_template_import_binding_and_private_output(self):
        parameters = {"bankcontextid": 16, "importid": 10, "sourcesha256": "b" * 64,
                      "categorypath": "ncert-exemplar-question-bank/class11/physics/keep304/english",
                      "chapterid": "neet-ug:ncert:class11:physics:keph103", "title": "Motion"}
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "result.json"
            with patch.object(manage_moodle_courses, "shared_chapter_source", return_value=({}, parameters)), \
                    patch.object(manage_moodle_courses, "MoodleClient") as client_class, patch("builtins.print"):
                client_class.return_value.call.return_value = self.chapter_result()
                manage_moodle_courses.main(["--url", "http://localhost", "shared-bank-chapter",
                    "--course-id", "4", "--template", "reviewed.yaml", "--import-report", "reviewed.json",
                    "--chapter-id", parameters["chapterid"], "--output", str(out)])
                client_class.return_value.call.assert_called_once_with(
                    "shared_bank_chapter", courseid=4, **parameters, dryrun=True, expectedhash="")
            self.assertEqual(0o600, out.stat().st_mode & 0o777)

    def test_chapter_result_refuses_wrong_identity_or_unresolved_apply(self):
        result = self.chapter_result()
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_shared_chapter(result, True, 5, "Motion")
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_shared_chapter(result, True, 4, "Different title")
        result["dryrun"] = False
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_shared_chapter(result, False, 4, "Motion")

    def test_chapter_apply_requires_backup_exclusivity_and_review_before_request(self):
        with patch.object(manage_moodle_courses, "MoodleClient") as client_class, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage_moodle_courses.main(["--url", "http://localhost", "shared-bank-chapter",
                "--course-id", "4", "--template", "reviewed.yaml", "--import-report", "reviewed.json",
                "--chapter-id", "chapter", "--output", "unused.json", "--apply"])
        client_class.return_value.call.assert_not_called()

    def shared_report(self):
        return {"status": "imported-and-verified", "site_url": "http://localhost",
                "bank": {"modname": "qbank", "contextid": 16},
                "files": [{"chapter_id": "chapter", "importid": 8, "sha256": "b" * 64,
                           "grade_and_type_verified": True, "ready_version": 1,
                           "questionids": [10], "entryids": [20], "questioncount": 1,
                           "categories": [{"path": "$module$/top/ncert-exemplar-question-bank/class11/physics/keep304/english"}]}]}

    def test_shared_quiz_uses_audited_source_and_saves_private_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            report, output = Path(temp) / "report.json", Path(temp) / "preview.json"
            report.write_text(json.dumps(self.shared_report()))
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
                client_class.return_value.call.return_value = self.quiz_result()
                with patch("builtins.print"):
                    manage_moodle_courses.main(["--url", "http://localhost", "shared-bank-quiz",
                        "--quiz-cmid", "6", "--import-report", str(report), "--chapter-id", "chapter",
                        "--output", str(output)])
                client_class.return_value.call.assert_called_once_with("shared_bank_quiz", quizcmid=6,
                    bankcontextid=16, importid=8, sourcesha256="b" * 64,
                    categorypath="ncert-exemplar-question-bank/class11/physics/keep304/english",
                    dryrun=True, expectedhash="")
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            self.assertEqual(1, json.loads(output.read_text())["questioncount"])

    def test_shared_quiz_rejects_wrong_site_or_unverified_report(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.json"
            document = self.shared_report()
            document["site_url"] = "https://elsewhere.example"
            report.write_text(json.dumps(document))
            with self.assertRaises(ApiError):
                manage_moodle_courses.shared_quiz_source(report, "chapter", "http://localhost")
            document["site_url"] = "http://localhost"
            document["files"][0]["grade_and_type_verified"] = False
            report.write_text(json.dumps(document))
            with self.assertRaises(ApiError):
                manage_moodle_courses.shared_quiz_source(report, "chapter", "http://localhost")

    def test_shared_quiz_does_not_call_server_when_output_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.json"
            report.write_text(json.dumps(self.shared_report()))
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
                with self.assertRaises(ApiError):
                    manage_moodle_courses.main(["--url", "http://localhost", "shared-bank-quiz",
                        "--quiz-cmid", "6", "--import-report", str(report), "--chapter-id", "chapter",
                        "--output", str(report)])
                client_class.return_value.call.assert_not_called()

    def test_shared_quiz_rejects_result_from_another_quiz_or_question(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.json"
            report.write_text(json.dumps(self.shared_report()))
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
                result = self.quiz_result()
                result["questions"][0]["questionid"] = 99
                client_class.return_value.call.return_value = result
                with self.assertRaisesRegex(ApiError, "differs from reviewed import"):
                    manage_moodle_courses.main(["--url", "http://localhost", "shared-bank-quiz",
                        "--quiz-cmid", "6", "--import-report", str(report), "--chapter-id", "chapter",
                        "--output", str(Path(temp) / "out.json")])

    def test_shared_quiz_transport_refuses_production(self):
        client = MoodleClient("https://bosonance.com", "test-token")
        with patch.object(client.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "restricted to localhost"):
                client.call("shared_bank_quiz", quizcmid=6, bankcontextid=16, importid=8,
                            sourcesha256="b" * 64, categorypath="unused")
            request.assert_not_called()

    def quiz_result(self):
        return {
            "dryrun": True, "planhash": "a" * 64, "quizcmid": 6, "action": "populate",
            "questioncount": 1, "totalmarks": 4,
            "questions": [{"questionid": 10, "entryid": 20, "version": 1,
                           "qtype": "multichoice", "maxmark": 4, "slot": 1, "slotid": 0}],
        }

    def test_quiz_cli_defaults_to_preview_of_explicit_import_audits(self):
        with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
            client_class.return_value.call.return_value = self.quiz_result()
            with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}), patch("builtins.print"):
                manage_moodle_courses.main(["--url", "http://localhost", "pilot-quiz",
                                            "--course-id", "2", "--import-ids", "3", "4"])
        client_class.return_value.call.assert_called_once_with(
            "pilot_quiz", courseid=2, importids=[3, 4], dryrun=True, expectedhash="")

    def test_quiz_cli_rejects_duplicate_import_ids_before_request(self):
        with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manage_moodle_courses.main(["--url", "http://localhost", "pilot-quiz",
                                            "--course-id", "2", "--import-ids", "3", "3"])
            client_class.return_value.call.assert_not_called()

    def test_quiz_result_rejects_incorrect_total_marks(self):
        result = self.quiz_result()
        result["totalmarks"] = 100
        with self.assertRaisesRegex(ApiError, "inconsistent pilot quiz marks"):
            manage_moodle_courses.validate_quiz_pilot(result, True)

    def test_quiz_transport_encodes_indexed_rest_array_and_boolean(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("pilot_quiz", courseid=2, importids=[3, 4], dryrun=True)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["3"], fields["importids[0]"])
        self.assertEqual(["4"], fields["importids[1]"])
        self.assertEqual(["1"], fields["dryrun"])

    def test_course_shell_transport_encodes_category_path_nodes(self):
        client = MoodleClient("http://localhost", "test-token")
        node = {"identity": "online-test-series",
                "idnumber": "bcm:category:" + hashlib.sha256(b"online-test-series").hexdigest()[:32],
                "name": "Online Test Series"}
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("course_shell", categorypath=[node], courseid=0, dryrun=True)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual([node["identity"]], fields["categorypath[0][identity]"])
        self.assertEqual([node["idnumber"]], fields["categorypath[0][idnumber]"])
        self.assertEqual([node["name"]], fields["categorypath[0][name]"])

    def test_course_adoption_transport_encodes_explicit_category_and_blank_idnumber(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("course_adoption", courseid=5, nativeidnumber="",
                        categorypath=[{"categoryid": 8, "name": "Online Test Series"}], dryrun=True)
        fields = parse_qs(request.call_args.args[0].data.decode(), keep_blank_values=True)
        self.assertEqual([""], fields["nativeidnumber"])
        self.assertEqual(["8"], fields["categorypath[0][categoryid]"])
        self.assertEqual(["Online Test Series"], fields["categorypath[0][name]"])

    def test_catalog_entity_transport_accepts_read_and_write_functions(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("catalog_entity_snapshot", entitytype="category", entityid=12)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["local_bosonancecoursemanager_catalog_entity_snapshot"], fields["wsfunction"])
        self.assertEqual(["category"], fields["entitytype"])
        self.assertEqual(["12"], fields["entityid"])

        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call(
                "catalog_entity_manage", entitytype="category", operation="create", entityid=0,
                expectedname="", expectedidnumber="", fieldsjson='{"name":"New"}', dryrun=True,
                expectedhash="", confirm=False, allowpopulated=False, allowunmanaged=False,
            )
        fields = parse_qs(request.call_args.args[0].data.decode(), keep_blank_values=True)
        self.assertEqual(["local_bosonancecoursemanager_catalog_entity_manage"], fields["wsfunction"])
        self.assertEqual(['{"name":"New"}'], fields["fieldsjson"])
        self.assertEqual(["0"], fields["confirm"])

    def test_pilot_is_dryrun_by_default_and_encodes_local_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            html = Path(temp) / "tutorial.html"
            pdf = Path(temp) / "tutorial.pdf"
            html.write_bytes(b"<html><body>Tutorial</body></html>")
            pdf.write_bytes(b"%PDF-1.4\nfixture")
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
                client_class.return_value.call.return_value = {
                    "dryrun": True, "planhash": "a" * 64,
                    "objects": [{"key": key, "action": "create", "id": 0}
                                for key in ("subject", "chapter", "html", "pdf", "quiz")],
                }
                with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}), patch("builtins.print"):
                    manage_moodle_courses.main([
                        "--url", "http://localhost", "pilot-chapter", "--course-id", "2",
                        "--html-file", str(html), "--pdf-file", str(pdf),
                    ])
                client_class.return_value.call.assert_called_once_with(
                    "pilot_chapter", courseid=2, htmlbase64=base64.b64encode(html.read_bytes()).decode(),
                    pdfbase64=base64.b64encode(pdf.read_bytes()).decode(), dryrun=True, expectedhash="",
                )

    def test_pilot_refuses_production_even_for_preview(self):
        with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}):
            with self.assertRaisesRegex(ApiError, "restricted to localhost"):
                manage_moodle_courses.main([
                    "--url", "https://bosonance.com", "pilot-chapter", "--course-id", "2",
                    "--html-file", "unused.html", "--pdf-file", "unused.pdf",
                ])

    def test_pilot_apply_requires_reviewed_hash_backup_and_exclusivity(self):
        with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                manage_moodle_courses.main([
                    "--url", "http://localhost", "pilot-chapter", "--course-id", "2",
                    "--html-file", "unused.html", "--pdf-file", "unused.pdf", "--apply",
                ])
        self.assertEqual(2, error.exception.code)

    def test_pilot_rejects_malformed_result_instead_of_reporting_success(self):
        with self.assertRaisesRegex(ApiError, "invalid pilot result"):
            manage_moodle_courses.validate_pilot({"dryrun": False}, False)

    def test_transport_refuses_pilot_request_to_production(self):
        client = MoodleClient("https://bosonance.com", "test-token")
        with patch.object(client.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "restricted to localhost"):
                client.call("pilot_chapter", courseid=2)
            request.assert_not_called()

    def primary_content_files(self, temp):
        root = Path(temp) / "artifacts"
        root.mkdir()
        category = "$module$/top/chapterwise-question-bank/neet-ug/ncert/class11/physics/keph103/keph103/english"
        xml = ("<quiz><question type=\"category\"><category><text>" + category +
               "</text></category></question><question type=\"multichoice\"><defaultgrade>4</defaultgrade>"
               "</question></quiz>").encode()
        source = root / "keph103.xml"
        source.write_bytes(xml)
        digest = manage_moodle_courses.hashlib.sha256(xml).hexdigest()
        tutorial_path = Path("neet-ug/ncert/class11/physics/keph1dd/keph103/keph103_neet_ug_english.html")
        tutorial = root / tutorial_path
        tutorial.parent.mkdir(parents=True)
        tutorial.write_bytes(b"<html><body>Verified</body></html>")
        tutorial_digest = manage_moodle_courses.hashlib.sha256(tutorial.read_bytes()).hexdigest()
        chapterid = "neet-ug:ncert:class11:physics:keph103"
        plan = {
            "document_type": "moodle-primary-content-plan", "site_url": "http://localhost",
            "readonly": True, "apply_supported": False, "content_writes_performed": False,
            "target": {"id": 4, "idnumber": "bcm:course:" + manage_moodle_courses.hashlib.sha256(
                b"neet-ug:ncert:class11:english").hexdigest()[:32], "visible": 0, "format": "topics"},
            "chapters": [{"chapters": [{
                "chapter_id": chapterid, "chapter_action": "keep-verified-managed",
                "chaptercmid": 12, "sectionid": 3, "title": "Motion",
            }]}],
            "operations": [
                {"kind": "chapter-subsection", "source_chapter_id": chapterid, "resolved_id": 12,
                 "child_section_id": 3, "name": "Motion", "identity": "bcm:chapter:" + "c" * 32,
                 "identity_candidates": [
                     {"cmid": 12, "idnumber": "bcm:chapter:" + manage_moodle_courses.hashlib.sha256(
                         (chapterid + ":english").encode()).hexdigest()[:32], "child_section_id": 3},
                 ]},
                {"kind": "tutorial-resource", "source_chapter_id": chapterid, "role": "html",
                 "identity": "bcm:tutorial:" + "d" * 32, "name": "Motion (HTML)",
                 "asset": {"path": tutorial_path.as_posix(), "role": "html",
                           "expected_sha256": tutorial_digest, "actual_sha256": tutorial_digest,
                           "status": "verified"},
                 "action": "conditional-create", "candidate_ids": [], "resolved_id": None,
                 "parent_identity": "bcm:chapter:" + "c" * 32, "parent_cmid": 12},
                {"kind": "primary-quiz", "source_chapter_id": chapterid, "action": "empty-shell-proposed",
                 "parent_cmid": 12, "parent_identity": "bcm:chapter:" + "c" * 32,
                 "name": "Motion - Chapter Quiz", "identity": "bcm:quiz:" + "a" * 32,
                 "question_files": [{"status": "verified", "path": "keph103.xml",
                                     "expected_sha256": digest, "question_count": 1}]},
            ],
        }
        plan["planhash"] = manage_moodle_courses.hashlib.sha256(
            manage_moodle_courses.json.dumps(plan, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False).encode()).hexdigest()
        report = {
            "sha256": digest, "importid": 18, "contextid": 16, "questioncount": 1,
            "duplicateoverride": False,
            "categories": [{"path": category, "categoryid": 21, "action": "create"}],
            "questions": [{"index": 1, "questionid": 23, "categoryid": 21, "qtype": "multichoice"}],
        }
        planpath = Path(temp) / "plan.json"
        importpath = Path(temp) / "import.json"
        planpath.write_text(manage_moodle_courses.json.dumps(plan))
        importpath.write_text(manage_moodle_courses.json.dumps(report))
        return root, planpath, importpath, report, plan, chapterid

    def test_content_plan_cli_produces_a_plan_usable_by_tutorial_operations(self):
        with tempfile.TemporaryDirectory() as temp:
            root, _, _, _, plan, chapterid = self.primary_content_files(temp)
            proposal = {"course": {"id": "neet-ug:ncert:class11:english"}}
            target = plan["target"]
            snapshot = {"course": target}
            output = Path(temp) / "generated-plan.json"
            plan["summary"] = {}
            with patch.object(manage_moodle_courses, "load_course_proposal",
                              return_value=(proposal, "b" * 64)), \
                    patch.object(manage_moodle_courses, "MoodleClient"), \
                    patch.object(manage_moodle_courses, "validate_managed", return_value=snapshot), \
                    patch.object(manage_moodle_courses.importlib.util, "spec_from_file_location"), \
                    patch.object(manage_moodle_courses.importlib.util, "module_from_spec") as module, \
                    patch("builtins.print"):
                planner = module.return_value
                planner.inspect_template.return_value = (proposal, {"template_sha256": "b" * 64})
                planner.build_managed_content_plan.return_value = copy.deepcopy(plan)
                manage_moodle_courses.main([
                    "--url", "http://localhost", "plan-primary-content", "--course-id", "4",
                    "--expected-idnumber", target["idnumber"], "--template", str(Path(temp) / "template.yaml"),
                    "--source-root", str(root), "--artifact-root", str(root),
                    "--exemplar-source-root", str(root / "exemplar-source"),
                    "--exemplar-artifact-root", str(root / "exemplar-artifacts"), "--output", str(output),
                ])
                planner.inspect_template.assert_called_once_with(
                    Path(temp) / "template.yaml", root, root,
                    root / "exemplar-source", root / "exemplar-artifacts")
            source = manage_moodle_courses.primary_tutorial_source(
                output, root, chapterid, "html", "http://localhost", 4, False)
            self.assertEqual(chapterid, source["parameters"]["chapterid"])

    def test_primary_tutorial_source_allows_only_exact_empty_resource_shell(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            operation = next(item for item in plan["operations"] if item.get("kind") == "tutorial-resource")
            operation.update({"action": "fill-empty-shell", "resolved_id": 55, "candidate_ids": [55]})
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan), encoding="utf-8")
            source = manage_moodle_courses.primary_tutorial_source(
                planpath, root, chapterid, "html", "http://localhost", 4, False)
            self.assertEqual("fill", source["expected_action"])
            self.assertEqual(55, source["expected_resourcecmid"])
            response = {
                "dryrun": True, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                "resourcecmid": 55, "action": "fill", "role": "html",
                "sha256": source["parameters"]["sha256"],
            }
            self.assertIs(response, manage_moodle_courses.validate_primary_resource(
                response, True, source))

    def test_role_tutorial_uses_source_scope_without_accepting_another_subject(self):
        with tempfile.TemporaryDirectory() as temp:
            root, path, _, _, plan, chapter = self.primary_content_files(temp)
            for subject in ("physics", "biology"):
                identity = f"bosonance-course-neet-ug-ncert-class11-{subject}-english-online"
                plan["course_identity"] = identity
                plan["target"]["idnumber"] = identity
                plan.pop("planhash", None)
                plan["planhash"] = hashlib.sha256(json.dumps(
                    plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                path.write_text(json.dumps(plan))
                if subject == "physics":
                    result = manage_moodle_courses.primary_tutorial_source(
                        path, root, chapter, "html", "http://localhost", 4, False)
                    self.assertEqual(chapter, result["parameters"]["chapterid"])
                else:
                    with self.assertRaisesRegex(ApiError, "does not belong"):
                        manage_moodle_courses.primary_tutorial_source(
                            path, root, chapter, "html", "http://localhost", 4, False)

    def test_primary_quiz_operation_selects_exact_question_pattern(self):
        with tempfile.TemporaryDirectory() as temp:
            _, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            plan["operations"] = [operation for operation in plan["operations"]
                                  if operation.get("kind") != "primary-quiz"]
            pattern_identity = "bcm:quiz-pattern:" + hashlib.sha256(
                (chapterid + ":english:conceptual-mcq").encode()).hexdigest()[:32]
            pattern = {
                "kind": "pattern-quiz", "question_type": "conceptual-mcq", "source_chapter_id": chapterid,
                "action": "empty-shell-proposed", "parent_cmid": 12,
                "parent_identity": "bcm:chapter:" + "c" * 32, "name": "Conceptual MCQ",
                "identity": pattern_identity, "question_files": [{"status": "verified", "path": "keph103.xml",
                    "expected_sha256": "a" * 64, "question_count": 1}],
                "candidate_ids": [], "resolved_id": None,
            }
            plan["operations"].append(pattern)
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan), encoding="utf-8")
            _, chapter, operation, cmid = manage_moodle_courses.primary_quiz_operation(
                planpath, chapterid, "http://localhost", 4, False, False, None,
                "pattern", "conceptual-mcq")
            self.assertEqual(chapterid, chapter["chapter_id"])
            self.assertEqual(pattern_identity, operation["identity"])
            self.assertIsNone(cmid)
            with self.assertRaisesRegex(ApiError, "valid --question-type"):
                manage_moodle_courses.primary_quiz_operation(
                    planpath, chapterid, "http://localhost", 4, False, False, None, "pattern", "Standard MCQ")

    def test_prepare_pattern_quiz_batches_partitions_every_reviewed_chapter_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            plan["operations"] = [operation for operation in plan["operations"]
                                  if operation.get("kind") != "primary-quiz"]
            hashes = ["a" * 64, "b" * 64]
            for kind, digest in zip(("conceptual-mcq", "assertion-reason"), hashes):
                plan["operations"].append({
                    "kind": "pattern-quiz", "question_type": kind, "source_chapter_id": chapterid,
                    "parent_identity": "bcm:chapter:" + "c" * 32,
                    "question_files": [{"status": "verified", "expected_sha256": digest}],
                })
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            mapping = root / "chapter-quiz-imports.json"
            mapping.write_text(json.dumps({"items": [{
                "chapter_id": chapterid, "import_results": [str(root / (digest + ".json")) for digest in hashes],
            }]}))
            output = root / "manifests"
            output.mkdir()
            with patch("builtins.print"):
                manage_moodle_courses.main([
                    "prepare-pattern-quiz-batches", "--plan", str(planpath),
                    "--chapter-mapping", str(mapping), "--output-dir", str(output),
                ])
            for kind, digest in zip(("conceptual-mcq", "assertion-reason"), hashes):
                self.assertEqual({"items": [{"chapter_id": chapterid,
                                             "import_results": [str(root / (digest + ".json"))]}]},
                                 json.loads((output / f"pattern-{kind}-001.json").read_text()))
            plan["operations"].pop()
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ApiError, "every chapter import"):
                manage_moodle_courses.pattern_quiz_manifests(planpath, mapping)
            plan["operations"][1]["question_type"] = "modified"
            planpath.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ApiError, "valid fresh"):
                manage_moodle_courses.pattern_quiz_manifests(planpath, mapping)

    def test_prepare_pattern_quiz_batches_bounds_items_and_rejects_reused_audits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            chapters, operations, mappings = [], [], []
            for number in range(51):
                chapter = f"chapter-{number}"
                digest = hashlib.sha256(chapter.encode()).hexdigest()
                chapters.append({"chapter_id": chapter})
                operations.append({"kind": "pattern-quiz", "question_type": "standard_mcq",
                                   "source_chapter_id": chapter,
                                   "question_files": [{"status": "verified", "expected_sha256": digest}]})
                mappings.append({"chapter_id": chapter, "import_results": [str(root / (digest + ".json"))]})
            plan = {"document_type": "moodle-primary-content-plan", "readonly": True, "apply_supported": False,
                    "content_writes_performed": False, "chapters": [{"chapters": chapters}],
                    "operations": operations}
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath, mappingpath = root / "plan.json", root / "mapping.json"
            planpath.write_text(json.dumps(plan))
            mappingpath.write_text(json.dumps({"items": mappings}))
            batches = manage_moodle_courses.pattern_quiz_manifests(planpath, mappingpath)["standard_mcq"]
            self.assertEqual([50, 1], [len(batch) for batch in batches])
            self.assertEqual("chapter-50", batches[1][0]["chapter_id"])
            mappings[1]["import_results"] = mappings[0]["import_results"]
            mappingpath.write_text(json.dumps({"items": mappings}))
            with self.assertRaisesRegex(ApiError, "distinct XML hashes"):
                manage_moodle_courses.pattern_quiz_manifests(planpath, mappingpath)

    def test_primary_quiz_source_binds_pattern_type_to_single_audited_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, _, plan, chapterid = self.primary_content_files(temp)
            plan["operations"] = [operation for operation in plan["operations"]
                                  if operation.get("kind") != "primary-quiz"]
            pattern_identity = "bcm:quiz-pattern:" + hashlib.sha256(
                (chapterid + ":english:standard_mcq").encode()).hexdigest()[:32]
            asset = {
                "status": "verified", "path": "keph103.xml",
                "expected_sha256": hashlib.sha256((root / "keph103.xml").read_bytes()).hexdigest(),
                "question_count": 1,
            }
            plan["operations"].append({
                "kind": "pattern-quiz", "question_type": "standard_mcq", "source_chapter_id": chapterid,
                "parent_identity": "bcm:chapter:" + "c" * 32,
                "action": "empty-shell-proposed", "parent_cmid": 12, "name": "Standard MCQ",
                "identity": pattern_identity, "question_files": [asset], "candidate_ids": [], "resolved_id": None,
            })
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan), encoding="utf-8")
            source = manage_moodle_courses.primary_quiz_source(
                planpath, [importpath], root, chapterid, "http://localhost", 4, 16, False, False,
                quizkind="pattern", question_type="standard_mcq")
            self.assertEqual(pattern_identity, source["parameters"]["quizidnumber"])
            self.assertEqual("standard_mcq", source["parameters"]["questiontype"])
            self.assertEqual("pattern", source["parameters"]["quizkind"])
            self.assertEqual(1, len(source["parameters"]["imports"]))

    def test_content_plan_requires_explicit_legacy_native_idnumber(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, _, plan, chapterid = self.primary_content_files(temp)
            plan["target"]["idnumber"] = "legacy-course"
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "valid read-only plan"):
                manage_moodle_courses.primary_tutorial_source(planpath, root, chapterid, "html",
                                                              "http://localhost", 4, False)
            with self.assertRaisesRegex(ApiError, "valid read-only plan"):
                manage_moodle_courses.primary_quiz_source(planpath, [importpath], root, chapterid,
                                                           "http://localhost", 4, 16, False, False, "wrong")
            tutorial = manage_moodle_courses.primary_tutorial_source(planpath, root, chapterid, "html",
                "http://localhost", 4, False, "legacy-course")
            quiz = manage_moodle_courses.primary_quiz_source(planpath, [importpath], root, chapterid,
                "http://localhost", 4, 16, False, False, "legacy-course")
            self.assertEqual(chapterid, tutorial["parameters"]["chapterid"])
            self.assertEqual(chapterid, quiz["parameters"]["chapterid"])

    def test_primary_tutorial_cli_validates_plan_and_saves_private_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            plan["chapters"][0]["chapters"][0]["chapter_action"] = "review-shared-chapter-reuse"
            plan["target"]["idnumber"] = "bosonance:automation:shared-bank-pilot"
            plan["operations"][0]["identity_candidates"][0]["idnumber"] = "bcm:shared-chapter:" + chapterid
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                manage_moodle_courses.json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(manage_moodle_courses.json.dumps(plan))
            output = Path(temp) / "tutorial-preview.json"
            content = (root / "neet-ug/ncert/class11/physics/keph1dd/keph103/"
                       "keph103_neet_ug_english.html").read_bytes()
            digest = manage_moodle_courses.hashlib.sha256(content).hexdigest()
            response = {"dryrun": True, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                        "resourcecmid": 0, "action": "create", "role": "html", "sha256": digest}
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class, patch("builtins.print"):
                client_class.return_value.call.return_value = response
                manage_moodle_courses.main([
                    "--url", "http://localhost", "primary-tutorial-resource", "--course-id", "4",
                    "--plan", str(planpath), "--artifact-root", str(root), "--chapter-id", chapterid,
                    "--role", "html", "--approve-shared-parent", "--output", str(output),
                ])
            call = client_class.return_value.call.call_args
            self.assertEqual("primary_tutorial_resource", call.args[0])
            self.assertEqual("bcm:tutorial:" + "d" * 32, call.kwargs["idnumber"])
            self.assertEqual(digest, call.kwargs["sha256"])
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            self.assertEqual(response, manage_moodle_courses.json.loads(output.read_text()))

    def test_primary_tutorial_update_requires_explicit_cli_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            operation = plan["operations"][1]
            operation.update({"action": "update-proposed", "candidate_ids": [40], "resolved_id": 40,
                              "current_file": {"filename": "old.html", "sha256": "b" * 64}})
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                manage_moodle_courses.json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(manage_moodle_courses.json.dumps(plan))
            common = ["--url", "http://localhost", "primary-tutorial-resource", "--course-id", "4",
                      "--plan", str(planpath), "--artifact-root", str(root), "--chapter-id", chapterid,
                      "--role", "html"]
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class, patch("builtins.print"):
                client_class.return_value.call.return_value = {
                    "dryrun": True, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                    "resourcecmid": 40, "action": "update", "role": "html",
                    "sha256": operation["asset"]["expected_sha256"],
                }
                manage_moodle_courses.main([*common, "--output", str(Path(temp) / "preview.json")])
                self.assertFalse(client_class.return_value.call.call_args.kwargs["allowupdate"])
                with self.assertRaises(SystemExit):
                    manage_moodle_courses.main([
                        *common, "--apply", "--expected-plan", "f" * 64, "--backup-confirmed",
                        "--exclusive", "--output", str(Path(temp) / "unapproved.json"),
                    ])
                client_class.return_value.call.assert_called_once()
                client_class.return_value.call.return_value = {
                    "dryrun": False, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                    "resourcecmid": 40, "action": "update", "role": "html",
                    "sha256": operation["asset"]["expected_sha256"],
                }
                manage_moodle_courses.main([
                    *common, "--apply", "--expected-plan", "e" * 64, "--backup-confirmed",
                    "--exclusive", "--approve-update", "--output", str(Path(temp) / "update.json"),
                ])
                self.assertTrue(client_class.return_value.call.call_args.kwargs["allowupdate"])

    def test_primary_tutorial_batch_journals_and_rejects_unreviewed_updates(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            html = plan["operations"][1]
            pdf = copy.deepcopy(html)
            pdf["role"] = "pdf"
            pdf["name"] = "Motion (PDF)"
            pdf["identity"] = "bcm:tutorial:" + "f" * 32
            relative = Path(html["asset"]["path"]).with_suffix(".pdf")
            pdf_content = b"%PDF-1.4\nreviewed"
            (root / relative).write_bytes(pdf_content)
            digest = hashlib.sha256(pdf_content).hexdigest()
            pdf["asset"].update(role="pdf", path=relative.as_posix(), expected_sha256=digest, actual_sha256=digest)
            plan["operations"].append(pdf)
            plan["planhash"] = hashlib.sha256(json.dumps(
                {key: value for key, value in plan.items() if key != "planhash"},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            common = ["--url", "http://localhost", "primary-tutorial-batch", "--course-id", "4",
                      "--plan", str(planpath), "--artifact-root", str(root),
                      "--items", chapterid + "=html", chapterid + "=pdf"]
            with patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
                review_path = Path(temp) / "review.json"
                manage_moodle_courses.main(common + ["--output", str(review_path)])
                review = json.loads(review_path.read_text())
                self.assertNotIn("contentbase64", review_path.read_text())
                client.return_value.call.assert_not_called()
                fail_pdf = True
                def response(function, **kwargs):
                    dryrun = kwargs["dryrun"]
                    pdf_role = kwargs["role"] == "pdf"
                    return {"dryrun": dryrun, "planhash": "e" * 64, "courseid": 4,
                            "chaptercmid": 12, "resourcecmid": 40 if not dryrun or (pdf_role and fail_pdf) else 0,
                            "action": "update" if pdf_role and fail_pdf else "create",
                            "role": kwargs["role"], "sha256": kwargs["sha256"]}
                client.return_value.call.side_effect = response
                journal = Path(temp) / "partial.jsonl"
                with self.assertRaisesRegex(ApiError, "invalid primary tutorial"):
                    manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                        "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                        "--output", str(journal)])
                events = [json.loads(line)["event"] for line in journal.read_text().splitlines()]
                self.assertEqual(["start", "pending", "completed", "pending"], events)
                self.assertEqual(3, client.return_value.call.call_count)
                fail_pdf = False
                journal = Path(temp) / "complete.jsonl"
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(journal)])
                events = [json.loads(line)["event"] for line in journal.read_text().splitlines()]
                self.assertEqual(["start", "pending", "completed", "pending", "completed", "complete"], events)
                html.update(action="update-proposed", resolved_id=40, candidate_ids=[40])
                plan["planhash"] = hashlib.sha256(json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                planpath.write_text(json.dumps(plan))
                with self.assertRaisesRegex(ApiError, "separately reviewed"):
                    manage_moodle_courses.primary_tutorial_batch_scope(
                        planpath, root, [chapterid + "=html"], "http://localhost", 4, False)

    def test_primary_tutorial_batch_populates_reviewed_empty_shell(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            operation = next(item for item in plan["operations"] if item.get("kind") == "tutorial-resource")
            operation.update(action="fill-empty-shell", resolved_id=55, candidate_ids=[55])
            plan.pop("planhash")
            plan["planhash"] = hashlib.sha256(json.dumps(
                plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            common = ["--url", "http://localhost", "primary-tutorial-batch", "--course-id", "4",
                      "--plan", str(planpath), "--artifact-root", str(root), "--items", chapterid + "=html"]
            with patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
                review_path = root / "review.json"
                manage_moodle_courses.main(common + ["--output", str(review_path)])
                review = json.loads(review_path.read_text())
                def response(function, **kwargs):
                    return {"dryrun": kwargs["dryrun"], "planhash": "e" * 64, "courseid": 4,
                            "chaptercmid": 12, "resourcecmid": 55, "action": "fill",
                            "role": kwargs["role"], "sha256": kwargs["sha256"]}
                client.return_value.call.side_effect = response
                journal = root / "journal.jsonl"
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(journal)])
                self.assertEqual([True, False], [call.kwargs["dryrun"]
                                                 for call in client.return_value.call.call_args_list])
                self.assertEqual(["start", "pending", "completed", "complete"],
                                 [json.loads(line)["event"] for line in journal.read_text().splitlines()])

    def test_primary_tutorial_apply_rejects_a_mismatched_response_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, _, chapterid = self.primary_content_files(temp)
            source = manage_moodle_courses.primary_tutorial_source(
                planpath, root, chapterid, "html", "http://localhost", 4, False)
            result = {"dryrun": False, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                      "resourcecmid": 40, "action": "create", "role": "html",
                      "sha256": source["parameters"]["sha256"]}
            with self.assertRaisesRegex(ApiError, "invalid primary tutorial"):
                manage_moodle_courses.validate_primary_resource(result, False, source, "f" * 64)

    def test_primary_tutorial_rejects_changed_asset_and_unapproved_shared_parent(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            with self.assertRaisesRegex(ApiError, "requires --approve-shared-parent"):
                plan["chapters"][0]["chapters"][0]["chapter_action"] = "review-shared-chapter-reuse"
                plan["target"]["idnumber"] = "bosonance:automation:shared-bank-pilot"
                plan["operations"][0]["identity_candidates"][0]["idnumber"] = "bcm:shared-chapter:" + chapterid
                plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                    manage_moodle_courses.json.dumps(
                        {key: value for key, value in plan.items() if key != "planhash"},
                        sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                planpath.write_text(manage_moodle_courses.json.dumps(plan))
                manage_moodle_courses.primary_tutorial_source(
                    planpath, root, chapterid, "html", "http://localhost", 4, False)
            plan["chapters"][0]["chapters"][0]["chapter_action"] = "keep-verified-managed"
            plan["target"]["idnumber"] = "bcm:course:" + manage_moodle_courses.hashlib.sha256(
                b"neet-ug:ncert:class11:english").hexdigest()[:32]
            plan["operations"][0]["identity_candidates"][0]["idnumber"] = (
                "bcm:chapter:" + manage_moodle_courses.hashlib.sha256(
                    (chapterid + ":english").encode()).hexdigest()[:32])
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                manage_moodle_courses.json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(manage_moodle_courses.json.dumps(plan))
            tutorial = root / plan["operations"][1]["asset"]["path"]
            tutorial.write_text("<html>Changed</html>")
            with self.assertRaisesRegex(ApiError, "changed since planning"):
                manage_moodle_courses.primary_tutorial_source(
                    planpath, root, chapterid, "html", "http://localhost", 4, False)

    def test_primary_content_rejects_oversized_sources_before_reading_them(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, _, plan, chapterid = self.primary_content_files(temp)
            tutorial = root / plan["operations"][1]["asset"]["path"]
            with tutorial.open("wb") as stream:
                stream.truncate(5 * 1024 * 1024 + 1)
            with patch.object(Path, "read_bytes", side_effect=AssertionError("oversized file was read")):
                with self.assertRaisesRegex(ApiError, "missing or oversized"):
                    manage_moodle_courses.primary_tutorial_source(
                        planpath, root, chapterid, "html", "http://localhost", 4, False)
            with (root / "keph103.xml").open("wb") as stream:
                stream.truncate(10 * 1024 * 1024 + 1)
            with patch.object(Path, "read_bytes", side_effect=AssertionError("oversized file was read")):
                with self.assertRaisesRegex(ApiError, "missing, oversized, or changed"):
                    manage_moodle_courses.primary_quiz_source(
                        planpath, [importpath], root, chapterid, "http://localhost", 4, 16, False, False)

    def test_primary_content_accepts_owned_parent_but_rejects_cross_course_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, _, _, plan, chapterid = self.primary_content_files(temp)
            plan["operations"][1]["action"] = "create-proposed"
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                manage_moodle_courses.json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(manage_moodle_courses.json.dumps(plan))
            source = manage_moodle_courses.primary_tutorial_source(
                planpath, root, chapterid, "html", "http://localhost", 4, False)
            self.assertEqual("create", source["expected_action"])
            plan["operations"][0]["identity_candidates"][0]["idnumber"] = "bcm:shared-chapter:" + chapterid
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                manage_moodle_courses.json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(manage_moodle_courses.json.dumps(plan))
            with self.assertRaisesRegex(ApiError, "expected managed chapter identity"):
                manage_moodle_courses.primary_tutorial_source(
                    planpath, root, chapterid, "html", "http://localhost", 4, False)

    def test_primary_content_resolves_bilingual_class12_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, report, plan, old_chapter = self.primary_content_files(temp)
            course_id = "neet-ug:ncert:class12:english+bengali"
            chapter_id = "neet-ug:ncert:class12:physics:leph101"
            module_hash = hashlib.sha256((chapter_id + ":english+bengali").encode()).hexdigest()[:32]
            plan["course_identity"] = course_id
            plan["target"]["idnumber"] = "bcm:course:" + hashlib.sha256(course_id.encode()).hexdigest()[:32]
            plan["chapters"][0]["chapters"][0]["chapter_id"] = chapter_id
            for operation in plan["operations"]:
                operation["source_chapter_id"] = chapter_id
            parent, tutorial, quiz = plan["operations"]
            parent["identity"] = "bcm:chapter:" + module_hash
            parent["identity_candidates"][0]["idnumber"] = parent["identity"]
            tutorial["parent_identity"] = parent["identity"]
            quiz["parent_identity"] = parent["identity"]
            tutorial["action"] = "create-proposed"
            tutorial["identity"] = "bcm:tutorial:" + hashlib.sha256(
                (chapter_id + ":english+bengali:html").encode()).hexdigest()[:32]
            tutorial_path = Path("neet-ug/ncert/class12/physics/leph1dd/leph101/"
                                 "leph101_neet_ug_english_bengali.html")
            source = root / tutorial_path
            source.parent.mkdir(parents=True)
            source.write_bytes(b"<html>Verified</html>")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            tutorial["asset"].update(path=tutorial_path.as_posix(), expected_sha256=digest, actual_sha256=digest)
            quiz["identity"] = "bcm:quiz:" + module_hash
            category = "$module$/top/chapterwise-question-bank/neet-ug/ncert/class12/physics/leph1dd/leph101/english_bengali"
            xml = ("<quiz><question type=\"category\"><category><text>" + category +
                   "</text></category></question><question type=\"multichoice\"><defaultgrade>4</defaultgrade>"
                   "</question></quiz>").encode()
            (root / "keph103.xml").write_bytes(xml)
            digest = hashlib.sha256(xml).hexdigest()
            quiz["question_files"][0]["expected_sha256"] = digest
            report["sha256"] = digest
            report["categories"][0]["path"] = category
            importpath.write_text(json.dumps(report), encoding="utf-8")
            plan["planhash"] = hashlib.sha256(json.dumps(
                {key: value for key, value in plan.items() if key != "planhash"},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan), encoding="utf-8")

            tutorial_source = manage_moodle_courses.primary_tutorial_source(
                planpath, root, chapter_id, "html", "http://localhost", 4, False)
            self.assertEqual(tutorial["identity"], tutorial_source["parameters"]["idnumber"])
            quiz_source = manage_moodle_courses.primary_quiz_source(
                planpath, [importpath], root, chapter_id, "http://localhost", 4, 16, False, False)
            self.assertEqual(category.removeprefix("$module$/top/"), quiz_source["parameters"]["categorypath"])
            with self.assertRaisesRegex(ApiError, "does not belong"):
                manage_moodle_courses.primary_tutorial_source(
                    planpath, root, old_chapter, "html", "http://localhost", 4, False)

    def primary_quiz_result(self, action="create", quizcmid=0):
        return {
            "dryrun": True, "planhash": "b" * 64, "quizcmid": quizcmid, "action": action,
            "questioncount": 1, "totalmarks": 4,
            "questions": [{"questionid": 23, "entryid": 24, "version": 1, "qtype": "multichoice",
                           "maxmark": 4, "slot": 1, "slotid": 0}],
        }

    def assessment_files(self, temp):
        root = Path(temp)
        previous = root / "previous"
        mock = root / "mocks"
        paper = previous / "previous-year-question-bank/neet-ug/2026/paper_neet_ug_english.xml"
        paper.parent.mkdir(parents=True)
        mock.mkdir()
        mockfile = mock / "mock.xml"
        def xml(category):
            return (f'<quiz><question type="category"><category><text>$module$/top/{category}</text>'
                    '</category></question><question type="multichoice"><defaultgrade>4</defaultgrade>'
                    '</question></quiz>').encode()
        paper.write_bytes(xml("previous-year-question-bank/neet-ug/2026/paper/english"))
        second_paper = previous / "previous-year-question-bank/neet-ug/2027/paper_neet_ug_english.xml"
        second_paper.parent.mkdir(parents=True)
        second_paper.write_bytes(xml("previous-year-question-bank/neet-ug/2027/paper/english"))
        mockfile.write_bytes(xml("full-length-mock-papers/neet-ug/2027/english/test_001/full_paper"))
        inventory = manage_moodle_courses.assessment_inventory(
            previous, mock, mockfile, "neet-ug:ncert:class12:english")
        inventorypath = root / "inventory.json"
        inventorypath.write_text(json.dumps(inventory))
        asset = inventory["assets"][0]
        report = {"sha256": asset["expected_sha256"], "importid": 18, "contextid": 16,
                  "questioncount": 1, "duplicateoverride": False,
                  "categories": [{"path": "$module$/top/" + asset["categorypath"], "categoryid": 21}],
                  "questions": [{"index": 1, "questionid": 23, "categoryid": 21, "qtype": "multichoice"}]}
        reportpath = root / "import.json"
        reportpath.write_text(json.dumps(report))
        return inventory, inventorypath, paper, reportpath

    def test_assessment_inventory_and_source_bind_xml_and_audit(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, inventorypath, paper, reportpath = self.assessment_files(temp)
            self.assertEqual(["previous-year", "previous-year", "full-mock"],
                             [item["kind"] for item in inventory["assets"]])
            self.assertEqual(["2026", "2027", "Mock Test 1"],
                             [item["name"] for item in inventory["assets"]])
            asset = inventory["assets"][0]
            source = manage_moodle_courses.assessment_quiz_source(
                inventorypath, asset["identity"], reportpath, 4, 16, 60, 60)
            self.assertEqual(asset["categorypath"], source["parameters"]["categorypath"])
            self.assertEqual([{"questionid": 23, "qtype": "multichoice", "maxmark": 4}], source["expected_questions"])
            with self.assertRaisesRegex(ApiError, "timing"):
                manage_moodle_courses.assessment_quiz_source(
                    inventorypath, asset["identity"], reportpath, 4, 16, 0, 60)
            paper.write_bytes(paper.read_bytes().replace(b"grade>4", b"grade>3"))
            with self.assertRaisesRegex(ApiError, "changed"):
                manage_moodle_courses.assessment_quiz_source(
                    inventorypath, asset["identity"], reportpath, 4, 16, 60, 60)

    def test_standalone_assessment_course_keeps_paper_bytes_and_has_its_own_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            old, path, _, audit = self.assessment_files(temp)
            course = "bosonance-course-neet-ug-english-exam-assessments-online"
            root = Path(temp)
            current = manage_moodle_courses.assessment_inventory(
                root / "previous", root / "mocks", root / "mocks/mock.xml", course)
            self.assertEqual(course, current["course_identity"])
            for before, after in zip(old["assets"], current["assets"]):
                self.assertNotEqual(before["identity"], after["identity"])
                self.assertEqual(before["expected_sha256"], after["expected_sha256"])
            path.write_text(json.dumps(current))
            source = manage_moodle_courses.assessment_quiz_source(
                path, current["assets"][0]["identity"], audit, 4, 16, 60, 60)
            self.assertEqual(current["assets"][0]["identity"], source["parameters"]["quizidnumber"])

    def test_previous_year_names_preserve_year_and_phase(self):
        names = manage_moodle_courses.assessment_names
        self.assertEqual("2015 - Phase I",
                         names.previous_year_name("previous-year-question-bank/neet-ug/2015-pi/paper/english"))
        self.assertEqual("2015 - Phase II",
                         names.previous_year_name("previous-year-question-bank/neet-ug/2015-pii/paper/english"))
        self.assertEqual("2020",
                         names.previous_year_name("previous-year-question-bank/neet-ug/2020/date/paper/english"))
        with self.assertRaisesRegex(ValueError, "year"):
            names.previous_year_name("previous-year-question-bank/neet-ug/unknown/paper/english")

    def test_assessment_inventory_rejects_duplicate_previous_year_names(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, _, _, _ = self.assessment_files(temp)
            root = Path(temp)
            extra = root / "previous/previous-year-question-bank/neet-ug/2026/other_neet_ug_english.xml"
            extra.write_text('<quiz><question type="category"><category><text>'
                             '$module$/top/previous-year-question-bank/neet-ug/2026/other/english'
                             '</text></category></question><question type="multichoice"><defaultgrade>4'
                             '</defaultgrade></question></quiz>')
            with self.assertRaisesRegex(ApiError, "names"):
                manage_moodle_courses.assessment_inventory(
                    root / "previous", root / "mocks", [root / "mocks/mock.xml"],
                    inventory["course_identity"])

    def test_assessment_inventory_supports_ordered_distinct_full_mocks(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, inventorypath, _, reportpath = self.assessment_files(temp)
            root = Path(temp)
            first = root / "mocks" / "mock.xml"
            second = root / "mocks" / "mock-2.xml"
            second.write_bytes(first.read_bytes().replace(b"test_001", b"test_002"))
            inventory = manage_moodle_courses.assessment_inventory(
                root / "previous", root / "mocks", [first, second], "neet-ug:ncert:class12:english")
            mocks = [item for item in inventory["assets"] if item["kind"] == "full-mock"]
            self.assertEqual(["Mock Test 1", "Mock Test 2"], [item["name"] for item in mocks])
            self.assertNotEqual(mocks[0]["identity"], mocks[1]["identity"])
            inventorypath.write_text(json.dumps(inventory), encoding="utf-8")
            report = json.loads(reportpath.read_text(encoding="utf-8"))
            report["sha256"] = mocks[1]["expected_sha256"]
            report["categories"][0]["path"] = "$module$/top/" + mocks[1]["categorypath"]
            reportpath.write_text(json.dumps(report), encoding="utf-8")
            source = manage_moodle_courses.assessment_quiz_source(
                inventorypath, mocks[1]["identity"], reportpath, 4, 16, 60, 60)
            self.assertEqual("Mock Test 2", source["parameters"]["quizname"])
            cli_output = root / "cli-inventory.json"
            with patch("builtins.print"):
                manage_moodle_courses.main([
                    "assessment-inventory", "--previous-root", str(root / "previous"),
                    "--mock-root", str(root / "mocks"), "--mock-xml", str(first),
                    "--mock-xml", str(second), "--course-identity", "neet-ug:ncert:class12:english",
                    "--output", str(cli_output),
                ])
            self.assertEqual(inventory, json.loads(cli_output.read_text()))
            with self.assertRaisesRegex(ApiError, "unique"):
                manage_moodle_courses.assessment_inventory(
                    root / "previous", root / "mocks", [first, first], "neet-ug:ncert:class12:english")

    def test_assessment_inventory_selects_exam_and_language_and_binds_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            neet, _, _, _ = self.assessment_files(temp)
            root = Path(temp)
            previous = root / "previous"
            mock_root = root / "mocks"
            paper = previous / "previous-year-question-bank/jee-main/2026/paper_jee_main_english_hindi.xml"
            paper.parent.mkdir(parents=True)
            neet_paper = previous / "previous-year-question-bank/neet-ug/2026/paper_neet_ug_english.xml"
            paper.write_bytes(neet_paper.read_bytes()
                              .replace(b"/neet-ug/", b"/jee-main/")
                              .replace(b"/english", b"/english_hindi"))
            wrong_language = paper.with_name("paper_jee_main_english.xml")
            wrong_language.write_bytes(paper.read_bytes().replace(b"english_hindi", b"english"))
            mock = mock_root / "jee.xml"
            mock.write_bytes((mock_root / "mock.xml").read_bytes()
                             .replace(b"/neet-ug/", b"/jee-main/")
                             .replace(b"/english/", b"/english_hindi/"))
            identity = "jee-main:syllabus:class12:english+hindi"
            inventory = manage_moodle_courses.assessment_inventory(previous, mock_root, [mock], identity)
            self.assertEqual(identity, inventory["course_identity"])
            self.assertEqual([paper.relative_to(previous).as_posix(), "jee.xml"],
                             [item["path"] for item in inventory["assets"]])
            self.assertNotEqual(neet["assets"][0]["identity"], inventory["assets"][0]["identity"])
            alternate = manage_moodle_courses.assessment_inventory(
                previous, mock_root, [mock], "jee-main:other:class12:english+hindi")
            self.assertNotEqual(inventory["assets"][0]["identity"], alternate["assets"][0]["identity"])
            output = root / "inventory-jee.json"
            with patch("builtins.print"):
                manage_moodle_courses.main([
                    "assessment-inventory", "--course-identity", identity,
                    "--previous-root", str(previous), "--mock-root", str(mock_root),
                    "--mock-xml", str(mock), "--output", str(output),
                ])
            self.assertEqual(inventory, json.loads(output.read_text()))
            results = root / "results"
            results.mkdir()
            batches, mapping = manage_moodle_courses.import_manifests(
                None, output, "previous-year", previous, results)
            self.assertEqual(inventory["assets"][0]["expected_sha256"], batches[0][0]["sha256"])
            self.assertEqual(inventory["assets"][0]["identity"], mapping[0]["identity"])
            tampered = copy.deepcopy(inventory)
            tampered["course_identity"] = "jee-main:other:class12:english+hindi"
            tampered.pop("inventoryhash")
            tampered["inventoryhash"] = hashlib.sha256(json.dumps(
                tampered, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            tampered_path = root / "tampered.json"
            tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "changed"):
                manage_moodle_courses.import_manifests(None, tampered_path, "previous-year", previous, results)
            with self.assertRaisesRegex(ApiError, "provisioning supports only NEET-UG"):
                manage_moodle_courses.assessment_quiz_source(output, inventory["assets"][0]["identity"],
                                                            root / "import.json", 4, 16, 60, 60)
            with self.assertRaisesRegex(ApiError, "category"):
                manage_moodle_courses.assessment_inventory(
                    previous, mock_root, [mock_root / "mock.xml"], identity)
            with self.assertRaisesRegex(ApiError, "class12"):
                manage_moodle_courses.assessment_inventory(
                    previous, mock_root, [mock], "jee-main:syllabus:class11:english+hindi")

    def test_assessment_quiz_cli_saves_reviewed_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, inventorypath, _, reportpath = self.assessment_files(temp)
            output = Path(temp) / "preview.json"
            with patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
                client.return_value.call.return_value = self.primary_quiz_result()
                manage_moodle_courses.main([
                    "--url", "http://localhost", "assessment-quiz", "--inventory", str(inventorypath),
                    "--identity", inventory["assets"][0]["identity"], "--import-result", str(reportpath),
                    "--course-id", "4", "--bank-context-id", "16", "--seconds-per-question", "60",
                    "--grace-period", "60", "--output", str(output),
                ])
                client.return_value.call.assert_called_once()
            result = json.loads(output.read_text())
            self.assertEqual(inventory["inventoryhash"], result["inventoryhash"])
            self.assertEqual(60, result["parameters"]["graceperiod"])
            self.assertEqual("create", result["result"]["action"])

    def test_assessment_rejects_bilingual_or_wrong_category(self):
        with tempfile.TemporaryDirectory() as temp:
            _, _, paper, _ = self.assessment_files(temp)
            paper.write_bytes(paper.read_bytes().replace(b"/english", b"/english_hindi"))
            with self.assertRaisesRegex(ApiError, "category"):
                manage_moodle_courses.assessment_asset(
                    paper, Path(temp) / "previous", "previous-year", "neet-ug:ncert:class12:english")

    def test_assessment_batch_review_binds_timing_and_imports(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, inventorypath, _, reportpath = self.assessment_files(temp)
            manifest = Path(temp) / "manifest.json"
            manifest.write_text(json.dumps({"items": [{
                "identity": inventory["assets"][0]["identity"], "import_result": str(reportpath),
            }]}))
            scope = manage_moodle_courses.assessment_batch_scope(
                inventorypath, manifest, "http://localhost", 4, 16, 60, 60)
            review = Path(temp) / "review.json"
            review.write_text(json.dumps(scope))
            manage_moodle_courses.verify_batch_review(review, scope, scope["batchhash"])
            changed = manage_moodle_courses.assessment_batch_scope(
                inventorypath, manifest, "http://localhost", 4, 16, 90, 60)
            with self.assertRaises(ApiError):
                manage_moodle_courses.verify_batch_review(review, changed, scope["batchhash"])
            manifest.write_text(json.dumps({"items": [
                {"identity": inventory["assets"][0]["identity"], "import_result": str(reportpath)},
                {"identity": inventory["assets"][0]["identity"], "import_result": str(reportpath)},
            ]}))
            with self.assertRaisesRegex(ApiError, "distinct"):
                manage_moodle_courses.assessment_batch_scope(
                    inventorypath, manifest, "http://localhost", 4, 16, 60, 60)

    def test_import_manifest_builds_batches_and_quiz_mapping_from_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            inventory, inventorypath, paper, _ = self.assessment_files(temp)
            results = Path(temp) / "results"
            results.mkdir()
            batches, mapping = manage_moodle_courses.import_manifests(
                None, inventorypath, "previous-year", Path(temp) / "previous", results)
            self.assertEqual(1, len(batches))
            self.assertEqual(inventory["assets"][0]["expected_sha256"], batches[0][0]["sha256"])
            self.assertEqual(inventory["assets"][0]["identity"], mapping[0]["identity"])
            self.assertEqual(str(results / (batches[0][0]["sha256"] + ".json")), mapping[0]["import_result"])
            paper.write_bytes(paper.read_bytes() + b" ")
            with self.assertRaisesRegex(ApiError, "changed"):
                manage_moodle_courses.import_manifests(
                    None, inventorypath, "previous-year", Path(temp) / "previous", results)

    def test_chapter_import_manifests_support_other_course_variants(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            results = root / "results"
            results.mkdir()
            xml = root / "questions.xml"
            inspection = root / "inspection.json"
            for exam, source, level, language, subject in (
                ("neet-ug", "ncert", 11, ["english"], "chemistry"),
                ("jee-main", "syllabus", 12, ["english", "hindi"], "mathematics"),
            ):
                identity = f"{exam}:{source}:class{level}:" + "+".join(language)
                chapter = f"{exam}:{source}:class{level}:{subject}:chapter-1"
                category = (f"$module$/top/chapterwise-question-bank/{exam}/{source}/class{level}/"
                            f"{subject}/book/chapter-1/" + "_".join(language))
                data = (f'<quiz><question type="category"><category><text>{category}</text>'
                        '</category></question><question type="multichoice"/></quiz>').encode()
                xml.write_bytes(data)
                asset = {"status": "verified", "path": xml.name,
                         "expected_sha256": hashlib.sha256(data).hexdigest(), "question_count": 1}
                report = {"document_type": "moodle-template-inspection", "readonly": True,
                          "course": {"id": identity, "exam": exam, "source_set": source,
                                     "class": level, "languages": language},
                          "chapters": [{"id": chapter, "subject": subject, "question_files": [asset]}]}
                inspection.write_text(json.dumps(report), encoding="utf-8")
                batches, mapping = manage_moodle_courses.import_manifests(
                    inspection, None, "chapter", root, results)
                self.assertEqual(asset["expected_sha256"], batches[0][0]["sha256"])
                self.assertEqual(chapter, mapping[0]["chapter_id"])
                wrong = data.replace(b"/chapter-1/", b"/chapter-2/")
                xml.write_bytes(wrong)
                asset["expected_sha256"] = hashlib.sha256(wrong).hexdigest()
                inspection.write_text(json.dumps(report), encoding="utf-8")
                with self.assertRaisesRegex(ApiError, "Chapter XML category"):
                    manage_moodle_courses.import_manifests(inspection, None, "chapter", root, results)
                xml.write_bytes(data)
                asset["expected_sha256"] = hashlib.sha256(data).hexdigest()
                report["chapters"][0]["id"] = chapter.replace(f"class{level}", "class99")
                inspection.write_text(json.dumps(report), encoding="utf-8")
                with self.assertRaisesRegex(ApiError, "Invalid chapter inspection"):
                    manage_moodle_courses.import_manifests(inspection, None, "chapter", root, results)

    def test_exemplar_import_manifest_requires_neet_course(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            results = root / "results"
            results.mkdir()
            report = {"document_type": "moodle-template-inspection", "readonly": True,
                      "course": {"id": "jee-main:syllabus:class11:english", "exam": "jee-main",
                                 "source_set": "syllabus", "class": 11, "languages": ["english"]},
                      "chapters": [{"id": "jee-main:syllabus:class11:mathematics:chapter-1",
                                    "subject": "mathematics"}]}
            inspection = root / "inspection.json"
            inspection.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "Exemplar imports require a NEET course"):
                manage_moodle_courses.import_manifests(inspection, None, "exemplar", root, results)

    def test_class11_exemplar_import_manifest_requires_verified_mapping(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            results = root / "results"
            results.mkdir()
            xml = root / "exemplar.xml"
            data = (b'<quiz><question type="category"><category><text>'
                    b'$module$/top/ncert-exemplar-question-bank/class11/chemistry/keep501/english</text>'
                    b'</category></question><question type="multichoice"/></quiz>')
            xml.write_bytes(data)
            asset = {"status": "verified", "path": xml.name, "expected_sha256": hashlib.sha256(data).hexdigest(),
                     "question_count": 1, "source_id": "class11:chemistry:keep501"}
            report = {"document_type": "moodle-template-inspection", "readonly": True,
                      "course": {"id": "neet-ug:ncert:class11:english", "exam": "neet-ug",
                                 "source_set": "ncert", "class": 11, "languages": ["english"]},
                      "chapters": [{"id": "neet-ug:ncert:class11:chemistry:kech204", "subject": "chemistry",
                                    "exemplar_quiz": {"mapping_status": "matched", "question_files": [asset]}}]}
            inspection = root / "inspection.json"
            inspection.write_text(json.dumps(report), encoding="utf-8")
            batches, mapping = manage_moodle_courses.import_manifests(inspection, None, "exemplar", root, results)
            self.assertEqual(asset["expected_sha256"], batches[0][0]["sha256"])
            self.assertEqual(report["chapters"][0]["id"], mapping[0]["chapter_id"])
            asset["source_id"] = "class11:chemistry:keep502"
            inspection.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "Exemplar XML category"):
                manage_moodle_courses.import_manifests(inspection, None, "exemplar", root, results)
            asset["source_id"] = "class11:chemistry:keep501"
            report["chapters"][0]["exemplar_quiz"]["mapping_status"] = "unresolved"
            inspection.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "matched chapter association"):
                manage_moodle_courses.import_manifests(inspection, None, "exemplar", root, results)

    def test_primary_quiz_cli_validates_source_and_saves_private_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            root, plan, report, _, _, chapterid = self.primary_content_files(temp)
            output = Path(temp) / "primary-preview.json"
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class, patch("builtins.print"):
                client_class.return_value.call.return_value = self.primary_quiz_result()
                manage_moodle_courses.main([
                    "--url", "http://localhost", "primary-bank-quiz", "--course-id", "4",
                    "--plan", str(plan), "--artifact-root", str(root), "--import-results", str(report),
                    "--bank-context-id", "16", "--chapter-id", chapterid, "--output", str(output),
                ])
            client_class.return_value.call.assert_called_once_with(
                "primary_bank_quiz", courseid=4, chaptercmid=12, chapterid=chapterid, title="Motion",
                quizidnumber="bcm:quiz:" + "a" * 32, quizname="Motion - Chapter Quiz", bankcontextid=16,
                categorypath="chapterwise-question-bank/neet-ug/ncert/class11/physics/keph103/keph103/english",
                imports=[{"importid": 18, "sha256": manage_moodle_courses.json.loads(report.read_text())["sha256"]}],
                dryrun=True, expectedhash="")
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            self.assertEqual(1, manage_moodle_courses.json.loads(output.read_text())["questioncount"])

    def test_exemplar_quiz_uses_reviewed_source_association_and_audited_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, report, plan, chapterid = self.primary_content_files(temp)
            sourceid = "class11:physics:keep302"
            category = "$module$/top/ncert-exemplar-question-bank/class11/physics/keep302/english"
            xmlpath = root / "keph103.xml"
            xml = xmlpath.read_text().replace(report["categories"][0]["path"], category).encode()
            xmlpath.write_bytes(xml)
            digest = manage_moodle_courses.hashlib.sha256(xml).hexdigest()
            report["sha256"] = digest
            report["categories"][0]["path"] = category
            importpath.write_text(json.dumps(report))
            plan["operations"].append({
                "kind": "exemplar-quiz", "source_chapter_id": chapterid, "action": "empty-shell-proposed",
                "parent_cmid": 12, "parent_identity": "bcm:chapter:" + "c" * 32,
                "name": "NCERT Exemplar Mock",
                "identity": "bcm:exemplar-quiz:" + "a" * 32,
                "question_files": [{"status": "verified", "path": "keph103.xml",
                                    "expected_sha256": digest, "question_count": 1, "source_id": sourceid}],
            })
            plan.pop("planhash")
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            source = manage_moodle_courses.primary_quiz_source(
                planpath, [importpath], root, chapterid, "http://localhost", 4, 16, False, False,
                quizkind="exemplar")
            self.assertEqual("exemplar", source["parameters"]["quizkind"])
            self.assertEqual(category.removeprefix("$module$/top/"), source["parameters"]["categorypath"])
            manifest = Path(temp) / "batch.json"
            manifest.write_text(json.dumps({"items": [{"chapter_id": chapterid, "import_results": [str(importpath)]}]}))
            scope = manage_moodle_courses.primary_quiz_batch_scope(
                planpath, manifest, root, "http://localhost", 4, 16, False, False, quizkind="exemplar")
            self.assertEqual("exemplar", scope["operations"][0]["parameters"]["quizkind"])
            plan["operations"][-1]["question_files"][0]["source_id"] = "class11:physics:keep303"
            plan.pop("planhash")
            plan["planhash"] = manage_moodle_courses.hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ApiError, "reviewed source association"):
                manage_moodle_courses.primary_quiz_source(
                    planpath, [importpath], root, chapterid, "http://localhost", 4, 16, False, False,
                    quizkind="exemplar")

    def test_grouped_quiz_sources_use_reviewed_group_parent(self):
        for kind in ("chapter", "pattern", "exemplar"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root, planpath, importpath, report, plan, chapterid = self.primary_content_files(temp)
                plan["layout"] = "chapter-groups"
                chapter = plan["chapters"][0]["chapters"][0]
                chapter.update(chaptercmid=None, chaptersectionid=19)
                groupid = "exemplar" if kind == "exemplar" else "practice"
                group_identity = "bcm:group:" + "e" * 32
                chapter["groups"] = {groupid: {"groupcmid": 88, "identity": group_identity}}
                chapter_identity = "bcm:chapter:" + hashlib.sha256(
                    (chapterid + ":english").encode()).hexdigest()[:32]
                chapterop = {"kind": "chapter-section", "source_chapter_id": chapterid,
                             "resolved_id": 19, "name": "Motion", "identity": chapter_identity}
                groupop = {"kind": "chapter-group-subsection", "source_chapter_id": chapterid,
                           "group_id": groupid, "action": "keep-verified-managed", "resolved_id": 88,
                           "identity": group_identity, "parent_identity": chapter_identity}
                quizop = plan["operations"][-1]
                quizop.update(parent_cmid=88, parent_identity=group_identity)
                question_type = None
                if kind == "pattern":
                    question_type = "standard_mcq"
                    quizop.update(kind="pattern-quiz", question_type=question_type,
                                  identity="bcm:quiz-pattern:" + "a" * 32, name="Standard MCQ")
                elif kind == "exemplar":
                    category = "$module$/top/ncert-exemplar-question-bank/class11/physics/keep302/english"
                    xmlpath = root / "keph103.xml"
                    xml = xmlpath.read_text().replace(report["categories"][0]["path"], category).encode()
                    xmlpath.write_bytes(xml)
                    digest = hashlib.sha256(xml).hexdigest()
                    report["sha256"] = digest
                    report["categories"][0]["path"] = category
                    importpath.write_text(json.dumps(report))
                    quizop.update(kind="exemplar-quiz", identity="bcm:exemplar-quiz:" + "a" * 32,
                                  name="NCERT Exemplar Mock")
                    quizop["question_files"][0].update(
                        expected_sha256=digest, source_id="class11:physics:keep302")
                plan["operations"] = [chapterop, groupop, quizop]
                plan.pop("planhash")
                plan["planhash"] = hashlib.sha256(json.dumps(
                    plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                planpath.write_text(json.dumps(plan))
                source = manage_moodle_courses.primary_quiz_source(
                    planpath, [importpath], root, chapterid, "http://localhost", 4, 16, False, False,
                    quizkind=kind, question_type=question_type)
                self.assertEqual(88, source["parameters"]["chaptercmid"])

    def test_primary_quiz_batch_binds_imports_and_stops_on_quiz_identity_drift(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, report, plan, chapterid = self.primary_content_files(temp)
            manifest = Path(temp) / "manifest.json"
            manifest.write_text(json.dumps({"items": [{"chapter_id": chapterid,
                                                        "import_results": [str(importpath)]}]}))
            common = ["--url", "http://localhost", "primary-quiz-batch", "--course-id", "4",
                      "--plan", str(planpath), "--artifact-root", str(root), "--manifest", str(manifest),
                      "--bank-context-id", "16"]
            with patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
                review_path = Path(temp) / "review.json"
                manage_moodle_courses.main(common + ["--output", str(review_path)])
                review = json.loads(review_path.read_text())
                self.assertEqual(4.0, review["operations"][0]["expected_questions"][0]["maxmark"])
                client.return_value.call.assert_not_called()
                drift = True
                def response(function, **kwargs):
                    if kwargs["dryrun"]:
                        return self.primary_quiz_result(action="populate" if drift else "create",
                                                        quizcmid=44 if drift else 0)
                    result = self.primary_quiz_result(action="populate", quizcmid=40)
                    result["dryrun"] = False
                    result["questions"][0]["slotid"] = 41
                    return result
                client.return_value.call.side_effect = response
                journal = Path(temp) / "partial.jsonl"
                with self.assertRaisesRegex(ApiError, "quiz identity differs"):
                    manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                        "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                        "--output", str(journal)])
                self.assertEqual(["start", "pending"],
                                 [json.loads(line)["event"] for line in journal.read_text().splitlines()])
                self.assertEqual(1, client.return_value.call.call_count)
                drift = False
                journal = Path(temp) / "complete.jsonl"
                manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                    "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                    "--output", str(journal)])
                self.assertEqual(["start", "pending", "completed", "complete"],
                                 [json.loads(line)["event"] for line in journal.read_text().splitlines()])
                report["importid"] = 19
                importpath.write_text(json.dumps(report))
                before = client.return_value.call.call_count
                with self.assertRaisesRegex(ApiError, "exact reviewed scope"):
                    manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                        "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                        "--output", str(Path(temp) / "changed.jsonl")])
                self.assertEqual(before, client.return_value.call.call_count)
                quiz = plan["operations"][2]
                quiz.update(action="review-existing", resolved_id=40)
                plan["planhash"] = hashlib.sha256(json.dumps(
                    {key: value for key, value in plan.items() if key != "planhash"},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                planpath.write_text(json.dumps(plan))
                with self.assertRaisesRegex(ApiError, "requires --approve-existing-quiz"):
                    manage_moodle_courses.primary_quiz_batch_scope(
                        planpath, manifest, root, "http://localhost", 4, 16, False, False)

    def test_primary_quiz_batch_stops_after_first_success(self):
        with tempfile.TemporaryDirectory() as temp:
            root, planpath, importpath, report, plan, first_id = self.primary_content_files(temp)
            second_id = first_id.replace("keph103", "keph104")
            second_chapter = copy.deepcopy(plan["chapters"][0]["chapters"][0])
            second_chapter.update(chapter_id=second_id, title="Forces", chaptercmid=13, sectionid=4)
            plan["chapters"][0]["chapters"].append(second_chapter)
            parent = copy.deepcopy(plan["operations"][0])
            chapter_identity = "bcm:chapter:" + hashlib.sha256(
                (second_id + ":english").encode()).hexdigest()[:32]
            parent.update(source_chapter_id=second_id, name="Forces", identity=chapter_identity,
                          resolved_id=13, child_section_id=4,
                          identity_candidates=[{"cmid": 13, "idnumber": chapter_identity, "child_section_id": 4}])
            quiz = copy.deepcopy(plan["operations"][2])
            quiz.update(source_chapter_id=second_id, parent_cmid=13, name="Forces - Chapter Quiz",
                        parent_identity=chapter_identity, identity="bcm:quiz:" + "f" * 32)
            category = report["categories"][0]["path"].replace("keph103", "keph104")
            content = ("<quiz><question type=\"category\"><category><text>" + category +
                       "</text></category></question><question type=\"multichoice\"><defaultgrade>4</defaultgrade>"
                       "</question></quiz>").encode()
            (root / "keph104.xml").write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            quiz["question_files"][0].update(path="keph104.xml", expected_sha256=digest)
            plan["operations"].extend([parent, quiz])
            plan["planhash"] = hashlib.sha256(json.dumps(
                {key: value for key, value in plan.items() if key != "planhash"},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            planpath.write_text(json.dumps(plan))
            second_report = copy.deepcopy(report)
            second_report.update(sha256=digest, importid=19)
            second_report["categories"][0]["path"] = category
            second_report["questions"][0]["questionid"] = 25
            second_path = Path(temp) / "second-import.json"
            second_path.write_text(json.dumps(second_report))
            manifest = Path(temp) / "manifest.json"
            manifest.write_text(json.dumps({"items": [
                {"chapter_id": first_id, "import_results": [str(importpath)]},
                {"chapter_id": second_id, "import_results": [str(second_path)]}]}))
            common = ["--url", "http://localhost", "primary-quiz-batch", "--course-id", "4",
                      "--plan", str(planpath), "--artifact-root", str(root), "--manifest", str(manifest),
                      "--bank-context-id", "16"]
            with patch.object(manage_moodle_courses, "MoodleClient") as client, patch("builtins.print"):
                review_path = Path(temp) / "review.json"
                manage_moodle_courses.main(common + ["--output", str(review_path)])
                review = json.loads(review_path.read_text())
                def response(function, **kwargs):
                    second = kwargs["chapterid"] == second_id
                    result = self.primary_quiz_result(
                        action="populate" if second or not kwargs["dryrun"] else "create",
                        quizcmid=44 if second else 40 if not kwargs["dryrun"] else 0)
                    result["questions"][0]["questionid"] = 25 if second else 23
                    result["dryrun"] = kwargs["dryrun"]
                    if not kwargs["dryrun"]:
                        result["questions"][0]["slotid"] = 41
                    return result
                client.return_value.call.side_effect = response
                journal = Path(temp) / "partial.jsonl"
                with self.assertRaisesRegex(ApiError, "quiz identity differs"):
                    manage_moodle_courses.main(common + ["--apply", "--review", str(review_path),
                        "--expected-plan", review["batchhash"], "--backup-confirmed", "--exclusive",
                        "--output", str(journal)])
                self.assertEqual(["start", "pending", "completed", "pending"],
                                 [json.loads(line)["event"] for line in journal.read_text().splitlines()])
                self.assertEqual(3, client.return_value.call.call_count)

    def test_primary_quiz_source_rejects_stale_source_and_wrong_audit_bindings(self):
        for field, value in (("contextid", 99), ("sha256", "c" * 64)):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                root, plan, importpath, report, _, chapterid = self.primary_content_files(temp)
                report[field] = value
                importpath.write_text(manage_moodle_courses.json.dumps(report))
                with self.assertRaises(ApiError):
                    manage_moodle_courses.primary_quiz_source(
                        plan, [importpath], root, chapterid, "http://localhost", 4, 16, False, False)
        with tempfile.TemporaryDirectory() as temp:
            root, plan, importpath, report, _, chapterid = self.primary_content_files(temp)
            report["categories"][0]["path"] = "$module$/top/wrong"
            importpath.write_text(manage_moodle_courses.json.dumps(report))
            with self.assertRaisesRegex(ApiError, "Import result does not verify"):
                manage_moodle_courses.primary_quiz_source(
                    plan, [importpath], root, chapterid, "http://localhost", 4, 16, False, False)
            report["categories"][0]["path"] = "$module$/top/chapterwise-question-bank/neet-ug/ncert/class11/physics/keph103/keph103/english"
            importpath.write_text(manage_moodle_courses.json.dumps(report))
            (root / "keph103.xml").write_text("<quiz/>")
            with self.assertRaisesRegex(ApiError, "missing, oversized, or changed"):
                manage_moodle_courses.primary_quiz_source(
                    plan, [importpath], root, chapterid, "http://localhost", 4, 16, False, False)

    def test_primary_quiz_result_must_match_source_identity_and_grades(self):
        expected = [{"questionid": 23, "qtype": "multichoice", "maxmark": 4.0}]
        result = self.primary_quiz_result()
        self.assertIs(manage_moodle_courses.validate_primary_quiz(result, True, expected), result)
        for mutate in (
            lambda value: value["questions"][0].update(questionid=25),
            lambda value: value["questions"][0].update(maxmark=5),
            lambda value: value["questions"][0].update(qtype="numerical"),
        ):
            result = self.primary_quiz_result()
            mutate(result)
            with self.assertRaisesRegex(ApiError, "differs from audited source"):
                manage_moodle_courses.validate_primary_quiz(result, True, expected)
        with self.assertRaisesRegex(ApiError, "invalid primary quiz"):
            manage_moodle_courses.validate_primary_quiz(self.primary_quiz_result(action="populate"), True, expected)
        applied = self.primary_quiz_result(action="populate", quizcmid=30)
        applied["dryrun"] = False
        applied["questions"][0]["slotid"] = 31
        with self.assertRaisesRegex(ApiError, "invalid primary quiz"):
            manage_moodle_courses.validate_primary_quiz(applied, False, expected, "c" * 64)

    def test_assessment_rename_preview_requires_existing_slots_and_explicit_mode(self):
        expected = [{"questionid": 23, "qtype": "multichoice", "maxmark": 4.0}]
        result = self.primary_quiz_result(action="rename", quizcmid=30)
        result["questions"][0]["slotid"] = 31
        self.assertIs(result, manage_moodle_courses.validate_primary_quiz(
            result, True, expected, allow_rename=True))
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_primary_quiz(result, True, expected)
        result["questions"][0]["slotid"] = 0
        with self.assertRaises(ApiError):
            manage_moodle_courses.validate_primary_quiz(result, True, expected, allow_rename=True)

    def test_assessment_transport_passes_expected_legacy_name(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("assessment_quiz", dryrun=True, expectedoldname="Year 1")
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["Year 1"], fields["expectedoldname"])

    def test_primary_chapter_transport_encodes_preceding_order(self):
        client = MoodleClient("http://localhost", "test-token")
        previous = ["bcm:chapter:" + "a" * 32, "bcm:chapter:" + "b" * 32]
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("primary_chapter", previouschapters=previous)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual([previous[0]], fields["previouschapters[0]"])
        self.assertEqual([previous[1]], fields["previouschapters[1]"])

    def test_primary_quiz_transport_encodes_nested_import_records(self):
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("primary_bank_quiz", imports=[{"importid": 18, "sha256": "a" * 64}], dryrun=True)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["18"], fields["imports[0][importid]"])
        self.assertEqual(["a" * 64], fields["imports[0][sha256]"])

    def test_primary_tutorial_transport_encodes_base64_and_allows_remote_preview(self):
        client = MoodleClient("http://localhost", "test-token")
        parameters = {"courseid": 4, "chaptercmid": 12, "chapterid": "chapter", "chaptertitle": "Motion",
                      "role": "html", "idnumber": "bcm:tutorial:" + "d" * 32, "filename": "motion.html",
                      "contentbase64": "PGh0bWw+PC9odG1sPg==", "sha256": "a" * 64, "dryrun": True}
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("primary_tutorial_resource", **parameters)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["PGh0bWw+PC9odG1sPg=="], fields["contentbase64"])
        self.assertEqual(["1"], fields["dryrun"])
        remote = MoodleClient("https://bosonance.com", "test-token")
        with patch.object(remote.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            self.assertEqual({}, remote.call("primary_tutorial_resource", **parameters))
            request.assert_called_once()
        with patch.dict("os.environ", {}, clear=True), patch.object(remote.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                remote.call("primary_tutorial_resource", **{**parameters, "dryrun": False})
            request.assert_not_called()

    def test_primary_tutorial_delete_transport_requires_remote_allowlist(self):
        parameters = {
            "courseid": 4, "chaptercmid": 12, "chapterid": "chapter", "resourcecmid": 40,
            "idnumber": "bcm:tutorial:" + "d" * 32, "expectedsha256": "a" * 64,
            "dryrun": False, "expectedhash": "b" * 64, "allowdelete": True,
        }
        client = MoodleClient("http://localhost", "test-token")
        with patch.object(client.opener, "open", return_value=io.BytesIO(b"{}")) as request:
            client.call("primary_tutorial_resource_delete", **parameters)
        fields = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(["40"], fields["resourcecmid"])
        self.assertEqual(["1"], fields["allowdelete"])
        remote = MoodleClient("https://bosonance.com", "test-token")
        with patch.object(remote.opener, "open") as request:
            with self.assertRaisesRegex(ApiError, "MOODLE_WRITE_HOSTS"):
                remote.call("primary_tutorial_resource_delete", **parameters)
            request.assert_not_called()

    def test_primary_tutorial_delete_cli_requires_separate_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "delete-preview.json"
            args = [
                "--url", "http://localhost", "prune-primary-tutorial-resource", "--course-id", "4",
                "--chapter-cmid", "12", "--chapter-id", "neet-ug:ncert:class11:physics:keph101",
                "--resource-cmid", "40", "--idnumber", "bcm:tutorial:" + "d" * 32,
                "--expected-sha256", "a" * 64, "--output", str(output),
            ]
            response = {
                "dryrun": True, "planhash": "e" * 64, "courseid": 4, "chaptercmid": 12,
                "resourcecmid": 40, "idnumber": "bcm:tutorial:" + "d" * 32,
                "action": "delete", "sha256": "a" * 64,
            }
            source = {"parameters": {"courseid": 4, "chaptercmid": 12, "resourcecmid": 40,
                                     "idnumber": response["idnumber"], "expectedsha256": response["sha256"]}}
            with self.assertRaisesRegex(ApiError, "invalid primary tutorial deletion"):
                manage_moodle_courses.validate_primary_resource_delete(
                    {**response, "dryrun": False}, False, source, "f" * 64)
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class, patch("builtins.print"):
                client_class.return_value.call.return_value = response
                manage_moodle_courses.main(args)
                self.assertFalse(client_class.return_value.call.call_args.kwargs["allowdelete"])
                with self.assertRaises(SystemExit):
                    manage_moodle_courses.main([
                        *args[:-2], "--apply", "--expected-plan", "f" * 64, "--backup-confirmed",
                        "--exclusive", "--output", str(Path(temp) / "unapproved-delete.json"),
                    ])
                client_class.return_value.call.assert_called_once()
                client_class.return_value.call.return_value = {**response, "dryrun": False}
                manage_moodle_courses.main([
                    *args[:-2], "--apply", "--expected-plan", "e" * 64, "--backup-confirmed",
                    "--exclusive", "--approve-delete", "--output", str(Path(temp) / "delete.json"),
                ])
                self.assertTrue(client_class.return_value.call.call_args.kwargs["allowdelete"])

    def test_primary_quiz_existing_output_blocks_request(self):
        with tempfile.TemporaryDirectory() as temp:
            root, plan, importpath, _, _, chapterid = self.primary_content_files(temp)
            with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
                with self.assertRaises(ApiError):
                    manage_moodle_courses.main([
                        "--url", "http://localhost", "primary-bank-quiz", "--course-id", "4",
                        "--plan", str(plan), "--artifact-root", str(root), "--import-results", str(importpath),
                        "--bank-context-id", "16", "--chapter-id", chapterid, "--output", str(importpath),
                    ])
                client_class.return_value.call.assert_not_called()

    def catalog(self):
        return {
            "categories": [{
                "id": 2, "parent": 0, "name": "NEET-UG", "idnumber": "neet",
                "visible": 1, "depth": 1, "path": "/2",
            }],
            "courses": [{
                "id": 10, "categoryid": 2, "fullname": "NEET Class 12 English",
                "shortname": "neet-c12-en", "idnumber": "neet-c12-en",
                "visible": 1, "lang": "en",
            }],
        }

    def test_validate_catalog_accepts_expected_inventory_shape(self):
        result = manage_moodle_courses.validate_catalog(self.catalog())
        self.assertEqual(10, result["courses"][0]["id"])

    def test_validate_catalog_rejects_duplicate_course_ids(self):
        result = self.catalog()
        result["courses"].append(dict(result["courses"][0]))
        with self.assertRaisesRegex(ApiError, "duplicate"):
            manage_moodle_courses.validate_catalog(result)

    def test_validate_catalog_rejects_unexpected_fields(self):
        result = self.catalog()
        result["categories"][0]["summary"] = "unexpected"
        with self.assertRaisesRegex(ApiError, "invalid categories record"):
            manage_moodle_courses.validate_catalog(result)

    def test_http_is_allowed_only_for_loopback(self):
        client = MoodleClient("http://localhost", "test-token")
        self.assertEqual("http://localhost/webservice/rest/server.php", client.endpoint)
        with self.assertRaisesRegex(ApiError, "Use HTTPS"):
            MoodleClient("http://bosonance.com", "test-token")

    def test_cli_lists_inventory_without_write_commands(self):
        with patch.object(manage_moodle_courses, "MoodleClient") as client_class:
            client_class.return_value.call.return_value = self.catalog()
            with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}):
                with patch("builtins.print") as print_mock:
                    manage_moodle_courses.main(["--url", "http://localhost", "list", "--kind", "courses"])
        client_class.return_value.call.assert_called_once_with("list_catalog")
        rendered = " ".join(str(call.args[0]) for call in print_mock.call_args_list)
        self.assertIn("neet-c12-en", rendered)

    def catalog_entity_result(self, dryrun=True):
        return {
            "dryrun": dryrun, "planhash": "e" * 64, "entitytype": "category",
            "operation": "create", "entityid": 0 if dryrun else 17, "action": "create",
            "fieldsjson": '{"name":"Test category"}',
            "snapshotjson": '{"record":{"name":"Test category"}}',
            "requiresacknowledgement": False, "modulecount": 0, "enrolmentcount": 0, "attemptcount": 0,
        }

    def test_catalog_entity_cli_applies_only_after_fresh_preview(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            fields = Path(temp) / "fields.json"
            fields.write_text('{"name":"Test category"}', encoding="utf-8")
            output = Path(temp) / "result.json"
            client.return_value.call.side_effect = [
                self.catalog_entity_result(), self.catalog_entity_result(dryrun=False),
            ]
            manage_moodle_courses.main([
                "--url", "http://localhost", "catalog-entity",
                "--entity-type", "category", "--operation", "create",
                "--fields-file", str(fields), "--apply", "--expected-plan", "e" * 64,
                "--confirm", "--backup-confirmed", "--exclusive", "--output", str(output),
            ])
            self.assertEqual(2, client.return_value.call.call_count)
            self.assertEqual("catalog_entity_manage", client.return_value.call.call_args_list[0].args[0])
            self.assertEqual({
                "entitytype": "category", "operation": "create", "entityid": 0,
                "expectedname": "", "expectedidnumber": "", "fieldsjson": '{"name":"Test category"}',
                "allowpopulated": False, "allowunmanaged": False, "dryrun": True,
                "expectedhash": "", "confirm": False,
            }, client.return_value.call.call_args_list[0].kwargs)
            self.assertEqual("e" * 64, client.return_value.call.call_args_list[1].kwargs["expectedhash"])
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertFalse(report["readonly"])
            self.assertEqual(17, report["result"]["entityid"])
            self.assertEqual(0o600, output.stat().st_mode & 0o777)

    def test_catalog_entity_cli_rejects_duplicate_field_keys(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client:
            fields = Path(temp) / "fields.json"
            fields.write_text('{"name":"First","name":"Second"}', encoding="utf-8")
            with self.assertRaisesRegex(ApiError, "duplicate JSON key"):
                manage_moodle_courses.main([
                    "--url", "http://localhost", "catalog-entity",
                    "--entity-type", "category", "--operation", "create",
                    "--fields-file", str(fields), "--output", str(Path(temp) / "result.json"),
                ])
            client.return_value.call.assert_not_called()

    def test_catalog_entity_cli_inspects_one_exact_course(self):
        response = {
            "entitytype": "course", "entityid": 42,
            "snapshotjson": '{"record":{"fullname":"Exact course"},"customfields":{}}',
        }
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(manage_moodle_courses, "MoodleClient") as client, \
                patch("builtins.print"):
            output = Path(temp) / "snapshot.json"
            client.return_value.call.return_value = response
            manage_moodle_courses.main([
                "--url", "http://localhost", "catalog-entity",
                "--entity-type", "course", "--operation", "inspect", "--entity-id", "42",
                "--output", str(output),
            ])
            client.return_value.call.assert_called_once_with(
                "catalog_entity_snapshot", entitytype="course", entityid=42)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertTrue(report["readonly"])
            self.assertEqual(response, report["result"])

    def test_catalog_entity_result_binds_entity_and_plan(self):
        parameters = {
            "entitytype": "category", "operation": "create", "entityid": 0,
            "expectedname": "", "expectedidnumber": "", "fieldsjson": '{"name":"Test category"}',
            "allowpopulated": False, "allowunmanaged": False,
        }
        preview = self.catalog_entity_result()
        self.assertIs(preview, manage_moodle_courses.validate_catalog_entity_result(
            preview, True, parameters))
        applied = self.catalog_entity_result(dryrun=False)
        self.assertIs(applied, manage_moodle_courses.validate_catalog_entity_result(
            applied, False, parameters, "e" * 64))
        with self.assertRaisesRegex(ApiError, "reviewed plan hash"):
            manage_moodle_courses.validate_catalog_entity_result(applied, False, parameters, "f" * 64)


if __name__ == "__main__":
    unittest.main()
