"""Read-only proposal inspection and conservative native Moodle comparison."""

import copy
import hashlib
import html
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import yaml


SPEC = importlib.util.spec_from_file_location(
    "course_template_generator", (Path(__file__).resolve().parent.parent / "course-template-generator" / "generate-course-template.py"))
if SPEC is None or SPEC.loader is None:
    raise ImportError("Cannot load course template validation helpers")
generator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generator)

CSS_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
CSS_IMPORT = re.compile(r"@import\s+(?:url\(\s*)?(['\"])(.*?)\1", re.IGNORECASE)
FORMULA_MARKER = re.compile(r"(?<!\\)\\(?:\(|\[|begin\{)|\$\$|<math(?:\s|>)", re.IGNORECASE)


class HtmlReferences(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.references = []
        self.formula_markers = 0
        self.diagram_markers = 0
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        for name in ("src", "href", "poster", "data"):
            value = attributes.get(name)
            if value:
                self.references.append(value)
        srcset = attributes.get("srcset")
        if srcset:
            self.references.extend(srcset_urls(srcset))
        for match in CSS_URL.finditer(attributes.get("style", "")):
            self.references.append(match.group(2).strip())
        if tag == "style":
            self.in_style = True
        if tag in ("svg", "canvas") or any(
                "diagram" in attributes.get(name, "").lower()
                for name in ("alt", "title", "data-diagram")):
            self.diagram_markers += 1

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        self.formula_markers += len(FORMULA_MARKER.findall(data))
        if self.in_style:
            self.references.extend(match.group(2).strip() for match in CSS_URL.finditer(data))
            self.references.extend(match.group(2).strip() for match in CSS_IMPORT.finditer(data))


def srcset_urls(value):
    urls, position = [], 0
    while position < len(value):
        while position < len(value) and value[position] in " ,\t\r\n":
            position += 1
        start = position
        is_data = value[position:position + 5].lower() == "data:"
        while position < len(value) and value[position] not in " \t\r\n":
            if value[position] == "," and not is_data:
                break
            position += 1
        candidate = value[start:position].rstrip(",")
        if candidate and not candidate.lower().startswith("data:"):
            urls.append(candidate)
        while position < len(value) and value[position] != ",":
            position += 1
        if position < len(value):
            position += 1
    return urls


def inspect_html_references(text, html_path, root):
    parser = HtmlReferences()
    parser.feed(text)
    parser.close()
    pending = [(html_path, reference) for reference in parser.references]
    inspected, seen = [], set()
    while pending:
        parent, reference = pending.pop()
        reference = reference.strip()
        if not reference or reference.startswith("#") or reference.startswith("//"):
            continue
        parsed = urlsplit(reference)
        if parsed.scheme or parsed.path.startswith("/"):
            continue
        relative = unquote(parsed.path)
        if not relative:
            continue
        candidate = parent.parent / relative
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            inspected.append({"reference": reference, "status": "unsafe"})
            continue
        key = resolved.as_posix()
        if key in seen:
            continue
        seen.add(key)
        if len(seen) > 512:
            inspected.append({"reference": reference, "status": "too-many-linked-assets"})
            break
        if not resolved.is_file():
            inspected.append({"reference": reference, "status": "missing"})
            continue
        max_bytes = 5 * 1024 * 1024 if resolved.suffix.lower() == ".css" else 20 * 1024 * 1024
        if resolved.stat().st_size > max_bytes:
            inspected.append({"path": resolved.relative_to(root).as_posix(), "status": "too-large"})
            continue
        digest = hashlib.sha256()
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        item = {"path": resolved.relative_to(root).as_posix(), "sha256": digest.hexdigest(),
                "status": "verified"}
        inspected.append(item)
        if resolved.suffix.lower() == ".css":
            try:
                css = resolved.read_text(encoding="utf-8")
            except UnicodeError:
                inspected.append({"path": item["path"], "status": "invalid-utf8"})
                continue
            pending.extend((resolved, match.group(2).strip()) for match in CSS_URL.finditer(css))
            pending.extend((resolved, match.group(2).strip()) for match in CSS_IMPORT.finditer(css))
    failures = [item for item in inspected if item["status"] != "verified"]
    if any(item["status"] == "unsafe" for item in failures):
        status = "unsafe-linked-asset"
    elif any(item["status"] == "missing" for item in failures):
        status = "missing-linked-asset"
    elif failures:
        status = "invalid-linked-asset"
    else:
        status = "verified"
    return {
        "linked_assets": inspected,
        "formula_reference_count": parser.formula_markers,
        "formula_rendering_status": "not-rendered" if parser.formula_markers else "no-markers-detected",
        "diagram_reference_count": parser.diagram_markers,
        "status": status,
    }


class ProposalLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Proposal YAML keys must be distinct strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_proposal(path):
    raw = path.read_bytes()
    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("Proposal exceeds 5 MiB")
    try:
        data = yaml.load(raw, Loader=ProposalLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid proposal YAML: {exc}") from exc
    if isinstance(data, dict) and data.get("document_type") == "bosonance-role-content-proposal":
        return load_role_proposal(path, data, raw)
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or data.get("document_type") != "moodle-course-content-proposal"
            or data.get("scope") != "chapter-content" or data.get("status") not in ("draft", "ready-for-review")
            or not isinstance(data.get("course"), dict) or not isinstance(data.get("subjects"), list)
            or not data["subjects"] or not isinstance(data.get("assessments"), list)):
        raise ValueError("Expected a version-1 chapter-content proposal")
    course = data["course"]
    exam, level, languages = course.get("exam"), course.get("class"), course.get("languages")
    if (not isinstance(exam, str) or exam not in generator.SUBJECTS or type(level) is not int or level not in (11, 12)
            or not isinstance(languages, list) or any(not isinstance(item, str) for item in languages)
            or tuple(languages) not in generator.LANGUAGES[exam]
            or not isinstance(course.get("source_set"), str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", course["source_set"])
            or not isinstance(course.get("fullname"), str) or not course["fullname"].strip()
            or not isinstance(course.get("category_path"), list)
            or course.get("visible") is not False or course.get("format") != "topics"):
        raise ValueError("Invalid course identity, languages or hidden/topics intent")
    identity = f"{exam}:{course['source_set']}:class{level}:" + "+".join(languages)
    if course.get("id") != identity or course.get("idnumber") != generator.external_id("course", identity):
        raise ValueError("Course semantic identity/idnumber mismatch")
    generator.validate_moodle_display_name(course["fullname"], "Course fullname")
    category_path = course["category_path"]
    if not 1 <= len(category_path) <= 8:
        raise ValueError("Course category_path must contain between one and eight ordered categories")
    category_identities = set()
    for node in category_path:
        if (not isinstance(node, dict) or set(node) != {"identity", "idnumber", "name"}
                or not isinstance(node["identity"], str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9:._-]{0,199}", node["identity"])
                or node["identity"] in category_identities
                or node["idnumber"] != generator.external_id("category", node["identity"])):
            raise ValueError("Invalid or duplicate stable course category identity")
        generator.validate_moodle_display_name(node["name"], "Course category name")
        category_identities.add(node["identity"])
    identifiers = {course["idnumber"]}
    subjects = set()
    for subject in data["subjects"]:
        if (not isinstance(subject, dict) or not isinstance(subject.get("id"), str)
                or subject["id"] not in generator.SUBJECTS[exam]
                or subject["id"] in subjects or subject.get("title") != subject["id"].capitalize()
                or not isinstance(subject.get("chapters"), list) or not subject["chapters"]):
            raise ValueError("Invalid or duplicate subject")
        generator.validate_moodle_display_name(subject["title"], "Subject name")
        subjects.add(subject["id"])
        prefix = f"{exam}:{course['source_set']}:class{level}:{subject['id']}:"
        for chapter in subject["chapters"]:
            if (not isinstance(chapter, dict) or not isinstance(chapter.get("id"), str)
                    or not chapter["id"].startswith(prefix) or not chapter["id"][len(prefix):]
                    or (chapter.get("title") is not None and not isinstance(chapter["title"], str))
                    or type(chapter.get("placeholder")) is not bool
                    or chapter.get("status") not in ("ready", "incomplete")
                    or not isinstance(chapter.get("tutorials"), dict)
                    or set(chapter["tutorials"]) - {"html", "pdf"}
                    or not isinstance(chapter.get("question_files"), list)
                    or type(chapter.get("question_count")) is not int or chapter["question_count"] < 0):
                raise ValueError("Invalid chapter metadata")
            if chapter["title"] is not None:
                generator.validate_moodle_display_name(chapter["title"], "Chapter name")
            for issues in (chapter.get("issues"), chapter.get("missing_question_files")):
                if not isinstance(issues, list) or any(not isinstance(item, str) for item in issues):
                    raise ValueError("Chapter issues and missing filenames must be string lists")
            module_identity = chapter["id"] + ":" + "+".join(languages)
            keys = [("chapter", chapter.get("idnumber"), module_identity),
                    ("quiz", chapter.get("quiz_idnumber"), module_identity)]
            generator.validate_asset(chapter.get("source"))
            paths = set()
            for role, asset in chapter["tutorials"].items():
                generator.validate_asset(asset)
                if Path(asset["path"]).suffix.lower() != "." + role:
                    raise ValueError("Tutorial file extension does not match its role")
                keys.append(("tutorial", asset.get("idnumber"), f"{module_identity}:{role}"))
            for asset in chapter["question_files"]:
                generator.validate_asset(asset)
                if (Path(asset["path"]).suffix.lower() != ".xml" or asset["path"] in paths
                        or type(asset.get("question_count")) is not int or asset["question_count"] < 1):
                    raise ValueError("Invalid or duplicate question-file inventory")
                paths.add(asset["path"])
            if sum(asset["question_count"] for asset in chapter["question_files"]) != chapter["question_count"]:
                raise ValueError("Inconsistent indexed question counts")
            if "exemplar_quiz" in chapter:
                if exam != "neet-ug":
                    raise ValueError("Exemplar quiz is only supported for NEET-UG")
                quiz = generator.exemplar_quiz(chapter["exemplar_quiz"], chapter["id"], languages)
                for source in chapter["exemplar_quiz"]["sources"]:
                    generator.validate_moodle_display_name(source["title"], "Exemplar chapter name")
                keys.append(("exemplar-quiz", chapter["exemplar_quiz"].get("idnumber"), module_identity))
            for kind, identifier, key in keys:
                if identifier != generator.external_id(kind, key) or identifier in identifiers:
                    raise ValueError("Invalid or duplicate stable module identity")
                identifiers.add(identifier)
    for issue_list in (data.get("issues"),):
        if not isinstance(issue_list, list) or any(not isinstance(issue, str) for issue in issue_list):
            raise ValueError("Proposal issues must be strings")
    assessment_kinds, assessment_ids, assessment_hashes = set(), set(), set()
    for assessment in data["assessments"]:
        if (not isinstance(assessment, dict) or set(assessment) != {"kind", "status", "files"}
                or assessment.get("kind") not in (
                    "full-length-mocks", "previous-year-mocks", "ncert-exemplar-chapter-mocks")):
            raise ValueError("Unsupported assessment or Class 11 mock entry")
        kind = assessment["kind"]
        if (kind in assessment_kinds or (level == 11 and kind != "ncert-exemplar-chapter-mocks")
                or (exam != "neet-ug" and kind == "ncert-exemplar-chapter-mocks")):
            raise ValueError("Unsupported, duplicate or Class 11 mock assessment entry")
        assessment_kinds.add(kind)
        if kind == "ncert-exemplar-chapter-mocks":
            if assessment["status"] not in ("ready", "incomplete", "unresolved") or assessment["files"] != []:
                raise ValueError("Invalid legacy Exemplar summary")
        elif assessment["status"] == "unresolved" and assessment["files"] == []:
            continue
        elif assessment["status"] == "ready":
            asset_kind = "full-mock" if kind == "full-length-mocks" else "previous-year"
            generator.validate_assessment_files(assessment["files"], asset_kind, identity)
            for item in assessment["files"]:
                if item["identity"] in assessment_ids or item["expected_sha256"] in assessment_hashes:
                    raise ValueError("Duplicate assessment identity or file hash")
                assessment_ids.add(item["identity"])
                assessment_hashes.add(item["expected_sha256"])
        else:
            raise ValueError("Invalid assessment status or files")
    return data, hashlib.sha256(raw).hexdigest()


def load_role_proposal(path, data, raw):
    if not isinstance(data.get("course"), dict):
        raise ValueError("Role proposal requires a course record")
    template_directory = next((p for p in path.resolve().parents if p.name == "course-templates"), None)
    if template_directory is None:
        raise ValueError("Role proposals require their complete course-templates catalog snapshot")
    root = template_directory.parent
    spec = importlib.util.spec_from_file_location(
        "role_proposal_generator", (Path(__file__).resolve().parent.parent / "course-catalog" / "prepare-catalog-proposals.py"))
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load role proposal preparation")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    candidates = [p for p in module.prepare(root) if p["course"]["id"] == data.get("course", {}).get("id")]
    if len(candidates) != 1 or candidates[0] != data:
        raise ValueError("Role proposal differs from its catalog/source snapshot; regenerate and review it")
    course = copy.deepcopy(data["course"])
    role = course["role"]
    for source in data["sources"]:
        source_path = root / source["path"]
        if not source_path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Role proposal source escapes its snapshot")
        legacy, digest = load_proposal(source_path)
        if digest != source["sha256"] or legacy["course"]["id"] != source["legacy_course_id"]:
            raise ValueError("Role proposal source provenance changed")
    course["class"] = course.get("curriculum_class")
    result = {
        "schema_version": 1, "document_type": data["document_type"], "scope": "role-content",
        "status": data["status"], "course": course,
        "subjects": copy.deepcopy(data["sections"]) if role == "subject" else [],
        "assessments": [], "issues": list(data["issues"]),
        "role_sections": copy.deepcopy(data["sections"]),
    }
    if role == "assessment":
        for section in data["sections"]:
            files = copy.deepcopy(section["papers"])
            for item in files:
                item["identity"] = generator.external_id(
                    "assessment", course["id"] + ":" + item["kind"] + ":" + item["categorypath"])
            result["assessments"].append({
                "kind": "full-length-mocks" if section["id"] == "full-length-mocks" else "previous-year-mocks",
                "status": "ready" if files else "unresolved", "files": files,
            })
    return result, hashlib.sha256(raw).hexdigest()


class StructureTemplateLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Structure-template YAML keys must be distinct strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_structure_template(path):
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError("Structure template exceeds 1 MiB")
    try:
        data = yaml.load(raw, Loader=StructureTemplateLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid structure-template YAML: {exc}") from exc
    if isinstance(data, dict) and "role" in data:
        if (type(data.get("schema_version")) is not int or data["schema_version"] != 1
                or data.get("role") not in {"subject", "hub", "assessment", "sample"}
                or data.get("general_section") is not True):
            raise ValueError("Invalid role structure template")
        if data["role"] == "subject" and (
                data.get("preserve_xml_question_types_and_grades") is not True
                or data.get("chapter_layout") != "section"
                or data.get("group_layout") != "subsection"
                or not isinstance(data.get("activities"), list)
                or not isinstance(data.get("chapter_groups"), list)):
            raise ValueError("Subject structure must define chapter sections and grouped activities")
        if data.get("role") == "subject":
            groups = data["chapter_groups"]
            expected_groups = [
                ("notes", "Chapter Notes/Tutorials", ["html-tutorial", "pdf-tutorial"], None),
                ("practice", "Chapter Practice/Mock Tests",
                 ["question-pattern-quizzes"], None),
                ("exemplar", "NCERT Exemplar Test", ["ncert-exemplar-mock"], "neet-ug"),
            ]
            legacy_groups = list(expected_groups)
            legacy_groups[1] = ("practice", "Chapter Practice/Mock Tests",
                                ["standard-mcq", "other-question-type-quizzes"], None)
            actual_groups = [
                (item.get("id"), item.get("title"), item.get("activities"), item.get("exam"))
                for item in groups if isinstance(item, dict)
            ]
            if len(groups) != len(expected_groups) or actual_groups not in (expected_groups, legacy_groups):
                raise ValueError("Subject chapter groups must match the supported Notes, Practice and Exemplar layout")
            if actual_groups == expected_groups:
                definitions = data["activities"]
                pattern = [item for item in definitions if isinstance(item, dict)
                           and item.get("id") == "question-pattern-quizzes"]
                if (len(pattern) != 1 or pattern[0].get("module") != "quiz"
                        or pattern[0].get("title_template") != "{catalog.display_name}"):
                    raise ValueError("Subject structure requires a catalog-named question-pattern quiz definition")
        return data, hashlib.sha256(raw).hexdigest()
    expected_exams = set(generator.SUBJECTS)
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1
            or data.get("document_type") != "moodle-course-structure-template"
            or not isinstance(data.get("course_variants"), dict)
            or not isinstance(data.get("exams"), dict) or set(data["exams"]) != expected_exams
            or not isinstance(data.get("moodle_course"), dict)
            or not isinstance(data.get("question_type_catalog"), dict)
            or not isinstance(data.get("assessment_sections"), dict)):
        raise ValueError("Expected a version-1 Moodle course structure template")
    variants = data["course_variants"]
    if (variants.get("one_course_per_language_combination") is not True
            or variants.get("classes") != [11, 12]
            or variants.get("preserve_chapter_order") is not True):
        raise ValueError("Structure template must preserve separate language courses and proposal chapter order")
    for exam, config in data["exams"].items():
        if (not isinstance(config, dict) or not isinstance(config.get("subjects"), list)
                or any(not isinstance(subject, str) for subject in config["subjects"])
                or len(config["subjects"]) != len(set(config["subjects"]))
                or set(config["subjects"]) != set(generator.SUBJECTS[exam])
                or type(config.get("ncert_exemplar")) is not bool
                or config["ncert_exemplar"] != (exam == "neet-ug")):
            raise ValueError(f"Invalid subject order or Exemplar policy for {exam}")
    course = data["moodle_course"]
    subject_sections = course.get("subject_sections")
    chapters = subject_sections.get("chapters") if isinstance(subject_sections, dict) else None
    activities = chapters.get("activities") if isinstance(chapters, dict) else None
    expected_activity_ids = [
        "html-tutorial", "pdf-tutorial", "standard-mcq",
        "other-question-type-quizzes", "ncert-exemplar-mock",
    ]
    legacy_activity_ids = expected_activity_ids[:2] + ["chapter-mock-tests-heading"] + expected_activity_ids[2:]
    activity_ids = [item.get("id") for item in activities if isinstance(item, dict)] if isinstance(activities, list) else []
    legacy_heading = activity_ids == legacy_activity_ids
    if (course.get("format") != "topics" or not isinstance(activities, list)
            or activity_ids not in (expected_activity_ids, legacy_activity_ids)
            or len(activities) != len(activity_ids)
            or (legacy_heading and (activities[2].get("module") != "label"
                                    or activities[2].get("activity_type") != "text-and-media-area"))
            or any(item.get("module") != "quiz" for item in activities[3 if legacy_heading else 2:])):
        raise ValueError("Structure template has an unsupported chapter activity sequence")
    assessment_sections = data["assessment_sections"]
    definitions = assessment_sections.get("sections")
    if (assessment_sections.get("when") != "course.class is 12"
            or assessment_sections.get("when_class_11") != "omit_both_sections"
            or not isinstance(definitions, list)
            or len(definitions) != 2 or any(not isinstance(item, dict) for item in definitions)
            or [item.get("id") for item in definitions] != ["full-length-mock-tests", "previous-year-papers"]):
        raise ValueError("Full-length and previous-year sections must be Class 12-only")
    return data, hashlib.sha256(raw).hexdigest()


def load_question_type_catalog(path):
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError("Question-type catalog exceeds 1 MiB")
    try:
        data = yaml.load(raw, Loader=StructureTemplateLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid question-type catalog YAML: {exc}") from exc
    records = data.get("question-types", data.get("mcq_types")) if isinstance(data, dict) else None
    if not isinstance(records, list) or not records:
        raise ValueError("Question-type catalog must contain a nonempty question-types list")
    catalog, names, suffixes = [], set(), set()
    for record in records:
        display_name = record.get("display-name", record.get("display_name")) if isinstance(record, dict) else None
        if (not isinstance(record, dict) or not isinstance(record.get("name"), str)
                or not re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", record["name"])
                or record["name"] in names or not isinstance(display_name, str)
                or not display_name.strip()):
            raise ValueError("Invalid or duplicate question type in catalog")
        suffix = record["name"].replace("-", "_")
        if suffix in suffixes:
            raise ValueError("Question-type names must have distinct filename suffixes")
        suffixes.add(suffix)
        catalog.append({"name": record["name"], "display_name": display_name})
        names.add(record["name"])
    return catalog, hashlib.sha256(raw).hexdigest()


def with_legacy_source_types(catalog):
    result = list(catalog)
    suffixes = {item["name"].replace("-", "_") for item in result}
    for name, title in (("standard_mcq", "Standard MCQ"), ("match_list", "Match List"),
                        ("numerical", "Numerical")):
        if name.replace("-", "_") not in suffixes:
            result.append({"name": name, "display_name": title})
    if "statement_based_multi" not in suffixes:
        position = next((index for index, item in enumerate(result)
                         if item["name"] in ("statement-based-5", "statement-based-6")), len(result))
        result.insert(position, {"name": "statement-based-multi", "display_name": "Multi-Statement MCQ"})
    return result


def build_course_structure(proposal, structure, catalog, structure_hash, catalog_hash):
    course = proposal["course"]
    exam, class_level, languages = course["exam"], course["class"], course["languages"]
    role = course.get("role")
    if role:
        if structure.get("role") != role:
            raise ValueError("Role proposal and structure do not match")
        if role != "subject":
            sections, assessments = [], []
            if role == "assessment":
                for section, assessment in zip(proposal["role_sections"], proposal["assessments"]):
                    assessments.append({
                        "id": "full-length-mock-tests" if section["id"] == "full-length-mocks" else section["id"],
                        "type": "section", "title": section["title"], "source": "reviewed-paper-inventory",
                        "activities": [{"module": "quiz", "title": item["name"], "idnumber": item["identity"],
                                        "source": item["path"], "question_count": item["question_count"]}
                                       for item in assessment["files"]],
                        "status": "requires-reviewed-imports" if assessment["files"] else "requires-approved-assessment-inventory",
                    })
            else:
                sections = copy.deepcopy(proposal["role_sections"])
            return {
                "schema_version": 1, "document_type": "moodle-course-structure-plan", "readonly": True,
                "course_identity": course["id"], "exam": exam, "class": None, "languages": languages,
                "role": role, "structure_template_sha256": structure_hash,
                "question_type_catalog_sha256": catalog_hash,
                "section_order": [s["id"] for s in sections + assessments],
                "sections": sections, "assessment_sections": assessments,
                "issues": list(proposal["issues"]),
            }
        subject_order = [course["subject"]]
        activity_definitions = structure["activities"]
        chapter_groups = structure["chapter_groups"]
        include_exemplar = exam == "neet-ug"
        catalog = with_legacy_source_types(catalog)
    else:
        if exam not in structure["exams"] or class_level not in structure["course_variants"]["classes"]:
            raise ValueError("Course proposal is outside the structure template scope")
        subject_order = structure["exams"][exam]["subjects"]
        activity_definitions = structure["moodle_course"]["subject_sections"]["chapters"]["activities"]
        include_exemplar = structure["exams"][exam]["ncert_exemplar"]
        catalog = with_legacy_source_types(catalog)
    proposal_subjects = {subject["id"]: subject for subject in proposal["subjects"]}
    if set(proposal_subjects) != set(subject_order):
        raise ValueError("Proposal subjects do not match the structure template exam")
    catalog_by_name = {item["name"]: item for item in catalog}
    activities = {item["id"]: item for item in activity_definitions}
    sections = []
    issues = []
    if role == "subject":
        catalog_by_name = {item["name"]: item for item in catalog}
        for subject_id in subject_order:
            subject = proposal_subjects[subject_id]
            for chapter in subject["chapters"]:
                module_identity = chapter["id"] + ":" + "+".join(languages)
                group_activities = {group["id"]: [] for group in chapter_groups
                                    if group.get("exam") in (None, exam)}
                for asset_role in ("html", "pdf"):
                    artifact = chapter["tutorials"].get(asset_role)
                    if artifact:
                        definition = activities[f"{asset_role}-tutorial"]
                        group_activities["notes"].append({
                            "id": definition["id"], "module": definition["module"],
                            "title": definition["title"], "idnumber": artifact["idnumber"],
                            "source": artifact["path"],
                        })

                type_files = {}
                for question_file in chapter["question_files"]:
                    stem = Path(question_file["path"]).stem
                    matches = [name for name in catalog_by_name if stem.endswith("_" + name.replace("-", "_"))]
                    if not matches:
                        raise ValueError(f"Question file has no catalog type: {question_file['path']}")
                    question_type = max(matches, key=len)
                    if question_type in type_files:
                        raise ValueError(f"Duplicate question-type file for {chapter['id']}: {question_type}")
                    type_files[question_type] = question_file
                ordered_types = (
                    [catalog_by_name["standard_mcq"]] if "standard_mcq" in catalog_by_name else []
                ) + [item for item in catalog if item["name"] != "standard_mcq"]
                for question_type in ordered_types:
                    asset = type_files.get(question_type["name"])
                    if not asset:
                        continue
                    if "question-pattern-quizzes" in activities:
                        definition = activities["question-pattern-quizzes"]
                    else:
                        definition = activities[
                            "standard-mcq" if question_type["name"] == "standard_mcq"
                            else "other-question-type-quizzes"
                        ]
                    group_activities["practice"].append({
                        "id": definition["id"], "module": definition["module"],
                        "title": definition["title"] if "title" in definition else
                            definition["title_template"].replace(
                                "{catalog.display_name}", question_type["display_name"]),
                        "idnumber": generator.external_id(
                            "quiz-pattern", module_identity + ":" + question_type["name"]),
                        "question_type": question_type["name"], "source": asset["path"],
                        "question_count": asset["question_count"],
                    })
                if type_files.keys() - {item["name"] for item in catalog}:
                    raise ValueError(f"Question types could not be ordered for {chapter['id']}")

                exemplar = chapter.get("exemplar_quiz")
                if exemplar:
                    if not include_exemplar:
                        raise ValueError("NCERT Exemplar content is only supported for NEET-UG")
                    definition = activities["ncert-exemplar-mock"]
                    group_activities["exemplar"].append({
                        "id": definition["id"], "module": definition["module"],
                        "title": definition["title"], "idnumber": exemplar["idnumber"],
                        "question_count": exemplar["question_count"],
                    })
                elif include_exemplar:
                    issues.append(f"{chapter['id']}:ncert-exemplar-not-in-proposal")

                groups = []
                for group in chapter_groups:
                    if group.get("exam") not in (None, exam):
                        continue
                    groups.append({
                        "id": group["id"], "type": "subsection", "title": group["title"],
                        "idnumber": generator.external_id("group", module_identity + ":" + group["id"]),
                        "activities": group_activities[group["id"]],
                    })
                sections.append({
                    "id": chapter["id"], "type": "section", "title": chapter["title"],
                    "idnumber": chapter["idnumber"], "groups": groups,
                })
        return {
            "schema_version": 1, "document_type": "moodle-course-structure-plan", "readonly": True,
            "course_identity": course["id"], "exam": exam, "class": class_level, "languages": languages,
            "role": role, "layout": "chapter-groups", "structure_template_sha256": structure_hash,
            "question_type_catalog_sha256": catalog_hash,
            "section_order": [section["id"] for section in sections],
            "sections": sections, "assessment_sections": [], "issues": sorted(issues),
        }

    for subject_id in subject_order:
        subject = proposal_subjects[subject_id]
        chapters = []
        for chapter in subject["chapters"]:
            module_identity = chapter["id"] + ":" + "+".join(languages)
            items = []
            for role in ("html", "pdf"):
                artifact = chapter["tutorials"].get(role)
                if artifact:
                    definition = activities[f"{role}-tutorial"]
                    items.append({"id": definition["id"], "module": definition["module"],
                                  "title": definition["title"], "idnumber": artifact["idnumber"],
                                  "source": artifact["path"]})
            type_files = {}
            for question_file in chapter["question_files"]:
                stem = Path(question_file["path"]).stem
                matches = [name for name in catalog_by_name if stem.endswith("_" + name.replace("-", "_"))]
                if not matches:
                    raise ValueError(f"Question file has no catalog type: {question_file['path']}")
                suffix = max(matches, key=len)
                if suffix in type_files:
                    raise ValueError(f"Duplicate question-type file for {chapter['id']}: {suffix}")
                type_files[suffix] = question_file
            if type_files:
                heading = activities.get("chapter-mock-tests-heading")
                if heading:
                    label_identity = generator.external_id("label", module_identity + ":chapter-mock-tests")
                    items.append({"id": heading["id"], "module": heading["module"],
                                  "activity_type": heading["activity_type"], "title": heading["title"],
                                  "idnumber": label_identity})
                other = activities["other-question-type-quizzes"]
                standard = type_files.pop("standard_mcq", None)
                if standard:
                    definition = activities["standard-mcq"]
                    items.append({"id": definition["id"], "module": definition["module"],
                                  "title": definition["title"],
                                  "idnumber": generator.external_id(
                                      "quiz-pattern", module_identity + ":standard_mcq"),
                                  "question_type": "standard_mcq", "source": standard["path"],
                                  "question_count": standard["question_count"]})
                for question_type in catalog:
                    asset = type_files.pop(question_type["name"], None)
                    if not asset or question_type["name"] == "standard_mcq":
                        continue
                    items.append({"id": other["id"], "module": other["module"],
                                  "title": other["title_template"].replace(
                                      "{catalog.display_name}", question_type["display_name"]),
                                  "idnumber": generator.external_id(
                                      "quiz-pattern", module_identity + ":" + question_type["name"]),
                                  "question_type": question_type["name"], "source": asset["path"],
                                  "question_count": asset["question_count"]})
                if type_files:
                    raise ValueError(f"Question types could not be ordered for {chapter['id']}")
            exemplar = chapter.get("exemplar_quiz")
            if exemplar:
                if not include_exemplar:
                    raise ValueError("NCERT Exemplar content is only supported for NEET-UG")
                definition = activities["ncert-exemplar-mock"]
                items.append({"id": definition["id"], "module": definition["module"],
                              "title": definition["title"], "idnumber": exemplar["idnumber"],
                              "question_count": exemplar["question_count"]})
            elif include_exemplar:
                issues.append(f"{chapter['id']}:ncert-exemplar-not-in-proposal")
            chapters.append({"id": chapter["id"], "type": "subsection", "title": chapter["title"],
                             "idnumber": chapter["idnumber"], "activities": items})
        sections.append({"id": subject_id, "type": "section", "title": subject["title"],
                         "chapters": chapters})
    assessments = []
    if class_level == 12 and course.get("role") is None:
        for definition in structure["assessment_sections"]["sections"]:
            kind = ("full-length-mocks" if definition["id"] == "full-length-mock-tests"
                    else "previous-year-mocks")
            source = next((item for item in proposal.get("assessments", []) if item["kind"] == kind), None)
            files = source["files"] if source and source["status"] == "ready" else []
            assessments.append({"id": definition["id"], "type": definition["type"],
                                "title": definition["title"], "source": definition["source"],
                                "activities": [{"module": "quiz", "title": item["name"],
                                                "idnumber": item["identity"], "source": item["path"],
                                                "question_count": item["question_count"]} for item in files],
                                "status": "requires-reviewed-imports" if files else "requires-approved-assessment-inventory"})
            if not files:
                issues.append("unresolved-assessment-inventory:" + definition["id"])
    ordered_sections = [item["id"] for item in sections]
    ordered_sections.extend(item["id"] for item in assessments)
    return {
        "schema_version": 1, "document_type": "moodle-course-structure-plan", "readonly": True,
        "course_identity": course["id"], "exam": exam, "class": class_level, "languages": languages,
        "structure_template_sha256": structure_hash, "question_type_catalog_sha256": catalog_hash,
        "section_order": ordered_sections, "sections": sections,
        "assessment_sections": assessments, "issues": sorted(issues),
    }


def check_asset(record, root, role):
    generator.validate_asset(record)
    path = root / record["path"]
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Asset escapes its configured repository: {record['path']}")
    result = {"path": record["path"], "expected_sha256": record["sha256"], "role": role}
    if not path.is_file():
        return {**result, "status": "missing"}
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    actual = hasher.hexdigest()
    result["actual_sha256"] = actual
    if actual != record["sha256"]:
        return {**result, "status": "checksum-mismatch"}
    if role in ("html", "pdf", "questions"):
        if path.stat().st_size > 20 * 1024 * 1024:
            return {**result, "status": "too-large"}
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if actual != record["sha256"]:
            return {**result, "actual_sha256": actual, "status": "checksum-mismatch"}
        if role == "pdf":
            if not raw.startswith(b"%PDF-"):
                return {**result, "status": "invalid-pdf"}
        elif role == "html":
            try:
                text = raw.decode("utf-8")
            except UnicodeError:
                return {**result, "status": "invalid-utf8"}
            if "<html" not in text.lower():
                return {**result, "status": "invalid-html"}
            references = inspect_html_references(text, path, root)
            result.update({key: value for key, value in references.items() if key != "status"})
            if references["status"] != "verified":
                return {**result, "status": references["status"]}
        else:
            if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                return {**result, "status": "unsupported-xml-entities"}
            try:
                xml = ElementTree.fromstring(raw)
            except ElementTree.ParseError:
                return {**result, "status": "invalid-xml"}
            if (xml.tag != "quiz" or any(q.tag != "question" or not q.get("type") for q in xml)
                    or sum(q.get("type") != "category" for q in xml) != record["question_count"]):
                return {**result, "status": "invalid-question-inventory"}
            result["question_count"] = record["question_count"]
    return {**result, "status": "verified"}


def validate_bank_inventory(data, site_url):
    spec = importlib.util.spec_from_file_location(
        "template_qbank_inventory", (Path(__file__).resolve().parent.parent / "question-bank" / "manage-moodle-qbank.py"))
    if spec is None or spec.loader is None:
        raise ValueError("Cannot load shared-bank inventory validation")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.validate_bank_inventory(data, site_url)
    except module.CliError as exc:
        raise ValueError(str(exc)) from exc


def bank_lookup(inventory):
    categories = {c["categoryid"]: c for c in inventory["categories"]}
    paths = {}
    for category in categories.values():
        node, segments = category, []
        while node["parentid"]:
            name = node["name"]
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError("Bank category cannot be represented safely as an XML path")
            segments.insert(0, name)
            node = categories[node["parentid"]]
        path = "$module$/top" + ("/" + "/".join(segments) if segments else "")
        paths.setdefault(path, []).append(category["categoryid"])
    questions = {}
    for question in inventory["questions"]:
        questions.setdefault((question["categoryid"], question["name"]), []).append(question)
    return paths, questions


def plan_bank_file(record, root, lookup):
    raw = (root / record["path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["sha256"]:
        return {"status": "blocked", "reason": "Question XML changed during inspection", "questions": []}
    document = ElementTree.fromstring(raw)
    paths, questions = lookup
    result, category_path, identities = [], None, set()
    for question in document:
        if question.get("type") == "category":
            category_path = question.findtext("category/text")
            continue
        name, xml_qtype = question.findtext("name/text"), question.get("type")
        qtype = "match" if xml_qtype == "matching" else xml_qtype
        item = {"index": len(result) + 1, "name": name, "qtype": qtype, "xml_qtype": xml_qtype,
                "category_path": category_path}
        identity = (category_path, name)
        if (not name or not category_path or not category_path.startswith("$module$/top/")
                or any(part in ("", ".", "..") or "\\" in part for part in category_path.split("/")[2:])
                or identity in identities):
            item.update(status="blocked", reason="Missing/unsafe category/name or duplicate XML question identity")
        else:
            categories = paths.get(category_path, [])
            matches = [q for category in categories for q in questions.get((category, name), [])]
            if len(categories) > 1 or len(matches) > 1:
                item.update(status="blocked", reason="Ambiguous bank category or question name")
            elif matches:
                match = matches[0]
                if match["status"] != "ready" or match["qtype"] != qtype:
                    item.update(status="blocked", reason="Existing question is not ready or has a different type")
                else:
                    item.update(status="review-existing", candidate={
                        key: match[key] for key in ("questionid", "entryid", "version", "categoryid")})
            else:
                item["status"] = "needs-import"
        identities.add(identity)
        result.append(item)
    statuses = {q["status"] for q in result}
    status = ("blocked" if "blocked" in statuses or not result else
              "review-existing" if statuses == {"review-existing"} else
              "needs-import" if statuses == {"needs-import"} else "review-partial-import")
    return {"status": status, "questions": result,
            "limitations": ["Name/type matches are candidates only; verify import audit, content/grades and use permission.",
                            "No new bank entries, quiz slots or question versions are created."]}


def inspect_template(path, source_root, artifact_root, exemplar_source_root=None, exemplar_artifact_root=None,
                     bank_inventory=None, previous_root=None, mock_root=None):
    proposal, template_hash = load_proposal(path)
    source_root, artifact_root = source_root.resolve(strict=True), artifact_root.resolve(strict=True)
    if (not source_root.is_dir() or not artifact_root.is_dir() or source_root == artifact_root
            or source_root.is_relative_to(artifact_root) or artifact_root.is_relative_to(source_root)):
        raise ValueError("Source and artifact roots must be separate non-nested directories")
    issues = list(proposal["issues"])
    assessments = [item for section in proposal["assessments"] if section["kind"] != "ncert-exemplar-chapter-mocks"
                   for item in section["files"]]
    assessment_checks = []
    if bool(previous_root) != bool(mock_root):
        raise ValueError("Both assessment roots are required together")
    if assessments and previous_root is not None:
        spec = importlib.util.spec_from_file_location(
            "assessment_inspection_cli", Path(__file__).with_name("manage-moodle-courses.py"))
        if spec is None or spec.loader is None:
            raise ValueError("Cannot load assessment validation")
        manager = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(manager)
        try:
            inventory = manager.assessment_inventory_from_assets(previous_root, mock_root, assessments, proposal["course"]["id"])
        except (manager.ApiError, OSError) as exc:
            raise ValueError(f"Assessment verification failed: {exc}") from exc
        assessment_checks = [{**item, "status": "verified"} for item in inventory["assets"]]
    elif assessments:
        assessment_checks = [{**item, "status": "unchecked"} for item in assessments]
        issues.append("assessment-files:unchecked:explicit-roots-required")
    lookup = None
    if bank_inventory is not None:
        validate_bank_inventory(bank_inventory, bank_inventory.get("site_url")
                                if isinstance(bank_inventory, dict) else None)
        lookup = bank_lookup(bank_inventory)
    has_exemplars = any(chapter.get("exemplar_quiz", {}).get("sources") for subject in proposal["subjects"]
                       for chapter in subject["chapters"])
    if has_exemplars:
        if exemplar_source_root is None or exemplar_artifact_root is None:
            raise ValueError("Exemplar quizzes require --exemplar-source-root and --exemplar-artifact-root")
        exemplar_source_root = exemplar_source_root.resolve(strict=True)
        exemplar_artifact_root = exemplar_artifact_root.resolve(strict=True)
        roots = (source_root, artifact_root, exemplar_source_root, exemplar_artifact_root)
        if any(not r.is_dir() for r in roots) or any(a.is_relative_to(b) or b.is_relative_to(a)
                                                   for i, a in enumerate(roots) for b in roots[i + 1:]):
            raise ValueError("Chapter and Exemplar roots must be separate non-nested directories")
    chapters = []
    for subject in proposal["subjects"]:
        for chapter in subject["chapters"]:
            source = check_asset(chapter["source"], source_root, "source")
            assets = [check_asset(asset, artifact_root, role) for role, asset in chapter["tutorials"].items()]
            questions = [check_asset(asset, artifact_root, "questions") for asset in chapter["question_files"]]
            checks = [source, *assets, *questions]
            issues.extend(f"{chapter['id']}:{item['role']}:{item['path']}:{item['status']}"
                          for item in checks if item["status"] != "verified")
            if chapter["placeholder"]:
                issues.append(f"{chapter['id']}:placeholder-syllabus")
            chapters.append({"id": chapter["id"], "subject": subject["id"], "title": chapter["title"],
                             "placeholder": chapter["placeholder"], "source": source,
                             "tutorials": assets, "question_files": questions,
                             "available_question_count": sum(item.get("question_count", 0) for item in questions
                                                             if item["status"] == "verified"),
                             "missing_question_files": chapter["missing_question_files"]})
            if "exemplar_quiz" in chapter:
                quiz = chapter["exemplar_quiz"]
                source_checks = [{"id": item["id"], **check_asset(item["source"], exemplar_source_root, "exemplar-source")}
                                 for item in quiz["sources"]]
                by_id = {item["id"]: item for item in source_checks}
                question_checks = []
                for record in quiz["question_files"]:
                    check = check_asset(record, exemplar_artifact_root, "questions")
                    checkpoint = check_asset(record["checkpoint"], exemplar_artifact_root, "checkpoint")
                    if (check["status"] == "verified" and (record["status"] != "ready"
                            or quiz["mapping_status"] != "matched"
                            or source["status"] != "verified"
                            or by_id[record["source_id"]]["status"] != "verified"
                            or checkpoint["status"] != "verified")):
                        check["status"] = "dependency-unverified"
                    check.update(source_id=record["source_id"], checkpoint=checkpoint)
                    question_checks.append(check)
                issues.extend(f"{chapter['id']}:exemplar:{item['path']}:{item['status']}"
                              for item in [*source_checks, *question_checks] if item["status"] != "verified")
                chapters[-1]["exemplar_quiz"] = {
                    "mapping_status": quiz["mapping_status"], "sources": source_checks, "question_files": question_checks,
                    "available_question_count": sum(item.get("question_count", 0) for item in question_checks
                                                    if item["status"] == "verified")}
            if lookup is not None:
                groups = [(questions, artifact_root)]
                if "exemplar_quiz" in chapters[-1]:
                    groups.append((chapters[-1]["exemplar_quiz"]["question_files"], exemplar_artifact_root))
                for records, root in groups:
                    for record in records:
                        if record["status"] == "verified" and source["status"] == "verified":
                            record["shared_bank_plan"] = plan_bank_file(
                                {"path": record["path"], "sha256": record["expected_sha256"]}, root, lookup)
                        else:
                            record["shared_bank_plan"] = {"status": "blocked", "reason": "Unverified source or XML dependency",
                                                          "questions": []}
                        if record["shared_bank_plan"]["status"] != "review-existing":
                            issues.append(f"{chapter['id']}:shared-bank:{record['path']}:"
                                          f"{record['shared_bank_plan']['status']}")
    report = {
        "schema_version": 1, "document_type": "moodle-template-inspection", "readonly": True,
        "template_sha256": template_hash, "course": proposal["course"], "chapters": chapters,
        "assessments": assessment_checks,
        "issues": sorted(set(issues)),
        "limitations": ["Integrity checks do not certify syllabus or question semantics.",
                        "Historical provenance warnings are retained; available bytes can still be planned.",
                        "Local HTML/CSS references are integrity-checked; external/root-relative URLs and formula rendering are not deployment-validated."],
    }
    if bank_inventory is not None:
        report["shared_bank"] = {
            "site_url": bank_inventory["site_url"], "bank": bank_inventory["bank"],
            "inventory_sha256": hashlib.sha256(json.dumps(
                bank_inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()}
        report["limitations"].append("Shared-bank snapshots are non-atomic; candidates need audit/content/permission review.")
    return proposal, report


def normalize_target(snapshot, course_id):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("course"), dict):
        raise ValueError("Invalid native course snapshot")
    course, contents = snapshot["course"], snapshot.get("contents")
    if (type(course.get("id")) is not int or course["id"] != course_id or course_id <= 1
            or type(course.get("visible")) is not int or course["visible"] != 0 or course.get("format") != "topics"
            or not isinstance(course.get("idnumber"), str)
            or not isinstance(course.get("fullname"), str) or not isinstance(course.get("shortname"), str)
            or not isinstance(contents, list)):
        raise ValueError("Planning requires an explicitly selected hidden topics course, not site-home")
    sections = []
    section_ids, module_ids = set(), set()
    for section in contents:
        if (not isinstance(section, dict) or type(section.get("id")) is not int or section["id"] < 1
                or section["id"] in section_ids or type(section.get("section")) is not int
                or not isinstance(section.get("name"), str) or not isinstance(section.get("modules"), list)):
            raise ValueError("Invalid or duplicate native section")
        section_ids.add(section["id"])
        modules = []
        for module in section["modules"]:
            if (not isinstance(module, dict) or type(module.get("id")) is not int or module["id"] < 1
                    or module["id"] in module_ids or not isinstance(module.get("modname"), str)
                    or not isinstance(module.get("name"), str)):
                raise ValueError("Invalid or duplicate native module")
            module_ids.add(module["id"])
            entry = {key: module.get(key) for key in ("id", "modname", "name", "instance")}
            if module["modname"] == "subsection":
                try:
                    custom = json.loads(module.get("customdata", ""))
                    if not isinstance(custom, dict) or isinstance(custom.get("sectionid"), bool):
                        raise ValueError("Invalid subsection link")
                    entry["sectionid"] = int(custom["sectionid"])
                except (ValueError, TypeError, KeyError) as exc:
                    raise ValueError("Invalid native subsection link") from exc
            modules.append(entry)
        sections.append({"id": section["id"], "number": section["section"], "name": section["name"],
                         "component": section.get("component"), "itemid": section.get("itemid"),
                         "modules": modules})
    for section in sections:
        for module in section["modules"]:
            if module["modname"] == "subsection":
                linked = next((item for item in sections if item["id"] == module["sectionid"]), None)
                if linked is None:
                    raise ValueError("Native subsection points to a missing section")
                if (type(module["instance"]) is not int or module["instance"] <= 0
                        or linked["component"] != "mod_subsection" or linked["itemid"] != module["instance"]):
                    raise ValueError("Native subsection points to an inconsistent delegated section")
    return {"course": {key: course[key] for key in ("id", "idnumber", "fullname", "shortname", "visible", "format")},
            "sections": sorted(sections, key=lambda item: item["id"])}


def build_plan(proposal, inspection, snapshot, course_id):
    target = normalize_target(snapshot, course_id)
    target_course = target["course"]
    target_course_name = html.unescape(target_course["fullname"])
    if proposal["course"].get("role") is not None and any(
            (target_course_name if key == "fullname" else target_course[key]) != proposal["course"][key]
            for key in ("idnumber", "fullname", "shortname")):
        raise ValueError("Role content requires the exact catalog course, not a namesake or legacy target")
    operations = []
    issues = list(inspection["issues"])
    if target["course"]["idnumber"] != proposal["course"]["idnumber"]:
        issues.append("target-course-identity-differs:explicit-sandbox-selection-not-adoption")
    lookup = {chapter["id"]: chapter for chapter in inspection["chapters"]}

    def operation(key, kind, name, parent, candidates, eligible=True, reason=None):
        action = "propose-create" if eligible else "skip"
        if candidates and eligible:
            action = "review-existing"
            reason = "Native contents cannot prove managed identity; no name-based adoption"
        item = {"key": key, "kind": kind, "name": name, "parent": parent, "action": action,
                "candidate_ids": sorted(candidates)}
        if reason:
            item["reason"] = reason
        operations.append(item)
        return item

    for subject in proposal["subjects"]:
        candidates = [s for s in target["sections"] if not s["component"] and s["number"] != 0
                      and s["name"] == subject["title"]]
        subject_key = proposal["course"]["id"] + ":" + subject["id"]
        operation(subject_key, "subject-section", subject["title"], None, [s["id"] for s in candidates])
        for chapter in subject["chapters"]:
            checked = lookup[chapter["id"]]
            eligible = bool(chapter["title"] and chapter["title"].strip()) and not chapter["placeholder"]
            reason = "Placeholder syllabus or missing title" if not eligible else None
            matching = [(s, m) for s in candidates for m in s["modules"]
                        if m["modname"] == "subsection" and m["name"] == chapter["title"]]
            operation(chapter["idnumber"], "chapter-subsection", chapter["title"], subject_key,
                      [m["id"] for s, m in matching], eligible, reason)
            chapter_sections = [s for s in target["sections"]
                                if s["id"] in {m["sectionid"] for _, m in matching}]
            assets = {item["path"]: item for item in checked["tutorials"]}
            for role, asset in chapter["tutorials"].items():
                check = assets[asset["path"]]
                name = f"{chapter['title']} ({role.upper()})"
                matches = [m["id"] for s in chapter_sections for m in s["modules"]
                           if m["modname"] == "resource" and m["name"] == name]
                item = operation(asset["idnumber"], "tutorial-resource", name, chapter["idnumber"], matches,
                                 eligible and check["status"] == "verified", reason or
                                 (check["status"] if check["status"] != "verified" else None))
                item["asset"] = check
            available = [item for item in checked["question_files"] if item["status"] == "verified"]
            quiz_matches = [m["id"] for s in chapter_sections for m in s["modules"]
                            if m["modname"] == "quiz" and m["name"] != "NCERT Exemplar Mock"]
            item = operation(chapter["quiz_idnumber"], "quiz-shell", f"{chapter['title']} - Chapter Quiz",
                             chapter["idnumber"], quiz_matches, eligible and bool(available),
                             reason or ("No verified question files" if not available else None))
            item["question_files"] = checked["question_files"]
            item["available_question_count"] = checked["available_question_count"]
            item["population"] = "not-planned:requires-qbank-import-audits-and-server-validation"
            if "exemplar_quiz" in chapter:
                quiz = checked["exemplar_quiz"]
                available = [item for item in quiz["question_files"] if item["status"] == "verified"]
                name = "NCERT Exemplar Mock"
                matches = [m["id"] for s in chapter_sections for m in s["modules"]
                           if m["modname"] == "quiz" and m["name"] == name]
                item = operation(chapter["exemplar_quiz"]["idnumber"], "exemplar-quiz-shell", name,
                                 chapter["idnumber"], matches,
                                 eligible and quiz["mapping_status"] == "matched" and bool(available),
                                 reason or ("No verified mapped Exemplar questions" if not available else None))
                item["question_files"] = quiz["question_files"]
                item["available_question_count"] = quiz["available_question_count"]
                item["population"] = "not-planned:requires-qbank-import-audits-and-server-validation"
    report = {
        "schema_version": 1, "document_type": "moodle-template-dry-run", "readonly": True, "apply_supported": False,
        "template_sha256": inspection["template_sha256"], "target": target, "operations": operations,
        "chapter_inventory": inspection["chapters"],
        "issues": sorted(set(issues)),
        "limitations": inspection["limitations"] + [
            "All target content is preserved; no deletes, renames, updates or adoption.",
            "Subject/module identities are not exposed by native contents; candidates require managed-state inspection.",
            "Child creates are conditional on resolved parent identities, not executable actions.",
            "No enrolment/attempt or remote file/quiz integrity verification; no apply or no-op guarantee."],
    }
    if "desired_structure" in inspection:
        report["desired_structure"] = inspection["desired_structure"]
    report["summary"] = {action: sum(item["action"] == action for item in operations)
                         for action in ("propose-create", "review-existing", "skip")}
    if "shared_bank" in inspection:
        report["shared_bank"] = inspection["shared_bank"]
        for item in operations:
            if item["kind"] in ("quiz-shell", "exemplar-quiz-shell"):
                item["question_bank"] = inspection["shared_bank"]["bank"]
                item["population"] = "not-planned:shared-bank-review-import-audits-and-server-validation-required"
        statuses = [file["shared_bank_plan"]["status"] for item in operations
                    if item["kind"] in ("quiz-shell", "exemplar-quiz-shell") for file in item["question_files"]]
        report["shared_bank_summary"] = {status: statuses.count(status) for status in
                                        ("review-existing", "needs-import", "review-partial-import", "blocked")}
    report["planhash"] = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8")).hexdigest()
    return report


def build_subject_group_content_plan(proposal, inspection, snapshot, title_reference=None,
                                     title_reference_sha256=None, question_types=None):
    course = snapshot["course"]
    if course["id"] <= 1 or course["visible"] != 0 or course["format"] != "topics":
        raise ValueError("Managed content planning requires an explicit hidden topics course")
    if proposal["course"]["id"] != snapshot["course_identity"]:
        raise ValueError("Inspection mapping is bound to another semantic course")
    if question_types is not None:
        question_types = with_legacy_source_types(question_types)
    sections = {item["id"]: item for item in snapshot["sections"]}
    modules = [{**module, "idnumber": module.get("managedidentity", module["idnumber"])}
               for module in snapshot["modules"]]
    chaptersections = {}
    for item in snapshot.get("chaptersections", []):
        if item["identity"] in chaptersections:
            raise ValueError("Duplicate managed chapter-section identity")
        chaptersections[item["identity"]] = item["sectionid"]
    files_by_cmid = {}
    for item in snapshot["files"]:
        files_by_cmid.setdefault(item["cmid"], []).append(item)

    def norm(text):
        return " ".join(text.split()).casefold()

    def delegated_section(module):
        return next((section for section in snapshot["sections"]
                     if section["component"] == "mod_subsection"
                     and section["itemid"] == module["instanceid"]), None)

    def group_title(groupid):
        return {
            "notes": "Chapter Notes/Tutorials",
            "practice": "Chapter Practice/Mock Tests",
            "exemplar": "NCERT Exemplar Test",
        }[groupid]

    def group_identity(chapter_id, language, groupid):
        return generator.external_id("group", chapter_id + ":" + language + ":" + groupid)

    operations = []
    chapters_by_subject = []
    catalog_by_name = None
    if question_types is not None:
        catalog_by_name = {item["name"]: item for item in question_types}
        if len(catalog_by_name) != len(question_types):
            raise ValueError("Question-type catalog must contain unique names")

    language = "+".join(proposal["course"]["languages"])
    expectedgroups = ["notes", "practice"]
    if proposal["course"]["exam"] == "neet-ug":
        expectedgroups.append("exemplar")

    for subject in proposal["subjects"]:
        subject_chapters = []
        for chapter in subject["chapters"]:
            chapter_id = chapter["id"]
            chapter_identity = chapter["idnumber"]
            referenced_title = title_reference.get(chapter_id) if title_reference else None
            chapter_title = (referenced_title if isinstance(referenced_title, str) and referenced_title.strip()
                             else chapter["title"] if isinstance(chapter["title"], str) else "")
            sectionid = None
            candidates = []
            if not chapter_title.strip():
                chapter_action, chapter_reason = "blocked", "Missing chapter title"
            else:
                mapped_id = chaptersections.get(chapter_identity)
                section = sections.get(mapped_id) if mapped_id is not None else None
                if mapped_id is not None and (section is None or section["component"]
                        or section["visible"] != 0 or norm(section["name"]) != norm(chapter_title)):
                    raise ValueError(f"Managed chapter-section mapping is inconsistent: {chapter_id}")
                namesakes = [item for item in snapshot["sections"]
                             if item["number"] != 0 and not item["component"]
                             and norm(item["name"]) == norm(chapter_title)]
                if mapped_id is not None:
                    chapter_action, chapter_reason = "keep-verified-managed", None
                    candidates = []
                elif len(namesakes) == 1:
                    chapter_action, chapter_reason = "review-existing", "Name match is not proof of section identity"
                    candidates = [namesakes[0]["id"]]
                elif len(namesakes) > 1:
                    chapter_action, chapter_reason = "conflict", "Multiple chapter section candidates share this title"
                    candidates = [item["id"] for item in namesakes]
                else:
                    chapter_action, chapter_reason = "create-proposed", None
                    candidates = []
                sectionid = mapped_id
            chapterop = {
                "kind": "chapter-section", "identity": chapter_identity, "source_chapter_id": chapter_id,
                "name": chapter_title, "action": chapter_action, "candidate_ids": candidates,
                "resolved_id": sectionid if chapter_action == "keep-verified-managed" else None,
                "reason": chapter_reason,
            }
            operations.append(chapterop)

            chapter_result = {
                "chapter_id": chapter_id, "subject": subject["id"], "title": chapter_title,
                "proposal_title": chapter["title"],
                "title_source": "reviewed-reference" if referenced_title and referenced_title != chapter["title"]
                    else "proposal",
                "chapter_action": chapter_action, "chaptersectionid": chapterop["resolved_id"],
                "chaptercmid": None, "groups": {}, "tutorials": [],
            }
            group_operations = {}
            for groupid in expectedgroups:
                identity = group_identity(chapter_id, language, groupid)
                title = group_title(groupid)
                exact = [module for module in modules if module["module"] == "subsection"
                         and module["idnumber"] == identity]
                candidates = [module for module in modules if module["module"] == "subsection"
                              and module["sectionid"] == sectionid and norm(module["name"]) == norm(title)]
                if len(exact) > 1:
                    action, reason, group_module, child = (
                        "conflict", "Duplicate stable group identities", None, None)
                elif exact:
                    group_module = exact[0]
                    child = delegated_section(group_module)
                    if (chapter_action != "keep-verified-managed"
                            or group_module["sectionid"] != sectionid
                            or group_module["visible"] != 0 or group_module["deletioninprogress"]
                            or norm(group_module["name"]) != norm(title)
                            or child is None or child["visible"] != 0 or norm(child["name"]) != norm(title)):
                        action, reason, group_module, child = (
                            "conflict", "Managed group identity, section or visibility differs", None, None)
                    else:
                        action, reason = "keep-verified-managed", None
                elif candidates:
                    group_module, child = None, None
                    action, reason = "review-existing", "Name match is not proof of group identity"
                elif chapter_action in ("create-proposed", "review-existing"):
                    group_module, child = None, None
                    action, reason = "conditional-create", "Requires creation or approval of the chapter section"
                elif chapter_action == "conflict":
                    group_module, child = None, None
                    action, reason = "blocked", "Chapter section identity is conflicted"
                elif chapter_action == "blocked":
                    group_module, child = None, None
                    action, reason = "blocked", "Chapter section title is missing"
                else:
                    group_module, child = None, None
                    action, reason = "create-proposed", None
                groupop = {
                    "kind": "chapter-group-subsection", "identity": identity, "group_id": groupid,
                    "source_chapter_id": chapter_id, "name": title, "action": action,
                    "candidate_ids": [module["id"] for module in candidates],
                    "resolved_id": group_module["id"] if group_module else None,
                    "child_section_id": child["id"] if child else None,
                    "parent_identity": chapter_identity, "reason": reason,
                }
                operations.append(groupop)
                group_operations[groupid] = groupop
                chapter_result["groups"][groupid] = {
                    "identity": identity, "groupcmid": groupop["resolved_id"],
                    "sectionid": groupop["child_section_id"], "action": action,
                }

            chapter_inventory = inspection_chapter(inspection, chapter_id)
            for role, definition in chapter["tutorials"].items():
                checked = next((asset for asset in chapter_inventory["tutorials"]
                                if asset["path"] == definition["path"]), None)
                if checked is None:
                    raise ValueError("Tutorial asset is missing from integrity inspection")
                if checked["status"] != "verified":
                    action, reason = "blocked", "Source asset is not checksum-verified: " + checked["status"]
                else:
                    groupop = group_operations["notes"]
                    groupsection = sections.get(groupop["child_section_id"])
                    name = f"{chapter_title} ({role.upper()})"
                    candidates = [module for module in modules
                                  if module["module"] == "resource" and groupsection
                                  and module["sectionid"] == groupsection["id"]
                                  and (module["idnumber"] == definition["idnumber"]
                                       or norm(module["name"]) == norm(name))]
                    exact = [module for module in candidates if module["idnumber"] == definition["idnumber"]]
                    if len(exact) > 1 or (not exact and len(candidates) > 1):
                        action, reason = "conflict", "Ambiguous existing tutorial candidates"
                    elif exact:
                        files = files_by_cmid.get(exact[0]["id"], [])
                        if exact[0]["name"] != name:
                            action, reason = "conflict", "Managed tutorial identity or name differs"
                        elif not files:
                            action, reason = "fill-empty-shell", "Exact managed resource shell has no content file"
                        elif len(files) != 1:
                            action, reason = "conflict", "Managed tutorial has an unexpected file layout"
                        elif (files[0]["sha256"] == checked["expected_sha256"]
                              and files[0]["filename"] == Path(definition["path"]).name):
                            action, reason = "keep-verified-content", None
                        else:
                            action, reason = "update-proposed", "Exact managed tutorial differs from desired content"
                    elif candidates:
                        action, reason = "review-existing", "Existing resource identity is not verified"
                    elif groupop["action"] != "keep-verified-managed":
                        action, reason = "conditional-create", "Requires creation or approval of the Notes subsection"
                    else:
                        action, reason = "create-proposed", None
                name = f"{chapter_title} ({role.upper()})"
                groupop = group_operations["notes"]
                op = {
                    "kind": "tutorial-resource", "identity": definition["idnumber"],
                    "source_chapter_id": chapter_id, "role": role, "name": name, "asset": checked,
                    "action": action, "candidate_ids": [module["id"] for module in candidates]
                        if checked["status"] == "verified" else [],
                    "resolved_id": exact[0]["id"] if checked["status"] == "verified" and exact
                        and action in ("fill-empty-shell", "keep-verified-content", "update-proposed") else None,
                    "parent_identity": groupop["identity"], "parent_cmid": groupop["resolved_id"],
                    "reason": reason,
                }
                if checked["status"] == "verified" and exact and action == "update-proposed":
                    op["current_file"] = {
                        "filename": files[0]["filename"], "sha256": files[0]["sha256"],
                    }
                operations.append(op)
                chapter_result["tutorials"].append(op)

            verified_questions = chapter_inventory["question_files"]
            if catalog_by_name is None:
                quiz_identity = chapter["quiz_idnumber"]
                qname = chapter_title + " - Chapter Quiz"
                groupop = group_operations["practice"]
                groupsection = sections.get(groupop["child_section_id"])
                quizzes = [module for module in modules if module["module"] == "quiz" and groupsection
                           and module["sectionid"] == groupsection["id"]
                           and (module["idnumber"] == quiz_identity or norm(module["name"]) == norm(qname))]
                exact = [module for module in quizzes if module["idnumber"] == quiz_identity]
                available = [item for item in verified_questions if item["status"] == "verified"]
                if len(exact) > 1 or (not exact and len(quizzes) > 1):
                    action, reason = "conflict", "Ambiguous existing primary quiz"
                elif exact:
                    action, reason = "review-existing", "Verify native quiz settings and slots before reuse"
                elif quizzes:
                    action, reason = "review-existing", "Name match only; no quiz adoption"
                elif not available:
                    action, reason = "blocked", "No checksum-verified primary question XML"
                elif groupop["action"] != "keep-verified-managed":
                    action, reason = "conditional-empty-shell", "Requires the Practice subsection and audited imports"
                else:
                    action, reason = "empty-shell-proposed", "Population awaits audited imports and mark review"
                quizop = {
                    "kind": "primary-quiz", "identity": quiz_identity, "source_chapter_id": chapter_id,
                    "name": qname, "action": action, "candidate_ids": [module["id"] for module in quizzes],
                    "resolved_id": exact[0]["id"] if exact and action == "review-existing" else None,
                    "parent_identity": groupop["identity"], "parent_cmid": groupop["resolved_id"],
                    "question_files": verified_questions,
                    "verified_question_count": sum(item.get("question_count", 0) for item in available),
                    "population": "blocked-until-shared-bank-import-audits-and-mark-review", "reason": reason,
                }
                operations.append(quizop)
                chapter_result["primary_quiz"] = quizop
            else:
                typed_files = {}
                for question_file in verified_questions:
                    stem = Path(question_file["path"]).stem
                    matches = [name for name in catalog_by_name if stem.endswith("_" + name.replace("-", "_"))]
                    if not matches:
                        raise ValueError(f"Question file has no catalog type: {question_file['path']}")
                    question_type = max(matches, key=len)
                    if question_type in typed_files:
                        raise ValueError(f"Duplicate question-type file for {chapter_id}: {question_type}")
                    typed_files[question_type] = question_file
                chapter_result["primary_quizzes"] = []
                ordered_types = (
                    [catalog_by_name["standard_mcq"]] if "standard_mcq" in catalog_by_name else []
                ) + [item for item in question_types if item["name"] != "standard_mcq"]
                groupop = group_operations["practice"]
                groupsection = sections.get(groupop["child_section_id"])
                for question_type in ordered_types:
                    asset = typed_files.get(question_type["name"])
                    if asset is None:
                        continue
                    identity = generator.external_id(
                        "quiz-pattern", chapter_id + ":" + language + ":" + question_type["name"])
                    name = question_type["display_name"]
                    candidates = [module for module in modules if module["module"] == "quiz" and groupsection
                                  and module["sectionid"] == groupsection["id"]
                                  and (module["idnumber"] == identity or norm(module["name"]) == norm(name))]
                    exact = [module for module in candidates if module["idnumber"] == identity]
                    if asset["status"] != "verified":
                        action, reason = "blocked", "Question XML is not checksum-verified"
                    elif len(exact) > 1 or (not exact and len(candidates) > 1):
                        action, reason = "conflict", "Ambiguous existing question-type quiz"
                    elif exact:
                        action, reason = "review-existing", "Verify native quiz settings and slots before reuse"
                    elif candidates:
                        action, reason = "review-existing", "Name match only; no quiz adoption"
                    elif groupop["action"] != "keep-verified-managed":
                        action, reason = "conditional-empty-shell", "Requires the Practice subsection and audited imports"
                    else:
                        action, reason = "empty-shell-proposed", "Population awaits audited imports and mark review"
                    quizop = {
                        "kind": "pattern-quiz", "question_type": question_type["name"],
                        "identity": identity, "source_chapter_id": chapter_id, "name": name,
                        "action": action, "candidate_ids": [module["id"] for module in candidates],
                        "resolved_id": exact[0]["id"] if exact and action == "review-existing" else None,
                        "parent_identity": groupop["identity"], "parent_cmid": groupop["resolved_id"],
                        "question_files": [asset], "verified_question_count": asset.get("question_count", 0),
                        "population": "blocked-until-shared-bank-import-audits-and-mark-review",
                        "reason": reason,
                    }
                    operations.append(quizop)
                    chapter_result["primary_quizzes"].append(quizop)

            if "exemplar_quiz" in chapter:
                definition = chapter["exemplar_quiz"]
                exemplar = chapter_inventory["exemplar_quiz"]
                groupop = group_operations["exemplar"]
                groupsection = sections.get(groupop["child_section_id"])
                name = "NCERT Exemplar Mock"
                candidates = [module for module in modules if module["module"] == "quiz" and groupsection
                              and module["sectionid"] == groupsection["id"]
                              and (module["idnumber"] == definition["idnumber"]
                                   or norm(module["name"]) == norm(name))]
                exact = [module for module in candidates if module["idnumber"] == definition["idnumber"]]
                files = exemplar["question_files"]
                if (definition["status"] != "ready" or exemplar["mapping_status"] != "matched"
                        or not files or any(item["status"] != "verified" for item in files)):
                    action, reason = "blocked", "Exemplar mapping or source dependencies are not verified"
                elif len(candidates) > 1:
                    action, reason = "conflict", "Ambiguous existing Exemplar quiz"
                elif exact:
                    action, reason = "review-existing", "Verify native quiz settings and slots before reuse"
                elif candidates:
                    action, reason = "review-existing", "Name match only; no quiz adoption"
                elif groupop["action"] != "keep-verified-managed":
                    action, reason = "conditional-empty-shell", "Requires the Exemplar subsection and audited imports"
                else:
                    action, reason = "empty-shell-proposed", "Population awaits audited imports and mark review"
                exemplarop = {
                    "kind": "exemplar-quiz", "identity": definition["idnumber"],
                    "source_chapter_id": chapter_id, "name": name, "action": action,
                    "candidate_ids": [module["id"] for module in candidates],
                    "resolved_id": exact[0]["id"] if exact and action == "review-existing" else None,
                    "parent_identity": groupop["identity"], "parent_cmid": groupop["resolved_id"],
                    "question_files": files, "verified_question_count": exemplar["available_question_count"],
                    "population": "blocked-until-shared-bank-import-audits-and-mark-review", "reason": reason,
                }
                operations.append(exemplarop)
                chapter_result["exemplar_quiz"] = exemplarop
            subject_chapters.append(chapter_result)
        chapters_by_subject.append({"subject": subject["id"], "chapters": subject_chapters})

    report = {
        "schema_version": 1, "document_type": "moodle-primary-content-plan", "readonly": True,
        "apply_supported": False, "adoption_performed": False, "content_writes_performed": False,
        "layout": "chapter-groups", "site_url": snapshot["site_url"],
        "template_sha256": inspection["template_sha256"], "target": snapshot["course"],
        "course_identity": proposal["course"]["id"], "mapping_recheck_sha256": snapshot["snapshotsha256"],
        "enrolmentcount": snapshot["enrolmentcount"], "operations": operations,
        "chapters": chapters_by_subject, "issues": inspection["issues"],
        "title_reference_sha256": title_reference_sha256,
        "limitations": inspection["limitations"] + [
            "Chapter sections and grouped subsections are resolved by managed identities; namesakes are not adopted.",
            "Tutorial updates require a separately reviewed CLI apply.",
            "Question XML integrity is checked, but quiz population still requires audited imports and server validation.",
            "This plan does not create sections/modules, update content, import questions or create quiz slots.",
        ],
    }
    report["summary"] = {
        action: sum(item["action"] == action for item in operations)
        for action in (
            "keep-verified-managed", "keep-verified-content", "update-proposed", "create-proposed",
            "empty-shell-proposed", "conditional-create", "conditional-empty-shell",
            "review-existing", "blocked", "conflict",
        )
    }
    report["planhash"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    return report


def build_managed_content_plan(proposal, inspection, snapshot, title_reference=None,
                               title_reference_sha256=None, question_types=None):
    if proposal["course"].get("role") == "subject":
        return build_subject_group_content_plan(
            proposal, inspection, snapshot, title_reference, title_reference_sha256, question_types)
    course = snapshot["course"]
    if course["id"] <= 1 or course["visible"] != 0 or course["format"] != "topics":
        raise ValueError("Managed content planning requires an explicit hidden topics course")
    if proposal["course"]["id"] != snapshot["course_identity"]:
        raise ValueError("Inspection mapping is bound to another semantic course")
    if question_types is not None and proposal["course"].get("role") == "subject":
        question_types = with_legacy_source_types(question_types)
    sections = {item["id"]: item for item in snapshot["sections"]}
    modules = [{**module, "idnumber": module.get("managedidentity", module["idnumber"])}
               for module in snapshot["modules"]]
    maps = {}
    for item in snapshot["subjects"]:
        if item["key"] in maps:
            raise ValueError("Duplicate managed subject key")
        maps[item["key"]] = item["sectionid"]
    file_records = {}
    for item in snapshot["files"]:
        file_records.setdefault(item["cmid"], []).append(item)

    def norm(text):
        return " ".join(text.split()).casefold()

    def delegated_section(module):
        return next((section for section in snapshot["sections"]
                     if section["component"] == "mod_subsection"
                     and section["itemid"] == module["instanceid"]), None)

    operations = []
    catalog_by_name = None
    if question_types is not None:
        catalog_by_name = {item["name"]: item for item in question_types}
        if len(catalog_by_name) != len(question_types):
            raise ValueError("Question-type catalog must contain unique names")
    chapter_results = []
    for subject in proposal["subjects"]:
        title, subjectid = subject["title"], subject["id"]
        keys = [f"shared:{subjectid}", subjectid]
        registered = [(key, maps[key]) for key in keys if key in maps]
        if len(registered) > 1 and len({sectionid for _, sectionid in registered}) > 1:
            raise ValueError("Conflicting subject mappings")
        sectionid = registered[0][1] if registered else None
        section = sections.get(sectionid) if sectionid is not None else None
        if registered and (section is None or section["component"] or section["name"] != title
                           or section["visible"] != 0):
            raise ValueError(f"Managed subject mapping is inconsistent: {registered[0][0]}")
        if not registered:
            candidates = [s for s in snapshot["sections"] if s["number"] != 0 and not s["component"]
                          and norm(s["name"]) == norm(title)]
            operations.append({"kind": "subject-section", "identity": proposal["course"]["id"] + ":" + subjectid,
                "name": title, "action": "review-existing" if candidates else "create-proposed",
                "candidate_ids": [s["id"] for s in candidates], "resolved_id": None,
                "reason": "No registered subject identity; names are candidates only"})
            if len(candidates) == 1:
                section = candidates[0]
                sectionid = section["id"]
        else:
            operations.append({"kind": "subject-section", "identity": registered[0][0], "name": title,
                "action": "keep-verified-managed", "candidate_ids": [], "resolved_id": sectionid})
        subject_chapters = []
        for chapter in subject["chapters"]:
            chapter_id = chapter["id"]
            proposal_title = chapter["title"]
            referenced_title = title_reference.get(chapter_id) if title_reference else None
            chapter_title = (referenced_title if isinstance(referenced_title, str) and referenced_title.strip()
                             else proposal_title if isinstance(proposal_title, str) else "")
            title_valid = bool(chapter_title.strip())
            title_source = ("reviewed-reference" if referenced_title and referenced_title != proposal_title
                            else "proposal")
            primary_identity = chapter["idnumber"]
            shared_identity = "bcm:shared-chapter:" + chapter_id
            chapter_modules = [m for m in modules if m["module"] == "subsection"
                               and m["idnumber"] in (primary_identity, shared_identity)]
            if any(m["sectionid"] != sectionid for m in chapter_modules):
                raise ValueError(f"Managed chapter is under the wrong subject: {chapter_id}")
            namesake = []
            if sectionid is not None:
                for module in modules:
                    child = delegated_section(module) if module["module"] == "subsection" else None
                    if child and title_valid and module["sectionid"] == sectionid and norm(module["name"]) == norm(chapter_title):
                        namesake.append((module, child))
            if len(chapter_modules) > 1:
                chapter_action, chapter_module, child_section, chapter_reason = (
                    "conflict", None, None, "Duplicate stable chapter identities")
            elif chapter_modules:
                chapter_module = chapter_modules[0]
                child_section = delegated_section(chapter_module)
                expected_identity = shared_identity if chapter_module["idnumber"] == shared_identity else primary_identity
                chapter_action = "review-shared-chapter-reuse" if expected_identity == shared_identity else "keep-verified-managed"
                chapter_reason = ("Existing Exemplar chapter is a semantic match; approve shared primary-content placement"
                                  if expected_identity == shared_identity else None)
            elif len(namesake) == 1:
                chapter_module, child_section = namesake[0]
                chapter_action, chapter_reason = "review-existing", "Name/subject match is not proof of identity"
            elif len(namesake) > 1:
                chapter_module, child_section = None, None
                chapter_action, chapter_reason = "conflict", "Multiple same-title chapter candidates in subject"
            else:
                chapter_module, child_section = None, None
                chapter_action, chapter_reason = "create-proposed", None
            identity_candidates = [{"cmid": m["id"], "idnumber": m["idnumber"], "name": m["name"],
                                    "sectionid": m["sectionid"],
                                    "child_section_id": delegated_section(m)["id"] if delegated_section(m) else None}
                                   for m in chapter_modules]
            if not title_valid:
                chapter_action, chapter_reason = "blocked", "Missing chapter title"
            elif chapter_module and (child_section is None or chapter_module["deletioninprogress"]
                                   or chapter_module["visible"] != 0
                                   or norm(child_section["name"]) != norm(chapter_title)):
                chapter_action, chapter_reason = "conflict", "Existing chapter hierarchy/name/visibility drift"
            chapter_op = {"kind": "chapter-subsection", "identity": primary_identity, "source_chapter_id": chapter_id,
                "name": chapter_title, "proposal_title": proposal_title, "title_source": title_source,
                "action": chapter_action,
                "candidate_ids": [m["id"] for m, _ in namesake],
                "identity_candidates": identity_candidates,
                "resolved_id": chapter_module["id"] if chapter_module and chapter_action != "conflict" else None,
                "child_section_id": child_section["id"] if child_section and chapter_action != "conflict" else None,
                "parent_identity": "shared:" + subjectid, "reason": chapter_reason}
            operations.append(chapter_op)
            chapter_result = {"chapter_id": chapter_id, "subject": subjectid, "title": chapter_title,
                "proposal_title": proposal_title, "title_source": title_source,
                "chapter_action": chapter_action, "chaptercmid": chapter_op["resolved_id"],
                "sectionid": chapter_op["child_section_id"], "tutorials": [], "primary_quiz": None}
            for role, definition in chapter["tutorials"].items():
                checked = next((a for a in inspection_chapter(inspection, chapter_id)["tutorials"]
                                if a["path"] == definition["path"]), None)
                if checked is None:
                    raise ValueError("Tutorial asset is missing from integrity inspection")
                name = f"{chapter_title} ({role.upper()})"
                candidates = [m for m in modules if child_section and m["sectionid"] == child_section["id"]
                              and ((m["module"] == "resource" and m["idnumber"] == definition["idnumber"])
                                   or (m["module"] == "resource" and norm(m["name"]) == norm(name)))]
                exact = [m for m in candidates if m["idnumber"] == definition["idnumber"]]
                if checked["status"] != "verified":
                    action, reason = "blocked", "Source asset is not checksum-verified: " + checked["status"]
                elif len(exact) > 1 or (not exact and len(candidates) > 1):
                    action, reason = "conflict", "Ambiguous existing tutorial candidates"
                elif exact:
                    files = file_records.get(exact[0]["id"], [])
                    if exact[0]["name"] != name:
                        action, reason = "conflict", "Managed tutorial identity, name or file layout differs"
                    elif not files:
                        action, reason = "fill-empty-shell", "Exact managed resource shell has no content file"
                    elif len(files) != 1:
                        action, reason = "conflict", "Managed tutorial identity, name or file layout differs"
                    elif (files[0]["sha256"] == checked["expected_sha256"]
                          and files[0]["filename"] == Path(definition["path"]).name):
                        action, reason = "keep-verified-content", None
                    else:
                        action, reason = "update-proposed", "Exact managed resource differs from desired content"
                elif candidates:
                    action, reason = "review-existing", "Existing resource identity is not verified"
                elif chapter_action == "conflict":
                    action, reason = "blocked", "Chapter identity/title/hierarchy conflict"
                elif chapter_action in ("review-existing", "review-shared-chapter-reuse"):
                    action, reason = "conditional-create", "Requires explicit approval of the chapter parent"
                elif chapter_action == "create-proposed":
                    action, reason = "conditional-create", "Requires creation/resolution of the chapter parent"
                elif chapter_action == "keep-verified-managed":
                    action, reason = "create-proposed", None
                else:
                    action, reason = "blocked", "Chapter parent is unresolved"
                op = {"kind": "tutorial-resource", "identity": definition["idnumber"], "source_chapter_id": chapter_id,
                    "role": role, "name": name, "asset": checked, "action": action,
                    "candidate_ids": [m["id"] for m in candidates],
                    "resolved_id": exact[0]["id"] if exact and action in (
                        "fill-empty-shell", "keep-verified-content", "update-proposed") else None,
                    "parent_identity": primary_identity, "parent_cmid": chapter_op["resolved_id"], "reason": reason}
                if exact and action == "update-proposed":
                    op["current_file"] = {
                        "filename": files[0]["filename"], "sha256": files[0]["sha256"],
                    }
                operations.append(op)
                chapter_result["tutorials"].append(op)
            verified_questions = inspection_chapter(inspection, chapter_id)["question_files"]
            if catalog_by_name is None:
                quiz_identity = chapter["quiz_idnumber"]
                qname = chapter_title + " - Chapter Quiz" if title_valid else ""
                quizzes = [m for m in modules if child_section and m["sectionid"] == child_section["id"]
                           and m["module"] == "quiz"
                           and (m["idnumber"] == quiz_identity or norm(m["name"]) == norm(qname))]
                exact = [m for m in quizzes if m["idnumber"] == quiz_identity]
                available_files = [q for q in verified_questions if q["status"] == "verified"]
                count = sum(q.get("question_count", 0) for q in available_files)
                if len(exact) > 1 or (not exact and len(quizzes) > 1):
                    quiz_action, quiz_reason = "conflict", "Ambiguous existing primary quiz"
                elif exact:
                    quiz_action, quiz_reason = "review-existing", "Quiz identity found; verify native settings/slots before reuse"
                elif quizzes:
                    quiz_action, quiz_reason = "review-existing", "Name match only; no quiz adoption"
                elif not available_files:
                    quiz_action, quiz_reason = "blocked", "No checksum-verified primary question XML"
                elif chapter_action == "conflict":
                    quiz_action, quiz_reason = "blocked", "Chapter identity/title/hierarchy conflict"
                elif chapter_action in ("review-existing", "review-shared-chapter-reuse", "create-proposed"):
                    quiz_action, quiz_reason = "conditional-empty-shell", "Requires approved chapter parent; population awaits imports"
                elif chapter_action == "keep-verified-managed":
                    quiz_action, quiz_reason = "empty-shell-proposed", "Population awaits audited imports and version/mark review"
                else:
                    quiz_action, quiz_reason = "blocked", "Chapter parent is unresolved"
                quiz_op = {"kind": "primary-quiz", "identity": quiz_identity, "source_chapter_id": chapter_id,
                    "name": qname, "action": quiz_action, "candidate_ids": [m["id"] for m in quizzes],
                    "resolved_id": exact[0]["id"] if exact and quiz_action == "review-existing" else None,
                    "parent_identity": primary_identity, "parent_cmid": chapter_op["resolved_id"],
                    "question_files": verified_questions, "verified_question_count": count,
                    "population": "blocked-until-shared-bank-import-audits-and-mark-review",
                    "reason": quiz_reason}
                operations.append(quiz_op)
                chapter_result["primary_quiz"] = quiz_op
            else:
                typed_files = {}
                for question_file in verified_questions:
                    stem = Path(question_file["path"]).stem
                    matches = [name for name in catalog_by_name if stem.endswith("_" + name.replace("-", "_"))]
                    if not matches:
                        raise ValueError(f"Question file has no catalog type: {question_file['path']}")
                    question_type = max(matches, key=len)
                    if question_type in typed_files:
                        raise ValueError(f"Duplicate question-type file for {chapter_id}: {question_type}")
                    typed_files[question_type] = question_file
                chapter_result["primary_quizzes"] = []
                language = "+".join(proposal["course"]["languages"])
                module_identity = chapter_id + ":" + language
                ordered_question_types = (
                    [catalog_by_name["standard_mcq"]] if "standard_mcq" in catalog_by_name else []
                ) + [item for item in question_types if item["name"] != "standard_mcq"]
                for question_type in ordered_question_types:
                    asset = typed_files.get(question_type["name"])
                    if asset is None:
                        continue
                    identity = generator.external_id(
                        "quiz-pattern", module_identity + ":" + question_type["name"])
                    name = question_type["display_name"]
                    candidates = [m for m in modules if child_section and m["sectionid"] == child_section["id"]
                                  and m["module"] == "quiz"
                                  and (m["idnumber"] == identity or norm(m["name"]) == norm(name))]
                    exact = [m for m in candidates if m["idnumber"] == identity]
                    if len(exact) > 1 or (not exact and len(candidates) > 1):
                        action, reason = "conflict", "Ambiguous existing question-type quiz"
                    elif exact:
                        action, reason = "review-existing", "Quiz identity found; verify native settings/slots before reuse"
                    elif candidates:
                        action, reason = "review-existing", "Name match only; no quiz adoption"
                    elif asset["status"] != "verified":
                        action, reason = "blocked", "Question XML is not checksum-verified"
                    elif chapter_action == "conflict":
                        action, reason = "blocked", "Chapter identity/title/hierarchy conflict"
                    elif chapter_action in ("review-existing", "review-shared-chapter-reuse", "create-proposed"):
                        action, reason = "conditional-empty-shell", "Requires approved chapter parent and audited imports"
                    elif chapter_action == "keep-verified-managed":
                        action, reason = "empty-shell-proposed", "Population awaits audited imports and mark review"
                    else:
                        action, reason = "blocked", "Chapter parent is unresolved"
                    quiz_op = {
                        "kind": "pattern-quiz", "question_type": question_type["name"],
                        "identity": identity, "source_chapter_id": chapter_id, "name": name,
                        "action": action, "candidate_ids": [m["id"] for m in candidates],
                        "resolved_id": exact[0]["id"] if exact and action == "review-existing" else None,
                        "parent_identity": primary_identity, "parent_cmid": chapter_op["resolved_id"],
                        "question_files": [asset], "verified_question_count": asset.get("question_count", 0),
                        "population": "blocked-until-shared-bank-import-audits-and-mark-review",
                        "reason": reason,
                    }
                    operations.append(quiz_op)
                    chapter_result["primary_quizzes"].append(quiz_op)
            if "exemplar_quiz" in chapter:
                definition = chapter["exemplar_quiz"]
                checked = inspection_chapter(inspection, chapter_id)["exemplar_quiz"]
                exemplar_name = "NCERT Exemplar Mock" if title_valid else ""
                candidates = [m for m in modules if child_section and m["sectionid"] == child_section["id"]
                              and m["module"] == "quiz"
                              and (m["idnumber"] == definition["idnumber"]
                                   or norm(m["name"]) == norm(exemplar_name))]
                exact = [m for m in candidates if m["idnumber"] == definition["idnumber"]]
                files = checked["question_files"]
                if (definition["status"] != "ready" or checked["mapping_status"] != "matched"
                        or not files or any(f["status"] != "verified" for f in files)):
                    action, reason = "blocked", "Exemplar mapping or source dependencies are not verified"
                elif len(candidates) > 1:
                    action, reason = "conflict", "Ambiguous existing Exemplar quiz"
                elif exact:
                    action, reason = "review-existing", "Quiz identity found; verify native settings/slots before reuse"
                elif candidates:
                    action, reason = "review-existing", "Name match only; no quiz adoption"
                elif chapter_action in ("review-existing", "review-shared-chapter-reuse", "create-proposed"):
                    action, reason = "conditional-empty-shell", "Requires approved chapter parent and audited imports"
                elif chapter_action == "keep-verified-managed":
                    action, reason = "empty-shell-proposed", "Population awaits audited imports and mark review"
                else:
                    action, reason = "blocked", "Chapter parent is unresolved"
                exemplar_op = {
                    "kind": "exemplar-quiz", "identity": definition["idnumber"], "source_chapter_id": chapter_id,
                    "name": exemplar_name, "action": action, "candidate_ids": [m["id"] for m in candidates],
                    "resolved_id": exact[0]["id"] if exact and action == "review-existing" else None,
                    "parent_identity": primary_identity, "parent_cmid": chapter_op["resolved_id"],
                    "question_files": files, "verified_question_count": checked["available_question_count"],
                    "population": "blocked-until-shared-bank-import-audits-and-mark-review", "reason": reason,
                }
                operations.append(exemplar_op)
                chapter_result["exemplar_quiz"] = exemplar_op
            subject_chapters.append(chapter_result)
        chapter_results.append({"subject": subjectid, "chapters": subject_chapters})

    report = {"schema_version": 1, "document_type": "moodle-primary-content-plan", "readonly": True,
        "apply_supported": False, "adoption_performed": False, "content_writes_performed": False,
        "site_url": snapshot["site_url"], "template_sha256": inspection["template_sha256"],
        "target": snapshot["course"], "course_identity": proposal["course"]["id"],
        "mapping_recheck_sha256": snapshot["snapshotsha256"],
        "enrolmentcount": snapshot["enrolmentcount"], "operations": operations,
        "chapters": chapter_results, "issues": inspection["issues"],
        "title_reference_sha256": title_reference_sha256,
        "limitations": inspection["limitations"] + [
            "Subject/chapter/resource candidates are never adopted by name or by SHA-256 alone.",
            "Existing Exemplar subsections are semantic parent candidates only; primary-content placement needs explicit review.",
            "Managed tutorial file changes are proposals only; each update requires an explicit reviewed CLI apply.",
            "Tutorial HTML linked images/styles and formula rendering are not validated.",
            "Question XML integrity/count is verified, but questions have not been imported/audited and quiz grades are not planned.",
            "This plan does not create sections/modules, update content, import questions or create quiz slots."]}
    report["summary"] = {action: sum(item["action"] == action for item in operations) for action in
        ("keep-verified-managed", "keep-verified-content", "update-proposed", "create-proposed",
         "empty-shell-proposed", "conditional-create", "conditional-empty-shell",
         "review-shared-chapter-reuse", "review-existing", "blocked", "conflict")}
    report["planhash"] = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()
    return report


def inspection_chapter(inspection, chapterid):
    matches = [chapter for chapter in inspection["chapters"] if chapter["id"] == chapterid]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one inspected chapter: {chapterid}")
    return matches[0]
