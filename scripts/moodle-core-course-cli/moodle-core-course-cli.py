import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys


TRANSPORT = Path(__file__).with_name("moodle-core-transport.py")
SPEC = importlib.util.spec_from_file_location("moodle_core_transport", TRANSPORT)
if SPEC is None or SPEC.loader is None:
    raise ImportError(f"Cannot load Moodle transport from {TRANSPORT}")
transport = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transport)
ApiError = transport.ApiError
MoodleClient = transport.MoodleClient


def positive_int(value):
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if result <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return result


def nonnegative_int(value):
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if result < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return result


def validate_categories(result):
    if not isinstance(result, list):
        raise ApiError("Moodle returned an invalid category list")
    seen = set()
    for category in result:
        if (
            not isinstance(category, dict)
            or type(category.get("id")) is not int
            or category["id"] <= 0
            or category["id"] in seen
            or type(category.get("parent")) is not int
            or not isinstance(category.get("name"), str)
        ):
            raise ApiError("Moodle returned an invalid category record")
        seen.add(category["id"])
    return result


def validate_courses(result):
    if not isinstance(result, dict) or not isinstance(result.get("courses"), list):
        raise ApiError("Moodle returned an invalid course response")
    if not isinstance(result.get("warnings"), list):
        raise ApiError("Moodle returned invalid course warnings")
    seen = set()
    for course in result["courses"]:
        if (
            not isinstance(course, dict)
            or type(course.get("id")) is not int
            or course["id"] <= 0
            or course["id"] in seen
            or type(course.get("categoryid")) is not int
            or not isinstance(course.get("fullname"), str)
            or not isinstance(course.get("shortname"), str)
        ):
            raise ApiError("Moodle returned an invalid course record")
        seen.add(course["id"])
    return result


def validate_contents(result):
    if not isinstance(result, list) or any(
        not isinstance(section, dict) or not isinstance(section.get("modules", []), list)
        for section in result
    ):
        raise ApiError("Moodle returned invalid course contents")
    return result


def get_categories(client, category_id=None, parent_id=None):
    criteria = []
    if category_id is not None:
        criteria.append(("id", category_id))
    elif parent_id is not None:
        criteria.append(("parent", parent_id))

    parameters = {"addsubcategories": 0 if category_id is not None else 1}
    for index, (key, value) in enumerate(criteria):
        parameters[f"criteria[{index}][key]"] = key
        parameters[f"criteria[{index}][value]"] = value
    result = validate_categories(client.call("core_course_get_categories", parameters))
    if category_id is not None and (
        len(result) != 1 or result[0]["id"] != category_id
    ):
        raise ApiError(f"No category found with ID {category_id}")
    return result


def get_courses(client, category_id=None):
    field = "category" if category_id is not None else ""
    value = category_id if category_id is not None else ""
    return validate_courses(client.call(
        "core_course_get_courses_by_field",
        {"field": field, "value": value},
    ))


def get_courses_by_field(client, field, value=""):
    supported_fields = {"id", "ids", "shortname", "idnumber", "category", "sectionid"}
    if field == "all":
        if value:
            raise ApiError("Do not provide --value when --field is all")
        field = ""
    elif field not in supported_fields:
        raise ApiError(f"Unsupported course field: {field}")
    elif not value.strip():
        raise ApiError(f"--value is required when --field is {field}")

    return validate_courses(client.call(
        "core_course_get_courses_by_field",
        {"field": field, "value": value},
    ))


def get_course(client, course_id, with_contents):
    result = get_courses_by_id(client, course_id)
    if len(result["courses"]) != 1 or result["courses"][0]["id"] != course_id:
        raise ApiError(f"No course found with ID {course_id}")
    course = result["courses"][0]
    if not with_contents:
        return course
    contents = validate_contents(client.call("core_course_get_contents", {"courseid": course_id}))
    return {"course": course, "contents": contents}


def get_courses_by_id(client, course_id):
    return validate_courses(client.call(
        "core_course_get_courses_by_field",
        {"field": "id", "value": course_id},
    ))

def select_shared_bank(discovery, cmid, site_url):
    if (not isinstance(discovery, dict) or type(discovery.get("schema_version")) is not int
            or discovery["schema_version"] != 1
            or discovery.get("document_type") != "moodle-shared-bank-discovery"
            or discovery.get("readonly") is not True or discovery.get("site_url") != site_url
            or type(discovery.get("courseid")) is not int or discovery["courseid"] <= 0
            or not isinstance(discovery.get("banks"), list)):
        raise ApiError("Invalid shared-bank discovery or Moodle site mismatch")
    MoodleClient(site_url, "url-validation-only")
    seen, contexts = set(), set()
    for bank in discovery["banks"]:
        if (not isinstance(bank, dict) or bank.get("modname") != "qbank"
                or any(type(bank.get(key)) is not int or bank[key] <= 0
                       for key in ("courseid", "cmid", "contextid", "instance"))
                or not isinstance(bank.get("name"), str)
                or bank["courseid"] != discovery["courseid"]
                or bank["cmid"] in seen or bank["contextid"] in contexts):
            raise ApiError("Invalid or duplicate shared-bank module/context identity")
        seen.add(bank["cmid"])
        contexts.add(bank["contextid"])
    matches = [bank for bank in discovery["banks"] if bank["cmid"] == cmid]
    if len(matches) != 1:
        raise ApiError("Select an existing shared qbank module; quiz-private banks are not eligible")
    return matches[0]


def get_question_banks(client, course_id):
    snapshot = get_course(client, course_id, True)
    banks = []
    for section in snapshot["contents"]:
        for module in section.get("modules", []):
            if not isinstance(module, dict):
                raise ApiError("Invalid native module record")
            if module.get("modname") == "qbank":
                banks.append({"courseid": course_id, "cmid": module.get("id"),
                              "contextid": module.get("contextid"), "instance": module.get("instance"),
                              "name": module.get("name"), "modname": "qbank"})
    report = {"schema_version": 1, "document_type": "moodle-shared-bank-discovery", "readonly": True,
              "site_url": client.endpoint.removesuffix("/webservice/rest/server.php"),
              "courseid": course_id, "banks": banks,
              "limitations": ["Only the selected course and caller-visible modules are inspected.",
                              "Bank visibility does not prove question-use permissions or import provenance."]}
    for bank in banks:
        select_shared_bank(report, bank["cmid"], report["site_url"])
    report["banks"] = sorted(banks, key=lambda bank: bank["cmid"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read Moodle categories, courses, and course contents through native core web services."
    )
    parser.add_argument("--url", default=os.environ.get("MOODLE_URL"), help="Moodle base URL")
    parser.add_argument("--timeout", type=positive_int, default=60, help="Request timeout in seconds")
    subparsers = parser.add_subparsers(dest="command", required=True)

    categories = subparsers.add_parser("categories", help="List categories or get one category by ID")
    category_filter = categories.add_mutually_exclusive_group()
    category_filter.add_argument("--id", type=positive_int, help="Return one category and no subcategories")
    category_filter.add_argument("--parent-id", type=nonnegative_int, help="Filter categories by parent ID (0 for roots)")

    courses = subparsers.add_parser("courses", help="List courses, optionally in one category")
    courses.add_argument("--category-id", type=positive_int, help="Filter by category ID")

    courses_by_field = subparsers.add_parser(
        "get-courses-by-field",
        help="Call core_course_get_courses_by_field with a supported field/value",
    )
    courses_by_field.add_argument(
        "--field",
        choices=("all", "id", "ids", "shortname", "idnumber", "category", "sectionid"),
        default="all",
        help="Course field to match; all returns courses visible to the account (default: all)",
    )
    courses_by_field.add_argument(
        "--value",
        default="",
        help="Value for the selected field; for ids, provide comma-separated course IDs",
    )

    course = subparsers.add_parser("course", help="Get a course by ID")
    course.add_argument("--id", type=positive_int, required=True, help="Moodle course ID")
    course.add_argument(
        "--with-contents",
        action="store_true",
        help="Also include sections and activities (requires core_course_get_contents access)",
    )
    banks = subparsers.add_parser("question-banks", help="Discover shared qbank modules and exact contexts in one course")
    banks.add_argument("--course-id", type=positive_int, required=True)

    args = parser.parse_args(argv)
    if not args.url:
        parser.error("provide --url or set MOODLE_URL")

    client = MoodleClient(args.url, os.environ.get("MOODLE_TOKEN"), args.timeout)
    if args.command == "categories":
        result = get_categories(client, args.id, args.parent_id)
    elif args.command == "courses":
        result = get_courses(client, args.category_id)
    elif args.command == "get-courses-by-field":
        result = get_courses_by_field(client, args.field, args.value)
    elif args.command == "question-banks":
        result = get_question_banks(client, args.course_id)
    else:
        result = get_course(client, args.id, args.with_contents)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
