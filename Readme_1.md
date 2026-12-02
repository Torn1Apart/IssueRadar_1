# Issue Radar

Issue Radar helps maintainers and contributors identify possible duplicates before filing a GitHub issue. Enter a draft title or description to see ranked candidates, matching terms, and links to imported issues. The application runs locally and includes an offline demo.

The project implements an inverted index and two ranking methods in Python, stores versioned issue snapshots in SQLite, and includes a repeatable evaluation that searches only issues created before each labeled query.

## Tech stack

- **Python 3.9+** standard library for search, the CLI, HTTP, and SQLite access
- **SQLite** for the issue catalog, duplicate labels, and published snapshots
- **HTML, CSS, and vanilla JavaScript** for the browser interface
- **GitHub REST and GraphQL APIs** for optional imports and confirmed duplicate labels
- **unittest** for ranking, publication, HTTP, and mocked GitHub integration tests

## Architecture

```text
GitHub API or synthetic demo
        |
        v
SQLite catalog -> transactionally published snapshot
        +-> active in-memory index -> BM25 or TF-IDF -> HTTP API -> Browser
        +-> per-query time-filtered index -> evaluation -> Hit@k, MRR@k and p95 latency
```

| Path | Responsibility |
|---|---|
| [issue_radar/__main__.py](issue_radar/__main__.py) | CLI for demo, serving, importing, evaluating, publishing, and rollback |
| [issue_radar/github.py](issue_radar/github.py) | GitHub ingestion, pagination, rate-limit handling, and duplicate labels |
| [issue_radar/store.py](issue_radar/store.py) | SQLite transactions, snapshots, and active-version selection |
| [issue_radar/search.py](issue_radar/search.py) | Unicode normalization, matching terms, postings, and ranking |
| [issue_radar/evaluate.py](issue_radar/evaluate.py) | Evaluation by query creation time and ranking metrics |
| [issue_radar/web.py](issue_radar/web.py), [issue_radar/static](issue_radar/static) | Local HTTP service and browser UI |
| [tests](tests) | Test suite with synthetic records and mocked remote responses |

## Requirements and installation

Install Git and Python 3.9 or newer. The offline demo and tests run directly from the checkout using the standard library.

```powershell
git clone 'https://github.com/OWNER/PRIVATE-REPO.git' IssueRadar
cd IssueRadar
python --version
```

Replace the example URL with the HTTPS clone URL of your repository.

You can also install the project into an isolated environment from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

## Configuration

| Setting | Default | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | Unset | Optional for importing public issues. Required by `sync --labels` to read confirmed duplicate labels through GraphQL. |
| `--data-dir PATH` | `.local-data` | Global CLI option for the SQLite data directory. Put it before the subcommand. |
| `serve --port PORT` | `8765` | Port on the loopback address `127.0.0.1`. |
| `sync --limit N` | `1000` | Maximum number of imported issues from a public repository. |

The demo uses synthetic records and needs neither a token nor a network connection. For labeled imports, provide the token through your shell environment. Local database files and credential files belong outside version control.

## Usage

On Windows, double-click [Start.cmd](Start.cmd), or launch from a terminal:

```powershell
python -m issue_radar serve --open
```

Open [the local interface](http://127.0.0.1:8765/) and select the **Импорт CSV** sample query in the Russian-language UI. The app should return a candidate titled **CSV import fails on a UTF-8 BOM**. The sample is a bug report about a CSV importer.

Try the same lookup from a separate PowerShell window.

```powershell
$query = @{
    title = 'Strange BOM characters in the first CSV column'
    body = 'Our importer reads a UTF-8 CSV and includes the byte order mark in the header.'
    algorithm = 'bm25'
    limit = 5
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/api/search' `
    -ContentType 'application/json' -Body $query |
    Select-Object -ExpandProperty results |
    Select-Object number, title, score, matched_terms
```

The service provides `GET /healthz` for readiness, `GET /api/meta` for index metadata, and `GET /metrics` in Prometheus exposition format.

For a public GitHub repository, replace `OWNER/REPO` with its full name.

```powershell
python -m issue_radar sync OWNER/REPO --limit 500
python -m issue_radar versions
```

Use `sync OWNER/REPO --labels` when `GITHUB_TOKEN` is set. On an imported dataset, `evaluate` requires eligible confirmed duplicate labels to report ranking metrics.

## Tests

```powershell
python -m unittest discover -s tests -v
```

The suite covers ranking and normalization, snapshot publication and rollback, local HTTP responses, and GitHub client behavior with mocked responses. The equivalent Windows launcher is [Test.cmd](Test.cmd).

## Evaluation

Reproduce the strict evaluation on the built-in fixture using a separate data directory.

```powershell
$evaluationData = Join-Path $env:TEMP 'issue-radar-demo-evaluation'
python -m issue_radar --data-dir $evaluationData demo
python -m issue_radar --data-dir $evaluationData evaluate --strict --format json
```

The fixture contains 22 synthetic issues and eight labeled duplicate queries. For each query the evaluator admits earlier issues from the same repository. Strict mode also checks whether update timestamps verify that the current text was available at the relevant cutoff. The verified fixture run evaluated all eight queries.

| Ranker | Hit@5 | MRR@5 | p95 search time |
|---|---:|---:|---:|
| BM25 | 8/8 | 1.000 | 0.116 ms |
| TF-IDF | 8/8 | 1.000 | 0.096 ms |

Hit@5 measures whether a labeled duplicate appeared in the first five results. MRR@5 awards more credit for higher ranks. The p95 values describe search calls over the prepared synthetic corpus during one local run. They vary with the interpreter and machine. The fixture establishes repeatable behavior. Real-world ranking quality would require a larger labeled corpus and a review of the examples excluded by strict evaluation.

## Design decisions

- **Inspectable matches.** The UI exposes shared query terms so a reviewer can see why candidates were returned.
- **Safe snapshot switches.** SQLite publishes complete snapshots in a transaction. A previous published version can be reactivated with `rollback VERSION`.
- **Offline review.** The included fixture supports a complete demo and test run before configuring GitHub access.
- **Current scope.** Ranking relies on shared terms. Reports that describe the same bug with very different words may require a richer retrieval model.
