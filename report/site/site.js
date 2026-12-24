"use strict";

const data = window.benchmarkData;
const labels = {
  batch_resource_cleanup: "批量句柄清理", block_fetch_bounds: "块读取边界",
  bounded_remove: "限深删除", deep_archive_paths: "深层归档路径",
  delimiter_split: "分隔符读取", directory_pruning: "目录裁剪",
  mmap_release: "映射释放", noop_move: "同路径搬运", pathlike_directory: "目录 PathLike",
  pathlike_download: "下载 PathLike", persistent_eviction: "持久淘汰",
  read_after_eof: "越过 EOF", tar_links: "TAR 链接", tar_ownership: "TAR 流所有权",
  transaction_mode: "事务替换权限", wrapper_writes: "异步包装写入", zip_write_modes: "ZIP 写入模式",
  format: "产物格式", selection: "事件和窗口筛选", clock: "质心时钟",
  period_search: "周期搜索", counts: "折叠计数", exposure: "相位曝光",
  parameters: "频率与漂移范围", diagnostics: "观测相量", coherence: "训练相干度", holdout: "留出相位",
};
const notes = {
  "fsspec-pilot": "Messages Terminal，64 轮。GPT 的原补丁按修订版复判后的 F2P 为 39/39。有效试做数量不平衡，换预算时中止的轨迹未计入。",
  "fsspec-matched": "mini-SWE-agent 2.4.6，最多 1,000 步、12 小时，每次请求 128,000 输出 token。只计独立判分已完成的有效试做。",
  "nicer-matched": "历史平衡批次，GPT-6.1 Sol 与 DeepSeek 1017 各两次。这批尚未建立严格的进程级禁网。",
  "nicer-phase": "多观测候选使用相同的 mini-SWE-agent 和预算。三个能段共 39 项科学检查，包含独立留出观测。",
  "nicer-later": "后续 GPT-6.2 批次。GPT 只完成一次有效作答。DeepSeek 第一次未交付，第二次通过。",
  "nicer-primary": "初版科学批次。DeepSeek 的两次有效试做用于分析组内波动。GPT 的异常尝试单列。",
  "nicer-ernie": "补充模型试做。一次质心时钟失败，一次未交付。未纳入 GPT 与 DeepSeek 的同条件对照。",
};
const order = ["fsspec-pilot", "fsspec-matched", "nicer-matched", "nicer-phase", "nicer-later", "nicer-primary", "nicer-ernie"];
const select = document.querySelector("#cohort");

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined && value !== null) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function table(headers, className) {
  const result = element("table", null, className);
  const row = result.createTHead().insertRow();
  for (const text of headers) {
    const node = element("th", text);
    node.scope = "col";
    row.append(node);
  }
  return result;
}

function ratio(value, total) {
  return value === null || value === undefined ? "—" : `${value}/${total}`;
}

function render() {
  const key = select.value;
  const cohort = data.cohorts[key];
  const rows = cohort.rows;
  const pending = (key === "fsspec-matched" && !data.matchedComplete) || cohort.complete === false;
  document.querySelector("#cohort-note").textContent = notes[key] +
    (cohort.invalid ? ` 另有 ${cohort.invalid} 次基础设施异常。` : "") +
    (pending ? " 本批次仍在进行，当前仅展示已判分试做。" : "");
  document.querySelector("#group-cohort").textContent = cohort.title;
  const cards = document.querySelector("#model-cards");
  const scores = document.querySelector("#score-table");
  const groups = document.querySelector("#group-table");
  cards.replaceChildren();
  scores.replaceChildren();
  groups.replaceChildren();
  if (!rows.length) {
    const message = pending ? "评测进行中，暂无可入表成绩。" : "该批次暂无有效试做。";
    scores.append(element("p", message, "empty"));
    groups.append(element("p", "分组明细将在有效试做归档后显示。", "empty"));
    return;
  }
  const perModel = new Map();
  for (const trial of rows) {
    if (!perModel.has(trial.model)) perModel.set(trial.model, []);
    perModel.get(trial.model).push(trial);
  }
  for (const [model, trials] of perModel) {
    const card = element("div", null, "model-card");
    const passes = trials.reduce((count, trial) => count + trial.reward, 0);
    const scores = trials.filter((trial) => trial.passed !== null).map((trial) => trial.passed);
    const missing = trials.length - scores.length;
    const low = Math.min(...scores);
    const high = Math.max(...scores);
    const coverage = scores.length ? `${low === high ? low : `${low}–${high}`}/${trials[0].expected}` : "未执行";
    const measure = cohort.software ? "F2P" : "科学检查";
    card.append(element("p", `${model} · ${measure}`), element("b", coverage),
      element("p", `整题通过 ${passes}/${trials.length}` + (missing ? ` · ${missing} 次未交付` : "")));
    cards.append(card);
  }
  const head = ["模型", "试验", "整题分", cohort.software ? "F2P" : "科学检查"];
  if (cohort.software) head.push("P2P");
  head.push("作答时间", "说明");
  const result = table(head);
  const body = result.createTBody();
  for (const trial of rows) {
    const tr = body.insertRow();
    const cells = [trial.model, trial.id, String(trial.reward), ratio(trial.passed, trial.expected)];
    if (cohort.software) cells.push(ratio(trial.p2p, trial.p2pExpected));
    cells.push(trial.seconds === null ? "—" : `${trial.seconds} 秒`, trial.note || "—");
    cells.forEach((value, index) => {
      const cell = tr.insertCell();
      cell.textContent = value;
      if (index === cells.length - 1) cell.className = "note";
      else if (index >= 2) cell.className = "scores";
      if (index === 2) cell.dataset.value = value;
    });
  }
  scores.append(result);
  const detail = table(["分组", ...rows.map((row) => row.model)], "group-table");
  rows.forEach((row, index) => detail.tHead.rows[0].cells[index + 1].append(element("small", row.id)));
  const observed = new Set(rows.flatMap((row) => Object.keys(row.groups)));
  const keys = Object.keys(labels).filter((key) => observed.has(key));
  const groupBody = detail.createTBody();
  for (const name of keys) {
    const tr = groupBody.insertRow();
    tr.insertCell().textContent = labels[name];
    for (const trial of rows) {
      const state = trial.groups[name];
      const className = state === true ? "passed" : state === false ? "failed" : "missing";
      const text = state === true ? "通过" : state === false ? "失败" : "未执行";
      const cell = tr.insertCell();
      const dot = element("i", null, `dot ${className}`);
      dot.setAttribute("role", "img");
      dot.setAttribute("aria-label", text);
      dot.title = text;
      cell.append(dot);
    }
  }
  if (keys.length) groups.append(detail);
  else groups.append(element("p", "这一组有效试做均未提交科学产物。", "empty"));
}

for (const key of order) {
  const option = element("option", data.cohorts[key].title);
  option.value = key;
  select.append(option);
}
select.value = data.cohorts["fsspec-matched"].rows.length ? "fsspec-matched" : "fsspec-pilot";
select.addEventListener("change", render);
render();
