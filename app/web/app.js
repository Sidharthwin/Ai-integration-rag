"use strict";

const $ = (id) => document.getElementById(id);

// Text from documents and the LLM is only ever added as text, never as HTML.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== ""));
  return node;
}

const ALL = { kind: "all", label: "all documents", filters: {} };
let scope = ALL;
let documents = [];
let ready = false;
let asking = null; // AbortController while a question is open
let adminKey = sessionStorage.getItem("admin-key") || "";
let afterKey = null; // what to do once a key has been accepted

// ---- server -------------------------------------------------------------

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, { method = "GET", body, signal, key = adminKey } = {}) {
  const headers = {};
  if (key) headers["X-API-Key"] = key;
  if (body) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, signal, body: body && JSON.stringify(body) });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, "The server can't be reached. Check that it is running, then try again.");
  }
  const data = await response.json().catch(() => null);
  if (response.ok) return data;
  let detail = data?.detail;
  if (response.status === 422) detail = "That question can't be read. Use at least one word and at most 2,000 characters.";
  if (response.status === 409 && path === "/ask") detail = "There are no documents to search yet. Select Sync Drive, then ask again.";
  throw new ApiError(response.status, detail || `The server returned an error (HTTP ${response.status}).`);
}

// ---- library ------------------------------------------------------------

const folderOf = (doc) => doc.path.slice(0, -doc.file_name.length).replace(/\/$/, "");

async function loadLibrary() {
  const [health, docs] = await Promise.all([api("/health"), api("/documents")]);
  documents = docs;
  ready = health.ready;
  const known = scope.kind === "all"
    || documents.some((d) => d.status === "indexed" && (scope.kind === "file" ? d.doc_id === scope.id : inFolder(d, scope.id)));
  if (!known) scope = ALL;
  drawLibrary();
  drawEmpty(health.needs_resync);
}

const inFolder = (doc, folder) => `${folderOf(doc)}/`.startsWith(`${folder}/`);

function scopeButton(next, className, ...content) {
  const button = el("button", { type: "button", className }, ...content);
  button.setAttribute("aria-pressed", String(scope.kind === next.kind && scope.id === next.id));
  button.onclick = () => {
    scope = next;
    drawLibrary();
    showLibrary(false);
    $("query").focus();
  };
  return button;
}

function drawLibrary() {
  const nav = $("documents");
  const top = nav.scrollTop;
  nav.replaceChildren();
  const usable = documents.filter((d) => d.status === "indexed");
  const unread = documents.filter((d) => d.status !== "indexed");

  if (usable.length) nav.append(scopeButton(ALL, "", `All documents (${usable.length})`));
  const folders = group(usable, folderOf);
  for (const [folder, docs] of [...folders].sort(([a], [b]) => a.localeCompare(b))) {
    if (folder) {
      nav.append(scopeButton({ kind: "folder", id: folder, label: folder, filters: { folders: [folder] } }, "folder", folder));
    }
    const list = el("ul", { className: folder ? "files" : "" });
    for (const doc of docs) {
      const notes = [doc.superseded && "Replaced by a newer version", doc.reason, ...doc.warnings].filter(Boolean);
      const target = { kind: "file", id: doc.doc_id, label: doc.file_name, filters: { doc_ids: [doc.doc_id] } };
      list.append(el("li", {}, scopeButton(target, "", doc.file_name, ...notes.map(noteLine))));
    }
    nav.append(list);
  }
  if (unread.length) {
    const list = el("ul");
    for (const doc of unread) list.append(el("li", { className: "unread" }, doc.path, noteLine(doc.reason)));
    nav.append(el("h2", {}, `Not searchable (${unread.length})`), list);
  }
  nav.scrollTop = top;

  const line = $("scope");
  line.replaceChildren(`Searching ${scope.label}`);
  if (scope !== ALL) {
    const clear = el("button", { type: "button", className: "quiet" }, "Search everything");
    clear.onclick = () => { scope = ALL; drawLibrary(); $("query").focus(); };
    line.append(clear);
  }
  // Choosing a folder or file already searches every version in it.
  $("older-label").hidden = scope !== ALL || !documents.some((d) => d.superseded);
}

function group(items, by) {
  const map = new Map();
  for (const item of items) map.set(by(item), [...(map.get(by(item)) || []), item]);
  return map;
}

const noteLine = (text) => el("small", {}, text.charAt(0).toUpperCase() + text.slice(1));

function drawEmpty(needsResync) {
  $("empty").hidden = $("thread").childElementCount > 0;
  $("empty-text").textContent = needsResync
    ? "The search settings have changed. Select Sync Drive to rebuild the index before asking."
    : ready
      ? "Answers come only from your synced documents, with the passages they were taken from. Each question is answered on its own, so include the details you need."
      : "Nothing is synced yet. Select Sync Drive to read the PDFs, Google Docs, Word and text files in your folder.";
  const names = documents
    .filter((d) => d.status === "indexed" && !d.superseded)
    .map((d) => d.file_name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "))
    .filter((name) => /policy|handbook|agreement|guide|manual|sop/i.test(name) && !/copy|final/i.test(name));
  $("suggestions").replaceChildren(...[...new Set(names)].slice(0, 4).map((name) => {
    const question = `What does the ${name} say?`;
    const button = el("button", { type: "button" }, question);
    button.onclick = () => ask(question);
    return el("li", {}, button);
  }));
}

function showLibrary(open) {
  $("library").classList.toggle("open", open);
  $("shade").hidden = !open;
  $("open-library").setAttribute("aria-expanded", String(open));
  if (open) $("close-library").focus();
}

// ---- sync ---------------------------------------------------------------

function syncStatus(text, isError = false) {
  $("sync-status").textContent = text;
  $("sync-status").classList.toggle("error", isError);
}

function describe(report) {
  const count = (list, word) => (list.length ? `${list.length} ${word}` : "");
  const changes = [
    count(report.added, "added"), count(report.updated, "updated"),
    count(report.renamed_or_moved, "renamed or moved"), count(report.deleted, "deleted"),
  ].filter(Boolean).join(", ") || "Nothing changed";
  const failed = report.failed.length ? ` ${report.failed.length} failed and will be retried next time.` : "";
  return `Synced. ${changes}.${failed}`;
}

async function sync() {
  $("sync").disabled = true;
  syncStatus("Syncing. New files can take a moment to read.");
  try {
    try {
      await api("/sync-drive?background=true", { method: "POST" });
    } catch (error) {
      if (error.status !== 409) throw error; // 409: one is already running, so follow that one
    }
    await followSync();
  } catch (error) {
    if (error.status === 401) {
      syncStatus("Syncing needs the admin key.");
      askForKey(sync);
    } else {
      syncStatus(error.message, true);
    }
  } finally {
    $("sync").disabled = false;
  }
}

async function followSync() {
  $("sync").disabled = true;
  try {
    let status;
    while ((status = await api("/sync-drive/status")).state === "running") {
      syncStatus("Syncing. New files can take a moment to read.");
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    if (status.state === "error") syncStatus(status.error, true);
    else if (status.report) syncStatus(describe(status.report));
    await loadLibrary();
  } finally {
    $("sync").disabled = false;
  }
}

// ---- admin key ----------------------------------------------------------

function askForKey(then = null) {
  afterKey = then;
  $("key").value = "";
  $("key-error").textContent = "";
  $("key-dialog").showModal();
}

function setKey(key) {
  adminKey = key;
  if (key) sessionStorage.setItem("admin-key", key);
  else sessionStorage.removeItem("admin-key");
  $("key-open").textContent = key ? "Forget admin key" : "Enter admin key";
}

// ---- questions ----------------------------------------------------------

async function ask(question) {
  question = question.trim();
  if (!question || asking) return;
  asking = new AbortController();
  $("send").disabled = true;
  $("empty").hidden = true;
  const asked = scope;
  const filters = { ...asked.filters, include_superseded: asked === ALL && $("older").checked };

  const reply = el("div", { className: "reply" });
  const waitText = el("span", {}, "Searching your documents");
  const stop = el("button", { type: "button", className: "quiet" }, "Stop");
  const controller = asking;
  stop.onclick = () => controller.abort();
  reply.append(el("p", { className: "waiting" }, waitText, stop));
  const slow = setTimeout(() => { waitText.textContent = "Still writing the answer. This can take up to a minute."; }, 6000);

  const turn = el("article", { className: "turn" }, el("h2", {}, question),
    asked === ALL ? null : el("p", { className: "asked-in" }, `Searched only ${asked.label}`), reply);
  $("thread").append(turn);
  turn.scrollIntoView({ block: "start" });

  try {
    const data = await api("/ask", { method: "POST", body: { query: question, filters }, signal: controller.signal });
    reply.replaceChildren(...renderText(data.answer), ...renderNotes(data, asked));
    if (data.citations.length) turn.append(renderEvidence(data));
  } catch (error) {
    if (error.name === "AbortError") {
      reply.replaceChildren(el("p", { className: "waiting" }, "Stopped."));
    } else {
      reply.replaceChildren(el("p", { className: "error" }, error.message));
      if (error.status === 401) { setKey(""); askForKey(); }
    }
    const again = el("button", { type: "button" }, "Ask again");
    again.onclick = () => { turn.remove(); scope = asked; drawLibrary(); ask(question); };
    reply.append(again);
  } finally {
    clearTimeout(slow);
    asking = null;
    $("send").disabled = false;
  }
}

function renderNotes(data, asked) {
  const notes = [...data.warnings];
  if (!data.found && asked !== ALL) notes.push(`Only ${asked.label} was searched. Try again with all documents.`);
  return notes.map((note) => el("p", { className: "note" }, note));
}

// The Markdown that LLMs usually write: paragraphs, lists, tables, bold and code.
function renderText(text) {
  const blocks = [];
  let list = null;
  let table = null;
  let paragraph = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const item = line.match(/^(?:[-*•]|(\d+)[.)])\s+(.*)$/);
    const isRow = line.startsWith("|") && line.endsWith("|") && line.length > 2;
    if (!item) list = null;
    if (!isRow) table = null;
    if (!line || item || isRow) paragraph = null;
    if (item) {
      const tag = item[1] ? "OL" : "UL";
      if (list?.tagName !== tag) {
        list = el(tag, item[1] ? { start: Number(item[1]) } : {});
        blocks.push(list);
      }
      list.append(el("li", {}, ...inline(item[2])));
    } else if (isRow) {
      if (/^[|\s:-]+$/.test(line)) continue;
      const cell = table ? "td" : "th";
      if (!table) {
        table = el("table");
        blocks.push(el("div", { className: "table" }, table));
      }
      table.append(el("tr", {}, ...line.slice(1, -1).split("|").map((c) => el(cell, {}, ...inline(c.trim())))));
    } else if (line) {
      const heading = line.match(/^#{1,6}\s+(.*)$/);
      const content = heading ? [el("strong", {}, heading[1])] : inline(line);
      if (paragraph && !heading) paragraph.append(el("br"), ...content);
      else blocks.push((paragraph = el("p", {}, ...content)));
      if (heading) paragraph = null;
    }
  }
  return blocks;
}

function inline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean).map((part) => {
    if (/^\*\*[^*]+\*\*$/.test(part)) return el("strong", {}, part.slice(2, -2));
    if (/^`[^`]+`$/.test(part)) return el("code", {}, part.slice(1, -1));
    return part;
  });
}

function renderEvidence(data) {
  const box = el("section", { className: "evidence" }, el("h3", {}, data.citations.length > 1 ? "Passages used" : "Passage used"));
  data.citations.forEach((cite, i) => {
    const place = [
      cite.page && `page ${cite.page}`, cite.version && `version ${cite.version}`, cite.superseded && "replaced by a newer version",
    ].filter(Boolean).join(", ");
    const passage = el("div", { className: "passage" });
    const lines = cite.snippet.split("\n");
    const marked = supporting(lines, data.answer);
    lines.forEach((line, n) => passage.append(el("p", {}, marked.has(n) ? el("mark", {}, line) : line)));
    box.append(el("details", { open: i === 0, title: cite.path }, el("summary", {}, cite.file_name, place ? el("span", {}, place) : null), passage));
  });
  return box;
}

// Mark the lines whose wording is mostly in the answer. A figure in the answer (6400, G7)
// identifies a line far better than ordinary words do, so it counts for more.
function supporting(lines, answer) {
  const words = (text) => new Set(text.toLowerCase().replace(/(\d),(?=\d)/g, "$1").match(/[\p{L}\p{N}]+/gu) || []);
  const inAnswer = words(answer);
  const scores = lines.map((line) => {
    const own = [...words(line)].filter((w) => w.length > 3 || /\d/.test(w));
    if (own.length < 2) return 0;
    const weigh = (list) => list.reduce((sum, w) => sum + (/\d/.test(w) ? 3 : 1), 0);
    return weigh(own.filter((w) => inAnswer.has(w))) / weigh(own);
  });
  const best = Math.max(...scores);
  return new Set(scores.flatMap((s, i) => (s >= 0.4 && s >= best * 0.7 ? [i] : [])));
}

// ---- wiring -------------------------------------------------------------

function fitQuery() {
  const box = $("query");
  box.style.height = "auto";
  box.style.height = `${box.scrollHeight}px`;
}

$("ask").onsubmit = (event) => {
  event.preventDefault();
  if (asking || !$("query").value.trim()) return;
  ask($("query").value);
  $("query").value = "";
  fitQuery();
};
$("query").oninput = fitQuery;
$("query").onkeydown = (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("ask").requestSubmit();
  }
};
$("sync").onclick = sync;
$("open-library").onclick = () => showLibrary(true);
$("close-library").onclick = $("shade").onclick = () => { showLibrary(false); $("open-library").focus(); };
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("library").classList.contains("open") && !$("key-dialog").open) $("close-library").click();
});
$("key-open").onclick = () => {
  if (!adminKey) return askForKey();
  setKey("");
  // Answers that used restricted files must not stay on screen.
  $("thread").replaceChildren();
  loadLibrary().catch((error) => syncStatus(error.message, true));
};
$("key-cancel").onclick = () => $("key-dialog").close();
$("key-form").onsubmit = async (event) => {
  event.preventDefault();
  const key = $("key").value.trim();
  try {
    if (/[^\x21-\x7e]/.test(key)) throw new ApiError(401, ""); // can't be sent in a header
    await api("/sync-drive/status", { key });
  } catch (error) {
    $("key-error").textContent = error.status === 401 ? "That key isn't right. Copy ADMIN_API_KEY from the server's .env file." : error.message;
    $("key").select();
    return;
  }
  setKey(key);
  $("key-dialog").close();
  const next = afterKey;
  afterKey = null;
  if (next) next();
  else loadLibrary().catch((error) => syncStatus(error.message, true));
};

async function start() {
  setKey(adminKey);
  try {
    await loadLibrary();
  } catch (error) {
    if (error.status !== 401) return syncStatus(error.message, true);
    setKey(""); // the key saved in this tab no longer works
    return start();
  }
  // Pick up a sync that is already running. Without the key this isn't allowed, which is fine.
  followSync().catch(() => {});
}
start();
