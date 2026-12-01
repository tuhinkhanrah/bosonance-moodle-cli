import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("course_workflow", ROOT / "scripts/course-lifecycle-manager/course-workflow.py")
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


class FakeCommands:
    def __init__(self):
        self.fail_on = None
        self.fail_tutorial_after_one = False
        self.fail_import_after_one = False
        self.applies = []
        self.inspection = {
            "course": {"id": "neet-ug:ncert:class11:english", "idnumber": "bcm:course:test", "class": 11},
            "chapters": [{"id": "neet-ug:ncert:class11:biology:kebo101", "placeholder": False,
                          "tutorials": [{"role": "html", "status": "verified"},
                                        {"role": "pdf", "status": "verified"}],
                          "question_files": [{"status": "verified"}], "missing_question_files": [],
                          "exemplar_quiz": {"mapping_status": "matched",
                                            "question_files": [{"status": "verified"}]}}],
            "desired_structure": {"assessment_sections": []}, "issues": ["unverified-source"],
        }

    def __call__(self, script, url, arguments, qbank=False):
        arguments = list(map(str, arguments))
        command = arguments[0]
        if command == "import-batch" and "--apply" in arguments and self.fail_import_after_one:
            output = Path(arguments[arguments.index("--output") + 1])
            manifest = Path(arguments[arguments.index("--manifest") + 1])
            items = json.loads(manifest.read_text(encoding="utf-8"))["items"]
            first, second = [item["sha256"] for item in items]
            result_dir = Path(arguments[arguments.index("--result-dir") + 1])
            result = {"sha256": first, "importid": 101}
            workflow.write_json(result_dir / f"{first}.json", result)
            (result_dir / f"{second}.json").touch()
            for event in ({"event": "start"}, {"event": "pending", "sha256": first},
                          {"event": "completed", "sha256": first, "result": result},
                          {"event": "pending", "sha256": second}):
                workflow.append_event(output, event)
            raise workflow.WorkflowError("simulated partial import batch")
        if command == "primary-tutorial-batch" and "--apply" in arguments and self.fail_tutorial_after_one:
            output = Path(arguments[arguments.index("--output") + 1])
            items = arguments[arguments.index("--items") + 1:arguments.index("--apply")]
            first, second = [item.rsplit("=", 1) for item in items]
            for event in ({"event": "start"}, {"event": "pending", "chapterid": first[0], "role": first[1]},
                          {"event": "completed", "chapterid": first[0], "role": first[1], "result": {}},
                          {"event": "pending", "chapterid": second[0], "role": second[1]}):
                workflow.append_event(output, event)
            raise workflow.WorkflowError("simulated partial tutorial batch")
        if self.fail_on == command and "--apply" in arguments:
            raise workflow.WorkflowError("simulated interrupted request")
        if "--apply" in arguments:
            self.applies.append(command)
        if command == "prepare-import-batches":
            directory = Path(arguments[arguments.index("--output-dir") + 1])
            kind = arguments[arguments.index("--kind") + 1]
            items = [{"path": "source.xml", "sha256": "a" * 64}]
            if kind == "chapter":
                items.append({"path": "second.xml", "sha256": "b" * 64})
            workflow.write_json(directory / f"{kind}-import-001.json", {"items": items})
            item = ({"identity": f"assessment-{kind}", "import_result": f"/{kind}.json"}
                    if kind in ("previous-year", "full-mock") else
                    {"chapter_id": self.inspection["chapters"][0]["id"], "import_results": ["/audit.json"]})
            workflow.write_json(directory / f"{kind}-quiz-imports.json", {"items": [item]})
            return
        if command == "prepare-pattern-quiz-batches":
            directory = Path(arguments[arguments.index("--output-dir") + 1])
            workflow.write_json(directory / "pattern-standard_mcq-001.json", {"items": [{"chapter_id": "c"}]})
            return
        output = Path(arguments[arguments.index("--output") + 1])
        if command == "inspect-template":
            value = self.inspection
        elif command == "inspect-managed":
            value = {"snapshot": {"warnings": [], "course": {
                **self.inspection["course"], "visible": 0,
            }}}
        elif command == "course-shell":
            value = {"result": {"planhash": "1" * 64, "courseid": 42 if "--apply" in arguments else 0,
                                "action": "create"}}
        elif command == "course-structure":
            value = {"result": {"planhash": "2" * 64, "action": "applied" if "--apply" in arguments else "apply",
                                "blockers": []}}
        elif command == "primary-tutorial-batch" and "--apply" not in arguments:
            items = arguments[arguments.index("--items") + 1:arguments.index("--output")]
            value = {"document_type": "moodle-primary-tutorial-batch-review", "batchhash": "3" * 64,
                     "operations": [{"parameters": {"chapterid": item.rsplit("=", 1)[0],
                                                    "role": item.rsplit("=", 1)[1]}} for item in items]}
        elif command == "import-batch" and "--apply" not in arguments:
            manifest = Path(arguments[arguments.index("--manifest") + 1])
            value = {"document_type": "moodle-qbank-import-batch-review", "batchhash": "3" * 64,
                     "items": json.loads(manifest.read_text(encoding="utf-8"))["items"]}
        elif command in ("primary-tutorial-batch", "primary-quiz-batch", "import-batch", "assessment-batch"):
            value = {"batchhash": "3" * 64}
        elif command == "verify-course":
            value = {"document_type": "moodle-course-verification", "readonly": True}
        else:
            value = {"document_type": command}
        workflow.write_json(output, value)


class WorkflowTests(unittest.TestCase):
    def setup_workflow(self, root, fake, extra=()):
        for name in ("template", "structure", "types"):
            (root / name).write_text(name, encoding="utf-8")
        args = ["init", "--workdir", str(root / "work"), "--url", "http://localhost", "--shortname", "test",
                "--template", str(root / "template"), "--structure-template", str(root / "structure"),
                "--mcq-types", str(root / "types"), "--source-root", str(root), "--artifact-root", str(root),
                "--exemplar-source-root", str(root), "--exemplar-artifact-root", str(root),
                "--bank-context-id", "50", "--bank-category-id", "60", "--seconds-per-question", "60",
                "--grace-period", "30", "--approve-existing-quiz"]
        if fake.inspection["course"]["class"] == 12 or fake.inspection["course"].get("role") == "assessment":
            args += ["--previous-root", str(root), "--mock-root", str(root)]
        args += list(extra)
        with patch.object(workflow, "run", side_effect=fake), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, workflow.main(args))
        return root / "work"

    def invoke_next(self, work, extra=()):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = workflow.main(["next", "--workdir", str(work), *extra])
        return status, output.getvalue()

    def test_role_content_workflows_reuse_only_the_exact_catalog_shell(self):
        for role in ("subject", "assessment"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as temp:
                fake = FakeCommands()
                fake.inspection["course"].update(
                    role=role, shortname="test", fullname="Catalog Target",
                    id="bosonance-course-neet-ug-english-exam-assessments-online" if role == "assessment"
                    else "bosonance-course-neet-ug-ncert-class12-biology-english-online",
                    **{"class": None if role == "assessment" else 12})
                if role == "assessment":
                    fake.inspection["chapters"] = []
                    fake.inspection["assessments"] = [{"status": "verified"}]
                    fake.inspection["desired_structure"]["assessment_sections"] = [{"id": "full-length-mock-tests"}]
                work = self.setup_workflow(Path(temp), fake, ("--existing-course-id", "42"))
                with patch.object(workflow, "run", side_effect=fake):
                    for _ in range(20):
                        status, output = self.invoke_next(work)
                        self.assertEqual(0, status, output)
                        if "Workflow verified" in output:
                            break
                        approval = output.split("Approval: ")[1].strip()
                        status, message = self.invoke_next(
                            work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                        self.assertEqual(0, status, message)
                    else:
                        self.fail("Role content workflow did not reach verification")
                self.assertNotIn("course-shell", fake.applies)
                self.assertEqual(role == "assessment", "assessment-batch" in fake.applies)
                self.assertEqual(role == "subject", "primary-tutorial-batch" in fake.applies)

    def test_class11_complete_workflow_requires_each_review_and_verifies(self):
        fake = FakeCommands()
        with tempfile.TemporaryDirectory() as temp:
            work = self.setup_workflow(Path(temp), fake)
            with patch.object(workflow, "run", side_effect=fake):
                for _ in range(20):
                    status, output = self.invoke_next(work)
                    self.assertEqual(0, status, output)
                    if "Workflow verified" in output:
                        break
                    approval = output.split("Approval: ")[1].strip()
                    status, message = self.invoke_next(work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                    self.assertEqual(0, status, message)
                else:
                    self.fail("Workflow did not reach verification")
            _, completed, _, pending = workflow.events(work)
            self.assertIsNone(pending)
            self.assertIn("verification", completed)
            self.assertNotIn("assessment-batch", fake.applies)
            self.assertEqual(2, fake.applies.count("import-batch"))
            self.assertEqual(2, fake.applies.count("primary-quiz-batch"))

    def test_review_staleness_and_uncertain_write_stop_resume(self):
        fake = FakeCommands()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = self.setup_workflow(root, fake)
            with patch.object(workflow, "run", side_effect=fake):
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                approval = output.split("Approval: ")[1].strip()
                status, output = self.invoke_next(work, ["--approve", "0" * 64])
                self.assertEqual(1, status)
                self.assertIn("Approval does not match", output)
                status, output = self.invoke_next(work, ["--approve", approval])
                self.assertEqual(0, status, output)
                status, output = self.invoke_next(work)
                approval = output.split("Approval: ")[1].strip()
                status, output = self.invoke_next(work, ["--approve", approval])
                self.assertEqual(1, status)
                self.assertIn("backup-confirmed", output)
                fake.fail_on = "course-shell"
                status, output = self.invoke_next(work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                self.assertEqual(1, status)
                status, output = self.invoke_next(work)
                self.assertEqual(1, status)
                self.assertIn("Uncertain write", output)
                evidence = root / "inspection-evidence.json"
                evidence.write_text('{"inspected":true}', encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(0, workflow.main(["resolve-no-write", "--workdir", str(work),
                        "--step", "shell", "--evidence", str(evidence), "--confirm-no-write"]))
                fake.fail_on = None
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                self.assertIn("shell.review-002.json", output)
                (root / "template").write_text("changed", encoding="utf-8")
                status, output = self.invoke_next(work)
                self.assertEqual(1, status)
                self.assertIn("Reviewed input changed", output)

    def test_preflight_rejects_missing_sources_and_unsupported_assessments(self):
        fake = FakeCommands()
        fake.inspection["chapters"][0]["missing_question_files"] = ["missing.xml"]
        with self.assertRaisesRegex(workflow.WorkflowError, "incomplete"):
            workflow.check_inspection(fake.inspection)
        fake.inspection["chapters"][0]["missing_question_files"] = []
        fake.inspection["course"].update(id="jee-main:syllabus:class12:english", **{"class": 12})
        with self.assertRaisesRegex(workflow.WorkflowError, "supports only"):
            workflow.check_inspection(fake.inspection)

    def test_new_tag_approval_refreshes_import_review_without_changing_config(self):
        fake = FakeCommands()
        calls = []

        def capture(script, url, arguments, qbank=False):
            calls.append(list(map(str, arguments)))
            return fake(script, url, arguments, qbank=qbank)

        with tempfile.TemporaryDirectory() as temp:
            work = self.setup_workflow(Path(temp), fake)
            original_config = (work / "config.json").read_bytes()
            with patch.object(workflow, "run", side_effect=capture):
                for _ in range(4):
                    status, output = self.invoke_next(work)
                    self.assertEqual(0, status, output)
                    approval = output.split("Approval: ")[1].strip()
                    status, output = self.invoke_next(
                        work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                    self.assertEqual(0, status, output)
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                self.assertIn("chapter-import-001.review-001.json", output)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(1, workflow.main(["approve-new-tags", "--workdir", str(work)]))
                    self.assertEqual(0, workflow.main(["approve-new-tags", "--workdir", str(work), "--confirm"]))
                    self.assertEqual(1, workflow.main(["approve-new-tags", "--workdir", str(work), "--confirm"]))
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                self.assertIn("chapter-import-001.review-002.json", output)
                imports = [args for args in calls if args[0] == "import-batch"]
                self.assertNotIn("--approve-new-tags", imports[-2])
                self.assertIn("--approve-new-tags", imports[-1])
            self.assertEqual(original_config, (work / "config.json").read_bytes())

    def test_new_tag_approval_refuses_uncertain_write(self):
        fake = FakeCommands()
        with tempfile.TemporaryDirectory() as temp:
            work = self.setup_workflow(Path(temp), fake)
            workflow.append_event(work / "events.jsonl", {"event": "pending", "step": "shell"})
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as output:
                status = workflow.main(["approve-new-tags", "--workdir", str(work), "--confirm"])
            self.assertEqual(1, status)
            self.assertIn("Uncertain write", output.getvalue())

    def test_partial_tutorial_batch_resumes_only_unwritten_items(self):
        fake = FakeCommands()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = self.setup_workflow(root, fake)
            with patch.object(workflow, "run", side_effect=fake):
                for _ in range(3):
                    status, output = self.invoke_next(work)
                    self.assertEqual(0, status, output)
                    approval = output.split("Approval: ")[1].strip()
                    status, output = self.invoke_next(
                        work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                    self.assertEqual(0, status, output)
                status, output = self.invoke_next(work)
                approval = output.split("Approval: ")[1].strip()
                fake.fail_tutorial_after_one = True
                status, output = self.invoke_next(
                    work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                self.assertEqual(1, status, output)
                evidence = root / "evidence.json"
                evidence.write_text('{"inspected":true}', encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(0, workflow.main(["resolve-no-write", "--workdir", str(work),
                        "--step", "tutorial-001", "--evidence", str(evidence), "--confirm-no-write"]))
                fake.fail_tutorial_after_one = False
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                review = json.loads((work / "tutorial-001.review-002.json").read_text(encoding="utf-8"))
                self.assertEqual(["pdf"], [op["parameters"]["role"] for op in review["operations"]])

    def test_class12_runs_both_assessment_batches(self):
        fake = FakeCommands()
        fake.inspection["course"].update(id="neet-ug:ncert:class12:english", **{"class": 12})
        fake.inspection["desired_structure"]["assessment_sections"] = [{"id": "full-length-mock-tests"},
                                                                        {"id": "previous-year-papers"}]
        with tempfile.TemporaryDirectory() as temp:
            work = self.setup_workflow(Path(temp), fake)
            with patch.object(workflow, "run", side_effect=fake):
                for _ in range(25):
                    status, output = self.invoke_next(work)
                    self.assertEqual(0, status, output)
                    if "Workflow verified" in output:
                        break
                    approval = output.split("Approval: ")[1].strip()
                    status, output = self.invoke_next(
                        work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                    self.assertEqual(0, status, output)
                else:
                    self.fail("Class 12 workflow did not reach verification")
            self.assertEqual(2, fake.applies.count("assessment-batch"))
            self.assertEqual(4, fake.applies.count("import-batch"))

    def test_partial_import_keeps_audits_and_does_not_repeat_completed_item(self):
        fake = FakeCommands()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = self.setup_workflow(root, fake)
            with patch.object(workflow, "run", side_effect=fake):
                for _ in range(4):
                    status, output = self.invoke_next(work)
                    self.assertEqual(0, status, output)
                    approval = output.split("Approval: ")[1].strip()
                    status, output = self.invoke_next(
                        work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                    self.assertEqual(0, status, output)
                status, output = self.invoke_next(work)
                approval = output.split("Approval: ")[1].strip()
                fake.fail_import_after_one = True
                status, output = self.invoke_next(
                    work, ["--approve", approval, "--backup-confirmed", "--exclusive"])
                self.assertEqual(1, status, output)
                evidence = root / "evidence.json"
                evidence.write_text('{"inspected":true}', encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(0, workflow.main(["resolve-no-write", "--workdir", str(work),
                        "--step", "chapter-import-001", "--evidence", str(evidence), "--confirm-no-write"]))
                self.assertTrue((work / "results" / ("a" * 64 + ".json")).is_file())
                self.assertFalse((work / "results" / ("b" * 64 + ".json")).exists())
                fake.fail_import_after_one = False
                status, output = self.invoke_next(work)
                self.assertEqual(0, status, output)
                review = json.loads((work / "chapter-import-001.review-002.json").read_text(encoding="utf-8"))
                self.assertEqual(["b" * 64], [item["sha256"] for item in review["items"]])


if __name__ == "__main__":
    unittest.main()
