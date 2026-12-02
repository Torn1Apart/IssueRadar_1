import re
from dataclasses import dataclass
from datetime import datetime, timezone


REPOSITORY = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_.-]{1,100}", re.ASCII)


def normalize_repo(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Укажи репозиторий в формате OWNER/REPO.")
    value = value.strip().lower()
    if not REPOSITORY.fullmatch(value) or value.split("/")[1] in {".", ".."}:
        raise ValueError("Укажи репозиторий в формате OWNER/REPO.")
    return value


def utc_timestamp(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Ожидалась дата ISO 8601.")
    timestamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if timestamp.utcoffset() is None:
        raise ValueError("Дата должна содержать часовой пояс.")
    return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def now_utc() -> str:
    return utc_timestamp(datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    title: str
    body: str
    created_at: str
    url: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "repo", normalize_repo(self.repo))
        if type(self.number) is not int or self.number <= 0:
            raise ValueError("Номер задачи должен быть положительным целым числом.")
        if not isinstance(self.title, str) or not self.title.strip() or len(self.title) > 1024:
            raise ValueError("Заголовок задачи должен содержать от 1 до 1024 символов.")
        if not isinstance(self.body, str) or len(self.body) > 100_000:
            raise ValueError("Описание задачи должно содержать до 100 000 символов.")
        object.__setattr__(self, "created_at", utc_timestamp(self.created_at))
        if self.updated_at:
            object.__setattr__(self, "updated_at", utc_timestamp(self.updated_at))
            if self.updated_at < self.created_at:
                raise ValueError("Дата изменения предшествует созданию задачи.")
        if self.url:
            expected = f"https://github.com/{self.repo}/issues/{self.number}"
            if not isinstance(self.url, str) or self.url.lower() != expected:
                raise ValueError("Ссылка должна вести на указанную задачу на github.com.")
            object.__setattr__(self, "url", expected)

    @property
    def key(self) -> tuple[str, int]:
        return self.repo, self.number


@dataclass(frozen=True)
class Duplicate:
    repo: str
    number: int
    canonical_number: int
    marked_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "repo", normalize_repo(self.repo))
        for number in (self.number, self.canonical_number):
            if type(number) is not int or number <= 0:
                raise ValueError("Номера задач должны быть положительными целыми числами.")
        if self.number == self.canonical_number:
            raise ValueError("Задача не может быть дублем самой себя.")
        if self.marked_at:
            object.__setattr__(self, "marked_at", utc_timestamp(self.marked_at))
