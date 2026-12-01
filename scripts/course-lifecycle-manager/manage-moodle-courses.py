import argparse
import base64
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from xml.etree import ElementTree


TRANSPORT = Path(__file__).with_name("moodle-course-transport.py")
SPEC = importlib.util.spec_from_file_location("moodle_course_transport", TRANSPORT)
if SPEC is None or SPEC.loader is None:
    raise ImportError(f"Cannot load Moodle transport from {TRANSPORT}")
transport = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transport)
ApiError = transport.ApiError
MoodleClient = transport.MoodleClient
require_remote_write_allowed = transport.require_remote_write_allowed

NAME_SPEC = importlib.util.spec_from_file_location(
    "moodle_assessment_names", Path(__file__).with_name("moodle-assessment-names.py"))
if NAME_SPEC is None or NAME_SPEC.loader is None:
    raise ImportError("Cannot load assessment naming rules")
assessment_names = importlib.util.module_from_spec(NAME_SPEC)
NAME_SPEC.loader.exec_module(assessment_names)


def validate_catalog(result):
    if not isinstance(result, dict) or set(result) != {"categories", "courses"}:
        raise ApiError("Moodle returned an invalid catalog")

    for kind, fields in (
        ("categories", ("id", "parent", "name", "idnumber", "visible", "depth", "path")),
        ("courses", ("id", "categoryid", "fullname", "shortname", "idnumber", "visible", "lang")),
    ):
        records = result[kind]
        if not isinstance(records, list):
            raise ApiError(f"Moodle returned an invalid {kind} list")
        seen = set()
        for record in records:
            if not isinstance(record, dict) or set(record) != set(fields):
                raise ApiError(f"Moodle returned an invalid {kind} record")
            if type(record["id"]) is not int or record["id"] <= 0 or record["id"] in seen:
                raise ApiError(f"Moodle returned an invalid or duplicate {kind} ID")
            seen.add(record["id"])
            if any(not isinstance(record[field], str) for field in fields if field not in ("id", "parent", "categoryid", "visible", "depth")):
                raise ApiError(f"Moodle returned invalid text in a {kind} record")
            if type(record["visible"]) is not int:
                raise ApiError(f"Moodle returned invalid visibility in a {kind} record")
            if kind == "categories":
                if type(record["parent"]) is not int or type(record["depth"]) is not int:
                    raise ApiError("Moodle returned invalid category hierarchy data")
            elif type(record["categoryid"]) is not int:
                raise ApiError("Moodle returned an invalid course category ID")
    return result


def print_human(result, kind):
    if kind in ("all", "categories"):
        print("Categories:")
        for category in sorted(result["categories"], key=lambda item: (item["path"], item["id"])):
            indent = "  " * max(category["depth"] - 1, 0)
            print(f"{indent}{category['id']}  {category['name']}  (parent={category['parent']}, visible={category['visible']})")
    if kind in ("all", "courses"):
        print("Courses:")
        for course in sorted(result["courses"], key=lambda item: (item["categoryid"], item["shortname"], item["id"])):
            lang = f", lang={course['lang']}" if course["lang"] else ""
            print(
                f"{course['id']}  {course['shortname']}  {course['fullname']}  "
                f"(category={course['categoryid']}, visible={course['visible']}{lang})"
            )


def validate_pilot(result, dryrun):
    if (not isinstance(result, dict) or set(result) != {"dryrun", "planhash", "objects"}
            or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or not isinstance(result["objects"], list) or len(result["objects"]) != 5):
        raise ApiError("Moodle returned an invalid pilot result")
    for role, item in zip(("subject", "chapter", "html", "pdf", "quiz"), result["objects"]):
        if (not isinstance(item, dict) or set(item) != {"key", "action", "id"}
                or item["key"] != role or type(item["id"]) is not int or item["id"] < 0
                or item["action"] != ("keep" if item["id"] else "create")
                or (not dryrun and not item["id"])):
            raise ApiError("Moodle returned an invalid pilot object")
    return result


def validate_course_shell(result, dryrun, parameters):
    course_id = parameters["courseid"]
    fields = {"dryrun", "planhash", "courseid", "action", "categoryid", "categories", "identity", "idnumber",
              "templatehash", "fullname", "shortname", "currentfullname", "currentshortname"}
    if (not isinstance(result, dict) or set(result) != fields
            or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or type(result["courseid"]) is not int or result["courseid"] < 0
            or result["action"] not in ("create", "update", "keep")
            or (course_id == 0 and result["action"] != "create")
            or (course_id > 0 and (result["action"] == "create" or result["courseid"] != course_id))
            or (course_id == 0 and dryrun and result["courseid"] != 0)
            or (not dryrun and result["courseid"] <= 1)
            or type(result["categoryid"]) is not int or result["categoryid"] < 0
            or any(result[key] != parameters[key] for key in
                   ("identity", "idnumber", "templatehash", "fullname", "shortname"))
            or any(not isinstance(result[key], str) for key in ("currentfullname", "currentshortname"))
            or (course_id == 0 and (result["currentfullname"] or result["currentshortname"]))
            or (course_id > 0 and (not result["currentfullname"] or not result["currentshortname"]))
            or (result["action"] == "keep" and (result["currentfullname"] != result["fullname"]
                                                or result["currentshortname"] != result["shortname"]))
            or (result["action"] == "update" and result["currentfullname"] == result["fullname"]
                and result["currentshortname"] == result["shortname"])
            or (not dryrun and result["planhash"] != parameters["expectedhash"])):
        raise ApiError("Moodle returned an invalid course shell result")
    categorypath = parameters["categorypath"]
    categories = result["categories"]
    if not isinstance(categories, list) or len(categories) != len(categorypath):
        raise ApiError("Moodle returned an invalid course category chain")
    previous_identity = ""
    previous_categoryid = None
    previous_action = None
    for index, (item, expected) in enumerate(zip(categories, categorypath)):
        if (not isinstance(item, dict)
                or set(item) != {"identity", "idnumber", "name", "parentidentity", "parentid", "categoryid", "action"}
                or any(item[key] != expected[key] for key in ("identity", "idnumber", "name"))
                or item["parentidentity"] != previous_identity
                or type(item["parentid"]) is not int or item["parentid"] < 0
                or type(item["categoryid"]) is not int or item["categoryid"] < 0
                or item["action"] not in ("create", "keep")
                or (item["action"] == "keep" and item["categoryid"] <= 0)
                or (dryrun and item["action"] == "create" and item["categoryid"] != 0)
                or (not dryrun and (item["categoryid"] <= 0 or (index > 0 and item["parentid"] <= 0)))
                or (index == 0 and item["parentid"] != 0)
                or (index > 0 and item["parentid"] !=
                    (previous_categoryid if previous_action == "keep" or not dryrun else 0))):
            raise ApiError("Moodle returned an invalid course category entry")
        previous_identity = item["identity"]
        previous_categoryid = item["categoryid"]
        previous_action = item["action"]
    expected_categoryid = categories[-1]["categoryid"]
    if result["categoryid"] != expected_categoryid or (not dryrun and expected_categoryid <= 0):
        raise ApiError("Moodle returned an invalid target course category")
    return result


def validate_course_adoption(result, dryrun, parameters):
    fields = {"dryrun", "planhash", "action", "courseid", "identity", "nativeidnumber", "fullname", "shortname",
              "proposedfullname", "templatehash", "categorypath", "modulecount", "sectioncount"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != parameters["expectedhash"])
            or result["action"] not in ("adopt", "keep")
            or any(result[key] != parameters[key] for key in
                   ("courseid", "identity", "nativeidnumber", "templatehash", "categorypath"))
            or result["proposedfullname"] != parameters["fullname"]
            or any(not isinstance(result[key], str) or not result[key] for key in ("fullname", "shortname"))
            or any(type(result[key]) is not int or result[key] < 0 for key in ("modulecount", "sectioncount"))):
        raise ApiError("Moodle returned an invalid course adoption result")
    return result


def validate_subject_adoption(result, dryrun, parameters, expected_name):
    fields = {"dryrun", "planhash", "action", "courseid", "sectionid", "identity", "subjectkey",
              "name", "templatehash", "modulecount"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != parameters["expectedhash"])
            or result["action"] not in ("adopt", "keep")
            or any(result[key] != parameters[key] for key in
                   ("courseid", "sectionid", "identity", "subjectkey", "templatehash"))
            or result["name"] != expected_name
            or type(result["modulecount"]) is not int or result["modulecount"] < 0
            or (result["action"] == "adopt" and result["modulecount"] != 0
                and not parameters.get("allowpopulated", False))):
        raise ApiError("Moodle returned an invalid subject adoption result")
    return result


def validate_module_adoption(result, dryrun, parameters, record):
    fields = {"dryrun", "planhash", "action", "courseid", "identity", "cmid", "modname",
              "parentidentity", "nativeidnumber", "sectionid", "templatehash"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != parameters["expectedhash"])
            or result["action"] not in ("adopt", "keep")
            or any(result[key] != parameters[key] for key in
                   ("courseid", "identity", "cmid", "modname", "parentidentity", "templatehash"))
            or result["nativeidnumber"] != record["idnumber"] or result["sectionid"] != record["sectionid"]):
        raise ApiError("Moodle returned an invalid module adoption result")
    return result


def validate_quiz_pilot(result, dryrun):
    fields = {"dryrun", "planhash", "quizcmid", "action", "questioncount", "totalmarks", "questions"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or type(result["quizcmid"]) is not int or result["quizcmid"] <= 0
            or result["action"] not in ("populate", "keep") or (not dryrun and result["action"] != "keep")
            or type(result["questioncount"]) is not int or not 1 <= result["questioncount"] <= 100
            or not isinstance(result["questions"], list) or len(result["questions"]) != result["questioncount"]):
        raise ApiError("Moodle returned an invalid pilot quiz result")
    seen = set()
    total = 0.0
    for index, item in enumerate(result["questions"], 1):
        if (not isinstance(item, dict)
                or set(item) != {"questionid", "entryid", "version", "qtype", "maxmark", "slot", "slotid"}
                or any(type(item[key]) is not int or item[key] <= 0 for key in ("questionid", "entryid", "version", "slot"))
                or item["qtype"] not in ("multichoice", "match") or item["slot"] != index
                or type(item["slotid"]) is not int or item["slotid"] < 0
                or (item["slotid"] > 0) != (result["action"] == "keep")
                or item["entryid"] in seen or type(item["maxmark"]) not in (int, float)
                or not math.isfinite(item["maxmark"]) or item["maxmark"] <= 0):
            raise ApiError("Moodle returned an invalid pilot quiz question")
        seen.add(item["entryid"])
        total += item["maxmark"]
    if (type(result["totalmarks"]) not in (int, float) or not math.isfinite(result["totalmarks"])
            or not math.isclose(result["totalmarks"], total, rel_tol=0, abs_tol=0.000001)):
        raise ApiError("Moodle returned inconsistent pilot quiz marks")
    return result


def validate_primary_quiz(result, dryrun, expected_questions, expectedhash="", allow_rename=False):
    fields = {"dryrun", "planhash", "quizcmid", "action", "questioncount", "totalmarks", "questions"}
    allowedactions = ("create", "populate", "keep") if dryrun else ("populate", "keep")
    if allow_rename:
        allowedactions = ("rename", "keep")
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != expectedhash)
            or type(result["quizcmid"]) is not int or result["quizcmid"] < (0 if dryrun else 1)
            or result["action"] not in allowedactions
            or (dryrun and ((result["action"] == "create") != (result["quizcmid"] == 0)))
            or type(result["questioncount"]) is not int or not 1 <= result["questioncount"] <= 250
            or len(expected_questions) != result["questioncount"]
            or not isinstance(result["questions"], list) or len(result["questions"]) != result["questioncount"]):
        raise ApiError("Moodle returned an invalid primary quiz result")
    seenids, seenentries = set(), set()
    total = 0.0
    for index, (item, expected) in enumerate(zip(result["questions"], expected_questions), 1):
        if (not isinstance(item, dict)
                or set(item) != {"questionid", "entryid", "version", "qtype", "maxmark", "slot", "slotid"}
                or any(type(item[key]) is not int or item[key] <= 0
                       for key in ("questionid", "entryid", "version", "slot"))
                or type(item["slotid"]) is not int or item["slotid"] < 0
                or type(item["maxmark"]) not in (int, float) or not math.isfinite(item["maxmark"])
                or item["questionid"] in seenids or item["entryid"] in seenentries
                or item["qtype"] not in ("multichoice", "match", "numerical")
                or item["questionid"] != expected["questionid"] or item["qtype"] != expected["qtype"]
                or abs(item["maxmark"] - expected["maxmark"]) > 0.000001
                or item["version"] != 1 or item["slot"] != index):
            raise ApiError("Primary quiz result differs from audited source questions or marks")
        if dryrun and result["action"] in ("create", "populate") and item["slotid"] != 0:
            raise ApiError("A primary quiz preview unexpectedly returned populated slots")
        if (not dryrun or result["action"] in ("keep", "rename")) and item["slotid"] <= 0:
            raise ApiError("A populated primary quiz is missing its slot identities")
        seenids.add(item["questionid"])
        seenentries.add(item["entryid"])
        total += item["maxmark"]
    if (type(result["totalmarks"]) not in (int, float) or not math.isfinite(result["totalmarks"])
            or not math.isclose(result["totalmarks"], total, rel_tol=0, abs_tol=0.000001)):
        raise ApiError("Primary quiz total differs from generated question marks")
    return result


def validate_primary_resource(result, dryrun, source, expectedhash=""):
    fields = {"dryrun", "planhash", "courseid", "chaptercmid", "resourcecmid", "action", "role", "sha256"}
    expected_action = source["expected_action"]
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != expectedhash)
            or type(result["courseid"]) is not int or result["courseid"] != source["parameters"]["courseid"]
            or type(result["chaptercmid"]) is not int or result["chaptercmid"] != source["parameters"]["chaptercmid"]
            or type(result["resourcecmid"]) is not int or result["resourcecmid"] < 0
            or result["action"] != expected_action or result["role"] != source["parameters"]["role"]
            or result["sha256"] != source["parameters"]["sha256"]):
        raise ApiError("Moodle returned an invalid primary tutorial resource result")
    expected_cmid = source["expected_resourcecmid"]
    if expected_cmid is not None and result["resourcecmid"] != expected_cmid:
        raise ApiError("Primary tutorial result differs from the reviewed resource identity")
    if ((dryrun and expected_action == "create" and result["resourcecmid"] != 0)
            or (not dryrun and result["resourcecmid"] <= 0)
            or (dryrun and expected_action != "create" and result["resourcecmid"] <= 0)):
        raise ApiError("Primary tutorial result has an inconsistent resource module ID")
    return result


def validate_primary_resource_delete(result, dryrun, source, expectedhash=""):
    fields = {"dryrun", "planhash", "courseid", "chaptercmid", "resourcecmid", "idnumber", "action", "sha256"}
    parameters = source["parameters"]
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != expectedhash)
            or type(result["courseid"]) is not int or result["courseid"] != parameters["courseid"]
            or type(result["chaptercmid"]) is not int or result["chaptercmid"] != parameters["chaptercmid"]
            or type(result["resourcecmid"]) is not int or result["resourcecmid"] != parameters["resourcecmid"]
            or not isinstance(result["idnumber"], str) or result["idnumber"] != parameters["idnumber"]
            or result["action"] != "delete"
            or not isinstance(result["sha256"], str)
            or result["sha256"] != parameters["expectedsha256"]):
        raise ApiError("Moodle returned an invalid primary tutorial deletion result")
    return result


def validate_managed(result, courseid):
    fields = {"course", "enrolmentcount", "subjects", "chaptersections", "sections", "modules", "files",
              "quizzes", "warnings", "snapshotsha256"}
    course_fields = {"id", "idnumber", "categoryid", "shortname", "fullname", "format", "visible", "lang"}
    if (not isinstance(result, dict) or set(result) != fields
            or not isinstance(result["course"], dict) or set(result["course"]) != course_fields
            or type(result["course"]["id"]) is not int or result["course"]["id"] != courseid
            or type(result["course"]["categoryid"]) is not int or result["course"]["categoryid"] <= 0
            or result["course"]["visible"] not in (0, 1) or type(result["course"]["visible"]) is not int
            or any(not isinstance(result["course"][key], str) for key in course_fields - {"id", "categoryid", "visible"})
            or type(result["enrolmentcount"]) is not int or result["enrolmentcount"] < 0
            or not isinstance(result["warnings"], list) or any(not isinstance(w, str) for w in result["warnings"])
            or not isinstance(result["snapshotsha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", result["snapshotsha256"])):
        raise ApiError("Invalid managed course inspection")
    shapes = {
        "subjects": ({"key", "sectionid"}, {"sectionid"}, set()),
        "chaptersections": ({"identity", "sectionid"}, {"sectionid"}, set()),
        "sections": ({"id", "number", "name", "visible", "component", "itemid"},
                     {"id", "number", "visible", "itemid"}, set()),
        "modules": ({"id", "module", "instanceid", "sectionid", "contextid", "idnumber", "name",
                     "visible", "deletioninprogress"},
                    {"id", "instanceid", "sectionid", "contextid", "visible", "deletioninprogress"}, set()),
        "files": ({"id", "cmid", "filearea", "itemid", "filepath", "filename", "filesize", "contenthash", "sha256"},
                  {"id", "cmid", "itemid", "filesize"}, set()),
        "quizzes": ({"cmid", "id", "grade", "sumgrades", "behaviour", "attemptcount", "slots"},
                    {"cmid", "id", "attemptcount"}, {"grade", "sumgrades"}),
    }
    for kind, (keys, integers, numbers) in shapes.items():
        if not isinstance(result[kind], list):
            raise ApiError(f"Invalid managed {kind}")
        seen = set()
        identity = "key" if kind == "subjects" else "identity" if kind == "chaptersections" else "id"
        for row in result[kind]:
            actual_keys = set(row) if isinstance(row, dict) else set()
            optional = {"managedidentity"} if kind == "modules" and "managedidentity" in actual_keys else set()
            if (not isinstance(row, dict) or actual_keys != keys | optional
                    or any(type(row[k]) is not int or row[k] < 0 for k in integers)
                    or any(type(row[k]) not in (int, float) or not math.isfinite(row[k]) or row[k] < 0 for k in numbers)
                    or any(not isinstance(row[k], str) for k in keys - integers - numbers - {"slots"})
                    or (optional and not isinstance(row["managedidentity"], str))
                    or row[identity] in seen or (identity == "id" and row["id"] <= 0)):
                raise ApiError(f"Invalid or duplicate managed {kind} record")
            seen.add(row[identity])
    modules = {m["id"]: m for m in result["modules"]}
    slots_seen = set()
    for quiz in result["quizzes"]:
        if (quiz["cmid"] not in modules or modules[quiz["cmid"]]["module"] != "quiz"
                or modules[quiz["cmid"]]["instanceid"] != quiz["id"] or not isinstance(quiz["slots"], list)):
            raise ApiError("Quiz does not belong to the inspected modules")
        for slot in quiz["slots"]:
            keys = {"id", "slot", "page", "maxmark", "referencekind", "entryid", "version",
                    "questionid", "questionstatus", "sourcecontextid"}
            if (not isinstance(slot, dict) or set(slot) != keys
                    or any(type(slot[k]) is not int or slot[k] < 0 for k in keys - {"maxmark", "referencekind", "questionstatus"})
                    or slot["id"] <= 0 or slot["slot"] <= 0 or slot["id"] in slots_seen
                    or slot["referencekind"] not in ("pinned", "latest", "random", "missing")
                    or not isinstance(slot["questionstatus"], str)
                    or type(slot["maxmark"]) not in (int, float) or not math.isfinite(slot["maxmark"]) or slot["maxmark"] < 0):
                raise ApiError("Invalid managed slot observation")
            slots_seen.add(slot["id"])
    for file in result["files"]:
        if (file["cmid"] not in modules or modules[file["cmid"]]["module"] != "resource"
                or not re.fullmatch(r"[0-9a-f]{40}", file["contenthash"])
                or not re.fullmatch(r"[0-9a-f]{64}", file["sha256"])):
            raise ApiError("Invalid inspected resource identity or hash")
    return result


def load_course_proposal(template):
    spec = importlib.util.spec_from_file_location("shared_chapter_template", Path(__file__).with_name("moodle-template-plan.py"))
    if spec is None or spec.loader is None:
        raise ApiError("Cannot load template validation")
    planner = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(planner)
    except ModuleNotFoundError as exc:
        if exc.name == "yaml":
            raise ApiError("Template commands require the existing PyYAML dependency") from None
        raise
    return planner.load_proposal(template)


def primary_chapter_source(plan_path, template_path, artifact_root, chapter_id, course_id, native_idnumber=None):
    if plan_path.stat().st_size > 20 * 1024 * 1024:
        raise ApiError("Native template plan exceeds 20 MiB")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ApiError("Native template plan must be a JSON object")
    supplied_planhash = plan.get("planhash")
    unsigned = dict(plan)
    unsigned.pop("planhash", None)
    actual_planhash = hashlib.sha256(json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if (plan.get("document_type") != "moodle-template-dry-run" or plan.get("schema_version") != 1
            or plan.get("readonly") is not True or plan.get("apply_supported") is not False
            or not isinstance(supplied_planhash, str) or supplied_planhash != actual_planhash):
        raise ApiError("Plan is not an intact, read-only native template report")
    proposal, template_hash = load_course_proposal(template_path)
    course = proposal["course"]
    target_course = plan.get("target", {}).get("course") if isinstance(plan.get("target"), dict) else None
    expected_course = {
        "id": course_id, "idnumber": course["idnumber"] if native_idnumber is None else native_idnumber,
        "fullname": course["fullname"], "visible": 0, "format": "topics",
    }
    if "shortname" in course:
        expected_course["shortname"] = course["shortname"]
    if (course_id <= 1
            or plan.get("template_sha256") != template_hash
            or not isinstance(target_course, dict)
            or set(target_course) != {"id", "idnumber", "fullname", "shortname", "visible", "format"}
            or any(target_course.get(key) != value for key, value in expected_course.items())
            or not isinstance(target_course.get("shortname"), str)
            or not target_course["shortname"].strip()):
        raise ApiError("Plan, proposal and explicit hidden managed course do not match")
    chapters = [(subject, chapter) for subject in proposal["subjects"] for chapter in subject["chapters"]
                if chapter.get("id") == chapter_id]
    if len(chapters) != 1:
        raise ApiError("Chapter identity must resolve exactly once in the reviewed proposal")
    subject, chapter = chapters[0]
    chapter_index = next(index for index, item in enumerate(subject["chapters"]) if item["id"] == chapter_id)
    if (chapter.get("placeholder") is not False or not isinstance(chapter.get("title"), str)
            or not chapter["title"].strip()):
        raise ApiError("Placeholder or untitled chapters cannot be provisioned")
    subject_key = course["id"] + ":" + subject["id"]
    operations = plan.get("operations")
    if not isinstance(operations, list):
        raise ApiError("Native template plan has no operations list")

    def exact_operation(kind, key):
        matches = [item for item in operations
                   if isinstance(item, dict) and item.get("kind") == kind and item.get("key") == key]
        if len(matches) != 1:
            raise ApiError(f"Plan must contain exactly one {kind} operation for this chapter")
        return matches[0]

    subject_op = exact_operation("subject-section", subject_key)
    chapter_op = exact_operation("chapter-subsection", chapter["idnumber"])
    quiz_op = exact_operation("quiz-shell", chapter["quiz_idnumber"])
    def candidate_state(operation):
        action, candidates = operation.get("action"), operation.get("candidate_ids")
        return ((action == "propose-create" and candidates == [])
                or (action == "review-existing" and isinstance(candidates, list)
                    and len(candidates) == 1 and type(candidates[0]) is int and candidates[0] > 0))

    if (subject_op.get("name") != subject["title"] or not candidate_state(subject_op)
            or chapter_op.get("name") != chapter["title"] or chapter_op.get("parent") != subject_key
            or not candidate_state(chapter_op)
            or quiz_op.get("name") != chapter["title"] + " - Chapter Quiz"
            or quiz_op.get("parent") != chapter["idnumber"] or not candidate_state(quiz_op)):
        raise ApiError("Subject, chapter or empty-quiz operation is not eligible for create-only provisioning")
    question_files = quiz_op.get("question_files")
    if not isinstance(question_files, list):
        raise ApiError("Quiz shell plan has no verified source inventory")
    root = artifact_root.resolve(strict=True)
    verified = [item for item in question_files if isinstance(item, dict) and item.get("status") == "verified"]
    if not verified:
        raise ApiError("At least one question XML must be verified before an empty quiz shell is created")
    question_count = 0
    for item in verified:
        relative = item.get("path")
        digest = item.get("expected_sha256")
        if (not isinstance(relative, str) or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ApiError("Verified question inventory contains an invalid path or checksum")
        source = (root / relative).resolve()
        if not source.is_relative_to(root) or not source.is_file() or source.stat().st_size > 20 * 1024 * 1024:
            raise ApiError("A verified question XML is missing or outside the artifact root")
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ApiError("Question XML changed after native template planning")
        count = item.get("question_count")
        if type(count) is not int or count < 1:
            raise ApiError("Verified question inventory has an invalid question count")
        question_count += count
    if quiz_op.get("available_question_count") != question_count:
        raise ApiError("Question inventory count differs from the reviewed native plan")
    return {
        "parameters": {
            "courseid": course_id, "templatehash": template_hash, "chapterid": chapter_id,
            "title": chapter["title"], "chapteridnumber": chapter["idnumber"],
            "quizidnumber": chapter["quiz_idnumber"],
            "previouschapters": [item["idnumber"] for item in subject["chapters"][:chapter_index]],
        },
        "planhash": supplied_planhash,
        "subjectkey": subject["id"],
        "reviewed_candidates": {
            "subjectsectionid": next(iter(subject_op["candidate_ids"]), 0),
            "chaptercmid": next(iter(chapter_op["candidate_ids"]), 0),
            "quizcmid": next(iter(quiz_op["candidate_ids"]), 0),
        },
    }


def validate_primary_chapter(result, dryrun, parameters, expectedhash):
    fields = {"dryrun", "planhash", "courseid", "subjectsectionid", "chaptercmid", "quizcmid",
              "chapterid", "chapteridnumber", "quizidnumber", "currenttitle", "currentquizname", "action"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or (not dryrun and result["planhash"] != expectedhash)
            or type(result["courseid"]) is not int or result["courseid"] != parameters["courseid"]
            or any(type(result[key]) is not int or result[key] < 0
                   for key in ("subjectsectionid", "chaptercmid", "quizcmid"))
            or result["chapterid"] != parameters["chapterid"]
            or result["chapteridnumber"] != parameters["chapteridnumber"]
            or result["quizidnumber"] != parameters["quizidnumber"]
            or not isinstance(result["currenttitle"], str) or not isinstance(result["currentquizname"], str)
            or bool(result["currenttitle"]) != bool(result["chaptercmid"])
            or bool(result["currentquizname"]) != bool(result["quizcmid"])
            or (result["currenttitle"] and result["currenttitle"].lower() != parameters["title"].lower())
            or (result["currentquizname"] and result["currentquizname"] not in
                (result["currenttitle"] + " - Chapter Quiz", result["currenttitle"] + " - Chapter quiz"))
            or result["action"] not in ("create", "keep", "update")
            or (not dryrun and min(result["subjectsectionid"], result["chaptercmid"], result["quizcmid"]) <= 0)
            or (result["action"] in ("keep", "update")
                and min(result["subjectsectionid"], result["chaptercmid"], result["quizcmid"]) <= 0)
            or (result["action"] == "keep" and result["currenttitle"] != parameters["title"])
            or (result["action"] == "keep" and result["currentquizname"] != parameters["title"] + " - Chapter Quiz")
            or (result["action"] == "update" and dryrun
                and (result["currenttitle"].lower() != parameters["title"].lower()
                     or (result["currenttitle"] == parameters["title"]
                         and result["currentquizname"] == parameters["title"] + " - Chapter Quiz")))
            or (result["action"] == "update" and not dryrun
                and (result["currenttitle"] != parameters["title"]
                     or result["currentquizname"] != parameters["title"] + " - Chapter Quiz"))):
        raise ApiError("Moodle returned an invalid primary chapter structure result")
    return result


def primary_chapter_batch_scope(plan_path, template_path, artifact_root, chapter_ids, course_id, base,
                                native_idnumber=None):
    if not chapter_ids or len(chapter_ids) > 250 or len(set(chapter_ids)) != len(chapter_ids):
        raise ApiError("Select 1-250 distinct chapter identities")
    proposal, template_hash = load_course_proposal(template_path)
    ordered = [chapter["id"] for subject in proposal["subjects"] for chapter in subject["chapters"]]
    selected = set(chapter_ids)
    if [chapter_id for chapter_id in ordered if chapter_id in selected] != chapter_ids:
        raise ApiError("Selected chapters must exist exactly once and follow template order")
    operations = []
    for chapter_id in chapter_ids:
        source = primary_chapter_source(plan_path, template_path, artifact_root, chapter_id, course_id,
                                        native_idnumber)
        if source["parameters"]["templatehash"] != template_hash:
            raise ApiError("Template changed during batch planning")
        operations.append({"subjectkey": source["subjectkey"], "native_planhash": source["planhash"],
                           "parameters": source["parameters"], "reviewed_candidates": source["reviewed_candidates"]})
    scope = {
        "schema_version": 1, "document_type": "moodle-primary-chapter-batch-review",
        "site_url": base.rstrip("/"), "courseid": course_id, "template_sha256": template_hash,
        "allowed_actions": ["create", "keep"], "operations": operations,
    }
    scope["batchhash"] = hashlib.sha256(json.dumps(
        scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return scope


def write_batch_event(stream, event):
    stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def verify_batch_review(path, scope, expected_hash):
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ApiError("Batch review exceeds 20 MiB")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ApiError("Batch review contains duplicate JSON keys")
            result[key] = value
        return result

    review = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if (json.dumps(review, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            != json.dumps(scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            or expected_hash != scope["batchhash"]):
        raise ApiError("Batch inputs differ from the exact reviewed scope")


def resolve_course_category_path(category_path, categories):
    parent_id = 0
    parent_identity = ""
    unresolved_parent = False
    result = []
    conflicts = []
    for node in category_path:
        matches = [category for category in categories if category["idnumber"] == node["idnumber"]]
        if len(matches) > 1:
            conflicts.append({"id": 0, "fields": ["duplicate-category-idnumber"]})
            result.append({**node, "parentidentity": parent_identity, "parentid": parent_id,
                           "categoryid": 0, "action": "blocked"})
            unresolved_parent = True
            parent_id = 0
            parent_identity = node["identity"]
            continue
        if matches:
            match = matches[0]
            if unresolved_parent or match["parent"] != parent_id or match["name"] != node["name"]:
                conflicts.append({"id": match["id"], "fields": ["category-identity-parent-or-name-mismatch"]})
                result.append({**node, "parentidentity": parent_identity, "parentid": parent_id,
                               "categoryid": match["id"], "action": "blocked"})
                unresolved_parent = True
                parent_id = 0
            else:
                result.append({**node, "parentidentity": parent_identity, "parentid": parent_id,
                               "categoryid": match["id"], "action": "keep"})
                parent_id = match["id"]
            parent_identity = node["identity"]
            continue

        same_name = ([] if unresolved_parent else [
            category for category in categories
            if category["parent"] == parent_id and category["name"].casefold() == node["name"].casefold()
        ])
        if same_name:
            conflicts.extend({"id": category["id"], "fields": ["unmanaged-category-name-match"]}
                             for category in same_name)
            action = "review-existing"
        else:
            action = "create"
        result.append({**node, "parentidentity": parent_identity, "parentid": parent_id,
                       "categoryid": 0, "action": action})
        unresolved_parent = True
        parent_id = 0
        parent_identity = node["identity"]

    leaf_id = result[-1]["categoryid"] if result and result[-1]["action"] == "keep" else 0
    return result, leaf_id, conflicts


def build_course_shell_plan(proposal, template_hash, catalog, site_url, shortname, course_id):
    if proposal["course"].get("role") is not None:
        raise ApiError("Role shells use manage-course-catalog.py; legacy course adoption is not supported")
    catalog = validate_catalog(catalog)
    if (course_id is not None and (type(course_id) is not int or course_id <= 1)):
        raise ApiError("An existing target must be an explicit non-site-home course ID")
    if (not isinstance(shortname, str) or not shortname or shortname != shortname.strip()
            or len(shortname) > 100 or any(ord(char) < 32 or ord(char) == 127 for char in shortname)):
        raise ApiError("Short name must be nonempty, trimmed and at most 100 characters without control characters")
    course = proposal["course"]
    categorypath, category_id, category_conflicts = resolve_course_category_path(
        course["category_path"], catalog["categories"])
    desired = {"categoryid": category_id, "shortname": shortname, "fullname": course["fullname"],
               "idnumber": course["idnumber"], "visible": 0}
    targets = [row for row in catalog["courses"] if row["id"] == course_id] if course_id is not None else []
    if course_id is not None and len(targets) != 1:
        raise ApiError("The explicit course is not present in the visible catalog")
    target = targets[0] if targets else None
    conflicts = []
    for row in catalog["courses"]:
        if target and row["id"] == target["id"]:
            continue
        fields = [key for key in ("idnumber", "shortname")
                  if row[key] and row[key].casefold() == desired[key].casefold()]
        if fields:
            conflicts.append({"id": row["id"], "fields": fields})
    if target:
        if target["idnumber"] != desired["idnumber"]:
            conflicts.append({"id": target["id"], "fields": ["target-idnumber-mismatch"]})
        if target["visible"] != 0:
            conflicts.append({"id": target["id"], "fields": ["target-not-hidden"]})
        if not category_id or target["categoryid"] != category_id:
            conflicts.append({"id": target["id"], "fields": ["target-category-mismatch"]})
    conflicts.extend(category_conflicts)
    differences = {key: {"current": target[key], "proposed": value}
                   for key, value in desired.items() if target and target[key] != value}
    action = ("blocked" if conflicts else "review-create" if target is None
              else "review-update" if differences else "review-unchanged")
    plan = {
        "schema_version": 1, "document_type": "moodle-course-shell-plan",
        "readonly": True, "apply_supported": False, "adoption_performed": False,
        "site_url": site_url.rstrip("/"), "template_sha256": template_hash,
        "course_identity": course["id"], "category_path": categorypath, "target": target,
        "desired": desired, "differences": differences, "conflicts": conflicts, "action": action,
        "limitations": [
            "Catalog visibility and Moodle warnings can limit collision detection; verify with an administrator.",
            "The catalog does not verify course ownership, format, enrolments, attempts or concurrent changes.",
            "This is review-only and does not authorize creation, updates, adoption or deletion.",
        ],
    }
    plan["planhash"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8")).hexdigest()
    return plan


def load_target_mapping(path, base, proposal, template_hash):
    if path.stat().st_size > 1024 * 1024:
        raise ApiError("Target mapping exceeds 1 MiB")
    mapping = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(mapping, dict)
            or set(mapping) != {"schema_version", "document_type", "status", "site_url",
                                "template_sha256", "course_identity", "target"}
            or type(mapping["schema_version"]) is not int or mapping["schema_version"] != 1
            or mapping["document_type"] != "moodle-course-target-mapping" or mapping["status"] != "review-only"
            or mapping["site_url"] != base.rstrip("/") or mapping["template_sha256"] != template_hash
            or mapping["course_identity"] != proposal["course"]["id"]
            or not isinstance(mapping["target"], dict)
            or set(mapping["target"]) != {"id", "idnumber", "categoryid", "shortname", "fullname", "format", "visible", "lang"}
            or type(mapping["target"]["id"]) is not int or mapping["target"]["id"] <= 1
            or type(mapping["target"]["categoryid"]) is not int or mapping["target"]["categoryid"] <= 0
            or type(mapping["target"]["visible"]) is not int or mapping["target"]["visible"] not in (0, 1)
            or any(not isinstance(mapping["target"][k], str) for k in
                   ("idnumber", "shortname", "fullname", "format", "lang"))):
        raise ApiError("Invalid, stale or wrong-site review-only target mapping")
    return mapping


def inspect_managed_command(args, client, parser):
    if ((args.target_mapping and (not args.template or args.expected_idnumber))
            or (not args.target_mapping and args.expected_idnumber is None)
            or (args.mapping_output and not args.template)):
        parser.error("Use --course-id with --expected-idnumber, or --target-mapping with --template; mapping output needs a template")
    proposal, template_hash = load_course_proposal(args.template) if args.template else (None, None)
    mapping = load_target_mapping(args.target_mapping, args.url, proposal, template_hash) if args.target_mapping else None
    courseid = mapping["target"]["id"] if mapping else args.course_id
    if courseid <= 1:
        parser.error("Managed inspection requires an explicit non-site-home course")
    if args.mapping_output and args.mapping_output.resolve() == args.output.resolve():
        parser.error("Inspection and mapping outputs must be distinct")
    with ExitStack() as stack:
        streams = {}
        for key, path in (("report", args.output), ("mapping", args.mapping_output)):
            if path:
                streams[key] = stack.enter_context(os.fdopen(
                    os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"))
        snapshot = validate_managed(client.call("inspect_managed", courseid=courseid), courseid)
        if mapping:
            if snapshot["course"] != mapping["target"]:
                raise ApiError("Mapped target identity/metadata changed; review a fresh inspection")
        elif snapshot["course"]["idnumber"] != args.expected_idnumber:
            raise ApiError("Inspected course idnumber differs from the explicit expected identity")
        target = {
            "schema_version": 1, "document_type": "moodle-course-target-mapping", "status": "review-only",
            "site_url": args.url.rstrip("/"), "template_sha256": template_hash,
            "course_identity": proposal["course"]["id"], "target": snapshot["course"],
        } if proposal else None
        report = {"schema_version": 1, "document_type": "moodle-managed-course-inspection",
                  "site_url": args.url.rstrip("/"), "adoption_performed": False, "apply_supported": False,
                  "target_mapping": target, "snapshot": snapshot}
        streams["report"].write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        if "mapping" in streams:
            streams["mapping"].write(json.dumps(target, ensure_ascii=False, indent=2) + "\n")
    print(f"Read-only inspection: {len(snapshot['modules'])} modules, {len(snapshot['quizzes'])} quizzes, "
          f"{len(snapshot['warnings'])} warnings; saved {args.output}")


def shared_quiz_source(path, chapter_id, base):
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ApiError("Import report exceeds 2 MiB")
    report = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(report, dict) or report.get("status") != "imported-and-verified"
            or report.get("site_url") != base.rstrip("/")
            or not isinstance(report.get("bank"), dict) or report["bank"].get("modname") != "qbank"
            or type(report["bank"].get("contextid")) is not int or report["bank"]["contextid"] <= 0
            or not isinstance(report.get("files"), list)):
        raise ApiError("A verified import report for this site's shared bank is required")
    files = [item for item in report["files"] if isinstance(item, dict) and item.get("chapter_id") == chapter_id]
    if len(files) != 1:
        raise ApiError("Chapter must identify exactly one audited import file")
    item = files[0]
    if (type(item.get("importid")) is not int or item["importid"] <= 0
            or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
            or item.get("grade_and_type_verified") is not True or item.get("ready_version") != 1
            or not isinstance(item.get("questionids"), list) or not 1 <= len(item["questionids"]) <= 100
            or any(type(qid) is not int or qid <= 0 for qid in item["questionids"])
            or len(set(item["questionids"])) != len(item["questionids"])
            or not isinstance(item.get("entryids"), list) or len(item["entryids"]) != len(item["questionids"])
            or any(type(eid) is not int or eid <= 0 for eid in item["entryids"])
            or len(set(item["entryids"])) != len(item["entryids"])
            or item.get("questioncount") != len(item["questionids"])
            or not isinstance(item.get("categories"), list) or len(item["categories"]) != 1
            or not isinstance(item["categories"][0], dict)
            or not isinstance(item["categories"][0].get("path"), str)):
        raise ApiError("Invalid or unverified audited chapter import")
    category = item["categories"][0]["path"]
    if not re.fullmatch(r"\$module\$/top/ncert-exemplar-question-bank/class(?:11|12)/"
                        r"(?:physics|chemistry|biology)/(?:keep|leep)[0-9]{3}/english(?:_bengali|_hindi)?", category):
        raise ApiError("Unsupported shared-bank Exemplar category path")
    return item, {"bankcontextid": report["bank"]["contextid"], "importid": item["importid"],
                  "sourcesha256": item["sha256"], "categorypath": category.removeprefix("$module$/top/")}


def course_identity_match(course_identity):
    match = re.fullmatch(
        r"(neet-ug|jee-main|jee-advanced|wbjee):([a-z0-9][a-z0-9-]*):class(11|12):"
        r"(english(?:\+(?:bengali|hindi))?)", course_identity) if isinstance(course_identity, str) else None
    if match and not (
        (match[1] == "jee-advanced" and match[4] == "english+bengali")
        or (match[1] == "wbjee" and match[4] == "english+hindi")
    ):
        return (course_identity, *match.groups(), "")
    role = re.fullmatch(
        r"bosonance-course-(neet-ug|jee-main|jee-advanced|wbjee)-([a-z0-9]+(?:-[a-z0-9]+)*)"
        r"-class(11|12)-(biology|mathematics|physics|chemistry)-"
        r"(english(?:-(?:bengali|hindi))?)-(online(?:-cbt(?:-classroom)?)?)",
        course_identity) if isinstance(course_identity, str) else None
    if role and not (
        (role[1] == "neet-ug" and role[4] == "mathematics")
        or (role[1] != "neet-ug" and role[4] == "biology")
        or (role[1] == "jee-advanced" and role[5] == "english-bengali")
        or (role[1] == "wbjee" and role[5] == "english-hindi")
    ):
        return (course_identity, role[1], role[2], role[3], role[5].replace("-", "+"), role[4])
    return None


def chapter_belongs_to_course(chapter_id, identity):
    subjects = (re.escape(identity[5]) if identity[5] else
                "physics|chemistry|biology" if identity[1] == "neet-ug" else "physics|chemistry|mathematics")
    prefix = f"{identity[1]}:{identity[2]}:class{identity[3]}"
    return isinstance(chapter_id, str) and re.fullmatch(
        re.escape(prefix) + r":(?:" + subjects + r"):[a-z0-9]+(?:-[a-z0-9]+)*", chapter_id) is not None


def primary_plan_context(plan_path, chapter_id, base, course_id, approve_shared_parent, native_idnumber=None):
    if plan_path.stat().st_size > 10 * 1024 * 1024:
        raise ApiError("Primary-content plan exceeds 10 MiB")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    planhash = plan.get("planhash") if isinstance(plan, dict) else None
    planbody = {key: value for key, value in plan.items() if key != "planhash"} if isinstance(plan, dict) else {}
    calculated = hashlib.sha256(json.dumps(planbody, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()
    course_identity = plan.get("course_identity", "neet-ug:ncert:class11:english") if isinstance(plan, dict) else ""
    identity_match = course_identity_match(course_identity)
    if (not isinstance(plan, dict) or plan.get("document_type") != "moodle-primary-content-plan"
            or plan.get("site_url") != base.rstrip("/") or plan.get("readonly") is not True
            or plan.get("apply_supported") is not False or plan.get("content_writes_performed") is not False
            or not isinstance(planhash, str) or not re.fullmatch(r"[0-9a-f]{64}", planhash)
            or planhash != calculated or not isinstance(plan.get("target"), dict)
            or plan["target"].get("id") != course_id
            or not identity_match
            or (plan["target"].get("idnumber") != native_idnumber if native_idnumber is not None
                else plan["target"].get("idnumber") not in (
                    "bosonance:automation:shared-bank-pilot",
                    course_identity if identity_match and identity_match[5] else
                    "bcm:course:" + hashlib.sha256(course_identity.encode()).hexdigest()[:32]))
            or plan["target"].get("visible") != 0 or plan["target"].get("format") != "topics"):
        raise ApiError("A valid read-only plan for the exact hidden localhost pilot course is required")
    shared = plan["target"]["idnumber"] == "bosonance:automation:shared-bank-pilot"
    if shared and course_identity != "neet-ug:ncert:class11:english":
        raise ApiError("The shared-bank pilot only accepts its original course identity")
    if not chapter_belongs_to_course(chapter_id, identity_match):
        raise ApiError("Chapter identity does not belong to the reviewed course")
    if not isinstance(plan.get("chapters"), list) or not isinstance(plan.get("operations"), list):
        raise ApiError("Invalid primary-content plan structure")
    chapters = [chapter for subject in plan["chapters"] if isinstance(subject, dict)
                for chapter in subject.get("chapters", []) if isinstance(chapter, dict)
                and chapter.get("chapter_id") == chapter_id]
    operations = [operation for operation in plan["operations"] if isinstance(operation, dict)
                  and operation.get("source_chapter_id") == chapter_id]
    if len(chapters) != 1:
        raise ApiError("Chapter identity must resolve exactly once in the primary-content plan")
    chapter = chapters[0]
    if plan.get("layout") == "chapter-groups":
        chapterops = [operation for operation in operations if operation.get("kind") == "chapter-section"]
        if len(chapterops) != 1:
            raise ApiError("Chapter section operation must resolve exactly once")
        chapterop = chapterops[0]
        expected_identity = "bcm:chapter:" + hashlib.sha256(
            (chapter_id + ":" + identity_match[4]).encode()).hexdigest()[:32]
        if (chapter.get("chapter_action") != "keep-verified-managed"
                or type(chapter.get("chaptersectionid")) is not int or chapter["chaptersectionid"] <= 0
                or not isinstance(chapter.get("title"), str) or not chapter["title"].strip()
                or len(chapter["title"]) > 200
                or chapterop.get("identity") != expected_identity
                or chapterop.get("resolved_id") != chapter["chaptersectionid"]
                or chapterop.get("name") != chapter["title"]):
            raise ApiError("The exact reviewed chapter section is not ready")
        return plan, chapter, chapterop, operations
    chapterops = [operation for operation in operations if operation.get("kind") == "chapter-subsection"]
    if len(chapterops) != 1:
        raise ApiError("Chapter parent operation must resolve exactly once")
    chapterop = chapterops[0]
    if (chapter.get("chapter_action") not in ("keep-verified-managed", "review-shared-chapter-reuse")
            or type(chapter.get("chaptercmid")) is not int or chapter["chaptercmid"] <= 0
            or type(chapter.get("sectionid")) is not int or chapter["sectionid"] <= 0
            or not isinstance(chapter.get("title"), str) or not chapter["title"].strip()
            or len(chapter["title"]) > 200
            or chapterop.get("resolved_id") != chapter["chaptercmid"]
            or chapterop.get("child_section_id") != chapter["sectionid"]
            or chapterop.get("name") != chapter.get("title")):
        raise ApiError("The exact reviewed chapter parent is not ready")
    if chapter.get("chapter_action") == "review-shared-chapter-reuse" and not approve_shared_parent:
        raise ApiError("Shared Exemplar chapter reuse requires --approve-shared-parent")
    candidates = [candidate for candidate in chapterop.get("identity_candidates", [])
                  if isinstance(candidate, dict) and candidate.get("cmid") == chapter["chaptercmid"]]
    expected_identity = ("bcm:shared-chapter:" + chapter_id if shared else
                         "bcm:chapter:" + hashlib.sha256(
                             (chapter_id + ":" + identity_match[4]).encode()).hexdigest()[:32])
    expected_action = "review-shared-chapter-reuse" if shared else "keep-verified-managed"
    if (chapter.get("chapter_action") != expected_action or len(candidates) != 1
            or candidates[0].get("idnumber") != expected_identity
            or candidates[0].get("child_section_id") != chapter["sectionid"]):
        raise ApiError("The reviewed chapter candidate does not match the expected managed chapter identity")
    return plan, chapter, chapterop, operations


def primary_tutorial_source(plan_path, artifact_root, chapter_id, role, base, course_id, approve_shared_parent,
                            native_idnumber=None):
    plan, chapter, chapterop, operations = primary_plan_context(
        plan_path, chapter_id, base, course_id, approve_shared_parent, native_idnumber)
    matches = [operation for operation in operations
               if operation.get("kind") == "tutorial-resource" and operation.get("role") == role]
    if len(matches) != 1:
        raise ApiError("Tutorial role must resolve exactly once in the primary-content plan")
    operation = matches[0]
    asset = operation.get("asset")
    if plan.get("layout") == "chapter-groups":
        group = chapter.get("groups", {}).get("notes", {})
        groupop = [item for item in operations if item.get("kind") == "chapter-group-subsection"
                   and item.get("group_id") == "notes"]
        parent_cmid = group.get("groupcmid")
        parent_identity = group.get("identity")
        if (len(groupop) != 1 or groupop[0].get("action") != "keep-verified-managed"
                or type(parent_cmid) is not int or parent_cmid <= 0
                or groupop[0].get("resolved_id") != parent_cmid
                or groupop[0].get("identity") != parent_identity
                or groupop[0].get("parent_identity") != chapterop.get("identity")):
            raise ApiError("The exact reviewed Notes subsection is not ready")
    else:
        parent_cmid = chapter["chaptercmid"]
        parent_identity = chapterop.get("identity")
    if (role not in ("html", "pdf") or operation.get("action") not in (
                "conditional-create", "create-proposed", "fill-empty-shell",
                "keep-verified-content", "update-proposed")
            or not isinstance(operation.get("identity"), str)
            or not re.fullmatch(r"bcm:tutorial:[0-9a-f]{32}", operation["identity"])
            or operation.get("parent_cmid") != parent_cmid
            or operation.get("parent_identity") != parent_identity
            or operation.get("name") != chapter.get("title", "") + " (" + role.upper() + ")"
            or not isinstance(asset, dict) or asset.get("role") != role or asset.get("status") != "verified"
            or not isinstance(asset.get("path"), str)
            or not isinstance(asset.get("expected_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", asset["expected_sha256"])
            or asset.get("actual_sha256") != asset.get("expected_sha256")):
        raise ApiError("Tutorial operation is not checksum-verified or bound to the reviewed chapter")
    resolved_id = operation.get("resolved_id")
    candidates = operation.get("candidate_ids")
    if operation["action"] in ("conditional-create", "create-proposed"):
        if resolved_id is not None or candidates != []:
            raise ApiError("Tutorial create operation has unresolved existing-resource candidates")
    elif type(resolved_id) is not int or resolved_id <= 0 or candidates != [resolved_id]:
        raise ApiError("Existing tutorial resource is not an exact verified identity")
    relative = Path(asset["path"])
    course_identity = plan.get("course_identity", "neet-ug:ncert:class11:english")
    identity = course_identity_match(course_identity)
    if identity is None:
        raise ApiError("Unsupported tutorial course identity")
    _, exam, source_set, class_number, language, _ = identity
    level = "class" + class_number
    subject, chapter_slug = chapter_id.split(":")[3:]
    filename = chapter_slug + "_" + exam.replace("-", "_") + "_" + language.replace("+", "_") + "." + role
    pattern = (re.escape("/".join((exam, source_set, level, subject))) +
               r"/[a-z0-9][a-z0-9-]*/" + re.escape(chapter_slug + "/" + filename))
    if relative.is_absolute() or not re.fullmatch(pattern, relative.as_posix()):
        raise ApiError("Tutorial asset is outside the reviewed chapter and language content tree")
    root = artifact_root.resolve()
    source = (root / relative).resolve()
    if not source.is_relative_to(root):
        raise ApiError("Tutorial path escapes the explicit artifact root")
    if not source.is_file() or source.stat().st_size > 5 * 1024 * 1024:
        raise ApiError("Tutorial asset is missing or oversized")
    content = source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if not content or len(content) > 5 * 1024 * 1024 or digest != asset["expected_sha256"]:
        raise ApiError("Tutorial asset is empty, oversized, or changed since planning")
    if role == "html":
        try:
            html = content.decode("utf-8")
        except UnicodeError:
            raise ApiError("HTML tutorial must be UTF-8") from None
        if "<html" not in html.lower():
            raise ApiError("HTML tutorial must be a standalone HTML document")
    elif not content.startswith(b"%PDF-"):
        raise ApiError("PDF tutorial is missing its PDF header")
    return {
        "parameters": {
            "courseid": course_id, "chaptercmid": parent_cmid, "chapterid": chapter_id,
            "chaptertitle": chapter["title"], "role": role, "idnumber": operation["identity"],
            "filename": source.name, "contentbase64": base64.b64encode(content).decode("ascii"),
            "sha256": digest,
        },
        "expected_action": {"conditional-create": "create", "create-proposed": "create",
                            "fill-empty-shell": "fill", "keep-verified-content": "keep",
                            "update-proposed": "update"}[operation["action"]],
        "expected_resourcecmid": resolved_id,
        "planhash": plan["planhash"],
    }


def primary_tutorial_batch_scope(plan_path, artifact_root, items, base, course_id, approve_shared_parent,
                                 native_idnumber=None):
    if not items or len(items) > 100 or len(set(items)) != len(items):
        raise ApiError("Select 1-100 distinct chapter/role pairs")
    operations = []
    planhash = None
    for item in items:
        chapter_id, separator, role = item.rpartition("=")
        if not separator or role not in ("html", "pdf"):
            raise ApiError("Tutorial items must use chapter-id=html or chapter-id=pdf")
        source = primary_tutorial_source(plan_path, artifact_root, chapter_id, role, base, course_id,
                                         approve_shared_parent, native_idnumber)
        if planhash is not None and source["planhash"] != planhash:
            raise ApiError("Content plan changed during batch planning")
        planhash = source["planhash"]
        if source["expected_action"] == "update":
            raise ApiError("Tutorial updates require a separately reviewed single-item operation")
        operations.append({
            "parameters": {key: value for key, value in source["parameters"].items() if key != "contentbase64"},
            "expected_action": source["expected_action"],
            "expected_resourcecmid": source["expected_resourcecmid"],
        })
    scope = {
        "schema_version": 1, "document_type": "moodle-primary-tutorial-batch-review",
        "site_url": base.rstrip("/"), "courseid": course_id, "content_planhash": planhash,
        "approve_shared_parent": approve_shared_parent, "operations": operations,
    }
    scope["batchhash"] = hashlib.sha256(json.dumps(
        scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return scope


def primary_quiz_operation(plan_path, chapter_id, base, course_id, approve_shared_parent,
                           approve_existing_quiz, native_idnumber, quizkind, question_type=None):
    plan, chapter, chapterop, operations = primary_plan_context(
        plan_path, chapter_id, base, course_id, approve_shared_parent, native_idnumber)
    if quizkind not in ("chapter", "exemplar", "pattern"):
        raise ApiError("Unsupported chapter quiz kind")
    if quizkind == "pattern":
        if (not isinstance(question_type, str) or len(question_type) > 100
                or not re.fullmatch(r"[a-z][a-z0-9_-]*", question_type)):
            raise ApiError("A valid --question-type is required for pattern quizzes")
        quizops = [operation for operation in operations
                   if operation.get("kind") == "pattern-quiz"
                   and operation.get("question_type") == question_type]
        idprefix = "quiz-pattern"
        expectedname = None
    else:
        if question_type is not None:
            raise ApiError("--question-type is only used with --quiz-kind pattern")
        quizops = [operation for operation in operations
                   if operation.get("kind") == ("primary-quiz" if quizkind == "chapter" else "exemplar-quiz")]
        idprefix = "quiz" if quizkind == "chapter" else "exemplar-quiz"
        expectedname = chapter.get("title", "") + " - Chapter Quiz" if quizkind == "chapter" \
            else "NCERT Exemplar Mock"
    if len(quizops) != 1:
        raise ApiError("Primary quiz operation must resolve exactly once")
    quizop = quizops[0]
    if plan.get("layout") == "chapter-groups":
        groupid = "exemplar" if quizkind == "exemplar" else "practice"
        group = chapter.get("groups", {}).get(groupid, {})
        groupops = [operation for operation in operations
                    if operation.get("kind") == "chapter-group-subsection"
                    and operation.get("group_id") == groupid]
        parent_cmid = group.get("groupcmid")
        parent_identity = group.get("identity")
        if (len(groupops) != 1 or groupops[0].get("action") != "keep-verified-managed"
                or type(parent_cmid) is not int or parent_cmid <= 0
                or groupops[0].get("resolved_id") != parent_cmid
                or groupops[0].get("identity") != parent_identity
                or groupops[0].get("parent_identity") != chapterop.get("identity")):
            raise ApiError("The exact reviewed quiz subsection is not ready")
    else:
        parent_cmid = chapter["chaptercmid"]
        parent_identity = chapterop.get("identity")
    if (quizop.get("action") not in ("conditional-empty-shell", "empty-shell-proposed", "review-existing")
            or quizop.get("parent_cmid") != parent_cmid
            or quizop.get("parent_identity") != parent_identity
            or (expectedname is not None and quizop.get("name") != expectedname)
            or not isinstance(quizop.get("name"), str) or not quizop["name"].strip()
            or not isinstance(quizop.get("identity"), str)
            or not re.fullmatch(r"bcm:" + idprefix + r":[0-9a-f]{32}", quizop["identity"])):
        raise ApiError("The primary quiz operation is not ready or its stable identity is invalid")
    if quizop.get("action") == "review-existing" and not approve_existing_quiz:
        raise ApiError("Existing primary quiz reuse requires --approve-existing-quiz")
    if (quizop.get("action") == "review-existing"
            and (type(quizop.get("resolved_id")) is not int or quizop["resolved_id"] <= 0)):
        raise ApiError("Reviewed existing primary quiz has no exact resolved module ID")
    expected_quizcmid = quizop.get("resolved_id")
    if expected_quizcmid is None or (type(expected_quizcmid) is int and expected_quizcmid == 0):
        expected_quizcmid = None
    elif type(expected_quizcmid) is not int or expected_quizcmid < 1:
        raise ApiError("Primary quiz operation has an invalid resolved module ID")
    return plan, chapter, quizop, expected_quizcmid


def audited_question_assets(assets, import_paths, artifact_root, bankcontextid):
    if not isinstance(assets, list) or not assets or any(
            not isinstance(asset, dict) or asset.get("status") != "verified"
            or not isinstance(asset.get("path"), str)
            or not isinstance(asset.get("expected_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", asset["expected_sha256"])
            or type(asset.get("question_count")) is not int or asset["question_count"] < 1
            for asset in assets):
        raise ApiError("Every primary question XML must be checksum-verified in the plan")
    if len({asset["expected_sha256"] for asset in assets}) != len(assets):
        raise ApiError("Primary question XML hashes must be unique")
    if len(import_paths) != len(assets):
        raise ApiError("Provide exactly one import result for every planned question XML")
    root = artifact_root.resolve()
    files_by_hash = {asset["expected_sha256"]: asset for asset in assets}
    reports = {}
    for path in import_paths:
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ApiError("An import result exceeds 2 MiB")
        report = json.loads(path.read_text(encoding="utf-8"))
        digest = report.get("sha256") if isinstance(report, dict) else None
        if digest not in files_by_hash or digest in reports:
            raise ApiError("Import results must uniquely match planned source XML hashes")
        reports[digest] = report
    imports = []
    expected_questions = []
    seen_importids = set()
    seen_questionids = set()
    categorypaths = set()
    total = 0
    for asset in assets:
        digest = asset["expected_sha256"]
        report = reports.get(digest)
        if report is None:
            raise ApiError("A planned primary XML has no matching import result")
        source = (root / asset["path"]).resolve()
        if not source.is_relative_to(root):
            raise ApiError("Question XML path escapes the explicit artifact root")
        if not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
            raise ApiError("A planned primary XML is missing, oversized, or changed")
        content = source.read_bytes()
        if (not content or len(content) > 10 * 1024 * 1024
                or hashlib.sha256(content).hexdigest() != digest):
            raise ApiError("A planned primary XML is missing, oversized, or changed")
        try:
            document = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise ApiError("A planned primary XML is malformed") from exc
        if document.tag != "quiz":
            raise ApiError("A planned primary XML must have a Moodle quiz root")
        currentpath = ""
        sourcequestions = []
        for node in document:
            if node.tag != "question":
                raise ApiError("Unexpected node in planned primary XML")
            if node.get("type") == "category":
                values = node.findall("category/text")
                if len(values) != 1 or not values[0].text:
                    raise ApiError("Invalid category directive in planned primary XML")
                currentpath = values[0].text.strip()
                continue
            qtype = node.get("type")
            qtype = "match" if qtype == "matching" else qtype
            grade = node.findtext("defaultgrade")
            try:
                maxmark = float(grade)
            except (TypeError, ValueError):
                raise ApiError("A planned primary question has no valid default mark") from None
            if qtype not in ("multichoice", "match", "numerical") or not math.isfinite(maxmark) or maxmark <= 0:
                raise ApiError("Unsupported primary question type or default mark")
            sourcequestions.append((qtype, maxmark, currentpath))
        categoryset = {question[2] for question in sourcequestions}
        if (len(sourcequestions) != asset["question_count"] or len(categoryset) != 1
                or not next(iter(categoryset)).startswith("$module$/top/")):
            raise ApiError("Question XML count or category path differs from the reviewed plan")
        categorypaths.update(categoryset)
        if (type(report.get("importid")) is not int or report["importid"] <= 0
                or report["importid"] in seen_importids
                or type(report.get("contextid")) is not int or report["contextid"] != bankcontextid
                or type(report.get("questioncount")) is not int or report["questioncount"] != len(sourcequestions)
                or report.get("duplicateoverride") is not False
                or not isinstance(report.get("categories"), list) or len(report["categories"]) != 1
                or not isinstance(report["categories"][0], dict)
                or report["categories"][0].get("path") != next(iter(categoryset))
                or type(report["categories"][0].get("categoryid")) is not int
                or report["categories"][0]["categoryid"] <= 0
                or not isinstance(report.get("questions"), list)
                or len(report["questions"]) != len(sourcequestions)):
            raise ApiError("Import result does not verify the audited source file")
        importedids = set()
        for index, (question, sourcequestion) in enumerate(zip(report["questions"], sourcequestions), 1):
            if (not isinstance(question, dict) or type(question.get("index")) is not int
                    or question["index"] != index or type(question.get("questionid")) is not int
                    or question["questionid"] <= 0 or question["questionid"] in importedids
                    or question["questionid"] in seen_questionids
                    or type(question.get("categoryid")) is not int
                    or question.get("categoryid") != report["categories"][0]["categoryid"]
                    or question.get("qtype") != sourcequestion[0]):
                raise ApiError("Imported question IDs or types differ from source XML")
            importedids.add(question["questionid"])
            seen_questionids.add(question["questionid"])
            expected_questions.append({
                "questionid": question["questionid"], "qtype": sourcequestion[0], "maxmark": sourcequestion[1],
            })
        if len(importedids) != len(sourcequestions):
            raise ApiError("Import result contains duplicate question IDs")
        imports.append({"importid": report["importid"], "sha256": digest})
        seen_importids.add(report["importid"])
        total += len(sourcequestions)
    if len(categorypaths) != 1 or total > 250:
        raise ApiError("Primary XML files must share one category path and stay within the 250-question cap")
    category = next(iter(categorypaths))
    return imports, expected_questions, category


ASSESSMENT_COURSE = "neet-ug:ncert:class12:english"
ASSESSMENT_KINDS = ("previous-year", "full-mock")
NEET_ASSESSMENT_PATTERNS = {
    "previous-year": re.compile(r"previous-year-question-bank/neet-ug/(?:[a-z0-9][a-z0-9-]*/){2,5}english"),
    "full-mock": re.compile(r"full-length-mock-papers/neet-ug/[0-9]{4}/english/test_[0-9]{3}/full_paper"),
}


def assessment_course_parts(course_identity):
    if not isinstance(course_identity, str):
        raise ApiError("Assessment course identity must specify exam, source set, class12 and languages")
    role = re.fullmatch(
        r"bosonance-course-(neet-ug|jee-main|jee-advanced|wbjee)-"
        r"(english(?:-(?:bengali|hindi))?)-exam-assessments-(online(?:-cbt(?:-classroom)?)?)", course_identity)
    if role:
        if ((role[1] == "jee-advanced" and role[2] == "english-bengali")
                or (role[1] == "wbjee" and role[2] == "english-hindi")):
            raise ApiError("Unsupported assessment language")
        return role[1], role[2].replace("-", "_")
    match = re.fullmatch(
        r"([a-z0-9]+(?:-[a-z0-9]+)*):([a-z0-9]+(?:-[a-z0-9]+)*):class12:"
        r"([a-z]+(?:\+[a-z]+)*)", course_identity)
    if not match or len(set(match[3].split("+"))) != len(match[3].split("+")):
        raise ApiError("Assessment course identity must specify exam, source set, class12 and languages")
    return match[1], match[3].replace("+", "_")


def assessment_asset(path, root, kind, course_identity):
    exam, language = assessment_course_parts(course_identity)
    if kind not in ASSESSMENT_KINDS:
        raise ApiError("Unsupported assessment kind")
    root = root.resolve(strict=True)
    source = path.resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
        raise ApiError("Assessment XML must be a file within its explicit root and at most 10 MiB")
    content = source.read_bytes()
    try:
        document = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ApiError(f"Malformed assessment XML: {source}") from exc
    if document.tag != "quiz":
        raise ApiError(f"Assessment XML must have a Moodle quiz root: {source}")
    category = ""
    paths = set()
    count = 0
    for node in document:
        if node.tag != "question":
            raise ApiError(f"Unexpected assessment XML node: {source}")
        if node.get("type") == "category":
            values = node.findall("category/text")
            if len(values) != 1 or not values[0].text:
                raise ApiError(f"Invalid assessment category: {source}")
            category = values[0].text.strip()
            continue
        qtype = "match" if node.get("type") == "matching" else node.get("type")
        try:
            mark = float(node.findtext("defaultgrade"))
        except (TypeError, ValueError):
            raise ApiError(f"Invalid assessment question mark: {source}") from None
        if qtype not in ("multichoice", "match", "numerical") or not math.isfinite(mark) or mark <= 0:
            raise ApiError(f"Unsupported assessment question type or mark: {source}")
        count += 1
        paths.add(category)
    if not 1 <= count <= 250 or len(paths) != 1:
        raise ApiError(f"Assessment must contain 1-250 questions in one category: {source}")
    fullcategory = next(iter(paths))
    prefix = "$module$/top/"
    category = fullcategory.removeprefix(prefix)
    if kind == "previous-year":
        pattern = (r"previous-year-question-bank/" + re.escape(exam)
                   + r"/(?:[a-z0-9][a-z0-9_-]*/){2,5}" + re.escape(language))
    else:
        pattern = (r"full-length-mock-papers/" + re.escape(exam)
                   + r"/[0-9]{4}/" + re.escape(language) + r"/test_[0-9]{3}/full_paper")
    if not fullcategory.startswith(prefix) or not re.fullmatch(pattern, category):
        raise ApiError(f"Assessment category does not match the selected kind: {source}")
    identity = "bcm:assessment:" + hashlib.sha256(
        f"{course_identity}:{kind}:{category}".encode()).hexdigest()[:32]
    return {
        "kind": kind, "path": source.relative_to(root).as_posix(), "categorypath": category,
        "identity": identity, "status": "verified",
        "expected_sha256": hashlib.sha256(content).hexdigest(), "question_count": count,
    }


def assessment_inventory_from_assets(previous_root, mock_root, assets, course_identity, template_sha256=None):
    assessment_course_parts(course_identity)
    if template_sha256 is not None and (not isinstance(template_sha256, str)
                                        or not re.fullmatch(r"[0-9a-f]{64}", template_sha256)):
        raise ApiError("Invalid assessment template hash")
    previous_root = previous_root.resolve(strict=True)
    mock_root = mock_root.resolve(strict=True)
    if not previous_root.is_dir() or not mock_root.is_dir() or not isinstance(assets, list):
        raise ApiError("Assessment roots and asset list are invalid")
    verified = []
    for kind, root, name in (("previous-year", previous_root, "Year"),
                             ("full-mock", mock_root, "Mock Test")):
        selected = [item for item in assets if isinstance(item, dict) and item.get("kind") == kind]
        if not selected:
            raise ApiError(f"Assessment inventory requires at least one {kind} paper")
        for sequence, item in enumerate(selected, 1):
            if not isinstance(item.get("path"), str):
                raise ApiError("Assessment path is invalid")
            current = assessment_asset(root / item["path"], root, kind, course_identity)
            current["name"] = item.get("name")
            legacy_name = f"{name} {sequence}"
            if (current["name"] != legacy_name and
                    (kind != "previous-year" or current["name"] !=
                     assessment_names.previous_year_name(current["categorypath"]))):
                raise ApiError("Assessment name does not match its source year or legacy sequence")
            if current != item:
                raise ApiError("Assessment XML or reviewed inventory changed")
            verified.append(current)
    if len(verified) != len(assets):
        raise ApiError("Assessment inventory contains unsupported items")
    if (len({item["identity"] for item in verified}) != len(verified)
            or len({item["expected_sha256"] for item in verified}) != len(verified)
            or len({item["name"] for item in verified}) != len(verified)):
        raise ApiError("Assessment categories, names and source hashes must be unique")
    inventory = {
        "schema_version": 1, "document_type": "moodle-assessment-inventory",
        "course_identity": course_identity,
        "roots": {"previous-year": str(previous_root), "full-mock": str(mock_root)},
        "assets": verified,
        "limitations": [
            "Full papers may cover the complete exam syllabus, not Class 12 only.",
            "All questions are included; historical optional-section rules are not represented.",
            "A zero answer fraction does not implement a wrong-answer deduction; no grading conversion is performed.",
            "XML integrity and category checks do not certify academic correctness or language fidelity.",
        ],
    }
    if template_sha256 is not None:
        inventory["template_sha256"] = template_sha256
    inventory["inventoryhash"] = hashlib.sha256(json.dumps(
        inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return inventory


def load_assessment_inventory(path):
    if path.stat().st_size > 1024 * 1024:
        raise ApiError("Assessment inventory exceeds 1 MiB")
    inventory = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(inventory, dict) or inventory.get("schema_version") != 1
            or inventory.get("document_type") != "moodle-assessment-inventory"
            or not isinstance(inventory.get("roots"), dict)
            or not all(isinstance(inventory["roots"].get(kind), str)
                       and Path(inventory["roots"][kind]).is_absolute() for kind in ASSESSMENT_KINDS)):
        raise ApiError("Invalid assessment inventory")
    rebuilt = assessment_inventory_from_assets(Path(inventory["roots"]["previous-year"]),
        Path(inventory["roots"]["full-mock"]), inventory.get("assets"), inventory.get("course_identity"),
        inventory.get("template_sha256"))
    if inventory != rebuilt:
        raise ApiError("Assessment inventory or source files changed")
    return inventory


def assessment_inventory(previous_root, mock_root, mock_paths, course_identity):
    exam, language = assessment_course_parts(course_identity)
    previous_root = previous_root.resolve(strict=True)
    mock_root = mock_root.resolve(strict=True)
    if isinstance(mock_paths, Path):
        mock_paths = [mock_paths]
    if not mock_paths:
        raise ApiError("Select at least one full mock XML")
    paper_root = previous_root / "previous-year-question-bank" / exam
    if not paper_root.is_dir():
        raise ApiError(f"Previous-year root must contain previous-year-question-bank/{exam}")
    suffix = f"_{exam.replace('-', '_')}_{language}.xml"
    paths = sorted(path for path in paper_root.rglob("*" + suffix)
                   if ".failed" not in path.relative_to(paper_root).parts)
    if not paths:
        raise ApiError(f"No previous-year papers found for {exam} and {language} with suffix {suffix}")
    assets = []
    for path in paths:
        asset = assessment_asset(path, previous_root, "previous-year", course_identity)
        asset["name"] = assessment_names.previous_year_name(asset["categorypath"])
        assets.append(asset)
    for sequence, mock_path in enumerate(mock_paths, 1):
        mock = assessment_asset(mock_path, mock_root, "full-mock", course_identity)
        mock["name"] = f"Mock Test {sequence}"
        assets.append(mock)
    return assessment_inventory_from_assets(previous_root, mock_root, assets, course_identity)


def assessment_quiz_source(inventory_path, identity, import_path, course_id, bankcontextid,
                           secondsperquestion, graceperiod):
    if inventory_path.stat().st_size > 1024 * 1024:
        raise ApiError("Assessment inventory exceeds 1 MiB")
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    if not isinstance(inventory, dict):
        raise ApiError("Invalid assessment inventory")
    unsigned = dict(inventory)
    digest = unsigned.pop("inventoryhash", None)
    actual = hashlib.sha256(json.dumps(unsigned, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    if (digest != actual or inventory.get("schema_version") != 1
            or inventory.get("document_type") != "moodle-assessment-inventory"
            or not isinstance(inventory.get("roots"), dict)
            or not isinstance(inventory.get("assets"), list)
            or course_id <= 1 or bankcontextid <= 0
            or not 1 <= secondsperquestion <= 3600 or not 1 <= graceperiod <= 3600):
        raise ApiError("Assessment inventory, course, bank or timing settings are invalid")
    if (inventory.get("course_identity") != ASSESSMENT_COURSE
            and not str(inventory.get("course_identity", "")).startswith("bosonance-course-")):
        raise ApiError("Assessment quiz provisioning supports only NEET-UG Class 12 English")
    assessment_course_parts(inventory.get("course_identity"))
    previous_assets = [item for item in inventory["assets"]
                       if isinstance(item, dict) and item.get("kind") == "previous-year"]
    mock_assets = [item for item in inventory["assets"]
                   if isinstance(item, dict) and item.get("kind") == "full-mock"]
    if (not previous_assets or not mock_assets
            or any(not isinstance(item.get("categorypath"), str)
                   or (item.get("name") != f"Year {index}" and item.get("name") !=
                       assessment_names.previous_year_name(item["categorypath"]))
                   for index, item in enumerate(previous_assets, 1))
            or any(item.get("name") != f"Mock Test {index}" for index, item in enumerate(mock_assets, 1))
            or any(not isinstance(item.get("name"), str) for item in previous_assets + mock_assets)
            or len({item.get("name") for item in previous_assets + mock_assets}) != len(inventory["assets"])):
        raise ApiError("Assessment inventory names must follow their section sequence")
    selected = [item for item in inventory["assets"] if isinstance(item, dict) and item.get("identity") == identity]
    if len(selected) != 1:
        raise ApiError("Assessment identity must match exactly one inventoried XML")
    asset = selected[0]
    kind = asset.get("kind")
    if kind not in ASSESSMENT_KINDS or not isinstance(inventory["roots"].get(kind), str):
        raise ApiError("Assessment kind or artifact root is invalid")
    root = Path(inventory["roots"][kind])
    if not isinstance(asset.get("path"), str) or not root.is_absolute():
        raise ApiError("Assessment path or artifact root is invalid")
    verified = assessment_asset(root / asset["path"], root, kind, inventory["course_identity"])
    verified["name"] = asset.get("name")
    if (verified != asset or (inventory["course_identity"] == ASSESSMENT_COURSE
                             and not NEET_ASSESSMENT_PATTERNS[kind].fullmatch(verified["categorypath"]))):
        raise ApiError("Assessment XML or reviewed inventory changed")
    imports, expected_questions, category = audited_question_assets([asset], [import_path], root, bankcontextid)
    if category != "$module$/top/" + asset["categorypath"]:
        raise ApiError("Audited import category differs from the inventory")
    return {
        "inventoryhash": digest, "expected_questions": expected_questions,
        "parameters": {
            "courseid": course_id, "kind": kind, "categorypath": asset["categorypath"],
            "quizname": asset["name"], "quizidnumber": identity, "bankcontextid": bankcontextid,
            "importid": imports[0]["importid"], "sourcesha256": imports[0]["sha256"],
            "secondsperquestion": secondsperquestion, "graceperiod": graceperiod,
        },
    }


def assessment_batch_scope(inventory_path, manifest_path, base, course_id, bankcontextid,
                           secondsperquestion, graceperiod):
    if manifest_path.stat().st_size > 1024 * 1024:
        raise ApiError("Assessment batch manifest exceeds 1 MiB")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or set(manifest) != {"items"} or not isinstance(manifest["items"], list)
            or not 1 <= len(manifest["items"]) <= 50):
        raise ApiError("Assessment batch manifest must contain 1-50 items")
    operations = []
    identities, importpaths = set(), set()
    inventoryhash = None
    for item in manifest["items"]:
        if (not isinstance(item, dict) or set(item) != {"identity", "import_result"}
                or not isinstance(item["identity"], str) or item["identity"] in identities
                or not isinstance(item["import_result"], str) or not item["import_result"]):
            raise ApiError("Each assessment batch item requires a distinct identity and import result")
        path = Path(item["import_result"]).resolve(strict=True)
        if path in importpaths:
            raise ApiError("Assessment batch import result paths must be distinct")
        identities.add(item["identity"])
        importpaths.add(path)
        source = assessment_quiz_source(inventory_path, item["identity"], path, course_id, bankcontextid,
                                        secondsperquestion, graceperiod)
        if inventoryhash is not None and inventoryhash != source["inventoryhash"]:
            raise ApiError("Assessment inventory changed during batch planning")
        inventoryhash = source["inventoryhash"]
        operations.append({"import_result": str(path), "parameters": source["parameters"],
                           "expected_questions": source["expected_questions"]})
    scope = {
        "schema_version": 1, "document_type": "moodle-assessment-batch-review",
        "site_url": base.rstrip("/"), "courseid": course_id, "bankcontextid": bankcontextid,
        "inventoryhash": inventoryhash, "operations": operations,
    }
    scope["batchhash"] = hashlib.sha256(json.dumps(
        scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return scope


def import_manifests(inspection_path, inventory_path, kind, artifact_root, result_dir):
    root = artifact_root.resolve(strict=True)
    results = result_dir.resolve(strict=True)
    if not root.is_dir() or not results.is_dir():
        raise ApiError("Artifact root and import result directory must exist")
    if kind in ("chapter", "exemplar"):
        if inspection_path is None or inventory_path is not None or inspection_path.stat().st_size > 20 * 1024 * 1024:
            raise ApiError("Chapter imports require one bounded template inspection")
        inspection = json.loads(inspection_path.read_text(encoding="utf-8"))
        course = inspection.get("course") if isinstance(inspection, dict) else None
        identity = course_identity_match(course.get("id")) if isinstance(course, dict) else None
        if (not isinstance(inspection, dict) or inspection.get("document_type") != "moodle-template-inspection"
                or inspection.get("readonly") is not True or not identity
                or course.get("exam") != identity[1] or course.get("source_set") != identity[2]
                or course.get("class") != int(identity[3])
                or course.get("languages") != identity[4].split("+")
                or not isinstance(inspection.get("chapters"), list) or not inspection["chapters"]):
            raise ApiError("Import inspection must target a supported course identity")
        if kind == "exemplar" and identity[1] != "neet-ug":
            raise ApiError("Exemplar imports require a NEET course")
        groups = []
        for chapter in inspection["chapters"]:
            if (not isinstance(chapter, dict) or not isinstance(chapter.get("id"), str)
                    or not chapter_belongs_to_course(chapter["id"], identity)
                    or chapter.get("subject") != chapter["id"].split(":")[3]):
                raise ApiError("Invalid chapter inspection")
            exemplar = chapter.get("exemplar_quiz", {})
            if kind == "exemplar" and (not isinstance(exemplar, dict) or exemplar.get("mapping_status") != "matched"):
                raise ApiError("Exemplar import requires a matched chapter association")
            assets = chapter.get("question_files") if kind == "chapter" else exemplar.get("question_files")
            if not isinstance(assets, list) or not assets:
                raise ApiError("Every selected chapter requires question XML")
            groups.append((chapter["id"], assets))
    else:
        if inspection_path is not None or inventory_path is None:
            raise ApiError("Full-paper imports require one reviewed assessment inventory")
        if inventory_path.stat().st_size > 1024 * 1024:
            raise ApiError("Assessment inventory exceeds 1 MiB")
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        if not isinstance(inventory, dict):
            raise ApiError("Invalid assessment inventory")
        unsigned = dict(inventory)
        digest = unsigned.pop("inventoryhash", None)
        actual = hashlib.sha256(json.dumps(unsigned, sort_keys=True, separators=(",", ":"),
                                           ensure_ascii=False).encode()).hexdigest()
        assessment_course_parts(inventory.get("course_identity"))
        if (digest != actual
                or inventory.get("document_type") != "moodle-assessment-inventory"
                or not isinstance(inventory.get("roots"), dict)
                or inventory.get("roots", {}).get(kind) != str(root)
                or not isinstance(inventory.get("assets"), list)):
            raise ApiError("Assessment inventory or selected root differs from review")
        groups = [(asset.get("identity"), [asset]) for asset in inventory["assets"]
                  if isinstance(asset, dict) and asset.get("kind") == kind]
        if not groups:
            raise ApiError("No assessments of the requested kind were inventoried")
    items, mapping, seen, identities = [], [], set(), set()
    for identity, assets in groups:
        if not isinstance(identity, str) or not identity or identity in identities:
            raise ApiError("Import groups must have distinct reviewed identities")
        identities.add(identity)
        reportpaths = []
        for asset in assets:
            if (not isinstance(asset, dict) or asset.get("status") != "verified"
                    or not isinstance(asset.get("path"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", str(asset.get("expected_sha256", "")))
                    or type(asset.get("question_count")) is not int or not 1 <= asset["question_count"] <= 250):
                raise ApiError("Import assets must have verified hashes and recorded counts")
            source = (root / asset["path"]).resolve(strict=True)
            if not source.is_relative_to(root) or not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
                raise ApiError("Import source must be a bounded file within the artifact root")
            raw = source.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != asset["expected_sha256"] or digest in seen:
                raise ApiError("Import XML changed or is duplicated in the selected inventory")
            try:
                document = ElementTree.fromstring(raw)
            except ElementTree.ParseError as exc:
                raise ApiError(f"Malformed import XML: {source}") from exc
            current, categories, count = "", set(), 0
            for node in document:
                if node.tag != "question":
                    raise ApiError("Unexpected import XML node")
                if node.get("type") == "category":
                    current = node.findtext("category/text", "").strip()
                else:
                    count += 1
                    categories.add(current)
            if (document.tag != "quiz" or count != asset["question_count"] or len(categories) != 1
                    or not next(iter(categories)).startswith("$module$/top/")):
                raise ApiError("Import XML count or category differs from the inspection")
            category = next(iter(categories))
            if kind in ("chapter", "exemplar"):
                parts = identity.split(":")
                language = course["languages"]
                language = "_".join(language)
                if kind == "chapter":
                    prefix = "$module$/top/chapterwise-question-bank/" + "/".join(parts[:4])
                    suffix = parts[4] + "/" + language
                    if not re.fullmatch(re.escape(prefix) + r"/[a-z0-9][a-z0-9-]*/" +
                                        re.escape(suffix), category):
                        raise ApiError("Chapter XML category differs from the reviewed course and chapter")
                else:
                    sourceid = asset.get("source_id")
                    if (not isinstance(sourceid, str)
                            or not re.fullmatch(re.escape(parts[2] + ":" + parts[3])
                                                + r":(?:keep|leep)[0-9]{3}", sourceid)
                            or category != "$module$/top/ncert-exemplar-question-bank/"
                                           + sourceid.replace(":", "/") + "/" + language):
                        raise ApiError("Exemplar XML category differs from the reviewed source association")
            if kind in ASSESSMENT_KINDS and category != "$module$/top/" + asset.get("categorypath", ""):
                raise ApiError("Assessment category differs from the inventory")
            if kind in ASSESSMENT_KINDS:
                verified = assessment_asset(source, root, kind, inventory["course_identity"])
                verified["name"] = asset.get("name")
                if verified != asset:
                    raise ApiError("Assessment XML or reviewed inventory changed")
            seen.add(digest)
            items.append({"path": source.relative_to(root).as_posix(), "sha256": digest,
                          "questioncount": count, "categorypath": category})
            reportpaths.append(str(results / (digest + ".json")))
        if kind in ("chapter", "exemplar"):
            mapping.append({"chapter_id": identity, "import_results": reportpaths})
        else:
            mapping.append({"identity": identity, "import_result": reportpaths[0]})
    return [items[index:index + 50] for index in range(0, len(items), 50)], mapping


def pattern_quiz_manifests(plan_path, mapping_path):
    if plan_path.stat().st_size > 10 * 1024 * 1024 or mapping_path.stat().st_size > 1024 * 1024:
        raise ApiError("Pattern plan or chapter mapping exceeds its size limit")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ApiError("Invalid primary-content plan")
    body = {key: value for key, value in plan.items() if key != "planhash"}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=False).encode()).hexdigest()
    if (plan.get("document_type") != "moodle-primary-content-plan" or plan.get("readonly") is not True
            or plan.get("apply_supported") is not False or plan.get("content_writes_performed") is not False
            or plan.get("planhash") != digest or not isinstance(plan.get("chapters"), list)
            or not isinstance(plan.get("operations"), list)):
        raise ApiError("A valid fresh primary-content plan is required")
    if (not isinstance(mapping, dict) or set(mapping) != {"items"}
            or not isinstance(mapping["items"], list) or not mapping["items"]):
        raise ApiError("A nonempty chapter import mapping is required")
    chapters = []
    for subject in plan["chapters"]:
        if not isinstance(subject, dict) or not isinstance(subject.get("chapters"), list):
            raise ApiError("Invalid primary-content chapter list")
        for chapter in subject["chapters"]:
            if not isinstance(chapter, dict) or not isinstance(chapter.get("chapter_id"), str):
                raise ApiError("Invalid primary-content chapter identity")
            chapters.append(chapter["chapter_id"])
    if not chapters or len(chapters) != len(set(chapters)):
        raise ApiError("Primary-content chapter identities must be distinct")
    audits, all_hashes = {}, set()
    for item in mapping["items"]:
        if (not isinstance(item, dict) or set(item) != {"chapter_id", "import_results"}
                or not isinstance(item["chapter_id"], str) or item["chapter_id"] in audits
                or not isinstance(item["import_results"], list) or not item["import_results"]):
            raise ApiError("Each chapter mapping must contain distinct import result paths")
        reports = {}
        for path in item["import_results"]:
            if not isinstance(path, str) or not Path(path).is_absolute():
                raise ApiError("Import result paths must be absolute")
            filename = Path(path).name
            if not re.fullmatch(r"[0-9a-f]{64}\.json", filename) or filename[:64] in all_hashes:
                raise ApiError("Import result names must contain distinct XML hashes")
            reports[filename[:64]] = path
            all_hashes.add(filename[:64])
        audits[item["chapter_id"]] = reports
    if set(audits) != set(chapters):
        raise ApiError("Chapter mapping must cover every planned chapter exactly once")
    grouped, seen = {}, set()
    for operation in plan["operations"]:
        if not isinstance(operation, dict):
            raise ApiError("Invalid primary-content operation")
        if operation.get("kind") != "pattern-quiz":
            continue
        chapter = operation.get("source_chapter_id")
        question_type = operation.get("question_type")
        assets = operation.get("question_files")
        if (not isinstance(chapter, str) or chapter not in audits or not isinstance(question_type, str)
                or not re.fullmatch(r"[a-z][a-z0-9_-]*", question_type)
                or len(question_type) > 100
                or (chapter, question_type) in seen or not isinstance(assets, list) or len(assets) != 1
                or not isinstance(assets[0], dict) or assets[0].get("status") != "verified"
                or not isinstance(assets[0].get("expected_sha256"), str)):
            raise ApiError("Each pattern quiz must have one verified, distinct chapter/type source")
        source_hash = assets[0]["expected_sha256"]
        if source_hash not in audits[chapter]:
            raise ApiError("Pattern quiz source is missing or duplicated in the chapter mapping")
        path = audits[chapter].pop(source_hash)
        seen.add((chapter, question_type))
        grouped.setdefault(question_type, []).append({"chapter_id": chapter, "import_results": [path]})
    if not grouped or any(audits[chapter] for chapter in audits):
        raise ApiError("Pattern operations must account for every chapter import exactly once")
    return {kind: [items[index:index + 50] for index in range(0, len(items), 50)]
            for kind, items in grouped.items()}


def primary_quiz_source(plan_path, import_paths, artifact_root, chapter_id, base, course_id,
                        bankcontextid, approve_shared_parent, approve_existing_quiz, native_idnumber=None,
                        quizkind="chapter", secondsperquestion=0, graceperiod=0, question_type=None):
    plan, chapter, quizop, expected_quizcmid = primary_quiz_operation(
        plan_path, chapter_id, base, course_id, approve_shared_parent, approve_existing_quiz, native_idnumber,
        quizkind, question_type)
    assets = quizop.get("question_files")
    imports, expected_questions, category = audited_question_assets(assets, import_paths, artifact_root, bankcontextid)
    course_identity = plan.get("course_identity", "neet-ug:ncert:class11:english")
    identity = course_identity_match(course_identity)
    if identity is None:
        raise ApiError("Unsupported quiz course identity")
    language = identity[4].replace("+", "_")
    chapter_parts = chapter_id.split(":")
    if quizkind in ("chapter", "pattern"):
        expected_prefix = "$module$/top/chapterwise-question-bank/" + "/".join(chapter_parts[:4])
        expected_suffix = chapter_parts[4] + "/" + language
        if not re.fullmatch(re.escape(expected_prefix) + r"/[a-z0-9][a-z0-9-]*/" +
                            re.escape(expected_suffix), category):
            raise ApiError("Unsupported primary shared-bank category path")
    else:
        if chapter_parts[0] != "neet-ug" or any(not isinstance(asset.get("source_id"), str) for asset in assets):
            raise ApiError("Exemplar quiz requires one reviewed NEET source category")
        sourceids = {asset["source_id"] for asset in assets}
        if len(sourceids) != 1:
            raise ApiError("Exemplar quiz requires one reviewed NEET source category")
        sourceid = next(iter(sourceids))
        if (not re.fullmatch(re.escape(chapter_parts[2] + ":" + chapter_parts[3])
                             + r":(?:keep|leep)[0-9]{3}", sourceid)
                or category != "$module$/top/ncert-exemplar-question-bank/" + sourceid.replace(":", "/") + "/" + language):
            raise ApiError("Exemplar XML category differs from the reviewed source association")
    parameters = {
            "courseid": course_id, "chaptercmid": quizop["parent_cmid"], "chapterid": chapter_id,
            "title": chapter["title"], "quizidnumber": quizop["identity"], "quizname": quizop["name"],
            "bankcontextid": bankcontextid, "categorypath": category.removeprefix("$module$/top/"),
            "imports": imports,
    }
    if quizkind != "chapter":
        parameters["quizkind"] = quizkind
    if quizkind == "pattern":
        parameters["questiontype"] = question_type
    if secondsperquestion or graceperiod:
        if not (1 <= secondsperquestion <= 3600 and 1 <= graceperiod <= 3600):
            raise ApiError("Both quiz timing settings must be between 1 and 3600 seconds")
        parameters.update(secondsperquestion=secondsperquestion, graceperiod=graceperiod)
    return {
        "parameters": parameters,
        "expected_questions": expected_questions,
        "expected_quizcmid": expected_quizcmid,
        "planhash": plan["planhash"],
    }


def primary_quiz_batch_scope(plan_path, manifest_path, artifact_root, base, course_id, bankcontextid,
                             approve_shared_parent, approve_existing_quiz, native_idnumber=None, quizkind="chapter",
                             secondsperquestion=0, graceperiod=0, question_type=None):
    if bankcontextid <= 0 or manifest_path.stat().st_size > 1024 * 1024:
        raise ApiError("A positive bank context and a batch manifest of at most 1 MiB are required")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or set(manifest) != {"items"}
            or not isinstance(manifest["items"], list) or not 1 <= len(manifest["items"]) <= 50):
        raise ApiError("Quiz batch manifest must contain 1-50 items")
    seen_chapters, seen_paths = set(), set()
    operations = []
    planhash = None
    for item in manifest["items"]:
        if (not isinstance(item, dict) or set(item) != {"chapter_id", "import_results"}
                or not isinstance(item["chapter_id"], str) or item["chapter_id"] in seen_chapters
                or not isinstance(item["import_results"], list) or not item["import_results"]
                or any(not isinstance(path, str) or not path for path in item["import_results"])):
            raise ApiError("Each quiz batch item requires a distinct chapter and import result paths")
        paths = [Path(path).resolve(strict=True) for path in item["import_results"]]
        if len(set(paths)) != len(paths) or seen_paths.intersection(paths):
            raise ApiError("Quiz batch import result paths must be distinct")
        seen_chapters.add(item["chapter_id"])
        seen_paths.update(paths)
        source = primary_quiz_source(plan_path, paths, artifact_root, item["chapter_id"], base, course_id,
                                     bankcontextid, approve_shared_parent, approve_existing_quiz, native_idnumber,
                                     quizkind, secondsperquestion, graceperiod, question_type)
        if planhash is not None and source["planhash"] != planhash:
            raise ApiError("Content plan changed during batch planning")
        planhash = source["planhash"]
        operations.append({"import_results": [str(path) for path in paths],
                           "parameters": source["parameters"],
                           "expected_questions": source["expected_questions"],
                           "expected_quizcmid": source["expected_quizcmid"]})
    scope = {
        "schema_version": 1, "document_type": "moodle-primary-quiz-batch-review",
        "site_url": base.rstrip("/"), "courseid": course_id, "bankcontextid": bankcontextid,
        "content_planhash": planhash, "approve_shared_parent": approve_shared_parent,
        "approve_existing_quiz": approve_existing_quiz, "operations": operations,
    }
    scope["batchhash"] = hashlib.sha256(json.dumps(
        scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return scope


def shared_chapter_source(template, report, chapter_id, base):
    item, parameters = shared_quiz_source(report, chapter_id, base)
    proposal, _ = load_course_proposal(template)
    course = proposal["course"]
    if course["exam"] != "neet-ug" or course["source_set"] != "ncert" or course["class"] != 11 or course["languages"] != ["english"]:
        raise ApiError("This provisioning pilot accepts only the Class 11 NCERT English proposal")
    chapters = [chapter for subject in proposal["subjects"] for chapter in subject["chapters"]
                if chapter["id"] == chapter_id]
    if len(chapters) != 1:
        raise ApiError("Chapter must match exactly one template chapter")
    chapter = chapters[0]
    exemplar = chapter.get("exemplar_quiz", {})
    if not isinstance(exemplar, dict):
        raise ApiError("Missing verified Exemplar metadata")
    files = exemplar.get("question_files", [])
    if (chapter.get("placeholder") is not False or not isinstance(chapter.get("title"), str)
            or not chapter["title"].strip() or len(chapter["title"]) > 200
            or exemplar.get("status") != "ready" or exemplar.get("mapping_status") != "matched"
            or not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
            or files[0].get("sha256") != item["sha256"] or files[0].get("path") != item.get("path")
            or files[0].get("source_id") != item.get("source_id")
            or files[0].get("question_count") != item["questioncount"]):
        raise ApiError("Template Exemplar source/title does not match the verified import")
    return item, {**parameters, "chapterid": chapter_id, "title": chapter["title"]}


def validate_shared_chapter(result, dryrun, courseid, title):
    fields = {"dryrun", "planhash", "courseid", "subjectsectionid", "chaptercmid", "quizcmid", "quizname", "action"}
    if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not dryrun
            or result["courseid"] != courseid or result["quizname"] != "NCERT Exemplar - " + title
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or result["action"] not in ("create", "organize", "keep")
            or any(type(result[key]) is not int or result[key] < 0
                   for key in ("courseid", "subjectsectionid", "chaptercmid", "quizcmid"))
            or (not dryrun and result["action"] != "keep")
            or (result["action"] in ("keep", "organize") and any(not result[key]
                for key in ("subjectsectionid", "chaptercmid", "quizcmid")))):
        raise ApiError("Invalid managed chapter response; inspect course modules before retry")
    return result


def load_course_structure_plan(path, course_id):
    if path.stat().st_size > 50 * 1024 * 1024:
        raise ApiError("Course structure plan exceeds 50 MiB")
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ApiError(f"Cannot read course structure plan: {exc}") from exc
    if (not isinstance(plan, dict) or plan.get("schema_version") != 1
            or plan.get("document_type") != "moodle-template-dry-run"
            or plan.get("readonly") is not True or plan.get("apply_supported") is not False
            or not isinstance(plan.get("target"), dict)
            or not isinstance(plan["target"].get("course"), dict)
            or type(plan["target"]["course"].get("id")) is not int
            or plan["target"]["course"]["id"] != course_id
            or not isinstance(plan.get("desired_structure"), dict)):
        raise ApiError("Course structure requires a read-only template plan for the exact target course")
    supplied_hash = plan.get("planhash")
    if not isinstance(supplied_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied_hash):
        raise ApiError("Course structure plan is missing its template plan hash")
    unhashed = dict(plan)
    unhashed.pop("planhash")
    actual_hash = hashlib.sha256(json.dumps(
        unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if actual_hash != supplied_hash:
        raise ApiError("Course structure template plan changed; generate a new plan")

    desired = plan["desired_structure"]
    if (desired.get("document_type") != "moodle-course-structure-plan"
            or desired.get("readonly") is not True
            or desired.get("course_identity") is None
            or not isinstance(desired.get("sections"), list)
            or not isinstance(desired.get("assessment_sections"), list)):
        raise ApiError("Course structure plan has an invalid desired structure")
    if desired.get("layout") == "chapter-groups":
        sections = []
        for chapter in desired["sections"]:
            if (not isinstance(chapter, dict) or not isinstance(chapter.get("id"), str)
                    or not isinstance(chapter.get("title"), str)
                    or not isinstance(chapter.get("idnumber"), str)
                    or not isinstance(chapter.get("groups"), list)):
                raise ApiError("Course structure plan contains an invalid chapter section")
            groups = []
            for group in chapter["groups"]:
                if (not isinstance(group, dict) or group.get("id") not in ("notes", "practice", "exemplar")
                        or not isinstance(group.get("title"), str)
                        or not isinstance(group.get("idnumber"), str)
                        or not isinstance(group.get("activities"), list)):
                    raise ApiError("Course structure plan contains an invalid chapter group")
                activities = []
                for activity in group["activities"]:
                    if (not isinstance(activity, dict) or not isinstance(activity.get("idnumber"), str)
                            or activity.get("module") not in ("resource", "quiz")
                            or not isinstance(activity.get("title"), str)):
                        raise ApiError("Course structure plan contains an invalid grouped activity")
                    activities.append({
                        "idnumber": activity["idnumber"], "module": activity["module"],
                        "title": activity["title"],
                    })
                groups.append({
                    "id": group["id"], "title": group["title"], "idnumber": group["idnumber"],
                    "activities": activities,
                })
            sections.append({
                "id": chapter["id"], "title": chapter["title"], "idnumber": chapter["idnumber"],
                "groups": groups,
            })
        if (desired["assessment_sections"]
                or desired.get("section_order") != [chapter["id"] for chapter in sections]):
            raise ApiError("Chapter sections must retain their reviewed order and cannot include assessments")
        if (not isinstance(plan.get("template_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", plan["template_sha256"])):
            raise ApiError("Course structure plan is missing its proposal hash")
        return {
            "templatehash": plan["template_sha256"],
            "templateplanhash": supplied_hash,
            "courseidentity": desired["course_identity"],
            "desiredjson": json.dumps(
                {"course_identity": desired["course_identity"], "layout": "chapter-groups",
                 "sections": sections, "assessment_sections": []},
                ensure_ascii=False, separators=(",", ":")),
        }
    subjects = []
    for section in desired["sections"]:
        if (not isinstance(section, dict) or not isinstance(section.get("id"), str)
                or not isinstance(section.get("title"), str) or not isinstance(section.get("chapters"), list)):
            raise ApiError("Course structure plan contains an invalid subject section")
        chapters = []
        for chapter in section["chapters"]:
            if (not isinstance(chapter, dict) or not isinstance(chapter.get("idnumber"), str)
                    or not isinstance(chapter.get("title"), str) or not isinstance(chapter.get("activities"), list)):
                raise ApiError("Course structure plan contains an invalid chapter")
            activities = []
            for activity in chapter["activities"]:
                if (not isinstance(activity, dict) or not isinstance(activity.get("idnumber"), str)
                        or activity.get("module") not in ("resource", "label", "quiz")
                        or not isinstance(activity.get("title"), str)):
                    raise ApiError("Course structure plan contains an invalid activity")
                activities.append({
                    "idnumber": activity["idnumber"], "module": activity["module"], "title": activity["title"],
                })
            chapters.append({
                "idnumber": chapter["idnumber"], "title": chapter["title"], "activities": activities,
            })
        subjects.append({"id": section["id"], "title": section["title"], "chapters": chapters})
    assessments = []
    for section in desired["assessment_sections"]:
        if (not isinstance(section, dict) or not isinstance(section.get("id"), str)
                or not isinstance(section.get("title"), str)):
            raise ApiError("Course structure plan contains an invalid assessment section")
        assessments.append({"id": section["id"], "title": section["title"]})
    ordered = [item["id"] for item in subjects] + [item["id"] for item in assessments]
    if desired.get("section_order") != ordered:
        raise ApiError("Course structure section order does not match the reviewed template")
    if (not isinstance(plan.get("template_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", plan["template_sha256"])):
        raise ApiError("Course structure plan is missing its proposal hash")
    return {
        "templatehash": plan["template_sha256"],
        "templateplanhash": supplied_hash,
        "courseidentity": desired["course_identity"],
        "desiredjson": json.dumps(
            {"course_identity": desired["course_identity"],
             "sections": subjects, "assessment_sections": assessments},
            ensure_ascii=False, separators=(",", ":")),
    }


def validate_course_structure_result(result, dryrun, course_id, expectedhash=""):
    keys = {"dryrun", "planhash", "courseid", "action", "operations", "blockers"}
    if (not isinstance(result, dict) or set(result) != keys or result["dryrun"] is not dryrun
            or result["courseid"] != course_id or type(result["courseid"]) is not int
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or result["action"] not in ("blocked", "apply", "keep", "applied")
            or not isinstance(result["operations"], list)
            or any(not isinstance(item, str) for item in result["operations"])
            or not isinstance(result["blockers"], list)
            or any(not isinstance(item, str) for item in result["blockers"])):
        raise ApiError("Moodle returned an invalid course structure result")
    if (dryrun and result["action"] == "applied") or (not dryrun and result["action"] not in ("applied", "keep")):
        raise ApiError("Moodle did not apply the reviewed course structure")
    if not dryrun and (result["blockers"] or result["planhash"] != expectedhash):
        raise ApiError("Moodle returned an inconsistent course structure apply result")
    return result


def verify_course_content(client, base, course_id, structure_path, content_path, chapter_mapping,
                          exemplar_mapping, assessment_inventory, assessment_mapping, artifact_root,
                          exemplar_root, bankcontextid, secondsperquestion, graceperiod, native_contents=None):
    """Verify a completed course using fresh server previews and managed snapshots."""
    structure = load_course_structure_plan(structure_path, course_id)
    if content_path.stat().st_size > 10 * 1024 * 1024:
        raise ApiError("Primary-content plan exceeds 10 MiB")
    plan = json.loads(content_path.read_text(encoding="utf-8"))
    if (not isinstance(plan, dict) or plan.get("course_identity") != structure["courseidentity"]
            or plan.get("template_sha256") != structure["templatehash"]
            or plan.get("site_url") != base.rstrip("/") or not isinstance(plan.get("target"), dict)
            or plan["target"].get("id") != course_id):
        raise ApiError("Structure and primary-content plans must bind the same site, course and template")
    identity = course_identity_match(structure["courseidentity"])
    assessment_role = re.fullmatch(
        r"bosonance-course-(?:neet-ug|jee-main|jee-advanced|wbjee)-"
        r"english(?:-(?:bengali|hindi))?-exam-assessments-online(?:-cbt(?:-classroom)?)?",
        structure["courseidentity"])
    if not identity and not assessment_role:
        raise ApiError("Unsupported course identity")
    if assessment_role:
        assessment_course_parts(structure["courseidentity"])
        if assessment_inventory is None or assessment_mapping is None:
            raise ApiError("Assessment verification requires an inventory and audit mapping")
    elif identity[5]:
        if assessment_inventory is not None or assessment_mapping is not None:
            raise ApiError("Subject courses cannot contain full-paper assessments")
    else:
        if identity[3] == "12" and structure["courseidentity"] != ASSESSMENT_COURSE:
            raise ApiError("Assessment quiz verification supports only NEET-UG Class 12 English")
        if identity[3] == "11" and (assessment_inventory is not None or assessment_mapping is not None):
            raise ApiError("Class 11 courses cannot contain full-paper assessment stages")
        if identity[3] == "12" and (assessment_inventory is None or assessment_mapping is None):
            raise ApiError("Class 12 verification requires an assessment inventory and audit mapping")
    if bankcontextid <= 0 or not 1 <= secondsperquestion <= 3600 or not 1 <= graceperiod <= 3600:
        raise ApiError("Verification requires an exact bank and explicit quiz timing")

    desired_plan = json.loads(structure_path.read_text(encoding="utf-8"))["desired_structure"]
    desired = {}
    if desired_plan.get("layout") == "chapter-groups":
        grouped_activities = (
            activity for chapter in desired_plan["sections"]
            for group in chapter["groups"] for activity in group["activities"]
        )
    else:
        grouped_activities = (
            activity for section in desired_plan["sections"]
            for chapter in section["chapters"] for activity in chapter["activities"]
        )
    for activity in grouped_activities:
        if activity["module"] in ("resource", "quiz"):
            if activity["idnumber"] in desired:
                raise ApiError("Duplicate desired activity identity")
            desired[activity["idnumber"]] = activity["module"]
    expected_assessments = {}
    for section in desired_plan["assessment_sections"]:
        if not isinstance(section.get("activities", []), list):
            raise ApiError("Invalid desired assessment activities")
        for activity in section.get("activities", []):
            if (not isinstance(activity, dict) or activity.get("module") != "quiz"
                    or not isinstance(activity.get("idnumber"), str)
                    or activity["idnumber"] in expected_assessments):
                raise ApiError("Invalid desired assessment activity")
            expected_assessments[activity["idnumber"]] = activity

    pattern_batches = {} if assessment_role else pattern_quiz_manifests(content_path, chapter_mapping)
    operations = plan.get("operations")
    if not isinstance(operations, list):
        raise ApiError("Invalid primary-content operations")
    tutorials = [op for op in operations if isinstance(op, dict) and op.get("kind") == "tutorial-resource"]
    pattern_ops = [op for op in operations if isinstance(op, dict) and op.get("kind") == "pattern-quiz"]
    exemplar_ops = [op for op in operations if isinstance(op, dict) and op.get("kind") == "exemplar-quiz"]
    operation_ids = [op.get("identity") for op in tutorials + pattern_ops + exemplar_ops]
    if (len(operation_ids) != len(set(operation_ids))
            or set(operation_ids) != set(desired)
            or any(desired.get(op["identity"]) != "resource" for op in tutorials)
            or any(desired.get(op["identity"]) != "quiz" for op in pattern_ops + exemplar_ops)):
        raise ApiError("Content operations do not exactly cover the desired resources and quizzes")
    chapters = [chapter for subject in plan.get("chapters", []) for chapter in subject.get("chapters", [])]
    chapter_ids = [chapter.get("chapter_id") for chapter in chapters]
    if ((not chapter_ids and not assessment_role) or len(chapter_ids) != len(set(chapter_ids))
            or {(op.get("source_chapter_id"), op.get("role")) for op in tutorials}
               != {(chapter, role) for chapter in chapter_ids for role in ("html", "pdf")}
            or len(tutorials) != 2 * len(chapter_ids)):
        raise ApiError("Each chapter requires exactly one HTML and one PDF tutorial")
    if assessment_role and (chapters or desired or tutorials or pattern_ops or exemplar_ops):
        raise ApiError("Assessment-only courses cannot contain subject content")

    exemplar_items = []
    if exemplar_ops:
        if exemplar_mapping is None or exemplar_root is None or exemplar_mapping.stat().st_size > 1024 * 1024:
            raise ApiError("Exemplar verification requires its exact audit mapping and artifact root")
        mapping = json.loads(exemplar_mapping.read_text(encoding="utf-8"))
        if not isinstance(mapping, dict) or set(mapping) != {"items"} or not isinstance(mapping["items"], list):
            raise ApiError("Invalid Exemplar audit mapping")
        exemplar_items = mapping["items"]
        if (any(not isinstance(item, dict) or set(item) != {"chapter_id", "import_results"}
                or not isinstance(item["import_results"], list) or not item["import_results"]
                or any(not isinstance(path, str) or not path for path in item["import_results"])
                for item in exemplar_items)
                or len(exemplar_items) != len(exemplar_ops)
                or len({item["chapter_id"] for item in exemplar_items}) != len(exemplar_items)
                or {item["chapter_id"] for item in exemplar_items}
                   != {op["source_chapter_id"] for op in exemplar_ops}):
            raise ApiError("Exemplar audit mapping must cover every planned Exemplar quiz exactly once")
    elif exemplar_mapping is not None:
        raise ApiError("Unexpected Exemplar audit mapping")

    assessments = []
    if assessment_inventory is not None:
        if assessment_mapping.stat().st_size > 1024 * 1024:
            raise ApiError("Assessment mapping exceeds 1 MiB")
        mapping = json.loads(assessment_mapping.read_text(encoding="utf-8"))
        if (not isinstance(mapping, dict) or set(mapping) != {"items"}
                or not isinstance(mapping["items"], list) or not mapping["items"]):
            raise ApiError("Invalid assessment audit mapping")
        assessments = mapping["items"]
        if (any(not isinstance(item, dict) or set(item) != {"identity", "import_result"}
                or not isinstance(item["identity"], str) or not isinstance(item["import_result"], str)
                for item in assessments) or len(assessments) != len(expected_assessments)
                or {item["identity"] for item in assessments} != set(expected_assessments)):
            raise ApiError("Assessment mapping must cover every desired assessment exactly once")
    elif expected_assessments:
        raise ApiError("Unexpected assessment activities")

    before = validate_managed(client.call("inspect_managed", courseid=course_id), course_id)
    if (before["warnings"] or before["course"] != plan["target"] or before["course"]["visible"] != 0):
        raise ApiError("Managed course inspection differs from the plan or contains warnings")
    state = validate_course_structure_result(client.call(
        "course_structure", courseid=course_id, templatehash=structure["templatehash"],
        desiredjson=structure["desiredjson"], dryrun=True, expectedhash=""), True, course_id)
    if state["action"] != "keep" or state["operations"] or state["blockers"]:
        raise ApiError("Course structure or order differs from the reviewed template")
    quizzes = {quiz["cmid"]: quiz for quiz in before["quizzes"]}
    modules = {module["id"]: module for module in before["modules"]}
    checked = set()

    def check_assessment_order():
        if not expected_assessments:
            return
        if native_contents is None:
            raise ApiError("Assessment verification requires native course contents")
        contents = native_contents()
        if not isinstance(contents, list):
            raise ApiError("Invalid native course contents")
        mappings = {item["key"]: item["sectionid"] for item in before["subjects"]}
        by_identity = {module.get("managedidentity", module["idnumber"]): module["id"]
                       for module in before["modules"] if module.get("managedidentity", module["idnumber"])}
        for section in desired_plan["assessment_sections"]:
            sectionid = mappings.get("assessment:" + section["id"])
            matches = [item for item in contents if isinstance(item, dict) and item.get("id") == sectionid]
            expected = [by_identity.get(item["idnumber"]) for item in section.get("activities", [])]
            if (not sectionid or len(matches) != 1 or None in expected
                    or not isinstance(matches[0].get("modules"), list)
                    or any(not isinstance(item, dict) for item in matches[0]["modules"])
                    or [item.get("id") for item in matches[0]["modules"]] != expected):
                raise ApiError("Assessment quiz order differs from the reviewed template")

    check_assessment_order()

    def check_quiz(source, function):
        result = validate_primary_quiz(client.call(function, **source["parameters"],
                                                  dryrun=True, expectedhash=""),
                                       True, source["expected_questions"])
        cmid = result["quizcmid"]
        quiz = quizzes.get(cmid)
        module = modules.get(cmid)
        expected_id = source["parameters"]["quizidnumber"]
        if (result["action"] != "keep" or not module
                or module.get("managedidentity", module["idnumber"]) != expected_id
                or module["module"] != "quiz" or module["visible"] or module["deletioninprogress"]
                or not quiz or quiz["behaviour"] != "deferredfeedback"
                or len(quiz["slots"]) != len(result["questions"])
                or not math.isclose(quiz["grade"], result["totalmarks"], abs_tol=0.000001, rel_tol=0)
                or not math.isclose(quiz["sumgrades"], result["totalmarks"], abs_tol=0.000001, rel_tol=0)):
            raise ApiError("Inspected quiz identity, state or marks differ from the audited preview")
        for slot, question in zip(quiz["slots"], result["questions"]):
            if (slot["id"] != question["slotid"] or slot["slot"] != question["slot"]
                    or slot["page"] != question["slot"] or slot["referencekind"] != "pinned"
                    or slot["entryid"] != question["entryid"] or slot["version"] != question["version"]
                    or slot["questionid"] != question["questionid"] or slot["questionstatus"] != "ready"
                    or slot["sourcecontextid"] != bankcontextid
                    or not math.isclose(slot["maxmark"], question["maxmark"], abs_tol=0.000001, rel_tol=0)):
                raise ApiError("Inspected quiz slots differ from the audited question preview")
        checked.add(expected_id)

    for op in tutorials:
        source = primary_tutorial_source(content_path, artifact_root, op["source_chapter_id"], op["role"],
                                         base, course_id, False, before["course"]["idnumber"])
        result = validate_primary_resource(client.call("primary_tutorial_resource", **source["parameters"],
                                          dryrun=True, expectedhash="", allowupdate=False), True, source)
        module = modules.get(result["resourcecmid"])
        files = [item for item in before["files"] if item["cmid"] == result["resourcecmid"]
                 and item["filearea"] == "content" and item["sha256"] == result["sha256"]]
        if (result["action"] != "keep" or not module
                or module.get("managedidentity", module["idnumber"]) != op["identity"]
                or module["module"] != "resource" or module["visible"] or module["deletioninprogress"]
                or len(files) != 1):
            raise ApiError("Inspected tutorial resource differs from its verified source")
        checked.add(op["identity"])
    for question_type, batches in pattern_batches.items():
        for batch in batches:
            for item in batch:
                source = primary_quiz_source(content_path, [Path(p) for p in item["import_results"]],
                    artifact_root, item["chapter_id"], base, course_id, bankcontextid, False, True,
                    native_idnumber=before["course"]["idnumber"],
                    quizkind="pattern", secondsperquestion=secondsperquestion, graceperiod=graceperiod,
                    question_type=question_type)
                check_quiz(source, "primary_bank_quiz")
    for item in exemplar_items:
        source = primary_quiz_source(content_path, [Path(p) for p in item["import_results"]],
            exemplar_root, item["chapter_id"], base, course_id, bankcontextid, False, True,
            native_idnumber=before["course"]["idnumber"], quizkind="exemplar",
            secondsperquestion=secondsperquestion, graceperiod=graceperiod)
        check_quiz(source, "primary_bank_quiz")
    for item in assessments:
        source = assessment_quiz_source(assessment_inventory, item["identity"], Path(item["import_result"]),
                                        course_id, bankcontextid, secondsperquestion, graceperiod)
        expected = expected_assessments[item["identity"]]
        if source["parameters"]["quizname"] != expected.get("title"):
            raise ApiError("Assessment name differs from the reviewed structure")
        check_quiz(source, "assessment_quiz")
    if checked != set(desired) | set(expected_assessments):
        raise ApiError("Verification did not cover every desired resource and quiz")
    after = validate_managed(client.call("inspect_managed", courseid=course_id), course_id)
    if after != before:
        raise ApiError("Course changed during verification; obtain a new review")
    check_assessment_order()
    return {"schema_version": 1, "document_type": "moodle-course-verification", "readonly": True,
            "site_url": base.rstrip("/"), "courseid": course_id, "course_identity": structure["courseidentity"],
            "template_sha256": structure["templatehash"], "snapshotsha256": after["snapshotsha256"],
            "resources": len(tutorials), "pattern_quizzes": len(pattern_ops),
            "exemplar_quizzes": len(exemplar_ops), "assessment_quizzes": len(assessments)}


def validate_managed_delete_result(result, dryrun, parameters, expectedhash=""):
    keys = {
        "dryrun", "planhash", "courseid", "courseidnumber", "targettype", "targetid", "targetname",
        "targetidnumber", "targetmodule", "modulecount", "sectioncount", "enrolmentcount",
        "attemptcount", "requiresacknowledgement", "action",
    }
    if (not isinstance(result, dict) or set(result) != keys or result["dryrun"] is not dryrun
            or type(result["courseid"]) is not int or result["courseid"] != parameters["courseid"]
            or result["courseidnumber"] != parameters["courseidnumber"]
            or result["targettype"] != parameters["targettype"]
            or type(result["targetid"]) is not int
            or result["targetid"] != (parameters["courseid"]
                if parameters["targettype"] == "course" else parameters["targetid"])
            or result["targetname"] != parameters["targetname"]
            or result["targetidnumber"] != (parameters["courseidnumber"]
                if parameters["targettype"] == "course" else parameters["targetidnumber"])
            or result["targetmodule"] != parameters["targetmodule"]
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or any(type(result[key]) is not int or result[key] < 0
                   for key in ("modulecount", "sectioncount", "enrolmentcount", "attemptcount"))
            or type(result["requiresacknowledgement"]) is not bool or result["action"] != "delete"):
        raise ApiError("Moodle returned an invalid managed deletion preview/result")
    if not dryrun and result["planhash"] != expectedhash:
        raise ApiError("Moodle deletion result differs from the reviewed plan hash")
    if dryrun and result["dryrun"] is not True:
        raise ApiError("Moodle unexpectedly applied the deletion during preview")
    return result


def validate_catalog_entity_snapshot(result, entity_type, entity_id):
    if (not isinstance(result, dict) or set(result) != {"entitytype", "entityid", "snapshotjson"}
            or result["entitytype"] != entity_type or type(result["entityid"]) is not int
            or result["entityid"] != entity_id or not isinstance(result["snapshotjson"], str)):
        raise ApiError("Moodle returned an invalid course/category snapshot")
    try:
        snapshot = json.loads(result["snapshotjson"])
    except json.JSONDecodeError:
        raise ApiError("Moodle returned an invalid course/category snapshot") from None
    if not isinstance(snapshot, dict):
        raise ApiError("Moodle returned an invalid course/category snapshot")
    return result


def validate_catalog_entity_result(result, dryrun, parameters, expectedhash=""):
    keys = {
        "dryrun", "planhash", "entitytype", "operation", "entityid", "action", "fieldsjson",
        "snapshotjson", "requiresacknowledgement", "modulecount", "enrolmentcount", "attemptcount",
    }
    if (not isinstance(result, dict) or set(result) != keys or result["dryrun"] is not dryrun
            or result["entitytype"] != parameters["entitytype"]
            or result["operation"] != parameters["operation"]
            or type(result["entityid"]) is not int
            or (parameters["operation"] != "create" and result["entityid"] != parameters["entityid"])
            or (parameters["operation"] == "create" and dryrun and result["entityid"] != 0)
            or (parameters["operation"] == "create" and not dryrun and result["entityid"] <= 0)
            or result["action"] != parameters["operation"]
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
            or not isinstance(result["fieldsjson"], str) or not isinstance(result["snapshotjson"], str)
            or type(result["requiresacknowledgement"]) is not bool
            or any(type(result[key]) is not int or result[key] < 0
                   for key in ("modulecount", "enrolmentcount", "attemptcount"))):
        raise ApiError("Moodle returned an invalid course/category CRUD preview/result")
    try:
        result_fields = json.loads(result["fieldsjson"])
        snapshot = json.loads(result["snapshotjson"])
    except json.JSONDecodeError:
        raise ApiError("Moodle returned an invalid course/category CRUD preview/result") from None
    expected_fields = json.loads(parameters["fieldsjson"])
    if (not isinstance(result_fields, dict)
            or any(key not in result_fields or result_fields[key] != value for key, value in expected_fields.items())
            or not isinstance(snapshot, dict)):
        raise ApiError("Moodle returned inconsistent course/category CRUD fields")
    if not dryrun and result["planhash"] != expectedhash:
        raise ApiError("Moodle CRUD result differs from the reviewed plan hash")
    if parameters["operation"] == "delete" and snapshot:
        raise ApiError("Moodle returned a course/category snapshot after deletion")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect templates and manage reviewed Moodle course content.")
    parser.add_argument("--url", default=os.environ.get("MOODLE_URL"), help="Moodle base URL")
    parser.add_argument("--timeout", type=int, default=60, help="Request timeout in seconds (default: 60)")
    subparsers = parser.add_subparsers(dest="command", required=True)
    managed = subparsers.add_parser("inspect-managed", help="Read actual identities, files and references; never adopt or apply")
    targets = managed.add_mutually_exclusive_group(required=True)
    targets.add_argument("--course-id", type=int)
    targets.add_argument("--target-mapping", type=Path, help="Exact reviewed site/template/target binding")
    managed.add_argument("--expected-idnumber", help="Required for direct explicit course selection")
    managed.add_argument("--template", type=Path, help="Optional proposal binding; required for target mappings")
    managed.add_argument("--mapping-output", type=Path, help="New private review-only target mapping")
    managed.add_argument("--output", type=Path, required=True, help="New private inspection report")
    content = subparsers.add_parser("plan-primary-content", help="Plan verified tutorials and primary quizzes without writes")
    target_group = content.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--course-id", type=int)
    target_group.add_argument("--target-mapping", type=Path)
    content.add_argument("--expected-idnumber", help="Required with --course-id; blank legacy IDs must be explicit")
    content.add_argument("--template", type=Path, required=True, help="Reviewed chapter-content proposal")
    content.add_argument("--title-reference", type=Path,
                         help="Optional same-identity reviewed title proposal for OCR/missing-title reconciliation")
    content.add_argument("--source-root", type=Path, required=True)
    content.add_argument("--artifact-root", type=Path, required=True)
    content.add_argument("--exemplar-source-root", type=Path,
                         help="Exemplar question-bank input root")
    content.add_argument("--exemplar-artifact-root", type=Path,
                         help="Exemplar question-bank generated output root")
    content.add_argument("--mcq-types", type=Path,
                         help="Question-type catalog for separate per-pattern quizzes")
    content.add_argument("--mapping-output", type=Path, help="New private review-only site/template/target mapping")
    content.add_argument("--output", type=Path, required=True, help="New private plan report")
    reconcile = subparsers.add_parser(
        "reconcile-course", help="Compare one existing course with a template without adopting or changing content")
    reconcile.add_argument("--course-id", type=int, required=True)
    reconcile.add_argument("--expected-idnumber", required=True, help="Exact current idnumber; use '' if blank")
    reconcile.add_argument("--template", type=Path, required=True)
    reconcile.add_argument("--source-root", type=Path, required=True)
    reconcile.add_argument("--artifact-root", type=Path, required=True)
    reconcile.add_argument("--structure-template", type=Path, required=True)
    reconcile.add_argument("--mcq-types", type=Path, required=True)
    reconcile.add_argument("--exemplar-source-root", type=Path)
    reconcile.add_argument("--exemplar-artifact-root", type=Path)
    reconcile.add_argument("--previous-root", type=Path)
    reconcile.add_argument("--mock-root", type=Path)
    reconcile.add_argument("--output", type=Path, required=True, help="New private report; never overwritten")
    mapping_review = subparsers.add_parser(
        "review-reconciliation-map", help="Validate explicit existing-course selections without adopting content")
    mapping_review.add_argument("--course-id", type=int, required=True)
    mapping_review.add_argument("--expected-idnumber", required=True, help="Exact current idnumber; use '' if blank")
    mapping_review.add_argument("--report", type=Path, required=True, help="Fresh reconciliation report")
    mapping_review.add_argument("--selection", type=Path, required=True, help="Explicit selection JSON")
    mapping_review.add_argument("--output", type=Path, required=True, help="New private mapping review")
    shell = subparsers.add_parser("plan-course-shell", help="Read-only course shell comparison")
    shell.add_argument("--template", type=Path, required=True)
    shell.add_argument("--shortname", required=True, help="Explicit proposed Moodle short name")
    shell_target = shell.add_mutually_exclusive_group(required=True)
    shell_target.add_argument("--new", action="store_true", help="Review a new course, not an existing target")
    shell_target.add_argument("--course-id", type=int, help="Explicit existing course ID; never adopted")
    shell.add_argument("--output", type=Path, required=True, help="New private review-only JSON report")
    managed_shell = subparsers.add_parser("course-shell", help="Preview or manage one plugin-owned course shell")
    managed_shell.add_argument("--template", type=Path, required=True)
    managed_shell.add_argument("--shortname", required=True)
    shell_target = managed_shell.add_mutually_exclusive_group(required=True)
    shell_target.add_argument("--new", action="store_true")
    shell_target.add_argument("--course-id", type=int)
    managed_shell.add_argument("--apply", action="store_true")
    managed_shell.add_argument("--expected-plan", help="Hash from a fresh course-shell preview")
    managed_shell.add_argument("--backup-confirmed", action="store_true")
    managed_shell.add_argument("--exclusive", action="store_true")
    managed_shell.add_argument("--approve-update", action="store_true")
    managed_shell.add_argument("--output", type=Path, required=True, help="New private result JSON")
    adoption = subparsers.add_parser("course-adoption", help="Preview or explicitly map one existing hidden course")
    adoption.add_argument("--template", type=Path, required=True)
    adoption.add_argument("--course-id", type=int, required=True)
    adoption.add_argument("--native-idnumber", required=True, help="Exact existing idnumber; pass an empty string if blank")
    adoption.add_argument("--category-id", type=int, action="append", required=True,
                          help="Explicit root-to-leaf category ID; repeat once for each template category")
    adoption.add_argument("--apply", action="store_true")
    adoption.add_argument("--expected-plan", help="Hash from a fresh adoption preview")
    adoption.add_argument("--backup-confirmed", action="store_true")
    adoption.add_argument("--exclusive", action="store_true")
    adoption.add_argument("--approve-adoption", action="store_true")
    adoption.add_argument("--output", type=Path, required=True, help="New private result JSON")
    subject_adoption = subparsers.add_parser("subject-adoption", help="Preview or explicitly map one subject section")
    subject_adoption.add_argument("--template", type=Path, required=True)
    subject_adoption.add_argument("--course-id", type=int, required=True)
    subject_adoption.add_argument("--section-id", type=int, required=True)
    subject_adoption.add_argument("--subject", required=True, choices=("physics", "chemistry", "biology", "mathematics",
                                  "assessment:full-length-mock-tests", "assessment:previous-year-papers"))
    subject_adoption.add_argument("--allow-populated", action="store_true",
                                  help="Allow mapping a populated section without adopting its contents")
    subject_adoption.add_argument("--apply", action="store_true")
    subject_adoption.add_argument("--expected-plan", help="Hash from a fresh subject preview")
    subject_adoption.add_argument("--backup-confirmed", action="store_true")
    subject_adoption.add_argument("--exclusive", action="store_true")
    subject_adoption.add_argument("--approve-adoption", action="store_true")
    subject_adoption.add_argument("--output", type=Path, required=True, help="New private result JSON")
    module_adoption = subparsers.add_parser("module-adoption", help="Preview or explicitly map one reviewed module")
    module_adoption.add_argument("--mapping-review", type=Path, required=True)
    module_adoption.add_argument("--identity", required=True, help="One reviewed chapter or activity identity")
    module_adoption.add_argument("--apply", action="store_true")
    module_adoption.add_argument("--expected-plan", help="Hash from a fresh module adoption preview")
    module_adoption.add_argument("--backup-confirmed", action="store_true")
    module_adoption.add_argument("--exclusive", action="store_true")
    module_adoption.add_argument("--approve-adoption", action="store_true")
    module_adoption.add_argument("--output", type=Path, required=True, help="New private result JSON")
    module_unmap = subparsers.add_parser("module-unmap", help="Preview or remove one exact managed module mapping")
    module_unmap.add_argument("--course-id", type=int, required=True)
    module_unmap.add_argument("--course-identity", required=True)
    module_unmap.add_argument("--expected-course-idnumber", required=True)
    module_unmap.add_argument("--identity", required=True)
    module_unmap.add_argument("--cmid", type=int, required=True)
    module_unmap.add_argument("--native-idnumber", required=True, help="Native module ID recorded at adoption")
    module_unmap.add_argument("--apply", action="store_true")
    module_unmap.add_argument("--expected-plan", help="Hash from a fresh unmapping preview")
    module_unmap.add_argument("--backup-confirmed", action="store_true")
    module_unmap.add_argument("--exclusive", action="store_true")
    module_unmap.add_argument("--approve-unmap", action="store_true")
    module_unmap.add_argument("--output", type=Path, required=True)
    structure_apply = subparsers.add_parser(
        "course-structure", help="Preview or apply ordered managed section and activity shells")
    structure_apply.add_argument("--plan", type=Path, required=True,
                                 help="Read-only plan-template JSON containing desired_structure")
    structure_apply.add_argument("--course-id", type=int, required=True, help="Exact managed hidden course")
    structure_apply.add_argument("--apply", action="store_true")
    structure_apply.add_argument("--expected-plan", help="Hash from a fresh course-structure preview")
    structure_apply.add_argument("--backup-confirmed", action="store_true")
    structure_apply.add_argument("--exclusive", action="store_true")
    structure_apply.add_argument("--output", type=Path, required=True, help="New private result JSON")
    deletion = subparsers.add_parser(
        "delete-managed", help="Preview or delete one exact managed course, section, or activity")
    deletion.add_argument("--course-id", type=int, required=True, help="Exact managed course ID")
    deletion.add_argument("--course-idnumber", required=True, help="Exact current course idnumber; use '' if blank")
    deletion.add_argument("--target-type", required=True, choices=("course", "section", "module"))
    deletion.add_argument("--target-id", type=int, default=0,
                          help="Exact section/module ID; use 0 for a whole-course target")
    deletion.add_argument("--target-name", required=True, help="Exact current course, section, or activity name")
    deletion.add_argument("--target-idnumber", help="Exact current module idnumber; use '' if blank")
    deletion.add_argument("--target-module", help="Exact Moodle module name, for example resource, quiz, or label")
    deletion.add_argument("--allow-populated", action="store_true",
                          help="Acknowledge enrolments, quiz attempts, or nested content included in deletion")
    deletion.add_argument("--apply", action="store_true")
    deletion.add_argument("--expected-plan", help="Plan hash from the fresh preview reviewed for deletion")
    deletion.add_argument("--confirm-delete", action="store_true",
                          help="Explicitly confirm this exact deletion after reviewing its preview")
    deletion.add_argument("--backup-confirmed", action="store_true")
    deletion.add_argument("--exclusive", action="store_true")
    deletion.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    catalog_entity = subparsers.add_parser(
        "catalog-entity", help="Inspect or CRUD one exact course/category through Moodle core APIs")
    catalog_entity.add_argument("--entity-type", required=True, choices=("course", "category"))
    catalog_entity.add_argument("--operation", required=True, choices=("inspect", "create", "update", "delete"))
    catalog_entity.add_argument("--entity-id", type=int, default=0, help="Exact ID; zero for creation")
    catalog_entity.add_argument("--expected-name", help="Exact current course fullname/category name")
    catalog_entity.add_argument("--expected-idnumber", help="Exact current idnumber; use '' if blank")
    catalog_entity.add_argument("--fields-file", type=Path, help="JSON object of Moodle core API-writable fields")
    catalog_entity.add_argument("--allow-populated", action="store_true",
                                help="Acknowledge course enrolments, quiz attempts, and content deletion")
    catalog_entity.add_argument("--allow-unmanaged", action="store_true",
                                help="Acknowledge deleting a course not managed by this plugin")
    catalog_entity.add_argument("--apply", action="store_true")
    catalog_entity.add_argument("--expected-plan", help="Plan hash from the fresh preview reviewed for apply")
    catalog_entity.add_argument("--confirm", action="store_true",
                                help="Explicitly confirm the exact reviewed create/update/delete")
    catalog_entity.add_argument("--backup-confirmed", action="store_true")
    catalog_entity.add_argument("--exclusive", action="store_true")
    catalog_entity.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    list_parser = subparsers.add_parser("list", help="List categories and/or courses")
    list_parser.add_argument("--kind", choices=("all", "categories", "courses"), default="all")
    list_parser.add_argument("--json", action="store_true", help="Print selected results as JSON")
    inspect = subparsers.add_parser("inspect-template", help="Validate proposal and local files; no token or Moodle calls")
    plan = subparsers.add_parser("plan-template", help="Read-only native Moodle comparison; no apply support")
    for command in (inspect, plan):
        command.add_argument("--template", type=Path, required=True)
        command.add_argument("--source-root", type=Path, required=True)
        command.add_argument("--artifact-root", type=Path, required=True)
        command.add_argument("--structure-template", type=Path,
                             help="Optional course structure YAML; requires --mcq-types")
        command.add_argument("--mcq-types", type=Path,
                             help="Question-type catalog used by --structure-template")
        command.add_argument("--exemplar-source-root", type=Path, help="Exemplar question-bank input root")
        command.add_argument("--exemplar-artifact-root", type=Path, help="Exemplar question-bank generated output root")
        command.add_argument("--previous-root", type=Path, help="Previous-year assessment XML root")
        command.add_argument("--mock-root", type=Path, help="Full-mock assessment XML root")
        command.add_argument("--shared-bank-inventory", type=Path,
                             help="Read-only inventory-bank JSON; adds non-executable shared-bank question candidates")
        command.add_argument("--output", type=Path, help="Optional new JSON report file; never overwritten")
    plan.add_argument("--course-id", type=int, required=True, help="Explicit hidden topics course, not site-home")
    pilot = subparsers.add_parser("pilot-chapter", help="Preview a fixed localhost chapter; writes require explicit confirmation")
    pilot.add_argument("--html-file", type=Path, required=True, help="Standalone UTF-8 HTML tutorial for keph101 English")
    pilot.add_argument("--pdf-file", type=Path, required=True, help="PDF tutorial for keph101 English")
    quiz = subparsers.add_parser("pilot-quiz", help="Preview/populate the partial localhost quiz from confirmed qbank imports")
    quiz.add_argument("--import-ids", nargs="+", type=int, required=True, help="1-10 distinct qbank import audit IDs, not question IDs")
    shared = subparsers.add_parser("shared-bank-quiz", help="Preview/populate one managed hidden quiz from an audited shared bank")
    shared.add_argument("--quiz-cmid", type=int, required=True, help="Exact managed quiz module ID")
    shared.add_argument("--quiz-name", help="Exact reviewed quiz name returned by shared-bank-chapter")
    shared.add_argument("--import-report", type=Path, required=True, help="Verified private shared-bank import report")
    shared.add_argument("--chapter-id", required=True, help="Exact chapter_id in the import report")
    shared.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    chapter = subparsers.add_parser("shared-bank-chapter", help="Preview/provision one reviewed Class 11 English chapter/quiz")
    chapter.add_argument("--template", type=Path, required=True)
    chapter.add_argument("--import-report", type=Path, required=True)
    chapter.add_argument("--chapter-id", required=True)
    chapter.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    primary = subparsers.add_parser("primary-bank-quiz",
        help="Preview/populate one primary chapter quiz from individually audited shared-bank imports")
    primary.add_argument("--plan", type=Path, required=True, help="Read-only primary-content plan")
    primary.add_argument("--artifact-root", type=Path, required=True, help="Generated primary question XML root")
    primary.add_argument("--import-results", nargs="+", type=Path, required=True,
                         help="Private per-file qbank import result JSONs")
    primary.add_argument("--bank-context-id", type=int, required=True, help="Exact site-home shared qbank context ID")
    primary.add_argument("--chapter-id", required=True)
    primary.add_argument("--quiz-kind", choices=("chapter", "pattern", "exemplar"), default="chapter",
                         help="Select a legacy chapter quiz, a filename-derived pattern quiz, or NCERT Exemplar")
    primary.add_argument("--question-type", help="Exact catalog question type; required for pattern quizzes")
    primary.add_argument("--seconds-per-question", type=int, default=0, help="Reviewed quiz time per question")
    primary.add_argument("--grace-period", type=int, default=0, help="Reviewed submission grace in seconds")
    primary.add_argument("--approve-shared-parent", action="store_true",
                         help="Explicitly approve reviewed reuse of an Exemplar chapter parent")
    primary.add_argument("--approve-existing-quiz", action="store_true",
                         help="Explicitly approve review of an existing primary quiz candidate")
    primary.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    inventory = subparsers.add_parser("assessment-inventory",
        help="Create a read-only exam-specific inventory of previous-year papers and selected full mocks")
    inventory_source = inventory.add_mutually_exclusive_group(required=True)
    inventory_source.add_argument("--course-identity",
                           help="Exact Class 12 course identity, e.g. neet-ug:ncert:class12:english")
    inventory_source.add_argument("--template", type=Path,
                                  help="Derive the exact reviewed paper selection from a course template")
    inventory.add_argument("--previous-root", type=Path, required=True, help="Question-papers-vault Moodle root")
    inventory.add_argument("--mock-root", type=Path, required=True, help="Full mock artifact root")
    inventory.add_argument("--mock-xml", type=Path, action="append",
                           help="Exact full-paper XML; repeat in the desired quiz order")
    inventory.add_argument("--output", type=Path, required=True, help="New private inventory JSON")
    manifests = subparsers.add_parser("prepare-import-batches",
        help="Create bounded qbank import manifests and quiz-to-audit mappings from a reviewed inventory")
    manifest_source = manifests.add_mutually_exclusive_group(required=True)
    manifest_source.add_argument("--inspection", type=Path)
    manifest_source.add_argument("--assessment-inventory", type=Path)
    manifests.add_argument("--kind", choices=("chapter", "exemplar", "previous-year", "full-mock"), required=True)
    manifests.add_argument("--artifact-root", type=Path, required=True)
    manifests.add_argument("--result-dir", type=Path, required=True)
    manifests.add_argument("--output-dir", type=Path, required=True, help="Existing private directory for new JSON files")
    pattern_manifests = subparsers.add_parser(
        "prepare-pattern-quiz-batches", help="Split reviewed chapter imports into exact per-pattern quiz manifests")
    pattern_manifests.add_argument("--plan", type=Path, required=True, help="Fresh primary-content plan with --mcq-types")
    pattern_manifests.add_argument("--chapter-mapping", type=Path, required=True,
                                   help="Chapter quiz-imports mapping from prepare-import-batches")
    pattern_manifests.add_argument("--output-dir", type=Path, required=True,
                                   help="Existing private directory for new JSON files")
    verify = subparsers.add_parser(
        "verify-course", help="Verify a completed course against its structure, sources and audited imports")
    verify.add_argument("--course-id", type=int, required=True)
    verify.add_argument("--structure-plan", type=Path, required=True)
    verify.add_argument("--content-plan", type=Path, required=True)
    verify.add_argument("--chapter-mapping", type=Path, required=True)
    verify.add_argument("--artifact-root", type=Path, required=True)
    verify.add_argument("--exemplar-mapping", type=Path)
    verify.add_argument("--exemplar-artifact-root", type=Path)
    verify.add_argument("--assessment-inventory", type=Path)
    verify.add_argument("--assessment-mapping", type=Path)
    verify.add_argument("--bank-context-id", type=int, required=True)
    verify.add_argument("--seconds-per-question", type=int, required=True)
    verify.add_argument("--grace-period", type=int, required=True)
    verify.add_argument("--output", type=Path, required=True, help="New private verification report")
    assessment = subparsers.add_parser("assessment-quiz",
        help="Preview or populate one inventoried full-paper quiz from an audited import")
    assessment.add_argument("--inventory", type=Path, required=True)
    assessment.add_argument("--identity", required=True, help="Exact assessment identity from the reviewed inventory")
    assessment.add_argument("--import-result", type=Path, required=True, help="Private per-file qbank import result")
    assessment.add_argument("--bank-context-id", type=int, required=True)
    assessment.add_argument("--seconds-per-question", type=int, required=True, help="Reviewed quiz time per question")
    assessment.add_argument("--grace-period", type=int, required=True, help="Reviewed submission grace in seconds")
    assessment.add_argument("--expected-current-name", help="Exact legacy Year N name to rename; no quiz is created")
    assessment.add_argument("--output", type=Path, required=True, help="New private result JSON")
    assessment_batch = subparsers.add_parser("assessment-batch",
        help="Review or populate a bounded set of full-paper quizzes from audited imports")
    assessment_batch.add_argument("--inventory", type=Path, required=True)
    assessment_batch.add_argument("--manifest", type=Path, required=True, help="Assessment identities and import results")
    assessment_batch.add_argument("--bank-context-id", type=int, required=True)
    assessment_batch.add_argument("--seconds-per-question", type=int, required=True)
    assessment_batch.add_argument("--grace-period", type=int, required=True)
    assessment_batch.add_argument("--review", type=Path, help="Exact batch review file, required for apply")
    assessment_batch.add_argument("--output", type=Path, required=True, help="New private review JSON or apply journal")
    quiz_batch = subparsers.add_parser("primary-quiz-batch",
        help="Review or populate a bounded set of quizzes from individually audited imports")
    quiz_batch.add_argument("--plan", type=Path, required=True, help="Read-only primary-content plan")
    quiz_batch.add_argument("--artifact-root", type=Path, required=True)
    quiz_batch.add_argument("--manifest", type=Path, required=True, help="Explicit chapter and import-result mapping JSON")
    quiz_batch.add_argument("--bank-context-id", type=int, required=True)
    quiz_batch.add_argument("--quiz-kind", choices=("chapter", "pattern", "exemplar"), default="chapter")
    quiz_batch.add_argument("--question-type", help="Exact catalog question type; required for pattern quizzes")
    quiz_batch.add_argument("--seconds-per-question", type=int, default=0)
    quiz_batch.add_argument("--grace-period", type=int, default=0)
    quiz_batch.add_argument("--approve-shared-parent", action="store_true")
    quiz_batch.add_argument("--approve-existing-quiz", action="store_true")
    quiz_batch.add_argument("--review", type=Path, help="Exact batch review file, required for apply")
    quiz_batch.add_argument("--output", type=Path, required=True, help="New private review JSON or apply journal")
    structure = subparsers.add_parser("primary-chapter-structure",
        help="Preview/provision one eligible primary chapter and empty quiz shell from a native template plan")
    structure.add_argument("--plan", type=Path, required=True, help="Read-only plan-template JSON")
    structure.add_argument("--template", type=Path, required=True, help="Exact proposal used to create the plan")
    structure.add_argument("--artifact-root", type=Path, required=True, help="Generated question XML root used by the plan")
    structure.add_argument("--chapter-id", required=True, help="Exact eligible chapter identity")
    structure.add_argument("--approve-update", action="store_true", help="Approve a reviewed case-only title update")
    structure.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    batch = subparsers.add_parser("primary-chapter-batch",
        help="Review or create a bounded, ordered set of managed chapter shells")
    batch.add_argument("--plan", type=Path, required=True, help="Read-only plan-template JSON")
    batch.add_argument("--template", type=Path, required=True)
    batch.add_argument("--artifact-root", type=Path, required=True)
    batch.add_argument("--chapter-ids", nargs="+", required=True, help="Distinct chapter IDs in template order")
    batch.add_argument("--review", type=Path, help="Exact batch review file, required for apply")
    batch.add_argument("--output", type=Path, required=True, help="New private review JSON or apply journal")
    tutorial = subparsers.add_parser("primary-tutorial-resource",
        help="Preview/provision one checksum-verified tutorial from the primary-content plan")
    tutorial.add_argument("--plan", type=Path, required=True, help="Read-only primary-content plan")
    tutorial.add_argument("--artifact-root", type=Path, required=True, help="Generated tutorial artifact root")
    tutorial.add_argument("--chapter-id", required=True)
    tutorial.add_argument("--role", choices=("html", "pdf"), required=True)
    tutorial.add_argument("--approve-shared-parent", action="store_true",
                          help="Explicitly approve reviewed reuse of an Exemplar chapter parent")
    tutorial.add_argument("--approve-update", action="store_true",
                          help="Explicitly approve replacing the file in an exact managed resource")
    tutorial.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    tutorial_batch = subparsers.add_parser("primary-tutorial-batch",
        help="Review or create a bounded set of managed tutorials without overwriting existing files")
    tutorial_batch.add_argument("--plan", type=Path, required=True, help="Read-only primary-content plan")
    tutorial_batch.add_argument("--artifact-root", type=Path, required=True)
    tutorial_batch.add_argument("--items", nargs="+", required=True, help="Distinct chapter-id=html or chapter-id=pdf pairs")
    tutorial_batch.add_argument("--approve-shared-parent", action="store_true",
                                help="Approve reviewed reuse of shared-bank pilot chapter parents")
    tutorial_batch.add_argument("--review", type=Path, help="Exact batch review file, required for apply")
    tutorial_batch.add_argument("--output", type=Path, required=True, help="New private review JSON or apply journal")
    prune = subparsers.add_parser("prune-primary-tutorial-resource",
        help="Preview or separately approve deletion of one exact managed tutorial resource")
    prune.add_argument("--chapter-cmid", type=int, required=True)
    prune.add_argument("--chapter-id", required=True)
    prune.add_argument("--resource-cmid", type=int, required=True)
    prune.add_argument("--idnumber", required=True, help="Exact bcm:tutorial identity from managed inspection")
    prune.add_argument("--expected-sha256", required=True, help="Exact current file hash from managed inspection")
    prune.add_argument("--approve-delete", action="store_true",
                       help="Explicitly approve deletion after reviewing its dry-run")
    prune.add_argument("--output", type=Path, required=True, help="New private result JSON, never overwritten")
    for command in (primary, quiz_batch, structure, batch, tutorial, tutorial_batch):
        command.add_argument("--native-idnumber",
                             help="Exact native idnumber of an explicitly adopted course; use '' if blank")
    for command in (pilot, quiz, shared, chapter, primary, assessment, assessment_batch, quiz_batch, structure,
                    batch, tutorial, tutorial_batch, prune, structure_apply):
        if command not in (shared, structure_apply):
            command.add_argument("--course-id", type=int, required=True, help="Explicit hidden managed course ID")
        if command is structure_apply:
            continue
        command.add_argument("--apply", action="store_true", help="Apply a previously reviewed plan (default is dry-run)")
        command.add_argument("--expected-plan", help="Exact reviewed operation planhash or batchhash")
        command.add_argument("--backup-confirmed", action="store_true", help="Confirm a restore-tested local backup exists")
        command.add_argument("--exclusive", action="store_true", help="Confirm no UI or other writers during preview/apply")
    args = parser.parse_args(argv)
    if args.command == "assessment-inventory":
        try:
            if args.template:
                if args.mock_xml:
                    raise ApiError("--mock-xml cannot override the template's paper selection")
                spec = importlib.util.spec_from_file_location(
                    "assessment_template_planner", Path(__file__).with_name("moodle-template-plan.py"))
                if spec is None or spec.loader is None:
                    raise ApiError("Cannot load template validator")
                planner = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(planner)
                proposal, template_hash = planner.load_proposal(args.template)
                assets = [item for section in proposal["assessments"]
                          if section["kind"] != "ncert-exemplar-chapter-mocks" for item in section["files"]]
                result = assessment_inventory_from_assets(args.previous_root, args.mock_root, assets,
                                                          proposal["course"]["id"], template_hash)
            else:
                if not args.mock_xml:
                    raise ApiError("At least one --mock-xml is required with --course-identity")
                result = assessment_inventory(args.previous_root, args.mock_root, args.mock_xml, args.course_identity)
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Assessment inventory failed: {exc}") from exc
        print(f"Assessment inventory: {len(result['assets'])} papers; saved {args.output}")
        return
    if args.command == "prepare-import-batches":
        try:
            batches, mapping = import_manifests(args.inspection, args.assessment_inventory, args.kind,
                                                args.artifact_root, args.result_dir)
            if not args.output_dir.is_dir():
                raise ApiError("Import manifest output directory must exist")
            documents = [(args.output_dir / f"{args.kind}-import-{index:03d}.json", {"items": batch})
                         for index, batch in enumerate(batches, 1)]
            documents.append((args.output_dir / f"{args.kind}-quiz-imports.json", {"items": mapping}))
            with ExitStack() as stack:
                streams = [(stack.enter_context(os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                                                         "w", encoding="utf-8")), document)
                           for path, document in documents]
                for stream, document in streams:
                    stream.write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Import manifest preparation failed: {exc}") from exc
        print(f"Prepared {len(batches)} {args.kind} import batches and {len(mapping)} quiz mappings")
        return
    if args.command == "prepare-pattern-quiz-batches":
        try:
            batches = pattern_quiz_manifests(args.plan, args.chapter_mapping)
            if not args.output_dir.is_dir():
                raise ApiError("Pattern manifest output directory must exist")
            documents = [(args.output_dir / f"pattern-{kind}-{index:03d}.json", {"items": batch})
                         for kind, groups in batches.items() for index, batch in enumerate(groups, 1)]
            with ExitStack() as stack:
                streams = [(stack.enter_context(os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                                                         "w", encoding="utf-8")), document)
                           for path, document in documents]
                for stream, document in streams:
                    stream.write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Pattern manifest preparation failed: {exc}") from exc
        print(f"Prepared {len(documents)} pattern quiz manifests")
        return
    if args.command in ("inspect-template", "plan-template"):
        try:
            module_path = Path(__file__).with_name("moodle-template-plan.py")
            module_spec = importlib.util.spec_from_file_location("moodle_template_plan", module_path)
            if module_spec is None or module_spec.loader is None:
                raise ApiError("Cannot load template planning module")
            planner = importlib.util.module_from_spec(module_spec)
            try:
                module_spec.loader.exec_module(planner)
            except ModuleNotFoundError as exc:
                if exc.name == "yaml":
                    raise ApiError("Template commands require PyYAML; install scripts/course-template-generator/requirements.txt") from None
                raise
            bank_inventory = None
            if args.shared_bank_inventory:
                if args.shared_bank_inventory.stat().st_size > 20 * 1024 * 1024:
                    raise ApiError("Shared-bank inventory exceeds 20 MiB")
                bank_inventory = json.loads(args.shared_bank_inventory.read_text(encoding="utf-8"))
                planner.validate_bank_inventory(bank_inventory, args.url.rstrip("/") if args.url else
                                                bank_inventory.get("site_url") if isinstance(bank_inventory, dict) else None)
            proposal, result = planner.inspect_template(args.template, args.source_root, args.artifact_root,
                                                       args.exemplar_source_root, args.exemplar_artifact_root, bank_inventory,
                                                       args.previous_root, args.mock_root)
            if bool(args.structure_template) != bool(args.mcq_types):
                parser.error("--structure-template and --mcq-types must be supplied together")
            if args.structure_template:
                structure, structure_hash = planner.load_structure_template(args.structure_template)
                question_types, question_types_hash = planner.load_question_type_catalog(args.mcq_types)
                desired = planner.build_course_structure(
                    proposal, structure, question_types, structure_hash, question_types_hash)
                result["desired_structure"] = desired
                result["issues"] = sorted(set(result["issues"] + desired["issues"]))
            if args.command == "plan-template":
                if not args.url:
                    raise ApiError("Provide --url or set MOODLE_URL")
                if args.course_id <= 1:
                    raise ApiError("--course-id must select a non-site-home course")
                if bank_inventory is not None and not os.environ.get("MOODLE_QBANK_TOKEN"):
                    raise ApiError("Set MOODLE_QBANK_TOKEN for the shared-bank read service")
                core_path = (Path(__file__).resolve().parent.parent / "moodle-core-course-cli" / "moodle-core-course-cli.py")
                core_spec = importlib.util.spec_from_file_location("template_core_reads", core_path)
                if core_spec is None or core_spec.loader is None:
                    raise ApiError("Cannot load native read-only course CLI")
                core = importlib.util.module_from_spec(core_spec)
                core_spec.loader.exec_module(core)
                try:
                    client = core.MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                    snapshot = core.get_course(client, args.course_id, True)
                    if bank_inventory is not None:
                        bank = bank_inventory["bank"]
                        qbank_path = (Path(__file__).resolve().parent.parent / "question-bank" / "moodle-qbank-transport.py")
                        qbank_spec = importlib.util.spec_from_file_location("template_qbank_reads", qbank_path)
                        if qbank_spec is None or qbank_spec.loader is None:
                            raise ApiError("Cannot load shared-bank read transport")
                        qbank = importlib.util.module_from_spec(qbank_spec)
                        qbank_spec.loader.exec_module(qbank)
                        try:
                            qclient = qbank.MoodleClient(args.url, os.environ.get("MOODLE_QBANK_TOKEN"), args.timeout)
                            discovery = qclient.call("get_bank", contextid=bank["contextid"])
                        except qbank.ApiError as exc:
                            raise ApiError(f"Shared-bank metadata read failed: {exc}") from exc
                        if core.select_shared_bank(discovery, bank["cmid"], args.url.rstrip("/")) != bank:
                            raise ApiError("Shared-bank identity changed; obtain a new inventory")
                except core.ApiError as exc:
                    raise ApiError(str(exc)) from exc
                result = planner.build_plan(proposal, result, snapshot, args.course_id)
            content = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            if args.output:
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    stream.write(content)
            print(content, end="")
            return
        except (OSError, ValueError) as exc:
            raise ApiError(f"Template inspection/planning failed: {exc}") from exc
    if not args.url:
        parser.error("provide --url or set MOODLE_URL")

    if getattr(args, "apply", False):
        require_remote_write_allowed(args.url)

    if args.command == "review-reconciliation-map":
        if args.course_id <= 1:
            parser.error("Select an explicit non-site-home course")
        try:
            if args.report.stat().st_size > 50 * 1024 * 1024 or args.selection.stat().st_size > 1024 * 1024:
                raise ApiError("Reconciliation report or mapping selection exceeds its size limit")
            report = json.loads(args.report.read_text(encoding="utf-8"))
            selection = json.loads(args.selection.read_text(encoding="utf-8"))
            spec = importlib.util.spec_from_file_location(
                "course_reconciliation_mapping", Path(__file__).with_name("moodle-course-reconciliation.py"))
            if not spec or not spec.loader:
                raise ApiError("Cannot load reconciliation mapping")
            reconciliation = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reconciliation)
            client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
            before = validate_managed(client.call("inspect_managed", courseid=args.course_id), args.course_id)
            if before["course"]["idnumber"] != args.expected_idnumber:
                raise ApiError("Inspected course idnumber differs from explicit expected identity")
            mapping = reconciliation.review_mapping(report, before, selection, args.url)
            after = validate_managed(client.call("inspect_managed", courseid=args.course_id), args.course_id)
            if before != after:
                raise ApiError("Course changed during mapping review; inspect again")
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Reconciliation mapping review failed: {exc}") from exc
        print(f"Read-only mapping review: {len(mapping['items'])} selections; saved {args.output}")
        return

    if args.command == "reconcile-course":
        if args.course_id <= 1:
            parser.error("Select an explicit non-site-home course")
        if bool(args.exemplar_source_root) != bool(args.exemplar_artifact_root):
            parser.error("Both Exemplar roots must be provided together")
        if bool(args.previous_root) != bool(args.mock_root):
            parser.error("Both assessment roots must be provided together")
        try:
            spec = importlib.util.spec_from_file_location(
                "reconciliation_planner", Path(__file__).with_name("moodle-template-plan.py"))
            reconciliation_spec = importlib.util.spec_from_file_location(
                "course_reconciliation", Path(__file__).with_name("moodle-course-reconciliation.py"))
            if not spec or not spec.loader or not reconciliation_spec or not reconciliation_spec.loader:
                raise ApiError("Cannot load reconciliation planner")
            planner = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(planner)
            reconciliation = importlib.util.module_from_spec(reconciliation_spec)
            reconciliation_spec.loader.exec_module(reconciliation)
            proposal, inspection = planner.inspect_template(
                args.template, args.source_root, args.artifact_root, args.exemplar_source_root,
                args.exemplar_artifact_root, previous_root=args.previous_root, mock_root=args.mock_root)
            structure, structure_hash = planner.load_structure_template(args.structure_template)
            question_types, question_types_hash = planner.load_question_type_catalog(args.mcq_types)
            inspection["desired_structure"] = planner.build_course_structure(
                proposal, structure, question_types, structure_hash, question_types_hash)
            inspection["issues"] = sorted(set(inspection["issues"] + inspection["desired_structure"]["issues"]))
            client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
            before = validate_managed(client.call("inspect_managed", courseid=args.course_id), args.course_id)
            if before["course"]["idnumber"] != args.expected_idnumber:
                raise ApiError("Inspected course idnumber differs from explicit expected identity")
            report = reconciliation.build_report(inspection, before, args.url)
            after = validate_managed(client.call("inspect_managed", courseid=args.course_id), args.course_id)
            if before != after:
                raise ApiError("Course changed during reconciliation; inspect again")
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Course reconciliation failed: {exc}") from exc
        print(f"Read-only reconciliation: {report['summary']}; saved {args.output}")
        return

    if args.command == "verify-course":
        if args.course_id <= 1:
            parser.error("Select an explicit non-site-home course")
        try:
            client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
            spec = importlib.util.spec_from_file_location(
                "verification_core_reads", (Path(__file__).resolve().parent.parent / "moodle-core-course-cli" / "moodle-core-course-cli.py"))
            if spec is None or spec.loader is None:
                raise ApiError("Cannot load native course inspection")
            core = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(core)
            core_client = core.MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)

            def native_contents():
                try:
                    return core.get_course(core_client, args.course_id, True)["contents"]
                except core.ApiError as exc:
                    raise ApiError(f"Native course inspection failed: {exc}") from exc

            report = verify_course_content(
                client, args.url, args.course_id, args.structure_plan, args.content_plan,
                args.chapter_mapping, args.exemplar_mapping, args.assessment_inventory,
                args.assessment_mapping, args.artifact_root, args.exemplar_artifact_root,
                args.bank_context_id, args.seconds_per_question, args.grace_period, native_contents)
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Course verification failed: {exc}") from exc
        print(f"Course verified: {report['resources']} resources and "
              f"{report['pattern_quizzes'] + report['exemplar_quizzes'] + report['assessment_quizzes']} quizzes; "
              f"saved {args.output}")
        return

    if args.command == "plan-course-shell":
        try:
            proposal, template_hash = load_course_proposal(args.template)
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                plan = build_course_shell_plan(proposal, template_hash, client.call("list_catalog"),
                                               args.url, args.shortname, args.course_id)
                stream.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
            print(f"Read-only course shell plan: {plan['action']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Course shell planning failed; no adoption or writes occurred: {exc}") from exc
        return

    if args.command == "module-unmap":
        if args.course_id <= 1 or args.cmid <= 0 or not course_identity_match(args.course_identity):
            parser.error("Select an exact course identity, non-site-home course and positive module ID")
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive
                           or not args.approve_unmap):
            parser.error("--apply requires --expected-plan, --backup-confirmed, --exclusive and --approve-unmap")
        if not args.apply and (args.expected_plan or args.approve_unmap):
            parser.error("--expected-plan and --approve-unmap are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be a lowercase SHA-256 hash")
        parameters = {"courseid": args.course_id, "courseidentity": args.course_identity,
                      "courseidnumber": args.expected_course_idnumber, "identity": args.identity, "cmid": args.cmid,
                      "nativeidnumber": args.native_idnumber, "dryrun": not args.apply,
                      "expectedhash": args.expected_plan or "", "approve": args.approve_unmap}
        try:
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                result = client.call("module_unadoption", **parameters)
                fields = {"dryrun", "planhash", "courseid", "identity", "cmid", "nativeidnumber"}
                if (not isinstance(result, dict) or set(result) != fields or result["dryrun"] is not (not args.apply)
                        or not isinstance(result["planhash"], str)
                        or not re.fullmatch(r"[0-9a-f]{64}", result["planhash"])
                        or (args.apply and result["planhash"] != args.expected_plan)
                        or any(result[key] != parameters[key] for key in
                               ("courseid", "identity", "cmid", "nativeidnumber"))):
                    raise ApiError("Moodle returned an invalid module unmapping result")
                stream.write(json.dumps({"site_url": args.url.rstrip("/"), "result": result},
                                        ensure_ascii=False, indent=2) + "\n")
            print(f"Module unmapping {'applied' if args.apply else 'preview'}: module {args.cmid}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Module unmapping failed; inspect course state before retry: {exc}") from exc
        return

    if args.command == "module-adoption":
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive
                           or not args.approve_adoption):
            parser.error("--apply requires --expected-plan, --backup-confirmed, --exclusive and --approve-adoption")
        if not args.apply and (args.expected_plan or args.approve_adoption):
            parser.error("--expected-plan and --approve-adoption are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be a lowercase SHA-256 hash")
        try:
            if args.mapping_review.stat().st_size > 50 * 1024 * 1024:
                raise ValueError("Mapping review exceeds its size limit")
            mapping = json.loads(args.mapping_review.read_text(encoding="utf-8"))
            if (not isinstance(mapping, dict) or not isinstance(mapping.get("target"), dict)
                    or type(mapping["target"].get("id")) is not int or mapping["target"]["id"] <= 1):
                raise ValueError("Mapping review does not select a valid course")
            spec = importlib.util.spec_from_file_location(
                "module_adoption_reconciliation", Path(__file__).with_name("moodle-course-reconciliation.py"))
            if not spec or not spec.loader:
                raise ApiError("Cannot load reconciliation mapping")
            reconciliation = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reconciliation)
            client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
            snapshot = validate_managed(client.call("inspect_managed", courseid=mapping["target"]["id"]),
                                        mapping["target"]["id"])
            parameters = reconciliation.module_adoption_parameters(mapping, snapshot, args.url, args.identity)
            parameters.update({"dryrun": not args.apply, "expectedhash": args.expected_plan or "",
                               "approve": args.approve_adoption})
            record = next(item for item in snapshot["modules"] if item["id"] == parameters["cmid"])
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                result = validate_module_adoption(client.call("module_adoption", **parameters),
                                                  not args.apply, parameters, record)
                stream.write(json.dumps({"site_url": args.url.rstrip("/"), "result": result},
                                        ensure_ascii=False, indent=2) + "\n")
            print(f"Module adoption {result['action']}: module {result['cmid']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Module adoption failed; inspect course state before retry: {exc}") from exc
        return

    if args.command == "subject-adoption":
        if args.course_id <= 1 or args.section_id <= 0:
            parser.error("Select an explicit non-site-home course and positive section ID")
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive
                           or not args.approve_adoption):
            parser.error("--apply requires --expected-plan, --backup-confirmed, --exclusive and --approve-adoption")
        if not args.apply and (args.expected_plan or args.approve_adoption):
            parser.error("--expected-plan and --approve-adoption are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be a lowercase SHA-256 hash")
        try:
            proposal, template_hash = load_course_proposal(args.template)
            assessment_names = {"assessment:full-length-mock-tests": "Full Length Mock Tests",
                                "assessment:previous-year-papers": "Previous Year Papers"}
            if args.subject in assessment_names:
                if (proposal["course"].get("role") != "assessment"
                        and (proposal["course"].get("role") is not None or proposal["course"]["class"] != 12)):
                    raise ApiError("Assessment sections are available only for Class 12")
                section_name = assessment_names[args.subject]
            else:
                subjects = [item for item in proposal["subjects"] if item["id"] == args.subject]
                if len(subjects) != 1:
                    raise ApiError("The subject must appear exactly once in the reviewed proposal")
                section_name = subjects[0]["title"]
            parameters = {
                "courseid": args.course_id, "sectionid": args.section_id, "identity": proposal["course"]["id"],
                "subjectkey": args.subject, "templatehash": template_hash, "dryrun": not args.apply,
                "expectedhash": args.expected_plan or "", "approve": args.approve_adoption,
            }
            if args.allow_populated:
                parameters["allowpopulated"] = True
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                result = validate_subject_adoption(client.call("subject_adoption", **parameters),
                                                   not args.apply, parameters, section_name)
                stream.write(json.dumps({"site_url": args.url.rstrip("/"), "result": result},
                                        ensure_ascii=False, indent=2) + "\n")
            print(f"Subject adoption {result['action']}: section {result['sectionid']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Subject adoption failed; inspect course state before retry: {exc}") from exc
        return

    if args.command == "course-adoption":
        if args.course_id <= 1 or any(category <= 0 for category in args.category_id):
            parser.error("Select an explicit non-site-home course and positive category IDs")
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive
                           or not args.approve_adoption):
            parser.error("--apply requires --expected-plan, --backup-confirmed, --exclusive and --approve-adoption")
        if not args.apply and (args.expected_plan or args.approve_adoption):
            parser.error("--expected-plan and --approve-adoption are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be a lowercase SHA-256 hash")
        try:
            proposal, template_hash = load_course_proposal(args.template)
            course = proposal["course"]
            if course.get("role") is not None:
                raise ApiError("Role shells use manage-course-catalog.py and cannot adopt legacy courses")
            if len(args.category_id) != len(course["category_path"]):
                raise ApiError("Provide one explicit category ID for each proposal category")
            parameters = {
                "courseid": args.course_id, "identity": course["id"], "nativeidnumber": args.native_idnumber,
                "fullname": course["fullname"], "templatehash": template_hash,
                "categorypath": [{"categoryid": categoryid, "name": category["name"]}
                                 for categoryid, category in zip(args.category_id, course["category_path"])],
                "dryrun": not args.apply, "expectedhash": args.expected_plan or "", "approve": args.approve_adoption,
            }
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                result = validate_course_adoption(client.call("course_adoption", **parameters), not args.apply, parameters)
                stream.write(json.dumps({"site_url": args.url.rstrip("/"), "result": result},
                                        ensure_ascii=False, indent=2) + "\n")
            print(f"Course adoption {result['action']}: course {result['courseid']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Course adoption failed; inspect course state before retry: {exc}") from exc
        return

    if args.command == "course-shell":
        if args.course_id is not None and args.course_id <= 1:
            parser.error("Select an explicit non-site-home course ID")
        if (not args.shortname or args.shortname != args.shortname.strip() or len(args.shortname) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in args.shortname)):
            parser.error("Short name must be trimmed, nonempty, at most 100 characters and contain no control characters")
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive):
            parser.error("--apply requires --expected-plan, --backup-confirmed and --exclusive")
        if not args.apply and (args.expected_plan or args.approve_update):
            parser.error("--expected-plan and --approve-update are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be a lowercase SHA-256 hash")
        try:
            proposal, template_hash = load_course_proposal(args.template)
            course = proposal["course"]
            if course.get("role") is not None:
                raise ApiError("Role shells use manage-course-catalog.py, not the legacy shell operation")
            courseid = args.course_id or 0
            parameters = {
                "categorypath": course["category_path"], "courseid": courseid, "identity": course["id"],
                "idnumber": course["idnumber"], "fullname": course["fullname"], "shortname": args.shortname,
                "templatehash": template_hash, "dryrun": not args.apply, "expectedhash": args.expected_plan or "",
                "allowupdate": args.approve_update,
            }
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                result = validate_course_shell(client.call("course_shell", **parameters), not args.apply, parameters)
                stream.write(json.dumps({"site_url": args.url.rstrip("/"), "template_sha256": template_hash,
                                         "course_identity": course["id"], "result": result},
                                        ensure_ascii=False, indent=2) + "\n")
            print(f"Course shell {result['action']}: course {result['courseid']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Course shell operation failed; inspect course state before retry: {exc}") from exc
        return

    if args.command == "plan-primary-content":
        if not args.url:
            raise ApiError("Provide --url or set MOODLE_URL")
        if bool(args.exemplar_source_root) != bool(args.exemplar_artifact_root):
            parser.error("--exemplar-source-root and --exemplar-artifact-root must be supplied together")
        try:
            proposal, template_hash = load_course_proposal(args.template)
            title_reference = None
            title_reference_hash = None
            if args.title_reference:
                reference, title_reference_hash = load_course_proposal(args.title_reference)
                source_course = proposal["course"]
                reference_course = reference["course"]
                if any(reference_course[key] != source_course[key]
                       for key in ("id", "exam", "source_set", "class", "languages")):
                    raise ApiError("Title reference belongs to a different course variant")
                source_chapters = {c["id"] for s in proposal["subjects"] for c in s["chapters"]}
                reference_chapters = [c for s in reference["subjects"] for c in s["chapters"]]
                if (len(reference_chapters) != len(source_chapters)
                        or {c["id"] for c in reference_chapters} != source_chapters
                        or any(not isinstance(c["title"], str) or not c["title"].strip()
                               or c.get("placeholder") for c in reference_chapters)):
                    raise ApiError("Title reference must provide a non-placeholder reviewed title for every exact chapter identity")
                title_reference = {c["id"]: c["title"] for c in reference_chapters}
            if args.target_mapping:
                if args.expected_idnumber is not None or args.mapping_output:
                    parser.error("--target-mapping cannot be combined with --expected-idnumber/--mapping-output")
                mapping = load_target_mapping(args.target_mapping, args.url, proposal, template_hash)
                courseid = mapping["target"]["id"]
            else:
                if args.expected_idnumber is None:
                    parser.error("--course-id requires explicit --expected-idnumber (use '' for blank legacy IDs)")
                if args.course_id is None or args.course_id <= 1:
                    parser.error("--course-id must select a non-site-home course")
                courseid = args.course_id
            paths = [args.output] + ([args.mapping_output] if args.mapping_output else [])
            if len({path.resolve() for path in paths}) != len(paths):
                parser.error("Plan and mapping outputs must be distinct")
            with ExitStack() as stack:
                streams = {}
                for key, path in (("plan", args.output), ("mapping", args.mapping_output)):
                    if path:
                        streams[key] = stack.enter_context(os.fdopen(
                            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"))
                client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
                mapped = client.call("inspect_managed", courseid=courseid)
                managed = validate_managed(mapped, courseid)
                if args.target_mapping:
                    if managed["course"] != mapping["target"]:
                        raise ApiError("Mapped target identity/metadata changed; re-inspect before planning")
                elif managed["course"]["idnumber"] != args.expected_idnumber:
                    raise ApiError("Inspected course idnumber differs from explicit expected identity")
                proposal_identity = proposal["course"]["id"]
                target_mapping = {
                    "schema_version": 1, "document_type": "moodle-course-target-mapping", "status": "review-only",
                    "site_url": args.url.rstrip("/"), "template_sha256": template_hash,
                    "course_identity": proposal_identity, "target": managed["course"],
                }
                planner_spec = importlib.util.spec_from_file_location(
                    "primary_content_planner", Path(__file__).with_name("moodle-template-plan.py"))
                if planner_spec is None or planner_spec.loader is None:
                    raise ApiError("Cannot load reviewed template planner")
                planner = importlib.util.module_from_spec(planner_spec)
                planner_spec.loader.exec_module(planner)
                proposal, inspection = planner.inspect_template(
                    args.template, args.source_root, args.artifact_root,
                    args.exemplar_source_root, args.exemplar_artifact_root)
                if inspection["template_sha256"] != template_hash:
                    raise ApiError("Template changed during inspection")
                question_types = None
                question_types_hash = None
                if args.mcq_types:
                    question_types, question_types_hash = planner.load_question_type_catalog(args.mcq_types)
                plan = planner.build_managed_content_plan(proposal, inspection, {
                    **managed, "site_url": args.url.rstrip("/"), "course_identity": proposal_identity},
                    title_reference, title_reference_hash, question_types)
                if question_types_hash:
                    plan["question_type_catalog_sha256"] = question_types_hash
                if args.title_reference:
                    plan["title_reference"] = {"document_type": "moodle-course-content-proposal",
                        "template_sha256": title_reference_hash, "chapter_count": len(title_reference)}
                plan["target_mapping"] = target_mapping
                plan.pop("planhash", None)
                plan["planhash"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False).encode("utf-8")).hexdigest()
                streams["plan"].write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
                if "mapping" in streams:
                    streams["mapping"].write(json.dumps(target_mapping, ensure_ascii=False, indent=2) + "\n")
            print(f"Read-only primary-content plan: {plan['summary']}; saved {args.output}")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Primary-content planning failed; no adoption or writes occurred: {exc}") from exc
        return
    client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
    if args.command == "catalog-entity":
        if args.operation == "inspect":
            if args.entity_id <= 0 or (args.entity_type == "course" and args.entity_id <= 1):
                parser.error("Inspect requires an explicit existing category or non-site-home course ID")
            if (args.fields_file or args.expected_name is not None or args.expected_idnumber is not None
                    or args.apply or args.expected_plan or args.confirm or args.backup_confirmed or args.exclusive
                    or args.allow_populated or args.allow_unmanaged):
                parser.error("Inspect does not accept write or identity-confirmation options")
            result = validate_catalog_entity_snapshot(
                client.call("catalog_entity_snapshot", entitytype=args.entity_type, entityid=args.entity_id),
                args.entity_type, args.entity_id)
            report = {
                "schema_version": 1, "document_type": "moodle-course-category-snapshot",
                "readonly": True, "site_url": args.url.rstrip("/"), "result": result,
            }
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(f"Course/category snapshot: {args.entity_type} {args.entity_id}; saved {args.output}")
            return

        creating = args.operation == "create"
        deleting = args.operation == "delete"
        if creating:
            if args.entity_id != 0 or args.expected_name is not None or args.expected_idnumber is not None:
                parser.error("Create uses --entity-id 0 and no existing identity options")
        else:
            if (args.entity_id <= 0 or (args.entity_type == "course" and args.entity_id <= 1)
                    or args.expected_name is None or args.expected_idnumber is None
                    or not args.expected_name or args.expected_name != args.expected_name.strip()
                    or args.expected_idnumber != args.expected_idnumber.strip()):
                parser.error("Update/delete requires an exact existing ID, name and idnumber (use '' if blank)")
        if deleting:
            if args.fields_file:
                parser.error("Delete does not accept --fields-file")
        elif not args.fields_file:
            parser.error("Create/update requires --fields-file containing a JSON object")
        if args.allow_unmanaged and (args.entity_type != "course" or not deleting):
            parser.error("--allow-unmanaged is only valid when deleting a course")
        if args.allow_populated and not deleting:
            parser.error("--allow-populated is only valid for deletion")
        if args.apply and (not args.expected_plan or not args.confirm
                           or not args.backup_confirmed or not args.exclusive):
            parser.error("--apply requires --expected-plan, --confirm, --backup-confirmed and --exclusive")
        if not args.apply and (args.expected_plan or args.confirm):
            parser.error("--expected-plan and --confirm are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be the 64-character lowercase hexadecimal planhash")
        fields = {}
        if not deleting:
            try:
                raw_fields = args.fields_file.read_text(encoding="utf-8")
                if len(raw_fields.encode("utf-8")) > 131072:
                    raise ApiError("Course/category fields file exceeds 128 KiB")

                def unique_object(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError(f"duplicate JSON key: {key}")
                        result[key] = value
                    return result

                fields = json.loads(raw_fields, object_pairs_hook=unique_object)
                if not isinstance(fields, dict) or not fields:
                    raise ApiError("Course/category fields file must contain a nonempty JSON object")
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise ApiError(f"Cannot read course/category fields file: {exc}") from exc
        fieldsjson = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
        parameters = {
            "entitytype": args.entity_type, "operation": args.operation, "entityid": args.entity_id,
            "expectedname": args.expected_name or "", "expectedidnumber": args.expected_idnumber or "",
            "fieldsjson": fieldsjson, "allowpopulated": args.allow_populated,
            "allowunmanaged": args.allow_unmanaged,
        }
        preview = validate_catalog_entity_result(
            client.call("catalog_entity_manage", **parameters, dryrun=True, expectedhash="", confirm=False),
            True, parameters)
        if args.apply and preview["planhash"] != args.expected_plan:
            raise ApiError("Fresh course/category preview differs from --expected-plan; no write was attempted")
        if args.apply and preview["requiresacknowledgement"] and not args.allow_populated:
            raise ApiError("The course is populated; preview and apply with --allow-populated")
        result = preview
        if args.apply:
            result = validate_catalog_entity_result(
                client.call("catalog_entity_manage", **parameters, dryrun=False,
                            expectedhash=args.expected_plan, confirm=True),
                False, parameters, args.expected_plan)
        report = {
            "schema_version": 1, "document_type": "moodle-course-category-crud",
            "readonly": not args.apply, "site_url": args.url.rstrip("/"),
            "target": parameters, "preview": preview, "result": result,
        }
        with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "w", encoding="utf-8") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"Course/category {args.operation} {'applied' if args.apply else 'preview'}: "
              f"{args.entity_type} {result['entityid']}; saved {args.output}")
        return
    if args.command == "inspect-managed":
        try:
            inspect_managed_command(args, client, parser)
        except (OSError, ValueError) as exc:
            raise ApiError(f"Managed inspection failed; no adoption or content writes occurred: {exc}") from exc
        return
    if args.command == "delete-managed":
        if args.course_id <= 1:
            parser.error("Select an explicit non-site-home managed course ID")
        if args.target_type == "course":
            if args.target_id != 0 or args.target_idnumber is not None or args.target_module is not None:
                parser.error("A course target uses --target-id 0 and no module identity options")
            targetidnumber = ""
            targetmodule = ""
        elif args.target_type == "section":
            if args.target_id <= 0 or args.target_idnumber is not None or args.target_module is not None:
                parser.error("A section target requires a positive --target-id and no module identity options")
            targetidnumber = ""
            targetmodule = ""
        else:
            if (args.target_id <= 0 or args.target_idnumber is None or args.target_module is None
                    or not re.fullmatch(r"[a-z][a-z0-9_]*", args.target_module)):
                parser.error("A module target requires a positive --target-id and exact module/idnumber identities")
            targetidnumber = args.target_idnumber
            targetmodule = args.target_module
        if args.apply and (not args.expected_plan or not args.confirm_delete
                           or not args.backup_confirmed or not args.exclusive):
            parser.error("--apply requires --expected-plan, --confirm-delete, --backup-confirmed and --exclusive")
        if not args.apply and (args.expected_plan or args.confirm_delete):
            parser.error("--expected-plan and --confirm-delete are only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be the 64-character lowercase hexadecimal planhash")
        parameters = {
            "courseid": args.course_id, "courseidnumber": args.course_idnumber,
            "targettype": args.target_type, "targetid": args.target_id,
            "targetname": args.target_name, "targetidnumber": targetidnumber,
            "targetmodule": targetmodule, "allowpopulated": args.allow_populated,
        }
        try:
            preview = validate_managed_delete_result(
                client.call("managed_delete", **parameters, dryrun=True, expectedhash=""),
                True, parameters)
            if args.apply and preview["planhash"] != args.expected_plan:
                raise ApiError("Fresh deletion preview differs from --expected-plan; no deletion was attempted")
            if args.apply and preview["requiresacknowledgement"] and not args.allow_populated:
                raise ApiError("The reviewed target is populated; preview and apply with --allow-populated")
            result = preview
            if args.apply:
                result = validate_managed_delete_result(
                    client.call("managed_delete", **parameters, dryrun=False,
                                expectedhash=args.expected_plan, confirmdelete=True),
                    False, parameters, args.expected_plan)
            report = {
                "schema_version": 1, "document_type": "moodle-managed-deletion",
                "readonly": not args.apply, "site_url": args.url.rstrip("/"),
                "target": parameters, "preview": preview, "result": result,
            }
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as stream:
                stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            raise ApiError(f"Managed deletion failed; inspect Moodle state before retry: {exc}") from exc
        print(f"Managed deletion {'applied' if args.apply else 'preview'}: "
              f"{preview['targettype']} {preview['targetid']} ({preview['targetname']}); saved {args.output}")
        return
    if args.command in ("pilot-chapter", "pilot-quiz", "shared-bank-quiz", "shared-bank-chapter",
                        "primary-bank-quiz", "assessment-quiz", "assessment-batch", "primary-tutorial-resource", "prune-primary-tutorial-resource",
                        "primary-chapter-structure", "primary-chapter-batch", "primary-tutorial-batch",
                        "primary-quiz-batch", "course-structure"):
        local_only = ("pilot-chapter", "pilot-quiz", "shared-bank-quiz", "shared-bank-chapter")
        if args.command in local_only and urlsplit(args.url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ApiError("The fixed chapter pilot is restricted to localhost")
        if args.command == "course-structure":
            if args.course_id <= 1:
                parser.error("Select an explicit non-site-home course ID")
            if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive):
                parser.error("--apply requires --expected-plan, --backup-confirmed and --exclusive")
            if not args.apply and args.expected_plan:
                parser.error("--expected-plan is only used with --apply")
            if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
                parser.error("--expected-plan must be the 64-character lowercase hexadecimal planhash")
            try:
                source = load_course_structure_plan(args.plan, args.course_id)
                parameters = {
                    "courseid": args.course_id, "templatehash": source["templatehash"],
                    "desiredjson": source["desiredjson"], "dryrun": not args.apply,
                    "expectedhash": args.expected_plan or "",
                }
                result = validate_course_structure_result(
                    client.call("course_structure", **parameters), not args.apply,
                    args.course_id, args.expected_plan or "")
                report = {
                    "schema_version": 1, "document_type": "moodle-course-structure-apply",
                    "readonly": not args.apply, "site_url": args.url.rstrip("/"),
                    "courseid": args.course_id, "course_identity": source["courseidentity"],
                    "template_plan_sha256": source["templateplanhash"], "result": result,
                }
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Course structure operation failed; inspect Moodle state before retry: {exc}") from exc
            print(f"Course structure {result['action']}: {len(result['operations'])} operation(s); saved {args.output}")
            return
        targetid = args.quiz_cmid if args.command == "shared-bank-quiz" else args.course_id
        if targetid <= 0 or (args.command == "prune-primary-tutorial-resource"
                             and min(args.chapter_cmid, args.resource_cmid) <= 0):
            parser.error("Target ID must be positive")
        if args.command == "prune-primary-tutorial-resource" and (
                not re.fullmatch(r"(?:neet-ug|jee-main|jee-advanced|wbjee):[a-z0-9-]+:class(?:11|12):"
                                 r"(?:physics|chemistry|biology|mathematics):[a-z0-9]+(?:-[a-z0-9]+)*", args.chapter_id)
                or not re.fullmatch(r"bcm:tutorial:[0-9a-f]{32}", args.idnumber)
                or not re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256)):
            parser.error("Deletion requires a supported chapter, managed tutorial idnumber, and SHA-256")
        if args.apply and (not args.expected_plan or not args.backup_confirmed or not args.exclusive):
            parser.error("--apply requires --expected-plan, --backup-confirmed, and --exclusive")
        if not args.apply and args.expected_plan:
            parser.error("--expected-plan is only used with --apply")
        if args.expected_plan and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
            parser.error("--expected-plan must be the 64-character lowercase hexadecimal planhash")
        if args.command == "assessment-batch":
            if bool(args.review) != args.apply:
                parser.error("--review is required only with --apply")
            try:
                scope = assessment_batch_scope(args.inventory, args.manifest, args.url, args.course_id,
                    args.bank_context_id, args.seconds_per_question, args.grace_period)
                if args.apply:
                    verify_batch_review(args.review, scope, args.expected_plan)
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    if not args.apply:
                        stream.write(json.dumps(scope, ensure_ascii=False, indent=2) + "\n")
                    else:
                        write_batch_event(stream, {"event": "start", "batchhash": scope["batchhash"]})
                        for item in scope["operations"]:
                            parameters = item["parameters"]
                            source = assessment_quiz_source(args.inventory, parameters["quizidnumber"],
                                Path(item["import_result"]), args.course_id, args.bank_context_id,
                                args.seconds_per_question, args.grace_period)
                            if (source["inventoryhash"] != scope["inventoryhash"] or source["parameters"] != parameters
                                    or source["expected_questions"] != item["expected_questions"]):
                                raise ApiError("An assessment source or import changed during execution")
                            write_batch_event(stream, {"event": "pending", "identity": parameters["quizidnumber"]})
                            preview = validate_primary_quiz(client.call(
                                "assessment_quiz", **parameters, dryrun=True, expectedhash=""),
                                True, source["expected_questions"])
                            result = preview
                            if preview["action"] != "keep":
                                result = validate_primary_quiz(client.call(
                                    "assessment_quiz", **parameters, dryrun=False, expectedhash=preview["planhash"]),
                                    False, source["expected_questions"], preview["planhash"])
                            write_batch_event(stream, {"event": "completed", "identity": parameters["quizidnumber"],
                                                       "result": result})
                        write_batch_event(stream, {"event": "complete", "batchhash": scope["batchhash"]})
            except (ApiError, OSError, ValueError) as exc:
                raise ApiError(f"Assessment batch failed; inspect journal and Moodle state before retry: {exc}") from exc
            print(f"Assessment batch {'journal' if args.apply else 'review'} saved: {args.output}")
            return
        if args.command == "assessment-quiz":
            try:
                source = assessment_quiz_source(args.inventory, args.identity, args.import_result, args.course_id,
                                                args.bank_context_id, args.seconds_per_question, args.grace_period)
                parameters = source["parameters"]
                if args.expected_current_name is not None:
                    if not re.fullmatch(r"Year [1-9][0-9]*", args.expected_current_name):
                        parser.error("--expected-current-name must be an exact legacy Year N name")
                    parameters["expectedoldname"] = args.expected_current_name
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_primary_quiz(client.call(
                        "assessment_quiz", **parameters, dryrun=not args.apply, expectedhash=args.expected_plan or ""),
                        not args.apply, source["expected_questions"], args.expected_plan or "",
                        allow_rename=args.expected_current_name is not None)
                    stream.write(json.dumps({"inventoryhash": source["inventoryhash"], "parameters": parameters,
                                             "result": result}, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Assessment quiz failed; inspect quiz slots and import audits before retry: {exc}") from exc
            print(f"Assessment quiz {result['action']}: {result['questioncount']} questions; saved {args.output}")
            return
        if args.command == "primary-quiz-batch":
            if bool(args.review) != args.apply:
                parser.error("--review is required only with --apply")
            try:
                scope = primary_quiz_batch_scope(args.plan, args.manifest, args.artifact_root, args.url,
                    args.course_id, args.bank_context_id, args.approve_shared_parent, args.approve_existing_quiz,
                    args.native_idnumber, args.quiz_kind, args.seconds_per_question, args.grace_period,
                    args.question_type)
                if args.apply:
                    verify_batch_review(args.review, scope, args.expected_plan)
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    if not args.apply:
                        stream.write(json.dumps(scope, ensure_ascii=False, indent=2) + "\n")
                    else:
                        write_batch_event(stream, {"event": "start", "batchhash": scope["batchhash"]})
                        for item in scope["operations"]:
                            parameters = item["parameters"]
                            source = primary_quiz_source(args.plan, [Path(path) for path in item["import_results"]],
                                args.artifact_root, parameters["chapterid"], args.url, args.course_id,
                                args.bank_context_id, args.approve_shared_parent, args.approve_existing_quiz,
                                args.native_idnumber, args.quiz_kind, args.seconds_per_question, args.grace_period,
                                args.question_type)
                            if (source["planhash"] != scope["content_planhash"]
                                    or source["parameters"] != parameters
                                    or source["expected_questions"] != item["expected_questions"]
                                    or source["expected_quizcmid"] != item["expected_quizcmid"]):
                                raise ApiError("A batch source or import result changed during execution")
                            write_batch_event(stream, {"event": "pending", "chapterid": parameters["chapterid"]})
                            preview = validate_primary_quiz(client.call(
                                "primary_bank_quiz", **parameters, dryrun=True, expectedhash=""),
                                True, source["expected_questions"])
                            if preview["quizcmid"] != (source["expected_quizcmid"] or 0):
                                raise ApiError("Moodle quiz identity differs from the reviewed content plan")
                            result = preview
                            if preview["action"] != "keep":
                                result = validate_primary_quiz(client.call(
                                    "primary_bank_quiz", **parameters, dryrun=False,
                                    expectedhash=preview["planhash"]), False, source["expected_questions"],
                                    preview["planhash"])
                                if (source["expected_quizcmid"] is not None
                                        and result["quizcmid"] != source["expected_quizcmid"]):
                                    raise ApiError("Moodle returned a different reviewed quiz identity")
                            write_batch_event(stream, {"event": "completed", "chapterid": parameters["chapterid"],
                                                       "result": result})
                        write_batch_event(stream, {"event": "complete", "batchhash": scope["batchhash"]})
            except (ApiError, OSError, ValueError) as exc:
                raise ApiError(f"Quiz batch failed; inspect the journal and Moodle state before retry: {exc}") from exc
            print(f"Quiz batch {'journal' if args.apply else 'review'} saved: {args.output}")
            return
        if args.command == "primary-tutorial-batch":
            if bool(args.review) != args.apply:
                parser.error("--review is required only with --apply")
            try:
                scope = primary_tutorial_batch_scope(args.plan, args.artifact_root, args.items, args.url,
                                                     args.course_id, args.approve_shared_parent, args.native_idnumber)
                if args.apply:
                    verify_batch_review(args.review, scope, args.expected_plan)
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    if not args.apply:
                        stream.write(json.dumps(scope, ensure_ascii=False, indent=2) + "\n")
                    else:
                        write_batch_event(stream, {"event": "start", "batchhash": scope["batchhash"]})
                        for item in scope["operations"]:
                            parameters = item["parameters"]
                            source = primary_tutorial_source(args.plan, args.artifact_root, parameters["chapterid"],
                                parameters["role"], args.url, args.course_id, args.approve_shared_parent,
                                args.native_idnumber)
                            if (source["planhash"] != scope["content_planhash"]
                                    or {key: value for key, value in source["parameters"].items()
                                        if key != "contentbase64"} != parameters
                                    or source["expected_action"] != item["expected_action"]
                                    or source["expected_resourcecmid"] != item["expected_resourcecmid"]):
                                raise ApiError("A batch source changed during execution")
                            write_batch_event(stream, {"event": "pending", "chapterid": parameters["chapterid"],
                                                       "role": parameters["role"]})
                            preview = validate_primary_resource(client.call(
                                "primary_tutorial_resource", **source["parameters"], dryrun=True,
                                expectedhash="", allowupdate=False), True, source)
                            result = preview
                            if preview["action"] in ("create", "fill"):
                                result = validate_primary_resource(client.call(
                                    "primary_tutorial_resource", **source["parameters"], dryrun=False,
                                    expectedhash=preview["planhash"], allowupdate=False),
                                    False, source, preview["planhash"])
                            write_batch_event(stream, {"event": "completed", "chapterid": parameters["chapterid"],
                                                       "role": parameters["role"], "result": result})
                        write_batch_event(stream, {"event": "complete", "batchhash": scope["batchhash"]})
            except (ApiError, OSError, ValueError) as exc:
                raise ApiError(f"Tutorial batch failed; inspect the journal and Moodle state before retry: {exc}") from exc
            print(f"Tutorial batch {'journal' if args.apply else 'review'} saved: {args.output}")
            return
        if args.command == "primary-chapter-batch":
            if bool(args.review) != args.apply:
                parser.error("--review is required only with --apply")
            try:
                scope = primary_chapter_batch_scope(args.plan, args.template, args.artifact_root,
                                                    args.chapter_ids, args.course_id, args.url, args.native_idnumber)
                if args.apply:
                    verify_batch_review(args.review, scope, args.expected_plan)
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    if not args.apply:
                        stream.write(json.dumps(scope, ensure_ascii=False, indent=2) + "\n")
                    else:
                        write_batch_event(stream, {"event": "start", "batchhash": scope["batchhash"]})
                        subjects = {}
                        for item in scope["operations"]:
                            parameters = item["parameters"]
                            current = primary_chapter_source(args.plan, args.template, args.artifact_root,
                                                             parameters["chapterid"], args.course_id,
                                                             args.native_idnumber)
                            if (current["parameters"] != parameters or current["planhash"] != item["native_planhash"]
                                    or current["reviewed_candidates"] != item["reviewed_candidates"]):
                                raise ApiError("A batch source changed during execution")
                            write_batch_event(stream, {"event": "pending", "chapterid": parameters["chapterid"]})
                            preview = validate_primary_chapter(client.call(
                                "primary_chapter", **parameters, dryrun=True, expectedhash="", allowupdate=False),
                                True, parameters, "")
                            expected = dict(item["reviewed_candidates"])
                            if item["subjectkey"] in subjects and expected["subjectsectionid"] == 0:
                                expected["subjectsectionid"] = subjects[item["subjectkey"]]
                            if any(preview[key] != value for key, value in expected.items()):
                                raise ApiError("Moodle state differs from the reviewed native candidates")
                            if preview["action"] not in scope["allowed_actions"]:
                                raise ApiError("Batch does not approve updates; review this chapter separately")
                            result = preview
                            if preview["action"] == "create":
                                result = validate_primary_chapter(client.call(
                                    "primary_chapter", **parameters, dryrun=False,
                                    expectedhash=preview["planhash"], allowupdate=False),
                                    False, parameters, preview["planhash"])
                                if result["action"] != "create":
                                    raise ApiError("Moodle returned an unexpected batch action")
                            subjects[item["subjectkey"]] = result["subjectsectionid"]
                            write_batch_event(stream, {"event": "completed", "chapterid": parameters["chapterid"],
                                                       "result": result})
                        write_batch_event(stream, {"event": "complete", "batchhash": scope["batchhash"]})
            except (ApiError, OSError, ValueError) as exc:
                raise ApiError(f"Chapter batch failed; inspect the journal and Moodle state before retry: {exc}") from exc
            print(f"Chapter batch {'journal' if args.apply else 'review'} saved: {args.output}")
            return
        if args.command == "primary-chapter-structure":
            if not args.apply and args.approve_update:
                parser.error("--approve-update is only used with --apply")
            try:
                source = primary_chapter_source(
                    args.plan, args.template, args.artifact_root, args.chapter_id, args.course_id, args.native_idnumber)
                parameters = source["parameters"]
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_primary_chapter(client.call(
                        "primary_chapter", **parameters, dryrun=not args.apply,
                        expectedhash=args.expected_plan or "", allowupdate=args.approve_update),
                        not args.apply, parameters, args.expected_plan or "")
                    report = {
                        "site_url": args.url.rstrip("/"), "template_sha256": parameters["templatehash"],
                        "native_plan_sha256": source["planhash"], "courseid": args.course_id,
                        "subjectkey": source["subjectkey"], "chapterid": args.chapter_id, "result": result,
                    }
                    stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Primary chapter structure failed; inspect course state before retry: {exc}") from exc
            print(f"Primary chapter structure {result['action']}: chapter module {result['chaptercmid']}; saved {args.output}")
            return
        if args.command == "shared-bank-chapter":
            try:
                _, parameters = shared_chapter_source(args.template, args.import_report, args.chapter_id, args.url)
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_shared_chapter(client.call(
                        "shared_bank_chapter", courseid=args.course_id, **parameters,
                        dryrun=not args.apply, expectedhash=args.expected_plan or ""),
                        not args.apply, args.course_id, parameters["title"])
                    stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Shared-bank chapter failed; inspect course state before retry: {exc}") from exc
            print(f"Shared-bank chapter {result['action']}: quiz module {result['quizcmid']}; saved {args.output}")
            return
        if args.command == "shared-bank-quiz":
            try:
                item, parameters = shared_quiz_source(args.import_report, args.chapter_id, args.url)
                if args.quiz_name is not None:
                    parameters["quizname"] = args.quiz_name
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_quiz_pilot(client.call(
                        "shared_bank_quiz", quizcmid=args.quiz_cmid, **parameters,
                        dryrun=not args.apply, expectedhash=args.expected_plan or ""), not args.apply)
                    if (result["quizcmid"] != args.quiz_cmid
                            or {q["questionid"] for q in result["questions"]} != set(item["questionids"])
                            or {q["entryid"] for q in result["questions"]} != set(item["entryids"])
                            or any(q["version"] != 1 for q in result["questions"])):
                        raise ApiError("Quiz result differs from reviewed import; inspect slots/audits before any retry")
                    stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Shared-bank quiz failed; inspect slots/audits before retry: {exc}") from exc
            print(f"Shared-bank quiz {result['action']}: {result['questioncount']} questions; saved {args.output}")
            return
        if args.command == "primary-tutorial-resource":
            try:
                source = primary_tutorial_source(
                    args.plan, args.artifact_root, args.chapter_id, args.role, args.url,
                    args.course_id, args.approve_shared_parent, args.native_idnumber)
                if args.apply and source["expected_action"] == "update" and not args.approve_update:
                    parser.error("Updating an existing tutorial requires --approve-update")
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_primary_resource(client.call(
                        "primary_tutorial_resource", **source["parameters"], dryrun=not args.apply,
                        expectedhash=args.expected_plan or "", allowupdate=args.approve_update),
                        not args.apply, source, args.expected_plan or "")
                    stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Primary tutorial operation failed; inspect resource identity/content before retry: {exc}") from exc
            print(f"Primary tutorial {result['action']}: module {result['resourcecmid']}; saved {args.output}")
            return
        if args.command == "prune-primary-tutorial-resource":
            if args.apply and not args.approve_delete:
                parser.error("Deleting a tutorial requires --approve-delete")
            parameters = {
                "courseid": args.course_id, "chaptercmid": args.chapter_cmid, "chapterid": args.chapter_id,
                "resourcecmid": args.resource_cmid, "idnumber": args.idnumber,
                "expectedsha256": args.expected_sha256,
            }
            source = {"parameters": parameters}
            try:
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_primary_resource_delete(client.call(
                        "primary_tutorial_resource_delete", **parameters, dryrun=not args.apply,
                        expectedhash=args.expected_plan or "", allowdelete=args.approve_delete),
                        not args.apply, source, args.expected_plan or "")
                    stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Primary tutorial deletion failed; inspect resource identity/content before retry: {exc}") from exc
            print(f"Primary tutorial {result['action']}: module {result['resourcecmid']}; saved {args.output}")
            return
        if args.command == "primary-bank-quiz":
            if args.bank_context_id <= 0 or len({path.resolve() for path in args.import_results}) != len(args.import_results):
                parser.error("--bank-context-id must be positive and import result files must be distinct")
            try:
                source = primary_quiz_source(
                    args.plan, args.import_results, args.artifact_root, args.chapter_id, args.url,
                    args.course_id, args.bank_context_id, args.approve_shared_parent,
                    args.approve_existing_quiz, args.native_idnumber, args.quiz_kind,
                    args.seconds_per_question, args.grace_period, args.question_type)
                parameters = source["parameters"]
                with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               "w", encoding="utf-8") as stream:
                    result = validate_primary_quiz(client.call(
                        "primary_bank_quiz", **parameters, dryrun=not args.apply,
                        expectedhash=args.expected_plan or ""), not args.apply, source["expected_questions"],
                        args.expected_plan or "")
                    if (source["expected_quizcmid"] is not None
                            and result["quizcmid"] != source["expected_quizcmid"]):
                        raise ApiError("Primary quiz result differs from the reviewed existing quiz identity")
                    stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError) as exc:
                raise ApiError(f"Primary quiz failed; inspect quiz slots and import audits before retry: {exc}") from exc
            print(f"Primary quiz {result['action']}: {result['questioncount']} questions; saved {args.output}")
            return
        if args.command == "pilot-quiz":
            if not 1 <= len(args.import_ids) <= 10 or min(args.import_ids) <= 0 or len(set(args.import_ids)) != len(args.import_ids):
                parser.error("--import-ids requires 1-10 distinct positive audit IDs")
            result = client.call("pilot_quiz", courseid=args.course_id, importids=args.import_ids,
                                 dryrun=not args.apply, expectedhash=args.expected_plan or "")
            print(json.dumps(validate_quiz_pilot(result, not args.apply), ensure_ascii=False, indent=2))
            return
        assets = {}
        for kind in ("html", "pdf"):
            path = getattr(args, kind + "_file")
            try:
                with path.open("rb") as source:
                    content = source.read(5 * 1024 * 1024 + 1)
            except OSError as exc:
                raise ApiError(f"Cannot read {kind.upper()} tutorial: {exc}") from exc
            if not content or len(content) > 5 * 1024 * 1024:
                raise ApiError("Each tutorial must be nonempty and at most 5 MiB")
            if kind == "html":
                try:
                    text = content.decode("utf-8")
                except UnicodeError:
                    raise ApiError("HTML tutorial must be UTF-8") from None
                if "<html" not in text.lower():
                    raise ApiError("Provide a standalone HTML tutorial")
            elif not content.startswith(b"%PDF-"):
                raise ApiError("PDF tutorial is missing its PDF header")
            assets[kind + "base64"] = base64.b64encode(content).decode("ascii")
        result = client.call("pilot_chapter", courseid=args.course_id, **assets,
                             dryrun=not args.apply, expectedhash=args.expected_plan or "")
        print(json.dumps(validate_pilot(result, not args.apply), ensure_ascii=False, indent=2))
        return
    catalog = validate_catalog(client.call("list_catalog"))
    if args.json:
        output = catalog if args.kind == "all" else {args.kind: catalog[args.kind]}
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print_human(catalog, args.kind)


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
