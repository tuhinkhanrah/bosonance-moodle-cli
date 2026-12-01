import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "manage_catalog", ROOT / "scripts/course-catalog/manage-course-catalog.py")
manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manager)


class ManageCatalogTests(unittest.TestCase):
    def setUp(self):
        self.root = manager.builder.SITE
        self.catalog = manager.builder.make_catalog(
            manager.builder.read_config(self.root / manager.builder.CONFIG))
        self.inventory = {
            kind: [{"id": i, "idnumber": r["idnumber"]}
                   for i, r in enumerate(self.catalog[kind], 1)]
            for kind in ("categories", "courses")
        }

    def test_exact_idnumber_mapping_does_not_adopt_name_matches(self):
        self.inventory["courses"][0]["idnumber"] = "legacy-managed-id"
        self.inventory["courses"][0]["shortname"] = self.catalog["courses"][0]["shortname"]
        mapping = manager.inventory_mapping(self.catalog, self.inventory)
        self.assertNotIn(self.catalog["courses"][0]["id"], mapping["courses"])
        self.inventory["courses"].append(dict(self.inventory["courses"][1], id=999))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            manager.inventory_mapping(self.catalog, self.inventory)

    def test_html_targets_use_resolved_links_and_correct_role_metadata(self):
        hub = next(r for r in self.catalog["courses"] if r["role"] == "hub")
        payload = manager.operation(self.catalog, self.root, self.inventory, "html", hub["id"])
        self.assertNotIn("{{", payload["general"])
        self.assertIn("/course/view.php?id=", payload["general"])
        self.assertEqual("hub", payload["role"])
        self.assertEqual(("", None, ""), (payload["sourceset"], payload["curriculumclass"], payload["subject"]))
        subject = next(r for r in self.catalog["courses"] if r["role"] == "subject")
        selected = manager.operation(self.catalog, self.root, self.inventory, "html", subject["id"])
        self.assertEqual((subject["source_set"], subject["curriculum_class"], subject["subject"]),
                         (selected["sourceset"], selected["curriculumclass"], selected["subject"]))
        with self.assertRaisesRegex(ValueError, "already exists"):
            manager.operation(self.catalog, self.root, self.inventory, "shells", hub["id"])
        self.inventory["courses"] = [item for item in self.inventory["courses"]
                                     if item["idnumber"] != next(
                                         r["idnumber"] for r in self.catalog["courses"]
                                         if r["id"] == hub["subject_course_ids"][0])]
        with self.assertRaisesRegex(ValueError, "Unprovisioned courses referenced"):
            manager.operation(self.catalog, self.root, self.inventory, "html", hub["id"])

    def test_scoped_html_does_not_require_unrelated_catalog_items(self):
        hub = next(r for r in self.catalog["courses"] if r["role"] == "hub")
        allowed = {hub["id"], *hub["subject_course_ids"], hub["assessment_course_id"]}
        idnumbers = {r["idnumber"] for r in self.catalog["courses"] if r["id"] in allowed}
        self.inventory["courses"] = [item for item in self.inventory["courses"] if item["idnumber"] in idnumbers]
        payload = manager.operation(self.catalog, self.root, self.inventory, "html", hub["id"])
        self.assertNotIn("{{", payload["general"])
        self.assertEqual(7, payload["general"].count("/course/view.php?id="))
        subject = next(r for r in self.catalog["courses"] if r["id"] == hub["subject_course_ids"][0])
        selected = manager.operation(self.catalog, self.root, self.inventory, "html", subject["id"])
        self.assertNotIn("{{", selected["summary"])

    def test_category_html_lists_only_provisioned_children(self):
        category = next(r for r in self.catalog["categories"]
                        if sum(c["category_id"] == r["id"] for c in self.catalog["courses"]) > 1)
        children = [r for r in self.catalog["courses"] if r["category_id"] == category["id"]]
        removed = children[0]
        self.inventory["courses"] = [item for item in self.inventory["courses"]
                                     if item["idnumber"] != removed["idnumber"]]
        payload = manager.operation(self.catalog, self.root, self.inventory, "html", category["id"])
        self.assertIn("Only items currently provisioned on this site are listed.", payload["description"])
        self.assertNotIn(removed["name"] if "name" in removed else removed["fullname"], payload["description"])
        self.assertNotIn("{{", payload["description"])

    def test_links_cannot_grant_samples_or_cross_language_access(self):
        edge = self.catalog["enrolment_links"][0]
        payload = manager.link_operation(self.catalog, self.inventory, edge["source_course_id"], edge["target_course_id"])
        self.assertEqual("link", payload["kind"])
        sample = next(r["id"] for r in self.catalog["courses"] if r["role"] == "sample")
        with self.assertRaisesRegex(ValueError, "not an allowed"):
            manager.link_operation(self.catalog, self.inventory, sample, edge["target_course_id"])
        target = next(r for r in self.catalog["courses"] if r["id"] == edge["target_course_id"])
        other_language = next(r for r in self.catalog["courses"]
                              if r["role"] == target["role"] and r["exam"] == target["exam"]
                              and r["language"] != target["language"])
        with self.assertRaisesRegex(ValueError, "not an allowed"):
            manager.link_operation(self.catalog, self.inventory, edge["source_course_id"], other_language["id"])

    def test_keep_response_requires_an_existing_object(self):
        response = {"dryrun": True, "planhash": "c" * 64, "action": "keep",
                    "objectid": 0, "state": "{}"}
        with self.assertRaisesRegex(ValueError, "Invalid catalog"):
            manager.validate_result(response, True)

    def test_transport_uses_catalog_contract_and_remote_apply_policy(self):
        response = {"dryrun": True, "planhash": "c" * 64, "action": "create",
                    "objectid": 0, "state": "{}"}
        client = manager.transport.MoodleClient("https://example.test", "test-token")
        payload = {"kind": "link", "sourceid": 5, "targetid": 6}
        with mock.patch.object(client.opener, "open", return_value=io.BytesIO(json.dumps(response).encode())) as opened:
            manager.request(client, payload)
        fields = parse_qs(opened.call_args.args[0].data.decode())
        self.assertEqual(["local_bosonancecoursemanager_catalog_operation"], fields["wsfunction"])
        self.assertEqual(payload, json.loads(fields["payload"][0]))
        self.assertEqual(["1"], fields["dryrun"])
        with mock.patch.dict(manager.os.environ, {"MOODLE_WRITE_HOSTS": ""}), \
                mock.patch.object(client.opener, "open") as opened:
            with self.assertRaises(manager.transport.ApiError):
                manager.request(client, payload, False, "c" * 64)
            opened.assert_not_called()

    def test_next_shell_selects_missing_parent_before_courses(self):
        client = mock.Mock()
        client.call.side_effect = [
            {"categories": [], "courses": []},
            {"dryrun": True, "planhash": "a" * 64, "action": "create",
             "objectid": 0, "state": "{}"},
        ]
        with mock.patch.object(manager, "snapshot", return_value=(self.catalog, {"catalog_sha256": "b" * 64})):
            result = manager.next_review(self.root, "https://example.test", client, "shells")
        self.assertEqual("category", result["payload"]["kind"])
        self.assertEqual(0, result["payload"]["parentid"])
        self.assertEqual(self.catalog["categories"][0]["id"], result["target"])
        self.assertTrue(client.call.call_args.kwargs["dryrun"])

    def test_next_links_skips_verified_edges_without_writes(self):
        client = mock.Mock()
        client.call.side_effect = [
            self.inventory,
            {"dryrun": True, "planhash": "a" * 64, "action": "keep",
             "objectid": 5, "state": "{}"},
            {"dryrun": True, "planhash": "b" * 64, "action": "create",
             "objectid": 0, "state": "{}"},
        ]
        with mock.patch.object(manager, "snapshot", return_value=(self.catalog, {"catalog_sha256": "c" * 64})):
            result = manager.next_review(self.root, "https://example.test", client, "links")
        edge = self.catalog["enrolment_links"][1]
        self.assertEqual(edge["target_course_id"], result["link_target"])
        self.assertTrue(all(call.kwargs["dryrun"] for call in client.call.call_args_list[1:]))

    def test_failed_apply_stays_pending_and_cannot_be_retried(self):
        data = {"schema_version": 1, "document_type": "bosonance-catalog-operation-review",
                "url": "https://example.test", "site_root": str(self.root),
                "stage": "html", "target": "one", "link_target": None,
                "payload": {"kind": "course"}, "preview": {"planhash": "a" * 64}}
        client = mock.Mock()
        client.call.side_effect = manager.transport.ApiError("Request timed out")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "journal.jsonl"
            with mock.patch.object(manager, "review", return_value=copy.deepcopy(data)):
                with self.assertRaisesRegex(manager.transport.ApiError, "timed out"):
                    manager.apply_review(data, "b" * 64, data["url"], client, path)
                self.assertEqual(["pending"], [json.loads(line)["event"]
                                              for line in path.read_text().splitlines()])
                with self.assertRaisesRegex(ValueError, "uncertain"):
                    manager.apply_review(data, "b" * 64, data["url"], client, path)
        self.assertEqual(1, client.call.call_count)

    def test_stale_review_and_uncertain_journal_stop_without_write(self):
        data = {"schema_version": 1, "document_type": "bosonance-catalog-operation-review",
                "url": "https://example.test", "site_root": str(self.root),
                "stage": "html", "target": "one", "link_target": None, "payload": {},
                "preview": {"planhash": "a" * 64}}
        client = mock.Mock()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "journal.jsonl"
            with mock.patch.object(manager, "review", return_value=dict(data, target="changed")):
                with self.assertRaisesRegex(ValueError, "changed"):
                    manager.apply_review(data, "b" * 64, data["url"], client, path)
            client.call.assert_not_called()
            path.write_text(json.dumps({"event": "pending", "review_sha256": "c" * 64}) + "\n")
            with self.assertRaisesRegex(ValueError, "uncertain"):
                manager.apply_review(data, "b" * 64, data["url"], client, path)
            client.call.assert_not_called()

    def test_recovery_inspects_committed_state_without_replaying(self):
        data = {"schema_version": 1, "document_type": "bosonance-catalog-operation-review",
                "url": "https://example.test", "site_root": str(self.root),
                "catalog_sha256": "d" * 64, "payload": {"kind": "course"}}
        client = mock.Mock()
        client.call.return_value = {"dryrun": True, "planhash": "c" * 64,
                                    "action": "keep", "objectid": 5, "state": "{}"}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "journal.jsonl"
            with path.open("x") as stream:
                stream.write(json.dumps({"event": "pending", "review_sha256": "b" * 64}) + "\n")
            path.chmod(0o600)
            with mock.patch.object(manager, "snapshot", return_value=({}, {"catalog_sha256": "d" * 64})):
                manager.recover_review(data, "b" * 64, data["url"], client, path)
            self.assertTrue(json.loads(path.read_text().splitlines()[-1])["recovered_by_inspection"])
        self.assertTrue(client.call.call_args.kwargs["dryrun"])

    def test_apply_is_journalled_verified_and_not_replayed(self):
        data = {"schema_version": 1, "document_type": "bosonance-catalog-operation-review",
                "url": "https://example.test", "site_root": str(self.root),
                "stage": "html", "target": "one", "link_target": None,
                "payload": {"kind": "course"}, "preview": {"planhash": "a" * 64}}
        client = mock.Mock()
        client.call.side_effect = [
            {"dryrun": False, "planhash": "a" * 64, "action": "update", "objectid": 5, "state": "{}"},
            {"dryrun": True, "planhash": "c" * 64, "action": "keep", "objectid": 5, "state": "{}"},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "journal.jsonl"
            with mock.patch.object(manager, "review", return_value=copy.deepcopy(data)):
                manager.apply_review(data, "b" * 64, data["url"], client, path)
                self.assertEqual(["pending", "completed"],
                                 [json.loads(line)["event"] for line in path.read_text().splitlines()])
                self.assertEqual(0o600, path.stat().st_mode & 0o777)
                with self.assertRaisesRegex(ValueError, "already applied"):
                    manager.apply_review(data, "b" * 64, data["url"], client, path)
        self.assertEqual(2, client.call.call_count)


if __name__ == "__main__":
    unittest.main()
