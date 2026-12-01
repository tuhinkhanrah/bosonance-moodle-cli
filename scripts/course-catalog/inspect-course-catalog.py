"""Offline integrity inspection of the generated catalog; never contacts Moodle."""

import argparse
from collections import Counter
import importlib.util
import json
from pathlib import Path
import sys


SPEC = importlib.util.spec_from_file_location(
    "course_catalog_builder", Path(__file__).with_name("build-course-catalog.py"))
if SPEC is None or SPEC.loader is None:
    raise ImportError("Cannot load catalog builder")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def inspect_snapshot(root):
    root = root.resolve()
    config_path = root / builder.CONFIG
    config_data = config_path.read_bytes()
    config = builder.read_config(config_path)
    catalog = builder.read_json(root / builder.CATALOG)
    expected = builder.make_catalog(config)
    if set(catalog) != set(expected) | {"config_sha256", "html_sha256"}:
        raise ValueError("Unexpected or missing catalog fields")
    if any(catalog[key] != value for key, value in expected.items()):
        raise ValueError("Catalog differs from the configuration-generated catalog")
    if catalog["config_sha256"] != builder.digest(config_data):
        raise ValueError("Catalog configuration hash mismatch")

    rendered = builder.render_files(expected)
    manifest = catalog["html_sha256"]
    if not isinstance(manifest, dict) or set(manifest) != set(rendered):
        raise ValueError("HTML manifest does not exactly cover catalog files")
    for name, generated in rendered.items():
        path = root / name
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError(f"Missing or unsafe HTML path: {name}")
        data = path.read_bytes()
        if manifest[name] != builder.digest(data) or data != generated:
            raise ValueError(f"HTML differs from generated catalog or manifest: {name}")

    blockers = [
        {"course_id": course["id"], "role": course["role"], "reason": course["content_status"]}
        for course in expected["courses"] if course["role"] != "hub"
    ]
    return {
        "schema_version": 1,
        "document_type": "bosonance-course-catalog-inspection",
        "catalog_sha256": builder.digest((root / builder.CATALOG).read_bytes()),
        "config_sha256": builder.digest(config_data),
        "category_count": len(expected["categories"]),
        "course_counts": dict(sorted(Counter(c["role"] for c in expected["courses"]).items())),
        "enrolment_link_count": len(expected["enrolment_links"]),
        "content_ready": False,
        "blockers": blockers,
        "limitations": [
            "Shell inspection does not inspect or provision Moodle.",
            "Subject content, assessment inventory and sample assets require separately reviewed imports.",
            "Enrolment links, expiry, access controls and learner readiness are not verified.",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-root", type=Path, default=builder.SITE)
    args = parser.parse_args(argv)
    print(json.dumps(inspect_snapshot(args.site_root), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Catalog inspection failed: {exc}", file=sys.stderr)
        sys.exit(1)
