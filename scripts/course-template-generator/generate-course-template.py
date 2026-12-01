"""Generate offline course-content YAML proposals from the pipeline chapter index."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

import yaml


NAME_SPEC = importlib.util.spec_from_file_location(
    "moodle_assessment_names", (Path(__file__).resolve().parent.parent / "course-lifecycle-manager" / "moodle-assessment-names.py"))
if NAME_SPEC is None or NAME_SPEC.loader is None:
    raise ImportError("Cannot load assessment naming rules")
assessment_names = importlib.util.module_from_spec(NAME_SPEC)
NAME_SPEC.loader.exec_module(assessment_names)


SUBJECTS = {
    "neet-ug": ("physics", "chemistry", "biology"),
    "jee-main": ("physics", "chemistry", "mathematics"),
    "jee-advanced": ("physics", "chemistry", "mathematics"),
    "wbjee": ("physics", "chemistry", "mathematics"),
}
LANGUAGES = {
    "neet-ug": {("english",), ("english", "bengali"), ("english", "hindi")},
    "jee-main": {("english",), ("english", "bengali"), ("english", "hindi")},
    "jee-advanced": {("english",), ("english", "hindi")},
    "wbjee": {("english",), ("english", "bengali")},
}
EXAM_NAMES = {"neet-ug": "NEET (UG)", "jee-main": "JEE Main", "jee-advanced": "JEE Advanced", "wbjee": "WBJEE"}
PRODUCTION_EXAM_CATEGORY_NAMES = {
    "neet-ug": "🩺NEET (UG)",
    "jee-main": "🛠️JEE Main",
    "jee-advanced": "🚀JEE Advanced",
    "wbjee": "⚙️WBJEE",
}
PRODUCTION_CLASS_CATEGORY_NAMES = {11: "🟢Class 11", 12: "🟣Class 12"}
TITLECASE_SMALL_WORDS = {
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into",
    "nor", "of", "on", "or", "over", "per", "the", "to", "up", "via", "with",
}
TITLECASE_ACRONYMS = {
    "ADP": "ADP", "ATP": "ATP", "BOD": "BOD", "COD": "COD", "DNA": "DNA",
    "FAD": "FAD", "HIV": "HIV", "IIT": "IIT", "JEE": "JEE", "NAD": "NAD",
    "NCERT": "NCERT", "NEET": "NEET", "NTA": "NTA", "PH": "pH", "RNA": "RNA",
    "SHM": "SHM", "UG": "UG", "WBJEE": "WBJEE",
}
TITLECASE_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)


def external_id(kind, identity):
    return f"bcm:{kind}:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def moodle_title_case(value):
    """Return a display title with title-case words and preserved scientific acronyms."""
    if not isinstance(value, str):
        raise ValueError("Moodle display names must be strings")
    matches = list(TITLECASE_WORD.finditer(value))
    result = value
    for index in reversed(range(len(matches))):
        match = matches[index]
        word = match.group()
        if (len(word) == 1 and match.start() > 0 and match.end() < len(value)
                and value[match.start() - 1] == "(" and value[match.end()] == ")"):
            continue
        acronym = TITLECASE_ACRONYMS.get(word.upper())
        if acronym:
            replacement = acronym
        elif (word.casefold() in {"p", "s", "d", "f"}
              and value[match.end():].lstrip().casefold().startswith(("-",))):
            replacement = word.casefold()
        elif (word.casefold() == "block"
              and re.search(r"\b[pdf]-$", value[:match.start()].casefold().rstrip())):
            replacement = word.casefold()
        elif (word.casefold() in TITLECASE_SMALL_WORDS and index not in (0, len(matches) - 1)
              and value[:match.start()].rstrip()[-1:] not in (":", "!", "?", ".")):
            replacement = word.casefold()
        else:
            lowered = word.casefold()
            replacement = lowered[0].upper() + lowered[1:]
        result = result[:match.start()] + replacement + result[match.end():]
    return result


def validate_moodle_display_name(value, label):
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 254 or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or moodle_title_case(value) != value):
        raise ValueError(f"{label} must be a trimmed Title Case Moodle display name")
    return value


def default_category_path(exam, class_level):
    entries = [
        ("online-test-series", "Online Test Series"),
        (f"exam:{exam}", PRODUCTION_EXAM_CATEGORY_NAMES[exam]),
        (f"class:{exam}:{class_level}", PRODUCTION_CLASS_CATEGORY_NAMES[class_level]),
    ]
    return [
        {"identity": identity, "idnumber": external_id("category", identity), "name": name}
        for identity, name in entries
    ]


def validate_asset(record):
    if not isinstance(record, dict) or not {"path", "sha256"} <= set(record):
        raise ValueError("Invalid indexed artifact")
    path = record["path"]
    digest = record["sha256"]
    if (not isinstance(path, str) or not path or "\\" in path
            or Path(path).is_absolute() or any(part in {"..", "."} for part in path.split("/"))
            or not isinstance(digest, str) or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)):
        raise ValueError("Indexed artifacts require safe relative paths and SHA-256 checksums")
    return dict(record)

def exemplar_quiz(value, chapter_id, languages):
    if (not isinstance(value, dict) or value.get("status") not in ("ready", "incomplete", "unmapped")
            or value.get("mapping_status") not in ("matched", "review-required", "unmapped")
            or not isinstance(value.get("sources"), list) or not isinstance(value.get("question_files"), list)
            or type(value.get("question_count")) is not int or value["question_count"] < 0
            or not isinstance(value.get("issues"), list) or any(not isinstance(i, str) for i in value["issues"])):
        raise ValueError("Invalid indexed Exemplar quiz")
    prefix = ":".join(chapter_id.split(":")[2:4]) + ":"
    sources = []
    ids = set()
    for source in value["sources"]:
        if (not isinstance(source, dict) or not isinstance(source.get("id"), str)
                or not source["id"].startswith(prefix) or source["id"] in ids
                or not isinstance(source.get("title"), str) or not source["title"].strip()):
            raise ValueError("Invalid or cross-class/subject Exemplar quiz source")
        ids.add(source["id"])
        pdf = validate_asset(source.get("source"))
        if pdf["path"] != source["id"].replace(":", "/") + ".pdf":
            raise ValueError("Exemplar source identity/path mismatch")
        sources.append({"id": source["id"], "title": moodle_title_case(source["title"]), "source": pdf})
    files = []
    paths = set()
    for record in value["question_files"]:
        asset = validate_asset(record)
        if (not isinstance(asset.get("source_id"), str) or asset["source_id"] not in ids
                or type(asset.get("question_count")) is not int
                or asset["question_count"] < 1 or asset.get("status") not in ("ready", "incomplete")
                or Path(asset["path"]).suffix.lower() != ".xml" or asset["path"] in paths):
            raise ValueError("Invalid indexed Exemplar question file")
        paths.add(asset["path"])
        asset["checkpoint"] = validate_asset(asset.get("checkpoint"))
        expected = asset["source_id"].replace(":", "/") + "_neet_ug_" + "_".join(languages) + ".xml"
        if (asset["path"] != expected
                or asset["checkpoint"]["path"] != expected.removesuffix(".xml") + ".extract.json"):
            raise ValueError("Exemplar XML/checkpoint path or language mismatch")
        files.append(asset)
    if sum(asset["question_count"] for asset in files) != value["question_count"]:
        raise ValueError("Inconsistent Exemplar question counts")
    if value["status"] == "ready" and (
            value["mapping_status"] != "matched" or not sources or not files or value["issues"]
            or any(asset["status"] != "ready" for asset in files)):
        raise ValueError("Ready Exemplar quiz has incomplete evidence")
    identity = chapter_id + ":" + "+".join(languages)
    return {"idnumber": external_id("exemplar-quiz", identity), "status": value["status"],
            "mapping_status": value["mapping_status"], "sources": sources, "question_files": files,
            "question_count": value["question_count"], "issues": value["issues"]}


def validate_assessment_files(files, kind, course_identity):
    if not isinstance(files, list) or not files:
        raise ValueError("Ready assessment sections require a nonempty file list")
    exam, _, _, languages = course_identity.split(":")
    language = languages.replace("+", "_")
    patterns = {
        "previous-year": r"previous-year-question-bank/" + re.escape(exam)
                         + r"/(?:[a-z0-9][a-z0-9_-]*/){2,5}" + re.escape(language),
        "full-mock": r"full-length-mock-papers/" + re.escape(exam)
                     + r"/[0-9]{4}/" + re.escape(language) + r"/test_[0-9]{3}/full_paper",
    }
    identities, hashes, paths, names = set(), set(), set(), set()
    for sequence, item in enumerate(files, 1):
        expected_names = {f"Year {sequence}" if kind == "previous-year" else f"Mock Test {sequence}"}
        if (kind == "previous-year" and isinstance(item, dict) and isinstance(item.get("categorypath"), str)
                and isinstance(item.get("name"), str) and item["name"] not in expected_names):
            expected_names.add(assessment_names.previous_year_name(item["categorypath"]))
        if (not isinstance(item, dict)
                or set(item) != {"kind", "path", "categorypath", "identity", "status",
                                 "expected_sha256", "question_count", "name"}
                or item["kind"] != kind or item["status"] != "verified"
                or not isinstance(item["categorypath"], str)
                or not re.fullmatch(patterns[kind], item["categorypath"])
                or item["identity"] != external_id("assessment", course_identity + ":" + kind + ":" + item["categorypath"])
                or not isinstance(item["name"], str) or item["name"] not in expected_names
                or type(item["question_count"]) is not int or not 1 <= item["question_count"] <= 250):
            raise ValueError("Invalid assessment file, identity, category or sequence")
        validate_asset({"path": item["path"], "sha256": item["expected_sha256"]})
        if (not item["path"].endswith(".xml") or item["identity"] in identities
                or item["expected_sha256"] in hashes or item["path"] in paths or item["name"] in names):
            raise ValueError("Assessment files must have distinct XML paths, identities, names and hashes")
        identities.add(item["identity"])
        hashes.add(item["expected_sha256"])
        paths.add(item["path"])
        names.add(item["name"])


def generate_template(index, exam, source_set, class_level, languages, draft=False, assessment_assets=None):
    if (not isinstance(index, dict) or type(index.get("schema_version")) is not int or index["schema_version"] != 1
            or index.get("document_type") != "chapter-index" or not isinstance(index.get("chapters"), list)):
        raise ValueError("Expected a version-1 pipeline chapter index")
    if exam not in SUBJECTS or class_level not in (11, 12) or tuple(languages) not in LANGUAGES[exam]:
        raise ValueError("Unsupported exam/class/language combination")
    selected = []
    seen = set()
    for chapter in index["chapters"]:
        if not isinstance(chapter, dict):
            raise ValueError("Invalid indexed chapter")
        if chapter.get("exam") != exam or chapter.get("source_set") != source_set or chapter.get("class") != class_level:
            continue
        if (not isinstance(chapter.get("id"), str) or not chapter["id"] or chapter["id"] in seen
                or chapter.get("subject") not in SUBJECTS[exam]
                or not isinstance(chapter.get("chapter_key"), str) or not chapter["chapter_key"]
                or (chapter.get("title") is not None and not isinstance(chapter["title"], str))
                or type(chapter.get("placeholder")) is not bool
                or not isinstance(chapter.get("issues"), list) or not isinstance(chapter.get("variants"), list)
                or any(not isinstance(variant, dict) for variant in chapter["variants"])
                or (chapter.get("order") is not None
                    and (type(chapter["order"]) is not int or chapter["order"] < 1))):
            raise ValueError("Invalid or duplicate indexed chapter identity/metadata")
        validate_asset(chapter.get("source"))
        seen.add(chapter["id"])
        selected.append(chapter)
    if not selected:
        raise ValueError("No matching chapters; select an indexed exam, source-set and class")
    issues = []
    subjects = []
    for subject in SUBJECTS[exam]:
        members = [chapter for chapter in selected if chapter["subject"] == subject]
        if not members:
            issues.append(f"missing-subject:{subject}")
            continue
        chapters = []
        for chapter in sorted(members, key=lambda row: (row.get("order") or sys.maxsize, row["chapter_key"])):
            variants = [variant for variant in chapter["variants"] if variant.get("languages") == languages]
            if len(variants) != 1:
                raise ValueError(f"Index must contain exactly one requested language variant: {chapter['id']}")
            variant = variants[0]
            if (not isinstance(variant.get("issues"), list) or not isinstance(variant.get("tutorials"), dict)
                    or not isinstance(variant.get("question_files"), list)
                    or type(variant.get("question_count")) is not int or variant["question_count"] < 0):
                raise ValueError(f"Invalid indexed variant: {chapter['id']}")
            problems = list(chapter["issues"]) + list(variant["issues"])
            if any(not isinstance(issue, str) for issue in problems):
                raise ValueError("Readiness issues must be strings")
            if chapter["placeholder"]:
                problems.append("placeholder-syllabus")
            if not chapter["title"]:
                problems.append("missing-title")
            if chapter.get("order") is None:
                problems.append("missing-chapter-order")
            module_identity = chapter["id"] + ":" + "+".join(languages)
            tutorials = {
                role: {**validate_asset(asset), "idnumber": external_id("tutorial", f"{module_identity}:{role}")}
                for role, asset in variant["tutorials"].items()
            }
            if set(tutorials) != {"html", "pdf"}:
                problems.append("missing-tutorials")
            questions = [validate_asset(asset) for asset in variant["question_files"]]
            if (not questions or any(type(asset.get("question_count")) is not int or asset["question_count"] <= 0
                                     for asset in questions)
                    or sum(asset.get("question_count", 0) for asset in questions) != variant["question_count"]):
                problems.append("missing-or-inconsistent-questions")
            if variant.get("status") != "ready":
                problems.append("incomplete-variant")
            target = variant.get("target_questions")
            if type(target) is not int or target < 1:
                problems.append("unknown-question-target")
            if variant.get("generation_status") != "completed":
                problems.append("question-generation-incomplete")
            exemplar = None
            if "exemplar" in variant:
                if exam != "neet-ug":
                    raise ValueError("Exemplar chapter quizzes are only supported for NEET-UG")
                exemplar = exemplar_quiz(variant["exemplar"], chapter["id"], languages)
                problems.extend("exemplar:" + issue for issue in exemplar["issues"])
                if exemplar["status"] != "ready":
                    problems.append("exemplar:not-ready")
            issues.extend(f"{chapter['id']}:{problem}" for problem in problems)
            chapters.append({
                "id": chapter["id"], "idnumber": external_id("chapter", module_identity),
                "title": moodle_title_case(chapter["title"]), "status": "incomplete" if problems else "ready",
                "placeholder": chapter["placeholder"], "issues": sorted(set(problems)),
                "source": validate_asset(chapter["source"]),
                "tutorials": tutorials, "question_files": questions, "question_count": variant["question_count"],
                "target_questions": target, "generation_status": variant.get("generation_status"),
                "quiz_idnumber": external_id("quiz", module_identity),
                "missing_question_files": variant.get("missing_question_files", []),
            })
            if exemplar is not None:
                chapters[-1]["exemplar_quiz"] = exemplar
        subjects.append({"id": subject, "title": subject.capitalize(), "chapters": chapters})
    assessments = []
    identity = f"{exam}:{source_set}:class{class_level}:" + "+".join(languages)
    if assessment_assets is not None and (class_level != 12 or not isinstance(assessment_assets, list)):
        raise ValueError("Assessment inventory is supported only for Class 12")
    if class_level == 12:
        for kind, asset_kind in (("full-length-mocks", "full-mock"), ("previous-year-mocks", "previous-year")):
            files = [asset for asset in assessment_assets if isinstance(asset, dict) and asset.get("kind") == asset_kind] \
                if assessment_assets is not None else []
            if assessment_assets is not None:
                validate_assessment_files(files, asset_kind, identity)
            assessments.append({"kind": kind, "status": "ready" if files else "unresolved", "files": files})
            if not files:
                issues.append(f"unresolved-assessment:{kind}")
        if assessment_assets is not None and sum(len(item["files"]) for item in assessments) != len(assessment_assets):
            raise ValueError("Assessment inventory contains unsupported items")
    if exam == "neet-ug":
        quizzes = [chapter.get("exemplar_quiz") for subject in subjects for chapter in subject["chapters"]]
        status = ("ready" if all(q and q["status"] == "ready" for q in quizzes)
                  else "incomplete" if any(q and q["sources"] for q in quizzes) else "unresolved")
        if status != "ready":
            issues.append(status + "-assessment:ncert-exemplar-chapter-mocks")
    issues = sorted(set(issues))
    if issues and not draft:
        raise ValueError("Course is not ready; use --draft to inspect all issues:\n" + "\n".join(issues))
    return {
        "schema_version": 1, "document_type": "moodle-course-content-proposal",
        "status": "draft" if draft else "ready-for-review", "scope": "chapter-content",
        "course": {"id": identity, "idnumber": external_id("course", identity),
                   "fullname": f"{EXAM_NAMES[exam]} - Class {class_level} ({' + '.join(language.title() for language in languages)})",
                   "category_path": default_category_path(exam, class_level),
                   "exam": exam, "source_set": source_set, "class": class_level, "languages": languages,
                   "format": "topics", "visible": False},
        "subjects": subjects, "assessments": assessments, "issues": issues,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--exam", choices=sorted(SUBJECTS), required=True)
    parser.add_argument("--source-set", required=True, help="Explicit selection, e.g. ncert-old or syllabus")
    parser.add_argument("--class-level", type=int, choices=(11, 12), required=True)
    parser.add_argument("--languages", default="english", help="Separate course variant, e.g. english,bengali")
    parser.add_argument("--assessment-inventory", type=Path,
                        help="Previously reviewed assessment inventory; source files are revalidated")
    parser.add_argument("--draft", action="store_true", help="Retain incomplete chapters and report every readiness issue")
    parser.add_argument("--output", type=Path, required=True, help="New YAML file; never overwritten")
    args = parser.parse_args(argv)
    try:
        index_bytes = args.index.read_bytes()
        assessment_assets = None
        if args.assessment_inventory:
            spec = importlib.util.spec_from_file_location(
                "assessment_inventory_cli", (Path(__file__).resolve().parent.parent / "course-lifecycle-manager" / "manage-moodle-courses.py"))
            if spec is None or spec.loader is None:
                raise ValueError("Cannot load assessment inventory validation")
            manager = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(manager)
            try:
                inventory = manager.load_assessment_inventory(args.assessment_inventory)
            except manager.ApiError as exc:
                raise ValueError(str(exc)) from exc
            expected = f"{args.exam}:{args.source_set}:class{args.class_level}:" + "+".join(args.languages.split(","))
            if inventory["course_identity"] != expected:
                raise ValueError("Assessment inventory belongs to a different course")
            assessment_assets = inventory["assets"]
        result = generate_template(json.loads(index_bytes), args.exam, args.source_set, args.class_level,
                                   args.languages.split(","), args.draft, assessment_assets)
        result["input_index_sha256"] = hashlib.sha256(index_bytes).hexdigest()
        content = yaml.safe_dump(result, allow_unicode=True, sort_keys=False)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(content)
        print(f"Wrote {result['status']} proposal; {len(result['issues'])} readiness issues. No Moodle calls.")
        return 0
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Template generation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
