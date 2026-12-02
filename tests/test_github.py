import io
import json
import unittest
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from issue_radar import github


def headers(**values):
    message = Message()
    for key, value in values.items():
        message[key.replace("_", "-")] = value
    return message


def response(value, **header_values):
    body = io.BytesIO(json.dumps(value).encode("utf-8"))
    body.headers = headers(**header_values)
    return body


def http_error(code, message="", **header_values):
    return HTTPError(
        "https://api.github.com/repos/owner/repo/issues", code, message,
        headers(**header_values), io.BytesIO(message.encode("utf-8")),
    )


def issue(number, **fields):
    return dict({
        "number": number, "title": f"Ошибка №{number}", "body": None,
        "created_at": "2025-01-01T00:00:00Z", "updated_at": "2025-01-02T12:30:00Z",
    }, **fields)


def graphql_page(nodes, cursor=None, private=False):
    return response({"data": {"repository": {
        "nameWithOwner": "Owner/Repo", "isPrivate": private,
        "issues": {"nodes": nodes, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}},
    }}})


def duplicate(number, target, event_type="MarkedAsDuplicateEvent", repo="Owner/Repo"):
    reference = {"number": target, "repository": {"nameWithOwner": repo}}
    property_name = "duplicateOf" if event_type == "ClosedEvent" else "canonical"
    event = {"__typename": event_type, property_name: reference, "createdAt": "2025-01-02T00:00:00Z"}
    return {"number": number, "duplicateOf": reference, "timelineItems": {"nodes": [event]}}


class GitHubIssuesTests(unittest.TestCase):
    def test_reads_all_states_and_follows_safe_pagination_until_limit(self):
        next_url = "https://api.github.com/repositories/123/issues?state=all&page=2"
        first_page = response(
            [issue(5, pull_request={}), issue(4, state="closed")],
            Link=f'<{next_url}>; rel="next", <{next_url}>; rel="last"',
        )
        with patch.object(github._OPENER, "open", side_effect=[first_page, response([
            issue(4), issue(3, body="Детали"), issue(2),
        ])]) as request:
            documents = github.fetch_issues("Owner/Repo", limit=2)

        self.assertEqual([4, 3], [document.number for document in documents])
        self.assertEqual("", documents[0].body)
        self.assertEqual("Детали", documents[1].body)
        self.assertEqual("2025-01-02T12:30:00.000000Z", documents[0].updated_at)
        self.assertEqual("https://github.com/owner/repo/issues/4", documents[0].url)
        first_request = request.call_args_list[0].args[0]
        self.assertEqual("GET", first_request.get_method())
        self.assertEqual(["all"], parse_qs(urlsplit(first_request.full_url).query)["state"])
        self.assertIsNone(first_request.get_header("Authorization"))
        self.assertEqual(next_url, request.call_args_list[1].args[0].full_url)

    def test_rejects_invalid_owner_name_before_network(self):
        with patch.object(github._OPENER, "open") as request:
            for repository in ("https://github.com/a/b", "name/../issues", "na%6de/repo", "name/.."):
                with self.subTest(repository=repository), self.assertRaises(github.GitHubError):
                    github.fetch_issues(repository)
            request.assert_not_called()

    def test_authentication_requires_a_public_repository(self):
        with patch.object(github._OPENER, "open", return_value=response({"private": True})) as request:
            with self.assertRaises(github.GitHubError):
                github.fetch_issues("owner/repo", token="example-token")
            request.assert_called_once()

    def test_does_not_follow_foreign_links_or_redirects(self):
        for reply in (
            response([], Link='<https://external.example/issues>; rel="next"'),
            http_error(302, Location="https://external.example/issues"),
        ):
            outcomes = [response({"private": False}), reply]
            with patch.object(github._OPENER, "open", side_effect=outcomes) as request:
                with self.assertRaises(github.GitHubError):
                    github.fetch_issues("owner/repo", token="example-token")
                self.assertEqual(2, request.call_count)

    def test_retries_short_rate_limits_and_temporary_errors(self):
        replies = [http_error(429, Retry_After="1"), http_error(503), response([issue(3)])]
        with patch.object(github._OPENER, "open", side_effect=replies) as request, patch.object(github.time, "sleep") as sleep:
            self.assertEqual(3, github.fetch_issues("owner/repo")[0].number)
        self.assertEqual(3, request.call_count)
        self.assertEqual([1.0, 1.0], [call.args[0] for call in sleep.call_args_list])

    def test_bounds_rate_limit_wait_and_skips_retry_on_permission_denial(self):
        cases = [(http_error(429, Retry_After="90"), "429"), (http_error(403, "Forbidden"), "403")]
        for error, status in cases:
            with patch.object(github._OPENER, "open", side_effect=error) as request, patch.object(github.time, "sleep") as sleep:
                with self.assertRaisesRegex(github.GitHubError, status):
                    github.fetch_issues("owner/repo")
                request.assert_called_once()
                sleep.assert_not_called()

    def test_retries_primary_limit_after_its_reset_time(self):
        error = http_error(403, X_RateLimit_Remaining="0", X_RateLimit_Reset="1006")
        with patch.object(github._OPENER, "open", side_effect=[error, response([])]), patch.object(github.time, "time", return_value=1000), patch.object(github.time, "sleep") as sleep:
            self.assertEqual([], github.fetch_issues("owner/repo"))
            sleep.assert_called_once_with(6.0)


class GitHubDuplicatesTests(unittest.TestCase):
    def test_reads_confirmed_duplicates_and_rejects_unmarked_or_cross_repo(self):
        first_page = graphql_page([
            duplicate(8, 2, "UnmarkedAsDuplicateEvent"), duplicate(7, 1, repo="other/project"),
        ], cursor="page2")
        second_page = graphql_page([duplicate(6, 1, "ClosedEvent"), duplicate(5, 2)])
        with patch.object(github._OPENER, "open", side_effect=[first_page, second_page]) as request:
            records = github.fetch_duplicates("owner/repo", limit=2, token="example-token", scan_limit=4)
        self.assertEqual([(6, 1), (5, 2)], [(record.number, record.canonical_number) for record in records])
        self.assertTrue(all(record.marked_at == "2025-01-02T00:00:00.000000Z" for record in records))
        second_request = request.call_args_list[1].args[0]
        payload = json.loads(second_request.data)
        self.assertEqual("POST", second_request.get_method())
        self.assertEqual("https://api.github.com/graphql", second_request.full_url)
        self.assertTrue(payload["query"].lstrip().startswith("query "))
        self.assertEqual("page2", payload["variables"]["cursor"])
        self.assertEqual(2, payload["variables"]["size"])

    def test_protects_token_and_stops_on_graphql_errors(self):
        with patch.object(github._OPENER, "open", return_value=response({"errors": [{"message": "example-token"}]})):
            with self.assertRaises(github.GitHubError) as captured:
                github.fetch_duplicates("owner/repo", token="example-token")
        self.assertNotIn("example-token", str(captured.exception))


if __name__ == "__main__":
    unittest.main()
