"""Read stable GitHub Releases metadata; never download or install an update."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import re
import threading
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from version import APP_NAME, RELEASES_URL, REPOSITORY_URL, VERSION


API_URL = "https://api.github.com/repos/n4na41/VideoRepair/releases/latest"
CACHE_SECONDS = 6 * 60 * 60
ERROR_CACHE_SECONDS = 5 * 60
FORCE_INTERVAL_SECONDS = 60
MAX_RESPONSE_BYTES = 256 * 1024
_SEMVER = re.compile(
    r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?",
    flags=re.ASCII,
)


def parse_version(value: str) -> tuple[int, int, int, tuple[str, ...]]:
    """Parse a SemVer tag, accepting a leading v and ignoring build metadata."""
    match = _SEMVER.fullmatch(value) if isinstance(value, str) and len(value) <= 128 else None
    if match is None:
        raise ValueError("Invalid semantic version")
    prerelease = tuple(match[4].split(".")) if match[4] else ()
    if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in prerelease):
        raise ValueError("Numeric prerelease identifiers cannot have leading zeroes")
    return int(match[1]), int(match[2]), int(match[3]), prerelease


def compare_versions(left: str, right: str) -> int:
    """Compare semantic versions, rather than sorting tag strings."""
    first, second = parse_version(left), parse_version(right)
    if first[:3] != second[:3]:
        return (first[:3] > second[:3]) - (first[:3] < second[:3])
    a, b = first[3], second[3]
    if a == b:
        return 0
    if not a or not b:
        return 1 if not a else -1
    for one, two in zip(a, b):
        if one == two:
            continue
        if one.isdigit() and two.isdigit():
            return (int(one) > int(two)) - (int(one) < int(two))
        if one.isdigit() != two.isdigit():
            return -1 if one.isdigit() else 1
        return (one > two) - (one < two)
    return (len(a) > len(b)) - (len(a) < len(b))


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UpdateChecker:
    """Cache checks and serialize concurrent requests within this local process.

    Routine checks reuse successful results for six hours, failed checks for five
    minutes. Manual checks can bypass that cache after a one-minute cooldown.
    Neither video paths nor media contents are sent with the metadata request.
    """

    def __init__(
        self,
        current_version: str = VERSION,
        *,
        opener: Callable | None = None,
        clock: Callable | None = None,
        wall_clock: Callable | None = None,
    ):
        parse_version(current_version)
        self.current_version = current_version
        self._open = opener if opener is not None else build_opener(_NoRedirects()).open
        self._clock = clock if clock is not None else time.monotonic
        self._wall_clock = wall_clock if wall_clock is not None else lambda: datetime.now(timezone.utc)
        self._lock = threading.Lock()
        self._last_result: dict | None = None
        self._last_check = float("-inf")

    def _result(self, status: str, message: str, **values) -> dict:
        return {
            "status": status,
            "current_version": self.current_version,
            "latest_version": None,
            "repository_url": REPOSITORY_URL,
            "release_url": RELEASES_URL,
            "release_name": "",
            "release_notes": "",
            "message": message,
            "checked_at": self._wall_clock().astimezone(timezone.utc).isoformat(),
            "cached": False,
            **values,
        }

    def _http_error(self, status: int) -> dict:
        if status == 404:
            return self._result("no_release", "项目尚未发布正式版本，可稍后再检查。")
        if status in (403, 429):
            return self._result("unavailable", "GitHub 暂时限制了更新检查，请稍后重试。")
        return self._result("unavailable", "暂时无法连接版本发布服务，请稍后重试。")

    def _fetch(self) -> dict:
        request = Request(API_URL, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{APP_NAME}/{self.current_version} (+{REPOSITORY_URL})",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with self._open(request, timeout=5) as response:
                if response.geturl() != API_URL:
                    return self._result("invalid_release", "版本服务返回了意外地址，已忽略该结果。")
                if response.status != 200:
                    return self._http_error(response.status)
                content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                return self._result("invalid_release", "版本信息过大，请到项目发布页查看。")
            payload = json.loads(content)
        except HTTPError as exc:
            result = self._http_error(exc.code)
            exc.close()
            return result
        except (OSError, URLError, TimeoutError):
            return self._result("unavailable", "无法检查更新，请确认网络连接后重试。")
        except (ValueError, UnicodeError):
            return self._result("invalid_release", "版本信息无法解析，请到项目发布页查看。")

        if not isinstance(payload, dict):
            return self._result("invalid_release", "版本信息格式无效，请到项目发布页查看。")
        tag, link = payload.get("tag_name"), payload.get("html_url")
        try:
            major, minor, patch, prerelease = parse_version(tag)
        except (ValueError, TypeError):
            return self._result("invalid_release", "发布标签不是有效版本号，已忽略该结果。")
        if prerelease or payload.get("draft") is not False or payload.get("prerelease") is not False:
            return self._result("invalid_release", "检测到草稿或预发布信息，请以正式版本为准。")
        expected_link = f"{RELEASES_URL}/tag/{quote(tag, safe='')}"
        if not isinstance(link, str) or link != expected_link:
            return self._result("invalid_release", "发布地址与官方仓库不符，已忽略该结果。")
        name = payload.get("name")
        notes = payload.get("body")
        if (name is not None and not isinstance(name, str)) or (notes is not None and not isinstance(notes, str)):
            return self._result("invalid_release", "发布说明格式无效，请到项目发布页查看。")
        newer = compare_versions(tag, self.current_version) > 0
        latest_version = f"{major}.{minor}.{patch}"
        return self._result(
            "update_available" if newer else "up_to_date",
            f"发现新版本 v{latest_version}，可前往发布页查看和下载。" if newer else "当前已是最新正式版。",
            latest_version=latest_version,
            release_url=link,
            release_name=(name or tag)[:240],
            release_notes=(notes or "")[:20000],
        )

    def check(self, force: bool = False) -> dict:
        with self._lock:
            elapsed = max(0, self._clock() - self._last_check)
            if self._last_result is not None:
                normal = self._last_result["status"] in ("update_available", "up_to_date", "no_release")
                interval = FORCE_INTERVAL_SECONDS if force else (CACHE_SECONDS if normal else ERROR_CACHE_SECONDS)
                if elapsed < interval:
                    result = deepcopy(self._last_result)
                    result["cached"] = True
                    result["retry_after_seconds"] = max(0, int(interval - elapsed + .999))
                    return result
            result = self._fetch()
            self._last_check = self._clock()
            self._last_result = deepcopy(result)
            return result
