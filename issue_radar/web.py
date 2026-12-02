import json
import logging
import sqlite3
import threading
import webbrowser
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from .demo import DEMO_REPO, EXAMPLES
from .models import normalize_repo
from .search import ALGORITHMS, SearchIndex
from .store import Store


LOGGER = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/assets/style.css": ("style.css", "text/css; charset=utf-8"),
    "/assets/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
BODY_LIMIT = 65_536
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)


class ActiveIndex:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lock = threading.Lock()
        self.version = None
        self.data = None
        self.index = None

    def get(self):
        with self.lock:
            version = self.store.active_version()
            if version is None:
                raise RuntimeError("Индекс ещё не опубликован.")
            if self.version != version:
                snapshot = self.store.snapshot(version)
                index = SearchIndex.from_issues(snapshot.issues)
                self.version, self.data, self.index = version, snapshot, index
            return self.data, self.index


class Metrics:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests = Counter()
        self.durations = Counter()
        self.total_time = 0.0
        self.count = 0

    def search(self, status: int, duration: float) -> None:
        with self.lock:
            self.requests[status] += 1
            self.total_time += duration
            self.count += 1
            for boundary in BUCKETS:
                if duration <= boundary:
                    self.durations[boundary] += 1

    def render(self, version: int, issue_count: int, age: float) -> str:
        with self.lock:
            lines = [
                "# HELP issue_radar_search_requests_total Search requests by HTTP status.",
                "# TYPE issue_radar_search_requests_total counter",
                *[f'issue_radar_search_requests_total{{status="{status}"}} {count}'
                  for status, count in sorted(self.requests.items())],
                "# HELP issue_radar_search_duration_seconds Search request durations.",
                "# TYPE issue_radar_search_duration_seconds histogram",
                *[f'issue_radar_search_duration_seconds_bucket{{le="{boundary}"}} {self.durations[boundary]}'
                  for boundary in BUCKETS],
                f'issue_radar_search_duration_seconds_bucket{{le="+Inf"}} {self.count}',
                f"issue_radar_search_duration_seconds_sum {self.total_time}",
                f"issue_radar_search_duration_seconds_count {self.count}",
                "# TYPE issue_radar_index_version gauge",
                f"issue_radar_index_version {version}",
                "# TYPE issue_radar_index_issues gauge",
                f"issue_radar_index_issues {issue_count}",
                "# TYPE issue_radar_index_age_seconds gauge",
                f"issue_radar_index_age_seconds {age}",
            ]
        return "\n".join(lines) + "\n"


class RadarServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, store: Store, port: int) -> None:
        self.active = ActiveIndex(store)
        self.metrics = Metrics()
        super().__init__(("127.0.0.1", port), Handler)
        self.address = f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server_version = "IssueRadar"
    sys_version = ""
    timeout = 10

    def log_message(self, format, *args):
        LOGGER.debug("HTTP %s", self.command)

    def do_GET(self):
        if not self._local_request():
            return
        path = urlsplit(self.path).path
        if path in ASSETS:
            filename, content_type = ASSETS[path]
            self._respond(200, (STATIC / filename).read_bytes(), content_type)
            return
        if path not in {"/healthz", "/api/meta", "/metrics"}:
            self._json(404, {"error": "Адрес не найден."})
            return
        try:
            snapshot, _ = self.server.active.get()
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            LOGGER.warning("Индекс недоступен: %s", exc)
            self._json(503, {"error": "Индекс недоступен."})
            return
        if path == "/healthz":
            self._json(200, {"status": "ready", "index_version": snapshot.version})
        elif path == "/api/meta":
            repositories = sorted({issue.repo for issue in snapshot.issues})
            self._json(200, {
                "index_version": snapshot.version,
                "issue_count": len(snapshot.issues),
                "repositories": repositories,
                "examples": EXAMPLES if DEMO_REPO in repositories else [],
                "dataset": snapshot.dataset,
            })
        else:
            created = datetime.fromisoformat(snapshot.created_at[:-1] + "+00:00")
            age = max((datetime.now(timezone.utc) - created).total_seconds(), 0)
            content = self.server.metrics.render(snapshot.version, len(snapshot.issues), age)
            self._respond(200, content.encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")

    def do_POST(self):
        if not self._local_request():
            return
        if urlsplit(self.path).path != "/api/search":
            self._json(404, {"error": "Адрес не найден."})
            return
        start = perf_counter()
        status, data = self._search(start)
        self.server.metrics.search(status, perf_counter() - start)
        self._json(status, data)

    def _local_request(self) -> bool:
        port = self.server.server_port
        hosts = {self.server.address, f"localhost:{port}"}
        if port == 80:
            hosts.update({"127.0.0.1", "localhost"})
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts}):
            return True
        self._json(403, {"error": "Разрешены только запросы к локальному адресу Issue Radar."})
        return False

    def _search(self, start: float) -> tuple[int, dict]:
        if self.headers.get_content_type() != "application/json":
            return 415, {"error": "Ожидался Content-Type: application/json."}
        length = self.headers.get("Content-Length")
        if length is None or not length.isascii() or not length.isdecimal() or len(length) > 10:
            return 400, {"error": "Ожидался корректный Content-Length."}
        length = int(length)
        if length > BODY_LIMIT:
            return 413, {"error": "Тело запроса превышает 64 КиБ."}
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, RecursionError):
            return 400, {"error": "Ожидался JSON в UTF-8."}
        except TimeoutError:
            return 408, {"error": "Истекло время ожидания запроса."}
        try:
            title, body, repo, limit, algorithm = parse_query(payload)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        try:
            snapshot, index = self.server.active.get()
            results = index.search(title, body, repo=repo, limit=limit, algorithm=algorithm)
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            LOGGER.warning("Поиск недоступен: %s", exc)
            return 503, {"error": "Поиск временно недоступен."}
        return 200, {
            "index_version": snapshot.version,
            "elapsed_ms": round((perf_counter() - start) * 1000, 3),
            "results": results,
        }

    def _json(self, status, data):
        self._respond(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                      "application/json; charset=utf-8")

    def _respond(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)


def parse_query(payload):
    if not isinstance(payload, dict):
        raise ValueError("Ожидался объект JSON.")
    title, body = payload.get("title", ""), payload.get("body", "")
    if not isinstance(title, str) or not isinstance(body, str):
        raise ValueError("Заголовок и описание должны быть текстом.")
    if len(title) > 300 or len(body) > 5000:
        raise ValueError("Максимум 300 символов в заголовке и 5000 в описании.")
    if not title.strip() and not body.strip():
        raise ValueError("Введите заголовок или описание задачи.")
    repo = payload.get("repo", "")
    if repo != "":
        repo = normalize_repo(repo)
    limit = payload.get("limit", 5)
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit должен быть целым числом от 1 до 20.")
    algorithm = payload.get("algorithm", "bm25")
    if algorithm not in ALGORITHMS:
        raise ValueError("Допустимые алгоритмы: bm25, tfidf.")
    return title, body, repo, limit, algorithm


def serve(store: Store, port: int, open_browser: bool = False) -> None:
    store.ensure_demo()
    with RadarServer(store, port) as server:
        server.active.get()
        url = f"http://{server.address}"
        print(f"Issue Radar: {url}\nДля остановки нажмите Ctrl+C.", flush=True)
        if open_browser:
            opener = threading.Timer(0.25, webbrowser.open, args=(url,))
            opener.daemon = True
            opener.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nIssue Radar остановлен.")
