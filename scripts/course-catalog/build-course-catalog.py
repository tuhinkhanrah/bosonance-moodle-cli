import argparse
import hashlib
from html import escape
import json
from pathlib import Path
import re
import sys

import yaml


SITE = Path(__file__).resolve().parents[3] / "bosonance-moodle-site"
CATEGORIES = Path("site-admin/courses/manage-courses-and-categories/course-categories")
CATALOG = Path("course-templates/catalog/course-catalog.json")
CONFIG = Path("course-templates/catalog/course-catalog-config.yaml")
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TOKEN = re.compile(r"\{\{(course|category)-url:([a-z0-9-]+)\}\}")
LANGUAGES = {
    "english": "English",
    "english-bengali": "English + Bengali",
    "english-hindi": "English + Hindi",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def read_json(path):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{path}: duplicate JSON key {key}")
            result[key] = value
        return result
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


class ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Catalog configuration keys must be distinct strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def read_config(path):
    try:
        config = yaml.load(path.read_text(encoding="utf-8"), Loader=ConfigLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid catalog configuration YAML: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("Catalog configuration must be a mapping")
    return config


def validate_config(config):
    if config.get("schema_version") != 1:
        raise ValueError("Unsupported catalog configuration schema")
    profiles = config["delivery_profiles"]
    active = config["active_delivery_profiles"]
    if not profiles or not active or len(set(active)) != len(active) or set(active) - set(profiles):
        raise ValueError("Active delivery profiles must be distinct configured profiles")
    for key, profile in profiles.items():
        if not KEBAB.fullmatch(key):
            raise ValueError(f"Invalid delivery ID: {key}")
        for field in ("title", "assessment_title"):
            if not isinstance(profile[field], str) or not profile[field].strip():
                raise ValueError(f"Empty delivery title: {key}")
        formats = profile["tutorial_formats"]
        if not formats or len(set(formats)) != len(formats) or set(formats) - {"html", "pdf", "video"}:
            raise ValueError(f"Invalid tutorial formats: {key}")
        for field in ("online_tests", "offline_cbt", "classroom"):
            if type(profile[field]) is not bool:
                raise ValueError(f"Invalid feature flag: {key}.{field}")
    subscriptions = config["subscriptions"]
    if {entry["class"] for entry in subscriptions} != {"class11", "class12", "class12-plus"} or len(subscriptions) != 3:
        raise ValueError("Expected Class 11, Class 12 and Class 12+ subscriptions")
    for entry in subscriptions:
        expected = 2 if entry["class"] == "class11" else 1
        if type(entry["duration_years"]) is not int or entry["duration_years"] != expected:
            raise ValueError(f"Invalid confirmed duration: {entry['class']}")
    exams = config["exams"]
    if not exams or len({exam["id"] for exam in exams}) != len(exams):
        raise ValueError("Exam IDs must be distinct")
    for exam in exams:
        for field in ("id", "source_set"):
            if not KEBAB.fullmatch(exam[field]):
                raise ValueError(f"Invalid exam {field}: {exam[field]}")
        subjects, languages = exam["subjects"], exam["languages"]
        if len(subjects) != 3 or len(set(subjects)) != 3 or any(not KEBAB.fullmatch(s) for s in subjects):
            raise ValueError(f"Expected three distinct subjects: {exam['id']}")
        if not languages or len(set(languages)) != len(languages) or set(languages) - set(LANGUAGES):
            raise ValueError(f"Unsupported or duplicate languages: {exam['id']}")


def make_catalog(config):
    validate_config(config)
    categories = []
    courses = []
    edges = []

    def category(parts, title, summary):
        identity = "bosonance-category-" + "-".join(parts)
        parent = "bosonance-category-" + "-".join(parts[:-1]) if len(parts) > 1 else None
        folder = CATEGORIES.joinpath(*parts)
        categories.append({
            "id": identity, "idnumber": identity, "name": title,
            "parent_id": parent, "path": folder.as_posix(),
            "description_file": (folder / "description.html").as_posix(),
            "summary": summary,
        })
        return identity, folder

    def course(shortname, title, role, category_info, **fields):
        category_id, folder = category_info
        identity = "bosonance-course-" + shortname
        path = folder / "courses" / shortname
        record = {
            "id": identity, "idnumber": identity, "shortname": shortname,
            "fullname": title, "role": role, "category_id": category_id,
            "path": path.as_posix(),
            "description_file": (path / "description.html").as_posix(),
            "general_file": (path / "general.html").as_posix(),
            "format": "topics", "visible": False,
            **fields,
        }
        courses.append(record)
        return record

    category(["learning-programs"], "Learning Programs",
             "Subject learning, all-subject subscriptions and shared exam assessments. Choose your exam, language and offering.")
    category(["free-sample-pack"], "Free Sample Pack",
             "Explore selected tutorials and tests across three subjects before choosing a subscription. Samples do not grant full-course access.")
    for exam in config["exams"]:
        base = ["learning-programs", exam["id"]]
        category(base, exam["title"], "Choose subject learning, an all-subject subscription or exam assessments in your supported language.")
        category(base + ["exam-offerings"], "Exam Offerings",
                 "All subscriptions include Class 11 and Class 12 subject learning plus corresponding exam assessments. Class 11 lasts two years; Class 12 and Class 12+ last one year.")
        hub_categories = {
            sub["class"]: category(base + ["exam-offerings", sub["class"]], sub["title"],
                                  f"{sub['duration_years']}-year subscriptions covering Class 11 and Class 12 learning plus exam assessments.")
            for sub in config["subscriptions"]
        }
        category(base + ["subject-learning"], "Subject Learning",
                 "Separate subject courses are organized by curriculum class and subject, with language-specific offerings. Both curriculum classes are included in every exam subscription.")
        subject_categories = {}
        for level in (11, 12):
            category(base + ["subject-learning", f"class{level}"], f"Class {level}",
                     f"Explore Class {level} chapter tutorials and subject practice tests by subject and language. Access duration follows your subscription.")
            for subject in exam["subjects"]:
                subject_categories[level, subject] = category(
                    base + ["subject-learning", f"class{level}", subject], subject.title(),
                    f"Class {level} {subject.title()} chapter learning, HTML/PDF tutorials and practice tests in the available language variants.")
        assessment_category = category(base + ["exam-assessments"], "Exam Assessments",
                                       "A separate course for full-length mock tests and previous-year papers, accessible through every subscription class for this exam. Published inventory determines current availability.")
        sample_category = category(["free-sample-pack", exam["id"]], exam["title"],
                                   "A single exam-level sample course per language combines selected content from all three subjects.")
        for language in exam["languages"]:
            for delivery in config["active_delivery_profiles"]:
                profile = config["delivery_profiles"][delivery]
                common = {
                    "exam": exam["id"], "language": language,
                    "languages": language.split("-"),
                    "delivery_profile": delivery, "features": dict(profile),
                }
                subject_ids = []
                for level in (11, 12):
                    for subject in exam["subjects"]:
                        short = f"{exam['id']}-{exam['source_set']}-class{level}-{subject}-{language}-{delivery}"
                        subject_record = course(
                            short, f"{exam['title']} | Class {level} | {subject.title()} | {LANGUAGES[language]} | {profile['title']}",
                            "subject", subject_categories[level, subject],
                            **common, curriculum_class=level, subject=subject,
                            source_set=exam["source_set"],
                            content_selection={"curriculum_class": level, "subject": subject, "source_set": exam["source_set"]},
                            content_status="requires-reviewed-content-import",
                        )
                        subject_ids.append(subject_record["id"])
                assessment = course(
                    f"{exam['id']}-{language}-exam-assessments-{delivery}",
                    f"{exam['title']} | {LANGUAGES[language]} | {profile['assessment_title']}",
                    "assessment", assessment_category, **common,
                    curriculum_class=None, subscription_class=None,
                    assessment_kinds=["full-length-mocks", "previous-year-papers"],
                    content_status="requires-reviewed-paper-inventory",
                )
                for sub in config["subscriptions"]:
                    hub = course(
                        f"{exam['id']}-{sub['class']}-{language}-{delivery}",
                        f"{exam['title']} | {sub['title']} | All Subjects | {LANGUAGES[language]} | {profile['title']}",
                        "hub", hub_categories[sub["class"]], **common,
                        subscription_class=sub["class"], duration_years=sub["duration_years"],
                        curriculum_classes=[11, 12], subject_course_ids=list(subject_ids),
                        assessment_course_id=assessment["id"],
                        content_status="navigation-shell",
                    )
                    edges.extend({"source_course_id": hub["id"], "target_course_id": target, "method": "course-meta-link"}
                                 for target in [*subject_ids, assessment["id"]])
                if delivery == "online":
                    course(
                        f"{exam['id']}-free-sample-{language}-online",
                        f"{exam['title']} | Free Sample | All Subjects | {LANGUAGES[language]} | {profile['title']}",
                        "sample", sample_category, **common, subject_sections=list(exam["subjects"]),
                        selected_assets=[], content_status="requires-explicit-sample-selection",
                    )
    catalog = {
        "schema_version": 1, "document_type": "bosonance-course-catalog",
        "status": "review-required", "moodle_apply_supported": True,
        "supported_moodle_operations": ["catalog-shells", "catalog-html", "catalog-meta-links"],
        "content_readiness_certified": False,
        "identity_policy": "Kebab-case IDs are proposed for new entities. Preserve existing Moodle numeric IDs and managed idnumbers through explicit mappings.",
        "categories": categories, "courses": courses, "enrolment_links": edges,
    }
    validate_catalog(catalog)
    return catalog


def validate_catalog(catalog):
    categories, courses = catalog["categories"], catalog["courses"]
    all_records = categories + courses
    ids = [record["id"] for record in all_records]
    if len(set(ids)) != len(ids) or any(not KEBAB.fullmatch(identity) for identity in ids):
        raise ValueError("Catalog IDs must be unique kebab-case")
    shorts = [record["shortname"] for record in courses]
    if len(set(shorts)) != len(shorts) or any(not KEBAB.fullmatch(short) for short in shorts):
        raise ValueError("Course shortnames must be unique kebab-case")
    category_map = {record["id"]: record for record in categories}
    course_map = {record["id"]: record for record in courses}
    for record in categories:
        parent = record["parent_id"]
        if parent is not None and parent not in category_map:
            raise ValueError(f"Unknown category parent: {parent}")
        visited = {record["id"]}
        while parent is not None:
            if parent in visited:
                raise ValueError("Category cycle")
            visited.add(parent)
            parent = category_map[parent]["parent_id"]
    for record in courses:
        if record["category_id"] not in category_map:
            raise ValueError(f"Unknown course category: {record['id']}")
        if record["role"] == "hub":
            targets = [course_map[target] for target in record["subject_course_ids"]]
            expected = {(level, subject) for level in (11, 12) for subject in {r["subject"] for r in targets}}
            if (len(targets) != 6 or any(r["role"] != "subject" for r in targets)
                    or {(r["curriculum_class"], r["subject"]) for r in targets} != expected):
                raise ValueError("Each hub must link all three subjects in both curriculum classes")
            assessment = course_map[record["assessment_course_id"]]
            if assessment["role"] != "assessment" or assessment["curriculum_class"] is not None:
                raise ValueError("Assessments must be independent of curriculum class")
            for target in [*targets, assessment]:
                if any(record[key] != target[key] for key in ("exam", "language", "delivery_profile")):
                    raise ValueError("Hub targets must match exam, language and delivery")
        if record["role"] == "sample" and (len(record["subject_sections"]) != 3 or record.get("subject_course_ids")):
            raise ValueError("Samples must combine three subjects without subject-course access")
    edges = [(e["source_course_id"], e["target_course_id"]) for e in catalog["enrolment_links"]]
    if any(e.get("method") != "course-meta-link" for e in catalog["enrolment_links"]):
        raise ValueError("Enrolment links must use course-meta-link")
    expected_edges = {(r["id"], target) for r in courses if r["role"] == "hub"
                      for target in [*r["subject_course_ids"], r["assessment_course_id"]]}
    if len(set(edges)) != len(edges) or set(edges) != expected_edges:
        raise ValueError("Enrolment links must exactly match hub access")


def link(kind, record, label=None):
    return f'<li><a href="{{{{{kind}-url:{record["id"]}}}}}">{escape(label or record.get("fullname", record.get("name")))}</a></li>'


def feature_list(items):
    return '<ul class="bosonance-list" role="list">' + "".join(
        f"<li>{escape(item)}</li>" for item in items) + "</ul>"


def navigation(items):
    return '<ul class="bosonance-catalog-links">' + "".join(items) + "</ul>"


def learning_features(exam):
    items = [
        "Chapter tutorials and notes in HTML and PDF",
        "Chapter-wise practice tests",
        "Chapter-wise mock tests",
        "Varied question patterns for deeper understanding",
        "Step-by-step test solutions",
        "Updated syllabus coverage",
    ]
    if exam == "neet-ug":
        items.append("NCERT Exemplar chapter tests")
    return items


def assessment_features():
    return [
        "50+ full-length mock tests",
        "Previous-year paper mock tests",
        "Exam-specific question patterns and marking",
        "Step-by-step test solutions",
        "Unlimited test attempts",
    ]


def category_copy(category):
    parts = Path(category["path"]).relative_to(CATEGORIES).parts
    if parts[0] == "free-sample-pack":
        return ("Try selected lessons and tests before choosing your course.", [
            "Selected chapter tutorials and notes",
            "Online test samples across three subjects",
            "Separate courses for each available language",
            "Limited preview, not full-syllabus or subscription access",
        ], "Choose your exam" if len(parts) == 1 else "Choose your language")
    exam = parts[1] if len(parts) > 1 else None
    if "exam-assessments" in parts:
        return ("Prepare for the complete exam with full papers and detailed solutions.",
                assessment_features() + ["Included with every matching exam subscription"], "Choose your language")
    if "subject-learning" in parts:
        return ("Build chapter knowledge, then strengthen it through focused practice.",
                learning_features(exam), "Choose your curriculum class" if len(parts) == 3 else (
                    "Choose your subject" if len(parts) == 4 else "Choose your language"))
    if "exam-offerings" in parts:
        duration = ("Class 11: two-year access" if parts[-1] == "exam-offerings" else
                    ("Two-year subscription" if parts[-1] == "class11" else "One-year subscription"))
        items = [
            "All three subjects, covering Class 11 and Class 12",
            "Chapter tutorials, notes, practice tests and chapter mocks",
            "Shared full-length mocks and previous-year paper tests",
            "24/7 access during your subscription",
            "Unlimited test attempts",
            duration,
        ]
        if parts[-1] == "exam-offerings":
            items.append("Class 12 and Class 12+: one-year access")
        return ("Choose the access period that suits your preparation.", items,
                "Choose your subscription" if parts[-1] == "exam-offerings" else "Choose your language")
    items = [
        "Chapter tutorials and notes in HTML and PDF",
        "Chapter-wise practice tests and mock tests",
        "Full-length mocks and previous-year paper tests",
        "Step-by-step test solutions",
        "Separate courses for each available language",
        "24/7 access and unlimited test attempts during your subscription",
    ]
    if exam == "neet-ug":
        items.append("NCERT Exemplar chapter tests")
    return ("Structured learning and exam practice, from the first chapter to full papers.",
            items, "Choose your exam" if exam is None else "Explore learning and tests")


def fragment(title, summary, sections, context=None, notice=None):
    body = [
        '<div class="bosonance-fragment bosonance-wrapper bosonance-catalog">',
        '  <div class="bosonance-hero">',
    ]
    if context:
        body.append(f'    <p class="bosonance-catalog-context">{escape(context)}</p>')
    body.extend([
        f'    <h2 class="bosonance-hero-title">{escape(title)}</h2>',
        f'    <p class="bosonance-hero-subtitle">{escape(summary)}</p>',
        '  </div>',
        '  <div class="bosonance-grid">',
    ])
    for heading, content in sections:
        body.extend(['    <section class="bosonance-card">',
                     f'      <h3 class="bosonance-card-title">{escape(heading)}</h3>',
                     f"      {content}", "    </section>"])
    body.append("  </div>")
    if notice:
        body.append(f'  <p class="bosonance-catalog-notice">{escape(notice)}</p>')
    body.append("</div>")
    return ("\n".join(body) + "\n").encode("utf-8")


def render_files(catalog, available=None):
    files = {}
    course_map = {record["id"]: record for record in catalog["courses"]}
    category_map = {record["id"]: record for record in catalog["categories"]}
    for category in catalog["categories"]:
        childcategories = [r for r in catalog["categories"] if r["parent_id"] == category["id"]]
        childcourses = [r for r in catalog["courses"] if r["category_id"] == category["id"]]
        omitted = False
        if available is not None:
            omitted = (any(r["id"] not in available["categories"] for r in childcategories)
                       or any(r["id"] not in available["courses"] for r in childcourses))
            childcategories = [r for r in childcategories if r["id"] in available["categories"]]
            childcourses = [r for r in childcourses if r["id"] in available["courses"]]
        # A leaf category already supplies the subject/class context.
        children = [link("category", r) for r in childcategories]
        children += [link("course", r, LANGUAGES[r["language"]] + " | " + r["features"]["title"])
                     for r in childcourses]
        summary, features, heading = category_copy(category)
        sections = [("At a glance", feature_list(features))]
        if children:
            sections.append((heading, navigation(children)))
        notice = "Only items currently provisioned on this site are listed." if omitted else None
        if "exam-assessments" in Path(category["path"]).relative_to(CATEGORIES).parts:
            notice = ("50+ mocks is the planned collection; only provisioned courses are listed." if omitted else
                      "50+ mocks is the planned collection, not a verified published count.")
        files[category["description_file"]] = fragment(category["name"], summary, sections, notice=notice)
    for course in catalog["courses"]:
        features = course["features"]
        sections = []
        role = course["role"]
        context = f'{course["fullname"].split(" | ", 1)[0]} | {LANGUAGES[course["language"]]}'
        notice = "Published activities and subscription terms determine availability. Read each test's instructions before starting."
        if role == "hub":
            title = category_map[course["category_id"]]["name"]
            summary = f'{course["duration_years"]}-year access to all three subjects across Class 11 and Class 12, plus shared exam assessments.'
            study_features = learning_features(course["exam"])
            exam_features = [item for item in assessment_features() if item not in study_features]
            sections.extend([
                ("Learn chapter by chapter", feature_list(study_features)),
                ("Prepare for the exam", feature_list(exam_features + ["24/7 access during your subscription"])),
            ])
            steps = ["Open a subject course below", "Study a chapter, practice and review solutions",
                     "Use Exam Assessments for full-paper practice"]
            for level in (11, 12):
                targets = [course_map[target] for target in course["subject_course_ids"] if course_map[target]["curriculum_class"] == level]
                sections.append((f"Class {level} subject learning",
                                 navigation(link("course", t, t["subject"].title()) for t in targets)))
            sections.append(("Exam Assessments", navigation([
                link("course", course_map[course["assessment_course_id"]], "Open full mocks and previous-year papers")])))
        elif role == "subject":
            title = f'Class {course["curriculum_class"]} {course["subject"].title()}'
            summary = "Clear chapter learning, focused practice and step-by-step solutions."
            sections.append(("Learn and practice", feature_list(learning_features(course["exam"]))))
            sections.append(("Your study access", feature_list([
                "24/7 access during your subscription",
                "Unlimited test attempts",
                "Question types and marks follow the source questions",
                "Full-paper mocks are in the separate Exam Assessments course",
            ])))
            steps = ["Open a chapter's Notes/Tutorials subsection",
                     "Try Chapter Practice/Mock Tests", "Review the solutions, then retake the test"]
            notice = "Check the published chapter list for current syllabus coverage. Read each test's instructions before starting."
        elif role == "assessment":
            title = "Full mocks and previous-year papers"
            summary = "Bring your subjects together with complete-paper exam practice."
            sections.append(("Test-series features", feature_list(assessment_features())))
            sections.append(("Your assessment access", feature_list([
                "Included with Class 11, Class 12 and Class 12+ subscriptions",
                "Matching exam, language and delivery option",
                "24/7 access during your subscription",
                "Separate from limited free-sample access",
            ])))
            steps = ["Choose a published mock or previous-year paper",
                     "Read its timing and marking instructions", "Attempt, review the solutions and retake"]
            notice = "50+ mocks is the planned collection, not a verified published count. Check available papers before subscribing."
        else:
            title = "Free sample pack"
            summary = "Explore selected tutorials and test samples across three subjects."
            for subject in course["subject_sections"]:
                sections.append((subject.title(), feature_list([
                    "Selected tutorial and note samples", "Selected online practice tests",
                    "Review the published sample feedback",
                ])))
            steps = ["Choose a subject section", "Explore a published lesson or test",
                     "Compare subscriptions for full learning and assessment access"]
            notice = "Limited preview only. Samples do not include full-syllabus, subject-course or shared exam-assessment access."
            hubs = [r for r in catalog["courses"] if r["role"] == "hub" and r["exam"] == course["exam"] and r["language"] == course["language"] and r["delivery_profile"] == course["delivery_profile"]]
            sections.append(("Explore subscriptions", navigation(
                link("course", h, f'{h["duration_years"]}-year access | ' +
                     category_map[h["category_id"]]["name"])
                for h in hubs)))
        if role != "sample" and (features["offline_cbt"] or features["classroom"]):
            extras = []
            if features["offline_cbt"]:
                extras.append("Offline CBT: check dates and venue in your offering schedule")
            if features["classroom"] and role != "assessment":
                extras.append("Classroom sessions: check your location and timetable")
            sections.append(("Delivery schedule", feature_list(extras)))
        if role == "hub":
            notice = "50+ mocks is the planned collection. Access dates and published activities follow your confirmed subscription terms."
        files[course["description_file"]] = fragment(title, summary, sections, context, notice)
        getting_started = '<ol class="bosonance-catalog-steps">' + "".join(
            f"<li>{escape(step)}</li>" for step in steps) + "</ol>"
        files[course["general_file"]] = fragment(
            title, summary, [("Start here", getting_started), *sections], context, notice)
    return files


def resolve_files(files, catalog, mapping):
    if set(mapping) != {"courses", "categories"}:
        raise ValueError("Link mapping must contain courses and categories")
    expected = {"courses": {r["id"] for r in catalog["courses"]},
                "categories": {r["id"] for r in catalog["categories"]}}
    for kind, ids in expected.items():
        entries = mapping[kind]
        if not isinstance(entries, dict) or set(entries) != ids:
            raise ValueError(f"Link mapping must cover exactly the catalog {kind}")
        if any(type(value) is not int or value <= 0 for value in entries.values()) or len(set(entries.values())) != len(entries):
            raise ValueError(f"Link mapping requires distinct positive Moodle IDs for {kind}")
    resolved = {}
    for name, data in files.items():
        def replace(match):
            kind, identity = match.groups()
            numeric = mapping["courses" if kind == "course" else "categories"][identity]
            return f"/course/view.php?id={numeric}" if kind == "course" else f"/course/index.php?categoryid={numeric}"
        result = TOKEN.sub(replace, data.decode("utf-8"))
        if "{{" in result or "}}" in result:
            raise ValueError(f"Unresolved template token in {name}")
        resolved[name] = result.encode("utf-8")
    return resolved


def write_files(root, files, overwrite=False):
    expected_paths = [root / name for name in files]
    if len(set(expected_paths)) != len(expected_paths):
        raise ValueError("Duplicate output paths")
    for path in expected_paths:
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError(f"Output escapes root or is a symlink: {path}")
        if path.exists() and not overwrite:
            raise FileExistsError(f"Output exists: {path}")
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build local course/category shells; never connects to Moodle.")
    parser.add_argument("--site-root", type=Path, default=SITE)
    parser.add_argument("--output-root", type=Path, required=True, help="New output directory; existing files are never overwritten.")
    parser.add_argument("--moodle-map", type=Path, help="Reviewed local mapping of catalog IDs to Moodle numeric IDs for resolved HTML.")
    args = parser.parse_args(argv)
    config = read_config(args.site_root / CONFIG)
    catalog = make_catalog(config)
    files = render_files(catalog)
    if args.moodle_map:
        files = resolve_files(files, catalog, read_json(args.moodle_map))
    catalog["config_sha256"] = digest((args.site_root / CONFIG).read_bytes())
    catalog["html_sha256"] = {name: digest(data) for name, data in files.items()}
    files[CATALOG.as_posix()] = json_bytes(catalog)
    write_files(args.output_root, files)
    print(f"Created {len(catalog['categories'])} categories and {len(catalog['courses'])} course HTML pairs in {args.output_root}")
    print("Local shells only. Tutorial/test imports, General-section uploads, enrolments and Moodle provisioning are not performed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Catalog build failed: {exc}", file=sys.stderr)
        sys.exit(1)
