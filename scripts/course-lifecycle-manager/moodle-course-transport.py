"""Minimal authenticated Moodle REST transport for the course inventory CLI."""

import ipaddress
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


FUNCTION_PREFIX = "local_bosonancecoursemanager_"
WRITE_FUNCTIONS = {
    "catalog_operation",
    "course_shell", "course_adoption", "subject_adoption", "module_adoption", "module_unadoption",
    "course_structure", "managed_delete",
    "catalog_entity_manage",
    "primary_chapter", "pilot_chapter", "pilot_quiz",
    "shared_bank_quiz", "shared_bank_chapter", "primary_bank_quiz", "assessment_quiz",
    "primary_tutorial_resource", "primary_tutorial_resource_delete",
}
LOCAL_ONLY_FUNCTIONS = {"pilot_chapter", "pilot_quiz", "shared_bank_quiz", "shared_bank_chapter"}


def is_loopback_host(hostname):
    if not hostname:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def require_remote_write_allowed(base_url, write_hosts=None):
    try:
        parsed = urlsplit(base_url)
    except ValueError:
        raise ApiError("Invalid Moodle base URL") from None

    hostname = parsed.hostname.lower() if parsed.hostname else None
    if is_loopback_host(hostname):
        return
    try:
        port = parsed.port
    except ValueError:
        raise ApiError("Invalid Moodle base URL") from None
    if parsed.scheme != "https" or not hostname or port not in (None, 443):
        raise ApiError("Remote writes require an HTTPS Moodle URL on port 443")

    configured = os.environ.get("MOODLE_WRITE_HOSTS", "") if write_hosts is None else write_hosts
    allowed = set()
    for host in re.split(r"[\s,]+", configured.strip()):
        if not host:
            continue
        normalized = host.lower()
        try:
            is_ip = bool(ipaddress.ip_address(normalized))
        except ValueError:
            is_ip = False
        if is_ip or not re.fullmatch(
            r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*",
            normalized,
        ):
            raise ApiError("MOODLE_WRITE_HOSTS must contain exact hostnames only, without wildcards, ports, or IP addresses")
        allowed.add(normalized)
    if hostname not in allowed:
        raise ApiError("Remote writes are disabled; add the exact host to MOODLE_WRITE_HOSTS and verify the server policy")


class ApiError(Exception):
    """Raised when a Moodle REST request or response is invalid."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "Redirect refused", headers, fp)


class MoodleClient:
    def __init__(self, base_url, token, timeout=60):
        try:
            parsed = urlsplit(base_url)
        except ValueError:
            raise ApiError("Invalid Moodle base URL") from None

        hostname = parsed.hostname.lower() if parsed.hostname else None
        loopback = hostname == "localhost"
        if hostname and not loopback:
            try:
                loopback = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                pass

        if (
            parsed.scheme not in ("https", "http")
            or not hostname
            or (parsed.scheme == "http" and not loopback)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ApiError("Use HTTPS except for localhost/loopback; URL must not contain credentials, query, or fragment")
        if not token or not token.strip():
            raise ApiError("Set the MOODLE_TOKEN environment variable")
        if timeout <= 0:
            raise ApiError("Timeout must be greater than zero")

        self.endpoint = base_url.rstrip("/") + "/webservice/rest/server.php"
        self.token = token
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())

    def call(self, function, **parameters):
        if function not in ("catalog_operation", "list_catalog", "inspect_managed", "course_shell", "course_adoption", "subject_adoption",
                            "module_adoption", "module_unadoption",
                            "course_structure", "managed_delete", "catalog_entity_snapshot", "catalog_entity_manage",
                            "primary_chapter", "pilot_chapter", "pilot_quiz", "shared_bank_quiz",
                            "shared_bank_chapter", "primary_bank_quiz", "assessment_quiz", "primary_tutorial_resource",
                            "primary_tutorial_resource_delete"):
            raise ApiError("Unsupported course-manager function")
        allowed = {
            "catalog_operation": {"payload", "dryrun", "expectedhash"},
            "list_catalog": set(),
            "inspect_managed": {"courseid"},
            "catalog_entity_snapshot": {"entitytype", "entityid"},
            "catalog_entity_manage": {"entitytype", "operation", "entityid", "expectedname",
                                      "expectedidnumber", "fieldsjson", "dryrun", "expectedhash",
                                      "confirm", "allowpopulated", "allowunmanaged"},
            "course_shell": {"categorypath", "courseid", "identity", "idnumber", "fullname", "shortname",
                             "templatehash", "dryrun", "expectedhash", "allowupdate"},
            "course_adoption": {"courseid", "identity", "nativeidnumber", "fullname", "templatehash",
                                "categorypath", "dryrun", "expectedhash", "approve"},
            "subject_adoption": {"courseid", "sectionid", "identity", "subjectkey", "templatehash",
                                 "dryrun", "expectedhash", "approve", "allowpopulated"},
            "module_adoption": {"courseid", "courseidentity", "templatehash", "identity", "cmid", "modname",
                                "parentidentity", "snapshotsha256", "dryrun", "expectedhash", "approve"},
            "module_unadoption": {"courseid", "courseidentity", "courseidnumber", "identity", "cmid",
                                  "nativeidnumber", "dryrun", "expectedhash", "approve"},
            "course_structure": {"courseid", "templatehash", "desiredjson", "dryrun", "expectedhash"},
            "managed_delete": {"courseid", "courseidnumber", "targettype", "targetid", "targetname",
                               "targetidnumber", "targetmodule", "dryrun", "expectedhash",
                               "confirmdelete", "allowpopulated"},
            "primary_chapter": {"courseid", "templatehash", "chapterid", "title", "chapteridnumber",
                                "quizidnumber", "dryrun", "expectedhash", "allowupdate", "previouschapters"},
            "pilot_chapter": {"courseid", "htmlbase64", "pdfbase64", "dryrun", "expectedhash"},
            "pilot_quiz": {"courseid", "importids", "dryrun", "expectedhash"},
            "shared_bank_quiz": {"quizcmid", "bankcontextid", "importid", "sourcesha256",
                                 "categorypath", "dryrun", "expectedhash", "quizname"},
            "shared_bank_chapter": {"courseid", "bankcontextid", "importid", "sourcesha256",
                                    "categorypath", "chapterid", "title", "dryrun", "expectedhash"},
            "primary_bank_quiz": {"courseid", "chaptercmid", "chapterid", "title", "quizidnumber",
                                  "quizname", "bankcontextid", "categorypath", "imports", "dryrun", "expectedhash",
                                  "quizkind", "questiontype", "secondsperquestion", "graceperiod"},
            "assessment_quiz": {"courseid", "kind", "categorypath", "quizname", "quizidnumber", "bankcontextid",
                                "importid", "sourcesha256", "secondsperquestion", "graceperiod", "dryrun",
                                "expectedhash", "expectedoldname"},
            "primary_tutorial_resource": {"courseid", "chaptercmid", "chapterid", "chaptertitle", "role",
                                          "idnumber", "filename", "contentbase64", "sha256", "dryrun", "expectedhash",
                                          "allowupdate"},
            "primary_tutorial_resource_delete": {"courseid", "chaptercmid", "chapterid", "resourcecmid",
                                                 "idnumber", "expectedsha256", "dryrun", "expectedhash",
                                                 "allowdelete"},
        }[function]
        if set(parameters) - allowed:
            raise ApiError("Unsupported course-manager parameter")
        if function in LOCAL_ONLY_FUNCTIONS and not is_loopback_host(urlsplit(self.endpoint).hostname):
            raise ApiError("Course-content writes are restricted to localhost")
        if function in WRITE_FUNCTIONS and parameters.get("dryrun", True) is not True:
            require_remote_write_allowed(self.endpoint)
        fields = {
            "wstoken": self.token,
            "wsfunction": FUNCTION_PREFIX + function,
            "moodlewsrestformat": "json",
        }
        for key, value in parameters.items():
            if isinstance(value, list):
                for index, item in enumerate(value):
                    if isinstance(item, dict):
                        if function == "primary_bank_quiz" and key == "imports" \
                                and set(item) == {"importid", "sha256"}:
                            fields[f"{key}[{index}][importid]"] = item["importid"]
                            fields[f"{key}[{index}][sha256]"] = item["sha256"]
                        elif function == "course_shell" and key == "categorypath" \
                                and set(item) == {"identity", "idnumber", "name"}:
                            for name, value in item.items():
                                fields[f"{key}[{index}][{name}]"] = value
                        elif function == "course_adoption" and key == "categorypath" \
                                and set(item) == {"categoryid", "name"}:
                            for name, value in item.items():
                                fields[f"{key}[{index}][{name}]"] = value
                        else:
                            raise ApiError("Unsupported nested course-manager parameter")
                    else:
                        fields[f"{key}[{index}]"] = item
            else:
                fields[key] = int(value) if isinstance(value, bool) else value
        request = Request(
            self.endpoint,
            data=urlencode(fields).encode("utf-8"),
            headers={"Accept": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read()
        except HTTPError as exc:
            raise ApiError(f"Moodle request failed with HTTP {exc.code}; redirects are not followed") from None
        except (URLError, TimeoutError, OSError):
            raise ApiError("Moodle request failed; check the URL, service, and network connection") from None

        try:
            result = json.loads(body)
        except (UnicodeError, json.JSONDecodeError):
            raise ApiError("Moodle did not return valid JSON") from None

        if isinstance(result, dict) and ("exception" in result or "error" in result):
            code = str(result.get("errorcode", "unknown")).replace(self.token, "[redacted]")
            message = str(result.get("message") or result.get("error") or "Moodle API error")
            message = message.replace(self.token, "[redacted]")
            raise ApiError(f"{code}: {message}")
        return result
