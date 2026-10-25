"use strict";
/* Needs board for a shared tablet. Uses the board-only code, which can view and add, and undo a fresh add. Nothing else. */

const $ = (s, el = document) => el.querySelector(s);
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(kid));
  return el;
}
function fill(el, ...kids) { el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false)); }
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};
function toast(msg, ms = 2600) { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, ms); }

async function api(path, opts = {}) {
  const headers = { Authorization: "Bearer " + store.get("boardToken", "") };
  if (opts.body) headers["Content-Type"] = "application/json";
  let res;
  try { res = await fetch("/v1" + path, { method: opts.method || "GET", headers, body: opts.body && JSON.stringify(opts.body) }); }
  catch { throw new Error("Can't reach the server"); }
  if (res.status === 401) { signIn("That code didn't work."); throw new Error("Not signed in"); }
  let data = null; try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) throw new Error((data && data.detail) || "Something went wrong");
  return data;
}

/* Same name as the main app (shared storage and cookie), so a device only asks once. */
function savedWho() {
  let n = store.get("who", "");
  if (!n) { const m = /(?:^|; )who=([^;]*)/.exec(document.cookie || ""); if (m) { n = decodeURIComponent(m[1]); store.set("who", n); } }
  return n || "";
}
function saveWho(n) {
  store.set("who", n);
  try { document.cookie = `who=${encodeURIComponent(n)}; max-age=31536000; path=/; SameSite=Lax`; } catch { /* the stored copy still works */ }
}
const state = { who: savedWho(), mine: [] };           // mine: items this tablet added recently (can be undone for 2 minutes)

function signIn(msg) {
  const input = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "Board code" });
  fill($("#view"), h("h1", {}, "What we need"), h("p", { class: "muted" }, msg || "Enter the board code once; this tablet remembers it."), input,
    h("p", {}, h("button", { class: "primary", style: "width:100%", onclick: () => { const v = input.value.trim(); if (v) { store.set("boardToken", v); render(); } } }, "Continue")));
}

async function add(input) {
  const text = input.value.trim();
  if (!text) { input.focus(); return; }
  if (!state.who) { toast("Tap your name first (or + Name)"); return; }
  try {
    const r = await api("/board", { method: "POST", body: { text, author: state.who } });
    state.mine.push({ id: r.id, text: r.text, at: Date.now() });
    toast(`Added: ${r.text}`);
    render(true);
  } catch (e) { toast(e.message); }
}

async function undo(m) {
  try { await api(`/board/${m.id}`, { method: "DELETE" }); toast(`Took off: ${m.text}`); } catch (e) { toast(e.message); }
  state.mine = state.mine.filter(x => x !== m);
  render();
}

async function render(focus) {
  let open;
  try { open = (await api("/board")).open; } catch (e) { if (e.message !== "Not signed in") fill($("#view"), h("p", {}, e.message)); return; }
  state.mine = state.mine.filter(m => Date.now() - m.at < 110000 && open.some(i => i.id === m.id));
  const names = [...new Set([...store.get("boardNames", []), ...(state.who ? [state.who] : [])])];
  const input = h("input", { type: "text", class: "kiosk-input", placeholder: "Type what we need…", "aria-label": "What we need", enterkeyhint: "done",
    onkeydown: ev => { if (ev.key === "Enter") add(input); } });
  const pick = n => { state.who = n; saveWho(n); render(); };
  fill($("#view"),
    h("h1", { class: "kiosk-title" }, "What do we need?"),
    h("div", { class: "row" }, h("div", { class: "grow" }, input), h("button", { class: "primary kiosk-add", onclick: () => add(input) }, "Add")),
    h("div", { class: "chips" }, h("span", { class: "muted", style: "align-self:center" }, state.who ? "Adding as:" : "Who's adding?"),
      names.map(n => h("button", { class: "chip", "aria-pressed": String(state.who === n), onclick: () => pick(n) }, n)),
      h("button", { class: "chip", onclick: () => { const n = (prompt("Name?") || "").trim().slice(0, 40);
        if (n && !names.includes(n)) store.set("boardNames", [...names, n]); if (n) { state.who = n; saveWho(n); render(); } } }, "+ Name")),
    state.mine.length ? h("div", { class: "chips" }, state.mine.map(m => h("button", { class: "chip", onclick: () => undo(m) }, `Oops, take off “${m.text}”`))) : null,
    h("div", { class: "card kiosk-list" }, open.length
      ? open.map(i => h("div", { class: "rowx" }, h("span", { class: "name" }, i.text, i.author ? h("span", { class: "sub" }, i.author) : null)))
      : h("p", { class: "muted", style: "margin:0" }, "Nothing on the list yet.")));
  if (focus) input.focus();
}

const m = /[#&]code=([^&]+)/.exec(location.hash);
if (m) { store.set("boardToken", decodeURIComponent(m[1])); history.replaceState(null, "", location.pathname); }
render();                                          // at home no code is needed; a 401 shows the sign-in box
setInterval(() => { if ($(".kiosk-input") && document.activeElement?.tagName !== "INPUT") render(); }, 30000);
