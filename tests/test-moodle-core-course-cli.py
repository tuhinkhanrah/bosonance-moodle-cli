import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "moodle-core-course-cli"
SPEC = importlib.util.spec_from_file_location("moodle_core_course_cli", SCRIPTS / "moodle-core-course-cli.py")
moodle_core_course_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(moodle_core_course_cli)


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def call(self, function, parameters=None):
        self.calls.append((function, parameters))
        return next(self.responses)


class MoodleCoreCourseCliTests(unittest.TestCase):
    def test_shared_bank_discovery_preserves_exact_module_context_and_excludes_quizzes(self):
        client = FakeClient([
            {"courses": [{"id": 4, "categoryid": 1, "fullname": "Question library", "shortname": "library"}],
             "warnings": []},
            [{"modules": [{"id": 8, "contextid": 25, "instance": 2, "name": "Shared", "modname": "qbank"},
                          {"id": 9, "contextid": 26, "instance": 3, "name": "Private", "modname": "quiz"}]}],
        ])
        client.endpoint = "http://localhost/webservice/rest/server.php"
        result = moodle_core_course_cli.get_question_banks(client, 4)
        self.assertEqual([25], [bank["contextid"] for bank in result["banks"]])
        self.assertEqual(8, moodle_core_course_cli.select_shared_bank(result, 8, "http://localhost")["cmid"])
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "quiz-private"):
            moodle_core_course_cli.select_shared_bank(result, 9, "http://localhost")
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "site mismatch"):
            moodle_core_course_cli.select_shared_bank(result, 8, "https://other.example")
        result["banks"][0]["contextid"] = None
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "context identity"):
            moodle_core_course_cli.select_shared_bank(result, 8, "http://localhost")

    def test_categories_can_be_filtered_by_parent(self):
        client = FakeClient([[
            {"id": 8, "parent": 3, "name": "Physics", "path": "/3/8", "depth": 2},
        ]])
        result = moodle_core_course_cli.get_categories(client, parent_id=3)
        self.assertEqual([8], [item["id"] for item in result])
        self.assertEqual(
            ("core_course_get_categories", {
                "addsubcategories": 1,
                "criteria[0][key]": "parent",
                "criteria[0][value]": 3,
            }),
            client.calls[0],
        )

    def test_courses_can_be_filtered_by_category(self):
        client = FakeClient([{
            "courses": [{
                "id": 20, "categoryid": 8, "fullname": "Physics", "shortname": "physics",
            }],
            "warnings": [],
        }])
        result = moodle_core_course_cli.get_courses(client, category_id=8)
        self.assertEqual(20, result["courses"][0]["id"])
        self.assertEqual(
            ("core_course_get_courses_by_field", {"field": "category", "value": 8}),
            client.calls[0],
        )

    def test_explicit_courses_by_field_passes_native_field_and_value(self):
        response = {"courses": [], "warnings": []}
        client = FakeClient([response])
        result = moodle_core_course_cli.get_courses_by_field(client, "shortname", "neet-c12-en")
        self.assertEqual(response, result)
        self.assertEqual(
            ("core_course_get_courses_by_field", {"field": "shortname", "value": "neet-c12-en"}),
            client.calls[0],
        )

    def test_explicit_courses_by_field_maps_all_to_empty_field(self):
        client = FakeClient([{"courses": [], "warnings": []}])
        moodle_core_course_cli.get_courses_by_field(client, "all")
        self.assertEqual(
            ("core_course_get_courses_by_field", {"field": "", "value": ""}),
            client.calls[0],
        )

    def test_explicit_courses_by_field_requires_value_for_filter(self):
        client = FakeClient([])
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "--value is required"):
            moodle_core_course_cli.get_courses_by_field(client, "id")
        self.assertEqual([], client.calls)

    def test_course_details_optionally_includes_contents(self):
        client = FakeClient([
            {
                "courses": [{
                    "id": 20, "categoryid": 8, "fullname": "Physics", "shortname": "physics",
                }],
                "warnings": [],
            },
            [{"id": 55, "name": "Mechanics", "modules": []}],
        ])
        result = moodle_core_course_cli.get_course(client, 20, True)
        self.assertEqual(20, result["course"]["id"])
        self.assertEqual("Mechanics", result["contents"][0]["name"])
        self.assertEqual("core_course_get_contents", client.calls[1][0])

    def test_missing_course_id_is_reported(self):
        client = FakeClient([{"courses": [], "warnings": []}])
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "No course found"):
            moodle_core_course_cli.get_course(client, 404, False)

    def test_category_id_must_match_requested_category(self):
        client = FakeClient([[
            {"id": 8, "parent": 3, "name": "Physics", "path": "/3/8", "depth": 2},
        ]])
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "No category found"):
            moodle_core_course_cli.get_categories(client, category_id=9)

    def test_only_localhost_allows_plain_http(self):
        client = moodle_core_course_cli.MoodleClient("http://localhost", "test-token")
        self.assertEqual("http://localhost/webservice/rest/server.php", client.endpoint)
        with self.assertRaisesRegex(moodle_core_course_cli.ApiError, "Use HTTPS"):
            moodle_core_course_cli.MoodleClient("http://bosonance.com", "test-token")

    def test_cli_invokes_native_function_and_prints_json(self):
        course = {
            "id": 20, "categoryid": 8, "fullname": "Physics", "shortname": "physics",
        }
        with patch.object(moodle_core_course_cli, "MoodleClient") as client_class:
            client_class.return_value.call.return_value = {"courses": [course], "warnings": []}
            with patch.dict("os.environ", {"MOODLE_TOKEN": "test-token"}):
                with patch("builtins.print") as print_mock:
                    moodle_core_course_cli.main(["--url", "http://localhost", "courses"])
        client_class.return_value.call.assert_called_once_with(
            "core_course_get_courses_by_field", {"field": "", "value": ""}
        )
        self.assertIn("physics", print_mock.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
