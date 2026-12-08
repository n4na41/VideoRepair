"""Offline checks of release discovery, version ordering and cache behavior.

All HTTP responses are constructed in memory. This module must never contact
GitHub: both ordinary and error-path requests are intercepted by the tests.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import Message
import io
import json
from pathlib import Path
import sys
import threading
import urllib.error
from urllib.parse import quote

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import update_checker as updates  # noqa: E402

REPOSITORY_URL = "https://github.com/n4na41/VideoRepair"
LATEST_API_URL = "https://api.github.com/repos/n4na41/VideoRepair/releases/latest"
CHECK_TIME = datetime(2026, 12, 8, 4, 5, 6, tzinfo=timezone.utc)
REQUIRED_RESULT_KEYS = {
    "status", "current_version", "latest_version", "release_url", "release_name",
    "release_notes", "message", "checked_at", "cached", "repository_url",
}


def release(tag="v0.0.2", **overrides):
    value = {
        "tag_name": tag,
        "name": "VideoRepair 0.0.2",
        "body": "Release notes\nPlain text, including <script>alert(1)</script>.",
        "html_url": f"{REPOSITORY_URL}/releases/tag/{quote(tag, safe='')}",
        "draft": False,
        "prerelease": False,
    }
    value.update(overrides)
    return value


class HttpResponse:
    """A urllib-like response which respects the requested read-size limit."""

    def __init__(self, payload, *, url=LATEST_API_URL, headers=None, status=200):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode("utf-8")
        self.stream = io.BytesIO(payload)
        self.headers = Message()
        for name, value in {"Content-Type": "application/json", **(headers or {})}.items():
            self.headers[name] = str(value)
        self.url = url
        self.status = status
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return self.stream.read(size)

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.stream.close()


class OfflineOpener:
    """Thread-safe network substitute; unexpected extra requests fail loudly."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, request, *args, **kwargs):
        with self.lock:
            self.calls.append((request, args, kwargs))
            if not self.outcomes:
                raise AssertionError("Unexpected HTTP request: no offline outcome remains")
            outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class MonotonicClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def checker_for(*outcomes, current_version="0.0.1", clock=None):
    opener = OfflineOpener(*outcomes)
    clock = clock or MonotonicClock()
    checker = updates.UpdateChecker(current_version=current_version, opener=opener,
                                    clock=clock, wall_clock=lambda: CHECK_TIME)
    return checker, opener, clock


def assert_result(result, status, *, current="0.0.1", cached=False):
    assert REQUIRED_RESULT_KEYS <= result.keys()
    assert result["status"] == status
    assert result["current_version"] == current
    assert result["cached"] is cached
    assert result["repository_url"] == REPOSITORY_URL
    assert isinstance(result["message"], str) and result["message"]
    checked = datetime.fromisoformat(result["checked_at"].replace("Z", "+00:00"))
    assert checked == CHECK_TIME
    assert checked.utcoffset().total_seconds() == 0
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("value,expected", [
    ("0.0.1", (0, 0, 1, ())),
    ("v0.0.2", (0, 0, 2, ())),
    ("0.0.10", (0, 0, 10, ())),
    ("1.2.3-alpha.1", (1, 2, 3, ("alpha", "1"))),
    ("v1.2.3-rc.10+sha.001", (1, 2, 3, ("rc", "10"))),
    ("1.2.3+build.7", (1, 2, 3, ())),
])
def test_semver_parser_keeps_prerelease_and_ignores_build_metadata(value, expected):
    assert updates.parse_version(value) == expected


@pytest.mark.parametrize("value", [
    "", "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "-1.2.3", "version1.2.3",
    "1.2.3-", "1.2.3-alpha..1", "1.2.3-01", "1.2.3+", "1.2.3+build..1", None, 42,
])
def test_semver_parser_rejects_malformed_versions(value):
    with pytest.raises((ValueError, TypeError)):
        updates.parse_version(value)


@pytest.mark.parametrize("left,right,expected", [
    ("0.0.1", "0.0.2", -1),
    ("v0.0.2", "0.0.1", 1),
    ("0.0.10", "0.0.9", 1),
    ("0.1.0", "0.0.99", 1),
    ("2.0.0", "1.99.99", 1),
    ("0.0.1", "v0.0.1", 0),
    ("1.2.3+one", "1.2.3+two", 0),
    ("1.0.0-alpha", "1.0.0-alpha.1", -1),
    ("1.0.0-alpha.1", "1.0.0-alpha.beta", -1),
    ("1.0.0-beta.9", "1.0.0-beta.10", -1),
    ("1.0.0-beta.11", "1.0.0-rc.1", -1),
    ("1.0.0-rc.1", "1.0.0", -1),
    ("1.0.0-1", "1.0.0-alpha", -1),
])
def test_version_comparison_follows_semver_precedence(left, right, expected):
    assert updates.compare_versions(left, right) == expected
    assert updates.compare_versions(right, left) == -expected


def test_stable_release_update_uses_official_endpoint_and_preserves_text_fields():
    payload = release(name="<img src=x> VideoRepair 0.0.2", body="First line\n<script>alert(1)</script>")
    checker, opener, _clock = checker_for(HttpResponse(payload))

    result = checker.check()

    assert_result(result, "update_available")
    assert result["latest_version"] == "0.0.2"
    assert result["release_url"] == payload["html_url"]
    assert result["release_name"] == payload["name"]
    assert result["release_notes"] == payload["body"]
    assert len(opener.calls) == 1
    request, _args, kwargs = opener.calls[0]
    assert request.full_url == LATEST_API_URL
    assert request.get_method() == "GET"
    assert kwargs["timeout"] == 5


@pytest.mark.parametrize("current,tag,status", [
    ("0.0.1", "0.0.2", "update_available"),
    ("0.0.9", "v0.0.10", "update_available"),
    ("0.0.2", "v0.0.2", "up_to_date"),
    ("0.0.3", "v0.0.2", "up_to_date"),
    ("0.0.2+local.7", "v0.0.2+published.8", "up_to_date"),
])
def test_release_version_comparison_reports_updates_only_for_newer_versions(current, tag, status):
    checker, _opener, _clock = checker_for(HttpResponse(release(tag)), current_version=current)

    result = checker.check()

    assert_result(result, status, current=current)
    assert updates.compare_versions(result["latest_version"], tag) == 0


def test_percent_encoded_official_tag_url_is_accepted():
    tag = "v0.0.2+build.7"
    url = f"{REPOSITORY_URL}/releases/tag/{quote(tag, safe='')}"
    checker, _opener, _clock = checker_for(HttpResponse(release(tag, html_url=url)))

    result = checker.check()

    assert_result(result, "update_available")
    assert result["release_url"] == url


def test_missing_optional_release_text_is_normalized_to_strings():
    checker, _opener, _clock = checker_for(HttpResponse(release(name=None, body=None)))

    result = checker.check()

    assert_result(result, "update_available")
    assert result["release_name"] == "v0.0.2"
    assert result["release_notes"] == ""


@pytest.mark.parametrize("change", [
    {"tag_name": "not-a-version"}, {"tag_name": "v01.0.2"},
    {"tag_name": "v0.0.2-rc.1"}, {"tag_name": None},
    {"draft": True}, {"prerelease": True}, {"draft": "false"},
    {"prerelease": 0}, {"draft": None}, {"name": ["not text"]},
    {"body": {"not": "text"}},
])
def test_invalid_or_nonstable_release_is_rejected_instead_of_claiming_current(change):
    checker, _opener, _clock = checker_for(HttpResponse(release(**change)))

    assert_result(checker.check(), "invalid_release")


@pytest.mark.parametrize("missing", ["tag_name", "html_url", "draft", "prerelease"])
def test_missing_release_identity_and_stable_flags_are_rejected(missing):
    payload = release()
    del payload[missing]
    checker, _opener, _clock = checker_for(HttpResponse(payload))

    assert_result(checker.check(), "invalid_release")


@pytest.mark.parametrize("payload", [None, [], "release", 7])
def test_release_json_requires_an_object(payload):
    checker, _opener, _clock = checker_for(HttpResponse(payload))

    assert_result(checker.check(), "invalid_release")


@pytest.mark.parametrize("url", [
    "https://example.com/n4na41/VideoRepair/releases/tag/v0.0.2",
    "https://github.com.evil.example/n4na41/VideoRepair/releases/tag/v0.0.2",
    "https://github.com/another/VideoRepair/releases/tag/v0.0.2",
    "https://github.com/n4na41/OtherRepo/releases/tag/v0.0.2",
    "http://github.com/n4na41/VideoRepair/releases/tag/v0.0.2",
    "https://github.com/n4na41/VideoRepair/releases/tag/v0.0.3",
    "https://github.com/n4na41/VideoRepair/releases/tag/v0.0.2?redirect=evil",
    "https://github.com/n4na41/VideoRepair/releases/tag/v0.0.2#other",
    "https://github.com@evil.example/n4na41/VideoRepair/releases/tag/v0.0.2",
    "javascript:alert(1)", None,
])
def test_release_url_must_match_the_official_repository_and_returned_tag(url):
    checker, _opener, _clock = checker_for(HttpResponse(release(html_url=url)))

    result = checker.check()

    assert_result(result, "invalid_release")
    assert result["release_url"] != url or url is None


@pytest.mark.parametrize("url", [
    "https://example.com/releases/latest",
    "https://api.github.com/repos/another/VideoRepair/releases/latest",
    LATEST_API_URL + "?redirected=true",
])
def test_redirected_api_responses_are_rejected(url):
    checker, _opener, _clock = checker_for(HttpResponse(release(), url=url))

    assert_result(checker.check(), "invalid_release")


def http_error(code):
    return urllib.error.HTTPError(LATEST_API_URL, code, "Offline HTTP error", {}, io.BytesIO(b"offline error"))


@pytest.mark.parametrize("status", [404, 403, 429, 500, 503])
def test_http_errors_distinguish_no_release_from_network_unavailability(status):
    checker, _opener, _clock = checker_for(http_error(status))

    result = checker.check()

    assert_result(result, "no_release" if status == 404 else "unavailable")
    assert result["latest_version"] is None


@pytest.mark.parametrize("status", [200, 302, 403, 404, 429, 500])
def test_explicit_response_status_is_checked_before_release_payload(status):
    checker, _opener, _clock = checker_for(HttpResponse(release(), status=status))

    result = checker.check()

    expected = "update_available" if status == 200 else "no_release" if status == 404 else "unavailable"
    assert_result(result, expected)


@pytest.mark.parametrize("failure", [
    TimeoutError("Offline timeout"),
    urllib.error.URLError("Offline DNS failure"),
    OSError("Offline connection reset"),
])
def test_network_failures_remain_unavailable_instead_of_reporting_up_to_date(failure):
    checker, _opener, _clock = checker_for(failure)

    assert_result(checker.check(), "unavailable")


@pytest.mark.parametrize("payload", [b"{not valid JSON", b"", b"\xff\xfe\xfa"])
def test_bad_json_or_text_encoding_is_an_invalid_release(payload):
    checker, _opener, _clock = checker_for(HttpResponse(payload))

    assert_result(checker.check(), "invalid_release")


def test_response_body_limit_is_enforced_by_a_bounded_read():
    response = HttpResponse(b" " * (updates.MAX_RESPONSE_BYTES + 2))
    checker, _opener, _clock = checker_for(response)

    result = checker.check()

    assert_result(result, "invalid_release")
    assert response.read_sizes == [updates.MAX_RESPONSE_BYTES + 1]


def test_oversized_valid_json_is_rejected_even_when_it_describes_a_valid_release():
    payload = release(body="x" * updates.MAX_RESPONSE_BYTES)
    checker, _opener, _clock = checker_for(HttpResponse(payload))

    assert_result(checker.check(), "invalid_release")


@pytest.mark.parametrize("outcome,status", [
    (lambda: HttpResponse(release()), "update_available"),
    (lambda: http_error(404), "no_release"),
])
def test_normal_results_are_cached_for_six_hours_and_caller_mutation_cannot_poison_cache(outcome, status):
    checker, opener, clock = checker_for(outcome(), HttpResponse(release("v0.0.3")))
    first = checker.check()
    assert_result(first, status)
    first["message"] = "Do not store caller changes"
    first["status"] = "caller poison"

    clock.advance(59)
    cached = checker.check()
    assert_result(cached, status, cached=True)
    assert cached["message"] != first["message"]
    clock.advance(21600 - 59 - 0.1)
    assert_result(checker.check(), status, cached=True)
    assert len(opener.calls) == 1
    clock.advance(0.2)
    refreshed = checker.check()
    assert_result(refreshed, "update_available")
    assert refreshed["latest_version"] == "0.0.3"
    assert len(opener.calls) == 2


@pytest.mark.parametrize("outcome,status", [
    (lambda: http_error(403), "unavailable"),
    (lambda: HttpResponse(b"broken JSON"), "invalid_release"),
])
def test_error_results_retry_after_five_minutes_without_a_request_on_every_call(outcome, status):
    checker, opener, clock = checker_for(outcome(), HttpResponse(release()))
    assert_result(checker.check(), status)
    clock.advance(299.9)
    assert_result(checker.check(), status, cached=True)
    assert len(opener.calls) == 1
    clock.advance(0.2)

    assert_result(checker.check(), "update_available")
    assert len(opener.calls) == 2


def test_force_refresh_is_limited_to_one_network_attempt_per_sixty_seconds():
    checker, opener, clock = checker_for(HttpResponse(release()), HttpResponse(release("v0.0.3")),
                                        HttpResponse(release("v0.0.4")))
    assert_result(checker.check(), "update_available")
    for _ in range(3):
        assert_result(checker.check(force=True), "update_available", cached=True)
    assert len(opener.calls) == 1
    clock.advance(59.9)
    assert_result(checker.check(force=True), "update_available", cached=True)
    clock.advance(0.2)

    refreshed = checker.check(force=True)

    assert_result(refreshed, "update_available")
    assert refreshed["latest_version"] == "0.0.3"
    assert len(opener.calls) == 2
    assert_result(checker.check(force=True), "update_available", cached=True)
    clock.advance(60.1)
    assert checker.check(force=True)["latest_version"] == "0.0.4"
    assert len(opener.calls) == 3


def test_force_limit_also_applies_to_a_failed_network_attempt():
    checker, opener, clock = checker_for(http_error(429), HttpResponse(release()))
    assert_result(checker.check(), "unavailable")
    clock.advance(59.9)
    assert_result(checker.check(force=True), "unavailable", cached=True)
    assert len(opener.calls) == 1
    clock.advance(0.2)

    assert_result(checker.check(force=True), "update_available")
    assert len(opener.calls) == 2


def test_concurrent_requests_share_one_network_result_under_the_instance_lock():
    entered = threading.Event()
    release_request = threading.Event()
    callers_ready = threading.Barrier(5)
    calls = []
    calls_lock = threading.Lock()

    def delayed_opener(request, *, timeout):
        with calls_lock:
            calls.append((request, timeout))
        entered.set()
        assert release_request.wait(5), "Test failed to release its offline response"
        return HttpResponse(release())

    clock = MonotonicClock()
    checker = updates.UpdateChecker(opener=delayed_opener, clock=clock, wall_clock=lambda: CHECK_TIME)

    def call_check():
        callers_ready.wait(timeout=5)
        return checker.check()

    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = [workers.submit(call_check) for _ in range(4)]
        callers_ready.wait(timeout=5)
        try:
            assert entered.wait(5)
        finally:
            release_request.set()
        results = [future.result(timeout=5) for future in futures]

    assert len(calls) == 1
    assert sum(result["cached"] is False for result in results) == 1
    for result in results:
        assert_result(result, "update_available", cached=result["cached"])


def test_update_api_get_parameters_metadata_and_json_text_are_consistent(monkeypatch):
    from fastapi.testclient import TestClient
    import app as api
    import version

    checker, opener, clock = checker_for(HttpResponse(release()), HttpResponse(release("v0.0.3")))
    monkeypatch.setattr(api, "UPDATE_CHECKER", checker)
    with TestClient(api.app) as client:
        metadata = client.get("/api/info")
        assert metadata.status_code == 200
        info = metadata.json()
        assert info["version"] == version.VERSION == "0.0.1"
        assert info["repository_url"] == version.REPOSITORY_URL == REPOSITORY_URL
        assert info["author"] == version.AUTHOR == "n4na41"
        assert version.RELEASES_URL == REPOSITORY_URL + "/releases"
        assert info["updates_url"] == "/api/updates"
        assert opener.calls == [], "Reading app metadata must not trigger a network request"

        response = client.get(info["updates_url"])
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert_result(response.json(), "update_available")
        assert response.json()["release_notes"] == release()["body"]
        assert_result(client.get("/api/updates?force=false").json(), "update_available", cached=True)
        assert_result(client.get("/api/updates?force=true").json(), "update_available", cached=True)
        clock.advance(60.1)
        forced = client.get("/api/updates?force=true")
        assert_result(forced.json(), "update_available")
        assert forced.json()["latest_version"] == "0.0.3"
        assert len(opener.calls) == 2
        assert client.get("/api/updates?force=not-a-bool").status_code == 422
        assert len(opener.calls) == 2
        assert client.post("/api/updates").status_code == 405


@pytest.mark.parametrize("outcome,status", [
    (lambda: http_error(404), "no_release"),
    (lambda: http_error(403), "unavailable"),
    (lambda: HttpResponse(release(draft=True)), "invalid_release"),
])
def test_update_api_returns_failure_status_explicitly_without_claiming_up_to_date(monkeypatch, outcome, status):
    from fastapi.testclient import TestClient
    import app as api

    checker, opener, _clock = checker_for(outcome())
    monkeypatch.setattr(api, "UPDATE_CHECKER", checker)
    with TestClient(api.app) as client:
        response = client.get("/api/updates")

    assert response.status_code == 200
    assert_result(response.json(), status)
    assert response.json()["status"] != "up_to_date"
    assert len(opener.calls) == 1
