"use strict";
/* Ollie (family pantry, dinner, shopping): capture, review, pantry. Plain JS, no build step. User text is always set with textContent. */

const LOCATIONS = ["fridge", "freezer", "pantry", "counter"];
let maxPhotos = 12;                                          // per batch; the server sends the real number in /config
const MAX_EDGE = 1600;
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

/* Put nodes into a container. Unlike replaceChildren, this flattens arrays and skips null/false (those print as text). */
function fill(el, ...kids) { el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false)); }

/* ------------------------------------------------------------ storage */
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode: the app still works */ } },
};

/* ---------------------------------------------------------------- api */
class ApiError extends Error { constructor(status, msg) { super(msg); this.status = status; } }

async function api(path, opts = {}) {
  const headers = { Authorization: "Bearer " + store.get("token", "") };
  let body = opts.body;
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  let res;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), opts.timeout || 60000);          // a stuck request must fail so the upload retries
  try { res = await fetch("/v1" + path, { method: opts.method || "GET", headers, body, signal: ctl.signal }); }
  catch { throw new ApiError(0, "Can't reach the server"); }
  finally { clearTimeout(timer); }
  if (res.status === 401) { showTokenScreen("That access code didn't work."); throw new ApiError(401, "Not signed in"); }
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new ApiError(res.status, (data && data.detail) || "Something went wrong");
  return data;
}

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => { t.hidden = true; }, ms);
}

/* ---------------------------------------------------- upload queue (IndexedDB) */
const queue = {
  db: null,
  open() {
    if (this.db) return Promise.resolve(this.db);
    return new Promise((resolve, reject) => {
      const req = indexedDB.open("pantry", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("photos", { keyPath: "id", autoIncrement: true });
      req.onsuccess = () => { this.db = req.result; resolve(this.db); };
      req.onerror = () => reject(req.error);
    });
  },
  async tx(mode, fn) {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const t = db.transaction("photos", mode);
      const r = fn(t.objectStore("photos"));
      t.oncomplete = () => resolve(r && r.result);
      t.onerror = () => reject(t.error);
    });
  },
  add(entry) { return this.tx("readwrite", s => s.add(entry)); },
  remove(id) { return this.tx("readwrite", s => s.delete(id)); },
  all() { return this.tx("readonly", s => s.getAll()); },
};

let flushing = false;
let retryTimer = null;

async function flushQueue() {
  if (flushing) return;
  flushing = true;
  try {
    const open = store.get("openBatches", {});
    for (const entry of await queue.all()) {
      const key = entry.kind + ":" + entry.location;
      try {
        if (!open[key]) {
          const b = await api("/batches", { method: "POST", body: { location: entry.location, kind: entry.kind } });
          open[key] = b.id; store.set("openBatches", open);
        }
        const fd = new FormData();
        fd.append("photo", entry.blob, "photo.jpg");
        await api(`/batches/${open[key]}/photos`, { method: "POST", body: fd });
        await queue.remove(entry.id);
      } catch (e) {
        if (e.status === 0 || e.status >= 500) { scheduleRetry(); break; }            // network: try again later
        if (e.status === 404 || (e.status === 400 && /not open/.test(e.message))) { delete open[key]; store.set("openBatches", open); continue; }
        await queue.remove(entry.id);                                                // this photo can't be used; drop it
        toast("One photo was skipped: " + e.message);
      }
    }
  } finally { flushing = false; }
  if (state.tab === "capture") renderCapture();
}

function scheduleRetry() { clearTimeout(retryTimer); retryTimer = setTimeout(flushQueue, 6000); }
window.addEventListener("online", flushQueue);

function shrink(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, MAX_EDGE / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * scale); c.height = Math.round(img.naturalHeight * scale);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      c.toBlob(b => b ? resolve(b) : reject(new Error("could not shrink")), "image/jpeg", 0.85);
    };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(file); };   // let the server decide (it re-encodes anyway)
    img.src = url;
  });
}

/* --------------------------------------------------------------- state */
const state = { tab: "capture", planBusy: false, mode: store.get("mode", "shelf"), location: store.get("location", "fridge"),
                taken: store.get("taken", 0), pantryFilter: "all", pantryQuery: "", polling: null, selecting: false, selected: new Set() };

function setTab(tab) {
  state.tab = tab;
  document.body.dataset.view = tab;                        // each tab has its own colours and background (themes.css)
  const bg = getComputedStyle(document.body).getPropertyValue("--bg").trim();
  if (bg) $('meta[name="theme-color"]')?.setAttribute("content", bg);
  document.querySelectorAll("#tabs button").forEach(b => { if (b.dataset.tab === tab) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
  clearTimeout(state.polling);
  ({ dinner: renderDinner, board: renderBoard, chat: renderChat, list: renderList, capture: renderCapture, review: renderReview, pantry: renderPantry })[tab]();
}

/* --------------------------------------------------------------- dinner */
const dinner = { ideas: [], shown: [], note: null, loading: false, error: null };

async function askDinner(mood) {
  dinner.loading = true; dinner.error = null; renderDinner();
  try {
    const r = await api("/dinner", { method: "POST", body: { mood, exclude: mood === "different" ? dinner.shown : [] }, timeout: 80000 });
    dinner.ideas = r.suggestions; dinner.note = r.note;
    if (mood === "normal") dinner.shown = [];
    dinner.shown = [...new Set([...dinner.shown, ...r.suggestions.map(x => x.name)])].slice(-20);
  } catch (e) { dinner.error = e.message; }
  dinner.loading = false;
  if (state.tab === "dinner") renderDinner();
}

function ideaCard(x) {
  return h("div", { class: "card" },
    h("div", { class: "sugg-name" }, x.name),
    x.why ? h("p", { class: "muted", style: "margin:4px 0 8px" }, x.why + (x.minutes ? ` · about ${x.minutes} min` : "")) : null,
    x.have.length ? h("div", {}, h("span", { class: "tag" }, "We have: "), x.have.map(n => h("span", { class: "pill" }, n))) : null,
    x.missing.length ? h("div", {}, h("span", { class: "tag" }, "We'd need: "), x.missing.map(n => h("span", { class: "pill miss" }, n))) : null,
    x.missing.length ? h("button", { style: "width:100%;margin-top:8px", onclick: async ev => {
      try { await api("/list/many", { method: "POST", body: { names: x.missing, source: "dinner" } }); ev.target.disabled = true; ev.target.textContent = "✓ On the shopping list"; }
      catch (e) { toast(e.message); } } }, "Add what we'd need to the list") : null,
    h("button", { class: "primary", style: "width:100%;margin-top:12px", onclick: async () => {
      try {
        const r = await api("/dinner/cooked", { method: "POST", body: { name: x.name, have: x.have } });
        dinner.ideas = []; dinner.shown = []; renderDinner();
        if (x.takeout) toast("Got it. Enjoy your takeout!"); else useUpSheet(r.candidates);
      } catch (e) { toast(e.message); } } }, x.takeout ? "We're ordering this" : "We're making this"));
}

async function useUpSheet(candidates) {
  const sheet = $("#sheet");
  let all = [];
  try { all = (await api("/items")).items; } catch { /* the sheet still works with just the likely ones */ }
  const likely = new Set(candidates.map(c => c.id));
  const boxes = new Map();
  const row = (i, on) => { const cb = h("input", { type: "checkbox", checked: on, "aria-label": "Used up: " + i.name }); boxes.set(i.id, cb);
    return h("label", { class: "rowx" }, cb, nameCell(i), h("span", { class: "qty" }, qtyShort(i))); };
  const others = all.filter(i => !likely.has(i.id));
  fill(sheet, h("h2", { style: "margin-top:0" }, "Use up anything?"),
    h("p", { class: "muted" }, candidates.length ? "Tick what's all gone and we'll take it off the list. Leave the rest. Things with a weight (like sauce) are left unticked: edit their amount if you used some." : "Tick anything that's all gone. Leave the rest."),
    candidates.map(i => row(i, !i.measured)),
    others.length ? h("details", {}, h("summary", { style: "margin-top:8px;cursor:pointer" }, candidates.length ? "Something else?" : "Pick from the pantry"),
      others.map(i => row(i, false))) : null,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        const ids = [...boxes].filter(([, cb]) => cb.checked).map(([id]) => id);
        if (ids.length) { try { const r = await api("/items/bulk", { method: "POST", body: { ids, action: "used" } }); toast(`Updated the pantry: ${r.changed} used up`); } catch (e) { toast(e.message); return; } }
        else toast("Great, enjoy!");
        sheet.close(); if (state.tab === "pantry") renderPantry(); } }, "Update pantry"),
      h("button", { onclick: () => { toast("Great, enjoy!"); sheet.close(); } }, "Skip")));
  sheet.showModal();
}

/* The family's local dates for the next n days, as YYYY-MM-DD. */
function nextDays(n) {
  const out = [], d = new Date();
  for (let i = 0; i < n; i++) {
    const x = new Date(d.getFullYear(), d.getMonth(), d.getDate() + i);
    out.push(`${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`);
  }
  return out;
}
function dayName(day, i) {
  const d = new Date(day + "T12:00:00");
  return i === 0 ? "Today" : i === 1 ? "Tomorrow" : d.toLocaleDateString([], { weekday: "short" }) + " " + d.getDate();
}
const MEAL_KINDS = { home: "Dinners at home", breakfast_dinner: "Breakfast for dinner", dessert: "Desserts", takeout: "Takeout" };

function amountText(n, unit) { return `${Math.round(n * 100) / 100}${unit ? " " + unit : ""}`; }

function swapLines(d) {
  const skip = d.swaps.filter(s => !s.swap_text).map(s => s.person);
  return [d.swaps.filter(s => s.swap_text).map(s => h("span", { class: "sub" }, `${s.person}: ${s.swap_text}`)),
    skip.length ? h("span", { class: "sub warn" }, `${skip.join(" & ")}: nothing planned for them yet`) : null];
}

async function renderDinner() {
  const view = $("#view");
  const days = nextDays(7);
  let W = null;
  try { W = await api("/plan?days=" + days.join(",")); } catch (e) { toast(e.message); }
  const moods = [["quicker", "Something quicker"], ["different", "Something different"], ["low_energy", "We're out of energy"]];
  const today = W && W.days[0];
  fill(view, h("h1", {}, "Dinner"),
    W && W.to_rate && store.get("rateskip", "") !== W.to_rate.day + ":" + W.to_rate.meal_id ? ratePrompt(W.to_rate) : null,
    today && today.plan ? tonightCard(today) : null,
    W ? weekCard(W, days) : null,
    h("h2", {}, today && today.plan ? "Want something else tonight?" : "Need an idea for tonight?"),
    dinner.ideas.length ? null : h("button", { class: "btn" + (today && today.plan ? "" : " primary"), style: "width:100%", disabled: dinner.loading, onclick: () => askDinner("normal") },
      dinner.loading ? [h("span", { class: "spinner" }), "Thinking…"] : "Give me ideas"),
    dinner.error ? h("p", { class: "muted" }, "Couldn't get ideas: " + dinner.error) : null,
    dinner.loading && dinner.ideas.length ? h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Thinking…"]) : null,
    dinner.note ? h("p", { class: "muted" }, dinner.note) : null,
    dinner.ideas.map(ideaCard),
    dinner.ideas.length ? h("div", { class: "chips" }, moods.map(([m, label]) => h("button", { class: "chip", disabled: dinner.loading, onclick: () => askDinner(m) }, label))) : null,
    await familySection());
}

/* "How was it?" after dinner: one tap, 1 to 5, feeds each meal's family score. */
function ratePrompt(r) {
  const rate = async n => {
    try { await api(`/meals/${r.meal_id}/rate`, { method: "POST", body: { day: r.day, rating: n } }); toast("Thanks!"); renderDinner(); }
    catch (e) { toast(e.message); }
  };
  return h("div", { class: "card" },
    h("div", { class: "tag" }, `How was ${r.title}?`),
    h("div", { class: "stars", role: "group", "aria-label": "Rate 1 to 5" },
      [1, 2, 3, 4, 5].map(n => h("button", { class: "star", "aria-label": `${n} star${n > 1 ? "s" : ""}`, onclick: () => rate(n) }, "★"))),
    h("div", { class: "row", style: "justify-content:space-between" },
      h("span", { class: "sub" }, "1 = nobody liked it, 5 = everyone loved it"),
      h("button", { class: "linkish", onclick: () => { store.set("rateskip", r.day + ":" + r.meal_id); renderDinner(); } }, "Skip")));
}

function tonightCard(d) {
  const p = d.plan, takeout = p.kind === "takeout";
  const done = d.made
    ? h("div", { class: "row", style: "justify-content:space-between;margin-top:12px" },
        h("span", { class: "loc-title" }, takeout ? "✓ Ordered" : "✓ Made tonight"),
        h("button", { class: "linkish", onclick: async () => {
          if (!confirm(takeout ? `Mark ${p.title} as not ordered after all?` : `Mark ${p.title} as not made after all? What came out of the pantry goes back in.`)) return;
          try { await api(`/plan/${d.day}/undo-made`, { method: "POST" }); toast("Put back"); renderDinner(); } catch (e) { toast(e.message); } } }, "Undo"))
    : h("button", { class: "primary", style: "width:100%;margin-top:12px", onclick: async () => {
        try {
          const r = await api("/dinner/cooked", { method: "POST", body: { name: p.title, have: d.have } });
          if (takeout) toast("Got it. Enjoy!");
          else { if (r.used && r.used.length) toast("Taken out of the pantry: " + r.used.map(u => u.item).join(", "), 5000); useUpSheet(r.candidates); }
          renderDinner();
        } catch (e) { toast(e.message); } } }, takeout ? "We're ordering this" : "We're making this");
  return h("div", { class: "card tonight" },
    h("div", { class: "tag" }, (d.made ? "Tonight's dinner" : "Tonight") + (takeout && p.why ? " · " + p.why : "")),
    h("div", { class: "sugg-name" }, p.title),
    swapLines(d),
    p.note ? h("span", { class: "sub" }, p.note) : null,
    done);
}

function weekCard(W, days) {
  const planned = W.days.filter(d => d.plan).length;
  const go = async (todo, msg) => {
    state.planBusy = true; renderDinner();
    try { const r = await api("/plan/generate", { method: "POST", body: { days, todo }, timeout: 120000 }); if (r.note) toast(r.note, 5000); else if (msg) toast(msg); }
    catch (e) { toast(e.message); }
    state.planBusy = false; if (state.tab === "dinner") renderDinner();
  };
  const row = (d, i) => {
    const p = d.plan;
    return h("div", { class: "rowx dayrow", onclick: () => daySheet(d, W, days, i, go) },
      h("div", { class: "daylabel" }, dayName(d.day, i)),
      h("span", { class: "name" }, p ? p.title : h("span", { class: "muted" }, "Not planned"),
        p ? swapLines(d) : null,
        p && d.made ? h("span", { class: "sub" }, p.kind === "takeout" ? "Ordered" : "Made") : null,
        p && !d.made && p.kind !== "takeout" && (d.have.length || d.missing.length) ? h("span", { class: "sub" },
          d.missing.length ? `${d.missing.length} thing${d.missing.length > 1 ? "s" : ""} on the list` : "All in the pantry") : null,
        p && p.kind === "takeout" && p.why ? h("span", { class: "sub" }, p.why) : null,
        p && p.note ? h("span", { class: "sub" }, p.note) : null),
      h("span", { class: "chev", "aria-hidden": "true" }, "›"));
  };
  return h("div", { class: "card" },
    h("div", { class: "row" }, h("div", { class: "grow loc-title" }, "This week"),
      planned ? h("button", { class: "linkish", disabled: state.planBusy, onclick: () => { if (confirm("Replan all 7 days? Your changes to this week will be replaced.")) go(null, "New plan ready"); } }, "Replan week") : null),
    state.planBusy ? h("p", { class: "muted" }, h("span", { class: "spinner" }), "Planning… this takes a few seconds.") : null,
    planned || state.planBusy ? null : h("button", { class: "primary big", style: "min-height:72px;padding:16px;margin:10px 0", onclick: () => go(null, "Here's the week. Tap a day to change it.") }, "Plan the week"),
    W.days.map(row),
    W.warnings.map(w => h("p", { class: "sub warn", style: "margin:8px 0 0" }, w)),
    planned ? h("p", { class: "muted", style: "font-size:.85rem;margin:10px 0 0" }, "Missing main ingredients go on the shopping list automatically. Tap a day to change or clear it.") : null);
}

/* A day that's already been made: what happened, how it went, how hard it was. No planning buttons. */
function madeSheet(d, W, days, i, go) {
  const sheet = $("#sheet"), p = d.plan, takeout = p.kind === "takeout";
  const close = () => { sheet.close(); renderDinner(); };
  let stars = d.rating || 0, effort = d.effort || "";
  const note = h("input", { type: "text", value: p.note ?? "", placeholder: "e.g. Brody wouldn't eat it", "aria-label": "Note" });
  const starRow = h("div", { class: "stars", role: "group", "aria-label": "Rate 1 to 5" });
  const drawStars = () => fill(starRow, [1, 2, 3, 4, 5].map(n => h("button", { class: "star" + (n <= stars ? " on" : ""), "aria-label": `${n} star${n > 1 ? "s" : ""}`, "aria-pressed": String(n <= stars),
    onclick: () => { stars = stars === n ? 0 : n; drawStars(); } }, "★")));
  drawStars();
  const effortRow = h("div", { class: "chips", role: "group", "aria-label": "How hard was it to make" });
  const drawEffort = () => fill(effortRow, [["easy", "Easy"], ["medium", "Medium"], ["hard", "Hard"]].map(([v, t]) =>
    h("button", { class: "chip" + (effort === v ? " on" : ""), "aria-pressed": String(effort === v), onclick: () => { effort = effort === v ? "" : v; drawEffort(); } }, t)));
  drawEffort();
  fill(sheet, h("h2", { style: "margin-top:0" }, dayName(d.day, i) + (takeout ? " · Ordered" : " · Made")),
    h("div", { class: "sugg-name" }, p.title),
    takeout ? null : h("div", { style: "margin-top:12px" }, h("div", { class: "loc-title" }, "Taken out of the pantry"),
      d.used.length ? d.used.map(u => h("div", { class: "sub wrap" }, `${u.name}: ${amountText(u.qty_before, u.unit)} → ${u.qty_after ? amountText(u.qty_after, u.unit) : "all gone"}${u.qty_after && u.was_location && u.was_location !== u.location ? ` (now in the ${u.location})` : ""}`))
        : h("div", { class: "sub wrap" }, "Nothing had a measured amount, so the pantry wasn't changed.")),
    p.meal_id ? [h("label", {}, "How was it?"), starRow] : null,
    p.meal_id && !takeout ? [h("label", {}, "How hard was it to make?"), effortRow] : null,
    h("label", {}, "Note (optional)"), note,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try {
          if (p.meal_id && stars !== (d.rating || 0)) await api(`/meals/${p.meal_id}/rate`, { method: "POST", body: { day: d.day, rating: stars } });
          if (p.meal_id && !takeout && effort !== (d.effort || "")) await api(`/meals/${p.meal_id}`, { method: "PATCH", body: { effort } });
          if (note.value !== (p.note ?? "")) await api(`/plan/${d.day}/note`, { method: "PATCH", body: { note: note.value || null } });
          close();
        } catch (e) { toast(e.message); } } }, "Done"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "grow", onclick: async () => {
        if (!confirm(takeout ? `Mark ${p.title} as not ordered after all?` : `Mark ${p.title} as not made after all? What came out of the pantry goes back in.`)) return;
        try { await api(`/plan/${d.day}/undo-made`, { method: "POST" }); toast(takeout ? "Put back" : "Put back in the pantry"); close(); } catch (e) { toast(e.message); } } }, "Not made after all"),
      h("button", { class: "grow", onclick: async () => {
        if (!confirm(`Take ${p.title} off tonight? ${takeout ? "" : "What came out of the pantry goes back in."}`.trim())) return;
        try { const r = await api(`/plan/${d.day}/undo-made`, { method: "POST" }); daySheet(r.day, W, days, i, go); } catch (e) { toast(e.message); } } }, "We had something else")));
  sheet.showModal();
}

async function daySheet(d, W, days, i, go) {
  if (d.made && d.plan) return madeSheet(d, W, days, i, go);
  const sheet = $("#sheet");
  let meals = [];
  try { meals = (await api("/meals")).meals; } catch { /* the typed option still works */ }
  const p = d.plan;
  const sel = h("select", { "aria-label": "Meal" },
    h("option", { value: "" }, "Pick a meal…"),
    Object.entries(MEAL_KINDS).filter(([k]) => k !== "dessert").map(([k, label]) => h("optgroup", { label },
      meals.filter(m => m.kind === k).map(m => h("option", { value: m.id, selected: p && p.meal_id === m.id }, m.name)))),
    h("option", { value: "custom", selected: p && !p.meal_id }, "Something else (type it)"));
  const custom = h("input", { type: "text", placeholder: "e.g. Leftovers, Grandma's", value: p && !p.meal_id ? p.title : "" });
  const keep = h("input", { type: "checkbox", id: "keepmeal" });
  const keepIng = h("textarea", { rows: 4, placeholder: "One per line, e.g.\nspaghetti noodles\nground beef\npasta sauce", hidden: true, "aria-label": "Main ingredients" });
  keep.onchange = () => { keepIng.hidden = !keep.checked; if (keep.checked) keepIng.focus(); };
  const customWrap = h("div", { hidden: !(p && !p.meal_id) }, h("label", {}, "What's for dinner"), custom,
    h("label", { class: "rowx", for: "keepmeal", style: "margin-top:8px" }, keep, h("span", { class: "name" }, "Add to our meals", h("span", { class: "sub" }, "so you can pick it again, with its ingredients"))),
    keepIng);
  sel.onchange = () => { customWrap.hidden = sel.value !== "custom"; if (!customWrap.hidden) custom.focus(); };
  const note = h("input", { type: "text", value: p?.note ?? "", placeholder: "e.g. Elizabeth working late" });
  const close = () => { sheet.close(); renderDinner(); };
  fill(sheet, h("h2", { style: "margin-top:0" }, dayName(d.day, i)),
    h("label", {}, "Meal"), sel, customWrap, h("label", {}, "Note (optional)"), note,
    p && d.ingredients.length ? h("div", { style: "margin-top:12px" },
      d.have.length ? h("div", { class: "sub wrap" }, "We have: " + d.have.join(", ")) : null,
      d.missing.length ? h("div", { class: "sub wrap" }, "On the list: " + d.missing.join(", ")) : null) : null,
    p ? h("div", { style: "margin-top:6px" }, swapLines(d)) : null,
    p?.why ? h("div", { class: "sub wrap" }, "Why: " + p.why) : null,
    p && p.kind === "meal" && i === 0 ? (
      h("div", { style: "margin-top:12px" },
          h("button", { style: "width:100%", onclick: async () => {
            try { const r = await api(`/plan/${d.day}/made`, { method: "POST" }); toast(r.used.length ? "Taken out of the pantry" : "Marked as made"); close(); } catch (e) { toast(e.message); } } }, "We made it: use up the ingredients"),
          h("div", { class: "sub wrap", style: "margin-top:4px" }, "Done by itself at 8 PM if you don't tap this."))) : null,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        let body = sel.value === "custom" ? { title: custom.value, kind: "custom" } : sel.value ? { meal_id: Number(sel.value) } : null;
        if (!body || (body.title !== undefined && !body.title.trim())) { toast("Pick a meal or type one"); return; }
        try {
          if (sel.value === "custom" && keep.checked) {             // save it as one of our meals first, then plan that meal
            const m = await api("/meals", { method: "POST", body: { name: custom.value, kind: "home", ingredients: keepIng.value.split(/\n|,/).map(x => x.trim()).filter(Boolean) } });
            body = { meal_id: m.id };
          }
          body.note = note.value || null;
          const same = p && (body.meal_id ? body.meal_id === p.meal_id : body.title.trim().toLowerCase() === p.title.toLowerCase());
          if (p && !same && !confirm(`Replace ${p.title} with ${body.meal_id ? sel.options[sel.selectedIndex].text : body.title.trim()} for ${dayName(d.day, i)}?`)) return;
          await api(`/plan/${d.day}`, { method: "PUT", body }); close();
        } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "grow", onclick: () => easierSheet(d, i, W, days, go) }, "Make it easier"),
      h("button", { class: "grow", onclick: () => {
        if (p && !confirm(`Replace ${p.title} with a new idea for ${dayName(d.day, i)}?`)) return;
        sheet.close(); go([d.day], "New idea for " + dayName(d.day, i)); } }, "Let AI pick"),
      p ? h("button", { class: "danger grow", onclick: async () => {
        if (!confirm(`Take ${p.title} off ${dayName(d.day, i)}?`)) return;
        try { await api(`/plan/${d.day}`, { method: "DELETE" }); toast("Cleared"); close(); } catch (e) { toast(e.message); } } }, "No plan this day") : null));
  sheet.showModal();
}

/* "I don't feel like making that": easier meals we have everything for, best liked first, else somewhere to order from. */
async function easierSheet(d, i, W, days, go) {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Something easier"), h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Looking at what we have…"]));
  let r;
  try { r = await api(`/plan/${d.day}/easier`, { method: "POST" }); } catch (e) { toast(e.message); sheet.close(); return; }
  fill(sheet, h("h2", { style: "margin-top:0" }, "Something easier for " + dayName(d.day, i)),
    h("p", { class: "muted" }, r.note || "Easier to make, liked by the family, and we have what it needs."),
    r.options.map(o => h("div", { class: "card" },
      h("div", { class: "sugg-name" }, o.name),
      h("p", { class: "muted", style: "margin:4px 0 8px" }, o.why),
      h("button", { class: "primary", style: "width:100%", onclick: async () => {
        if (d.plan && !confirm(`Replace ${d.plan.title} with ${o.name} for ${dayName(d.day, i)}?`)) return;
        try { await api(`/plan/${d.day}`, { method: "PUT", body: { meal_id: o.meal_id } }); sheet.close(); renderDinner(); } catch (e) { toast(e.message); } } },
        o.takeout ? "Order out: " + o.name : "Make this"))),
    h("div", { class: "row", style: "margin-top:12px" },
      h("button", { class: "grow", onclick: () => daySheet(d, W, days, i, go) }, "Back"),
      h("button", { onclick: () => sheet.close() }, "Cancel")));
}

function mealSheet(m) {
  const sheet = $("#sheet");
  const name = h("input", { type: "text", value: m.name });
  const kind = h("select", {}, Object.entries(MEAL_KINDS).map(([k, v]) => h("option", { value: k, selected: m.kind === k }, v)));
  const ing = h("textarea", { rows: 6, placeholder: "One per line, e.g.\nground beef\ntaco shells" });
  ing.value = m.ingredients.join("\n");
  const effort = h("select", { "aria-label": "How hard is it to make" }, [["", "Not set"], ["easy", "Easy"], ["medium", "Medium"], ["hard", "Hard"]].map(([v, t]) => h("option", { value: v, selected: (m.effort || "") === v }, t)));
  const likes = h("select", { "aria-label": "How much the family likes it" }, [["", "Leave as is"], ["1", "★ 1"], ["2", "★★ 2"], ["3", "★★★ 3"], ["4", "★★★★ 4"], ["5", "★★★★★ 5"], ["0", "Clear my rating"]].map(([v, t]) => h("option", { value: v }, t)));
  fill(sheet, h("h2", { style: "margin-top:0" }, "Edit meal"),
    h("label", {}, "Name"), name, h("label", {}, "Kind"), kind,
    m.kind === "takeout" ? null : [h("label", {}, "How hard is it to make?"), effort],
    h("label", {}, m.likes != null ? `Family rating: ${m.likes} stars from ${m.rated} rating${m.rated === 1 ? "" : "s"}. Add your own:` : "Family rating (not rated yet)"), likes,
    m.kind === "takeout" ? null : [h("label", {}, "Main ingredients (no spices)"), ing],
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        const body = { name: name.value, kind: kind.value };
        if (m.kind !== "takeout") body.effort = effort.value;
        if (likes.value !== "") body.likes = Number(likes.value);
        if (m.kind !== "takeout") body.ingredients = ing.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
        try { await api(`/meals/${m.id}`, { method: "PATCH", body }); sheet.close(); renderDinner(); } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    h("button", { class: "danger", style: "width:100%;margin-top:10px", onclick: async () => {
      if (!confirm(`Remove ${m.name} from our meals?`)) return;
      try { await api(`/meals/${m.id}`, { method: "DELETE" }); sheet.close(); renderDinner(); } catch (e) { toast(e.message); } } }, "Remove this meal"));
  sheet.showModal();
}

async function familySection() {
  let meals = [], fam = { people: [], rules: [] };
  try { [meals, fam] = [(await api("/meals")).meals, await api("/family")]; } catch { return null; }
  const mealName = h("input", { type: "text", placeholder: "New meal name", "aria-label": "Meal name" });
  const mealIng = h("textarea", { rows: 3, placeholder: "Main ingredients, one per line (optional)", "aria-label": "Main ingredients" });
  const mealKind = h("select", { "aria-label": "Kind of meal" }, Object.entries(MEAL_KINDS).map(([k, v]) => h("option", { value: k }, v)));
  const del = (url) => async () => { try { await api(url, { method: "DELETE" }); renderDinner(); } catch (e) { toast(e.message); } };
  const noIng = meals.filter(m => m.kind !== "takeout" && !m.ingredients.length);
  const noEffort = meals.filter(m => (m.kind === "home" || m.kind === "breakfast_dinner") && !m.effort);
  // rule form
  const rp = h("select", { "aria-label": "Who" }, fam.people.map(p => h("option", { value: p.name }, p.name)));
  const rk = h("input", { type: "text", placeholder: "e.g. burger, chili", "aria-label": "Meals with this word" });
  const rh = h("input", { type: "checkbox", "aria-label": "Only homemade" });
  const rs = h("input", { type: "text", placeholder: "e.g. hot dog on a bun", "aria-label": "Has instead" });
  const ri = h("input", { type: "text", placeholder: "e.g. hot dogs, hot dog buns", "aria-label": "Things to buy for it" });
  const newPerson = h("input", { type: "text", placeholder: "Add someone", "aria-label": "Name" });
  return [
    h("details", { class: "card" }, h("summary", {}, `Family and who eats what (${fam.rules.length})`),
      h("div", { class: "chips" }, fam.people.map(p => h("span", { class: "chip static" }, p.name,
        h("button", { class: "x", "aria-label": "Remove " + p.name, onclick: () => { if (confirm(`Remove ${p.name} and their rules?`)) del(`/people/${p.id}`)(); } }, "✕")))),
      h("div", { class: "row" }, h("div", { class: "grow" }, newPerson), h("button", { onclick: async () => {
        if (!newPerson.value.trim()) return;
        try { await api("/people", { method: "POST", body: { name: newPerson.value } }); renderDinner(); } catch (e) { toast(e.message); } } }, "Add")),
      h("h2", {}, "Rules"),
      fam.rules.length ? fam.rules.map(r => h("div", { class: "rowx" },
        h("span", { class: "name" }, `${r.person}: no ${r.home_only ? "homemade " : ""}${r.keyword}`,
          h("span", { class: "sub" }, r.swap_text ? "Has " + r.swap_text + (r.swap_items.length ? ` (buy: ${r.swap_items.join(", ")})` : "") : "Nothing decided yet")),
        h("button", { class: "danger", "aria-label": "Remove rule", onclick: del(`/rules/${r.id}`) }, "✕")))
        : h("p", { class: "muted" }, "None yet. You can also tell the Chat, like \"Brody won't eat chili, give him mac and cheese\"."),
      h("h2", {}, "Add a rule"),
      h("label", {}, "Who"), rp, h("label", {}, "Meals with the word"), rk,
      h("label", { class: "rowx", style: "border:0" }, rh, h("span", { class: "name" }, "Only homemade (takeout is fine)")),
      h("label", {}, "Has instead (optional)"), rs, h("label", {}, "Things to buy for it (optional, commas)"), ri,
      h("button", { class: "primary", style: "width:100%;margin-top:10px", onclick: async () => {
        if (!rk.value.trim()) { toast("Say which meals, like burger or chili"); return; }
        try { await api("/rules", { method: "POST", body: { person: rp.value, keyword: rk.value, home_only: rh.checked, swap_text: rs.value || null,
          swap_items: ri.value.split(",").map(x => x.trim()).filter(Boolean) } }); renderDinner(); } catch (e) { toast(e.message); } } }, "Save rule")),
    h("details", { class: "card" }, h("summary", {}, `Our meals (${meals.length})`),
      noIng.length ? h("div", { class: "note", style: "margin:8px 0" }, `${noIng.length} meal${noIng.length > 1 ? "s have" : " has"} no ingredient list yet. `,
        h("button", { class: "linkish", onclick: async () => {
          try { await api("/meals/draft-ingredients", { method: "POST" }); toast("Working on it. Check back in a minute.", 4000); } catch (e) { toast(e.message); } } }, "Let AI fill them in")) : null,
      noEffort.length ? h("div", { class: "note", style: "margin:8px 0" }, `${noEffort.length} meal${noEffort.length > 1 ? "s have" : " has"} no effort rating yet. `,
        h("button", { class: "linkish", onclick: async () => {
          try { await api("/meals/draft-effort", { method: "POST" }); toast("Working on it. Check back in a minute.", 4000); } catch (e) { toast(e.message); } } }, "Let AI guess")) : null,
      Object.keys(MEAL_KINDS).map(k => [h("h2", {}, MEAL_KINDS[k]), meals.filter(m => m.kind === k).map(m =>
        h("div", { class: "rowx", style: "cursor:pointer", onclick: () => mealSheet(m) },
          h("span", { class: "name" }, m.name, h("span", { class: "sub" }, [m.effort ? m.effort[0].toUpperCase() + m.effort.slice(1) : null, m.likes != null ? "★ " + m.likes : null,
            k === "takeout" ? null : (m.ingredients.length ? m.ingredients.join(", ") : "No ingredients yet")].filter(Boolean).join(" · "))),
          h("span", { class: "chev", "aria-hidden": "true" }, "›")))]),
      h("h2", {}, "Add a new meal"),
      h("div", { class: "row" }, mealName, mealKind), mealIng,
      h("button", { class: "primary", style: "width:100%;margin-top:8px", onclick: async () => {
        if (!mealName.value.trim()) return;
        const ingredients = mealKind.value === "takeout" ? [] : mealIng.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
        try { await api("/meals", { method: "POST", body: { name: mealName.value, kind: mealKind.value, ingredients } }); toast("Added"); renderDinner(); } catch (e) { toast(e.message); } } }, "Add meal")),
  ];
}

/* ---------------------------------------------------------- who is this */
/* Shown next to what someone adds to the board or says in chat. Asked once per phone. */
/* The name is kept in two places (app storage and a cookie) because iOS can clear one without the other. */
function savedWho() {
  let n = store.get("who", "");
  if (!n) { const m = /(?:^|; )who=([^;]*)/.exec(document.cookie || ""); if (m) { n = decodeURIComponent(m[1]); store.set("who", n); } }
  return n || "";
}
function saveWho(n) {
  store.set("who", n);
  try { document.cookie = `who=${encodeURIComponent(n)}; max-age=31536000; path=/; SameSite=Lax`; } catch { /* the stored copy still works */ }
}

/* Tap-your-name sheet. Resolves with the chosen name, or null if dismissed (the post still goes through, unsigned). */
async function pickWho() {
  let people = [];
  try { people = (await api("/family")).people.map(p => p.name); } catch { /* typing a name still works */ }
  const sheet = $("#sheet"), other = h("input", { type: "text", placeholder: "Someone else", "aria-label": "Your name" });
  return new Promise(resolve => {
    const choose = n => { n = (n || "").trim().slice(0, 40); if (!n) return; saveWho(n); resolve(n); sheet.close(); };
    other.onkeydown = ev => { if (ev.key === "Enter") choose(other.value); };
    sheet.addEventListener("close", () => resolve(null), { once: true });
    fill(sheet, h("h2", { style: "margin-top:0" }, "Who's this?"),
      h("p", { class: "muted" }, "Your name shows next to what you add. This phone will remember it."),
      h("div", { class: "chips" }, people.map(n => h("button", { class: "chip", "aria-pressed": String(n === savedWho()), onclick: () => choose(n) }, n))),
      h("div", { class: "row", style: "margin-top:8px" }, h("div", { class: "grow" }, other), h("button", { onclick: () => choose(other.value) }, "OK")));
    sheet.showModal();
  });
}

/* The name to put on a post: the saved one, asking once if this phone has none. */
async function ensureWho() { return savedWho() || pickWho(); }

/* "Posting as Sean" under the title of the Board and Chat tabs; tap to switch. */
function whoChip(rerender) {
  const n = savedWho();
  return h("button", { class: "linkish", style: "display:block;margin:2px 0 8px", onclick: async () => { if (await pickWho()) rerender(); } },
    n ? `Posting as ${n} (change)` : "Who's this? Tap to choose your name");
}

function when(ts) {
  const d = new Date(ts), days = Math.floor((Date.now() - d) / 86400000);
  if (days < 1 && d.getDate() === new Date().getDate()) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return days < 6 ? d.toLocaleDateString([], { weekday: "short" }) : d.toLocaleDateString([], { month: "short", day: "numeric" });
}

/* ---------------------------------------------------------------- board */
async function renderBoard() {
  const view = $("#view");
  let b;
  try { b = await api("/board"); } catch (e) { fill(view, h("p", {}, e.message)); return; }
  setBoardBadge(b.open.length);
  const input = h("input", { type: "text", placeholder: "What do we need?", "aria-label": "What do we need", enterkeyhint: "done",
    onkeydown: ev => { if (ev.key === "Enter") add(); } });
  const add = async () => {
    const text = input.value.trim(); if (!text) return;
    try { await api("/board", { method: "POST", body: { text, author: await ensureWho() } }); renderBoard(); setTimeout(() => $("#view input[type=text]")?.focus(), 50); }
    catch (e) { toast(e.message); }
  };
  const tick = (i, done) => async () => {
    try { await api(`/board/${i.id}`, { method: "PATCH", body: { done } }); renderBoard(); if (done) toast(`Got it: ${i.text}`); }
    catch (e) { toast(e.message); }
  };
  const line = (i, done) => h("label", { class: "rowx" + (done ? " done" : "") },
    h("input", { type: "checkbox", checked: done, "aria-label": (done ? "Still need " : "Got ") + i.text, onchange: tick(i, !done) }),
    h("span", { class: "name" }, i.text, h("span", { class: "sub" }, [i.author, when(done ? i.done_at : i.created_at)].filter(Boolean).join(" · "))),
    done ? null : h("button", { class: "danger", "aria-label": "Remove " + i.text, onclick: async ev => { ev.preventDefault();
      try { await api(`/board/${i.id}`, { method: "DELETE" }); renderBoard(); } catch (e) { toast(e.message); } } }, "✕"));
  fill(view, h("h1", {}, "What we need"),
    h("p", { class: "muted", style: "margin-bottom:0" }, "Anyone can add to this list. Tick things off when you get them."),
    whoChip(renderBoard),
    h("div", { class: "row" }, h("div", { class: "grow" }, input), h("button", { class: "primary", onclick: add }, "Add")),
    h("div", { class: "card" }, b.open.length ? b.open.map(i => line(i, false)) : h("p", { class: "muted", style: "margin:0" }, "Nothing needed right now.")),
    b.done.length ? h("details", { class: "card" }, h("summary", {}, `Got it (${b.done.length})`), b.done.map(i => line(i, true)),
      h("button", { style: "width:100%;margin-top:10px", onclick: async () => {
        if (!confirm("Clear the ticked-off list?")) return;
        try { await api("/board/done", { method: "DELETE" }); renderBoard(); } catch (e) { toast(e.message); } } }, "Clear this list")) : null);
  state.polling = setTimeout(() => { if (state.tab === "board" && document.activeElement !== $("#view input[type=text]")) renderBoard(); }, 20000);
}

function setBoardBadge(n) { const el = $("#board-badge"); if (!el) return; el.textContent = n; el.hidden = n === 0; }
async function refreshBoardBadge() { try { setBoardBadge((await api("/board")).open.length); } catch { /* offline */ } }

/* ----------------------------------------------------------------- chat */
const assistant = { name: "Ollie" };                  // the AI's name (server setting MEALS_ASSISTANT_NAME)
const chat = { messages: null, waiting: false, error: null, done: new Map(), selected: null };   // selected: message showing Delete   // done: message id -> action indexes already run

async function runAction(m, n) {
  const a = m.actions[n];
  if (a.confirm && !confirm(a.confirm)) return;
  const post = (path, body) => api(path, { method: "POST", body });
  const run = {
    board_add: async () => post("/board", { text: a.text, author: await ensureWho() }),
    item_used: () => post("/items/bulk", { ids: a.ids, action: "used" }),
    item_add: () => post("/items", { name: a.name, location: a.location, qty_num: a.qty_num, qty_unit: a.qty_unit }),
    item_edit: () => api(`/items/${a.id}`, { method: "PATCH", body: a.changes }),
    item_remove: () => api(`/items/${a.id}`, { method: "DELETE" }),
    item_restore: () => post(`/items/${a.id}/restore`),
    list_add: () => post("/list", { name: a.name, store: a.store, source: "chat" }),
    list_remove: () => api(`/list/${a.id}`, { method: "DELETE" }),
    weekly_add: () => post("/staples", { name: a.name }),
    weekly_remove: () => api(`/staples/${a.id}`, { method: "DELETE" }),
    weekly_day: () => api("/staples/day", { method: "PUT", body: { day: a.day } }),
    rule_add: () => post("/rules", { person: a.person, keyword: a.keyword, home_only: a.home_only, swap_text: a.swap_text, swap_items: a.swap_items }),
    rule_remove: () => api(`/rules/${a.id}`, { method: "DELETE" }),
    meal_add: () => post("/meals", { name: a.name, kind: a.kind, ingredients: a.ingredients }),
    meal_edit: () => api(`/meals/${a.meal_id}`, { method: "PATCH", body: a.changes }),
    meal_remove: () => api(`/meals/${a.meal_id}`, { method: "DELETE" }),
    meal_effort: () => api(`/meals/${a.meal_id}`, { method: "PATCH", body: { effort: a.effort } }),
    meal_rate: () => a.day ? post(`/meals/${a.meal_id}/rate`, { day: a.day, rating: a.stars })
                           : api(`/meals/${a.meal_id}`, { method: "PATCH", body: { likes: a.stars } }),
    plan_set: () => api(`/plan/${a.day}`, { method: "PUT", body: { title: a.title, ...(a.note ? { note: a.note } : {}) } }),
    plan_clear: () => api(`/plan/${a.day}`, { method: "DELETE" }),
    plan_note: () => api(`/plan/${a.day}/note`, { method: "PATCH", body: { note: a.note } }),
    plan_made: () => post(`/plan/${a.day}/made`),
    plan_unmade: () => post(`/plan/${a.day}/undo-made`),
    plan_generate: () => api("/plan/generate", { method: "POST", body: { days: a.days, todo: a.todo }, timeout: 120000 }),
  }[a.type];
  if (!run) return;
  try { await run(); } catch (e) { toast(e.message); return; }
  const done = chat.done.get(m.id) || new Set(); done.add(n); chat.done.set(m.id, done);
  toast("Done");
  if (done.size === m.actions.length) await resolveActions(m); else renderChat();
  refreshBoardBadge();
}

async function resolveActions(m) {
  try { await api(`/chat/${m.id}/resolve`, { method: "POST" }); } catch { /* the buttons just stay */ }
  m.actions = []; chat.done.delete(m.id); renderChat();
}

async function deleteMessage(m) {
  if (!confirm("Delete this message for everyone?")) return;
  try { await api(`/chat/${m.id}`, { method: "DELETE" }); chat.selected = null; renderChat(); } catch (e) { toast(e.message); }
}

function bubble(m) {
  const mine = m.role === "user";
  const done = chat.done.get(m.id) || new Set();
  const picked = chat.selected === m.id;
  const pick = ev => { if (ev.target.closest("button") || m.id < 0) return; chat.selected = picked ? null : m.id;
    chat.draft = $("#view textarea")?.value || ""; renderChat(false); };             // keep anything half-typed
  return h("div", { class: "msgwrap " + (mine ? "me" : "ai") }, h("div", { class: "msg " + (mine ? "me" : "ai") + (picked ? " picked" : ""), onclick: pick },
    h("div", { class: "who" }, mine ? (m.author || "Someone") : assistant.name, " · ", when(m.created_at)),
    h("div", { class: "text" }, m.text),
    !mine && m.actions.length ? h("div", { class: "acts" },
      m.actions.map((a, n) => h("button", { class: done.has(n) ? "" : "primary", disabled: done.has(n), onclick: () => runAction(m, n) }, (done.has(n) ? "✓ " : "") + a.label)),
      h("button", { onclick: () => resolveActions(m) }, done.size ? "That's all" : "No thanks")) : null),
    picked ? h("button", { class: "danger msgdel", onclick: () => deleteMessage(m) }, "Delete") : null);
}

async function sendChat(text) {
  if (!text.trim() || chat.waiting) return;
  const author = await ensureWho();
  chat.messages.push({ id: -1, role: "user", author, text, actions: [], created_at: new Date().toISOString() });
  chat.waiting = true; chat.error = null; renderChat();
  try {
    const r = await api("/chat", { method: "POST", body: { text, author }, timeout: 90000 });
    chat.messages = chat.messages.filter(m => m.id !== -1).concat(r.reply ? [r.message, r.reply] : [r.message]);
    chat.error = r.error;
  } catch (e) { chat.messages = chat.messages.filter(m => m.id !== -1); chat.error = e.message; chat.draft = text; }
  chat.waiting = false;
  if (state.tab === "chat") renderChat();
}

async function renderChat(reload = true) {
  const view = $("#view");
  if (!chat.messages || (reload && !chat.waiting)) {
    try { chat.messages = (await api("/chat")).messages; } catch (e) { fill(view, h("p", {}, e.message)); return; }
  }
  const box = h("textarea", { rows: 2, placeholder: "Ask anything about food, the pantry or the list", "aria-label": "Message", enterkeyhint: "send",
    onkeydown: ev => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); go(); } } });
  box.value = chat.draft || ""; chat.draft = "";
  const go = () => { const t = box.value; box.value = ""; sendChat(t); };
  fill(view, h("div", { class: "row" }, h("h1", { class: "grow" }, "Ask " + assistant.name),
      chat.messages.length ? h("button", { onclick: async () => {
        if (!confirm("Clear the whole chat?")) return;
        try { await api("/chat", { method: "DELETE" }); chat.messages = []; renderChat(); } catch (e) { toast(e.message); } } }, "Clear") : null),
    whoChip(() => renderChat(false)),
    chat.messages.length ? h("p", { class: "muted", style: "font-size:.85rem;margin:0" }, "Tap a message to delete it.") : h("p", { class: "muted" }, "Try: \"What can I make with chicken?\" or \"We're out of milk and bread.\" Tap the keyboard's mic to talk instead of typing."),
    h("div", { class: "chatlog" }, chat.messages.map(bubble),
      chat.waiting ? h("div", { class: "msg ai" }, h("span", { class: "spinner" }), "Thinking…") : null,
      chat.error ? h("p", { class: "muted" }, chat.error) : null),
    h("div", { class: "composer" }, box, h("button", { class: "primary", disabled: chat.waiting, onclick: go }, "Send")));
  if (reload) window.scrollTo(0, document.body.scrollHeight);
}

/* -------------------------------------------------------- shopping list */
const STORE_NAMES = { giant: "Giant", target: "Target", walmart: "Walmart", harris_teeter: "Harris Teeter", sams: "Sam's Club" };
const FOOD = new Set(["produce", "bakery", "meat", "dairy", "frozen", "pantry", "snacks", "drinks"]);
const NONFOOD = new Set(["household", "personal", "baby"]);

function fmtPrice(d) {
  const p = "$" + d.price.toFixed(2), u = (d.unit_text || "").trim();
  const multi = /^(\d+)\s*\/$/.exec(u);                         // "2/" means 2 for the price
  if (multi) return `${multi[1]} for ${p}`;
  return u.startsWith("/") ? p + u.replace(/\.$/, "") : u ? `${p} ${u}` : p;
}
function until(d) { return d.valid_to ? "until " + new Date(d.valid_to).toLocaleDateString([], { weekday: "short" }) : ""; }

function dealsCard(D, L, where) {
  if (!D) return null;
  const check = h("button", { class: "linkish", onclick: async () => {
    try { const r = await api("/deals/refresh", { method: "POST" }); toast(r.started ? "Checking the store ads…" : r.note);
      if (r.started) setTimeout(() => { if (state.tab === "list") renderList(); }, 20000); } catch (e) { toast(e.message); } } }, "Check now");
  if (!D.has_ads) return h("div", { class: "card" }, h("div", { style: "font-weight:600" }, "This week's ads"),
    h("p", { class: "muted", style: "margin:4px 0" }, "The store ads haven't been checked yet. "), check);
  const rows = L.stores.map(s => [s, D.summary[s].on_sale]).sort((a, b) => b[1] - a[1]);
  const usuals = D.usuals.length ? h("details", { style: "margin-top:10px" },
    h("summary", {}, `Deals on things you usually buy (${D.usuals.length})`),
    D.usuals.map(u => { const d = u.deals[0];
      return h("div", { class: "rowx" }, h("span", { class: "name" }, u.term,
          h("span", { class: "sub" }, u.deals.map(x => `${STORE_NAMES[x.store]} ${fmtPrice(x)}`).join(" · "))),
        h("button", { "aria-label": "Add " + u.term, onclick: async () => {
          try { await api("/list", { method: "POST", body: { name: u.term, store: d.store } }); renderList(); } catch (e) { toast(e.message); } } }, "+ Add")); })) : null;
  const top = rows[0];
  const headline = D.list_size && top[1] ? `This week's ads: ${STORE_NAMES[top[0]]} has the most (${top[1]} of ${D.list_size})` : "This week's ads";
  return h("details", { class: "card", open: store.get("adsOpen", false), ontoggle: ev => store.set("adsOpen", ev.target.open) },
    h("summary", {}, headline),
    D.list_size ? rows.map(([s, n]) => h("div", { class: "rowx", style: "cursor:pointer", onclick: () => { state.listStore = where === s ? "all" : s; renderList(); } },
      h("span", { class: "name" }, STORE_NAMES[s]), h("span", { class: "qty" + (where === s ? " on" : "") }, `${n} of ${D.list_size} on sale`))) : null,
    usuals,
    h("p", { class: "muted", style: "font-size:.85rem;margin:10px 0 0" }, "Sale prices from the weekly ads only, not everyday prices. ",
      D.updated ? "Checked " + when(D.updated) + ". " : "", check));
}

async function renderList() {
  const view = $("#view");
  let L, D = null;
  try { [L, D] = await Promise.all([api("/list"), api("/deals").catch(() => null)]); } catch (e) { fill(view, h("p", {}, e.message)); return; }
  state.deals = D;
  const where = state.listStore || "all";
  // Non-food things (paper towels, diapers, shampoo) get bought at Target or Walmart, so only those views show them.
  const shown = i => where === "all" || i.store === where || (!i.store && (!NONFOOD.has(i.section) || where === "target" || where === "walmart"));
  const open = L.open.filter(shown), got = L.got;
  const input = h("input", { type: "text", placeholder: "Add to the list", "aria-label": "Add to the list", enterkeyhint: "done",
    onkeydown: ev => { if (ev.key === "Enter") add(); } });
  const add = async () => {
    const name = input.value.trim(); if (!name) return;
    try { await api("/list", { method: "POST", body: { name, store: where === "all" ? null : where } }); await renderList(); $("#view input[type=text]")?.focus(); }
    catch (e) { toast(e.message); }
  };
  const tick = (i, on) => async () => { try { await api(`/list/${i.id}`, { method: "PATCH", body: { got: on } }); renderList(); refreshBoardBadge(); } catch (e) { toast(e.message); } };
  const line = (i, inCart) => h("div", { class: "rowx" + (inCart ? " done" : "") },
    h("input", { type: "checkbox", checked: inCart, "aria-label": (inCart ? "Put back " : "Got ") + i.name, onchange: tick(i, !inCart) }),
    h("span", { class: "name", style: "cursor:pointer", onclick: () => editListItem(i, L) }, i.name,
      h("span", { class: "sub" }, [i.qty_text, i.store ? STORE_NAMES[i.store] : NONFOOD.has(i.section) ? "Target or Walmart" : null, i.source === "board" ? "from the board" : i.source === "dinner" ? "for dinner" : i.source === "weekly" ? "weekly" : null].filter(Boolean).join(" · ")),
      inCart ? null : dealTag(D, i, where)));
  const groups = Object.keys(L.sections).map(k => [k, open.filter(i => i.section === k)]).filter(([, g]) => g.length);
  fill(view, h("h1", {}, "Shopping list"),
    h("div", { class: "chips scroll" }, ["all", ...L.stores].map(s => h("button", { class: "chip", "aria-pressed": String(where === s),
      onclick: () => { state.listStore = s; renderList(); } }, s === "all" ? "All" : STORE_NAMES[s]))),
    h("div", { class: "row" }, h("div", { class: "grow" }, input),
      h("label", { class: "btn photo-btn", for: "listcam", "aria-label": "Add from a photo", title: "Add from a photo" }, camIcon()),
      h("input", { type: "file", accept: "image/*", multiple: true, id: "listcam", hidden: true,
        onchange: ev => { const files = [...ev.target.files]; ev.target.value = ""; if (files.length) photoToList(files, where === "all" ? null : where); } }),
      h("button", { class: "primary", onclick: add }, "Add")),
    dealsCard(D, L, where),
    groups.length ? groups.map(([k, g]) => h("div", { class: "card" }, h("div", { class: "loc-title" }, L.sections[k]), g.map(i => line(i, false))))
      : h("p", { class: "muted" }, got.length ? "Everything's in the cart." : "Nothing on the list. Things added to the Board show up here too."),
    got.length ? h("div", { class: "card" }, h("div", { class: "loc-title" }, `In the cart (${got.length})`), got.map(i => line(i, true)),
      h("button", { class: "primary", style: "width:100%;margin-top:12px", onclick: () => finishTrip(got, L) }, "Done shopping")) : null,
    where !== "all" && D && D.has_ads ? adBrowser(where, [...L.open, ...L.got]) : null,
    await regularsCard());
}

/* Weekly regulars: things bought every week (like the zero sodas). They go on the list by themselves each week,
   and the list tags them when a store has them on sale. */
async function regularsCard() {
  let R;
  try { R = await api("/staples"); } catch { return null; }
  state.regularsOpen = state.regularsOpen || false;
  const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const box = h("details", { class: "card", open: state.regularsOpen, ontoggle: () => { state.regularsOpen = box.open; } });
  const input = h("input", { type: "text", placeholder: "e.g. Coke Zero", "aria-label": "Add a weekly regular", enterkeyhint: "done", onkeydown: ev => { if (ev.key === "Enter") add(); } });
  const add = async () => {
    const name = input.value.trim(); if (!name) return;
    try { await api("/staples", { method: "POST", body: { name } }); await renderList(); }
    catch (e) { toast(e.message); }
  };
  const day = h("select", { "aria-label": "Day of the week", onchange: async () => { try { await api("/staples/day", { method: "PUT", body: { day: Number(day.value) } }); toast("Saved"); } catch (e) { toast(e.message); } } },
    days.map((d, n) => h("option", { value: n, selected: R.day === n }, d)));
  fill(box, h("summary", {}, `Weekly regulars (${R.items.length})`),
    h("p", { class: "muted" }, "These go on the list by themselves once a week, and get tagged when a store has them on sale."),
    R.items.map(r => h("div", { class: "rowx" }, h("span", { class: "name" }, r.name),
      h("button", { class: "adbtn on", "aria-label": "Stop buying weekly: " + r.name, onclick: async () => {
        try { await api(`/staples/${r.id}`, { method: "DELETE" }); await renderList(); } catch (e) { toast(e.message); } } }, "✕"))),
    h("div", { class: "row" }, h("div", { class: "grow" }, input), h("button", { class: "primary", onclick: add }, "Add")),
    h("div", { class: "row", style: "margin-top:10px;align-items:center" }, h("span", { class: "muted grow" }, "Put them on the list every"), day),
    R.items.length ? h("button", { style: "width:100%;margin-top:10px", onclick: async () => {
      try { const r = await api("/staples/add-now", { method: "POST" }); toast("On the list now"); await renderList(); } catch (e) { toast(e.message); } } }, "Put them on the list now") : null);
  return box;
}

/* The camera icon (same drawing as the Add photos tab). */
function camIcon() {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true"); svg.setAttribute("class", "cam-icon");
  const path = document.createElementNS(NS, "path"); path.setAttribute("d", "M4 8.5h3.2L9 6h6l1.8 2.5H20V19H4z");
  const ring = document.createElementNS(NS, "circle"); ring.setAttribute("cx", "12"); ring.setAttribute("cy", "13.5"); ring.setAttribute("r", "3.3");
  svg.append(path, ring);
  return svg;
}

/* Photo -> list. The AI names what it sees, then Sean/Elizabeth tick what to add (nothing goes on the list unasked). */
async function photoToList(files, store) {
  const sheet = $("#sheet");
  const found = [];                                   // {name, note, on}
  let busy = true, error = null;
  const more = h("input", { type: "file", accept: "image/*", multiple: true, hidden: true, id: "listcam2",
    onchange: ev => { const f = [...ev.target.files]; ev.target.value = ""; if (f.length) read(f); } });
  const draw = () => {
    const rows = found.map(f => h("label", { class: "rowx" },
      h("input", { type: "checkbox", checked: f.on, onchange: ev => { f.on = ev.target.checked; draw(); } }),
      h("input", { type: "text", value: f.name, "aria-label": "Item name", style: "flex:1;min-width:0", oninput: ev => { f.name = ev.target.value; } }),
      f.note ? h("span", { class: "sub" }, f.note) : null));
    const n = found.filter(f => f.on && f.name.trim()).length;
    fill(sheet, h("h2", { style: "margin-top:0" }, "Add from photo"),
      busy ? h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Looking at the photo…"]) : null,
      error ? h("p", { class: "muted" }, error) : null,
      !busy && !error && !found.length ? h("p", { class: "muted" }, "Couldn't tell what that was. Try another photo or type it in.") : null,
      rows,
      h("label", { class: "btn", for: "listcam2", style: "display:block;text-align:center;margin-top:8px" + (busy ? ";opacity:.5;pointer-events:none" : "") }, camIcon(), " Another photo"),
      more,
      h("div", { class: "row", style: "margin-top:16px" },
        h("button", { class: "primary grow", disabled: busy || n === 0, onclick: async () => {
          try {
            for (const f of found.filter(f => f.on && f.name.trim())) await api("/list", { method: "POST", body: { name: f.name.trim(), store } });
            toast(`Added ${n} to the list`); sheet.close(); if (state.tab === "list") renderList(); refreshBoardBadge();
          } catch (e) { toast(e.message); } } }, n ? `Add ${n} to the list` : "Add to the list"),
        h("button", { onclick: () => sheet.close() }, "Cancel")));
  };
  const read = async fs => {
    busy = true; error = null; draw();
    try {
      const fd = new FormData();
      for (const f of fs) fd.append("photos", await shrink(f), "photo.jpg");
      const r = await api("/list/photo", { method: "POST", body: fd, timeout: 120000 });
      const have = new Set(found.map(f => f.name.toLowerCase()));
      for (const i of r.items) if (!have.has(i.name.toLowerCase())) found.push({ name: i.name, note: i.note, on: !i.note });
    } catch (e) { error = e.message; }
    busy = false; draw();
  };
  if (!sheet.hasAttribute("open")) sheet.showModal();
  draw(); read(files);
}

/* A store's whole weekly ad, grouped by aisle, loaded when opened. "+" puts an item on that store's list. */
function adBrowser(st, onList) {
  state.adOpen = state.adOpen || {};
  const key = n => n.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const listed = new Map(onList.map(i => [key(i.name), i.id]));       // ad name -> list line, so a tap can undo
  const body = h("div", {});
  const box = h("details", { class: "card", open: !!state.adOpen[st], ontoggle: () => { state.adOpen[st] = box.open; if (box.open) load(); } },
    h("summary", {}, `${STORE_NAMES[st]}'s weekly ad`), body);
  let ad = null;
  const results = h("div", {});
  const search = h("input", { type: "search", placeholder: `Search ${STORE_NAMES[st]}'s ad`, "aria-label": "Search the ad", oninput: debounce(() => draw(), 200) });
  const row = a => h("div", { class: "rowx" },
    h("span", { class: "name" }, a.name, h("span", { class: "sub" }, [a.size_text, a.sale_story, until(a)].filter(Boolean).join(" · "))),
    h("span", { class: "qty" }, fmtPrice(a)),
    addOrRemove(a));
  const addOrRemove = a => {
    const b = h("button", { class: "adbtn" });
    const show = () => { const on = listed.has(key(a.name));
      b.textContent = on ? "✕" : "+"; b.classList.toggle("on", on);
      b.setAttribute("aria-label", (on ? "Take off the list: " : "Add to the list: ") + a.name); };
    b.onclick = async () => {
      b.disabled = true;
      try {
        const id = listed.get(key(a.name));
        if (id) { await api(`/list/${id}`, { method: "DELETE" }); listed.delete(key(a.name)); toast("Taken off the list"); }
        else { const r = await api("/list", { method: "POST", body: { name: a.name, store: st } }); listed.set(key(a.name), r.id); toast(`On the ${STORE_NAMES[st]} list`); }
      } catch (e) { toast(e.message); }
      b.disabled = false; show();
    };
    show();
    return b;
  };
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    const groups = ad.groups.map(g => ({ ...g, items: q ? g.items.filter(a => a.name.toLowerCase().includes(q)) : g.items })).filter(g => g.items.length);
    const food = groups.filter(g => g.section !== "other"), other = groups.find(g => g.section === "other");
    if (!search.isConnected) fill(body, h("p", { class: "muted", style: "margin:6px 0" }, `${ad.count} items on sale this week.`), search, results);
    fill(results,                                       // only the results change while typing, so the box keeps its keyboard
      groups.length ? null : h("p", { class: "muted" }, "Nothing matches."),
      food.map(g => [h("h2", {}, g.label), g.items.map(row)]),
      other ? h("details", { style: "margin-top:12px" }, h("summary", {}, `Everything else (${other.items.length})`), other.items.map(row)) : null);
  };
  const load = async () => {
    if (ad) return;
    fill(body, h("p", { class: "muted" }, h("span", { class: "spinner" }), "Loading the ad…"));
    try { ad = await api(`/deals/ad/${st}`); draw(); } catch (e) { fill(body, h("p", {}, e.message)); }
  };
  if (state.adOpen[st]) load();
  return box;
}

function dealTag(D, i, where) {
  const all = (D && D.lines[i.id]) || [];
  let ds = all.filter(d => d.match === "exact"), similar = false;
  if (!ds.length && i.source === "weekly") { ds = all; similar = true; }          // weekly regulars: show close matches too ("Pepsi" ad for "Pepsi zero")
  const d = where === "all" ? ds[0] : ds.find(x => x.store === where);
  if (!d) return null;
  const more = where === "all" && ds.length > 1 ? ` (+${ds.length - 1} more)` : "";
  return h("span", { class: "deal" }, `${similar ? "On sale (similar)" : "On sale"}: ${STORE_NAMES[d.store]} ${fmtPrice(d)}${d.size_text ? " · " + d.size_text : ""}${more}`);
}

function editListItem(i, L) {
  const sheet = $("#sheet");
  const f = {
    name: h("input", { type: "text", value: i.name }),
    qty: h("input", { type: "text", value: i.qty_text ?? "", placeholder: "e.g. 2 gallons" }),
    store: h("select", {}, h("option", { value: "" }, "Any store"), L.stores.map(s => h("option", { value: s, selected: i.store === s }, STORE_NAMES[s]))),
    section: h("select", {}, Object.entries(L.sections).map(([k, v]) => h("option", { value: k, selected: i.section === k }, v))),
  };
  fill(sheet, h("h2", { style: "margin-top:0" }, "Edit"),
    h("label", {}, "What"), f.name, h("label", {}, "How much (optional)"), f.qty, h("label", {}, "Store"), f.store, h("label", {}, "Aisle"), f.section,
    (() => { const ds = (state.deals && state.deals.lines[i.id]) || [];
      return ds.length ? [h("label", {}, "In this week's ads"), ds.map(d => h("div", { class: "rowx" },
        h("span", { class: "name" }, STORE_NAMES[d.store] + ": " + d.name,
          h("span", { class: "sub" }, [d.size_text, d.sale_story, until(d), d.match === "similar" ? "similar item" : null].filter(Boolean).join(" · "))),
        h("span", { class: "qty" }, fmtPrice(d))))] : null; })(),
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try { await api(`/list/${i.id}`, { method: "PATCH", body: { name: f.name.value, qty_text: f.qty.value || null, store: f.store.value || null, section: f.section.value } });
          sheet.close(); renderList(); } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    h("button", { class: "danger", style: "width:100%;margin-top:10px", onclick: async () => {
      try { await api(`/list/${i.id}`, { method: "DELETE" }); sheet.close(); renderList(); } catch (e) { toast(e.message); } } }, "Take off the list"));
  sheet.showModal();
}

function finishTrip(all, L) {
  const sheet = $("#sheet");
  const got = all.filter(i => !i.drink), drinks = all.filter(i => i.drink);     // drinks aren't tracked in the pantry
  const rows = got.map(i => {
    const cb = h("input", { type: "checkbox", checked: FOOD.has(i.section), "aria-label": "Put away " + i.name });
    const loc = h("select", { "aria-label": "Where " + i.name + " goes" }, LOCATIONS.map(l => h("option", { value: l, selected: l === (L.home[i.section] || "pantry") }, l)));
    return { i, cb, loc, el: h("div", { class: "rowx" }, cb, h("span", { class: "name" }, i.name), h("div", { style: "width:110px;flex:none" }, loc)) };
  });
  fill(sheet, h("h2", { style: "margin-top:0" }, "Put it away"),
    h("p", { class: "muted" }, "Ticked things get added to the pantry. Untick anything that doesn't need tracking."),
    rows.map(r => r.el),
    drinks.length ? h("p", { class: "sub wrap", style: "margin-top:8px" }, "Drinks aren't tracked: " + drinks.map(i => i.name).join(", ")) : null,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        const pantry = rows.filter(r => r.cb.checked).map(r => ({ id: r.i.id, location: r.loc.value }));
        try { const r = await api("/list/finish", { method: "POST", body: { pantry } });
          toast(r.added_to_pantry ? `Nice! ${r.added_to_pantry} added to the pantry` : "Nice! Trip done"); sheet.close(); renderList(); }
        catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Not yet")));
  sheet.showModal();
}

/* -------------------------------------------------------------- capture */
async function renderCapture() {
  const queued = await queue.all();
  const waiting = queued.length;
  const open = store.get("openBatches", {});
  const sessions = Object.keys(open).length;
  const kind = state.mode, location = state.mode === "receipt" ? "pantry" : state.location, key = kind + ":" + location;
  // How full is the batch for this spot: photos the server has, plus photos still waiting to upload.
  let onServer = 0, reading = false;
  if (open[key]) { try { onServer = (await api(`/batches/${open[key]}`)).photos; } catch { /* offline: count what we know */ } }
  try { reading = (await api("/batches?status=processing")).batches.some(b => b.kind === kind && b.location === location); } catch { /* offline */ }
  const count = onServer + queued.filter(e => e.kind + ":" + e.location === key).length;
  const full = count >= maxPhotos, blocked = full || reading;
  const view = $("#view");
  const input = h("input", { type: "file", accept: "image/*", capture: "environment", multiple: true, id: "cam", disabled: blocked,
    onchange: async ev => {
      const files = [...ev.target.files]; ev.target.value = "";
      const room = Math.max(0, maxPhotos - count);
      for (const f of files.slice(0, room)) {
        const blob = await shrink(f);
        await queue.add({ blob, kind, location, at: Date.now() });
        state.taken += 1; store.set("taken", state.taken);
      }
      if (files.length > room) toast(`Batch is full: ${files.length - room} photo${files.length - room > 1 ? "s were" : " was"} NOT added. Tap "Done: find the items" first.`);
      flushQueue(); renderCapture();
    } });
  clearTimeout(state.polling);
  if (reading) state.polling = setTimeout(() => { if (state.tab === "capture") renderCapture(); }, 2500);
  const counter = h("div", { class: "photo-count" + (full ? " full" : ""), id: "photocount" },
    h("span", { class: "n" }, `${count} of ${maxPhotos}`), " photos in this batch",
    full ? h("div", { class: "why" }, "Batch is full. Tap “Done: find the items” to read these, then keep shooting.")
      : reading ? h("div", { class: "why" }, [h("span", { class: "spinner" }), "Still reading your last photos. You can keep shooting once that's done."]) : null);
  fill(view, 
    h("h1", {}, "Add to the pantry"),
    h("p", { class: "muted" }, state.mode === "receipt" ? "Take a photo of the whole receipt." : "Pick where you are, then photograph the shelf."),
    h("div", { class: "chips" },
      ["shelf", "receipt"].map(m => h("button", { class: "chip", "aria-pressed": String(state.mode === m),
        onclick: () => { state.mode = m; store.set("mode", m); renderCapture(); } }, m === "shelf" ? "Shelf photos" : "Receipt"))),
    state.mode === "shelf" ? h("div", { class: "chips" },
      LOCATIONS.map(l => h("button", { class: "chip", "aria-pressed": String(state.location === l),
        onclick: () => { state.location = l; store.set("location", l); renderCapture(); } }, l[0].toUpperCase() + l.slice(1)))) : null,
    counter,
    h("label", { class: "btn primary big" + (blocked ? " off" : ""), for: "cam", "aria-disabled": String(blocked) }, blocked ? (full ? "Batch full" : "Reading photos…") : state.mode === "receipt" ? "Take receipt photo" : "Take photo"),
    input,
    h("p", { class: "muted", id: "capstatus" }, waiting ? [h("span", { class: "spinner" }), `${waiting} photo${waiting > 1 ? "s" : ""} uploading…`]
      : sessions ? "All photos uploaded." : (state.taken ? "Ready for the next shelf." : "")),
    h("button", { class: "primary", style: "width:100%", disabled: waiting > 0 || sessions === 0, onclick: finishCapture }, "Done: find the items"),
    h("p", { class: "muted" }, "Photos send in the background, so keep shooting. Nothing is saved to the pantry until you check it on the Review tab."));
  if (waiting) scheduleRetry();
}

async function finishCapture() {
  const open = store.get("openBatches", {});
  for (const [key, id] of Object.entries(open)) {
    try { await api(`/batches/${id}/process`, { method: "POST" }); delete open[key]; }
    catch (e) { if (e.status === 400 || e.status === 404) delete open[key]; else { toast(e.message); return; } }
  }
  store.set("openBatches", open); state.taken = 0; store.set("taken", 0);
  setTab("review");
}

/* --------------------------------------------------------------- review */
async function renderReview() {
  const view = $("#view");
  let batches;
  try { batches = (await api("/batches")).batches.filter(b => ["processing", "review", "error"].includes(b.status)); }
  catch (e) { fill(view, h("p", {}, e.message)); return; }
  updateBadge(batches);
  const cards = [];
  for (const b of batches) cards.push(await batchCard(b));
  fill(view, h("h1", {}, "Check what we found"),
    cards.length ? cards : h("p", { class: "muted" }, "Nothing waiting. Take some photos on the Capture tab."));
  if (batches.some(b => b.status === "processing")) state.polling = setTimeout(() => { if (state.tab === "review") renderReview(); }, 2000);
}

function updateBadge(batches) {
  const n = batches.filter(b => b.status === "review").length;
  const badge = $("#review-badge");
  badge.textContent = n; badge.hidden = n === 0;
}

async function batchCard(b) {
  const title = (b.kind === "receipt" ? "Receipt" : b.location[0].toUpperCase() + b.location.slice(1)) + ` · ${b.photos} photo${b.photos === 1 ? "" : "s"}`;
  if (b.status === "processing") return h("div", { class: "card" }, h("span", { class: "spinner" }), "Looking at ", title, "…");
  if (b.status === "error") return h("div", { class: "card" }, h("div", { class: "loc-title" }, title),
    h("p", {}, "That didn't work: " + (b.error || "unknown error")),
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: async () => { try { await api(`/batches/${b.id}/process`, { method: "POST" }); } catch (e) { toast(e.message); } renderReview(); } }, "Try again"),
      h("button", { class: "danger", onclick: async () => { await api(`/batches/${b.id}/discard`, { method: "POST" }).catch(() => {}); renderReview(); } }, "Throw away")));
  const detail = await api(`/batches/${b.id}`);
  const list = h("div", {});
  const drawList = () => {
    fill(list, ...detail.pending.map(p => pendingRow(b, p)), h("button", { onclick: () => addRow(b, detail, drawList) }, "+ Add something we missed"));
  };
  drawList();
  return h("div", { class: "card" },
    h("div", { class: "loc-title" }, title),
    h("p", { class: "muted" }, detail.pending.length ? "Untick anything wrong. Fix names or amounts directly." : "We didn't find any food. You can add items by hand."),
    list,
    h("div", { class: "row", style: "margin-top:12px" },
      h("button", { class: "primary grow", onclick: async () => {
        try { const r = await api(`/batches/${b.id}/confirm`, { method: "POST" }); toast(`Saved: ${r.added} new, ${r.updated} updated`); renderReview(); }
        catch (e) { toast(e.message); } } }, "Looks good: save"),
      h("button", { class: "danger", onclick: async () => {
        if (!confirm("Throw away these photos' results?")) return;
        await api(`/batches/${b.id}/discard`, { method: "POST" }).catch(() => {}); renderReview(); } }, "Throw away")));
}

function patcher(url) {
  return async (fields) => { try { return await api(url, { method: "PATCH", body: fields }); } catch (e) { toast(e.message); return null; } };
}

function pendingRow(b, p) {
  const patch = patcher(`/pending/${p.id}`);
  const row = h("div", { class: "item" + (p.decision === "delete" ? " deleted" : "") });
  const keep = h("input", { type: "checkbox", checked: p.decision !== "delete", "aria-label": "Keep " + p.name,
    onchange: async () => { const r = await patch({ decision: keep.checked ? "keep" : "delete" }); if (r) row.classList.toggle("deleted", !keep.checked); } });
  const name = h("input", { type: "text", class: "name", value: p.name, "aria-label": "Name", onchange: () => patch({ name: name.value }) });
  const qty = h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", placeholder: "How many", value: p.qty_num ?? "", "aria-label": "Quantity",
    onchange: () => patch({ qty_num: qty.value === "" ? null : Number(qty.value) }) });
  const unit = h("input", { type: "text", placeholder: "unit", value: p.qty_unit ?? "", "aria-label": "Unit", onchange: () => patch({ qty_unit: unit.value || null }) });
  const fields = h("div", { class: "fields" }, name, qty, unit);
  if (p.unsure_note) fields.append(h("div", { class: "note" }, "Not sure: " + p.unsure_note));
  if (p.merge_with_item_id) fields.append(h("div", { class: "hint" }, "You already have this (" + [p.merge_qty_num ?? "some", p.merge_qty_unit].filter(Boolean).join(" ") + "); saving updates it."));
  if (b.kind === "receipt") {
    const loc = h("select", { "aria-label": "Where it goes", onchange: () => patch({ location: loc.value }) }, LOCATIONS.map(l => h("option", { value: l, selected: l === p.location }, l)));
    fields.append(h("div", { class: "hint" }, "Goes in: ", loc));
  }
  row.append(keep, fields);
  return row;
}

async function addRow(b, detail, redraw) {
  const name = prompt("What did we miss?");
  if (!name || !name.trim()) return;
  try { detail.pending.push(await api(`/batches/${b.id}/pending`, { method: "POST", body: { name: name.trim() } })); redraw(); }
  catch (e) { toast(e.message); }
}

/* --------------------------------------------------------------- pantry */
async function renderPantry() {
  const view = $("#view");
  const loc = state.pantryFilter;
  const fetchItems = q => api(`/items?${new URLSearchParams({ ...(loc !== "all" ? { location: loc } : {}), ...(q ? { q } : {}) })}`).then(r => r.items);
  let items;
  try { items = await fetchItems(state.pantryQuery); }
  catch (e) { fill(view, h("p", {}, e.message)); return; }
  const sel = state.selecting;
  const results = h("div", {});
  // Typing only redraws the results below the box, so the box keeps focus and the keyboard stays up.
  let latest = 0;
  const refresh = async () => {
    const mine = ++latest;
    state.pantryQuery = search.value;
    clear.hidden = !search.value;
    try { const found = await fetchItems(search.value); if (mine === latest) draw(found); } catch (e) { toast(e.message); }
  };
  const search = h("input", { type: "search", placeholder: "Search the pantry", value: state.pantryQuery, "aria-label": "Search",
    oninput: debounce(refresh, 300) });
  const clear = h("button", { class: "search-clear", "aria-label": "Clear the search", hidden: !state.pantryQuery,
    onclick: () => { search.value = ""; search.focus(); refresh(); } }, "✕");
  const toggle = (ids, on) => { ids.forEach(id => on ? state.selected.add(id) : state.selected.delete(id)); renderPantry(); };
  const draw = found => {
    const q = state.pantryQuery;
    const groups = LOCATIONS.map(l => [l, found.filter(i => i.location === l)]).filter(([, g]) => g.length);
    const allOn = found.length > 0 && found.every(i => state.selected.has(i.id));
    fill(results,
      found.length || sel ? h("div", { class: "list-tools" },
        h("span", { class: "muted" }, sel ? `${state.selected.size} selected` : `${found.length} item${found.length === 1 ? "" : "s"}`),
        sel ? h("button", { class: "tool-link", onclick: () => toggle(found.map(i => i.id), !allOn) }, allOn ? "Select none" : "Select all") : null,
        h("button", { class: "tool-link", "aria-pressed": String(sel), onclick: () => { state.selecting = !sel; state.selected = new Set(); renderPantry(); } },
          sel ? "Done" : [checkIcon(), "Select"])) : null,
      groups.length ? groups.map(([l, g]) => h("div", { class: "card" },
        h("div", { class: "row" }, sel ? h("input", { type: "checkbox", "aria-label": "Select all in " + l, checked: g.every(i => state.selected.has(i.id)),
            onchange: ev => toggle(g.map(i => i.id), ev.target.checked) }) : null, h("div", { class: "loc-title" }, l)),
        g.map(i => h("div", { class: "item", style: "cursor:pointer", onclick: () => { if (sel) toggle([i.id], !state.selected.has(i.id)); else editItem(i); } },
          sel ? h("input", { type: "checkbox", checked: state.selected.has(i.id), "aria-label": "Select " + i.name,
            onclick: ev => ev.stopPropagation(), onchange: ev => toggle([i.id], ev.target.checked) }) : null,
          nameCell(i, i.confidence < 0.7 ? h("span", { class: "tag" }, "  · unsure") : null),
          h("div", { class: "qty" }, qtyShort(i)))))) : h("p", { class: "muted" }, q ? "Nothing matches." : "The pantry is empty so far."),
      sel ? selectionBar() : h("button", { class: "primary", style: "width:100%", onclick: () => editItem(null) }, "+ Add an item"));
  };
  draw(items);
  fill(view, h("div", { class: "row" }, h("h1", { class: "grow" }, "What we have"),
      h("button", { class: "icon-btn", "aria-label": "Trash: restore removed items", title: "Trash", onclick: trashSheet }, trashIcon())),
    h("div", { class: "search-wrap" }, search, clear),
    h("div", { class: "chips" }, ["all", ...LOCATIONS].map(l => h("button", { class: "chip", "aria-pressed": String(loc === l),
      onclick: () => { state.pantryFilter = l; renderPantry(); } }, l === "all" ? "All" : l[0].toUpperCase() + l.slice(1)))),
    results);
}

function checkIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "cam-icon small"); svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<circle cx="12" cy="12" r="8.5"/><path d="M8.3 12.2l2.5 2.5 4.9-5"/>';
  return svg;
}

function trashIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "cam-icon"); svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>';
  return svg;
}

/* The garbage can: removed and used-up pantry items from the last two months, one tap to put one back. */
async function trashSheet() {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Trash"), h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Looking…"]));
  sheet.showModal();
  let r;
  try { r = await api("/items/trash"); } catch (e) { toast(e.message); sheet.close(); return; }
  const when = i => { const d = new Date(i.updated_at); return isNaN(d) ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
  const draw = items => fill(sheet, h("h2", { style: "margin-top:0" }, "Trash"),
    h("p", { class: "muted" }, `Removed and used-up items from the last ${r.days} days. Restore puts one back in the pantry where it was.`),
    items.length ? items.map(i => h("div", { class: "item" },
      h("div", { class: "name" }, i.name, h("span", { class: "sub" }, `${i.status === "used" ? "Used up" : "Removed"} ${when(i)} · was in the ${i.location}${qtyShort(i) ? " · " + qtyShort(i) : ""}`)),
      h("button", { onclick: async ev => {
        ev.target.disabled = true;
        try { await api(`/items/${i.id}/restore`, { method: "POST" }); toast(`${i.name} is back in the ${i.location}`); draw(items.filter(x => x.id !== i.id)); }
        catch (e) { toast(e.message); ev.target.disabled = false; } } }, "Restore")))
      : h("p", { class: "muted" }, "The trash is empty."),
    h("button", { style: "width:100%;margin-top:12px", onclick: () => { sheet.close(); renderPantry(); } }, "Close"));
  draw(r.items);
}

function selectionBar() {
  const n = state.selected.size;
  const ids = () => [...state.selected];
  const run = async (body, msg) => {
    try { const r = await api("/items/bulk", { method: "POST", body: { ids: ids(), ...body } }); toast(`${msg}: ${r.changed}`);
      state.selecting = false; state.selected = new Set(); renderPantry(); }
    catch (e) { toast(e.message); }
  };
  const dest = h("select", { "aria-label": "Move to", disabled: n === 0, onchange: () => { if (dest.value) run({ action: "move", location: dest.value }, "Moved"); } },
    h("option", { value: "" }, n ? `Move ${n} to…` : "Pick items first"), LOCATIONS.map(l => h("option", { value: l }, l[0].toUpperCase() + l.slice(1))));
  return h("div", { class: "card" }, dest,
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "grow", disabled: n === 0, onclick: () => { if (confirm(`Mark ${n} item${n > 1 ? "s" : ""} as used up? You can restore ${n > 1 ? "them" : "it"} from the trash.`)) run({ action: "used" }, "Marked used up"); } }, "Used up"),
      h("button", { class: "danger grow", disabled: n === 0, onclick: () => { if (confirm(`Remove ${n} item${n > 1 ? "s" : ""}? ${n > 1 ? "They go" : "It goes"} to the trash, so you can restore ${n > 1 ? "them" : "it"}.`)) run({ action: "remove" }, "Moved to the trash"); } }, "Remove")));
}

function qtyShort(i) { return [i.qty_num != null ? String(+i.qty_num.toFixed(2)) : "", i.qty_unit || ""].filter(Boolean).join(" "); }
function nameCell(i, extra) {
  return h("div", { class: "name" }, i.name, extra || null, i.qty_note ? h("span", { class: "sub" }, i.qty_note) : null);
}
function fmtQty(i) { return [i.qty_num != null ? String(+i.qty_num.toFixed(2)) : "", i.qty_unit || "", i.qty_note ? `(${i.qty_note})` : ""].filter(Boolean).join(" "); }
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

function editItem(item) {
  const sheet = $("#sheet");
  const f = {
    name: h("input", { type: "text", value: item?.name ?? "" }),
    qty: h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", value: item?.qty_num ?? "" }),
    unit: h("input", { type: "text", value: item?.qty_unit ?? "" }),
    loc: h("select", {}, LOCATIONS.map(l => h("option", { value: l, selected: l === (item?.location ?? state.location) }, l))),
    useBy: h("input", { type: "date", value: item?.use_by ?? "" }),
  };
  const body = () => ({ name: f.name.value, location: f.loc.value, qty_num: f.qty.value === "" ? null : Number(f.qty.value),
                        qty_unit: f.unit.value || null, use_by: f.useBy.value || null });
  fill(sheet, h("h2", { style: "margin-top:0" }, item ? "Edit item" : "Add an item"),
    h("label", {}, "Name"), f.name, h("label", {}, "How many"), f.qty, h("label", {}, "Unit (jar, box, lb…)"), f.unit,
    h("label", {}, "Where"), f.loc, h("label", {}, "Use by (optional)"), f.useBy,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try { await api(item ? `/items/${item.id}` : "/items", { method: item ? "PATCH" : "POST", body: body() }); sheet.close(); renderPantry(); }
        catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    item ? h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "grow", onclick: async () => {
        if (!confirm(`Mark ${item.name} as used up? You can restore it from the trash.`)) return;
        await api(`/items/${item.id}?used=true`, { method: "DELETE" }).catch(e => toast(e.message)); toast("Moved to the trash"); sheet.close(); renderPantry(); } }, "Used it up"),
      h("button", { class: "danger grow", onclick: async () => {
        if (!confirm(`Remove ${item.name}? It goes to the trash, so you can restore it.`)) return;
        await api(`/items/${item.id}`, { method: "DELETE" }).catch(e => toast(e.message)); toast("Moved to the trash"); sheet.close(); renderPantry(); } }, "Remove")) : null);
  sheet.showModal();
}

/* -------------------------------------------------------------- sign in */
function showTokenScreen(msg) {
  $("#tabs").hidden = true;
  const input = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "Access code" });
  fill($("#view"), h("h1", {}, "Sign in"), h("p", { class: "muted" }, msg || "Enter the access code once; this phone remembers it."), input,
    h("p", {}, h("button", { class: "primary", style: "width:100%", onclick: () => {
      const v = input.value.trim(); if (!v) return; store.set("token", v); start(); } }, "Continue")));
}

async function start() {
  // A one-time setup link looks like  http://host:8430/#code=ACCESSCODE ; keep the code, then hide it from the address bar.
  const m = /[#&]code=([^&]+)/.exec(location.hash);
  if (m) { store.set("token", decodeURIComponent(m[1])); history.replaceState(null, "", location.pathname); }
  // No code saved is fine: at home the server lets this device in. Only a 401 (outside the house) asks for the code.
  try { const cfg = await api("/config"); if (cfg.assistant) assistant.name = cfg.assistant; if (cfg.max_photos_per_batch) maxPhotos = cfg.max_photos_per_batch; } catch (e) { if (e.status === 401) return; toast(e.message); }
  $("#tabs").hidden = false;
  document.querySelectorAll("#tabs button").forEach(b => { b.onclick = () => setTab(b.dataset.tab); });
  setTab(state.tab);
  flushQueue();
  refreshBadge();
  refreshBoardBadge();
}

async function refreshBadge() { try { updateBadge((await api("/batches?status=review")).batches); } catch { /* offline */ } }

if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("sw.js").catch(() => {});
start();
