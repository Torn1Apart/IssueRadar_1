import html
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional

from .models import Issue


ALGORITHMS = ("bm25", "tfidf")
WORDS = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)
LINKS = re.compile(r"https?://[^\s)>\]]+|(?<!\w)#\d+", re.IGNORECASE)
MARKDOWN_LINK = re.compile(r"\[([^\]\r\n]+)\]\(([^)\r\n]+)\)")
TAGS = re.compile(r"<\/?[a-zA-Z][a-zA-Z0-9]*\b[^<>\r\n]*>")
STOP = frozenset(
    "a an and are as at be been but by for from has have how i in is it of on or that "
    "the their this to was were what when where which will with would you your "
    "в во для до за и из или к на не о от по при с со у это я".split()
)


def plain(text: str) -> str:
    text = html.unescape(text)
    text = MARKDOWN_LINK.sub(r"\1", text)
    return TAGS.sub(" ", LINKS.sub(" ", text))


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", plain(text)).casefold().replace("ё", "е")
    result = []
    for word in WORDS.findall(text):
        if 2 <= len(word) <= 80 and word not in STOP:
            result.append(word)
            if "_" in word:
                result.extend(part for part in word.split("_") if len(part) >= 2 and part not in STOP)
    return result


@dataclass(frozen=True)
class PreparedIssue:
    issue: Issue
    counts: Counter
    length: int


def prepare(issue: Issue) -> PreparedIssue:
    title = tokens(issue.title)
    body = tokens(issue.body)
    counts = Counter(title + title + body)
    return PreparedIssue(issue, counts, len(title) * 2 + len(body))


class SearchIndex:
    def __init__(self, documents: Iterable[PreparedIssue]) -> None:
        self.documents = tuple(documents)
        self.issues = tuple(doc.issue for doc in self.documents)
        self.postings = defaultdict(list)
        for position, doc in enumerate(self.documents):
            for term, count in doc.counts.items():
                self.postings[term].append((position, count))
        total = len(self.documents)
        self.average_length = (sum(doc.length for doc in self.documents) / max(total, 1)) or 1
        self.tfidf_idf = {
            term: math.log((total + 1) / (len(posting) + 1)) + 1
            for term, posting in self.postings.items()
        }
        self.document_norm = [
            math.sqrt(sum(((1 + math.log(count)) * self.tfidf_idf[term]) ** 2
                          for term, count in doc.counts.items()))
            for doc in self.documents
        ]

    @classmethod
    def from_issues(cls, issues: Iterable[Issue]) -> "SearchIndex":
        return cls(prepare(issue) for issue in issues)

    def search(
        self,
        title: str,
        body: str = "",
        *,
        repo: Optional[str] = None,
        limit: int = 5,
        algorithm: str = "bm25",
    ) -> list[dict]:
        query = Counter(tokens(title) + tokens(body))
        terms = sorted(query.keys() & self.postings.keys())
        scores = defaultdict(float)
        matches = defaultdict(set)
        total = len(self.documents)
        if algorithm == "tfidf":
            query_norm = math.sqrt(sum(
                ((1 + math.log(query[term])) * self.tfidf_idf[term]) ** 2 for term in terms
            )) or 1
        elif algorithm != "bm25":
            raise ValueError("Допустимые алгоритмы: bm25, tfidf.")

        for term in terms:
            posting = self.postings[term]
            bm25_idf = math.log1p((total - len(posting) + 0.5) / (len(posting) + 0.5))
            for position, count in posting:
                doc = self.documents[position]
                if repo and repo != doc.issue.repo:
                    continue
                if algorithm == "bm25":
                    length_factor = 1.2 * (0.25 + 0.75 * doc.length / self.average_length)
                    scores[position] += bm25_idf * count * 2.2 / (count + length_factor)
                else:
                    idf = self.tfidf_idf[term]
                    scores[position] += (
                        (1 + math.log(query[term])) * (1 + math.log(count)) * idf ** 2
                        / (query_norm * self.document_norm[position])
                    )
                matches[position].add(term)

        top = sorted(
            scores, key=lambda pos: (-scores[pos], self.issues[pos].repo, self.issues[pos].number)
        )[:limit]
        return [
            {
                "repo": self.issues[pos].repo,
                "number": self.issues[pos].number,
                "title": self.issues[pos].title,
                "snippet": excerpt(self.issues[pos].body, matches[pos]),
                "url": self.issues[pos].url or None,
                "score": round(scores[pos], 6),
                "matched_terms": sorted(matches[pos])[:12],
            }
            for pos in top
        ]


def excerpt(body: str, terms: set[str], width: int = 280) -> str:
    body = " ".join(plain(body).split())
    if len(body) <= width:
        return body
    match = next((part for part in WORDS.finditer(body) if terms.intersection(tokens(part[0]))), None)
    start = max(0, match.start() - 60) if match else 0
    prefix = "…" if start else ""
    end = start + width - len(prefix)
    if end >= len(body):
        return prefix + body[start:].strip()
    return prefix + body[start:end - 1].strip() + "…"
