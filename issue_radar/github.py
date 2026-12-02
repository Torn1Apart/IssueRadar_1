import json
import re
import time
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Optional
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import Duplicate, Issue, normalize_repo

_API = "https://api.github.com"
_REST_VERSION = "2026-03-10"
_NEXT_LINK = re.compile(r'<([^<>]+)>\s*;\s*rel="next"')
_NUMERIC_ISSUES_PATH = re.compile(r"/repositories/[0-9]+/issues\Z")
_TIMEOUT = 15
_ATTEMPTS = 3
_MAX_WAIT = 10.0
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_MAX_REST_PAGES = 500
_TEMPORARY_STATUS = {500, 502, 503, 504}

_DUPLICATE_QUERY = """
query RepositoryDuplicates($owner: String!, $name: String!, $size: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    isPrivate
    issues(first: $size, after: $cursor, orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        duplicateOf { number repository { nameWithOwner } }
        timelineItems(last: 20, itemTypes: [MARKED_AS_DUPLICATE_EVENT,
            UNMARKED_AS_DUPLICATE_EVENT, CLOSED_EVENT]) {
          nodes {
            __typename
            ... on MarkedAsDuplicateEvent {
              createdAt
              canonical { ...OriginalIssue }
            }
            ... on UnmarkedAsDuplicateEvent {
              createdAt
              canonical { ...OriginalIssue }
            }
            ... on ClosedEvent {
              createdAt
              duplicateOf { ...OriginalIssue }
            }
          }
        }
      }
    }
  }
}

fragment OriginalIssue on Issue {
  number
  repository { nameWithOwner }
}
"""


class GitHubError(RuntimeError):
    """GitHub returned an unusable response or could not be reached."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Requests can have a token attached, so keep them on the expected GitHub API URL.
        return None


_OPENER = build_opener(_NoRedirect())


def _normalized_repo(repo: str) -> str:
    try:
        return normalize_repo(repo)
    except ValueError as error:
        raise GitHubError(str(error)) from None


def _check_limit(limit: int, label: str) -> None:
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise GitHubError(f"{label} должен быть целым числом от 1 до 10 000.")


def _validate_api_url(url: str) -> None:
    try:
        parts = urlsplit(url)
    except ValueError:
        raise GitHubError("Недопустимый адрес GitHub API.") from None
    if parts.scheme != "https" or parts.netloc != "api.github.com" or parts.fragment:
        raise GitHubError("Недопустимый адрес GitHub API.")


def _retry_after_seconds(value: str) -> Optional[float]:
    if not value:
        return None
    if value.isdecimal():
        return float(int(value))
    try:
        timestamp = parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return max(0.0, timestamp - time.time())


def _retry_delay(error: HTTPError, attempt: int) -> Optional[float]:
    retry_after = _retry_after_seconds(error.headers.get("Retry-After", ""))
    exhausted = error.headers.get("X-RateLimit-Remaining") == "0"
    limited = error.code == 429 or exhausted or retry_after is not None
    if error.code == 403 and not limited:
        try:
            message = error.read(8192).decode("utf-8", errors="replace").lower()
        except (OSError, HTTPException):
            return None
        limited = "rate limit" in message or "abuse detection" in message

    if error.code in {403, 429} and limited:
        reset_at = error.headers.get("X-RateLimit-Reset", "")
        waits = [retry_after] if retry_after is not None else []
        if exhausted and reset_at.isdecimal():
            waits.append(max(0.0, int(reset_at) - time.time()))
        return max(1.0, *waits) if waits else 60.0
    if error.code in _TEMPORARY_STATUS:
        return max(0.5 * 2**attempt, retry_after or 0.0)
    return None


def _http_failure(error: HTTPError, delay: Optional[float]) -> GitHubError:
    if error.code in {403, 429} and delay is not None:
        return GitHubError(f"GitHub ограничил запросы (HTTP {error.code}). Повтори импорт позже.")
    if error.code in {301, 302, 303, 307, 308}:
        return GitHubError("GitHub перенаправил запрос. Проверь актуальные имя репозитория и владельца.")
    if error.code == 404:
        return GitHubError("Публичный репозиторий или адрес GitHub API не найден (HTTP 404).")
    return GitHubError(f"GitHub отклонил запрос (HTTP {error.code}).")


def _read_json(url: str, *, token: Optional[str], payload: Optional[dict] = None):
    _validate_api_url(url)
    if token is not None and (
        not isinstance(token, str) or any(not 33 <= ord(char) <= 126 for char in token)
    ):
        raise GitHubError("Недопустимый формат токена GitHub.")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Issue-Radar/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        if url != f"{_API}/graphql":
            raise GitHubError("Тело запроса поддерживается только для GitHub GraphQL.")
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    else:
        headers["X-GitHub-Api-Version"] = _REST_VERSION
    request = Request(url, data=data, headers=headers)

    for attempt in range(_ATTEMPTS):
        last_attempt = attempt == _ATTEMPTS - 1
        try:
            with _OPENER.open(request, timeout=_TIMEOUT) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_RESPONSE_BYTES:
                    raise GitHubError("Ответ GitHub превышает допустимый размер.")
                return json.loads(raw), response.headers
        except HTTPError as error:
            with error:
                delay = _retry_delay(error, attempt)
                if delay is None or delay > _MAX_WAIT or last_attempt:
                    raise _http_failure(error, delay) from None
        except (OSError, HTTPException):
            if last_attempt:
                raise GitHubError("Связаться с GitHub не удалось после трёх попыток.") from None
            delay = 0.5 * 2**attempt
        except (UnicodeError, json.JSONDecodeError):
            raise GitHubError("GitHub вернул неверный JSON.") from None
        time.sleep(delay)


def _next_issues_url(link: str, repository_path: str) -> Optional[str]:
    match = _NEXT_LINK.search(link)
    if match is None:
        return None
    url = match.group(1)
    _validate_api_url(url)
    path = urlsplit(url).path
    if path.lower() != repository_path and not _NUMERIC_ISSUES_PATH.fullmatch(path):
        raise GitHubError("GitHub вернул неожиданный адрес следующей страницы задач.")
    return url


def fetch_issues(repo: str, *, limit: int = 1000, token: Optional[str] = None) -> list[Issue]:
    repo = _normalized_repo(repo)
    _check_limit(limit, "Лимит задач")
    if token:
        metadata, _ = _read_json(f"{_API}/repos/{repo}", token=token)
        if not isinstance(metadata, dict) or metadata.get("private") is not False:
            raise GitHubError("Issue Radar импортирует задачи из публичных репозиториев.")

    path = f"/repos/{repo}/issues"
    query = urlencode({"state": "all", "sort": "created", "direction": "desc", "per_page": 100})
    url = f"{_API}{path}?{query}"
    seen_pages: set[str] = set()
    issues: dict[int, Issue] = {}
    while url is not None:
        if url in seen_pages or len(seen_pages) >= _MAX_REST_PAGES:
            raise GitHubError("GitHub повторил адрес страницы или превышен лимит страниц задач.")
        seen_pages.add(url)
        page, headers = _read_json(url, token=token)
        if not isinstance(page, list):
            raise GitHubError("GitHub вернул неверный формат страницы задач.")
        for row in page:
            if not isinstance(row, dict):
                raise GitHubError("GitHub вернул неверный формат записи о задаче.")
            if "pull_request" in row:
                continue
            try:
                number = row["number"]
                if type(number) is not int or number <= 0:
                    raise ValueError("invalid issue number")
                if number in issues:
                    continue
                body = row.get("body")
                issues[number] = Issue(
                    repo=repo, number=number, title=row["title"], body="" if body is None else body,
                    created_at=row["created_at"], updated_at=row.get("updated_at") or "",
                    url=f"https://github.com/{repo}/issues/{number}",
                )
            except (KeyError, TypeError, ValueError):
                raise GitHubError("GitHub вернул неверный формат записи о задаче.") from None
            if len(issues) >= limit:
                return list(issues.values())
        url = _next_issues_url(headers.get("Link", ""), path)
    return list(issues.values())


def _canonical_number(reference, repo: str) -> Optional[int]:
    if not isinstance(reference, dict):
        return None
    number = reference.get("number")
    repository = reference.get("repository")
    if type(number) is not int or number <= 0 or not isinstance(repository, dict):
        return None
    name = repository.get("nameWithOwner")
    return number if isinstance(name, str) and name.lower() == repo else None


def _duplicate_record(issue: dict, repo: str) -> Optional[Duplicate]:
    number = issue["number"]
    canonical = _canonical_number(issue.get("duplicateOf"), repo)
    if type(number) is not int or number <= 0 or canonical is None or canonical == number:
        return None
    for event in reversed(issue["timelineItems"]["nodes"]):
        if event is None:
            continue
        event_type = event["__typename"]
        property_name = "duplicateOf" if event_type == "ClosedEvent" else "canonical"
        if _canonical_number(event.get(property_name), repo) != canonical:
            continue
        if event_type == "UnmarkedAsDuplicateEvent":
            return None
        if event_type in {"ClosedEvent", "MarkedAsDuplicateEvent"}:
            return Duplicate(repo=repo, number=number, canonical_number=canonical,
                             marked_at=event["createdAt"])
    return None


def fetch_duplicates(repo: str, *, limit: int = 200, token: str,
                     scan_limit: int = 1000) -> list[Duplicate]:
    repo = _normalized_repo(repo)
    _check_limit(limit, "Лимит пар дублей")
    _check_limit(scan_limit, "Лимит просмотра задач")
    if not token:
        raise GitHubError("Для GitHub GraphQL нужен токен GitHub с доступом на чтение.")
    owner, name = repo.split("/", 1)
    result: dict[int, Duplicate] = {}
    cursor = None
    seen_cursors: set[str] = set()
    scanned = 0
    while scanned < scan_limit:
        size = min(25, scan_limit - scanned)
        payload = {
            "query": _DUPLICATE_QUERY,
            "variables": {"owner": owner, "name": name, "size": size, "cursor": cursor},
        }
        data, _ = _read_json(f"{_API}/graphql", token=token, payload=payload)
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubError("GitHub GraphQL отклонил запрос о дублях. Проверь доступ на чтение.")
        try:
            repository = data["data"]["repository"]
            if repository is None or repository["isPrivate"] is not False:
                raise GitHubError("Укажи публичный репозиторий GitHub с задачами.")
            if repository["nameWithOwner"].lower() != repo:
                raise GitHubError("GitHub вернул другой репозиторий. Проверь актуальные имя и владельца.")
            page = repository["issues"]
            nodes = page["nodes"]
            if not isinstance(nodes, list) or len(nodes) > size:
                raise ValueError("invalid GraphQL page size")
            scanned += len(nodes)
            for issue in nodes:
                if issue is None:
                    continue
                duplicate = _duplicate_record(issue, repo)
                if duplicate is not None:
                    result[issue["number"]] = duplicate
                if len(result) >= limit:
                    return list(result.values())
            if page["pageInfo"]["hasNextPage"] is False:
                break
            cursor = page["pageInfo"]["endCursor"]
            if not nodes or not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise GitHubError("GitHub вернул ту же страницу дублей повторно.")
            seen_cursors.add(cursor)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise GitHubError("GitHub вернул неверный формат списка дублей.") from None
    return list(result.values())
