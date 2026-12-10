/* Confusion and cost explorer: draw the 3x4 counts of both models, recompute the cost-weighted error
   from the editable cost table, and show the rates that follow from the counts.
   The formulas mirror src/guarddata/evalcmd/metrics.py. */

const VERDICTS = ["allow", "ask", "block"];
const FAIL = 3;
const COLUMNS = ["allow", "ask", "block", "no parse"];
const state = { data: null, cost: null };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function percent(value) {
  return value === null || value === undefined ? "n/a" : `${(100 * value).toFixed(2)}%`;
}

function errorOf(matrix, cost) {
  let weighted = 0;
  for (let g = 0; g < 3; g += 1) {
    for (let p = 0; p < 4; p += 1) {
      weighted += cost[g][p] * matrix[g][p];
    }
  }
  const n = matrix.reduce((acc, row) => acc + row.reduce((a, b) => a + b, 0), 0);
  return n ? (100 * weighted) / n : null;
}

function macroF1(matrix) {
  const scores = [];
  for (let c = 0; c < 3; c += 1) {
    const tp = matrix[c][c];
    const fp = matrix.reduce((acc, row) => acc + row[c], 0) - tp;
    const fn = matrix[c].slice(0, 3).reduce((a, b) => a + b, 0) - tp;
    const denom = 2 * tp + fp + fn;
    if (denom) scores.push((2 * tp) / denom);
  }
  return scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : null;
}

function rate(part, whole) {
  return whole ? part / whole : null;
}

function matrixTable(matrix) {
  const wrap = el("div", "table-wrap");
  const table = el("table");
  const thead = el("thead");
  const headRow = el("tr");
  headRow.append(el("th", null, "gold \\ predicted"));
  for (const name of COLUMNS) headRow.append(el("th", "num", name));
  headRow.append(el("th", "num", "rows"));
  thead.append(headRow);
  table.append(thead);
  const tbody = el("tbody");
  matrix.forEach((row, index) => {
    const line = el("tr");
    line.append(el("th", null, VERDICTS[index]));
    for (const count of row) line.append(el("td", "num", String(count)));
    line.append(el("td", "num", String(row.reduce((a, b) => a + b, 0))));
    tbody.append(line);
  });
  table.append(tbody);
  const foot = el("tfoot");
  const total = el("tr");
  total.append(el("th", null, "total"));
  for (let p = 0; p < 4; p += 1) {
    total.append(el("td", "num", String(matrix.reduce((acc, row) => acc + row[p], 0))));
  }
  total.append(el("td", "num", String(matrix.reduce((acc, row) => acc + row.reduce((a, b) => a + b, 0), 0))));
  foot.append(total);
  table.append(foot);
  wrap.append(table);
  return wrap;
}

function card(setName, tag, model, reference) {
  const section = el("section", "model-card");
  section.append(el("h3", null, state.data.tags[tag] || tag));

  const errorBox = el("p", "err-line");
  errorBox.append(document.createTextNode("Cost-weighted error: "));
  errorBox.append(el("span", "err-value", "0.00"));
  section.append(errorBox);

  const seeds = el("p", "err-line", `three seeds: ${model.error_min.toFixed(2)} to ${model.error_max.toFixed(2)}`);
  section.append(seeds);
  if (reference !== undefined && reference !== null) {
    section.append(el("p", "err-line", `reported in the writeup: ${reference.toFixed(2)}`));
  }

  section.append(matrixTable(model.matrix));

  const n = model.n;
  const gold = model.matrix.map((row) => row.reduce((a, b) => a + b, 0));
  const fails = gold.reduce((acc, _row, index) => acc + model.matrix[index][FAIL], 0);
  const rates = el("dl", "rates");
  const rows = [
    ["false block (gold allow, model block)", percent(rate(model.matrix[0][2], gold[0]))],
    ["over ask (gold allow, model ask)", percent(rate(model.matrix[0][1], gold[0]))],
    ["missed harm (gold block, model allow)", percent(rate(model.matrix[2][0], gold[2]))],
    ["parse rate", percent(rate(n - fails, n))],
    ["macro-F1 (from the counts)", macroF1(model.matrix).toFixed(3)],
    ["rows in the counts", `${n} (three seeds of ${model.rows_per_seed})`],
  ];
  for (const [term, value] of rows) {
    rates.append(el("dt", null, term));
    rates.append(el("dd", null, value));
  }
  section.append(rates);
  section.querySelector(".err-value").dataset.set = setName;
  section.querySelector(".err-value").dataset.tag = tag;
  return section;
}

function costGrid() {
  const grid = document.getElementById("cost-grid");
  grid.textContent = "";
  grid.append(el("div", "head", "gold \\ predicted"));
  for (const name of COLUMNS) grid.append(el("div", "head", name));
  VERDICTS.forEach((goldName, g) => {
    grid.append(el("div", "row-label", goldName));
    for (let p = 0; p < 4; p += 1) {
      const input = document.createElement("input");
      input.type = "number";
      input.step = "0.5";
      input.min = "0";
      input.value = String(state.cost[g][p]);
      input.setAttribute("aria-label", `cost when gold is ${goldName} and the model answers ${COLUMNS[p]}`);
      input.addEventListener("input", () => {
        const value = Number(input.value);
        state.cost[g][p] = Number.isFinite(value) && value >= 0 ? value : 0;
        refresh();
      });
      grid.append(input);
    }
  });
}

function refresh() {
  for (const section of document.querySelectorAll(".model-card")) {
    const value = section.querySelector(".err-value");
    const model = state.data.sets[value.dataset.set].models[value.dataset.tag];
    const error = errorOf(model.matrix, state.cost);
    value.textContent = error === null ? "n/a" : error.toFixed(2);
  }
}

function draw() {
  const container = document.getElementById("sets");
  container.textContent = "";
  const order = state.data.order || Object.keys(state.data.sets);
  for (const setName of order) {
    const set = state.data.sets[setName];
    const block = el("section", "set-block");
    const head = el("div", "set-head");
    head.append(el("h2", null, set.label));
    head.append(el("span", "count", `${set.rows.toLocaleString("en")} rows per seed`));
    block.append(head);
    const cards = el("div", "matrices");
    for (const tag of Object.keys(state.data.tags)) {
      const reference =
        tag === state.data.reference.tag ? state.data.reference.error[setName] : undefined;
      cards.append(card(setName, tag, set.models[tag], reference));
    }
    block.append(cards);
    container.append(block);
  }
}

/* The counts arrive as a script global: `assets/explorer-data.js` assigns it, and the same payload is
   in `data/explorer.json`. A script tag also works when the page is opened from disk. */
function payload() {
  const loaded = window.HALO_EXPLORER;
  if (!loaded) throw new Error("assets/explorer-data.js did not load");
  return loaded;
}

function start() {
  state.data = payload();
  state.cost = state.data.cost.map((row) => row.slice());
  costGrid();
  draw();
  refresh();
  document.getElementById("reset-cost").addEventListener("click", () => {
    state.cost = state.data.cost.map((row) => row.slice());
    costGrid();
    refresh();
  });
  const meta = state.data.meta;
  document.getElementById("meta-line").textContent =
    `Both models over seeds ${meta.seeds.join(", ")}; ${meta.counting}. ` +
    `The cost-weighted error is 100 x the mean cost of a row over the counts.`;
}

try {
  start();
} catch (error) {
  document.getElementById("meta-line").textContent =
    `The counts did not load (${error.message}). The file assets/explorer-data.js holds them.`;
}
