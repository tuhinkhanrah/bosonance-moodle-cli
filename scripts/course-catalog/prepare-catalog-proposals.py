"""Prepare role-specific proposals without discarding reviewed legacy content."""

import argparse
import copy
import importlib.util
import json
from pathlib import Path
import sys

import yaml


SPEC = importlib.util.spec_from_file_location(
    "catalog_builder", Path(__file__).with_name("build-course-catalog.py"))
if SPEC is None or SPEC.loader is None:
    raise ImportError("Cannot load catalog builder")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
ROLES = {"subject": "subjects", "hub": "exam-hubs",
         "assessment": "assessments", "sample": "free-samples"}


def load_sources(root):
    sources = {}
    for path in sorted((root / "course-templates/legacy/online-test-series").glob("*.yaml")):
        data = path.read_bytes()
        proposal = yaml.load(data, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        course = proposal["course"]
        key = (course["exam"], course["class"], tuple(course["languages"]), course["source_set"])
        preferred = sources.get(key)
        if preferred is not None and not path.name.endswith(".review.yaml"):
            continue
        sources[key] = (path, data, proposal)
    return sources


def prepare(root):
    catalog = builder.read_json(root / builder.CATALOG)
    builder.validate_catalog(catalog)
    sources = load_sources(root)
    proposals = []
    for course in catalog["courses"]:
        proposal = {
            "schema_version": 1, "document_type": "bosonance-role-content-proposal",
            "status": "review-required", "course": copy.deepcopy(course),
            "sources": [], "sections": [], "issues": [],
        }
        role = course["role"]
        if role == "subject":
            key = (course["exam"], course["curriculum_class"],
                   tuple(course["languages"]), course["source_set"])
            source = sources.get(key)
            if source is None:
                proposal["issues"].append("missing-legacy-subject-proposal")
            else:
                path, data, legacy = source
                matches = [s for s in legacy["subjects"] if s["id"] == course["subject"]]
                if len(matches) != 1:
                    raise ValueError(f"{path}: expected exactly one matching subject")
                proposal["sources"].append({
                    "path": path.relative_to(root).as_posix(), "sha256": builder.digest(data),
                    "legacy_course_id": legacy["course"]["id"],
                })
                proposal["sections"] = copy.deepcopy(matches)
                proposal["issues"].extend(legacy.get("issues", []))
                proposal["issues"].append("source-assets-require-fresh-inspection")
                if any(c.get("placeholder") or c.get("status") != "ready"
                       for c in matches[0].get("chapters", [])):
                    proposal["issues"].append("source-chapters-incomplete-or-unreviewed")
        elif role == "hub":
            proposal["sections"] = [
                {"id": "class11", "title": "Class 11 Subject Learning",
                 "course_ids": [identity for identity in course["subject_course_ids"]
                                if "-class11-" in identity]},
                {"id": "class12", "title": "Class 12 Subject Learning",
                 "course_ids": [identity for identity in course["subject_course_ids"]
                                if "-class12-" in identity]},
                {"id": "exam-assessments", "title": "Exam Assessments",
                 "course_ids": [course["assessment_course_id"]]},
            ]
        elif role == "assessment":
            proposal["sections"] = [
                {"id": "full-length-mocks", "title": "Full Length Mock Tests", "papers": []},
                {"id": "previous-year-papers", "title": "Previous Year Papers", "papers": []},
            ]
            for key, (path, data, legacy) in sources.items():
                if key[0] != course["exam"] or key[1] != 12 or key[2] != tuple(course["languages"]):
                    continue
                proposal["sources"].append({
                    "path": path.relative_to(root).as_posix(), "sha256": builder.digest(data),
                    "legacy_course_id": legacy["course"]["id"],
                })
                for assessment in legacy.get("assessments", []):
                    kind = assessment["kind"]
                    target = next((s for s in proposal["sections"]
                                   if s["id"] == {"full-length-mocks": "full-length-mocks",
                                                  "previous-year-mocks": "previous-year-papers"}.get(kind)), None)
                    if target is not None:
                        target["papers"].extend(copy.deepcopy(assessment.get("files", [])))
            proposal["issues"].append("paper-inventory-requires-fresh-inspection")
        else:
            proposal["sections"] = [
                {"id": subject, "title": subject.title(), "selected_assets": []}
                for subject in course["subject_sections"]
            ]
            proposal["issues"].append("sample-assets-not-selected")
        proposal["catalog_sha256"] = builder.digest((root / builder.CATALOG).read_bytes())
        proposals.append(proposal)
    return proposals


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-root", type=Path, default=builder.SITE)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args(argv)
    proposals = prepare(args.site_root)
    files = {
        f"course-templates/proposals/{ROLES[p['course']['role']]}/{p['course']['shortname']}.json":
        builder.json_bytes(p) for p in proposals
    }
    builder.write_files(args.output_root, files)
    print(f"Prepared {len(proposals)} role proposals. Source content is preserved, not reclassified or imported.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Proposal preparation failed: {exc}", file=sys.stderr)
        sys.exit(1)
