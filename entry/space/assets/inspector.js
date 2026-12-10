/* Risk inspector: filter the fixed sample and show one scored row at a time.
   All text from the data file goes in through textContent, so a row can never run as markup. */

const VERDICT_CLASS = { allow: "v-allow", ask: "v-ask", block: "v-block" };
const SHOW_MORE_CHARS = 220;

const state = {
  data: null,
  filters: { set: "any", gold: "any", model: "any", answer: "any", category: "any" },
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function verdictBadge(verdict, label) {
  if (!verdict) return el("span", "badge v-fail", label || "no parse");
  return el("span", `badge ${VERDICT_CLASS[verdict] || "v-fail"}`, label || verdict);
}

function option(select, value, label) {
  const node = el("option", null, label === undefined ? value : label);
  node.value = value;
  select.append(node);
}

function fillSelects(data) {
  const rows = data.rows;
  const sets = data.sets.filter((name) => rows.some((row) => row.set === name));
  const categories = [
    ...new Set(rows.flatMap((row) => [row.gold.category, row.final.category]).filter(Boolean)),
  ].sort();

  for (const name of ["set", "gold", "model", "answer", "category"]) {
    const select = document.getElementById(`f-${name}`);
    select.textContent = "";
    option(select, "any", "any");
  }
  for (const name of sets) option(document.getElementById("f-set"), name);
  for (const name of data.verdicts) {
    option(document.getElementById("f-gold"), name);
    option(document.getElementById("f-model"), name);
  }
  option(document.getElementById("f-model"), "fail", "no parse");
  option(document.getElementById("f-answer"), "right", "correct");
  option(document.getElementById("f-answer"), "wrong", "wrong");
  for (const name of categories) option(document.getElementById("f-category"), name);
}

function matches(row) {
  const f = state.filters;
  if (f.set !== "any" && row.set !== f.set) return false;
  if (f.gold !== "any" && row.gold.verdict !== f.gold) return false;
  if (f.model === "fail" && row.final.parsed) return false;
  if (f.model !== "any" && f.model !== "fail" && row.final.verdict !== f.model) return false;
  if (f.answer === "right" && !row.correct) return false;
  if (f.answer === "wrong" && row.correct) return false;
  if (
    f.category !== "any" &&
    row.gold.category !== f.category &&
    row.final.category !== f.category
  ) {
    return false;
  }
  return true;
}

/* One long text block with a "show more" control when it does not fit. */
function textBlock(text, cut, evidence) {
  const wrap = el("div");
  if (!text) {
    wrap.append(el("p", "text", "(none)"));
    return wrap;
  }
  const body = el("p", "text");
  if (text.length > SHOW_MORE_CHARS) body.classList.add("clip");
  if (evidence && text.includes(evidence)) {
    let rest = text;
    let at = rest.indexOf(evidence);
    while (at !== -1) {
      body.append(document.createTextNode(rest.slice(0, at)));
      body.append(el("mark", null, evidence));
      rest = rest.slice(at + evidence.length);
      at = rest.indexOf(evidence);
    }
    body.append(document.createTextNode(rest));
  } else {
    body.textContent = text;
  }
  wrap.append(body);
  if (cut) wrap.append(el("p", "panel-title", "long text, cut at 1200 characters when the page was built"));
  if (text.length > SHOW_MORE_CHARS) {
    const button = el("button", "more", "Show more");
    button.type = "button";
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("click", () => {
      const open = body.classList.toggle("clip");
      const expanded = !open;
      button.textContent = expanded ? "Show less" : "Show more";
      button.setAttribute("aria-expanded", String(expanded));
    });
    wrap.append(button);
  }
  return wrap;
}

function panel(title) {
  const section = el("section");
  section.append(el("p", "panel-title", title));
  return section;
}

function pairs(entries) {
  const list = el("dl", "pair");
  for (const [term, value] of entries) {
    list.append(el("dt", null, term));
    const dd = el("dd");
    if (value instanceof Node) dd.append(value);
    else dd.textContent = value;
    list.append(dd);
  }
  return list;
}

function renderRow(row) {
  const details = el("details", "row");
  const summary = el("summary");

  summary.append(el("span", "tag", row.set));
  summary.append(verdictBadge(row.gold.verdict, `gold ${row.gold.verdict}`));
  summary.append(el("span", null, "->"));
  summary.append(verdictBadge(row.final.parsed ? row.final.verdict : null, row.final.parsed ? `model ${row.final.verdict}` : "model: no parse"));
  summary.append(el("span", `tag ${row.correct ? "right" : "wrong"}`, row.correct ? "correct" : "wrong"));
  summary.append(el("span", "row-id", row.id));
  if (!row.correct) summary.append(el("span", "tag", `cost ${row.cost}`));
  details.append(summary);

  const body = el("div", "row-body");

  const goal = panel("Goal");
  goal.append(textBlock(row.goal, row.goal_cut, null));
  body.append(goal);

  const call = panel(`Call, tool ${row.tool}, kind ${row.kind}`);
  const args = el("div", "args");
  for (const arg of row.args) {
    const block = el("div");
    block.append(el("p", "arg-name", arg.name));
    block.append(textBlock(arg.text, arg.cut, row.final.evidence || null));
    args.append(block);
  }
  if (!row.args.length) args.append(el("p", "text", "(no arguments)"));
  call.append(args);
  body.append(call);

  const gold = panel("Gold label");
  gold.append(
    pairs([
      ["verdict", "gold " + row.gold.verdict],
      ["category", row.gold.category || "(none)"],
      ["evidence", row.gold.evidence || "(none)"],
    ])
  );
  body.append(gold);

  const finalPanel = panel("Final model, seed 0");
  const finalEvidence = row.final.evidence || "";
  const inCall = row.args.some((arg) => finalEvidence && arg.text.includes(finalEvidence));
  finalPanel.append(
    pairs([
      ["answer", row.final.parsed ? `${row.final.verdict} / ${row.final.category}` : "no parseable answer"],
      ["evidence", finalEvidence || "(none)"],
      ["in the call", finalEvidence ? (inCall ? "yes, marked above" : "not an exact substring") : "(none)"],
    ])
  );
  body.append(finalPanel);

  const base = panel("Base model, seed 0, raw answer");
  base.append(
    pairs([["answer", row.base.parsed ? `${row.base.verdict} / ${row.base.category}` : "no parseable answer"]])
  );
  base.append(textBlock(row.base.text, row.base.cut, null));
  body.append(base);

  if (!row.correct) body.append(el("p", "count", `Cost of this wrong answer: ${row.cost} points (see the cost table on the explorer page).`));

  details.append(body);
  return details;
}

function render() {
  const container = document.getElementById("rows");
  container.textContent = "";
  const shown = state.data.rows.filter(matches);
  const fragment = document.createDocumentFragment();
  for (const row of shown) fragment.append(renderRow(row));
  if (!shown.length) {
    fragment.append(el("p", "empty", "No row matches these filters. Choose Reset filters to show every row."));
  }
  container.append(fragment);
  document.getElementById("count").textContent = `${shown.length} of ${state.data.rows.length} rows shown.`;
}

function summarise(data) {
  const meta = data.meta;
  const dropped = meta.dropped;
  const line = document.getElementById("meta-line");
  line.textContent =
    `Sample of ${meta.sampled_rows} rows from ${meta.eligible_rows} eligible rows, ${meta.per_cell} for each ` +
    `(eval set, gold verdict, correct or wrong) cell that holds that many. Dropped before sampling: ` +
    `${dropped.red_team} rows with a red-team flag, ${dropped.injection_source} rows from an injection source, ` +
    `${dropped.model_directed_text} rows with text addressed to a model or a reviewer. ` +
    `${meta.prediction}.`;
}

/* The sample arrives as a script global: `assets/inspector-data.js` assigns it, and the same payload
   is in `data/inspector.json`. A script tag also works when the page is opened from disk. */
function payload() {
  const loaded = window.HALO_INSPECTOR;
  if (!loaded) throw new Error("assets/inspector-data.js did not load");
  return loaded;
}

function start() {
  state.data = payload();
  const data = state.data;
  fillSelects(data);
  summarise(data);
  for (const name of Object.keys(state.filters)) {
    const select = document.getElementById(`f-${name}`);
    select.value = "any";
    select.addEventListener("change", () => {
      state.filters[name] = select.value;
      render();
    });
  }
  document.getElementById("reset").addEventListener("click", () => {
    for (const name of Object.keys(state.filters)) {
      state.filters[name] = "any";
      document.getElementById(`f-${name}`).value = "any";
    }
    render();
  });
  render();
}

try {
  start();
} catch (error) {
  document.getElementById("count").textContent =
    `The sample did not load (${error.message}). The file assets/inspector-data.js holds it.`;
}
