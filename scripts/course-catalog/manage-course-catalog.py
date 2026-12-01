"""Preview-bound catalog provisioning. This command never imports question content."""

import argparse
from contextlib import contextmanager
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sys


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / filename)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inspection = load_module("catalog_inspection", "inspect-course-catalog.py")
builder = inspection.builder
transport = load_module("catalog_transport", "../course-lifecycle-manager/moodle-course-transport.py")
workflow = load_module("catalog_journal", "../course-lifecycle-manager/course-workflow.py")


def snapshot(root):
    report = inspection.inspect_snapshot(root)
    catalog = builder.read_json(root / builder.CATALOG)
    return catalog, report


def inventory_mapping(catalog, inventory):
    if not isinstance(inventory, dict) or set(inventory) != {"categories", "courses"}:
        raise ValueError("Invalid Moodle catalog inventory")
    mapping = {"courses": {}, "categories": {}}
    for kind in mapping:
        seen = set()
        for item in inventory[kind]:
            if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in seen:
                raise ValueError(f"Invalid or duplicate Moodle {kind} ID")
            seen.add(item["id"])
        for record in catalog[kind]:
            candidates = [r for r in inventory[kind] if r.get("idnumber") == record["idnumber"]]
            if len(candidates) > 1:
                raise ValueError(f"Ambiguous catalog idnumber: {record['idnumber']}")
            if candidates:
                mapping[kind][record["id"]] = candidates[0]["id"]
    return mapping


def operation(catalog, root, inventory, stage, target):
    mapping = inventory_mapping(catalog, inventory)
    categories = {r["id"]: r for r in catalog["categories"]}
    courses = {r["id"]: r for r in catalog["courses"]}
    if stage == "links":
        if target not in courses or courses[target]["role"] != "hub":
            raise ValueError("Link target must identify a subscription hub")
        raise ValueError("Select an exact link using hub-id/target-id")
    record = categories.get(target) or courses.get(target)
    if record is None:
        raise ValueError("Unknown catalog target")
    is_category = target in categories
    fields = {
        "kind": "category" if is_category else "course",
        "identity": record["id"], "idnumber": record["idnumber"],
    }
    if stage not in {"shells", "html"}:
        raise ValueError("Unsupported catalog stage")
    rendered = None
    if stage == "html":
        paths = [record["description_file"]]
        if not is_category:
            paths.append(record["general_file"])
        generated = builder.render_files(catalog, available=mapping)
        selected = {path: generated[path] for path in paths}
        references = {"courses": set(), "categories": set()}
        for data in selected.values():
            for kind, identity in builder.TOKEN.findall(data.decode("utf-8")):
                references["courses" if kind == "course" else "categories"].add(identity)
        scoped_catalog = {}
        scoped_mapping = {}
        for kind, identities in references.items():
            missing = identities - mapping[kind].keys()
            if missing:
                raise ValueError(f"Unprovisioned {kind} referenced by target HTML: {', '.join(sorted(missing))}")
            scoped_catalog[kind] = [item for item in catalog[kind] if item["id"] in identities]
            scoped_mapping[kind] = {identity: mapping[kind][identity] for identity in identities}
        rendered = builder.resolve_files(selected, scoped_catalog, scoped_mapping)
    if is_category:
        parent = record["parent_id"]
        if parent is not None and parent not in mapping["categories"]:
            raise ValueError("Provision and inspect the parent category first")
        fields.update(name=record["name"],
                      parentid=mapping["categories"].get(parent, 0),
                      description=(rendered[record["description_file"]].decode() if rendered else ""))
    else:
        category = record["category_id"]
        if category not in mapping["categories"]:
            raise ValueError("Provision and inspect the course category first")
        fields.update(shortname=record["shortname"], fullname=record["fullname"],
                      categoryid=mapping["categories"][category], role=record["role"],
                      exam=record["exam"], language=record["language"],
                      deliveryprofile=record["delivery_profile"],
                      sourceset=record.get("source_set", ""),
                      curriculumclass=record.get("curriculum_class"),
                      subject=record.get("subject", ""),
                      summary=(rendered[record["description_file"]].decode() if rendered else ""),
                      general=(rendered[record["general_file"]].decode() if rendered else ""))
    if stage == "shells":
        kind = "categories" if is_category else "courses"
        if target in mapping[kind]:
            raise ValueError("Shell already exists; use the HTML stage for reviewed updates")
    elif target not in mapping["categories" if is_category else "courses"]:
        raise ValueError("Provision the shell before updating HTML")
    return fields


def link_operation(catalog, inventory, source, target):
    if not any(e["source_course_id"] == source and e["target_course_id"] == target
               for e in catalog["enrolment_links"]):
        raise ValueError("Relationship is not an allowed catalog enrolment link")
    mapping = inventory_mapping(catalog, inventory)["courses"]
    if source not in mapping or target not in mapping:
        raise ValueError("Provision both linked courses first")
    return {"kind": "link", "sourceid": mapping[source], "targetid": mapping[target]}


def validate_result(result, dryrun):
    expected = {"dryrun", "planhash", "action", "objectid", "state"}
    if (not isinstance(result, dict) or set(result) != expected
            or result["dryrun"] is not dryrun
            or not isinstance(result["planhash"], str) or not re.fullmatch(r"[a-f0-9]{64}", result["planhash"])
            or result["action"] not in {"create", "update", "keep"}
            or type(result["objectid"]) is not int or result["objectid"] < 0
            or (result["action"] != "create" and result["objectid"] <= 0)
            or (not dryrun and result["objectid"] <= 0)
            or not isinstance(result["state"], str)):
        raise ValueError("Invalid catalog operation response")
    if not isinstance(json.loads(result["state"]), dict):
        raise ValueError("Invalid catalog operation state")
    return result


def request(client, payload, dryrun=True, expectedhash=""):
    return validate_result(client.call(
        "catalog_operation", payload=json.dumps(payload, sort_keys=True),
        dryrun=dryrun, expectedhash=expectedhash), dryrun)


def review(root, url, client, stage, target, link_target=None):
    catalog, report = snapshot(root)
    inventory = client.call("list_catalog")
    return make_review(root, url, client, catalog, report, inventory, stage, target, link_target)


def make_review(root, url, client, catalog, report, inventory, stage, target, link_target=None):
    payload = (link_operation(catalog, inventory, target, link_target)
               if stage == "links" else operation(catalog, root, inventory, stage, target))
    preview = request(client, payload)
    return {
        "schema_version": 1, "document_type": "bosonance-catalog-operation-review",
        "url": url.rstrip("/"), "site_root": str(root.resolve()),
        "catalog_sha256": report["catalog_sha256"], "stage": stage,
        "target": target, "link_target": link_target,
        "payload": payload, "preview": preview,
    }


def next_review(root, url, client, stage):
    catalog, report = snapshot(root)
    inventory = client.call("list_catalog")
    mapping = inventory_mapping(catalog, inventory)
    if stage == "shells":
        for kind in ("categories", "courses"):
            for record in catalog[kind]:
                if record["id"] in mapping[kind]:
                    continue
                if kind == "categories":
                    parent = record["parent_id"]
                    if parent is not None and parent not in mapping["categories"]:
                        continue
                return make_review(root, url, client, catalog, report, inventory, stage, record["id"])
    elif stage == "html":
        for record in catalog["categories"] + catalog["courses"]:
            candidate = make_review(root, url, client, catalog, report, inventory, stage, record["id"])
            if candidate["preview"]["action"] != "keep":
                return candidate
    elif stage == "links":
        for edge in catalog["enrolment_links"]:
            candidate = make_review(root, url, client, catalog, report, inventory, stage,
                                    edge["source_course_id"], edge["target_course_id"])
            if candidate["preview"]["action"] != "keep":
                return candidate
    else:
        raise ValueError("Unsupported catalog stage")
    return {
        "schema_version": 1, "document_type": "bosonance-catalog-stage-verification",
        "url": url.rstrip("/"), "catalog_sha256": report["catalog_sha256"],
        "stage": stage, "stage_verified": True, "content_ready": False,
    }


@contextmanager
def locked_journal(path, allow_uncertain=False):
    if path.is_symlink():
        raise ValueError("Journal must not be a symlink")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    workflow.sync_directory(path.parent)
    with os.fdopen(fd, "r+", encoding="utf-8") as stream:
        if os.fstat(stream.fileno()).st_mode & 0o077:
            raise ValueError("Journal must be private (mode 0600)")
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records = [json.loads(line) for line in stream if line.strip()]
        pending = set()
        for entry in records:
            if entry["event"] == "pending":
                pending.add(entry["review_sha256"])
            elif entry["event"] == "completed":
                pending.discard(entry["review_sha256"])
        if pending and not allow_uncertain:
            raise ValueError("Journal has uncertain writes; inspect Moodle and reconcile the journal before further apply")
        yield stream, records


def append(stream, event):
    stream.seek(0, os.SEEK_END)
    stream.write(json.dumps(event, sort_keys=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def apply_review(review_data, review_hash, url, client, journal):
    if (review_data.get("document_type") != "bosonance-catalog-operation-review"
            or review_data.get("schema_version") != 1
            or review_data["url"] != url.rstrip("/")):
        raise ValueError("Review does not match this site or schema")
    with locked_journal(journal) as (stream, records):
        if any(e["event"] == "completed" and e["review_sha256"] == review_hash for e in records):
            raise ValueError("Review was already applied; inspect state and generate a new review")
        current = review(Path(review_data["site_root"]), url, client,
                         review_data["stage"], review_data["target"], review_data["link_target"])
        if current != review_data:
            raise ValueError("Reviewed catalog, target state or payload changed; generate a new preview")
        append(stream, {"event": "pending", "review_sha256": review_hash,
                        "url": url.rstrip("/"), "target": review_data["target"]})
        result = request(client, review_data["payload"], False, review_data["preview"]["planhash"])
        if result["planhash"] != review_data["preview"]["planhash"]:
            raise ValueError("Apply response does not match reviewed preview; write outcome is uncertain")
        verified = request(client, review_data["payload"])
        if verified["action"] != "keep" or verified["objectid"] != result["objectid"]:
            raise ValueError("Post-write verification failed; write outcome requires inspection")
        append(stream, {"event": "completed", "review_sha256": review_hash,
                        "objectid": result["objectid"], "verified_planhash": verified["planhash"]})
        return result


def recover_review(review_data, review_hash, url, client, journal):
    if (review_data.get("document_type") != "bosonance-catalog-operation-review"
            or review_data.get("schema_version") != 1
            or review_data["url"] != url.rstrip("/")):
        raise ValueError("Review does not match this site or schema")
    _, report = snapshot(Path(review_data["site_root"]))
    if report["catalog_sha256"] != review_data["catalog_sha256"]:
        raise ValueError("Catalog changed since the uncertain write")
    with locked_journal(journal, allow_uncertain=True) as (stream, records):
        matching = [e for e in records if e["review_sha256"] == review_hash]
        if not matching or matching[-1]["event"] != "pending":
            raise ValueError("Review has no uncertain write to reconcile")
        observed = request(client, review_data["payload"])
        if observed["action"] != "keep":
            raise ValueError("Desired state is not verified; no operation was replayed. Inspect Moodle before retrying.")
        append(stream, {"event": "completed", "review_sha256": review_hash,
                        "objectid": observed["objectid"], "verified_planhash": observed["planhash"],
                        "recovered_by_inspection": True})
        return observed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--site-root", type=Path, default=builder.SITE)
    parser.add_argument("--timeout", type=int, default=180)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--output", type=Path, required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("--stage", choices=("shells", "html", "links"), required=True)
    preview.add_argument("--target", required=True)
    preview.add_argument("--link-target")
    preview.add_argument("--output", type=Path, required=True)
    next = commands.add_parser("next", help="Review the next missing/differing operation in one stage")
    next.add_argument("--stage", choices=("shells", "html", "links"), required=True)
    next.add_argument("--output", type=Path, required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--review", type=Path, required=True)
    apply.add_argument("--review-sha256", required=True)
    apply.add_argument("--journal", type=Path, required=True)
    apply.add_argument("--backup-confirmed", action="store_true", required=True)
    apply.add_argument("--exclusive-window-confirmed", action="store_true", required=True)
    recover = commands.add_parser("recover")
    recover.add_argument("--review", type=Path, required=True)
    recover.add_argument("--review-sha256", required=True)
    recover.add_argument("--journal", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    client = transport.MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
    if args.command == "next":
        data = next_review(args.site_root, args.url, client, args.stage)
    elif args.command == "preview":
        if (args.stage == "links") != bool(args.link_target):
            raise ValueError("--link-target is required only for the links stage")
        data = review(args.site_root, args.url, client, args.stage, args.target, args.link_target)
    elif args.command in {"apply", "recover"}:
        if args.command == "apply":
            transport.require_remote_write_allowed(args.url)
        content = args.review.read_bytes()
        if builder.digest(content) != args.review_sha256:
            raise ValueError("Reviewed file hash changed")
        handler = apply_review if args.command == "apply" else recover_review
        result = handler(json.loads(content), args.review_sha256, args.url, client, args.journal)
        print(json.dumps(result, indent=2))
        return
    else:
        catalog, report = snapshot(args.site_root)
        inventory = client.call("list_catalog")
        mapping = inventory_mapping(catalog, inventory)
        data = {
            "schema_version": 1, "catalog_sha256": report["catalog_sha256"],
            "url": args.url.rstrip("/"), "mapping": mapping,
            "missing_categories": [r["id"] for r in catalog["categories"] if r["id"] not in mapping["categories"]],
            "missing_courses": [r["id"] for r in catalog["courses"] if r["id"] not in mapping["courses"]],
            "content_ready": False, "content_blockers": report["blockers"],
        }
        if args.command == "verify":
            if data["missing_categories"] or data["missing_courses"]:
                raise ValueError("Catalog shells are missing; complete reviewed shell provisioning first")
            checks = []
            for record in catalog["categories"] + catalog["courses"]:
                payload = operation(catalog, args.site_root, inventory, "html", record["id"])
                response = request(client, payload)
                if response["action"] != "keep":
                    raise ValueError(f"Metadata/HTML verification mismatch: {record['id']}")
                checks.append(record["id"])
            for edge in catalog["enrolment_links"]:
                payload = link_operation(catalog, inventory, edge["source_course_id"], edge["target_course_id"])
                if request(client, payload)["action"] != "keep":
                    raise ValueError(f"Missing enrolment relationship: {edge}")
            data.update(metadata_and_links_verified=True, verified_entities=checks)
    workflow.write_json(args.output, data)
    print(f"Wrote {args.output}. Shells/metadata only; imported content and access expiry are not certified.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, transport.ApiError) as exc:
        print(f"Catalog operation failed: {exc}", file=sys.stderr)
        sys.exit(1)
