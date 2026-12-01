"""Read-only REST transport for Moodle core web-service functions."""

import ipaddress
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


READ_FUNCTIONS = {
    "core_course_get_categories",
    "core_course_get_courses_by_field",
    "core_course_get_contents",
}


class ApiError(Exception):
    """Raised when a Moodle REST request or response is invalid."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "Redirect refused", headers, fp)


class MoodleClient:
    def __init__(self, base_url, token, timeout=60):
        try:
            parsed = urlsplit(base_url)
            parsed.port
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

    def call(self, function, parameters=None):
        if function not in READ_FUNCTIONS:
            raise ApiError("Unsupported Moodle core function; this CLI only calls read functions")
        fields = {
            "wstoken": self.token,
            "wsfunction": function,
            "moodlewsrestformat": "json",
        }
        fields.update(parameters or {})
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
