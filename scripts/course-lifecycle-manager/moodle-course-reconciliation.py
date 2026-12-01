"""Read-only comparison of a template with one explicitly selected Moodle course."""

import hashlib
import json
from pathlib import Path


def build_report(inspection, snapshot, site_url):
    desired = inspection["desired_structure"]
    sections = snapshot["sections"]
    modules = snapshot["modules"]
    subjects = {item["key"]: item["sectionid"] for item in snapshot["subjects"]}
    quizzes = {item["cmid"]: item for item in snapshot["quizzes"]}
    files = {}
    for item in snapshot["files"]:
        files.setdefault(item["cmid"], []).append(item)
    chapters = {item["id"]: item for item in inspection["chapters"]}
    by_id = {section["id"]: section for section in sections}
    operations = []
    candidate_sections = set()
    candidate_modules = set()

    def norm(value):
        return " ".join(value.split()).casefold()

    def module_candidate(module, identity, parent_ids):
        reasons = []
        if module.get("managedidentity", module["idnumber"]) == identity:
            reasons.append("identity")
        if module["sectionid"] not in parent_ids:
            reasons.append("different-parent")
        return {"id": module["id"], "idnumber": module["idnumber"],
                "managedidentity": module.get("managedidentity", module["idnumber"]), "name": module["name"],
                "module": module["module"], "sectionid": module["sectionid"], "visible": module["visible"],
                "deletioninprogress": module["deletioninprogress"], "match": reasons}

    def status(candidates, parents_resolved):
        if len(candidates) > 1:
            return "ambiguous"
        if candidates:
            return "review-candidate"
        return "missing" if parents_resolved else "parent-unresolved"

    def find_modules(identity, name, kind, parents):
        result = []
        for module in modules:
            identity_match = module.get("managedidentity", module["idnumber"]) == identity
            name_match = (module["module"] == kind and module["sectionid"] in parents
                          and norm(module["name"]) == norm(name))
            if identity_match or name_match:
                item = module_candidate(module, identity, parents)
                if name_match:
                    item["match"].append("name-and-parent")
                if module["module"] != kind:
                    item["match"].append("different-module-type")
                result.append(item)
                candidate_modules.add(module["id"])
        return sorted(result, key=lambda item: item["id"])

    def add_activity(activity, parent_ids, chapter=None, section_key=None):
        name = activity["title"]
        if chapter and activity["module"] == "resource" and activity["id"] in ("html-tutorial", "pdf-tutorial"):
            name = chapter["title"] + " (" + activity["title"] + ")"
        candidates = find_modules(activity["idnumber"], name, activity["module"], parent_ids)
        expected = {"identity": activity["idnumber"], "name": name, "module": activity["module"],
                    "parent_section_ids": sorted(parent_ids)}
        if chapter:
            expected["chapter_id"] = chapter["id"]
            expected["chapter_identity"] = chapter["idnumber"]
        if section_key:
            expected["section_key"] = section_key
        if activity.get("source"):
            expected["source"] = activity["source"]
        if activity["module"] == "resource" and chapter:
            assets = [item for item in chapters[chapter["id"]]["tutorials"]
                      if item["path"] == activity.get("source")]
            if len(assets) == 1:
                expected["source_status"] = assets[0]["status"]
                expected["sha256"] = assets[0].get("expected_sha256")
                expected["filename"] = Path(assets[0]["path"]).name
        if "question_count" in activity:
            expected["question_count"] = activity["question_count"]
        if "question_type" in activity:
            expected["question_type"] = activity["question_type"]
        for item in candidates:
            if item["module"] == "resource":
                item["files"] = files.get(item["id"], [])
                if expected.get("sha256"):
                    item["source_bytes_match"] = any(
                        file["sha256"] == expected["sha256"] for file in item["files"])
            elif item["module"] == "quiz":
                item["quiz"] = quizzes.get(item["id"])
                item["question_integrity"] = "not-verified"
        operations.append({"kind": "activity", "expected": expected,
                           "status": status(candidates, len(parent_ids) == 1), "candidates": candidates})

    def add_section(section, assessment=False):
        key = ("assessment:" if assessment else "") + section["id"]
        mapped = subjects.get(key)
        candidates = []
        for item in sections:
            reasons = []
            if item["id"] == mapped:
                reasons.append("registered-mapping")
            if not item["component"] and item["number"] > 0 and norm(item["name"]) == norm(section["title"]):
                reasons.append("name")
            if reasons:
                candidates.append({**item, "match": reasons})
                candidate_sections.add(item["id"])
        candidates.sort(key=lambda item: item["id"])
        parent_ids = {item["id"] for item in candidates}
        operations.append({"kind": "section", "expected": {"key": key, "name": section["title"]},
                           "status": status(candidates, True), "candidates": candidates})
        if assessment:
            for activity in section.get("activities", []):
                add_activity(activity, parent_ids, section_key=key)
            return
        for chapter in section["chapters"]:
            candidates = find_modules(chapter["idnumber"], chapter["title"], "subsection", parent_ids)
            child_ids = set()
            for item in candidates:
                linked = [s for s in sections if s["component"] == "mod_subsection"
                          and s["itemid"] == next(m["instanceid"] for m in modules if m["id"] == item["id"])]
                item["child_sections"] = linked
                if item["module"] == "subsection":
                    child_ids.update(s["id"] for s in linked)
                    candidate_sections.update(s["id"] for s in linked)
            operations.append({"kind": "chapter", "expected": {"chapter_id": chapter["id"],
                "identity": chapter["idnumber"], "name": chapter["title"],
                "section_key": key,
                "parent_section_ids": sorted(parent_ids)}, "status": status(candidates, len(parent_ids) == 1),
                "candidates": candidates})
            for activity in chapter["activities"]:
                add_activity(activity, child_ids, chapter)

    for section in desired["sections"]:
        add_section(section)
    for section in desired["assessment_sections"]:
        add_section(section, True)
    extra_sections = [item for item in sections if item["number"] != 0 and item["id"] not in candidate_sections]
    extra_modules = [item for item in modules if item["id"] not in candidate_modules]
    report = {
        "schema_version": 1, "document_type": "moodle-course-reconciliation", "readonly": True,
        "apply_supported": False, "adoption_performed": False, "site_url": site_url.rstrip("/"),
        "course_identity": inspection["course"]["id"], "template_sha256": inspection["template_sha256"],
        "target": snapshot["course"], "snapshotsha256": snapshot["snapshotsha256"],
        "enrolmentcount": snapshot["enrolmentcount"],
        "quiz_attempt_count": sum(quiz["attemptcount"] for quiz in snapshot["quizzes"]),
        "operations": operations, "unmatched_sections": extra_sections, "unmatched_modules": extra_modules,
        "source_issues": inspection["issues"], "snapshot_warnings": snapshot["warnings"],
        "limitations": [
            "Candidates are not approved mappings, including identity, name and file-hash matches.",
            "Question content, types and source provenance are not verified by this comparison.",
            "Chapter and activity order is unavailable in the managed snapshot.",
            "Extra items are preserved; no update, adoption or deletion is authorized.",
            "The two matching inspections are not an atomic snapshot and cannot authorize writes.",
        ],
    }
    report["summary"] = {name: sum(item["status"] == name for item in operations)
                         for name in ("review-candidate", "ambiguous", "missing", "parent-unresolved")}
    report["reporthash"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return report


def review_mapping(report, snapshot, selection, site_url):
    if not isinstance(report, dict):
        raise ValueError("Invalid reconciliation report")
    unsigned = {key: value for key, value in report.items() if key != "reporthash"}
    expected_hash = hashlib.sha256(json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    if (report.get("document_type") != "moodle-course-reconciliation" or report.get("readonly") is not True
            or report.get("apply_supported") is not False or report.get("reporthash") != expected_hash
            or report.get("site_url") != site_url.rstrip("/")
            or report.get("target") != snapshot["course"]
            or report.get("snapshotsha256") != snapshot["snapshotsha256"]):
        raise ValueError("Reconciliation report changed or does not match the current course")
    if (not isinstance(selection, dict) or set(selection) != {"items"} or not isinstance(selection["items"], list)
            or not selection["items"]):
        raise ValueError("Mapping selection must contain a nonempty items list")
    if not isinstance(report.get("operations"), list):
        raise ValueError("Invalid reconciliation operations")
    expected = {}
    for operation in report["operations"]:
        if not isinstance(operation, dict) or operation.get("kind") not in ("section", "chapter", "activity"):
            raise ValueError("Invalid reconciliation operation")
        kind, expected_item = operation["kind"], operation.get("expected")
        if not isinstance(expected_item, dict):
            raise ValueError("Invalid expected reconciliation item")
        identity = expected_item.get("key" if kind == "section" else "identity")
        if not isinstance(identity, str) or not identity:
            raise ValueError("Invalid expected reconciliation identity")
        if kind == "chapter" and not isinstance(expected_item.get("section_key"), str):
            raise ValueError("Invalid expected chapter parent")
        if kind == "activity" and (
                not isinstance(expected_item.get("module"), str)
                or not isinstance(expected_item.get("chapter_identity", expected_item.get("section_key")), str)):
            raise ValueError("Invalid expected activity type or parent")
        key = (kind, identity)
        if key in expected:
            raise ValueError("Reconciliation contains duplicate expected identities")
        expected[key] = expected_item
    sections = {item["id"]: item for item in snapshot["sections"]}
    modules = {item["id"]: item for item in snapshot["modules"]}
    selected, target_ids = {}, {"section": set(), "module": set()}
    for item in selection["items"]:
        if (not isinstance(item, dict) or set(item) != {"kind", "identity", "target_id"}
                or item["kind"] not in ("section", "chapter", "activity")
                or not isinstance(item["identity"], str) or not item["identity"]
                or type(item["target_id"]) is not int or item["target_id"] <= 0):
            raise ValueError("Each mapping requires a kind, expected identity and positive target ID")
        key = (item["kind"], item["identity"])
        target_kind = "section" if item["kind"] == "section" else "module"
        if key not in expected or key in selected or item["target_id"] in target_ids[target_kind]:
            raise ValueError("Mapping identities and target IDs must be unique and present in the report")
        selected[key] = item["target_id"]
        target_ids[target_kind].add(item["target_id"])
    result = []
    for key, target_id in selected.items():
        kind, identity = key
        expected_item = expected[key]
        if kind == "section":
            actual = sections.get(target_id)
            if not actual or actual["component"] or not actual["number"]:
                raise ValueError("Mapped section must be an ordinary non-general section of the selected course")
        else:
            actual = modules.get(target_id)
            required_module = "subsection" if kind == "chapter" else expected_item["module"]
            if not actual or actual["module"] != required_module:
                raise ValueError("Mapped module does not have the expected Moodle module type")
            if kind == "chapter":
                parent = selected.get(("section", expected_item["section_key"]))
                linked = [item for item in sections if sections[item]["component"] == "mod_subsection"
                          and sections[item]["itemid"] == actual["instanceid"]]
                if parent is None or actual["sectionid"] != parent or len(linked) != 1:
                    raise ValueError("Mapped chapter requires its selected subject and one matching child section")
            elif "chapter_identity" in expected_item:
                chapter_id = selected.get(("chapter", expected_item["chapter_identity"]))
                chapter = modules.get(chapter_id)
                linked = [item["id"] for item in snapshot["sections"] if chapter
                          and item["component"] == "mod_subsection" and item["itemid"] == chapter["instanceid"]]
                if len(linked) != 1 or actual["sectionid"] != linked[0]:
                    raise ValueError("Mapped activity requires its selected chapter and exact child section")
            else:
                parent = selected.get(("section", expected_item["section_key"]))
                if parent is None or actual["sectionid"] != parent:
                    raise ValueError("Mapped assessment requires its selected section")
        observed = {"record": actual}
        if kind == "activity" and actual["module"] == "resource":
            observed["files"] = [item for item in snapshot["files"] if item["cmid"] == target_id]
        elif kind == "activity" and actual["module"] == "quiz":
            matches = [item for item in snapshot["quizzes"] if item["cmid"] == target_id]
            if len(matches) != 1:
                raise ValueError("Selected quiz is missing its inspected quiz record")
            observed["quiz"] = matches[0]
            observed["question_integrity"] = "not-verified"
        result.append({"kind": kind, "identity": identity, "target_id": target_id,
                       "expected": expected_item, "actual": observed})
    result.sort(key=lambda item: (item["kind"], item["identity"]))
    document = {"schema_version": 1, "document_type": "moodle-course-reconciliation-mapping",
                "readonly": True, "apply_supported": False, "adoption_performed": False,
                "site_url": site_url.rstrip("/"), "course_identity": report["course_identity"],
                "template_sha256": report["template_sha256"], "reporthash": report["reporthash"],
                "target": snapshot["course"], "snapshotsha256": snapshot["snapshotsha256"], "items": result,
                "limitations": ["Selections are review-only; they do not adopt, update or authorize writes.",
                                "Matching module types and hierarchy does not prove semantic equivalence."]}
    document["mappinghash"] = hashlib.sha256(json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return document


def module_adoption_parameters(mapping, snapshot, site_url, identity):
    if not isinstance(mapping, dict):
        raise ValueError("Invalid mapping review")
    unsigned = {key: value for key, value in mapping.items() if key != "mappinghash"}
    checksum = hashlib.sha256(json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    if (mapping.get("document_type") != "moodle-course-reconciliation-mapping"
            or mapping.get("readonly") is not True or mapping.get("apply_supported") is not False
            or mapping.get("adoption_performed") is not False or mapping.get("mappinghash") != checksum
            or mapping.get("site_url") != site_url.rstrip("/")
            or mapping.get("target") != snapshot["course"]
            or mapping.get("snapshotsha256") != snapshot["snapshotsha256"]
            or not isinstance(mapping.get("items"), list)
            or not isinstance(mapping.get("course_identity"), str)
            or not isinstance(mapping.get("template_sha256"), str)
            or len(mapping["template_sha256"]) != 64):
        raise ValueError("Mapping review changed or does not match the current course")
    matches = [item for item in mapping["items"]
               if isinstance(item, dict) and item.get("identity") == identity
               and item.get("kind") in ("chapter", "activity")]
    if len(matches) != 1:
        raise ValueError("Select exactly one reviewed chapter or activity")
    item = matches[0]
    expected, actual = item.get("expected"), item.get("actual")
    if not isinstance(expected, dict) or not isinstance(actual, dict) or not isinstance(actual.get("record"), dict):
        raise ValueError("Invalid reviewed module")
    record = actual["record"]
    if (expected.get("identity") != identity or type(item.get("target_id")) is not int
            or item["target_id"] <= 0 or record.get("id") != item["target_id"]
            or record not in snapshot["modules"]):
        raise ValueError("Reviewed module does not match the current course")
    modname = "subsection" if item["kind"] == "chapter" else expected.get("module")
    parent = expected.get("section_key") if item["kind"] == "chapter" else (
        expected.get("chapter_identity") or expected.get("section_key"))
    if (not isinstance(modname, str) or record.get("module") != modname
            or not isinstance(parent, str) or not parent):
        raise ValueError("Invalid reviewed module type or parent")
    return {"courseid": snapshot["course"]["id"], "courseidentity": mapping["course_identity"],
            "templatehash": mapping["template_sha256"], "identity": identity, "cmid": item["target_id"],
            "modname": modname, "parentidentity": parent, "snapshotsha256": snapshot["snapshotsha256"]}
