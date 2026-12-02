from .models import Duplicate, Issue


DEMO_REPO = "demo/issue-radar"

DOCUMENTS = (
    (1, "CSV import fails on a UTF-8 BOM",
     "The first header starts with a byte order mark. Import normal CSV files with utf-8-sig."),
    (2, "Windows CLI breaks on paths with spaces",
     "A PowerShell launch splits the quoted workspace path into two arguments."),
    (3, "Duplicate rows after sync retry",
     "Replay of an interrupted database import inserts identical records. Upsert by external ID."),
    (4, "HTTP 429 stops the downloader",
     "The upstream rate limit includes Retry-After. The HTTP client should back off and retry."),
    (5, "Search drops Unicode accented characters",
     "NFD and NFC spellings of café and Cyrillic text should match after normalization."),
    (6, "Stale search index after rebuild",
     "The API worker holds a previous index after publication. Reload the active version."),
    (7, "HDBSCAN crashes with cluster_selection_epsilon",
     "Clustering with a nonzero epsilon passes a one-dimensional array where a scalar is required."),
    (8, "Пустой поиск показывает лишние результаты",
     "Запрос только из пробелов и знаков препинания должен вернуть пустой список."),
    (9, "Export to CSV uses the wrong delimiter",
     "A spreadsheet expects a semicolon delimiter. This is an export formatting problem."),
    (10, "Request timeout with slow network",
     "Connect and read timeouts for downloads should have separate diagnostic messages."),
    (11, "Database reports disk full during backup",
     "SQLite snapshot creation failed because the drive had insufficient free space."),
    (12, "Search crashes when a response has no snippet",
     "The browser expects a string even when a ticket body is empty."),
    (13, "Tokenizer fails on repeated underscores",
     "Preserve paths and identifiers such as read_csv while splitting useful words."),
    (14, "PDF preview leaves temporary files",
     "The preview worker should clean up scratch files when converting a document."),
    (21, "BOM corrupts first CSV header",
     "CSV import of a UTF-8 file reports a byte order mark in its first cell."),
    (22, "PowerShell script splits quoted folders",
     "A Windows workspace path with spaces arrives as several CLI arguments."),
    (23, "Repeated sync creates duplicate database rows",
     "After an interruption the import replays a page and writes the same records again."),
    (24, "Handle rate limits when importing",
     "HTTP 429 with Retry-After aborts the downloader even though backoff is possible."),
    (25, "Café query misses accented result",
     "Canonically equivalent NFC and NFD Unicode text produces different search results."),
    (26, "API serves stale index after reindex",
     "Search ignores a newly published version until the API worker is restarted."),
    (27, "Scalar conversion error in HDBSCAN",
     "A one-dimensional array reaches the code path for a nonzero cluster_selection_epsilon."),
    (28, "Символы без слов дают выдачу",
     "Пустой запрос из знаков препинания возвращает результаты вместо пустого списка."),
)

EXAMPLES = (
    {
        "label": "Импорт CSV",
        "title": "Strange BOM characters in the first CSV column",
        "body": "Our importer reads a UTF-8 CSV and includes the byte order mark in the header.",
        "repo": DEMO_REPO,
    },
    {
        "label": "Лимит запросов",
        "title": "GitHub rate limit breaks the download",
        "body": "The server returns HTTP 429 and the Retry-After header. Can the client retry?",
        "repo": DEMO_REPO,
    },
    {
        "label": "Поиск на русском",
        "title": "Поиск по пустому запросу",
        "body": "Запрос из знаков препинания неожиданно показывает результаты.",
        "repo": DEMO_REPO,
    },
)


def fixture() -> tuple[list[Issue], list[Duplicate]]:
    issues = []
    for number, title, body in DOCUMENTS:
        stamp = f"2025-01-{number:02d}T08:00:00Z"
        issues.append(Issue(DEMO_REPO, number, title, body, stamp, updated_at=stamp))
    labels = [
        Duplicate(DEMO_REPO, number, number - 20, f"2025-02-{number - 20:02d}T08:00:00Z")
        for number in range(21, 29)
    ]
    return issues, labels
