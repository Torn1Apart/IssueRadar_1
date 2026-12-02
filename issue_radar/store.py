import gzip
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional

from .demo import DEMO_REPO, fixture
from .models import Duplicate, Issue, now_utc
from .search import SearchIndex


SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
    repo TEXT NOT NULL, number INTEGER NOT NULL,
    title TEXT NOT NULL, body TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, url TEXT NOT NULL,
    PRIMARY KEY (repo, number)
);
CREATE TABLE IF NOT EXISTS duplicate_labels (
    repo TEXT NOT NULL, number INTEGER NOT NULL, canonical_number INTEGER NOT NULL,
    marked_at TEXT NOT NULL, PRIMARY KEY (repo, number, canonical_number)
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE,
    issue_count INTEGER NOT NULL, label_count INTEGER NOT NULL,
    dataset TEXT NOT NULL, snapshot BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    active_version INTEGER NOT NULL REFERENCES versions (id)
);
"""

UPSERT_ISSUE = """
INSERT INTO issues(repo, number, title, body, created_at, updated_at, url)
VALUES (:repo, :number, :title, :body, :created_at, :updated_at, :url)
ON CONFLICT(repo,number) DO UPDATE SET
    title=excluded.title, body=excluded.body, created_at=excluded.created_at,
    updated_at=excluded.updated_at, url=excluded.url
WHERE excluded.updated_at >= issues.updated_at
"""

UPSERT_LABEL = """
INSERT INTO duplicate_labels(repo, number, canonical_number, marked_at)
VALUES (:repo, :number, :canonical_number, :marked_at)
ON CONFLICT(repo,number,canonical_number) DO UPDATE SET marked_at=excluded.marked_at
"""


def dataset_name(issues: list[Issue]) -> str:
    repositories = {issue.repo for issue in issues}
    if repositories == {DEMO_REPO}:
        return "demo"
    if DEMO_REPO in repositories:
        return "mixed"
    return "github" if issues and all(issue.url for issue in issues) else "local"


@dataclass(frozen=True)
class Snapshot:
    version: int
    created_at: str
    sha256: str
    dataset: str
    issues: list[Issue]
    labels: list[Duplicate]


class Store:
    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "radar.sqlite3"
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def active_version(self) -> Optional[int]:
        with self.connection() as conn:
            row = conn.execute("SELECT active_version FROM state WHERE singleton=1").fetchone()
        return row[0] if row else None

    def snapshot(self, version: int) -> Snapshot:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM versions WHERE id=?", (version,)).fetchone()
        if not row:
            raise ValueError(f"Версия индекса {version} отсутствует.")
        payload = json.loads(gzip.decompress(row["snapshot"]))
        return Snapshot(
            version, row["created_at"], row["sha256"], row["dataset"],
            [Issue(**record) for record in payload["issues"]],
            [Duplicate(**record) for record in payload["labels"]],
        )

    def publish(
        self,
        issues: Iterable[Issue] = (),
        labels: Iterable[Duplicate] = (),
        *,
        replace_labels_for: Optional[str] = None,
    ) -> int:
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._write(conn, issues, labels, replace_labels_for)
            return self._publish(conn)

    def ensure_demo(self) -> int:
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute("SELECT active_version FROM state WHERE singleton=1").fetchone()
            if active:
                return active[0]
            issues, labels = fixture()
            self._write(conn, issues, labels, None)
            return self._publish(conn)

    def rollback(self, version: int) -> None:
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM versions WHERE id=?", (version,)).fetchone():
                raise ValueError(f"Версия индекса {version} отсутствует.")
            self._activate(conn, version)

    def versions(self) -> list[dict]:
        with self.connection() as conn:
            return [
                dict(row) for row in conn.execute(
                    "SELECT id AS version, created_at, sha256, issue_count, label_count, dataset, "
                    "id = (SELECT active_version FROM state WHERE singleton=1) AS active "
                    "FROM versions ORDER BY id DESC"
                )
            ]

    @staticmethod
    def _write(conn, issues, labels, replace_labels_for):
        conn.executemany(UPSERT_ISSUE, (asdict(issue) for issue in issues))
        if replace_labels_for is not None:
            conn.execute("DELETE FROM duplicate_labels WHERE repo=?", (replace_labels_for,))
        conn.executemany(UPSERT_LABEL, (asdict(label) for label in labels))

    def _publish(self, conn) -> int:
        issues = [Issue(**dict(row)) for row in conn.execute("SELECT * FROM issues ORDER BY repo, number")]
        if not issues:
            raise ValueError("Каталог пуст. Сначала запусти demo или sync.")
        labels = [
            dict(row) for row in conn.execute(
                "SELECT * FROM duplicate_labels ORDER BY repo, number, canonical_number"
            )
        ]
        payload = {"schema": 1, "issues": [asdict(issue) for issue in issues], "labels": labels}
        canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sha = hashlib.sha256(canonical).hexdigest()
        existing = conn.execute("SELECT id FROM versions WHERE sha256=?", (sha,)).fetchone()
        if existing:
            version = existing[0]
        else:
            SearchIndex.from_issues(issues)
            version = conn.execute(
                "INSERT INTO versions (created_at,sha256,issue_count,label_count,dataset,snapshot) "
                "VALUES (?,?,?,?,?,?)",
                (now_utc(), sha, len(issues), len(labels), dataset_name(issues), gzip.compress(canonical)),
            ).lastrowid
        self._activate(conn, version)
        return version

    @staticmethod
    def _activate(conn, version: int) -> None:
        conn.execute(
            "INSERT INTO state(singleton,active_version) VALUES (1,?) "
            "ON CONFLICT(singleton) DO UPDATE SET active_version=excluded.active_version",
            (version,),
        )
