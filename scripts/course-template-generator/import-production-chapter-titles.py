"""Import reviewed production course structures as title-only chapter placeholders."""

import argparse
import json
from pathlib import Path
import re
import sys
import unicodedata

import yaml


COURSES = {
    ("jee-main", 11): (5, 20, 21),
    ("jee-main", 12): (6, 22, 23),
    ("jee-advanced", 11): (8, 26),
    ("jee-advanced", 12): (9, 27),
    ("wbjee", 11): (11, 29),
    ("wbjee", 12): (12, 30),
}
SHORTNAMES = {"jee-main": "JM", "jee-advanced": "JA", "wbjee": "WBJEE"}
SUBJECTS = ("Physics", "Chemistry", "Mathematics")


def chapter_titles(course):
    sections = course["contents"]
    by_id = {section["id"]: section for section in sections}
    if len(by_id) != len(sections):
        raise ValueError("Duplicate section IDs")
    subjects = {}
    seen_children = set()
    for subject in SUBJECTS:
        parents = [section for section in sections
                   if section["name"] == subject and not section.get("component")]
        if len(parents) != 1:
            raise ValueError(f"Expected one top-level {subject} section")
        titles = []
        for module in parents[0]["modules"]:
            if module["modname"] != "subsection":
                raise ValueError(f"Unexpected activity under {subject}: {module['modname']}")
            custom = json.loads(module["customdata"])
            child = by_id.get(int(custom["sectionid"]))
            if (not child or child["id"] in seen_children
                    or child.get("component") != "mod_subsection"
                    or child.get("itemid") != module["instance"]
                    or child["name"] != module["name"]
                    or not isinstance(child["name"], str) or not child["name"].strip()):
                raise ValueError(f"Invalid chapter subsection under {subject}")
            seen_children.add(child["id"])
            titles.append(child["name"])
        if not titles:
            raise ValueError(f"No chapters found under {subject}")
        subjects[subject] = titles
    return subjects


def slug(title):
    normalized = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    value = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not value:
        raise ValueError(f"Cannot create chapter key for {title!r}")
    return value


def build_files(snapshot, source_root):
    files = {}
    counts = {}
    for (exam, level), ids in COURSES.items():
        expected = f"{SHORTNAMES[exam]}-C{level}-OTS-"
        variants = []
        for course_id in ids:
            course = snapshot[str(course_id)]
            metadata = course["course"]
            if metadata["id"] != course_id or not metadata["shortname"].startswith(expected):
                raise ValueError(f"Unexpected identity for production course {course_id}")
            variants.append(chapter_titles(course))
        if any(variant != variants[0] for variant in variants[1:]):
            raise ValueError(f"Chapter titles or ordering differ between {exam} Class {level} variants")
        counts[(exam, level)] = sum(map(len, variants[0].values()))
        for subject, titles in variants[0].items():
            for order, title in enumerate(titles, 1):
                key = slug(title)
                path = source_root / exam / f"class{level}" / subject.lower() / f"{key}.yaml"
                if path in files:
                    raise ValueError(f"Duplicate chapter key: {path}")
                files[path] = {
                    "schema_version": 1, "document_type": "chapter-syllabus", "id": key,
                    "title": title, "order": order, "placeholder": True, "topics": [],
                    "exclusions": [
                        "Production course chapter title only; topics and official syllabus coverage require review.",
                    ],
                }
    return files, counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path, help="Private JSON course-structure snapshot")
    parser.add_argument("--source-root", required=True, type=Path, help="Existing chapter source repository")
    args = parser.parse_args(argv)
    try:
        if not args.source_root.is_dir():
            raise ValueError("Source root must be an existing directory")
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        files, counts = build_files(snapshot, args.source_root)
        existing = [path for path in files if path.exists()]
        if existing:
            raise ValueError(f"Refusing to overwrite existing source: {existing[0]}")
        for path, data in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(data, stream, sort_keys=False, allow_unicode=True)
        for (exam, level), count in counts.items():
            print(f"{exam} Class {level}: {count} chapter placeholders")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
