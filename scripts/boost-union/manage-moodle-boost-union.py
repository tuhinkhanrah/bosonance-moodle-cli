"""Inspect and manage Boost Union through its guarded Moodle web services."""

import argparse
import base64
import binascii
import hashlib
import importlib.util
import json
import mimetypes
import os
from pathlib import Path
import re
import sys


def load_module(name, relative):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / relative)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {relative}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules[name] = module
    return module


transport = load_module("moodle_transport", "../shared/moodle-transport.py")
policy = load_module("boost_union_write_policy", "../course-lifecycle-manager/moodle-course-transport.py")
ApiError = transport.ApiError
NAME = re.compile(r"theme_boost_union/[a-zA-Z0-9_]+\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
RESOURCES = ("menus", "menuitems", "flavours", "snippets", "recommendations")


class MoodleClient(transport.MoodleClient):
    function_prefix = "local_bosonanceboostunion_"

    def __init__(self, base_url, token, timeout=60):
        super().__init__(base_url, token, timeout)
        try:
            policy.urlsplit(base_url).port
        except ValueError:
            raise ApiError("Invalid Moodle URL port") from None
        if timeout <= 0:
            raise ApiError("Timeout must be greater than zero")

    def require_write(self):
        try:
            policy.require_remote_write_allowed(self.base)
        except policy.ApiError as exc:
            raise ApiError(str(exc)) from None

    def call(self, function, **parameters):
        allowed = {
            "get_catalog": {"offset", "limit"},
            "configure": {"payload", "dryrun", "expectedhash", "backupconfirmed"},
            "export_settings": {"namesjson"},
            "get_resources": {"resource", "offset", "limit"},
            "manage_resource": {"payload", "dryrun", "expectedhash", "backupconfirmed"},
        }
        if function not in allowed or parameters.keys() - allowed[function]:
            raise ApiError("Unsupported Boost Union function or parameter")
        if function in {"configure", "manage_resource"} and parameters.get("dryrun", True) is not True:
            self.require_write()
        try:
            return super().call(function, **parameters)
        except ApiError as exc:
            if function in {"configure", "manage_resource"} and parameters.get("dryrun", True) is not True and exc.errorcode is None:
                raise ApiError(f"Apply outcome may be unknown; inspect Moodle before retrying: {exc}") from None
            raise

    def upload_draft(self, filename, content, **kwargs):
        self.require_write()
        itemid = super().upload_draft(filename, content, **kwargs)
        if kwargs.get("itemid", 0) and itemid != kwargs["itemid"]:
            raise ApiError("upload: draft item ID changed unexpectedly; inspect your draft files")
        return itemid


def decode(value, label):
    try:
        return json.loads(value, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, TypeError, RecursionError):
        raise ApiError(f"{label}: invalid JSON or duplicate object keys") from None


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError("Non-finite JSON number")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def read_json(path):
    try:
        return decode(path.read_text(encoding="utf-8-sig"), str(path))
    except (OSError, UnicodeError) as exc:
        raise ApiError(f"Cannot read JSON file {path}: {exc.strerror if isinstance(exc, OSError) else 'invalid UTF-8'}") from None


def write_json(path, value):
    content = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path is None:
        print(content, end="")
        return
    try:
        with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
            stream.write(content)
    except OSError as exc:
        raise ApiError(f"Cannot create output file {path}: {exc.strerror}") from None


def validate_patch(patch):
    if (not isinstance(patch, dict) or set(patch) != {"settings"}
            or not isinstance(patch["settings"], list) or not 1 <= len(patch["settings"]) <= 1000):
        raise ApiError("Patch must contain only a settings list with 1 to 1000 changes")
    seen = set()
    for item in patch["settings"]:
        if (not isinstance(item, dict) or "name" not in item
                or item.keys() - {"name", "value", "action", "courseoverride"}
                or not isinstance(item["name"], str) or not NAME.fullmatch(item["name"])
                or item["name"] in seen
                or item.get("action", "set") not in ("set", "reset", "clear")
                or (item.get("action", "set") == "set" and "value" not in item)
                or (item.get("action", "set") != "set" and ("value" in item or "courseoverride" in item))
                or ("courseoverride" in item and type(item["courseoverride"]) is not bool)):
            raise ApiError("Invalid, duplicate or out-of-scope setting or courseoverride flag")
        seen.add(item["name"])
    try:
        size = len(encode(patch).encode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise ApiError("Patch cannot be encoded as valid UTF-8 JSON") from None
    if size > 1048576:
        raise ApiError("Patch exceeds the server's 1 MiB limit")
    return patch


def get_catalog(client, page_size=100):
    settings, seen = [], set()
    metadata = None
    while True:
        response = client.call("get_catalog", offset=len(settings), limit=page_size)
        if not isinstance(response, dict) or not isinstance(response.get("json"), str):
            raise ApiError("Invalid catalog response envelope")
        page = decode(response["json"], "catalog")
        if (not isinstance(page, dict)
                or set(page) != {"themeversion", "enablewrites", "total", "pages", "settings"}
                or type(page["total"]) is not int or page["total"] < 0
                or type(page["themeversion"]) is not int or type(page["enablewrites"]) is not bool
                or not isinstance(page["settings"], list) or len(page["settings"]) > page_size
                or not isinstance(page["pages"], list)):
            raise ApiError("Invalid catalog metadata")
        current = {key: value for key, value in page.items() if key != "settings"}
        if metadata is not None and current != metadata:
            raise ApiError("Catalog changed during pagination; run again")
        metadata = current
        for item in page["pages"]:
            if (not isinstance(item, dict) or not {"name", "label", "url", "kind"} <= item.keys()
                    or not all(isinstance(item[key], str) for key in ("name", "label", "url", "kind"))):
                raise ApiError("Invalid native manager page")
        for item in page["settings"]:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or not NAME.fullmatch(item["name"]) or item["name"] in seen
                    or not {"value", "label", "input", "page", "apiwritable", "readonly"} <= item.keys()
                    or type(item["apiwritable"]) is not bool or type(item["readonly"]) is not bool
                    or not all(isinstance(item[key], str) for key in ("label", "input", "page"))):
                raise ApiError("Invalid or duplicate setting metadata")
            seen.add(item["name"])
            settings.append(item)
        if len(settings) > page["total"] or (not page["settings"] and len(settings) < page["total"]):
            raise ApiError("Catalog pagination is incomplete or inconsistent")
        if len(settings) == page["total"]:
            return {**metadata, "settings": settings}


def configure(client, patch, dryrun=True, expectedhash="", backupconfirmed=False):
    patch = validate_patch(patch)
    result = client.call("configure", payload=encode(patch), dryrun=dryrun,
                         expectedhash=expectedhash, backupconfirmed=backupconfirmed)
    if (not isinstance(result, dict) or set(result) != {"dryrun", "planhash", "changesjson"}
            or result["dryrun"] is not dryrun or not isinstance(result["planhash"], str)
            or not HASH.fullmatch(result["planhash"]) or not isinstance(result["changesjson"], str)):
        raise ApiError("Invalid configure response; if applying, inspect Moodle before retrying")
    changes = decode(result["changesjson"], "changes")
    expected = {item["name"]: item for item in patch["settings"]}
    if not isinstance(changes, dict) or changes.keys() != expected.keys():
        raise ApiError("Response changes do not match the requested patch; inspect Moodle")
    for name, change in changes.items():
        if (not isinstance(change, dict) or not {"before", "after"} <= change.keys()
                or (expected[name].get("action", "set") == "set"
                    and (encode(change["after"]) != encode(expected[name]["value"]) or "action" in change))
                or (expected[name].get("action", "set") != "set"
                    and change.get("action") != expected[name]["action"])
                or (expected[name].get("action") == "clear" and change["after"] != "")
                or ("courseoverride" in expected[name]
                    and change.get("courseoverride") is not expected[name]["courseoverride"])
                or (not dryrun and "saved" not in change)):
            raise ApiError("Invalid change result; inspect Moodle before retrying")
    if not dryrun and result["planhash"] != expectedhash:
        raise ApiError("Apply response hash does not match the review; inspect Moodle")
    return {**result, "changes": changes}


def make_review(client, patch):
    return {
        "schema_version": 1, "document_type": "bosonance-boost-union-review",
        "url": client.base, "payload": validate_patch(patch),
        "payload_sha256": hashlib.sha256(encode(patch).encode("utf-8")).hexdigest(),
        "preview": configure(client, patch),
    }


def apply_review(client, review, backupconfirmed):
    if not backupconfirmed:
        raise ApiError("Apply requires --backup-confirmed")
    if (not isinstance(review, dict)
            or set(review) != {"schema_version", "document_type", "url", "payload", "payload_sha256", "preview"}
            or type(review["schema_version"]) is not int or review["schema_version"] != 1
            or review["document_type"] != "bosonance-boost-union-review"
            or review["url"] != client.base):
        raise ApiError("Invalid review or review belongs to a different Moodle URL")
    patch = validate_patch(review["payload"])
    preview = review["preview"]
    if (review["payload_sha256"] != hashlib.sha256(encode(patch).encode("utf-8")).hexdigest()
            or not isinstance(preview, dict) or preview.get("dryrun") is not True
            or not isinstance(preview.get("planhash"), str) or not HASH.fullmatch(preview["planhash"])):
        raise ApiError("Review payload or preview was modified; create a new preview")
    result = configure(client, patch, False, preview["planhash"], True)
    try:
        catalog = {item["name"]: item for item in get_catalog(client)["settings"]}
    except ApiError as exc:
        raise ApiError(f"Settings were saved but read-back failed; inspect Moodle before retrying: {exc}") from None
    for name, change in result["changes"].items():
        current = catalog.get(name)
        if (current is None or encode(current["value"]) != encode(change["saved"])
                or ("courseoverride" in change and current.get("courseoverride") is not change["courseoverride"])):
            raise ApiError("Settings were saved but read-back verification failed; inspect Moodle before retrying")
    return {**result, "verified": True}


def upload(client, paths, apply=False):
    files = []
    for path in paths:
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise ApiError(f"Cannot read upload {path}: {exc.strerror}") from None
        if path.name in {item["filename"] for item, _ in files}:
            raise ApiError("Upload filenames must be unique within a draft area")
        files.append(({"filename": path.name, "bytes": len(content),
                       "sha256": hashlib.sha256(content).hexdigest(),
                       "content_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream"}, content))
    draftid = 0
    if apply:
        for item, content in files:
            draftid = client.upload_draft(item["filename"], content, content_type=item["content_type"], itemid=draftid)
    return {"dryrun": not apply, "draftitemid": draftid, "files": [item for item, _ in files]}


def validate_backup(document, catalog=None, allow_subdirs=False):
    keys = {"schema_version", "document_type", "themeversion", "source_url", "settings", "excluded"}
    if (not isinstance(document, dict) or set(document) != keys
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or document["document_type"] != "bosonance-boost-union-settings-backup"
            or type(document["themeversion"]) is not int or not isinstance(document["source_url"], str)
            or not isinstance(document["settings"], list) or len(document["settings"]) > 1000
            or not isinstance(document["excluded"], list)):
        raise ApiError("Invalid settings backup document")
    if catalog is not None and document["themeversion"] != catalog["themeversion"]:
        raise ApiError("Backup theme version differs from the current theme version")
    available = {item["name"]: item for item in catalog["settings"]} if catalog is not None else None
    seen, total, decoded = set(), 0, {}
    for item in document["settings"]:
        if (not isinstance(item, dict) or not {"name", "value", "input"} <= item.keys()
                or item.keys() - {"name", "value", "input", "courseoverride", "files"}
                or not isinstance(item["name"], str) or not NAME.fullmatch(item["name"])
                or item["name"] in seen or not isinstance(item["input"], str)
                or ("courseoverride" in item and type(item["courseoverride"]) is not bool)):
            raise ApiError("Invalid or duplicate backup setting")
        name, kind, value = item["name"], item["input"], item["value"]
        seen.add(name)
        if available is not None:
            current = available.get(name)
            if (not current or not current["apiwritable"] or current["readonly"] or current["input"] != kind
                    or ("courseoverride" in item and "courseoverride" not in current)):
                raise ApiError(f"Unknown, unwritable or incompatible backup setting: {name}")
        if kind == "draft-item-id":
            if "files" not in item or not isinstance(item["files"], list) or not isinstance(value, str):
                raise ApiError(f"Invalid file backup: {name}")
            filenames, decoded[name] = set(), []
            for file in item["files"]:
                if (not isinstance(file, dict) or set(file) !=
                        {"filename", "filepath", "mimetype", "bytes", "sha256", "content_base64"}
                        or not isinstance(file["filename"], str) or not file["filename"]
                        or file["filename"] in {".", ".."} or file["filename"] in filenames
                        or any(c in file["filename"] for c in '/\\"')
                        or any(ord(c) < 32 or ord(c) == 127 for c in file["filename"])
                        or not isinstance(file["filepath"], str)
                        or not file["filepath"].startswith("/") or not file["filepath"].endswith("/")
                        or (not allow_subdirs and file["filepath"] != "/")
                        or not isinstance(file["mimetype"], str)
                        or not re.fullmatch(r"[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+", file["mimetype"])
                        or type(file["bytes"]) is not int or not 0 <= file["bytes"] <= 8388608
                        or not isinstance(file["sha256"], str) or not HASH.fullmatch(file["sha256"])
                        or not isinstance(file["content_base64"], str)
                        or len(file["content_base64"]) > 4 * ((8388608 + 2) // 3)):
                    raise ApiError(f"Invalid file metadata in backup: {name}")
                try:
                    content = base64.b64decode(file["content_base64"], validate=True)
                except (ValueError, binascii.Error):
                    raise ApiError(f"Invalid base64 in backup: {name}") from None
                total += len(content)
                if (len(content) != file["bytes"] or total > 33554432
                        or hashlib.sha256(content).hexdigest() != file["sha256"]):
                    raise ApiError(f"Invalid file length, total size or SHA256 in backup: {name}")
                filenames.add(file["filename"])
                decoded[name].append((file, content))
        elif ("files" in item or kind not in {"scalar", "choice-list", "choice-map", "timestamp"}
              or (kind == "scalar" and type(value) not in (str, int))
              or (kind == "timestamp" and (type(value) is not int or value < 0))
              or (kind == "choice-list" and (not isinstance(value, list)
                  or any(type(v) not in (str, int) for v in value)))
              or (kind == "choice-map" and (not isinstance(value, (dict, list))
                  or any(type(v) not in (str, int) or v not in (0, 1, "0", "1")
                         for v in (value.values() if isinstance(value, dict) else value))))):
            raise ApiError(f"Invalid backup value or input: {name}")
    excluded = set()
    by_name = {item["name"]: item for item in document["settings"]}
    for item in document["excluded"]:
        if (not isinstance(item, dict) or set(item) != {"name", "reason"}
                or not isinstance(item["name"], str) or not NAME.fullmatch(item["name"])
                or item["name"] in excluded or not isinstance(item["reason"], str)
                or (item["name"] in seen and
                    (item["reason"] != "courseoverride-readonly" or "courseoverride" in by_name[item["name"]]))):
            raise ApiError("Invalid or duplicate excluded backup setting")
        excluded.add(item["name"])
    return decoded


def export_backup(client, names):
    if len(names) > 1000 or len(set(names)) != len(names) or any(not NAME.fullmatch(n) for n in names):
        raise ApiError("Backup names must be unique theme setting names, at most 1000")
    response = client.call("export_settings", namesjson=encode(names))
    if not isinstance(response, dict) or set(response) != {"json"} or not isinstance(response["json"], str):
        raise ApiError("Invalid export response")
    document = decode(response["json"], "backup")
    validate_backup(document, allow_subdirs=True)
    if names and {i["name"] for i in document["settings"] + document["excluded"]} != set(names):
        raise ApiError("Export response does not match requested names")
    return document


def restore_review(client, document):
    catalog = get_catalog(client)
    files = validate_backup(document, catalog)
    if not document["settings"]:
        raise ApiError("Backup contains no settings to restore")
    # Validate the complete patch before creating any private drafts.
    template = []
    for item in document["settings"]:
        change = {"name": item["name"]}
        if item["input"] == "draft-item-id":
            change.update({"value": 9223372036854775807} if files[item["name"]] else {"action": "clear"})
        else:
            change["value"] = item["value"]
        if "courseoverride" in item:
            if change.get("action") == "clear":
                raise ApiError("Cannot clear a file and set courseoverride in one operation")
            change["courseoverride"] = item["courseoverride"]
        template.append(change)
    validate_patch({"settings": template})
    draftids = []
    uploading = False
    try:
        for change in template:
            if change["name"] not in files or not files[change["name"]]:
                continue
            draftid = 0
            for file, content in files[change["name"]]:
                uploading = True
                draftid = client.upload_draft(file["filename"], content, content_type=file["mimetype"], itemid=draftid)
                uploading = False
                if draftid not in draftids:
                    draftids.append(draftid)
            change["value"] = draftid
        review = make_review(client, {"settings": template})
    except ApiError as exc:
        if draftids or uploading:
            raise ApiError(f"Restore preview failed; private draft IDs to inspect (possibly orphaned): {draftids}; "
                           f"an interrupted upload may have created an unknown draft: {exc}") from None
        raise
    return review, draftids


def get_resources(client, resource, page_size=100):
    if resource not in RESOURCES or not 1 <= page_size <= 200:
        raise ApiError("Invalid resource or page size")
    items, metadata, seen = [], None, set()
    while True:
        response = client.call("get_resources", resource=resource, offset=len(items), limit=page_size)
        if not isinstance(response, dict) or set(response) != {"json"} or not isinstance(response["json"], str):
            raise ApiError("Invalid resources response envelope")
        page = decode(response["json"], "resources")
        if (not isinstance(page, dict) or set(page) != {"resource", "total", "items", "schema"}
                or page["resource"] != resource or type(page["total"]) is not int or page["total"] < 0
                or not isinstance(page["items"], list) or len(page["items"]) > page_size
                or not isinstance(page["schema"], dict)):
            raise ApiError("Invalid resources page")
        current = {key: value for key, value in page.items() if key != "items"}
        if metadata is not None and metadata != current:
            raise ApiError("Resource inventory changed during pagination")
        metadata = current
        for item in page["items"]:
            if (not isinstance(item, dict) or type(item.get("id")) not in (str, int)
                    or (isinstance(item["id"], str) and not item["id"].strip())
                    or (type(item["id"]) is int and item["id"] <= 0)
                    or str(item["id"]) in seen):
                raise ApiError("Invalid, missing or duplicate resource identity")
            seen.add(str(item["id"]))
        items.extend(page["items"])
        if len(items) > page["total"] or (not page["items"] and len(items) < page["total"]):
            raise ApiError("Resource pagination is incomplete")
        if len(items) == page["total"]:
            return {**metadata, "items": items}


def validate_resource_patch(patch):
    if (not isinstance(patch, dict) or not {"resource", "action", "id", "fields"} <= patch.keys()
            or patch["resource"] not in RESOURCES or not isinstance(patch["action"], str)
            or not patch["action"] or type(patch["id"]) is not int or patch["id"] < 0
            or not isinstance(patch["fields"], dict)):
        raise ApiError("Invalid resource patch")
    try:
        if len(encode(patch).encode("utf-8")) > 1048576:
            raise ApiError("Resource patch exceeds 1 MiB")
    except (ValueError, UnicodeError, RecursionError):
        raise ApiError("Resource patch is not valid UTF-8 JSON") from None
    return patch


def manage_resource(client, patch, dryrun=True, expectedhash="", backupconfirmed=False):
    validate_resource_patch(patch)
    result = client.call("manage_resource", payload=encode(patch), dryrun=dryrun,
                         expectedhash=expectedhash, backupconfirmed=backupconfirmed)
    if (not isinstance(result, dict) or set(result) != {"dryrun", "planhash", "changesjson"}
            or result["dryrun"] is not dryrun or not isinstance(result["planhash"], str)
            or not HASH.fullmatch(result["planhash"]) or not isinstance(result["changesjson"], str)
            or (not dryrun and result["planhash"] != expectedhash)):
        raise ApiError("Invalid resource response; inspect Moodle before retrying")
    changes = decode(result["changesjson"], "resource changes")
    if (not isinstance(changes, dict) or not {"resource", "action", "before", "after"} <= changes.keys()
            or changes["resource"] != patch["resource"] or changes["action"] != patch["action"]
            or (patch["id"] > 0 and isinstance(changes["before"], dict)
                and "id" in changes["before"] and str(changes["before"]["id"]) != str(patch["id"]))
            or (not dryrun and patch["id"] > 0 and "id" in changes
                and str(changes["id"]) != str(patch["id"]))
            or (not dryrun and ("saved" not in changes
                or (patch["action"] == "delete" and changes["saved"] is not None)
                or (patch["action"] != "delete" and not isinstance(changes["saved"], dict))))):
        raise ApiError("Resource response does not match request; inspect Moodle")
    return {**result, "changes": changes}


def make_resource_review(client, patch):
    validate_resource_patch(patch)
    return {"schema_version": 1, "document_type": "bosonance-boost-union-resource-review",
            "url": client.base, "payload": patch,
            "payload_sha256": hashlib.sha256(encode(patch).encode("utf-8")).hexdigest(),
            "preview": manage_resource(client, patch)}


def apply_resource_review(client, review, backupconfirmed):
    if not backupconfirmed:
        raise ApiError("Resource apply requires --backup-confirmed")
    if (not isinstance(review, dict)
            or set(review) != {"schema_version", "document_type", "url", "payload", "payload_sha256", "preview"}
            or type(review["schema_version"]) is not int or review["schema_version"] != 1
            or review["document_type"] != "bosonance-boost-union-resource-review" or review["url"] != client.base):
        raise ApiError("Invalid resource review or different Moodle URL")
    patch = validate_resource_patch(review["payload"])
    preview = review["preview"]
    if (review["payload_sha256"] != hashlib.sha256(encode(patch).encode("utf-8")).hexdigest()
            or not isinstance(preview, dict) or preview.get("dryrun") is not True
            or not isinstance(preview.get("planhash"), str) or not HASH.fullmatch(preview["planhash"])):
        raise ApiError("Resource review payload or preview was modified")
    result = manage_resource(client, patch, False, preview["planhash"], True)
    try:
        inventory = get_resources(client, patch["resource"])
        action, saved = patch["action"], result["changes"]["saved"]
        expected_id = patch["fields"].get("id") if patch["resource"] == "recommendations" else patch["id"]
        ident = result["changes"].get("id", expected_id or (saved or {}).get("id"))
        if (ident is None or (expected_id and str(ident) != str(expected_id))
                or (saved is not None and str(saved.get("id")) != str(ident))):
            raise ApiError("Resource result identity is invalid")
        found = [item for item in inventory["items"] if isinstance(item, dict)
                 and str(item.get("id")) == str(ident)]
        if ((action == "delete" and found)
                or (action != "delete" and (len(found) != 1 or encode(found[0]) != encode(saved)))):
            raise ApiError("Resource saved state not reflected in inventory")
    except ApiError as exc:
        raise ApiError(f"Resource was saved but read-back failed; inspect Moodle: {exc}") from None
    return {**result, "verified": True}


def slider_patch(catalog, index, **values):
    settings = {item["name"]: item for item in catalog["settings"]}
    prefix = f"theme_boost_union/slide{index}"
    mapping = {"caption": "caption", "content": "content", "image_draft": "backgroundimage",
               "alt": "backgroundimagealt", "link": "link", "enabled": "enabled",
               "order": "order", "interval": "interval"}
    changes = [{"name": prefix + mapping[key], "value": value}
               for key, value in values.items() if value is not None]
    for change in changes:
        item = settings.get(change["name"])
        if not item or not item["apiwritable"] or item["readonly"]:
            raise ApiError(f"Slider setting unavailable or unwritable: {change['name']}")
    image = settings.get(prefix + "backgroundimage")
    enabled = settings.get(prefix + "enabled")
    if not image or not enabled:
        raise ApiError("Slider settings are unavailable")
    effective_enabled = values.get("enabled")
    if effective_enabled is None:
        effective_enabled = enabled["value"]
    if effective_enabled == "yes" and not values.get("image_draft") and not image["value"]:
        raise ApiError("Enabled slides require an existing or new background image")
    return validate_patch({"settings": changes})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("MOODLE_URL"), help="HTTPS Moodle URL; HTTP allowed on loopback")
    parser.add_argument("--timeout", type=int, default=60)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("catalog", "list", "show", "pages"):
        sub = commands.add_parser(command)
        sub.add_argument("--output", type=Path, help="New private JSON output file; never overwritten")
        sub.add_argument("--page-size", type=int, default=100, choices=range(1, 201), metavar="1..200")
        if command in {"catalog", "list"}:
            sub.add_argument("--section", help="Exact native page name, e.g. theme_boost_union_look")
            sub.add_argument("--search", default="", help="Case-insensitive setting name or label filter")
        if command == "show":
            sub.add_argument("name", help="Full theme_boost_union/setting name")
    preview = commands.add_parser("preview", help="Save a server preview for later review and apply")
    preview.add_argument("--file", type=Path, required=True, help="JSON settings patch")
    preview.add_argument("--output", type=Path, required=True, help="New private review JSON")
    apply = commands.add_parser("apply", help="Apply a saved review without silently refreshing its preview")
    apply.add_argument("--review", type=Path, required=True)
    apply.add_argument("--backup-confirmed", action="store_true", required=True)
    apply.add_argument("--output", type=Path)
    draft = commands.add_parser("upload", help="Preview or upload files to a private Moodle draft area")
    draft.add_argument("--file", type=Path, action="append", required=True)
    draft.add_argument("--apply", action="store_true", help="Actually upload; does not change theme settings")
    draft.add_argument("--output", type=Path)
    for command in ("reset", "clear-file"):
        sub = commands.add_parser(command, help="Create a reviewed settings preview")
        sub.add_argument("--name", action="append", required=True, help="Full setting name; repeat as needed")
        sub.add_argument("--output", type=Path, required=True)
    backup = commands.add_parser("backup", help="Export private settings and file backup")
    backup.add_argument("--name", action="append", default=[])
    backup.add_argument("--output", type=Path, required=True)
    restore = commands.add_parser("restore-preview", help="Upload private drafts and save a restore review")
    restore.add_argument("--file", type=Path, required=True)
    restore.add_argument("--output", type=Path, required=True)
    resources = commands.add_parser("resources", help="List a resource family and its server schema")
    resources.add_argument("resource", choices=RESOURCES)
    resources.add_argument("--page-size", type=int, default=100, choices=range(1, 201), metavar="1..200")
    resources.add_argument("--output", type=Path)
    resource_preview = commands.add_parser("resource-preview")
    resource_preview.add_argument("--file", type=Path, required=True)
    resource_preview.add_argument("--output", type=Path, required=True)
    resource_apply = commands.add_parser("resource-apply")
    resource_apply.add_argument("--review", type=Path, required=True)
    resource_apply.add_argument("--backup-confirmed", action="store_true", required=True)
    resource_apply.add_argument("--output", type=Path)
    slider_list = commands.add_parser("slider-list")
    slider_list.add_argument("--output", type=Path)
    slider_set = commands.add_parser("slider-set")
    slider_set.add_argument("index", type=int, choices=range(1, 7), metavar="1..6")
    slider_set.add_argument("--caption")
    slider_set.add_argument("--content-file", type=Path)
    slider_set.add_argument("--image-draft", type=int)
    slider_set.add_argument("--alt")
    slider_set.add_argument("--link")
    slider_set.add_argument("--enabled", choices=("yes", "no"))
    slider_set.add_argument("--order", type=int)
    slider_set.add_argument("--interval", type=int)
    slider_set.add_argument("--output", type=Path, required=True)
    slider_disable = commands.add_parser("slider-disable")
    slider_disable.add_argument("index", type=int, choices=range(1, 7), metavar="1..6")
    slider_disable.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.url:
        parser.error("Provide --url or set MOODLE_URL")
    if args.output is not None and args.output.exists():
        parser.error("Output already exists; choose a new path")
    client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
    draftids = []
    if args.command == "preview":
        result = make_review(client, read_json(args.file))
    elif args.command == "apply":
        result = apply_review(client, read_json(args.review), args.backup_confirmed)
    elif args.command == "upload":
        result = upload(client, args.file, args.apply)
    elif args.command in {"reset", "clear-file"}:
        action = "reset" if args.command == "reset" else "clear"
        result = make_review(client, {"settings": [{"name": name, "action": action} for name in args.name]})
    elif args.command == "backup":
        result = export_backup(client, args.name)
    elif args.command == "restore-preview":
        result, draftids = restore_review(client, read_json(args.file))
    elif args.command == "resources":
        result = get_resources(client, args.resource, args.page_size)
    elif args.command == "resource-preview":
        result = make_resource_review(client, read_json(args.file))
    elif args.command == "resource-apply":
        result = apply_resource_review(client, read_json(args.review), args.backup_confirmed)
    elif args.command in {"slider-list", "slider-set", "slider-disable"}:
        catalog = get_catalog(client)
        if args.command == "slider-list":
            result = [item for item in catalog["settings"]
                      if re.fullmatch(r"theme_boost_union/slide[1-6][a-zA-Z0-9_]+", item["name"])]
        else:
            values = {"enabled": "no"} if args.command == "slider-disable" else {
                key: getattr(args, key) for key in ("caption", "image_draft", "alt", "link", "enabled", "order", "interval")}
            if args.command == "slider-set" and args.content_file:
                try:
                    values["content"] = args.content_file.read_text(encoding="utf-8")
                except (OSError, UnicodeError) as exc:
                    raise ApiError(f"Cannot read UTF-8 slider content file: {exc}") from None
            if values.get("image_draft") is not None and values["image_draft"] <= 0:
                raise ApiError("Image draft ID must be positive")
            result = make_review(client, slider_patch(catalog, args.index, **values))
    else:
        catalog = get_catalog(client, args.page_size)
        if args.command == "pages":
            result = catalog["pages"]
        elif args.command == "show":
            matches = [item for item in catalog["settings"] if item["name"] == args.name]
            if not matches:
                raise ApiError("Setting not found in the accessible Boost Union catalog")
            result = matches[0]
        else:
            settings = [item for item in catalog["settings"]
                        if (not args.section or item["page"] == args.section)
                        and args.search.casefold() in (item["name"] + " " + item["label"]).casefold()]
            if args.section and args.section not in {page["name"] for page in catalog["pages"]}:
                raise ApiError("Unknown native settings section; use pages to inspect available names")
            result = {**catalog, "settings": settings, "matched": len(settings)}
            if args.command == "list" and args.output is None:
                for item in settings:
                    print(f"{item['name']}\t{item['input']}\t"
                          f"{'writable' if item['apiwritable'] else 'native-only'}\t{encode(item['label'])}")
                return
    try:
        write_json(args.output, result)
    except ApiError as exc:
        if args.command == "apply":
            raise ApiError(f"Settings were applied and verified, but could not save the result: {exc}") from None
        if args.command == "resource-apply":
            raise ApiError(f"Resource was applied and verified, but could not save the result: {exc}") from None
        if draftids:
            raise ApiError(f"Could not save restore review; private draft IDs to inspect (possibly orphaned): {draftids}: {exc}") from None
        raise


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        token = os.environ.get("MOODLE_TOKEN", "")
        message = str(exc).replace(token, "[redacted]") if token else str(exc)
        print(f"Error: {message}", file=sys.stderr)
        sys.exit(1)
