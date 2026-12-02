import argparse
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .demo import DEMO_REPO, fixture
from .evaluate import evaluate
from .github import GitHubError, fetch_duplicates, fetch_issues
from .models import normalize_repo
from .store import Store
from .web import serve


def bounded_integer(minimum: int, maximum: int):
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("Ожидалось целое число.") from exc
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"Ожидалось целое число от {minimum} до {maximum}.")
        return number
    return parse


def cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m issue_radar", description="Локальный поиск дублей задач.")
    parser.add_argument("--data-dir", type=Path, default=Path(".local-data"), help="Папка локальной SQLite")
    parser.add_argument("--verbose", action="store_true", help="Подробные журналы")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="Добавить синтетические задачи и разметку")
    start = commands.add_parser("serve", help="Запустить поиск на 127.0.0.1")
    start.add_argument("--port", type=bounded_integer(0, 65535), default=8765)
    start.add_argument("--open", action="store_true", help="Открыть страницу в браузере")
    sync = commands.add_parser("sync", help="Импортировать публичные задачи с GitHub")
    sync.add_argument("repo", metavar="OWNER/REPO")
    sync.add_argument("--limit", type=bounded_integer(1, 10_000), default=1000)
    sync.add_argument("--labels", action="store_true", help="Включить подтверждённые дубли. Нужен GITHUB_TOKEN")
    sync.add_argument("--label-limit", type=bounded_integer(1, 1000), default=200)
    sync.add_argument("--label-scan-limit", type=bounded_integer(1, 10_000), default=1000)
    commands.add_parser("reindex", help="Опубликовать индекс из локального каталога")
    check = commands.add_parser("evaluate", help="Сравнить BM25 и TF-IDF")
    check.add_argument("--repo", metavar="OWNER/REPO")
    check.add_argument("--k", type=bounded_integer(1, 20), default=5)
    check.add_argument("--strict", action="store_true", help="Требовать подтверждённую по дате версию текста")
    check.add_argument("--format", choices=("text", "json"), default="text")
    commands.add_parser("status", help="Показать активную версию")
    commands.add_parser("versions", help="Показать доступные версии")
    restore = commands.add_parser("rollback", help="Активировать предыдущую версию индекса")
    restore.add_argument("version", type=bounded_integer(1, 9_223_372_036_854_775_807))
    return parser


def print_report(report: dict) -> None:
    k, count = report["k"], report["evaluated"]
    corpus = report["corpus_size"]
    repos = ", ".join(report["repositories"]) or "пусто"
    print(f"Версия {report['index_version']} | {report['dataset']} | {repos}")
    print(f"Режим {report['mode']} | проверено {count} из {report['labeled_queries']} размеченных запросов")
    print(f"Размер корпуса на запрос: {corpus['min']}–{corpus['max']}")
    for algorithm, metrics in report["algorithms"].items():
        if count:
            print(f"{algorithm:5s}  Hit@{k}={metrics['hit_rate']:.1%}  "
                  f"MRR@{k}={metrics['mrr']:.3f}  p95={metrics['p95_ms']:.3f} мс")
        else:
            print(f"{algorithm:5s}  недостаточно пригодных размеченных запросов")
    if report["skipped"]:
        print("Пропущено:", ", ".join(f"{key}={value}" for key, value in report["skipped"].items()))
    if report["mode"] == "snapshot":
        print("Тексты взяты из импортированного снимка. Часть могла обновиться после даты запроса.")
    if count and report["dataset"] in {"demo", "mixed"}:
        print("Синтетические сценарии подходят для проверки кода. Для оценки реальных данных укажи --repo.")


def run(args) -> None:
    if args.command == "sync":
        repo = normalize_repo(args.repo)
        token = os.environ.get("GITHUB_TOKEN") or None
        if repo == DEMO_REPO:
            raise ValueError("Это имя зарезервировано для синтетической коллекции.")
        if args.labels and not token:
            raise ValueError("Для --labels укажи токен GitHub в переменной GITHUB_TOKEN.")
        issues = fetch_issues(repo, limit=args.limit, token=token)
        if not issues:
            raise ValueError("GitHub вернул пустой список задач.")
        labels = fetch_duplicates(
            repo, limit=args.label_limit, token=token, scan_limit=args.label_scan_limit
        ) if args.labels else []
        store = Store(args.data_dir)
        version = store.publish(issues, labels, replace_labels_for=repo if args.labels else None)
        print(f"{repo}: получено задач {len(issues)}, подтверждённых пар {len(labels)}. Версия {version}.")
        return
    store = Store(args.data_dir)
    if args.command == "demo":
        issues, labels = fixture()
        print(f"Демо готово. Активная версия {store.publish(issues, labels)}.")
    elif args.command == "serve":
        serve(store, args.port, args.open)
    elif args.command == "reindex":
        print(f"Активная версия {store.publish()}.")
    elif args.command == "rollback":
        store.rollback(args.version)
        print(f"Активирована версия {args.version}. Команда reindex публикует текущий каталог.")
    elif args.command == "evaluate":
        version = store.active_version()
        if version is None:
            raise ValueError("Сначала запусти demo или sync.")
        report = evaluate(store.snapshot(version), normalize_repo(args.repo) if args.repo else None,
                          args.k, args.strict)
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print_report(report)
    elif args.command in {"status", "versions"}:
        versions = store.versions()
        if args.command == "status":
            versions = [record for record in versions if record["active"]]
        if not versions:
            print("Индекс ещё не опубликован. Запусти demo или sync.")
        for record in versions:
            marker = "*" if record["active"] else " "
            print(f"{marker} v{record['version']}  {record['dataset']}  задач={record['issue_count']}  "
                  f"пар={record['label_count']}  {record['created_at']}  {record['sha256'][:12]}")


def main() -> int:
    args = cli().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        run(args)
    except (GitHubError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nКоманда остановлена.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
