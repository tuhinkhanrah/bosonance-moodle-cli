#!/usr/bin/env python3
"""Staged, explicitly reviewed creation of one managed Moodle course."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
COURSES = HERE / "manage-moodle-courses.py"
QBANK = HERE.parent / "question-bank" / "manage-moodle-qbank.py"


class WorkflowError(Exception):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_file(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def write_json(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    sync_directory(path.parent)


def append_event(path, event):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "w", encoding="utf-8") as out:
        out.write(json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n")
        out.flush()
        os.fsync(out.fileno())
    sync_directory(path.parent)


def run(script, url, arguments, qbank=False):
    env = os.environ.copy()
    if qbank:
        if not env.get("MOODLE_QBANK_TOKEN"):
            raise WorkflowError("Set MOODLE_QBANK_TOKEN for the qbank service")
        env["MOODLE_TOKEN"] = env["MOODLE_QBANK_TOKEN"]
    result = subprocess.run([sys.executable, "-B", str(script), "--url", url, "--timeout", "180", *map(str, arguments)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env, check=False)
    if result.returncode:
        raise WorkflowError(f"{script.name} failed: {result.stderr.strip()}")


def run_output(script, url, arguments, output, qbank=False):
    with tempfile.TemporaryDirectory(prefix="workflow-output-", dir=output.parent) as directory:
        temporary = Path(directory) / "output.json"
        run(script, url, [*arguments, "--output", temporary], qbank=qbank)
        sync_file(temporary)
        os.link(temporary, output)
        sync_directory(output.parent)


def inspection_args(config):
    args = ["--template", config["template"], "--source-root", config["source_root"],
            "--artifact-root", config["artifact_root"], "--structure-template", config["structure_template"],
            "--mcq-types", config["mcq_types"]]
    for key, option in (("exemplar_source_root", "--exemplar-source-root"),
                        ("exemplar_artifact_root", "--exemplar-artifact-root"),
                        ("previous_root", "--previous-root"), ("mock_root", "--mock-root")):
        if config[key]:
            args.extend([option, config[key]])
    return args


def check_inspection(inspection):
    course = inspection.get("course", {})
    chapters = inspection.get("chapters")
    desired = inspection.get("desired_structure")
    role = course.get("role")
    if role in {"hub", "sample"}:
        raise WorkflowError("Hubs use catalog navigation; samples require explicit reviewed asset selections")
    if not isinstance(chapters, list) or not isinstance(desired, dict):
        raise WorkflowError("Inspection has no complete chapter structure")
    if role == "assessment":
        papers = inspection.get("assessments")
        if (chapters or not desired.get("assessment_sections") or not isinstance(papers, list)
                or not papers or any(p.get("status") != "verified" for p in papers)):
            raise WorkflowError("Assessment courses require a freshly verified complete paper inventory")
        return
    if not chapters:
        raise WorkflowError("Inspection has no complete chapter structure")
    if role is None and course.get("class") == 12 and course.get("id") != "neet-ug:ncert:class12:english":
        raise WorkflowError("Assessment provisioning currently supports only NEET-UG Class 12 English")
    if (role == "subject" or course.get("class") == 11) and desired.get("assessment_sections"):
        raise WorkflowError("Class 11 cannot have full-paper assessment sections")
    for chapter in chapters:
        tutorials = chapter.get("tutorials", [])
        if (chapter.get("placeholder") is not False
                or len(tutorials) != 2 or {item.get("role") for item in tutorials} != {"html", "pdf"}
                or any(item.get("status") != "verified" for item in tutorials)
                or not chapter.get("question_files")
                or any(item.get("status") != "verified" for item in chapter["question_files"])
                or chapter.get("missing_question_files")):
            raise WorkflowError(f"Chapter is incomplete or has unverified asset bytes: {chapter.get('id')}")
        exemplar = chapter.get("exemplar_quiz")
        if exemplar is not None and (exemplar.get("mapping_status") != "matched"
                or not exemplar.get("question_files")
                or any(item.get("status") != "verified" for item in exemplar["question_files"])):
            raise WorkflowError(f"Exemplar association or XML is not verified: {chapter.get('id')}")


def inspect(config, output):
    run(COURSES, config["url"], ["inspect-template", *inspection_args(config), "--output", output])
    data = json.loads(output.read_text(encoding="utf-8"))
    check_inspection(data)
    return data


def verify_inputs(work, config):
    for name, record in config["files"].items():
        if digest(Path(record["path"])) != record["sha256"]:
            raise WorkflowError(f"Reviewed input changed: {name}")
    with tempfile.TemporaryDirectory(prefix="workflow-inspect-", dir=work) as directory:
        current = inspect(config, Path(directory) / "inspection.json")
    reviewed = json.loads((work / "inspection.json").read_text(encoding="utf-8"))
    if current != reviewed:
        raise WorkflowError("Template, assets or readiness changed; create a new workflow review")
    for name, expected in config["artifacts"].items():
        if digest(work / name) != expected:
            raise WorkflowError(f"Generated workflow input changed: {name}")


def initialize(args):
    work = args.workdir.resolve()
    work.mkdir(mode=0o700)
    sync_directory(work.parent)
    for name in ("manifests", "results"):
        (work / name).mkdir(mode=0o700)
    names = ("template", "structure_template", "mcq_types")
    config = {name: str(getattr(args, name).resolve(strict=True)) for name in names}
    for name in ("source_root", "artifact_root", "exemplar_source_root", "exemplar_artifact_root",
                 "previous_root", "mock_root"):
        value = getattr(args, name)
        config[name] = str(value.resolve(strict=True)) if value else None
    config.update(url=args.url.rstrip("/"), shortname=args.shortname,
                  bank_context_id=args.bank_context_id, bank_category_id=args.bank_category_id,
                  seconds_per_question=args.seconds_per_question, grace_period=args.grace_period,
                  approve_existing_quiz=args.approve_existing_quiz, approve_new_tags=args.approve_new_tags)
    if (not config["url"] or not config["shortname"] or not args.approve_existing_quiz
            or min(args.bank_context_id, args.bank_category_id, args.seconds_per_question, args.grace_period) < 1
            or max(args.seconds_per_question, args.grace_period) > 3600):
        raise WorkflowError("Provide the site, shortname, bank IDs, timing and explicit approval of created quiz shells")
    config["files"] = {name: {"path": config[name], "sha256": digest(Path(config[name]))} for name in names}
    inspection = inspect(config, work / "inspection.json")
    course = inspection["course"]
    config["course_identity"] = course["id"]
    config["course_idnumber"] = course["idnumber"]
    config["class"] = course["class"]
    config["role"] = course.get("role")
    config["existing_course_id"] = getattr(args, "existing_course_id", None)
    if config["role"] is not None:
        if (type(config["existing_course_id"]) is not int or config["existing_course_id"] <= 1
                or config["shortname"] != course["shortname"]):
            raise WorkflowError("Role content requires its exact catalog shortname and --existing-course-id")
        target_path = work / "catalog-target.json"
        run(COURSES, config["url"], ["inspect-managed", "--course-id", config["existing_course_id"],
            "--expected-idnumber", course["idnumber"], "--output", target_path])
        target = json.loads(target_path.read_text(encoding="utf-8"))["snapshot"]
        if (target["warnings"] or target["course"]["visible"] != 0
                or target["course"]["shortname"] != course["shortname"]
                or target["course"]["fullname"] != course["fullname"]):
            raise WorkflowError("Catalog content target differs from the exact hidden catalog course")
    elif config["existing_course_id"] is not None:
        raise WorkflowError("--existing-course-id is only supported for role catalog content")
    config["has_exemplar"] = any(chapter.get("exemplar_quiz") is not None for chapter in inspection["chapters"])
    if config["has_exemplar"] and not (config["exemplar_source_root"] and config["exemplar_artifact_root"]):
        raise WorkflowError("This template requires both Exemplar roots")
    if includes_assessments(config):
        if not config["previous_root"] or not config["mock_root"]:
            raise WorkflowError("Class 12 requires both assessment roots")
        run(COURSES, config["url"], ["assessment-inventory", "--template", config["template"],
            "--previous-root", config["previous_root"], "--mock-root", config["mock_root"],
            "--output", work / "assessment-inventory.json"])
    kinds = [] if config["role"] == "assessment" else [("chapter", config["artifact_root"])]
    if config["has_exemplar"]:
        kinds.append(("exemplar", config["exemplar_artifact_root"]))
    if includes_assessments(config):
        kinds += [("previous-year", config["previous_root"]), ("full-mock", config["mock_root"])]
    for kind, root in kinds:
        source = (["--inspection", work / "inspection.json"] if kind in ("chapter", "exemplar") else
                  ["--assessment-inventory", work / "assessment-inventory.json"])
        run(COURSES, config["url"], ["prepare-import-batches", *source, "--kind", kind,
            "--artifact-root", root, "--result-dir", work / "results", "--output-dir", work / "manifests"])
    artifacts = list((work / "manifests").glob("*.json"))
    if includes_assessments(config):
        artifacts.append(work / "assessment-inventory.json")
    sync_file(work / "inspection.json")
    for path in artifacts:
        sync_file(path)
    config["artifacts"] = {p.relative_to(work).as_posix(): digest(p) for p in artifacts}
    write_json(work / "config.json", config)
    append_event(work / "events.jsonl", {"event": "initialized", "config_sha256": digest(work / "config.json"),
                                         "inspection_sha256": digest(work / "inspection.json")})
    print(f"Workflow initialized in {work}. Review inspection.json, including every readiness issue, then run next.")


def events(work):
    path = work / "events.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if not records or records[0].get("event") != "initialized":
        raise WorkflowError("Workflow journal is invalid")
    if (records[0].get("config_sha256") != digest(work / "config.json")
            or records[0].get("inspection_sha256") != digest(work / "inspection.json")):
        raise WorkflowError("Workflow configuration or initial inspection changed")
    pending = None
    completed = {}
    reviews = {}
    for event in records[1:]:
        kind, step = event.get("event"), event.get("step")
        if kind == "review":
            path = work / event["file"]
            if digest(path) != event["sha256"]:
                raise WorkflowError(f"Reviewed file changed: {path}")
            reviews[step] = event
        elif kind == "pending":
            if pending is not None or step in completed:
                raise WorkflowError("Invalid pending workflow event")
            pending = step
        elif kind == "completed":
            if pending != step or digest(work / event["file"]) != event["sha256"]:
                raise WorkflowError("Completed workflow result is missing or changed")
            completed[step] = event["file"]
            pending = None
        elif kind == "no-write-confirmed":
            if pending != step:
                raise WorkflowError("Invalid pending resolution")
            if event.get("file") and digest(work / event["file"]) != event["sha256"]:
                raise WorkflowError("Recovered stage journal changed")
            if event.get("complete"):
                completed[step] = event["file"]
            pending = None
            reviews.pop(step, None)
        elif kind == "new-tags-approved":
            if pending is not None or event.get("config_sha256") != digest(work / "config.json"):
                raise WorkflowError("Invalid new-tag approval")
            reviews = {name: review for name, review in reviews.items()
                       if not name.startswith(("chapter-import-", "exemplar-import-",
                                               "previous-year-import-", "full-mock-import-"))}
        else:
            raise WorkflowError("Unknown workflow journal event")
    return records, completed, reviews, pending


def approval_hash(config, step, path):
    value = {"config_sha256": digest(config), "step": step, "review_sha256": digest(path)}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_content(work, config, course_id, output):
    args = ["plan-primary-content", "--course-id", course_id, "--expected-idnumber", config["course_idnumber"],
            "--template", config["template"], "--source-root", config["source_root"],
            "--artifact-root", config["artifact_root"], "--mcq-types", config["mcq_types"]]
    if config["has_exemplar"]:
        args += ["--exemplar-source-root", config["exemplar_source_root"],
                 "--exemplar-artifact-root", config["exemplar_artifact_root"]]
    run_output(COURSES, config["url"], args, output)


def remaining_command(work, step, kind, command, records):
    resolved = [event for event in records if event.get("event") == "no-write-confirmed"
                and event.get("step") == step]
    removed = {key for event in resolved for key in event.get("completed_items", [])}
    if not removed:
        return command
    command = list(command)
    if command[0] == "primary-tutorial-batch":
        index = command.index("--items") + 1
        command[index:] = [item for item in command[index:] if item not in removed]
        if index == len(command):
            raise WorkflowError("Recovered tutorial batch has no remaining items")
        return command
    index = command.index("--manifest") + 1
    source = Path(command[index])
    data = json.loads(source.read_text(encoding="utf-8"))
    key = "sha256" if kind == "qbank" else ("identity" if command[0] == "assessment-batch" else "chapter_id")
    remaining = [item for item in data["items"] if item[key] not in removed]
    if not remaining:
        raise WorkflowError("Recovered batch has no remaining items")
    path = work / f"{step}.resume-{len(resolved):03d}.manifest.json"
    expected = {"items": remaining}
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != expected:
            raise WorkflowError("Recovered batch manifest changed")
    else:
        write_json(path, expected)
    command[index] = path
    return command


def includes_assessments(config):
    return config.get("role") == "assessment" or (config.get("role") is None and config["class"] == 12)


def make_step(work, config, completed, records):
    if "preflight" not in completed:
        return "preflight", "preflight", [], work / "inspection.json"
    if not config.get("existing_course_id") and "shell" not in completed:
        return "shell", "single", ["course-shell", "--template", config["template"],
                                   "--shortname", config["shortname"], "--new"], None
    if config.get("existing_course_id"):
        course_id = config["existing_course_id"]
    else:
        shell = json.loads((work / completed["shell"]).read_text(encoding="utf-8"))
        course_id = shell["result"]["courseid"]
    if type(course_id) is not int or course_id <= 1:
        raise WorkflowError("Created course identity is invalid")
    if "structure" not in completed:
        plan = work / "structure-plan.json"
        if not plan.exists():
            run_output(COURSES, config["url"], ["plan-template", *inspection_args(config),
                                                "--course-id", course_id], plan)
        return "structure", "single", ["course-structure", "--plan", plan, "--course-id", course_id], None
    content = work / "content-plan.json"
    if not content.exists():
        plan_content(work, config, course_id, content)
    inspection = json.loads((work / "inspection.json").read_text(encoding="utf-8"))
    tutorial_items = [f"{chapter['id']}={role}" for chapter in inspection["chapters"] for role in ("html", "pdf")]
    for offset in range(0, len(tutorial_items), 100):
        step = f"tutorial-{offset // 100 + 1:03d}"
        if step not in completed:
            command = ["primary-tutorial-batch", "--plan", content, "--artifact-root",
                       config["artifact_root"], "--course-id", course_id, "--items", *tutorial_items[offset:offset + 100]]
            return step, "batch", remaining_command(work, step, "batch", command, records), None
    kinds = [] if config.get("role") == "assessment" else [("chapter", config["artifact_root"])]
    if config["has_exemplar"]:
        kinds.append(("exemplar", config["exemplar_artifact_root"]))
    if includes_assessments(config):
        kinds += [("previous-year", config["previous_root"]), ("full-mock", config["mock_root"])]
    for kind, root in kinds:
        for manifest in sorted((work / "manifests").glob(f"{kind}-import-*.json")):
            step = manifest.stem
            if step not in completed:
                command = ["import-batch", "--manifest", manifest, "--artifact-root", root, "--result-dir",
                           work / "results", "--contextid", config["bank_context_id"],
                           "--categoryid", config["bank_category_id"]]
                if config["approve_new_tags"] or any(event.get("event") == "new-tags-approved" for event in records):
                    command.append("--approve-new-tags")
                return step, "qbank", remaining_command(work, step, "qbank", command, records), None
    quiz_plan = work / "quiz-plan.json"
    if not quiz_plan.exists():
        plan_content(work, config, course_id, quiz_plan)
    pattern_dir = work / "patterns"
    if not pattern_dir.exists() and config.get("role") == "assessment":
        pattern_dir.mkdir(mode=0o700)
        write_json(pattern_dir / "ready.json", {})
    if not pattern_dir.exists():
        with tempfile.TemporaryDirectory(prefix="workflow-patterns-", dir=work) as directory:
            temporary = Path(directory) / "patterns"
            temporary.mkdir(mode=0o700)
            run(COURSES, config["url"], ["prepare-pattern-quiz-batches", "--plan", quiz_plan, "--chapter-mapping",
                work / "manifests/chapter-quiz-imports.json", "--output-dir", temporary])
            files = sorted(temporary.glob("pattern-*.json"))
            if not files:
                raise WorkflowError("No pattern quiz manifests were generated")
            write_json(temporary / "ready.json", {p.name: digest(p) for p in files})
            for path in files:
                sync_file(path)
            os.rename(temporary, pattern_dir)
            sync_directory(work)
    ready = pattern_dir / "ready.json"
    if not ready.is_file():
        raise WorkflowError("Pattern manifest preparation was interrupted; inspect it before recovery")
    expected_patterns = json.loads(ready.read_text(encoding="utf-8"))
    actual_patterns = {p.name: digest(p) for p in pattern_dir.glob("pattern-*.json")}
    if ((not expected_patterns and config.get("role") != "assessment")
            or expected_patterns != actual_patterns):
        raise WorkflowError("Pattern manifests changed after preparation")
    for manifest in sorted(pattern_dir.glob("pattern-*.json")):
        step = manifest.stem
        if step not in completed:
            match = re.fullmatch(r"pattern-([a-z][a-z0-9_-]*)-[0-9]{3}", step)
            if not match:
                raise WorkflowError("Invalid generated pattern manifest name")
            command = ["primary-quiz-batch", "--plan", quiz_plan, "--manifest", manifest,
                "--artifact-root", config["artifact_root"], "--course-id", course_id, "--bank-context-id",
                config["bank_context_id"], "--quiz-kind", "pattern", "--question-type", match[1],
                "--seconds-per-question", config["seconds_per_question"], "--grace-period", config["grace_period"],
                "--approve-existing-quiz"]
            return step, "batch", remaining_command(work, step, "batch", command, records), None
    groups = []
    if config["has_exemplar"]:
        groups.append(("exemplar", work / "manifests/exemplar-quiz-imports.json"))
    if includes_assessments(config):
        groups += [(kind, work / f"manifests/{kind}-quiz-imports.json")
                   for kind in ("previous-year", "full-mock")]
    for kind, mapping in groups:
        items = json.loads(mapping.read_text(encoding="utf-8"))["items"]
        for offset in range(0, len(items), 50):
            step = f"{kind}-quiz-{offset // 50 + 1:03d}"
            if step in completed:
                continue
            manifest = work / f"{step}.manifest.json"
            expected = {"items": items[offset:offset + 50]}
            if manifest.exists():
                if json.loads(manifest.read_text(encoding="utf-8")) != expected:
                    raise WorkflowError("Generated quiz manifest changed")
            else:
                write_json(manifest, expected)
            if kind == "exemplar":
                command = ["primary-quiz-batch", "--plan", quiz_plan, "--manifest", manifest, "--artifact-root",
                           config["exemplar_artifact_root"], "--course-id", course_id, "--bank-context-id",
                           config["bank_context_id"], "--quiz-kind", "exemplar", "--approve-existing-quiz"]
            else:
                command = ["assessment-batch", "--inventory", work / "assessment-inventory.json",
                           "--manifest", manifest, "--course-id", course_id,
                           "--bank-context-id", config["bank_context_id"]]
            command += ["--seconds-per-question", config["seconds_per_question"], "--grace-period",
                        config["grace_period"]]
            return step, "batch", remaining_command(work, step, "batch", command, records), None
    if "verification" not in completed:
        final_plan = work / "final-content-plan.json"
        if not final_plan.exists():
            plan_content(work, config, course_id, final_plan)
        command = ["verify-course", "--course-id", course_id, "--structure-plan", work / "structure-plan.json",
                   "--content-plan", final_plan, "--chapter-mapping", work / "manifests/chapter-quiz-imports.json",
                   "--artifact-root", config["artifact_root"], "--bank-context-id", config["bank_context_id"],
                   "--seconds-per-question", config["seconds_per_question"], "--grace-period", config["grace_period"]]
        if config["has_exemplar"]:
            command += ["--exemplar-mapping", work / "manifests/exemplar-quiz-imports.json",
                        "--exemplar-artifact-root", config["exemplar_artifact_root"]]
        if includes_assessments(config):
            mapping = work / "assessment-mapping.json"
            items = []
            for kind in ("previous-year", "full-mock"):
                items += json.loads((work / f"manifests/{kind}-quiz-imports.json").read_text(encoding="utf-8"))["items"]
            if not mapping.exists():
                write_json(mapping, {"items": items})
            elif json.loads(mapping.read_text(encoding="utf-8")) != {"items": items}:
                raise WorkflowError("Assessment audit mapping changed")
            command += ["--assessment-inventory", work / "assessment-inventory.json", "--assessment-mapping", mapping]
        return "verification", "verification", command, None
    return None


def next_step(args):
    work = args.workdir.resolve(strict=True)
    with (work / "lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records, completed, reviews, pending = events(work)
        if pending:
            raise WorkflowError(f"Uncertain write at {pending}; inspect Moodle and the stage journal before recovery")
        config = json.loads((work / "config.json").read_text(encoding="utf-8"))
        verify_inputs(work, config)
        stage = make_step(work, config, completed, records)
        if stage is None:
            print(f"Workflow complete; see {work / 'verification.apply.json'}")
            return
        step, kind, command, existing = stage
        attempt = sum(event.get("event") == "review" and event.get("step") == step for event in records)
        if step not in reviews:
            attempt += 1
            preview = existing or work / f"{step}.review-{attempt:03d}.json"
            if existing is None:
                run_output(QBANK if kind == "qbank" else COURSES, config["url"],
                           command, preview, qbank=kind == "qbank")
            review = {"event": "review", "step": step, "file": preview.relative_to(work).as_posix(),
                      "sha256": digest(preview)}
            append_event(work / "events.jsonl", review)
            reviews[step] = review
        preview = work / reviews[step]["file"]
        approval = approval_hash(work / "config.json", step, preview)
        if kind == "verification":
            append_event(work / "events.jsonl", {"event": "pending", "step": step})
            result = work / "verification.apply.json"
            write_json(result, json.loads(preview.read_text(encoding="utf-8")))
            append_event(work / "events.jsonl", {"event": "completed", "step": step,
                "file": result.name, "sha256": digest(result)})
            print(f"Workflow verified: {result}")
            return
        if args.approve is None:
            print(f"Review {preview}\nStage: {step}\nApproval: {approval}")
            return
        if args.approve != approval:
            raise WorkflowError("Approval does not match the current stage and review")
        if kind != "preflight" and (not args.backup_confirmed or not args.exclusive):
            raise WorkflowError("Each write requires --backup-confirmed and --exclusive")
        if kind == "single":
            result = json.loads(preview.read_text(encoding="utf-8"))["result"]
            if result["action"] == "blocked" or result.get("blockers"):
                raise WorkflowError("The reviewed operation has blockers and cannot be applied")
        result = work / (f"{step}.apply.json" if attempt == 1 else f"{step}.apply-{attempt:03d}.json")
        append_event(work / "events.jsonl", {"event": "pending", "step": step, "file": result.name, "kind": kind})
        if kind == "preflight":
            write_json(result, {"review_sha256": digest(preview)})
        else:
            review = json.loads(preview.read_text(encoding="utf-8"))
            expected = review["result"]["planhash"] if kind == "single" else review["batchhash"]
            apply = [*command, "--apply", "--backup-confirmed", "--exclusive", "--output", result]
            if kind == "qbank":
                apply += ["--review", preview, "--expected-batch", expected]
            else:
                apply += ["--expected-plan", expected]
                if kind == "batch":
                    apply += ["--review", preview]
            run(QBANK if kind == "qbank" else COURSES, config["url"], apply, qbank=kind == "qbank")
            sync_file(result)
            if kind == "qbank":
                sync_directory(work / "results")
        append_event(work / "events.jsonl", {"event": "completed", "step": step,
                     "file": result.relative_to(work).as_posix(), "sha256": digest(result)})
        print(f"Completed {step}; run next to prepare the next review.")


def resolve_no_write(args):
    work = args.workdir.resolve(strict=True)
    with (work / "lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records, _, reviews, pending = events(work)
        if not pending or pending != args.step or not args.confirm_no_write:
            raise WorkflowError("Confirm the exact pending stage and attest that the uncertain item did not write")
        evidence = args.evidence.resolve(strict=True)
        if not evidence.is_file() or evidence.stat().st_size == 0:
            raise WorkflowError("Provide a nonempty independent inspection/audit evidence file")
        event = next(item for item in reversed(records) if item.get("event") == "pending")
        output = work / event.get("file", "")
        completed_items = []
        is_complete = False
        if event.get("kind") in ("batch", "qbank") and output.is_file() and output.stat().st_size:
            lines = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            review = json.loads((work / reviews[pending]["file"]).read_text(encoding="utf-8"))
            document = review.get("document_type")
            if document == "moodle-qbank-import-batch-review":
                keys = [item["sha256"] for item in review["items"]]
                item_key = lambda row: row["sha256"]
            elif document == "moodle-primary-tutorial-batch-review":
                keys = [f'{item["parameters"]["chapterid"]}={item["parameters"]["role"]}'
                        for item in review["operations"]]
                item_key = lambda row: f'{row["chapterid"]}={row["role"]}'
            elif document == "moodle-primary-quiz-batch-review":
                keys = [item["parameters"]["chapterid"] for item in review["operations"]]
                item_key = lambda row: row["chapterid"]
            elif document == "moodle-assessment-batch-review":
                keys = [item["parameters"]["quizidnumber"] for item in review["operations"]]
                item_key = lambda row: row["identity"]
            else:
                raise WorkflowError("Unknown batch review type; inspect manually")
            current = None
            if not lines or lines[0].get("event") != "start":
                raise WorkflowError("Batch journal has no valid start event")
            for line in lines[1:]:
                if line.get("event") == "pending" and current is None:
                    current = item_key(line)
                    if current not in keys or current in completed_items:
                        raise WorkflowError("Batch journal contains an unexpected pending item")
                elif line.get("event") == "completed" and current == item_key(line):
                    if event["kind"] == "qbank":
                        audit = work / "results" / (current + ".json")
                        if not audit.is_file() or json.loads(audit.read_text(encoding="utf-8")) != line["result"]:
                            raise WorkflowError("A completed import has no matching durable audit result")
                    completed_items.append(current)
                    current = None
                elif line.get("event") == "complete" and current is None:
                    if set(completed_items) != set(keys):
                        raise WorkflowError("Batch journal completion does not cover its review")
                else:
                    raise WorkflowError("Batch journal is inconsistent; inspect manually")
            if event["kind"] == "qbank" and current is not None:
                audit = work / "results" / (current + ".json")
                if audit.exists():
                    if not audit.is_file() or audit.stat().st_size:
                        raise WorkflowError("Uncertain import has a nonempty result; reconcile its audit manually")
                    audit.unlink()
                    sync_directory(audit.parent)
            is_complete = set(completed_items) == set(keys)
        resolution = {"event": "no-write-confirmed", "step": pending, "completed_items": completed_items,
                      "complete": is_complete, "evidence": str(evidence), "evidence_sha256": digest(evidence)}
        if output.is_file():
            sync_file(output)
            resolution.update(file=output.relative_to(work).as_posix(), sha256=digest(output))
        append_event(work / "events.jsonl", resolution)
        print(f"Recorded no-write confirmation for {pending}; run next for a fresh review.")


def approve_new_tags(args):
    work = args.workdir.resolve(strict=True)
    with (work / "lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records, _, _, pending = events(work)
        if pending:
            raise WorkflowError(f"Uncertain write at {pending}; resolve it before approving new tags")
        if not args.confirm:
            raise WorkflowError("Confirm approval of source-listed nonstandard tags")
        config = json.loads((work / "config.json").read_text(encoding="utf-8"))
        verify_inputs(work, config)
        if config["approve_new_tags"] or any(event.get("event") == "new-tags-approved" for event in records):
            raise WorkflowError("New-tag creation is already approved")
        append_event(work / "events.jsonl", {
            "event": "new-tags-approved", "config_sha256": digest(work / "config.json"),
        })
        print("Approved source-listed nonstandard tags; each import batch still requires a fresh review.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--workdir", type=Path, required=True, help="New private workflow directory")
    init.add_argument("--url", required=True)
    init.add_argument("--shortname", required=True)
    init.add_argument("--existing-course-id", type=int,
                      help="Exact catalog-created subject/assessment course; never creates or adopts a shell")
    for name in ("template", "source-root", "artifact-root", "structure-template", "mcq-types"):
        init.add_argument("--" + name, type=Path, required=True)
    for name in ("exemplar-source-root", "exemplar-artifact-root", "previous-root", "mock-root"):
        init.add_argument("--" + name, type=Path)
    for name in ("bank-context-id", "bank-category-id", "seconds-per-question", "grace-period"):
        init.add_argument("--" + name, type=int, required=True)
    init.add_argument("--approve-existing-quiz", action="store_true")
    init.add_argument("--approve-new-tags", action="store_true")
    advance = commands.add_parser("next")
    advance.add_argument("--workdir", type=Path, required=True)
    advance.add_argument("--approve", help="Exact current workflow approval hash")
    advance.add_argument("--backup-confirmed", action="store_true")
    advance.add_argument("--exclusive", action="store_true")
    resolve = commands.add_parser("resolve-no-write")
    resolve.add_argument("--workdir", type=Path, required=True)
    resolve.add_argument("--step", required=True)
    resolve.add_argument("--evidence", type=Path, required=True)
    resolve.add_argument("--confirm-no-write", action="store_true")
    tags = commands.add_parser("approve-new-tags")
    tags.add_argument("--workdir", type=Path, required=True)
    tags.add_argument("--confirm", action="store_true", help="Approve source-listed nonstandard tags")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            initialize(args)
        elif args.command == "next":
            next_step(args)
        elif args.command == "resolve-no-write":
            resolve_no_write(args)
        else:
            approve_new_tags(args)
    except (WorkflowError, OSError, ValueError, KeyError) as exc:
        print(f"Workflow stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
