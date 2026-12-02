"use strict";

const form = document.querySelector("#search-form");
const titleInput = document.querySelector("#title");
const bodyInput = document.querySelector("#body");
const repository = document.querySelector("#repository");
const searchButton = document.querySelector("#search-button");
const validation = document.querySelector("#input-error");
const resultStatus = document.querySelector("#result-status");
const resultList = document.querySelector("#results-list");
const indexInfo = document.querySelector("#index-info");
const duration = document.querySelector("#duration");
const source = document.querySelector("#source");
const examples = document.querySelector("#examples");
const exampleList = document.querySelector("#example-list");

const numbers = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const sourceLabels = new Map([
  ["demo", "Синтетические данные"],
  ["mixed", "Синтетические данные и данные GitHub"],
  ["github", "Данные GitHub"],
  ["local", "Локальные данные"],
]);

function element(tag, content, className) {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
}

function setIndex(version) {
  indexInfo.hidden = !version;
  indexInfo.textContent = version ? `Версия индекса ${version}` : "";
}

function setStatus(message, state) {
  resultStatus.className = "result-status";
  if (state) resultStatus.classList.add(state);
  resultStatus.textContent = message;
}

function clearValidation() {
  validation.hidden = true;
  validation.textContent = "";
  titleInput.removeAttribute("aria-invalid");
  bodyInput.removeAttribute("aria-invalid");
}

async function request(path, fallbackError, options) {
  let response;
  try {
    response = await fetch(path, { cache: "no-store", ...options });
  } catch {
    throw new Error("Проверь, запущен ли Issue Radar, и повтори попытку.");
  }

  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(fallbackError);
  }

  if (!response.ok) {
    throw new Error(typeof data?.error === "string" ? data.error : fallbackError);
  }
  return data;
}

function applyExample(example) {
  titleInput.value = example.title;
  bodyInput.value = example.body || "";
  repository.value = Array.from(repository.options).some((option) => option.value === example.repo)
    ? example.repo
    : "";
  clearValidation();
  searchButton.focus();
}

async function loadMetadata() {
  try {
    const meta = await request("/api/meta", "Не удалось загрузить сведения об индексе.");
    const description = sourceLabels.get(meta.dataset) || "Локальные данные";
    source.textContent = `${description} · Задач в индексе — ${numbers.format(meta.issue_count)}`;
    setIndex(meta.index_version);

    for (const repo of meta.repositories) {
      const option = element("option", repo);
      option.value = repo;
      repository.append(option);
    }

    for (const example of meta.examples) {
      const item = document.createElement("li");
      const button = element("button", example.label || example.title, "example-button");
      button.type = "button";
      button.addEventListener("click", () => applyExample(example));
      item.append(button);
      exampleList.append(item);
    }
    examples.hidden = exampleList.childElementCount === 0;
  } catch {
    source.textContent = "Сведения об индексе недоступны";
  }
}

function githubIssueUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    const issuePath = /^\/[\w.-]+\/[\w.-]+\/issues\/[1-9]\d*\/?$/u;
    if (url.origin === "https://github.com" && !url.username && !url.password && issuePath.test(url.pathname)) {
      return url.href;
    }
  } catch {
    return null;
  }
  return null;
}

function renderResult(result) {
  const item = document.createElement("li");
  item.className = "result-card";
  const meta = document.createElement("div");
  meta.className = "result-meta";
  meta.append(element("p", `${result.repo} · #${result.number}`));
  if (typeof result.score === "number") {
    meta.append(element("p", `Балл поиска ${numbers.format(result.score)}`, "score"));
  }
  item.append(meta);

  const heading = element("h3", result.title);
  const href = githubIssueUrl(result.url);
  if (href) {
    const link = element("a", result.title);
    link.href = href;
    link.setAttribute("aria-label", `${result.title} — открыть задачу в GitHub`);
    heading.replaceChildren(link);
  }
  item.append(heading);

  if (result.snippet) item.append(element("p", result.snippet, "snippet"));
  if (result.matched_terms?.length) {
    item.append(element("p", `Совпавшие слова · ${result.matched_terms.join(", ")}`, "matches"));
  }
  return item;
}

function renderSearch(data) {
  setIndex(data.index_version);
  if (typeof data.elapsed_ms === "number") {
    duration.hidden = false;
    duration.textContent = `${numbers.format(data.elapsed_ms)} мс`;
  }

  if (!data.results.length) {
    setStatus("Похожих задач не найдено. Попробуй указать текст ошибки или сменить репозиторий.");
    return;
  }

  const cards = data.results.map(renderResult);
  resultList.replaceChildren(...cards);
  resultList.hidden = false;
  setStatus(`Найдено задач — ${numbers.format(cards.length)}`, "has-results");
}

titleInput.addEventListener("input", clearValidation);
bodyInput.addEventListener("input", clearValidation);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (searchButton.disabled) return;

  const title = titleInput.value.trim();
  const body = bodyInput.value.trim();
  if (!title && !body) {
    validation.hidden = false;
    validation.textContent = "Введи заголовок или описание.";
    titleInput.setAttribute("aria-invalid", "true");
    bodyInput.setAttribute("aria-invalid", "true");
    titleInput.focus();
    return;
  }

  searchButton.disabled = true;
  searchButton.textContent = "Ищем задачи…";
  duration.hidden = true;
  resultList.hidden = true;
  resultList.replaceChildren();
  setStatus("Идёт поиск…");

  try {
    const data = await request("/api/search", "Не удалось выполнить поиск.", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, body, repo: repository.value, limit: 5 }),
    });
    renderSearch(data);
  } catch (error) {
    setStatus(error.message, "has-error");
  } finally {
    searchButton.disabled = false;
    searchButton.textContent = "Найти похожие задачи";
  }
});

loadMetadata();
