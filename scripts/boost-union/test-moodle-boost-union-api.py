"""Exercise every Boost Union CLI command against a disposable loopback Moodle site.

Requires the local_bosonanceboostunion plugin, enabled manager writes and an
administrator token for a restricted service with file uploads enabled.
Changes theme settings and installs a test logo. Never use on a valued site.
"""

import argparse
import base64
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
import uuid


SCRIPT = Path(__file__).with_name("manage-moodle-boost-union.py")
SPEC = importlib.util.spec_from_file_location("boost_union_smoke_cli", SCRIPT)
manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manager)

@contextlib.contextmanager
def smoke_workspace():
    root = SCRIPT.parents[2] / "tests" / ".boost-union-smoke-workspace"
    root.mkdir()
    try:
        yield root
    finally:
        shutil.rmtree(root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("MOODLE_URL"), required=not os.environ.get("MOODLE_URL"))
    parser.add_argument("--allow-local-test-writes", action="store_true", required=True)
    args = parser.parse_args(argv)
    client = manager.MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"))
    if not manager.policy.is_loopback_host(manager.policy.urlsplit(args.url).hostname):
        parser.error("Smoke writes are restricted to disposable loopback sites")
    passed = 0

    def run(*arguments, expect=None):
        nonlocal passed
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--url", args.url, *map(str, arguments)],
            capture_output=True, text=True, timeout=180, env=os.environ.copy())
        if expect is not None:
            if result.returncode == 0 or expect not in result.stderr:
                raise manager.ApiError("Expected CLI rejection was not received: " + result.stderr)
        elif result.returncode:
            raise manager.ApiError("CLI command failed: " + result.stderr)
        passed += 1
        print(f"[PASS] {arguments[0]}" + (" rejected unsafe/stale input" if expect else ""), flush=True)
        return result.stdout

    with smoke_workspace() as root:
        full = json.loads(run("catalog", "--page-size", 37))
        if not full["enablewrites"] or full["total"] < 100:
            raise manager.ApiError("Expected a complete installed theme with manager writes enabled")
        settings = {item["name"]: item for item in full["settings"]}
        if settings["theme_boost_union/logo"]["value"]:
            raise manager.ApiError("Refusing to replace an existing logo; use a fresh disposable test site")
        lines = run("list", "--section", "theme_boost_union_look", "--search", "scss")
        if "theme_boost_union/scss" not in lines:
            raise manager.ApiError("Filtered list did not contain SCSS")
        shown = json.loads(run("show", "theme_boost_union/scss"))
        if any(shown[key] != settings["theme_boost_union/scss"][key] for key in ("name", "value", "input", "apiwritable")):
            raise manager.ApiError("Show and catalog disagree")
        pages = json.loads(run("pages"))
        for fragment in ("settings_overview.php", "flavours/overview.php", "snippets/overview.php",
                         "smartmenus/menus.php", "recommendations/overview.php"):
            if not any(fragment in page["url"] for page in pages):
                raise manager.ApiError("Native manager missing: " + fragment)
        changes = [{"name": "theme_boost_union/scss",
                    "value": "body { --bosonance-cli-smoke: '" + uuid.uuid4().hex + "'; }"}]
        colour = next(item for item in settings.values()
                      if item["class"].endswith("configcolourpicker") and isinstance(item["value"], str))
        if not colour["apiwritable"]:
            raise manager.ApiError("Colour pickers require local_bosonanceboostunion 0.1.1 or later")
        changes.append({"name": colour["name"], "value": "aabbcc"})
        for item in settings.values():
            if "courseoverride" in item and item["apiwritable"]:
                changes.append({"name": item["name"], "value": item["value"],
                                "courseoverride": not item["courseoverride"]})
                break
        for kind in ("choice-list", "choice-map"):
            item = next(item for item in settings.values()
                        if item["input"] == kind and item["apiwritable"] and item["choices"])
            key = next(iter(item["choices"])) if isinstance(item["choices"], dict) else 0
            changes.append({"name": item["name"], "value": [key] if kind == "choice-list" else {str(key): 1}})
        patch = root / "settings.json"
        manager.write_json(patch, {"settings": changes})
        review, applied = root / "review.json", root / "applied.json"
        run("preview", "--file", patch, "--output", review)
        unchanged = manager.get_catalog(client)
        current = next(item["value"] for item in unchanged["settings"] if item["name"] == shown["name"])
        if current != shown["value"]:
            raise manager.ApiError("Preview changed a setting")
        run("apply", "--review", review, "--backup-confirmed", "--output", applied)
        appliedresult = manager.read_json(applied)
        if not appliedresult["verified"]:
            raise manager.ApiError("Apply was not verified")
        if appliedresult["changes"][colour["name"]]["saved"] != "#aabbcc":
            raise manager.ApiError("Native colour normalisation was not preserved")
        run("apply", "--review", review, "--backup-confirmed", expect="staleplan")
        run("apply", "--review", review, expect="--backup-confirmed")
        run("preview", "--file", patch, "--output", review, expect="Output already exists")
        invalid = root / "invalid.json"
        manager.write_json(invalid, {"settings": [{"name": "theme_boost_union/nonexistent_setting", "value": ""}]})
        run("preview", "--file", invalid, "--output", root / "invalid-review.json", expect="invalidsetting")
        invalidcolour, invalidreview = root / "invalid-colour.json", root / "invalid-colour-review.json"
        manager.write_json(invalidcolour, {"settings": [{"name": colour["name"], "value": "not-a-colour"}]})
        run("preview", "--file", invalidcolour, "--output", invalidreview)
        run("apply", "--review", invalidreview, "--backup-confirmed", expect="writefailed")
        png = root / "cli-test-logo.png"
        png.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII="))
        dry = json.loads(run("upload", "--file", png))
        if not dry["dryrun"] or dry["draftitemid"] != 0:
            raise manager.ApiError("Upload default was not a dry run")
        uploaded = json.loads(run("upload", "--file", png, "--apply"))
        filepatch = root / "file.json"
        manager.write_json(filepatch, {"settings": [{"name": "theme_boost_union/logo",
                                                    "value": uploaded["draftitemid"]}]})
        filereview = root / "file-review.json"
        run("preview", "--file", filepatch, "--output", filereview)
        result = json.loads(run("apply", "--review", filereview, "--backup-confirmed"))
        if result["changes"]["theme_boost_union/logo"]["saved"] != "/cli-test-logo.png":
            raise manager.ApiError("Native file writer did not save the uploaded logo")
        first, second = root / "first.scss", root / "second.scss"
        first.write_text("body {}", encoding="utf-8")
        second.write_text("h1 {}", encoding="utf-8")
        multi = json.loads(run("upload", "--file", first, "--file", second, "--apply"))
        if len(multi["files"]) != 2 or multi["draftitemid"] <= 0:
            raise manager.ApiError("Multiple uploads did not share one draft area")
        backup = root / "backup.json"
        run("backup", "--name", "theme_boost_union/logo", "--name", "theme_boost_union/scss", "--output", backup)
        clear_review = root / "clear-review.json"
        run("clear-file", "--name", "theme_boost_union/logo", "--output", clear_review)
        run("apply", "--review", clear_review, "--backup-confirmed")
        reset_review = root / "reset-review.json"
        run("reset", "--name", "theme_boost_union/scss", "--output", reset_review)
        run("apply", "--review", reset_review, "--backup-confirmed")
        backup_review = root / "backup-review.json"
        run("restore-preview", "--file", backup, "--output", backup_review)
        restored = json.loads(run("apply", "--review", backup_review, "--backup-confirmed"))
        if restored["changes"]["theme_boost_union/logo"]["saved"] != "/cli-test-logo.png":
            raise manager.ApiError("Settings backup did not restore the logo")
        run("slider-list")
        slide_review = root / "slide-review.json"
        run("slider-set", 1, "--caption", "Smoke", "--image-draft", uploaded["draftitemid"],
            "--alt", "Smoke image", "--enabled", "yes", "--output", slide_review)
        run("apply", "--review", slide_review, "--backup-confirmed")
        disable_review = root / "slide-disable.json"
        run("slider-disable", 1, "--output", disable_review)
        run("apply", "--review", disable_review, "--backup-confirmed")
        for resource in manager.RESOURCES:
            inventory = json.loads(run("resources", resource, "--page-size", 1))
            if inventory["resource"] != resource or "operations" not in inventory["schema"]:
                raise manager.ApiError("Invalid resource inventory")
        resource_index = 0

        def resource_action(resource, action, ident=0, fields=None, **extra):
            nonlocal resource_index
            resource_index += 1
            resource_patch = root / f"resource-{resource_index}.json"
            resource_review = root / f"resource-{resource_index}-review.json"
            manager.write_json(resource_patch, {"resource": resource, "action": action, "id": ident,
                                               "fields": fields or {}, **extra})
            run("resource-preview", "--file", resource_patch, "--output", resource_review)
            return json.loads(run("resource-apply", "--review", resource_review,
                                  "--backup-confirmed"))["changes"]

        menuids = [resource_action("menus", "create", fields={"title": title, "location": [1]})["id"]
                   for title in ("CLI first menu", "CLI second menu")]
        resource_action("menus", "move_up", menuids[1])
        resource_action("menus", "move_down", menuids[1])
        itemids = [resource_action("menuitems", "create",
                                  fields={"menu": menuids[0], "title": f"Link {index}",
                                          "url": "https://example.test/"})["id"] for index in range(2)]
        resource_action("menuitems", "move_up", itemids[1])
        moved = resource_action("menuitems", "update", itemids[0], {"menu": menuids[1], "sortorder": 1})
        if int(moved["saved"]["menu"]) != menuids[1]:
            raise manager.ApiError("Menu item did not move to its new parent")
        for ident in itemids:
            resource_action("menuitems", "delete", ident)
        for ident in menuids:
            resource_action("menus", "delete", ident)
        flavourid = resource_action("flavours", "create",
                                    fields={"title": "CLI flavour", "flavours_look_logo": uploaded["draftitemid"]})["id"]
        cleared = resource_action("flavours", "update", flavourid, clearfiles=["flavours_look_logo"])
        if cleared["saved"]["files"]["flavours_look_logo"]:
            raise manager.ApiError("Flavour image was not cleared")
        resource_action("flavours", "delete", flavourid)
        snippetids = []
        for index in range(2):
            snippetfile = root / f"cli-smoke-{index}.scss"
            snippetfile.write_text(f"/*\nSnippet Title: CLI smoke {index}\n*/\nbody {{ --cli-snippet: {index}; }}\n",
                                   encoding="utf-8")
            snippetdraft = json.loads(run("upload", "--file", snippetfile, "--apply"))["draftitemid"]
            snippetids.append(resource_action("snippets", "create", fields={"file": snippetdraft})["id"])
        resource_action("snippets", "move_up", snippetids[1])
        resource_action("snippets", "move_down", snippetids[1])
        resource_action("snippets", "set_visible", snippetids[0], {"visible": False})
        for ident in snippetids:
            resource_action("snippets", "delete", ident)
        resource_action("recommendations", "mute", fields={"id": "coreauthinstructions"})
        resource_action("recommendations", "unmute", fields={"id": "coreauthinstructions"})
        restore = []
        for change in changes:
            original = settings[change["name"]]
            restored = {"name": change["name"], "value": original["value"]}
            if "courseoverride" in change:
                restored["courseoverride"] = original["courseoverride"]
            restore.append(restored)
        restorepatch, restorereview = root / "restore.json", root / "restore-review.json"
        manager.write_json(restorepatch, {"settings": restore})
        run("preview", "--file", restorepatch, "--output", restorereview)
        run("apply", "--review", restorereview, "--backup-confirmed")
    print(f"\n{passed} real CLI checks passed. Test logo and drafts remain on the disposable site.")


if __name__ == "__main__":
    try:
        main()
    except (manager.ApiError, OSError, subprocess.TimeoutExpired) as exc:
        token = os.environ.get("MOODLE_TOKEN", "")
        message = str(exc).replace(token, "[redacted]") if token else str(exc)
        print(f"[FAIL] {message}", file=sys.stderr)
        sys.exit(1)
