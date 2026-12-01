import contextlib
import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "boost-union" / "manage-moodle-boost-union.py"
SPEC = importlib.util.spec_from_file_location("manage_moodle_boost_union", SCRIPT)
manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manager)

@contextlib.contextmanager
def test_workspace():
    root = SCRIPT.parents[2] / "tests" / ".boost-union-test-workspace"
    root.mkdir()
    try:
        yield str(root)
    finally:
        shutil.rmtree(root)


def setting(name="scss", value="body {}"):
    return {"name": "theme_boost_union/" + name, "value": value, "label": name,
            "input": "scalar", "page": "theme_boost_union_look", "apiwritable": True, "readonly": False}


def catalog(items):
    return {"themeversion": 2026100504, "enablewrites": True, "total": len(items),
            "pages": [{"name": "theme_boost_union_look", "label": "Look", "url": "http://localhost/admin/settings.php",
                       "kind": "settings"}], "settings": items}


class FakeClient:
    base = "http://localhost"

    def __init__(self):
        self.calls = []
        self.value = "body {}"
        self.stale = False

    def call(self, function, **parameters):
        self.calls.append((function, parameters))
        if function == "get_catalog":
            return {"json": json.dumps(catalog([setting(value=self.value)]))}
        if self.stale and not parameters["dryrun"]:
            raise manager.ApiError("staleplan")
        patch = json.loads(parameters["payload"])
        change = patch["settings"][0]
        result = {"before": self.value, "after": change["value"]}
        if "courseoverride" in change:
            result["courseoverride"] = change["courseoverride"]
        if not parameters["dryrun"]:
            self.value = change["value"]
            result["saved"] = self.value
        return {"dryrun": parameters["dryrun"], "planhash": "a" * 64,
                "changesjson": json.dumps({change["name"]: result})}


class BoostUnionTests(unittest.TestCase):
    def setUp(self):
        self.patch = {"settings": [{"name": "theme_boost_union/scss", "value": "body { color: red; }"}]}

    def test_pagination_fetches_every_setting(self):
        first = catalog([setting(), setting("scsspre")])
        first["settings"] = first["settings"][:1]
        second = {**first, "settings": [setting("scsspre")]}
        client = mock.Mock()
        client.call.side_effect = [{"json": json.dumps(first)}, {"json": json.dumps(second)}]
        self.assertEqual(len(manager.get_catalog(client, 1)["settings"]), 2)
        self.assertEqual(client.call.call_args_list, [
            mock.call("get_catalog", offset=0, limit=1), mock.call("get_catalog", offset=1, limit=1)])

    def test_pagination_rejects_duplicate_drift_and_missing_pages(self):
        page = catalog([setting(), setting("scsspre")])
        page["settings"] = page["settings"][:1]
        for second in (page, {**page, "total": 3}, {**page, "settings": []}):
            with self.subTest(second=second):
                client = mock.Mock()
                client.call.side_effect = [{"json": json.dumps(page)}, {"json": json.dumps(second)}]
                with self.assertRaises(manager.ApiError):
                    manager.get_catalog(client, 1)

    def test_preview_has_no_writes_and_apply_uses_saved_hash_then_reads_back(self):
        client = FakeClient()
        review = manager.make_review(client, self.patch)
        self.assertEqual(client.value, "body {}")
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(client.calls[0][1]["dryrun"])
        result = manager.apply_review(client, review, True)
        self.assertTrue(result["verified"])
        self.assertEqual(client.value, self.patch["settings"][0]["value"])
        self.assertEqual([name for name, _ in client.calls], ["configure", "configure", "get_catalog"])
        self.assertEqual(client.calls[1][1]["expectedhash"], review["preview"]["planhash"])
        self.assertTrue(client.calls[1][1]["backupconfirmed"])

    def test_stale_review_is_not_automatically_repreviewed(self):
        client = FakeClient()
        review = manager.make_review(client, self.patch)
        client.stale = True
        with self.assertRaisesRegex(manager.ApiError, "staleplan"):
            manager.apply_review(client, review, True)
        self.assertEqual(len(client.calls), 2)

    def test_review_url_payload_and_backup_are_checked_before_writes(self):
        client = FakeClient()
        review = manager.make_review(client, self.patch)
        for changed in (
            {**review, "url": "https://different.example"},
            {**review, "payload_sha256": "b" * 64},
            {**review, "preview": {**review["preview"], "dryrun": False}},
        ):
            with self.assertRaises(manager.ApiError):
                manager.apply_review(client, changed, True)
        with self.assertRaisesRegex(manager.ApiError, "backup"):
            manager.apply_review(client, review, False)
        self.assertEqual(len(client.calls), 1)

    def test_apply_requires_successful_readback(self):
        client = FakeClient()
        review = manager.make_review(client, self.patch)
        call = client.call
        client.call = lambda function, **parameters: (
            {"json": json.dumps(catalog([setting(value="different")]))}
            if function == "get_catalog" else call(function, **parameters))
        with self.assertRaisesRegex(manager.ApiError, "read-back verification failed"):
            manager.apply_review(client, review, True)

    def test_patch_rejects_duplicate_scope_flags_and_oversize(self):
        for patch in (
            {"settings": []},
            {"settings": self.patch["settings"] * 2},
            {"settings": [{"name": "core/theme", "value": "boost"}]},
            {"settings": [{"name": "theme_boost_union/scss", "value": "", "courseoverride": 1}]},
            {"settings": [{"name": "theme_boost_union/scss", "value": "x" * 1048576}]},
            {"settings": [{"name": "theme_boost_union/scss", "value": "\ud800"}]},
        ):
            with self.subTest(patch=str(patch)[:80]), self.assertRaises(manager.ApiError):
                manager.validate_patch(patch)
        for text in ('{"settings":[],"settings":[]}', '{"value":NaN}'):
            with self.assertRaises(manager.ApiError):
                manager.decode(text, "patch")

    def test_response_must_match_requested_values_and_keys(self):
        for result in (
            {"dryrun": False, "planhash": "a" * 64, "changesjson": "{}"},
            {"dryrun": True, "planhash": "invalid", "changesjson": "{}"},
            {"dryrun": True, "planhash": "a" * 64, "changesjson": "{}"},
            {"dryrun": True, "planhash": "a" * 64,
             "changesjson": json.dumps({"theme_boost_union/scss": {"before": "", "after": "not requested"}})},
        ):
            client = mock.Mock()
            client.call.return_value = result
            with self.assertRaises(manager.ApiError):
                manager.configure(client, self.patch)

    def test_transport_uses_boost_prefix_post_token_and_safe_redirect_policy(self):
        client = manager.MoodleClient("http://127.0.0.1:8098", "private-token")
        client.opener.open = mock.Mock(return_value=io.BytesIO(b'{"json":"{}"}'))
        client.call("get_catalog", offset=0, limit=10)
        request = client.opener.open.call_args.args[0]
        fields = parse_qs(request.data.decode())
        self.assertEqual(fields["wsfunction"], ["local_bosonanceboostunion_get_catalog"])
        self.assertEqual(fields["wstoken"], ["private-token"])
        self.assertNotIn("private-token", request.full_url)
        self.assertEqual(request.method, "POST")
        with self.assertRaises(HTTPError):
            manager.transport.NoRedirect().redirect_request(request, None, 302, "", {}, "https://other.example")
        client.opener.open = mock.Mock(return_value=io.BytesIO(
            b'{"exception":"error","errorcode":"bad","message":"private-token"}'))
        with self.assertRaisesRegex(manager.ApiError, "redacted") as error:
            client.call("get_catalog")
        self.assertNotIn("private-token", str(error.exception))

    def test_remote_writes_require_exact_allowlisted_host_before_network(self):
        client = manager.MoodleClient("https://moodle.example", "token")
        client.opener.open = mock.Mock()
        with mock.patch.dict(os.environ, {"MOODLE_WRITE_HOSTS": ""}):
            with self.assertRaisesRegex(manager.ApiError, "Remote writes are disabled"):
                client.call("configure", payload="{}", dryrun=False)
        client.opener.open.assert_not_called()
        with mock.patch.dict(os.environ, {"MOODLE_WRITE_HOSTS": "moodle.example"}):
            client.opener.open.return_value = io.BytesIO(b"{}")
            client.call("configure", payload="{}", dryrun=False)
        for url in ("http://remote.example", "https://user:pass@example.test", "https://example.test:bad"):
            with self.assertRaises(manager.ApiError):
                manager.MoodleClient(url, "token")

    def test_binary_upload_supports_mime_and_shared_draft_id(self):
        client = manager.MoodleClient("http://localhost", "private-token")
        client.opener.open = mock.Mock(side_effect=[
            io.BytesIO(b'[{"itemid":12,"filename":"logo.png"}]'),
            io.BytesIO(b'[{"itemid":12,"filename":"style.scss"}]'),
        ])
        self.assertEqual(client.upload_draft("logo.png", b"\x89PNG", content_type="image/png"), 12)
        client.upload_draft("style.scss", b"body {}", content_type="text/x-scss", itemid=12)
        request = client.opener.open.call_args_list[0].args[0]
        self.assertIn(b"Content-Type: image/png\r\n", request.data)
        self.assertIn(b"\x89PNG", request.data)
        request = client.opener.open.call_args_list[1].args[0]
        self.assertIn(b'name="itemid"\r\n\r\n12\r\n', request.data)
        for filename in ('../logo.png', 'bad"\r\nname.png'):
            with self.assertRaises(manager.ApiError):
                client.upload_draft(filename, b"x")

    def test_apply_network_errors_report_unknown_outcome_without_retry(self):
        client = manager.MoodleClient("http://localhost", "private-token")
        client.opener.open = mock.Mock(side_effect=TimeoutError())
        with self.assertRaisesRegex(manager.ApiError, "outcome may be unknown"):
            client.call("configure", payload="{}", dryrun=False)
        self.assertEqual(client.opener.open.call_count, 1)

    def test_shared_qbank_transport_keeps_its_prefix_and_xml_upload_default(self):
        qbank = manager.load_module("moodle_qbank_transport", "../question-bank/moodle-qbank-transport.py")
        self.assertIs(qbank.ApiError, manager.ApiError)
        client = qbank.MoodleClient("http://localhost", "private-token")
        client.opener.open = mock.Mock(side_effect=[
            io.BytesIO(b"{}"), io.BytesIO(b'[{"itemid":12,"filename":"questions.xml"}]')])
        client.call("list_categories", contextid=12)
        request = client.opener.open.call_args.args[0]
        self.assertEqual(parse_qs(request.data.decode())["wsfunction"], ["local_bosonanceqbank_list_categories"])
        client.upload_draft("questions.xml", b"<quiz/>")
        self.assertIn(b"Content-Type: text/xml\r\n", client.opener.open.call_args.args[0].data)

    def test_shared_transport_has_no_plugin_prefix_or_xml_default(self):
        client = manager.transport.MoodleClient("http://localhost", "private-token")
        client.opener.open = mock.Mock(side_effect=[
            io.BytesIO(b"{}"), io.BytesIO(b'[{"itemid":12,"filename":"data.bin"}]')])
        client.call("core_webservice_get_site_info")
        request = client.opener.open.call_args.args[0]
        self.assertEqual(parse_qs(request.data.decode())["wsfunction"], ["core_webservice_get_site_info"])
        client.upload_draft("data.bin", b"\x00\xff")
        self.assertIn(b"Content-Type: application/octet-stream\r\n", client.opener.open.call_args.args[0].data)

    def test_boost_union_copy_runs_without_question_bank_files(self):
        with test_workspace() as directory:
            root = Path(directory)
            for relative in (
                "boost-union/manage-moodle-boost-union.py",
                "shared/moodle-transport.py",
                "course-lifecycle-manager/moodle-course-transport.py",
            ):
                target = root / relative
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(SCRIPT.parent.parent / relative, target)
            result = subprocess.run(
                [sys.executable, "-B", str(root / "boost-union" / SCRIPT.name), "--help"],
                cwd=directory, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("preview", result.stdout)

    def test_upload_dryrun_makes_no_request_and_apply_shares_one_area(self):
        with test_workspace() as directory:
            first, second = Path(directory) / "first.scss", Path(directory) / "second.scss"
            first.write_text("body {}")
            second.write_text("h1 {}")
            client = mock.Mock()
            result = manager.upload(client, [first, second])
            self.assertTrue(result["dryrun"])
            client.upload_draft.assert_not_called()
            client.upload_draft.return_value = 19
            result = manager.upload(client, [first, second], True)
            self.assertEqual(result["draftitemid"], 19)
            self.assertEqual(client.upload_draft.call_args_list[1].kwargs["itemid"], 19)

    def test_private_output_is_exclusive_and_cli_refuses_existing_result_before_network(self):
        with test_workspace() as directory:
            path = Path(directory) / "review.json"
            manager.write_json(path, {"review": "value"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(manager.ApiError):
                manager.write_json(path, {})
            with mock.patch.object(manager, "MoodleClient") as client:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    manager.main(["--url", "http://localhost", "apply", "--review", str(path),
                                  "--backup-confirmed", "--output", str(path)])
                client.assert_not_called()

    def test_reset_clear_and_large_patch_validation(self):
        manager.validate_patch({"settings": [{"name": f"theme_boost_union/s{i}", "value": i}
                                             for i in range(1000)]})
        for item in ({"name": "theme_boost_union/logo", "action": "clear", "value": 1},
                     {"name": "theme_boost_union/scss", "action": "reset", "courseoverride": False},
                     {"name": "theme_boost_union/scss", "action": "unknown"}):
            with self.assertRaises(manager.ApiError):
                manager.validate_patch({"settings": [item]})
        client = mock.Mock()
        client.call.return_value = {"dryrun": True, "planhash": "a" * 64, "changesjson": json.dumps({
            "theme_boost_union/scss": {"before": "old", "after": "default", "action": "reset"},
            "theme_boost_union/logo": {"before": "/logo.png", "after": "", "action": "clear"}})}
        result = manager.configure(client, {"settings": [
            {"name": "theme_boost_union/scss", "action": "reset"},
            {"name": "theme_boost_union/logo", "action": "clear"}]})
        self.assertEqual(result["changes"]["theme_boost_union/logo"]["after"], "")
        client.call.return_value["changesjson"] = json.dumps({
            "theme_boost_union/logo": {"before": "x", "after": "x", "action": "clear"}})
        with self.assertRaises(manager.ApiError):
            manager.configure(client, {"settings": [{"name": "theme_boost_union/logo", "action": "clear"}]})

    def backup_fixture(self):
        content = b"\x00binary"
        file = {"filename": "logo.png", "filepath": "/", "mimetype": "image/png", "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "content_base64": base64.b64encode(content).decode()}
        document = {"schema_version": 1, "document_type": "bosonance-boost-union-settings-backup",
                    "themeversion": 2026100504, "source_url": "https://source.example",
                    "settings": [{"name": "theme_boost_union/logo", "value": "/logo.png",
                                  "input": "draft-item-id", "files": [file]},
                                 {"name": "theme_boost_union/scss", "value": "body {}", "input": "scalar"}],
                    "excluded": []}
        logo = {**setting("logo", "/logo.png"), "input": "draft-item-id"}
        return document, catalog([logo, setting()])

    def test_backup_validation_precedes_upload_and_detects_corruption(self):
        document, current = self.backup_fixture()
        variants = []
        for field, value in (("sha256", "0" * 64), ("bytes", 100), ("filepath", "/sub/"),
                             ("filename", "../logo.png"), ("content_base64", "%%%")):
            broken = json.loads(json.dumps(document))
            broken["settings"][0]["files"][0][field] = value
            variants.append(broken)
        variants.extend([{**document, "themeversion": 1},
                         {**document, "settings": document["settings"] + [document["settings"][1]]}])
        client = mock.Mock()
        client.call.return_value = {"json": json.dumps(current)}
        for broken in variants:
            with self.subTest(broken=broken), self.assertRaises(manager.ApiError):
                manager.restore_review(client, broken)
        client.upload_draft.assert_not_called()

    def test_backup_forced_courseoverride_exclusion_can_share_setting_name(self):
        document, current = self.backup_fixture()
        document["excluded"] = [{"name": "theme_boost_union/scss", "reason": "courseoverride-readonly"}]
        manager.validate_backup(document, current)
        document["settings"][1]["courseoverride"] = False
        with self.assertRaises(manager.ApiError):
            manager.validate_backup(document, current)

    def test_export_preserves_subdirectories_but_restore_rejects_them(self):
        document, current = self.backup_fixture()
        document["settings"][0]["files"][0]["filepath"] = "/nested/"
        client = mock.Mock()
        client.call.return_value = {"json": json.dumps(document)}
        self.assertEqual(manager.export_backup(client, [])["settings"][0]["files"][0]["filepath"], "/nested/")
        client.call.return_value = {"json": json.dumps(current)}
        with self.assertRaises(manager.ApiError):
            manager.restore_review(client, document)
        client.upload_draft.assert_not_called()

    def test_restore_one_review_with_file_drafts_and_empty_file_clear(self):
        document, current = self.backup_fixture()
        empty = {**setting("empty", ""), "input": "draft-item-id"}
        current["settings"].append(empty)
        current["total"] += 1
        document["settings"].append({"name": empty["name"], "input": "draft-item-id", "value": "", "files": []})
        client = mock.Mock()
        client.base = "http://localhost"
        client.upload_draft.return_value = 41
        def call(function, **kwargs):
            if function == "get_catalog":
                return {"json": json.dumps(current)}
            patch = json.loads(kwargs["payload"])
            changes = {item["name"]: {"before": "", "after": item.get("value", ""),
                                       **({"action": "clear"} if item.get("action") == "clear" else {})}
                       for item in patch["settings"]}
            return {"dryrun": True, "planhash": "a" * 64, "changesjson": json.dumps(changes)}
        client.call.side_effect = call
        review, drafts = manager.restore_review(client, document)
        self.assertEqual(drafts, [41])
        self.assertEqual(review["payload"]["settings"][0]["value"], 41)
        self.assertEqual(review["payload"]["settings"][2]["action"], "clear")
        self.assertEqual(client.upload_draft.call_args.args[1], b"\x00binary")

    def test_restore_partial_upload_reports_private_draft_ids(self):
        document, current = self.backup_fixture()
        file = {**document["settings"][0]["files"][0], "filename": "second.png"}
        document["settings"][0]["files"].append(file)
        client = mock.Mock()
        client.call.return_value = {"json": json.dumps(current)}
        client.upload_draft.side_effect = [41, manager.ApiError("failed")]
        with self.assertRaisesRegex(manager.ApiError, r"orphaned.*41"):
            manager.restore_review(client, document)

    def test_restore_does_not_mask_programming_errors(self):
        document, current = self.backup_fixture()
        client = mock.Mock()
        client.call.return_value = {"json": json.dumps(current)}
        client.upload_draft.side_effect = TypeError("programming error")
        with self.assertRaisesRegex(TypeError, "programming error"):
            manager.restore_review(client, document)

    def test_restore_review_output_failure_discloses_draft_ids(self):
        with test_workspace() as directory:
            output = str(Path(directory) / "review.json")
            with mock.patch.object(manager, "MoodleClient"), mock.patch.object(manager, "read_json", return_value={}), \
                    mock.patch.object(manager, "restore_review", return_value=({}, [72])), \
                    mock.patch.object(manager, "write_json", side_effect=manager.ApiError("disk error")):
                with self.assertRaisesRegex(manager.ApiError, r"orphaned.*72"):
                    manager.main(["--url", "http://localhost", "restore-preview", "--file", "backup.json",
                                  "--output", output])

    def test_resource_review_identity_hash_pagination_and_readback(self):
        client = mock.Mock()
        client.base = "http://localhost"
        patch = {"resource": "menus", "action": "create", "id": 0, "fields": {"name": "Menu"}}
        plan = {"resource": "menus", "action": "create", "before": None, "after": {"name": "Menu"}}
        def call(function, **kwargs):
            if function == "get_resources":
                return {"json": json.dumps({"resource": "menus", "total": 1, "items": [{"id": 5}], "schema": {}})}
            change = plan if kwargs["dryrun"] else {**plan, "saved": {"id": 5}, "id": 5}
            return {"dryrun": kwargs["dryrun"], "planhash": "a" * 64, "changesjson": json.dumps(change)}
        client.call.side_effect = call
        review = manager.make_resource_review(client, patch)
        self.assertTrue(manager.apply_resource_review(client, review, True)["verified"])
        self.assertEqual(client.call.call_args_list[1].kwargs["expectedhash"], "a" * 64)
        with self.assertRaises(manager.ApiError):
            manager.apply_review(client, review, True)
        with self.assertRaises(manager.ApiError):
            manager.apply_resource_review(client, {**review, "payload_sha256": "b" * 64}, True)
        client.call.side_effect = lambda function, **kw: (
            {"json": json.dumps({"resource": "menus", "total": 1,
                                 "items": [{"id": 5, "title": "different"}], "schema": {}})}
            if function == "get_resources" else call(function, **kw))
        with self.assertRaisesRegex(manager.ApiError, "saved state"):
            manager.apply_resource_review(client, review, True)
        client.call.side_effect = lambda function, **kw: {
            "dryrun": True, "planhash": "a" * 64,
            "changesjson": json.dumps({**plan, "resource": "flavours"})}
        with self.assertRaises(manager.ApiError):
            manager.make_resource_review(client, patch)

    def test_resource_pagination_rejects_duplicate_missing_and_invalid_ids(self):
        first = {"resource": "menus", "total": 2, "items": [{"id": 5}], "schema": {}}
        for item in ({"id": 5}, {"id": "5"}, {}, {"id": True}, {"id": ""},
                     {"id": " "}, {"id": []}, {"id": 0}, {"id": -1}):
            client = mock.Mock()
            client.call.side_effect = [{"json": json.dumps(first)},
                                      {"json": json.dumps({**first, "items": [item]})}]
            with self.subTest(item=item), self.assertRaisesRegex(manager.ApiError, "resource identity"):
                manager.get_resources(client, "menus", 1)
        client = mock.Mock()
        client.call.side_effect = [{"json": json.dumps(first)},
                                  {"json": json.dumps({**first, "items": [{"id": "native-id"}]})}]
        self.assertEqual(len(manager.get_resources(client, "menus", 1)["items"]), 2)

    def test_slider_uses_native_names_and_requires_image_for_enabled(self):
        fields = ("enabled", "backgroundimage", "caption", "content", "backgroundimagealt", "link", "order", "interval")
        items = [setting("slide1" + field, "no" if field == "enabled" else "") for field in fields]
        with self.assertRaisesRegex(manager.ApiError, "background image"):
            manager.slider_patch(catalog(items), 1, enabled="yes")
        items[0]["value"] = "yes"
        for values in ({"caption": "Updated", "enabled": None},
                       {"content": "<p>Updated</p>", "enabled": None}):
            with self.subTest(values=values), self.assertRaisesRegex(manager.ApiError, "background image"):
                manager.slider_patch(catalog(items), 1, **values)
        patch = manager.slider_patch(catalog(items), 1, enabled="yes", image_draft=7, alt="Description", content="<p>Hi</p>")
        self.assertEqual({i["name"] for i in patch["settings"]}, {
            "theme_boost_union/slide1enabled", "theme_boost_union/slide1backgroundimage",
            "theme_boost_union/slide1backgroundimagealt", "theme_boost_union/slide1content"})
        self.assertEqual(manager.slider_patch(catalog(items), 1, enabled="no")["settings"][0]["value"], "no")


if __name__ == "__main__":
    unittest.main()
