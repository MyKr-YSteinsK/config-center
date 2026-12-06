"use strict";

const historyLimit = 50;
const lookup = document.getElementById("lookup");
const lookupStatus = document.getElementById("lookup-status");
const results = document.getElementById("results");
const versionPicker = document.getElementById("version");
const targetPicker = document.getElementById("target-version");
const selectedCard = document.getElementById("selected");
const targetCard = document.getElementById("target");
const targetTitle = document.getElementById("target-title");
const comparisonStatus = document.getElementById("comparison-status");
const valueDiff = document.getElementById("value-diff");
const diffSummary = document.getElementById("diff-summary");
const diffLines = document.getElementById("diff-lines");
const diffRow = document.getElementById("diff-row").content.firstElementChild;
const historyList = document.getElementById("history");
const loadOlder = document.getElementById("load-older");
const historyStatus = document.getElementById("history-status");
const historyRow = document.getElementById("history-row").content.firstElementChild;
const timeFormat = new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "medium" });
let activeRequest;
let view;

class ConnectionError extends Error {}

function showStatus(element, message, kind = "info") {
  element.textContent = message;
  element.dataset.kind = kind;
}

function decodeVersion(key, value, context) {
  if (key !== "version" || typeof value !== "number") return value;
  // The API uses a Java long. Read the original digits before rounding to a JavaScript Number.
  return context?.source ?? (Number.isSafeInteger(value) ? String(value) : null);
}

function responseError(response, message, traceId = response.headers.get("X-Trace-Id")) {
  return new Error(`${message}（HTTP ${response.status}${traceId ? `，追踪号 ${traceId}` : ""}）`);
}

async function readRows(path, params, signal) {
  const query = new URLSearchParams(params);
  const response = await fetch(`${path}?${query}`, { cache: "no-store", signal }).catch(error => {
    if (error instanceof TypeError) {
      throw new ConnectionError("无法连接配置中心。请确认本机服务已启动，再重试。");
    }
    throw error;
  });
  let payload;
  try {
    payload = JSON.parse(await response.text(), decodeVersion);
  } catch {
    throw responseError(response, response.ok ? "服务返回的配置数据无法读取" : "读取配置失败");
  }
  if (!response.ok || payload?.code !== 0) {
    throw responseError(response, payload?.message || "读取配置失败", payload?.traceId);
  }
  if (!Array.isArray(payload.data) || !payload.data.every(row =>
    typeof row?.version === "string" && /^[1-9]\d{0,18}$/.test(row.version) && typeof row.value === "string"
  )) {
    throw responseError(response, "服务返回的配置或版本格式无法识别", payload.traceId);
  }
  return payload.data;
}

async function readHistory(scope, signal, beforeVersion) {
  const params = { ...scope, limit: historyLimit };
  if (beforeVersion) params.beforeVersion = beforeVersion;
  const rows = await readRows("../api/configs/history", params, signal);
  if (rows.length > historyLimit) throw new Error("历史分页超出范围，请重新查询。");

  // The cursor is exclusive. Compare decimal version strings as exact integers.
  let upper = beforeVersion ? BigInt(beforeVersion) : (1n << 63n);
  for (const row of rows) {
    const version = BigInt(row.version);
    if (version >= upper) throw new Error("历史版本顺序异常，请重新查询。");
    upper = version;
  }
  return rows;
}

function olderCursor(rows) {
  const oldest = rows.at(-1)?.version;
  return rows.length === historyLimit && oldest !== "1" ? oldest : null;
}

function scopeLabel(scope) {
  return `应用 ${JSON.stringify(scope.app)} · 环境 ${JSON.stringify(scope.env)} · 键 ${JSON.stringify(scope.key)}`;
}

function setTime(element, value) {
  const timestamp = Date.parse(value);
  element.dateTime = value ?? "";
  element.textContent = Number.isFinite(timestamp) ? timeFormat.format(timestamp) : (value ?? "");
}

function setSnapshot(card, row, timeField, scope) {
  card.hidden = !row;
  if (!row) return;
  card.querySelector("[data-version]").textContent = `v${row.version}`;
  card.querySelector("[data-value]").textContent = row.value;
  const description = card.querySelector("[data-description]");
  description.textContent = row.description ?? "";
  description.hidden = !row.description;
  setTime(card.querySelector("time"), row[timeField]);
  const originalName = card.querySelector("[data-original-name]");
  originalName.hidden = row.app === scope.app && row.env === scope.env && row.key === scope.key;
  originalName.textContent = originalName.hidden ? "" : `历史原名 · ${scopeLabel(row)}`;
}

function actionLabel(row) {
  if (row.action === "ROLLBACK") return "回滚";
  if (row.action === "UPSERT") return row.version === "1" ? "创建" : "更新";
  return "变更";
}

function appendHistory(rows) {
  for (const row of rows) {
    const item = historyRow.cloneNode(true);
    item.dataset.version = row.version;
    item.dataset.action = row.action ?? "";
    item.querySelector("[data-version]").textContent = `v${row.version}`;
    const versionButton = item.querySelector(".history-version");
    versionButton.setAttribute("aria-label", `将 v${row.version} 设为起始版本`);
    versionButton.addEventListener("click", () => {
      versionPicker.value = row.version;
      renderComparison();
    });
    item.querySelector("[data-action]").textContent = actionLabel(row);
    setTime(item.querySelector("time"), row.createdAt);
    const reason = item.querySelector("[data-reason]");
    reason.textContent = row.reason ?? "";
    reason.hidden = !row.reason;
    const operator = item.querySelector("[data-operator]");
    operator.textContent = row.operator ? `操作人 ${row.operator}` : "";
    operator.hidden = !row.operator;
    historyList.append(item);
    const label = `v${row.version} · ${actionLabel(row)}`;
    versionPicker.add(new Option(label, row.version));
    if (row.version !== view.current.version) targetPicker.add(new Option(label, row.version));
  }
  document.getElementById("history-count").textContent = `${historyList.childElementCount} 个版本`;
}

function versionsForComparison() {
  const { current, history } = view;
  return {
    selected: history.find(row => row.version === versionPicker.value),
    target: history.find(row => row.version === targetPicker.value) ?? current,
  };
}

function renderValueDiff(selected, target) {
  valueDiff.hidden = !selected || selected.value === target.value;
  diffLines.replaceChildren();
  diffSummary.textContent = "";
  if (valueDiff.hidden || !valueDiff.open) return;

  const changes = changedValueLines(selected.value, target.value);
  if (changes === null) {
    diffSummary.textContent = "配置值的行数超出对照范围，原文见上方。";
    return;
  }
  let removed = 0;
  diffLines.replaceChildren(...changes.map(change => {
    const item = diffRow.cloneNode(true);
    const isRemoval = change.type === "removed";
    if (isRemoval) removed++;
    item.dataset.change = change.type;
    item.querySelector("[data-line-position]").textContent = `${isRemoval ? "删除" : "新增"} ${change.number}`;
    item.querySelector("[data-line-text]").textContent = change.text;
    item.querySelector("[data-line-ending]").textContent = change.ending;
    return item;
  }));
  diffSummary.textContent = `v${selected.version} → v${target.version} · 删除 ${removed} 行 · 新增 ${changes.length - removed} 行`;
}

function renderComparison() {
  if (!view) return;
  const { scope, current } = view;
  const { selected, target } = versionsForComparison();
  const isCurrent = target === current;
  const currentTitle = view.stale ? "上次读取的当前版本" : "当前版本";
  setSnapshot(selectedCard, selected, "createdAt", scope);
  setSnapshot(targetCard, target, isCurrent ? "updatedAt" : "createdAt", scope);
  targetTitle.textContent = isCurrent ? currentTitle : "对照历史";
  targetCard.classList.toggle("current", isCurrent);
  for (const item of historyList.children) {
    const isSelected = item.dataset.version === selected?.version;
    item.dataset.selected = isSelected;
    item.querySelector(".history-version").setAttribute("aria-pressed", String(isSelected));
  }
  renderValueDiff(selected, target);

  if (!selected) {
    comparisonStatus.dataset.kind = "info";
    comparisonStatus.textContent = "当前配置尚无历史记录。";
    return;
  }
  const sameValue = target.value === selected.value;
  const sameDescription = (target.description ?? "") === (selected.description ?? "");
  const versionNote = target.version === selected.version ? "同一版本" : "版本不同";
  const valueNote = sameValue ? "值相同" : "值不同";
  comparisonStatus.dataset.kind = sameValue ? "equal" : "different";
  comparisonStatus.textContent = `${valueNote}，${versionNote}${sameDescription ? "" : "，说明不同"}。`;
}

function renderView(scope, current, history) {
  view = { scope, current, history, beforeVersion: olderCursor(history) };
  document.getElementById("loaded-scope").textContent = scopeLabel(scope);
  historyList.replaceChildren();
  versionPicker.replaceChildren();
  targetPicker.replaceChildren(new Option(`当前 v${current.version}`, ""));
  appendHistory(history);
  historyList.scrollTop = 0;
  historyList.removeAttribute("aria-busy");
  loadOlder.hidden = view.beforeVersion === null;
  loadOlder.removeAttribute("aria-disabled");
  showStatus(historyStatus, "");
  valueDiff.open = false;
  document.getElementById("version-pickers").hidden = history.length === 0;
  versionPicker.value = (history.find(row => row.version !== current.version) ?? history[0])?.version ?? "";
  renderComparison();
  results.hidden = false;
}

function showStaleView() {
  view.stale = true;
  targetPicker.options[0].textContent = `上次读取 v${view.current.version}`;
  loadOlder.hidden = true;
  historyList.removeAttribute("aria-busy");
  showStatus(historyStatus, "");
  renderComparison();
  results.hidden = false;
  showStatus(lookupStatus, "无法连接配置中心。下方是上次成功查询的结果。请确认本机服务已启动，再重新查询。", "error");
}

versionPicker.addEventListener("change", renderComparison);
targetPicker.addEventListener("change", renderComparison);
valueDiff.addEventListener("toggle", () => {
  if (!view || !valueDiff.open || valueDiff.hidden) return;
  const { selected, target } = versionsForComparison();
  renderValueDiff(selected, target);
});
loadOlder.addEventListener("click", async () => {
  if (activeRequest || !view?.beforeVersion || view.stale) return;
  const request = new AbortController();
  activeRequest = request;
  const { signal } = request;
  loadOlder.setAttribute("aria-disabled", "true");
  historyList.setAttribute("aria-busy", "true");
  showStatus(historyStatus, "正在读取更早版本…");
  try {
    const older = await readHistory(view.scope, signal, view.beforeVersion);
    if (signal.aborted) return;
    view.history.push(...older);
    view.beforeVersion = olderCursor(older);
    appendHistory(older);
    showStatus(historyStatus, view.beforeVersion ? `已加载 ${older.length} 个更早版本。` : "已到最早版本。");
  } catch (error) {
    if (!signal.aborted) showStatus(historyStatus, error.message, "error");
  } finally {
    if (activeRequest === request) {
      activeRequest = undefined;
      historyList.removeAttribute("aria-busy");
      loadOlder.setAttribute("aria-disabled", String(!view.beforeVersion));
    }
  }
});

lookup.addEventListener("submit", async event => {
  event.preventDefault();
  activeRequest?.abort();
  const request = new AbortController();
  activeRequest = request;
  const { signal } = request;
  const app = lookup.elements.app.value;
  const env = lookup.elements.env.value;
  const key = lookup.elements.key.value;
  const scope = { app, env, key };
  if (view && (view.scope.app !== app || view.scope.env !== env || view.scope.key !== key)) {
    view = undefined;
  }
  results.hidden = true;
  lookup.setAttribute("aria-busy", "true");
  showStatus(lookupStatus, "正在查询当前配置和历史…");

  try {
    for (let attempt = 0; attempt < 2; attempt++) {
      const [rows, history] = await Promise.all([
        readRows("../api/configs", { app, env }, signal),
        readHistory(scope, signal),
      ]);
      if (signal.aborted) return;
      const current = rows.find(row => row.key === key && row.app === app && row.env === env);
      const latest = history[0];
      if (!current && !latest) {
        view = undefined;
        showStatus(lookupStatus, rows.length === 0
          ? "该应用和环境下未找到配置。请核对应用和环境，或先保存一条配置再查询。"
          : "该应用和环境下未找到这个键。请核对键名的大小写和首尾空格。");
        return;
      }
      const matchesLatest = current && (!latest || (
        current.version === latest.version &&
        current.value === latest.value &&
        (current.description ?? "") === (latest.description ?? "")
      ));
      if (matchesLatest) {
        renderView(scope, current, history);
        showStatus(lookupStatus, "");
        return;
      }
      if (attempt === 0) showStatus(lookupStatus, "当前配置与最新历史未对齐，正在重新读取…");
    }
    view = undefined;
    showStatus(lookupStatus, "当前配置与最新历史未对齐，请重新查询。", "error");
  } catch (error) {
    if (!signal.aborted) {
      if (error instanceof ConnectionError && view) {
        showStaleView();
      } else {
        view = undefined;
        showStatus(lookupStatus, error.message, "error");
      }
    }
  } finally {
    if (activeRequest === request) {
      lookup.removeAttribute("aria-busy");
      activeRequest = undefined;
      request.abort();
    }
  }
});
