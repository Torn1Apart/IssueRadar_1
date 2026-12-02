import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from issue_radar.__main__ import cli, run
from issue_radar.demo import DEMO_REPO, EXAMPLES, fixture
from issue_radar.evaluate import evaluate
from issue_radar.github import GitHubError
from issue_radar.models import Duplicate, Issue
from issue_radar.search import SearchIndex, tokens
from issue_radar.store import Store
from issue_radar.web import RadarServer


def issue(number, title, *, updated_at="2025-01-02T00:00:00Z", repo="local/test"):
    return Issue(repo, number, title, "", "2025-01-02T00:00:00Z", updated_at=updated_at)


class RankingTests(unittest.TestCase):
    def test_technical_terms_unicode_and_safe_text(self):
        self.assertEqual(tokens("ＣＡＦÉ cafe\u0301 Ёлка read_csv #512"), [
            "café", "café", "елка", "read_csv", "read", "csv",
        ])
        self.assertEqual(tokens("[duplicate](https://example.com/some-page) <b>Error</b>"), [
            "duplicate", "error",
        ])

    def test_canonical_fixture_detects_duplicates(self):
        issues, _ = fixture()
        for algorithm in ("bm25", "tfidf"):
            with self.subTest(algorithm=algorithm):
                index = SearchIndex.from_issues(issues)
                found = index.search(EXAMPLES[0]["title"], EXAMPLES[0]["body"], algorithm=algorithm)
                self.assertIn(1, [item["number"] for item in found])
                self.assertEqual(index.search("!? #123"), [])
                self.assertEqual(index.search("csv", repo="local/other"), [])

    def test_record_validation(self):
        with self.assertRaises(ValueError):
            Issue("invalid/..", 1, "text", "", "2025-01-02T00:00:00Z")
        with self.assertRaises(ValueError):
            Issue("local/repo", 1, "text", "", "2025-01-02T00:00:00Z", "https://example.com/")
        with self.assertRaises(ValueError):
            Duplicate("local/repo", 3, 3)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name))

    def test_same_inputs_reuse_version_and_rollback_preserves_catalog(self):
        first = self.store.ensure_demo()
        second = self.store.publish([issue(101, "simulated import")])
        self.assertNotEqual(first, second)
        self.assertEqual(second, self.store.publish([issue(101, "simulated import")]))
        self.assertEqual(len(self.store.versions()), 2)
        self.store.rollback(first)
        self.assertEqual(self.store.active_version(), first)
        self.assertEqual(self.store.snapshot(first).dataset, "demo")
        self.assertEqual(self.store.publish(), second)
        self.assertEqual(self.store.snapshot(second).dataset, "mixed")

    def test_build_failure_never_replaces_active_version_or_catalog(self):
        version = self.store.ensure_demo()
        with patch("issue_radar.store.SearchIndex.from_issues", side_effect=RuntimeError("injected error")):
            with self.assertRaisesRegex(RuntimeError, "injected error"):
                self.store.publish([issue(101, "simulated import")])
        self.assertEqual(self.store.active_version(), version)
        self.assertEqual(self.store.publish(), version)
        self.assertEqual(len(self.store.versions()), 1)

    def test_readers_keep_active_version_during_publication(self):
        old = self.store.ensure_demo()
        building = threading.Event()
        release = threading.Event()
        completed = []
        build_index = SearchIndex.from_issues

        def staged_build(issues):
            building.set()
            if not release.wait(5):
                raise RuntimeError("timed out waiting for reader")
            return build_index(issues)

        def publish():
            try:
                completed.append(self.store.publish([issue(101, "simulated import")]))
            except Exception as exc:
                completed.append(exc)

        with patch("issue_radar.store.SearchIndex.from_issues", side_effect=staged_build):
            worker = threading.Thread(target=publish)
            worker.start()
            try:
                self.assertTrue(building.wait(5))
                self.assertEqual(self.store.active_version(), old)
                self.assertEqual(self.store.snapshot(old).dataset, "demo")
            finally:
                release.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(completed, [self.store.active_version()])
        self.assertNotEqual(completed, [old])

    def test_sync_fetch_error_does_not_write(self):
        version = self.store.ensure_demo()
        args = cli().parse_args(["--data-dir", str(self.store.path.parent), "sync", "local/test"])
        with patch("issue_radar.__main__.fetch_issues", side_effect=GitHubError("injected HTTP error")):
            with self.assertRaisesRegex(GitHubError, "injected HTTP error"):
                run(args)
        self.assertEqual(self.store.publish(), version)

    def test_sync_integrates_source_and_publishes_to_local_store(self):
        self.store.ensure_demo()
        args = cli().parse_args(["--data-dir", str(self.store.path.parent), "sync", "upstream/demo", "--limit", "20"])
        doc = issue(101, "imported findable term", repo="upstream/demo")
        with patch("issue_radar.__main__.fetch_issues", return_value=[doc]) as fetch, redirect_stdout(StringIO()):
            run(args)
        self.assertEqual(fetch.call_args.kwargs["limit"], 20)
        self.assertIn(doc, self.store.snapshot(self.store.active_version()).issues)

    def test_replay_excludes_future_data_and_reports_insufficient_coverage(self):
        first = issue(1, "database unique constraint violation")
        query = Issue("local/test", 2, "database constraint violation", "", "2025-01-03T00:00:00Z",
                      updated_at="2025-01-05T00:00:00Z")
        future = Issue("local/test", 3, query.title, "", "2025-01-04T00:00:00Z")
        version = self.store.publish([first, query, future], [Duplicate("local/test", 2, 1)])
        snapshot = self.store.snapshot(version)
        strict = evaluate(snapshot, "local/test", 5, True)
        self.assertEqual(strict["evaluated"], 0)
        self.assertIsNone(strict["algorithms"]["bm25"]["hit_rate"])
        loose = evaluate(snapshot, "local/test", 5, False)
        self.assertEqual(loose["evaluated"], 1)
        self.assertEqual(loose["corpus_size"], {"min": 1, "max": 1})
        self.assertEqual(loose["algorithms"]["bm25"]["hits"], 1)

    def test_demo_has_reproducible_strict_cases(self):
        snapshot = self.store.snapshot(self.store.ensure_demo())
        report = evaluate(snapshot, DEMO_REPO, 5, True)
        self.assertEqual(report["evaluated"], 8)
        self.assertEqual(report["algorithms"]["bm25"]["hits"], 8)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.store = Store(Path(directory.name))
        cls.store.ensure_demo()
        cls.server = RadarServer(cls.store, 0)
        cls.addClassCleanup(cls.server.server_close)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.addClassCleanup(cls.stop_server)
        cls.url = f"http://{cls.server.address}"

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.worker.join(5)

    def request(self, path, payload=None, headers=None):
        headers = headers or {}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json", **headers}
        return urlopen(Request(self.url + path, data=body, headers=headers), timeout=5)

    def test_static_assets_and_search_contract(self):
        with self.request("/") as response:
            self.assertIn("Issue Radar", response.read().decode("utf-8"))
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        with self.request("/assets/app.js") as response:
            self.assertEqual(response.status, 200)
        with self.request("/api/meta") as response:
            meta = json.load(response)
        self.assertEqual(meta["dataset"], "demo")
        self.assertEqual(len(meta["examples"]), 3)
        with self.request("/api/search", {"title": "повторная загрузка CSV", "body": "UTF-8 BOM"}) as response:
            result = json.load(response)
        self.assertEqual(result["index_version"], meta["index_version"])
        self.assertIn(1, [item["number"] for item in result["results"]])
        self.assertIsNone(result["results"][0]["url"])
        self.assertLessEqual(len(result["results"]), 5)

    def test_invalid_payload_bad_origin_and_health_metrics(self):
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/search", {"title": "csv", "limit": True})
        with caught.exception as response:
            self.assertEqual(response.code, 400)
            self.assertIn("error", json.load(response))
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/meta", headers={"Origin": "https://example.com"})
        self.assertEqual(caught.exception.code, 403)
        caught.exception.close()
        with self.request("/healthz") as response:
            self.assertEqual(json.load(response)["status"], "ready")
        with self.request("/metrics") as response:
            metrics = response.read().decode("utf-8")
        self.assertIn('issue_radar_search_requests_total{status="400"}', metrics)
        self.assertIn("issue_radar_index_issues 22", metrics)
