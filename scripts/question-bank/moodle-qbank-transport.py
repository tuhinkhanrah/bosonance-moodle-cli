"""Question-bank API adapter and contracts; HTTP transport lives in scripts/shared."""

import importlib.util
from pathlib import Path
import sys


_spec = importlib.util.spec_from_file_location(
    "moodle_transport", Path(__file__).resolve().parent.parent / "shared" / "moodle-transport.py"
)
if _spec is None or _spec.loader is None:
    raise ImportError("Cannot load the shared Moodle transport")
if _spec.name in sys.modules:
    _transport = sys.modules[_spec.name]
else:
    _transport = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_transport)
    sys.modules[_spec.name] = _transport

ApiError = _transport.ApiError
NoRedirect = _transport.NoRedirect
PREFIX = "local_bosonanceqbank_"
STATUSES = ("ready", "draft", "hidden", "all")
SUMMARY_KEYS = {"questionid", "entryid", "categoryid", "version", "status", "name", "qtype", "timemodified"}
CONTENT_KEYS = {"questiontext", "questiontextformat", "generalfeedback", "generalfeedbackformat"}


class MoodleClient(_transport.MoodleClient):
    function_prefix = PREFIX

    def upload_draft(self, filename, content, *, content_type="text/xml", itemid=0):
        return super().upload_draft(filename, content, content_type=content_type, itemid=itemid)


def is_int(value, minimum=0):
    return type(value) is int and value >= minimum


def valid_import_tags(tags):
    if not isinstance(tags, list):
        return False
    ids, names = set(), set()
    for tag in tags:
        if (not isinstance(tag, dict) or not is_int(tag.get("id"))
                or not is_int(tag.get("collectionid"), 1)
                or not isinstance(tag.get("name"), str) or not tag["name"].strip()
                or type(tag.get("isstandard")) is not bool):
            return False
        action = tag.get("action", "reuse")
        if (action not in ("reuse", "create") or (tag["id"] == 0) != (action == "create")
                or (action == "create" and tag["isstandard"])):
            return False
        name = (tag["collectionid"], tag["name"].lower())
        if name in names or (tag["id"] and tag["id"] in ids):
            return False
        names.add(name)
        if tag["id"]:
            ids.add(tag["id"])
    return True
