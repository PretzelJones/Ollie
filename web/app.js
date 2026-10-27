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
  // An open sheet sits above the page (top layer), so the message goes inside it to be seen.
  const t = toast.el = toast.el || $("#toast"), sheet = $("#sheet"), host = sheet && sheet.open ? sheet : document.body;
  if (t.parentNode !== host) host.append(t);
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
const CAPTURE_PLACES = ["fridge", "freezer", "pantry"];                  // photos are taken in these (no "counter")
const state = { tab: "dinner", planBusy: false, pantry: true, remindAt: "18:30", mode: store.get("mode", "shelf"),
                location: CAPTURE_PLACES.includes(store.get("location", "fridge")) ? store.get("location", "fridge") : "fridge",
                taken: store.get("taken", 0), pantryFilter: "all", pantryQuery: "", polling: null, selecting: false, selected: new Set() };

function setTab(tab) {
  state.tab = tab;
  document.body.dataset.view = tab;                        // each tab has its own colours and background (themes.css)
  const bg = getComputedStyle(document.body).getPropertyValue("--bg").trim();
  if (bg) $('meta[name="theme-color"]')?.setAttribute("content", bg);
  const lit = tab === "review" ? "capture" : tab;                // Review lives under Add
  document.querySelectorAll("#tabs button").forEach(b => { if (b.dataset.tab === lit) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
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
    h("button", { class: "primary", style: "width:100%;margin-top:12px", onclick: () => makeIdea(x) }, x.takeout ? "We're ordering this" : "We're making this"));
}

/* An idea becomes tonight's dinner (replacing what was planned, after asking), then it's marked made like any plan. */
async function makeIdea(x) {
  const day = nextDays(1)[0];
  try {
    const cur = (await api("/plan?days=" + day)).days[0].plan;
    if (!cur || cur.title.toLowerCase() !== x.name.toLowerCase()) {
      if (cur && !confirm(`Replace ${cur.title} with ${x.name} for tonight?`)) return;
      await api(`/plan/${day}`, { method: "PUT", body: { title: x.name, ...(x.takeout ? { kind: "takeout" } : {}) } });
    }
    const r = await api(`/plan/${day}/made`, { method: "POST", body: { by: savedWho() || null } });
    dinner.ideas = []; dinner.shown = [];
    if (x.takeout) { toast("Got it. Enjoy your takeout!"); renderDinner(); } else checkinSheet(r.cook_id);
  } catch (e) { toast(e.message); }
}

/* ------------------------------------------------- after dinner: the check-in */
const SIZE_UNITS = ["oz", "lb", "fl oz", "g", "ml", "ct"];
const half = u => `½ ${u}`;
function plural(u, n) { return !u || ["oz", "lb", "fl oz", "g", "ml", "ct"].includes(u) || n <= 1 ? u : /(x|ch|sh)$/.test(u) ? u + "es" : u + "s"; }

/* "How much X does this meal use?" for a recipe line with no amount. Answered once; after that making it takes it out. */
function amountAsk(mealId, meal, line, item, unit, done) {
  const u = unit || "package";
  const input = h("input", { type: "text", placeholder: `e.g. 1 ${u}`, "aria-label": "How much", style: "flex:1;min-width:0" });
  const save = async amount => {
    if (!amount.trim()) { input.focus(); return; }
    try { await api(`/meals/${mealId}/amount`, { method: "POST", body: { line, amount: amount.replace("½", "0.5") } }); toast(`Saved. Next time ${meal} takes it out by itself.`); done(); }
    catch (e) { toast(e.message); }
  };
  const quick = ["oz", "lb", "fl oz", "g", "ml"].includes(u) ? ["8 oz", "1 lb", "2 lb"] : [`1 ${u}`, half(u), `2 ${plural(u, 2)}`];
  return h("div", { class: "ask" },
    h("div", { class: "sub wrap" }, `How much ${item.toLowerCase()} does ${meal} use?`),
    h("div", { class: "chips" }, quick.map(q => h("button", { class: "chip small", onclick: () => save(q) }, q))),
    h("div", { class: "row" }, input, h("button", { onclick: () => save(input.value) }, "Save")));
}

/* One sheet for a made meal (planned, 8 PM, or made outside the plan): what came out of the pantry (put one back),
   what else ran out (tick), how much the recipe uses where it doesn't say, stars, effort, note. */
async function checkinSheet(cookId, ctx) {
  const sheet = $("#sheet");
  if (!cookId) { renderDinner(); return; }
  if (!sheet.open) { fill(sheet, h("p", { class: "muted" }, h("span", { class: "spinner" }), "Loading…")); sheet.showModal(); }
  let v;
  try { v = await api(`/cooked/${cookId}`); } catch (e) { toast(e.message); sheet.close(); return; }
  if (state.tab === "dinner") renderDinner();            // the cards behind the sheet show it as made
  const again = () => checkinSheet(cookId, ctx);
  const close = () => { sheet.close(); if (state.tab === "dinner") renderDinner(); else if (state.tab === "pantry") renderPantry(); };
  if (v.undone_at) { toast("That was put back already"); close(); return; }
  const takeout = v.kind === "takeout";
  let stars = v.rating || 0, effort = v.effort || "";
  const ran = new Set();
  const starRow = h("div", { class: "stars", role: "group", "aria-label": "Rate 1 to 5" });
  const drawStars = () => fill(starRow, [1, 2, 3, 4, 5].map(n => h("button", { class: "star", "aria-label": `${n} star${n > 1 ? "s" : ""}`, "aria-pressed": String(n <= stars),
    onclick: () => { stars = stars === n ? 0 : n; drawStars(); } }, "★")));
  drawStars();
  const effortRow = h("div", { class: "chips", role: "group", "aria-label": "How hard was it to make" });
  const drawEffort = () => fill(effortRow, [["easy", "Easy"], ["medium", "Medium"], ["hard", "Hard"]].map(([val, t]) =>
    h("button", { class: "chip", "aria-pressed": String(effort === val), onclick: () => { effort = effort === val ? "" : val; drawEffort(); } }, t)));
  drawEffort();
  const note = v.plan_day ? h("input", { type: "text", value: v.note ?? "", placeholder: "e.g. Brody wouldn't eat it", "aria-label": "Note" }) : null;
  const putBack = u => h("button", { onclick: async () => {
    try { await api(`/uses/${u.id}/undo`, { method: "POST" }); toast(`${u.name} is back in the pantry`); again(); } catch (e) { toast(e.message); } } }, "Put back");
  const tick = (i, on = false) => h("label", { class: "rowx" },
    h("input", { type: "checkbox", checked: on, "aria-label": "Ran out: " + i.name, onchange: ev => ev.target.checked ? ran.add(i.id) : ran.delete(i.id) }),
    h("span", { class: "name" }, i.name, h("span", { class: "sub" }, [i.amount_text, i.qty_note].filter(Boolean).join(" · "))));
  const more = h("details", { ontoggle: async ev => {
    if (!ev.target.open || more.dataset.loaded) return;
    more.dataset.loaded = "1";
    const seen = new Set([...v.candidates.map(c => c.id), ...v.used.map(u => u.item_id)]);
    try { more.append(...(await api("/items")).items.filter(i => !seen.has(i.id)).map(i => tick(i))); } catch { /* still fine without */ }
  } }, h("summary", { style: "margin-top:8px;cursor:pointer" }, v.candidates.length ? "Something else ran out?" : "Pick from the pantry"));
  const P = state.pantry;
  const who = v.auto ? "Marked made at 8 PM" : v.made_by ? `${takeout ? "Ordered" : "Made"} · ${v.made_by}` : (takeout ? "Ordered" : "Made");
  fill(sheet, h("div", { class: "row sheet-head" }, h("h2", { class: "grow", style: "margin:0;outline:none", tabindex: "-1", autofocus: true }, v.name), closeBtn(close)),
    h("div", { class: "tag" }, `${dayLabel(v.day)} · ${who}`),
    takeout || !P ? null : [
      h("div", { class: "sec-title", style: "margin-top:12px" }, "Taken out of the pantry"),
      v.used.length ? v.used.map(u => h("div", { class: "rowx" },
          h("span", { class: "name" }, u.name, h("span", { class: "sub" }, u.ran_out ? "Ran out" : `${u.before_text} → ${u.after_text}`)), putBack(u)))
        : h("div", { class: "sub wrap" }, "Nothing yet: the recipe doesn't say how much of anything."),
      h("div", { class: "sec-title", style: "margin-top:14px" }, "Anything run out?"),
      v.candidates.length ? h("div", { class: "sub wrap" }, "Tick what's all gone. Leave the rest.") : null,
      v.candidates.map(c => tick(c)), more,
      v.no_amount.length && v.meal_id ? [h("div", { class: "sec-title", style: "margin-top:14px" }, "So it's automatic next time"),
        v.no_amount.map(l => amountAsk(v.meal_id, v.name, l.line, l.item, l.unit, again))] : null],
    v.meal_id ? [h("label", {}, "How was it?"), starRow] : null,
    v.meal_id && !takeout ? [h("label", {}, "How hard was it to make?"), effortRow] : null,
    note ? [h("label", {}, "Note (optional)"), note] : null,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try {
          if (ran.size) await api(`/cooked/${v.id}/ran-out`, { method: "POST", body: { ids: [...ran] } });
          if (v.meal_id && stars !== (v.rating || 0)) await api(`/meals/${v.meal_id}/rate`, { method: "POST", body: { day: v.day, rating: stars } });
          if (v.meal_id && !takeout && effort !== (v.effort || "")) await api(`/meals/${v.meal_id}`, { method: "PATCH", body: { effort } });
          if (note && note.value !== (v.note ?? "")) await api(`/plan/${v.day}/note`, { method: "PATCH", body: { note: note.value || null } });
          await api(`/cooked/${v.id}/reviewed`, { method: "POST" });
          toast(ran.size ? `Updated the pantry: ${ran.size} used up` : "Saved"); close();
        } catch (e) { toast(e.message); } } }, "Save")),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "grow", onclick: async () => {
        const what = takeout ? `Mark ${v.name} as not ordered after all?` : P ? `${v.name} wasn't made? Everything it took goes back in the pantry.` : `Mark ${v.name} as not made?`;
        if (!confirm(what)) return;
        try { await api(`/cooked/${v.id}/undo`, { method: "POST" }); toast(takeout || !P ? "OK, not made" : "Put back in the pantry"); close(); } catch (e) { toast(e.message); } } },
        takeout ? "Not ordered after all" : P ? "Not made: put it all back" : "Not made after all"),
      v.plan_day && ctx ? h("button", { class: "grow", onclick: async () => {
        if (!confirm(`Take ${v.name} off ${dayName(ctx.d.day, ctx.i)}? ${takeout || !P ? "" : "What came out of the pantry goes back in."}`.trim())) return;
        try { const r = await api(`/plan/${v.day}/undo-made`, { method: "POST" }); daySheet(r.day, ctx.W, ctx.days, ctx.i, ctx.go); } catch (e) { toast(e.message); } } }, "We had something else") : null));
}

function dayLabel(day) {
  const i = nextDays(1)[0] === day ? 0 : null;
  if (i === 0) return "Today";
  const d = new Date(day + "T12:00:00"), y = new Date(); y.setDate(y.getDate() - 1);
  return d.toDateString() === y.toDateString() ? "Yesterday" : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
}

/* Made something that wasn't the planned dinner (cookies on a Sunday): pick a meal, read a recipe photo, or type it. */
async function madeElseSheet() {
  const sheet = $("#sheet");
  let meals = [];
  try { meals = (await api("/meals")).meals.filter(m => m.kind !== "takeout"); } catch { /* typing still works */ }
  const sel = h("select", { "aria-label": "What you made" }, h("option", { value: "" }, "Pick one of our recipes…"),
    Object.entries(MEAL_KINDS).filter(([k]) => k !== "takeout" && k !== "side").map(([k, label]) => h("optgroup", { label },
      meals.filter(m => m.kind === k).map(m => h("option", { value: m.id }, m.name)))));
  const typed = h("input", { type: "text", placeholder: "Or type it, e.g. Banana bread", "aria-label": "What you made" });
  const go = async body => {
    try { const v = await api("/cooked", { method: "POST", body: { ...body, by: savedWho() || null } }); checkinSheet(v.id); }
    catch (e) { toast(e.message); }
  };
  fill(sheet, h("h2", { style: "margin-top:0" }, "We made something"),
    h("p", { class: "muted" }, state.pantry ? "Not tonight's dinner? Pick the recipe and what it used comes out of the pantry. The dinner plan stays as it is."
      : "Not tonight's dinner? It goes in the meal history so Ollie knows. The dinner plan stays as it is."),
    h("label", {}, "Recipe"), sel,
    recipePhotoButton("madephoto", meal => go({ meal_id: meal.id })),
    typed,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: () => {
        if (sel.value) go({ meal_id: Number(sel.value) });
        else if (typed.value.trim()) go({ name: typed.value.trim() });
        else toast("Pick a recipe, read one from a photo, or type it"); } }, "We made it"),
      h("button", { onclick: () => sheet.close() }, "Cancel")));
  if (!sheet.open) sheet.showModal();
}

/* "Read a recipe photo" -> the recipe sheet to fix it -> saved as one of our meals -> after(meal). */
function recipePhotoButton(id, after) {
  return [h("label", { class: "btn", for: id, style: "display:flex;gap:8px;align-items:center;justify-content:center;margin:10px 0" }, camIcon(), "Read a recipe photo"),
    h("input", { type: "file", accept: "image/*", multiple: true, id, hidden: true, onchange: ev => {
      const files = [...ev.target.files]; ev.target.value = ""; if (files.length) readRecipe(files, after); } })];
}

async function readRecipe(files, after) {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Reading the recipe"), h("p", { class: "muted" }, h("span", { class: "spinner" }), "This takes a few seconds…"));
  if (!sheet.open) sheet.showModal();
  let r;
  try {
    const fd = new FormData();
    for (const f of files) fd.append("photos", await shrink(f), "photo.jpg");
    r = await api("/meals/from-photo", { method: "POST", body: fd, timeout: 150000 });
  } catch (e) { toast(e.message); sheet.close(); return; }
  recipeSheet(r, after);
}

function recipeSheet(r, after) {
  const sheet = $("#sheet");
  const name = h("input", { type: "text", value: r.name, "aria-label": "Name" });
  const kind = h("select", { "aria-label": "Kind" }, Object.entries(MEAL_KINDS).filter(([k]) => k !== "takeout").map(([k, t]) => h("option", { value: k, selected: r.kind === k }, t)));
  const ing = h("textarea", { rows: 9, "aria-label": "Ingredients" });
  ing.value = r.ingredients.join("\n");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Check the recipe"),
    r.unsure ? h("div", { class: "note" }, "Not sure: " + r.unsure) : null,
    h("label", {}, "Name"), name, h("label", {}, "Kind"), kind,
    h("label", {}, "Ingredients with amounts, one per line"), ing,
    h("p", { class: "sub wrap" }, state.pantry ? "Amounts like \"2 cups flour\" or \"1 box spaghetti\" let making it take them out of the pantry."
      : "Amounts like \"1 lb ground beef\" let the week's shopping add up how much to buy."),
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try {
          const ingredients = ing.value.split("\n").map(x => x.trim()).filter(Boolean);
          let m = await api("/meals", { method: "POST", body: { name: name.value, kind: kind.value, ingredients } });
          if (JSON.stringify(m.ingredients) !== JSON.stringify(ingredients))           // we already had it: use the card's lines
            m = await api(`/meals/${m.id}`, { method: "PATCH", body: { ingredients, kind: kind.value } });
          toast(`Saved ${m.name} to our meals`); after(m);
        } catch (e) { toast(e.message); } } }, "Save recipe"),
      h("button", { onclick: () => sheet.close() }, "Cancel")));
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
/* Days from today (negative: already past). */
function daysFromToday(day) { return Math.round((new Date(day + "T12:00:00") - new Date(nextDays(1)[0] + "T12:00:00")) / 864e5); }
function dayName(day, i) {
  const d = new Date(day + "T12:00:00");
  return i === 0 ? "Today" : i === 1 ? "Tomorrow" : i === -1 ? "Yesterday" : d.toLocaleDateString([], { weekday: "short" }) + " " + d.getDate();
}
/* Monday to Sunday (YYYY-MM-DD) of the week `offset` weeks from this one. */
const WEEK_BACK = 8, WEEK_AHEAD = 4;
function weekDates(offset) {
  const t = new Date(nextDays(1)[0] + "T12:00:00");
  const mon = new Date(t.getFullYear(), t.getMonth(), t.getDate() - ((t.getDay() + 6) % 7) + offset * 7);
  return [...Array(7)].map((_, k) => { const x = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + k);
    return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`; });
}
/* "Oct 26 – Nov 1", or "Oct 26 – 31" inside one month. */
function weekRange(days) {
  const a = new Date(days[0] + "T12:00:00"), b = new Date(days[6] + "T12:00:00");
  const m = d => d.toLocaleDateString([], { month: "short" });
  const yr = a.getFullYear() !== new Date().getFullYear() ? `, ${a.getFullYear()}` : "";
  return `${m(a)} ${a.getDate()} – ${a.getMonth() === b.getMonth() ? "" : m(b) + " "}${b.getDate()}${yr}`;
}
const weekWord = o => o === 0 ? "This week" : o === 1 ? "Next week" : o === -1 ? "Last week" : o > 0 ? `In ${o} weeks` : `${-o} weeks ago`;
const MEAL_KINDS = { home: "Dinners at home", breakfast_dinner: "Breakfast for dinner", dessert: "Desserts", takeout: "Takeout", side: "Sides" };

function swapLines(d) {
  const skip = d.swaps.filter(s => !s.swap_text).map(s => s.person);
  return [d.swaps.filter(s => s.swap_text).map(s => h("span", { class: "sub" }, `${s.person}: ${s.swap_text}`)),
    (d.day_swaps || []).map(s => h("span", { class: "sub" }, `${s.person}: ${s.instead} (this night)`)),
    skip.length ? h("span", { class: "sub warn" }, `${skip.join(" & ")}: nothing planned for them yet`) : null];
}

async function renderDinner() {
  const view = $("#view");
  const todayStr = nextDays(1)[0];
  state.weekOffset = Math.max(-WEEK_BACK, Math.min(WEEK_AHEAD, state.weekOffset || 0));      // the week on show: 0 is this one
  const days = weekDates(state.weekOffset);
  let W = null, Wk = null;                           // W: tonight and what needs a reply; Wk: the week on show
  try {
    [Wk, W] = await Promise.all([api("/plan?days=" + days.join(",")), days.includes(todayStr) ? null : api("/plan?days=" + todayStr)]);
    W = W || Wk;
  } catch (e) { toast(e.message); }
  const moods = [["quicker", "Something quicker"], ["different", "Something different"], ["low_energy", "We're out of energy"]];
  const today = W && W.days.find(d => d.day === todayStr);
  const review = W && W.to_review && W.to_review.day !== todayStr ? W.to_review : null;      // tonight's shows on its own card
  const done = today && today.made;                   // dinner's settled: no "want something else?" any more
  fill(view, h("div", { class: "row" }, h("h1", { class: "grow" }, "Dinner"),
      h("button", { class: "header-btn", onclick: mealsSheet }, bookIcon(), "Meals & family")),
    review ? reviewCard(review) : null,
    W && W.to_rate && !review && store.get("rateskip", "") !== W.to_rate.day + ":" + W.to_rate.meal_id ? ratePrompt(W.to_rate) : null,
    today && today.plan ? tonightCard(today) : null,
    W && W.learned_swaps && W.learned_swaps[0] ? swapRuleCard(W.learned_swaps[0]) : null,
    await reminderOffer(),
    done ? null : h("div", { class: "ideas" },
      h("h2", {}, today && today.plan ? "Want something else tonight?" : "Need an idea for tonight?"),
      dinner.ideas.length ? null : h("button", { class: "btn" + (today && today.plan ? "" : " primary"), style: "width:100%", disabled: dinner.loading, onclick: () => askDinner("normal") },
        dinner.loading ? [h("span", { class: "spinner" }), "Thinking…"] : "Give me ideas"),
      dinner.error ? h("p", { class: "muted" }, "Couldn't get ideas: " + dinner.error) : null,
      dinner.loading && dinner.ideas.length ? h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Thinking…"]) : null,
      dinner.note ? h("p", { class: "muted" }, dinner.note) : null,
      dinner.ideas.map(ideaCard),
      dinner.ideas.length ? h("div", { class: "chips" }, moods.map(([m, label]) => h("button", { class: "chip", disabled: dinner.loading, onclick: () => askDinner(m) }, label))) : null),
    Wk ? weekCard(Wk, days) : null,
    h("button", { class: "quiet-btn", onclick: madeElseSheet }, "+ We made something else (dessert, baking…)"));
  if (state.mealsOpen) mealsSheet();                   // a change made in the Meals & family sheet: show it fresh
  if (state.openCheckin && today) {                    // opened from the evening reminder
    state.openCheckin = false;
    if (today.made) checkinSheet(today.cook_id);
    else if (today.plan && today.plan.kind === "meal") didYouMakeIt(today);
  }
}

/* Our meals, the family and its rules, and this phone's reminder: things set up once, kept off the main screen. */
async function mealsSheet() {
  const sheet = $("#sheet");
  state.mealsOpen = true;
  const family = await familySection(), reminder = await reminderCard();
  fill(sheet, h("div", { class: "row" }, h("h2", { class: "grow", style: "margin:0" }, "Meals & family"),
      closeBtn(() => { state.mealsOpen = false; sheet.close(); })),
    family,
    state.pantry ? null : h("button", { class: "action-row card", onclick: () => kitchenSheet(mealsSheet) },
      h("span", { class: "grow" }, "What we keep", h("span", { class: "sub wrap" }, "Always on hand, and extras to use up")), h("span", { class: "chev", "aria-hidden": "true" }, "›")),
    reminder);
  if (!sheet.open) { sheet.showModal(); sheet.addEventListener("close", () => { state.mealsOpen = false; }, { once: true }); }
}

/* Right in the Meals & family list: tap Easy / Medium / Hard, or a star, without opening the meal. Saves at once. The
   stars show the family's rating; a tap adds yours. */
function quickRate(m) {
  const box = h("div", { class: "quick-rate", onclick: ev => ev.stopPropagation() });
  const save = async changes => {
    try { Object.assign(m, await api(`/meals/${m.id}`, { method: "PATCH", body: changes })); draw(); }
    catch (e) { toast(e.message); }
  };
  const draw = () => fill(box,
    m.kind === "takeout" ? null : h("div", { class: "seg", role: "group", "aria-label": `How hard is ${m.name} to make` },
      ["easy", "medium", "hard"].map(e => h("button", { "aria-pressed": String(m.effort === e), onclick: () => m.effort !== e && save({ effort: e }) }, e[0].toUpperCase() + e.slice(1)))),
    h("div", { class: "stars", role: "group", "aria-label": `Rate ${m.name}` },
      [1, 2, 3, 4, 5].map(n => h("button", { "aria-label": `${n} star${n > 1 ? "s" : ""}`, "aria-pressed": String(m.likes != null && n <= Math.round(m.likes)),
        onclick: () => save({ likes: n }) }, "★")),
      h("span", { class: "sub" }, m.likes != null ? m.likes.toFixed(1).replace(/\.0$/, "") : "Unrated")));
  draw();
  return box;
}

/* After editing a meal from the Meals & family sheet, go back to that list (not all the way out). */
function backToMeals() {
  if (state.mealsOpen) mealsSheet(); else { $("#sheet").close(); renderDinner(); }
}

const bookIcon = () => svgIcon('<path d="M5 4.5h9.5a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3z"/><path d="M5 17a3 3 0 0 1 3-3h9.5"/>', "cam-icon small");

/* The reminder's question, as a sheet: yes (check in) or not tonight (8 PM leaves it alone). */
function didYouMakeIt(d) {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, `${d.plan.title} tonight?`),
    h("p", { class: "muted" }, "If you made it, check what it used. If not, it won't be marked made at 8 PM."),
    h("button", { class: "primary", style: "width:100%", onclick: async () => {
      try { const r = await api(`/plan/${d.day}/made`, { method: "POST", body: { by: savedWho() || null } }); checkinSheet(r.cook_id); } catch (e) { toast(e.message); } } }, "Yes, we made it"),
    h("button", { style: "width:100%;margin-top:10px", onclick: async () => {
      try { await api(`/plan/${d.day}/not-made`, { method: "POST" }); toast("OK, not tonight"); sheet.close(); renderDinner(); } catch (e) { toast(e.message); } } }, "Not tonight"),
    h("button", { class: "linkish", style: "display:block;margin:14px auto 0", onclick: () => sheet.close() }, "Ask me later"));
  if (!sheet.open) sheet.showModal();
}

/* The same swap on two nights of one dinner: offer to make it a family rule (or leave it, and not ask again). */
function swapRuleCard(x) {
  return h("div", { class: "card tonight swap-rule" },
    h("div", { class: "tag" }, `${assistant.name} noticed`),
    h("div", { class: "sugg-name" }, `${x.person} has ${x.instead} with ${x.meal}`),
    h("span", { class: "sub wrap" }, `That's ${x.times} nights now. Make it a rule so it's planned for, with ${x.instead} on the shopping list?`),
    h("div", { class: "row", style: "margin-top:12px" },
      h("button", { class: "primary grow", onclick: async () => {
        try { await api("/rules", { method: "POST", body: { person: x.person, keyword: x.keyword, swap_text: x.instead, swap_items: [x.instead] } }); toast("Rule saved"); renderDinner(); } catch (e) { toast(e.message); } } }, "Make it a rule"),
      h("button", { class: "grow", onclick: async () => {
        try { await api("/swap-suggestions/dismiss", { method: "POST", body: { key: x.key } }); renderDinner(); } catch (e) { toast(e.message); } } }, "No thanks")));
}

/* A dinner the 8 PM step marked made by itself, from an earlier day: check it, or say it wasn't made. */
function reviewCard(r) {
  return h("div", { class: "card tonight" },
    h("div", { class: "tag" }, `${dayLabel(r.day)} · marked made at 8 PM`),
    h("div", { class: "sugg-name" }, r.name),
    h("span", { class: "sub" }, "Check what came out of the pantry, or say it wasn't made."),
    h("div", { class: "row", style: "margin-top:12px" },
      h("button", { class: "primary grow", onclick: () => checkinSheet(r.id) }, "Check in"),
      h("button", { class: "grow", onclick: async () => {
        if (!confirm(`${r.name} wasn't made? Everything it took goes back in the pantry.`)) return;
        try { await api(`/cooked/${r.id}/undo`, { method: "POST" }); toast("Put back in the pantry"); renderDinner(); } catch (e) { toast(e.message); } } }, "Not made")));
}

/* ------------------------------------------------- the evening reminder (Web Push) */
function b64bytes(s) {
  const b = atob((s + "=".repeat((4 - s.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(b, c => c.charCodeAt(0));
}
const pushOK = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window && window.isSecureContext;

async function pushState() {
  if (!pushOK()) return { ok: false };
  const reg = await Promise.race([navigator.serviceWorker.ready, new Promise(r => setTimeout(() => r(null), 1500))]);
  if (!reg) return { ok: false };
  const sub = await reg.pushManager.getSubscription().catch(() => null);
  let on = false;
  if (sub) { try { on = (await api("/push/status", { method: "POST", body: { endpoint: sub.endpoint } })).subscribed; } catch { /* offline */ } }
  return { ok: true, reg, sub, on, denied: Notification.permission === "denied" };
}

async function turnRemindersOn() {
  try {
    if (await Notification.requestPermission() !== "granted") { toast("Notifications are blocked for Ollie. Allow them in the phone's settings.", 5000); return; }
    const s = await pushState();
    const { key } = await api("/push/key");
    const sub = s.sub || await s.reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64bytes(key) });
    await api("/push/subscribe", { method: "POST", body: { subscription: sub.toJSON(), who: savedWho() || null } });
    toast("Dinner reminders are on for this phone");
  } catch (e) { toast("Couldn't turn reminders on: " + e.message, 5000); }
  renderDinner();
}

/* Asked once near the top of Dinner until it's on or dismissed (per phone). */
async function reminderOffer() {
  if (store.get("remindNo", false)) return null;
  const s = await pushState();
  if (!s.ok || s.on || s.denied) return null;
  return h("div", { class: "card" },
    h("div", { style: "font-weight:600" }, "Get a dinner reminder?"),
    h("p", { class: "muted", style: "margin:4px 0 10px" }, state.pantry ? `At ${clock(state.remindAt)} on nights with a dinner planned: did you make it? One tap to check in.`
      : `At ${clock(state.remindAt)} on nights with a dinner planned: what's for dinner, and anything to take out of the freezer.`),
    h("div", { class: "row" }, h("button", { class: "primary grow", onclick: turnRemindersOn }, "Turn on"),
      h("button", { class: "grow", onclick: () => { store.set("remindNo", true); renderDinner(); } }, "Not now")));
}

async function reminderCard() {
  const s = await pushState();
  const standalone = (window.matchMedia && matchMedia("(display-mode: standalone)").matches) || navigator.standalone;
  const body = !s.ok ? h("p", { class: "muted" }, standalone ? "This phone can't show reminders." : "Open Ollie from its Home Screen icon to turn reminders on.")
    : s.on ? [h("p", { class: "muted" }, state.pantry ? `On for this phone: ${clock(state.remindAt)} on nights with a dinner planned, unless someone has already checked in.`
        : `On for this phone: ${clock(state.remindAt)} on nights with a dinner planned, with anything to thaw.`),
        h("div", { class: "row" },
          h("button", { class: "grow", onclick: async () => { try { await api("/push/test", { method: "POST", body: { endpoint: s.sub.endpoint } }); toast("Sent. It should pop up in a moment."); } catch (e) { toast(e.message, 5000); } } }, "Send a test"),
          h("button", { class: "grow", onclick: async () => {
            try { await api("/push/unsubscribe", { method: "POST", body: { endpoint: s.sub.endpoint } }); await s.sub.unsubscribe(); toast("Reminders off"); } catch (e) { toast(e.message); }
            renderDinner(); } }, "Turn off"))]
    : s.denied ? h("p", { class: "muted" }, "Notifications are blocked for Ollie. Allow them in the phone's settings, then come back here.")
    : [h("p", { class: "muted" }, state.pantry ? `Off. A ${clock(state.remindAt)} nudge to check in on dinner; if nobody does, it's marked made at 8 PM.`
        : `Off. A ${clock(state.remindAt)} heads-up on nights with a dinner planned: what's for dinner, and anything to thaw.`),
       h("button", { class: "primary", style: "width:100%", onclick: turnRemindersOn }, "Turn on")];
  return h("details", { class: "card" }, h("summary", {}, `Dinner reminder${s.on ? ": on" : ""}`), body);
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
  const made = async () => {
    try { const r = await api(`/plan/${d.day}/made`, { method: "POST", body: { by: savedWho() || null } });
      if (takeout) { toast("Got it. Enjoy!"); renderDinner(); } else checkinSheet(r.cook_id); } catch (e) { toast(e.message); } };
  const undo = async () => {
    if (!confirm(takeout ? `Mark ${p.title} as not ordered after all?` : state.pantry ? `${p.title} wasn't made? What came out of the pantry goes back in.` : `Mark ${p.title} as not made?`)) return;
    try { await api(`/plan/${d.day}/undo-made`, { method: "POST" }); toast("Put back"); renderDinner(); } catch (e) { toast(e.message); } };
  let status;
  if (d.made && d.auto && !d.reviewed && state.pantry) status = [
    h("div", { class: "note", style: "margin-top:10px" }, "Marked made at 8 PM. Check what came out of the pantry."),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "primary grow", onclick: () => checkinSheet(d.cook_id) }, "Check in"),
      h("button", { class: "grow", onclick: undo }, "Not made"))];
  else if (d.made) status = h("div", { class: "row", style: "justify-content:space-between;margin-top:12px" },
    h("span", { class: "loc-title" }, takeout ? "✓ Ordered" : "✓ Made tonight"),
    takeout ? h("button", { class: "linkish", onclick: undo }, "Undo") : h("button", { class: "linkish", onclick: () => checkinSheet(d.cook_id) }, state.pantry ? "Check in" : "How was it?"));
  else if (d.skipped) status = h("div", { class: "row", style: "justify-content:space-between;margin-top:12px" },
    h("span", { class: "muted" }, "Not made tonight"),
    h("button", { class: "linkish", onclick: made }, takeout ? "We ordered it after all" : "We made it after all"));
  else status = [h("button", { class: "primary", style: "width:100%;margin-top:12px", onclick: made }, takeout ? "We're ordering this" : "We're making this"),
    takeout ? null : h("button", { class: "linkish", style: "display:block;margin:10px auto 0", onclick: async () => {
      try { await api(`/plan/${d.day}/not-made`, { method: "POST" }); toast("OK, not tonight"); renderDinner(); } catch (e) { toast(e.message); } } }, "Not making it tonight")];
  return h("div", { class: "card tonight" },
    h("div", { class: "tag" }, (d.made ? "Tonight's dinner" : "Tonight") + (takeout && p.why ? " · " + p.why : "")),
    h("div", { class: "sugg-name" }, p.title),
    sidesLine(d) ? h("span", { class: "sub" }, sidesLine(d)) : null,
    swapLines(d),
    p.note ? h("span", { class: "sub" }, p.note) : null,
    status);
}

function weekCard(W, days) {
  const todayStr = nextDays(1)[0], offset = state.weekOffset || 0;
  const open = days.filter(d => d >= todayStr);        // nights still ahead (today counts): the only ones the buttons plan
  const byDay = Object.fromEntries(W.days.map(d => [d.day, d]));
  const planned = open.filter(d => byDay[d].plan).length;
  const go = async (todo, msg) => {
    state.planBusy = true; renderDinner();
    let ok = false;
    try { const r = await api("/plan/generate", { method: "POST", body: { days, todo }, timeout: 120000 }); ok = true; if (r.note) toast(r.note, 5000); else if (msg) toast(msg); }
    catch (e) { toast(e.message); }
    state.planBusy = false; if (state.tab === "dinner") renderDinner();
    if (ok && todo.length > 1) whatWeNeedSheet(open, `What we need ${weekWord(offset).toLowerCase()}`);   // a new week (or its gaps): show the shopping right away
  };
  const row = d => {
    const p = d.plan, i = daysFromToday(d.day);
    return h("div", { class: "rowx dayrow" + (i < 0 && !p ? " past" : "") + (i === 0 ? " today" : ""), onclick: i < 0 && !p ? null : () => daySheet(d, W, days, i, go) },
      h("div", { class: "daylabel" }, dayName(d.day, i)),
      h("span", { class: "name" }, p ? p.title : h("span", { class: "muted" }, i < 0 ? "Nothing planned" : "Not planned"),
        p && sidesLine(d) ? h("span", { class: "sub" }, sidesLine(d)) : null,
        p ? swapLines(d) : null,
        p && d.made ? h("span", { class: "sub" }, p.kind === "takeout" ? "Ordered" : d.auto && !d.reviewed && state.pantry ? "Made · marked at 8 PM" : "Made") : null,
        p && d.skipped ? h("span", { class: "sub" }, "Not made") : null,
        p && !d.made && !d.skipped && p.kind !== "takeout" && (d.have.length || d.missing.length) ? h("span", { class: "sub" },
          d.missing.length ? `Might need ${listWords(d.missing)}` : "Looks like we have everything") : null,
        p && p.kind === "takeout" && p.why ? h("span", { class: "sub" }, p.why) : null,
        p && p.note ? h("span", { class: "sub" }, p.note) : null),
      i < 0 && !p ? null : h("span", { class: "chev", "aria-hidden": "true" }, "›"));
  };
  // The one button follows the week on show: nothing planned yet -> Plan, some nights empty -> fill them, all planned -> Replan.
  // Nights already made (and days gone by) are never touched.
  const gaps = open.filter(d => !byDay[d].plan);
  const redo = open.filter(d => byDay[d].plan && !byDay[d].made);
  const replan = () => { if (confirm(`Replan ${redo.length === 1 ? "this night" : `these ${redo.length} nights`}? Every night, including the ones you picked, gets a new idea.${open.length > redo.length ? " Nights already made are left alone." : ""}`))
    go(redo, "New plan ready"); };
  const clearWeek = async () => {
    const kept = W.days.some(d => d.plan && !redo.includes(d.day)) ? " Nights already made, and days gone by, stay." : "";
    if (!confirm(`Clear the plan for ${weekRange(days)}? ${redo.length === 1 ? "That night goes" : `The ${redo.length} nights go`} back to empty.${kept}`)) return;
    try { await api("/plan/clear", { method: "POST", body: { days: redo } }); toast("Week cleared"); } catch (e) { toast(e.message); }
    renderDinner();
  };
  let main = null;
  if (open.length && !state.planBusy) {
    if (!planned) main = h("button", { class: "primary big", style: "min-height:72px;padding:16px;margin:10px 0", onclick: () => go(open, "Here's the week. Tap a day to change it.") },
      open.length === 1 ? "Plan the day" : open.length < 7 ? "Plan the rest of the week" : "Plan the week");
    else if (gaps.length) main = h("button", { class: "plan-gaps", onclick: () => go(gaps, `Planned ${gaps.length} night${gaps.length > 1 ? "s" : ""}. Tap a day to change it.`) },
      sparkIcon(), gaps.length === 1 ? "Plan the empty day" : `Plan the ${gaps.length} empty days`);
    else if (redo.length) main = h("button", { class: "plan-gaps replan-main", onclick: replan }, sparkIcon(), "Replan the week");
  }
  // Moving between weeks: arrows, or a swipe sideways across the card.
  const move = by => { const n = Math.max(-WEEK_BACK, Math.min(WEEK_AHEAD, offset + by)); if (n === offset || state.planBusy) return;
    state.weekOffset = n; state.slide = by; renderDinner(); };
  const arrow = (by, label, glyph) => h("button", { class: "week-arrow", "aria-label": label, disabled: offset + by < -WEEK_BACK || offset + by > WEEK_AHEAD, onclick: () => move(by) }, glyph);
  const card = h("div", { class: "card weekcard" + (state.slide ? (state.slide > 0 ? " slide-from-right" : " slide-from-left") : "") },
    h("div", { class: "week-head" }, arrow(-1, "Previous week", "‹"),
      h("div", { class: "week-title" }, h("span", { class: "week-word" }, weekWord(offset)), h("span", { class: "week-dates" }, weekRange(days))),
      arrow(1, "Next week", "›")),
    offset ? h("button", { class: "linkish week-back", onclick: () => { state.weekOffset = 0; state.slide = -Math.sign(offset); renderDinner(); } }, "Back to this week") : null,
    main,
    W.use_up && W.use_up.length ? h("div", { class: "chips use-up" }, h("span", { class: "sub" }, "Using up:"),
      W.use_up.map(u => h("span", { class: "chip static" }, u.name, h("button", { class: "x", "aria-label": "Done using up " + u.name, onclick: async () => {
        try { await api("/kitchen/use-up?name=" + encodeURIComponent(u.name), { method: "DELETE" }); renderDinner(); } catch (e) { toast(e.message); } } }, "✕")))) : null,
    state.planBusy ? h("p", { class: "muted" }, h("span", { class: "spinner" }), "Planning… this takes a few seconds.") : null,
    W.days.map(row),
    W.warnings.map(w => h("p", { class: "sub warn", style: "margin:8px 0 0" }, w)),
    planned ? h("button", { class: "needs-btn", onclick: () => whatWeNeedSheet(open, `What we need ${weekWord(offset).toLowerCase()}`) },
      cartIcon(), h("span", { class: "grow" }, "What we need " + weekWord(offset).toLowerCase()), h("span", { class: "chev", "aria-hidden": "true" }, "›")) : null,
    planned && gaps.length && redo.length && !state.planBusy ? h("button", { class: "linkish replan", onclick: replan }, "Replan the whole week") : null,
    redo.length && !state.planBusy ? h("button", { class: "linkish danger-link clear-week", onclick: clearWeek }, "Clear the week") : null);
  state.slide = 0;
  let t0 = null;
  card.addEventListener("touchstart", e => { t0 = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null; }, { passive: true });
  card.addEventListener("touchend", e => {
    if (!t0) return;
    const dx = e.changedTouches[0].clientX - t0.x, dy = e.changedTouches[0].clientY - t0.y; t0 = null;
    if (Math.abs(dx) > 60 && Math.abs(dx) > 1.6 * Math.abs(dy)) move(dx < 0 ? 1 : -1);
  }, { passive: true });
  return card;
}

const sparkIcon = () => svgIcon('<path d="M12 3.5l1.9 5.1 5.1 1.9-5.1 1.9L12 17.5l-1.9-5.1L5 10.5l5.1-1.9z"/><path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>', "spark-icon");

const cartIcon = () => svgIcon('<path d="M3 4h2.2l2.3 11h10.2L20 7.5H6.2"/><circle cx="9" cy="19" r="1.4"/><circle cx="16.5" cy="19" r="1.4"/>', "ask-icon");

/* What the planned dinners call for, as a checklist with the week's amounts added up: "Probably need to buy" (ticked)
   and "Probably have" (not ticked, with why: always on hand, using it up, bought lately). It's a guess, so nothing goes
   on the shopping list until someone taps Add. */
function haveWhy(e) {
  if (e.why === "bought") return "Bought " + (e.day === nextDays(1)[0] ? "today" : new Date(e.day + "T12:00:00").toLocaleDateString([], { weekday: "short" }));
  return { always: "Always have", use_up: "Using up", said: "We have it", pantry: "In the pantry" }[e.why] || null;
}
async function whatWeNeedSheet(days, title, sub) {
  const sheet = $("#sheet");
  if (!sheet.open) { fill(sheet, h("p", { class: "muted" }, h("span", { class: "spinner" }), "Loading…")); sheet.showModal(); }
  let items;
  try { items = (await api("/plan/needs?days=" + days.join(","))).items; } catch (e) { toast(e.message); sheet.close(); return; }
  const picked = new Set(items.filter(e => e.missing && !e.on_list).map(e => e.key));
  const addBtn = h("button", { class: "primary", style: "width:100%" });
  const drawBtn = () => { addBtn.textContent = picked.size ? `Add ${picked.size} to the shopping list` : "Nothing ticked"; addBtn.disabled = !picked.size; };
  const subLine = e => h("span", { class: "sub" }, [e.amount, e.for].filter(Boolean).join(" · "));
  const row = e => e.on_list
    ? h("div", { class: "rowx need-row" }, h("span", { class: "check-done", "aria-hidden": "true" }, "✓"),
        h("span", { class: "name" }, e.name, subLine(e)), h("span", { class: "pill" }, "On the list"))
    : h("label", { class: "rowx need-row" },
        h("input", { type: "checkbox", checked: picked.has(e.key), "aria-label": "Add " + e.name,
          onchange: ev => { ev.target.checked ? picked.add(e.key) : picked.delete(e.key); drawBtn(); } }),
        h("span", { class: "name" }, e.name, subLine(e)), !e.missing && haveWhy(e) ? h("span", { class: "pill" }, haveWhy(e)) : null);
  const buy = items.filter(e => e.missing), have = items.filter(e => !e.missing);
  addBtn.onclick = async () => {
    try {
      const r = await api("/plan/needs/add", { method: "POST", body: { days, names: items.filter(e => picked.has(e.key)).map(e => e.name) } });
      toast(r.added ? `Added ${r.added} to the shopping list` : "Already on the list"); sheet.close(); if (state.tab === "dinner") renderDinner();
    } catch (e) { toast(e.message); }
  };
  drawBtn();
  fill(sheet, h("h2", { style: "margin:0" }, title),
    h("p", { class: "sub wrap", style: "margin:4px 0 8px" }, sub || (state.pantry ? "Based on what the pantry shows, so check the cupboard. Tick what to buy."
      : "Untick anything we already have. The rest goes on the shopping list.")),
    items.length ? [
      buy.length ? [h("div", { class: "sec-title", style: "margin-top:8px" }, "Probably need to buy"), buy.map(row)] : null,
      have.length ? [h("div", { class: "sec-title", style: "margin-top:14px" }, "Probably have"), have.map(row)] : null]
      : h("p", { class: "muted" }, "These dinners don't list any ingredients yet."),
    state.pantry ? null : h("button", { class: "action-row", style: "margin-top:12px", onclick: () => kitchenSheet(() => whatWeNeedSheet(days, title, sub)) },
      h("span", { class: "grow" }, "Things we always have", h("span", { class: "sub wrap" }, "Never suggested as something to buy")), h("span", { class: "chev", "aria-hidden": "true" }, "›")),
    h("div", { class: "sheet-actions" }, items.some(e => !e.on_list) ? addBtn : null,
      h("button", { style: "width:100%", onclick: () => sheet.close() }, items.some(e => !e.on_list) ? "Not now" : "Done")));
}

/* What we keep (pantry tracking off): things always on hand, and extras to use up this week. back() returns to the
   sheet it was opened from. */
async function kitchenSheet(back) {
  const sheet = $("#sheet");
  let K;
  try { K = await api("/kitchen"); } catch (e) { toast(e.message); return; }
  const again = () => kitchenSheet(back);
  const call = async (path, opts) => { try { await api(path, opts); again(); } catch (e) { toast(e.message); } };
  const field = (ph, label, path) => {
    const input = h("input", { type: "text", placeholder: ph, "aria-label": label, enterkeyhint: "done", onkeydown: ev => { if (ev.key === "Enter") add(); } });
    const add = () => { const name = input.value.trim(); if (name) call(path, { method: "POST", body: { name } }); };
    return h("div", { class: "row", style: "margin-top:8px" }, h("div", { class: "grow" }, input), h("button", { class: "primary", onclick: add }, "Add"));
  };
  const chip = (name, path) => h("span", { class: "chip static" }, name,
    h("button", { class: "x", "aria-label": "Remove " + name, onclick: () => call(path + "?name=" + encodeURIComponent(name), { method: "DELETE" }) }, "✕"));
  const ideas = ["Rice", "Pasta", "Eggs", "Milk", "Bread", "Butter", "Cheese", "Onions", "Garlic", "Potatoes"]
    .filter(n => !K.on_hand.some(x => x.toLowerCase() === n.toLowerCase()));
  fill(sheet, h("div", { class: "row" }, back ? h("button", { class: "back-link", onclick: back }, "‹ Back") : null,
      h("h2", { class: "grow", style: "margin:0" + (back ? ";text-align:center" : "") }, "What we keep"),
      back ? null : closeBtn(() => sheet.close())),
    h("div", { class: "sec-title", style: "margin-top:12px" }, "Always on hand"),
    h("p", { class: "sub wrap", style: "margin:2px 0 6px" }, "Never suggested as something to buy. Spices, oil and the like are already left out."),
    h("div", { class: "chips" }, K.on_hand.length ? K.on_hand.map(n => chip(n, "/kitchen/on-hand")) : h("span", { class: "sub" }, "Nothing yet.")),
    field("e.g. Rice", "Always on hand", "/kitchen/on-hand"),
    ideas.length ? h("div", { class: "chips", style: "margin-top:6px" }, ideas.map(n => h("button", { class: "chip small", onclick: () => call("/kitchen/on-hand", { method: "POST", body: { name: n } }) }, "+ " + n))) : null,
    h("div", { class: "sec-title", style: "margin-top:18px" }, "Use up this week"),
    h("p", { class: "sub wrap", style: "margin:2px 0 6px" }, `Extra food to use first. ${assistant.name} plans around it for a week.`),
    h("div", { class: "chips" }, K.use_up.length ? K.use_up.map(u => chip(u.name, "/kitchen/use-up")) : h("span", { class: "sub" }, "Nothing right now.")),
    field("e.g. Ground beef", "Use up this week", "/kitchen/use-up"),
    K.bought.length ? [h("div", { class: "sec-title", style: "margin-top:18px" }, "Bought lately"),
      h("p", { class: "sub wrap", style: "margin:2px 0 6px" }, "Ticked off the list in the last few days, so probably still here."),
      h("p", { class: "sub wrap" }, K.bought.map(b => b.name).join(", "))] : null);
  if (!sheet.open) sheet.showModal();
}

const sidesLine = d => d.sides && d.sides.length ? "with " + d.sides.map(x => x.name.toLowerCase()).join(" and ") : null;
const SIDE_STATUS = { pantry: "In the pantry", have: "We have it", likely: "Probably have", buy: "Need to buy" };

/* "Someone's having something else tonight": the ones set for this night (✕ takes one off) and a button to add one.
   The same swap on two nights of the same dinner is offered on the Dinner screen as a rule. */
function swapsBlock(d, W, days, i, go) {
  const again = r => daySheet(r, W, days, i, go);
  return h("div", { class: "swaps" },
    (d.day_swaps || []).map(s => h("div", { class: "rowx side-row" },
      h("span", { class: "name" }, `${s.person} has ${s.instead}`, h("span", { class: "sub" }, "Just this night")),
      h("button", { class: "reg-x", "aria-label": `Take off ${s.person}'s swap`, onclick: async () => {
        try { again(await api(`/plan/${d.day}/swaps?person=${encodeURIComponent(s.person)}`, { method: "DELETE" })); } catch (e) { toast(e.message); } } }, "✕"))),
    h("button", { class: "side-more", style: "width:100%;margin-top:4px", onclick: () => swapSheet(d, W, days, i, go) }, "Someone's having something else…"));
}

async function swapSheet(d, W, days, i, go) {
  const sheet = $("#sheet");
  let people = [];
  try { people = (await api("/family")).people.map(p => p.name); } catch { /* the sheet still opens */ }
  let who = "";                                          // nobody picked yet: a swap is almost never the phone owner's
  const what = h("input", { type: "text", placeholder: "e.g. Chicken nuggets", "aria-label": "What they're having", enterkeyhint: "done", autocomplete: "off" });
  const chips = h("div", { class: "chips" });
  const drawChips = () => fill(chips, people.map(n => h("button", { class: "chip", "aria-pressed": String(n === who), onclick: () => { who = n; drawChips(); what.focus(); } }, n)));
  const back = r => daySheet(r || d, W, days, i, go);
  const save = async () => {
    if (!who || !what.value.trim()) { toast("Pick who and say what they're having"); return; }
    try { back(await api(`/plan/${d.day}/swaps`, { method: "POST", body: { person: who, instead: what.value.trim() } })); } catch (e) { toast(e.message); }
  };
  what.onkeydown = ev => { if (ev.key === "Enter") save(); };
  drawChips();
  fill(sheet, h("div", { class: "row" }, h("button", { class: "back-link", onclick: () => back() }, "‹ Back"), h("h2", { class: "grow", style: "margin:0;text-align:center" }, "Having something else")),
    h("p", { class: "sub wrap", style: "margin:2px 0 8px" }, `With ${d.plan.title} · ${dayName(d.day, i)}. If it keeps happening, ${assistant.name} offers to make it a rule.`),
    h("label", {}, "Who"), chips, h("label", {}, "What they're having"), what,
    h("button", { class: "primary", style: "width:100%;margin-top:14px", onclick: save }, "Save"));
  if (!sheet.open) sheet.showModal();
}

/* Sides on a day: what's planned (the usual ones Ollie added by itself say so), one-tap ideas, or pick from the list.
   Every side picked by hand teaches Ollie what goes with this meal. */
function sidesBlock(d, W, days, i, go) {
  const again = r => daySheet(r, W, days, i, go);
  const call = async (path, opts) => { try { again(await api(`/plan/${d.day}/${path}`, opts)); } catch (e) { toast(e.message); } };
  const ideas = d.side_ideas || [];
  return h("div", { class: "sides" },
    h("div", { class: "sec-title" }, "Sides"),
    d.sides.length ? d.sides.map(sd => h("div", { class: "rowx side-row" },
      h("span", { class: "name" }, sd.name, h("span", { class: "sub" }, (sd.usual ? `Usual with ${d.plan.title} · ` : sd.auto ? "Suggested · " : "") + SIDE_STATUS[sd.status])),
      h("button", { class: "reg-x", "aria-label": "Take off " + sd.name, onclick: () => call(`sides?name=${encodeURIComponent(sd.name)}`, { method: "DELETE" }) }, "✕")))
      : h("p", { class: "sub wrap", style: "margin:2px 0 6px" }, d.plan.meal_id ? `No side yet. Pick one and ${assistant.name} learns what goes with ${d.plan.title}.` : "No side yet."),
    ideas.length ? h("div", { class: "chips side-ideas" }, ideas.map(n => h("button", { class: "chip small", "aria-label": "Add " + n,
      onclick: () => call("sides", { method: "POST", body: { name: n } }) }, "+ " + n))) : null,
    h("button", { class: "side-more", style: "width:100%", onclick: () => sideSheet(d, W, days, i, go) }, "More sides…"));
}

/* Pick a side: tap one from the pantry, or type one that isn't listed and say whether we have it. */
async function sideSheet(d, W, days, i, go) {
  const sheet = $("#sheet");
  let options = [], haveSet = new Set();
  let ourSet = new Set();
  try { const r = await api("/plan/side-options"); options = r.options; haveSet = new Set((r.have || []).map(x => x.toLowerCase())); ourSet = new Set((r.ours || []).map(x => x.toLowerCase())); } catch { /* typing still works */ }
  const keep = h("input", { type: "checkbox", id: "keepside", checked: true });
  const input = h("input", { type: "text", placeholder: state.pantry ? "Search the pantry or type a side" : "Search or type a side", "aria-label": "Side", autocomplete: "off", enterkeyhint: "search" });
  const results = h("div", {}), typed = h("div", {});
  const back = r => daySheet(r || d, W, days, i, go);
  const add = async (name, have, save = false) => {
    try { back(await api(`/plan/${d.day}/sides`, { method: "POST", body: { name, have, save } })); } catch (e) { toast(e.message); }
  };
  const taken = new Set(d.sides.map(x => x.name.toLowerCase()));
  const draw = () => {
    const q = input.value.trim().toLowerCase();
    const shown = options.filter(o => !taken.has(o.toLowerCase()) && (!q || o.toLowerCase().includes(q)));
    const pick = o => h("button", { class: "action-row", onclick: () => add(o, false) }, h("span", { class: "grow" }, o), h("span", { class: "chev", "aria-hidden": "true" }, "+"));
    const ours = shown.filter(o => ourSet.has(o.toLowerCase())), rest = shown.filter(o => !ourSet.has(o.toLowerCase()));
    const mine = rest.filter(o => haveSet.has(o.toLowerCase())), usual = rest.filter(o => !haveSet.has(o.toLowerCase()));
    const sec = (title, list, n) => list.length ? [h("div", { class: "sec-title", style: "margin-top:12px" }, title), list.slice(0, n).map(pick)] : null;
    fill(results, sec("Our sides", ours, 30), state.pantry ? sec(q ? "In the pantry" : "From the pantry", rest, 40)
      : [sec("We probably have", mine, 20), sec("Other ideas", usual, 30)]);
    const exact = options.some(o => o.toLowerCase() === q);
    fill(typed, q && !exact ? h("div", { class: "card", style: "margin-top:12px" },
      h("div", { style: "font-weight:600" }, `Not listed? Add “${input.value.trim()}”`),
      h("p", { class: "sub wrap", style: "margin:2px 0 10px" }, "Is it something we already have?"),
      h("div", { class: "row side-choice" },
        h("button", { class: "primary grow", onclick: () => add(input.value.trim(), true, keep.checked) }, "We have it"),
        h("button", { class: "grow", onclick: () => add(input.value.trim(), false, keep.checked) }, "Need to buy")),
      h("label", { class: "rowx", style: "border:0;margin-top:6px" }, keep, h("span", { class: "name" }, "Save it to our sides"))) : null);
  };
  input.addEventListener("input", draw); draw();
  fill(sheet, h("div", { class: "row" }, h("button", { class: "back-link", onclick: () => back() }, "‹ Back"), h("h2", { class: "grow", style: "margin:0;text-align:center" }, "Add a side")),
    h("p", { class: "sub wrap", style: "margin:2px 0 8px" }, `For ${d.plan.title} · ${dayName(d.day, i)}`),
    input, results, typed);
  if (!sheet.open) sheet.showModal();
}

/* "lettuce, sour cream" / "lettuce, sour cream and 2 more" (the list line names, without amounts) */
function listWords(names) {
  const plain = names.map(n => n.replace(/^[\d½¼¾\/.\s]+(?:(?:fl\.?\s*)?oz|lbs?|pounds?|cups?|cans?|jars?|box(?:es)?|bags?|packages?)?\.?\s+(?:of\s+)?/i, ""));
  return plain.length > 3 ? `${plain.slice(0, 2).join(", ")} and ${plain.length - 2} more` : plain.join(", ");
}

/* One night, in three clear parts: what's planned (with its sides and note), how to change it (Let Ollie pick, choose
   from our meals or type your own, something easier), then the rest (shopping, made, clear). An empty night opens
   straight on the choices. */
async function daySheet(d, W, days, i, go) {
  if (d.made && d.plan) return checkinSheet(d.cook_id, { d, W, days, i, go });       // made: the check-in, not planning buttons
  const sheet = $("#sheet");
  const p = d.plan;
  const again = r => daySheet(r, W, days, i, go);
  const close = () => { sheet.close(); };
  const action = (label, sub, onclick, cls = "") => h("button", { class: "action-row " + cls, onclick },
    h("span", { class: "grow" }, label, sub ? h("span", { class: "sub wrap" }, sub) : null), h("span", { class: "chev", "aria-hidden": "true" }, "›"));
  // Let Ollie pick: the idea shows right here with "Use it" / "Pick another"; nothing changes until "Use it". Asking
  // again never brings back an idea already turned down for this night.
  state.tried = state.tried || {};
  const ollieArea = h("div", { class: "ollie-area" });
  const ollieBtn = h("button", { class: "ollie-pick" + (p ? "" : " first"), onclick: () => askOllie() },
    sparkIcon(), p ? `Let ${assistant.name} pick another` : `Let ${assistant.name} pick`);
  const showButton = () => fill(ollieArea, ollieBtn);
  const askOllie = async () => {
    const tried = state.tried[d.day] = [...new Set([...(state.tried[d.day] || []), ...(p && p.kind !== "takeout" ? [p.title] : [])])];
    fill(ollieArea, h("div", { class: "card ollie-card" }, h("p", { class: "muted", style: "margin:0" }, h("span", { class: "spinner" }), `${assistant.name} is thinking…`)));
    let r;
    try { r = await api(`/plan/${d.day}/suggest`, { method: "POST", body: { days, avoid: tried }, timeout: 120000 }); }
    catch (e) { toast(e.message); showButton(); return; }
    const sg = r.suggestion;
    if (!sg) {
      fill(ollieArea, h("div", { class: "card ollie-card" }, h("p", { class: "muted", style: "margin:0 0 8px" }, "Nothing else fits right now."),
        h("button", { style: "width:100%", onclick: () => { state.tried[d.day] = []; askOllie(); } }, "Start over")));
      return;
    }
    const use = async () => {
      const body = sg.meal_id ? { meal_id: sg.meal_id, why: sg.why || null } : { title: sg.title, kind: sg.kind, why: sg.why || null };
      try {
        const v = await api(`/plan/${d.day}`, { method: "PUT", body: { ...body, note: p?.note ?? null } });
        toast(`${dayName(d.day, i)}: ${sg.title}`); await again(v); sheet.scrollTop = 0;
      } catch (e) { toast(e.message); }
    };
    fill(ollieArea, h("div", { class: "card ollie-card" },
      h("div", { class: "tag" }, `${assistant.name} suggests`),
      h("div", { class: "sugg-name" }, sg.title),
      [sg.style, sg.effort ? sg.effort[0].toUpperCase() + sg.effort.slice(1) : null, sg.likes != null ? "★ " + sg.likes : null].some(Boolean)
        ? h("span", { class: "sub" }, [sg.style, sg.effort ? sg.effort[0].toUpperCase() + sg.effort.slice(1) : null, sg.likes != null ? "★ " + sg.likes : null].filter(Boolean).join(" · ")) : null,
      sg.why ? h("p", { class: "sub wrap", style: "margin:6px 0 0" }, sg.why) : null,
      r.note ? h("p", { class: "sub wrap", style: "margin:6px 0 0" }, r.note) : null,
      h("div", { class: "row", style: "margin-top:12px" },
        h("button", { class: "primary grow", onclick: use }, "Use it"),
        h("button", { class: "grow", onclick: () => { tried.push(sg.title); if (sg.meal_id) api(`/meals/${sg.meal_id}/pass`, { method: "POST" }).catch(() => {}); askOllie(); } }, "Pick another")),
      p ? h("button", { class: "linkish", style: "display:block;margin:12px auto 0", onclick: showButton }, `Keep ${p.title}`) : null));
    try { ollieArea.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch { /* old browsers: it's still on screen */ }
  };
  showButton();
  const setMeal = async (body, name) => {
    try {
      const r = await api(`/plan/${d.day}`, { method: "PUT", body: { ...body, note: p?.note ?? null } });
      toast(`${dayName(d.day, i)}: ${name}`); again(r);
    } catch (e) { toast(e.message); }
  };
  let meals = [];
  try { meals = (await api("/meals")).meals; } catch { /* typing your own still works */ }
  // The title takes the sheet's first focus, so Done doesn't open with a focus ring around it.
  const head = h("div", { class: "row" }, h("h2", { class: "grow", style: "margin:0;outline:none", tabindex: "-1", autofocus: true }, dayName(d.day, i)),
    closeBtn(close));
  if (!p) {
    fill(sheet, head, h("p", { class: "sub wrap", style: "margin:2px 0 12px" }, "Nothing planned yet."),
      ollieArea,
      h("div", { class: "sec-title", style: "margin-top:16px" }, "Or choose it yourself"),
      mealPicker(meals, setMeal),
      sheetFoot("Cancel", "Nothing is planned yet", close));
  } else {
    const takeout = p.kind === "takeout";
    const m = meals.find(x => x.id === p.meal_id);
    const note = h("input", { type: "text", value: p.note ?? "", placeholder: "Add a note (optional)", "aria-label": "Note",
      enterkeyhint: "done", onkeydown: ev => { if (ev.key === "Enter") ev.target.blur(); },
      onchange: async ev => { try { await api(`/plan/${d.day}/note`, { method: "PATCH", body: { note: ev.target.value || null } }); toast("Note saved"); } catch (e) { toast(e.message); } } });
    fill(sheet, head,
      h("div", { class: "card plan-card" },
        h("div", { class: "tag" }, takeout ? "Takeout" + (p.why ? " · " + p.why : "") : "Dinner"),
        h("div", { class: "sugg-name" }, p.title),
        [m && m.effort ? m.effort[0].toUpperCase() + m.effort.slice(1) + " to make" : null, m && m.likes != null ? "★ " + m.likes : null].some(Boolean)
          ? h("span", { class: "sub" }, [m && m.effort ? m.effort[0].toUpperCase() + m.effort.slice(1) + " to make" : null, m && m.likes != null ? "★ " + m.likes : null].filter(Boolean).join(" · ")) : null,
        !takeout && p.why ? h("span", { class: "sub wrap" }, `Why ${assistant.name} picked it: ${p.why}`) : null,
        swapLines(d),
        swapsBlock(d, W, days, i, go),
        takeout ? null : sidesBlock(d, W, days, i, go),
        note),
      h("div", { class: "sec-title", style: "margin-top:16px" }, "Change it"),
      ollieArea,
      action("Choose from our meals", "Or type your own", () => pickSheet(d, W, days, i, go, meals)),
      takeout ? null : action("Something easier", state.pantry ? "Easier meals we have everything for" : "Easier meals from our list", () => easierSheet(d, i, W, days, go)),
      !takeout && (d.have.length || d.missing.length) || (p.kind === "meal" && i === 0) ? h("div", { class: "sec-title", style: "margin-top:16px" }, "More") : null,
      !takeout && (d.have.length || d.missing.length) ? action("Shopping for this dinner", d.missing.length ? `Might need ${listWords(d.missing)}` : "Looks like we have everything",
        () => whatWeNeedSheet([d.day], `${p.title} · ${dayName(d.day, i)}`)) : null,
      p.kind === "meal" && i === 0 ? action("We made it", d.skipped ? "Marked not made, so 8 PM leaves it alone"
        : state.pantry ? "Takes the ingredients out. Done by itself at 8 PM otherwise." : "For the meal history. Done by itself at 8 PM otherwise.", async () => {
        try { const r = await api(`/plan/${d.day}/made`, { method: "POST", body: { by: savedWho() || null } }); checkinSheet(r.cook_id, { d: r.day, W, days, i, go }); } catch (e) { toast(e.message); } }) : null,
      h("button", { class: "linkish danger-link", onclick: async () => {
        if (!confirm(`Take ${p.title} off ${dayName(d.day, i)}?`)) return;
        try { await api(`/plan/${d.day}`, { method: "DELETE" }); toast("Cleared"); again({ ...d, plan: null, sides: [], have: [], missing: [], swaps: [] }); } catch (e) { toast(e.message); } } },
        "Clear this night"),
      sheetFoot("Done", "Changes are saved as you make them", close));
  }
  if (!sheet.open) { sheet.showModal(); sheet.addEventListener("close", () => { if (state.tab === "dinner") renderDinner(); }, { once: true }); }
}

/* The bar at the bottom of the night's sheet, always in reach: a clear way out (changes are already saved). */
const sheetFoot = (label, note, onclick) => h("div", { class: "sheet-foot" },
  h("button", { class: label === "Done" ? "primary" : "", style: "width:100%", onclick }, label), h("span", { class: "sub" }, note));

/* "Choose from our meals": the searchable list in its own sheet, back to the night when one is picked. */
function pickSheet(d, W, days, i, go, meals) {
  const sheet = $("#sheet");
  fill(sheet, h("div", { class: "row" }, h("button", { class: "back-link", onclick: () => daySheet(d, W, days, i, go) }, "‹ Back"),
      h("h2", { class: "grow", style: "margin:0;text-align:center" }, "Choose dinner"), h("span", { style: "width:64px" })),
    h("p", { class: "sub wrap", style: "margin:2px 0 10px;text-align:center" }, `${dayName(d.day, i)}${d.plan ? " · now " + d.plan.title : ""}`),
    mealPicker(meals, async (body, name) => {
      try { const r = await api(`/plan/${d.day}`, { method: "PUT", body: { ...body, note: d.plan?.note ?? null } }); toast(`${dayName(d.day, i)}: ${name}`); daySheet(r, W, days, i, go); }
      catch (e) { toast(e.message); } }));
  setTimeout(() => sheet.querySelector(".picker-box")?.focus(), 50);
}

/* Search our meals (grouped, tap one), or type your own: "Use “Leftovers”", optionally saved to our meals.
   onPick(body for PUT /plan/{day}, name). Typing only redraws the results, so the box keeps the keyboard. */
function mealPicker(meals, onPick) {
  const dinners = meals.filter(m => m.kind !== "dessert" && m.kind !== "side");
  const box = h("input", { type: "text", class: "picker-box", placeholder: "Search or type your own", "aria-label": "Search our meals or type your own",
    autocomplete: "off", enterkeyhint: "done" });
  const list = h("div", { class: "meal-list picker" }), custom = h("div", {});
  const keep = h("input", { type: "checkbox", id: "keepmeal" });
  const keepIng = h("textarea", { rows: 3, placeholder: "Main ingredients, one per line (optional)", hidden: true, "aria-label": "Main ingredients" });
  keep.onchange = () => { keepIng.hidden = !keep.checked; };
  const useTyped = async () => {
    const title = box.value.trim(); if (!title) return;
    if (!keep.checked) return onPick({ title, kind: "custom" }, title);
    try {
      const nm = await api("/meals", { method: "POST", body: { name: title, kind: "home", ingredients: keepIng.value.split(/\n|,/).map(x => x.trim()).filter(Boolean) } });
      onPick({ meal_id: nm.id }, nm.name);
    } catch (e) { toast(e.message); }
  };
  const draw = () => {
    const q = box.value.trim().toLowerCase();
    const groups = Object.entries(MEAL_KINDS).filter(([k]) => k !== "dessert")
      .map(([k, label]) => [label, dinners.filter(m => m.kind === k && (!q || m.name.toLowerCase().includes(q)))]).filter(([, g]) => g.length);
    list.hidden = !groups.length;
    fill(list, groups.map(([label, g]) => [h("div", { class: "pick-head" }, label),
      g.map(m => h("button", { type: "button", class: "meal-pick", onclick: () => onPick({ meal_id: m.id }, m.name) },
        h("span", { class: "grow" }, m.name), h("span", { class: "sub" }, [m.effort, m.likes != null ? "★ " + m.likes : null].filter(Boolean).join(" · "))))]));
    const exact = dinners.some(m => m.name.toLowerCase() === q);
    fill(custom, q && !exact ? h("div", { class: "card typed-meal" },
      h("button", { class: "primary", style: "width:100%", onclick: useTyped }, `Use “${box.value.trim()}”`),
      h("label", { class: "rowx", for: "keepmeal", style: "margin-top:6px;border:0" }, keep,
        h("span", { class: "name" }, "Also save it to our meals", h("span", { class: "sub" }, "so it can be picked again"))),
      keepIng) : null);
  };
  box.addEventListener("input", draw);
  box.addEventListener("keydown", ev => { if (ev.key === "Enter") { ev.preventDefault(); if (box.value.trim()) useTyped(); } });
  draw();
  return h("div", { class: "meal-picker" }, box, custom, list);
}

/* "I don't feel like making that": easier meals we have everything for, best liked first, else somewhere to order from. */
async function easierSheet(d, i, W, days, go) {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Something easier"), h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Looking…"]));
  let r;
  try { r = await api(`/plan/${d.day}/easier`, { method: "POST" }); } catch (e) { toast(e.message); sheet.close(); return; }
  fill(sheet, h("h2", { style: "margin-top:0" }, "Something easier for " + dayName(d.day, i)),
    h("p", { class: "muted" }, r.note || (state.pantry ? "Easier to make, liked by the family, and we have what it needs." : "Easier to make and liked by the family.")),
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

/* A dinner's usual sides: learned (picked with it twice) or told. ✕ stops adding one; typing one adds it now. */
function usualSides(m) {
  const box = h("input", { type: "text", placeholder: "e.g. Garlic bread", "aria-label": "A usual side" });
  const redo = async (p, opts) => { try { m.usual_sides = (await api(`/meals/${m.id}/usual-sides${p}`, opts)).usual_sides; mealSheet(m); } catch (e) { toast(e.message); } };
  // Sides already in the app (ours first), minus the ones this meal has: one tap picks one.
  const pick = h("select", { "aria-label": "Pick a side we already have", hidden: true, onchange: () => { if (pick.value) redo("", { method: "POST", body: { name: pick.value } }); } },
    h("option", { value: "" }, "Pick one of our sides…"));
  api("/plan/side-options").then(o => {
    const taken = new Set((m.usual_sides || []).map(u => u.name.toLowerCase()));
    const opts = (o.options || []).filter(n => !taken.has(n.toLowerCase()));
    if (opts.length) { pick.append(...opts.map(n => h("option", { value: n }, n))); pick.hidden = false; }
  }).catch(() => {});
  return h("div", { class: "card usual-sides" }, h("div", { class: "sec-title" }, "Usual sides"),
    (m.usual_sides || []).length ? m.usual_sides.map(u => h("div", { class: "rowx" },
      h("span", { class: "name" }, u.name, h("span", { class: "sub" }, u.how === "told" ? "You told " + assistant.name : `Learned · picked ${u.times} times`)),
      h("button", { class: "reg-x", "aria-label": "Stop adding " + u.name, onclick: () => redo(`?name=${encodeURIComponent(u.name)}`, { method: "DELETE" }) }, "✕")))
      : h("p", { class: "sub wrap", style: "margin:2px 0 6px" }, `None yet. Pick the same side with ${m.name} twice and ${assistant.name} adds it from then on.`),
    pick,
    h("label", { style: "margin-top:8px" }, "Or type a new one (it's kept for next time)"),
    h("div", { class: "row" }, h("div", { class: "grow" }, box), h("button", { onclick: () => { if (box.value.trim()) redo("", { method: "POST", body: { name: box.value.trim() } }); } }, "Add")));
}

function mealSheet(m) {
  const sheet = $("#sheet");
  const name = h("input", { type: "text", value: m.name });
  const kind = h("select", {}, Object.entries(MEAL_KINDS).map(([k, v]) => h("option", { value: k, selected: m.kind === k }, v)));
  const ing = h("textarea", { rows: 6, placeholder: "One per line, e.g.\nground beef\ntaco shells" });
  ing.value = m.ingredients.join("\n");
  const effort = h("select", { "aria-label": "How hard is it to make" }, [["", "Not set"], ["easy", "Easy"], ["medium", "Medium"], ["hard", "Hard"]].map(([v, t]) => h("option", { value: v, selected: (m.effort || "") === v }, t)));
  const likes = h("select", { "aria-label": "How much the family likes it" }, [["", "Leave as is"], ["1", "★ 1"], ["2", "★★ 2"], ["3", "★★★ 3"], ["4", "★★★★ 4"], ["5", "★★★★★ 5"], ["0", "Clear my rating"]].map(([v, t]) => h("option", { value: v }, t)));
  fill(sheet, h("h2", { style: "margin-top:0" }, m.kind === "side" ? "Edit side" : "Edit meal"),
    h("label", {}, "Name"), name, h("label", {}, "Kind"), kind,
    m.kind === "takeout" || m.kind === "side" ? null : [h("label", {}, "How hard is it to make?"), effort],
    h("label", {}, m.likes != null ? `Family rating: ${m.likes} stars from ${m.rated} rating${m.rated === 1 ? "" : "s"}. Add your own:` : "Family rating (not rated yet)"), likes,
    m.kind === "takeout" ? null : [h("label", {}, "Main ingredients (no spices)"), ing],
    m.kind === "home" || m.kind === "breakfast_dinner" ? usualSides(m) : null,
    m.passed ? h("div", { class: "note", style: "margin-top:12px" }, `${assistant.name} showed this ${m.passed} time${m.passed > 1 ? "s" : ""} lately and you picked another, so it comes up less. `,
      h("button", { class: "linkish", onclick: async () => {
        try { await api(`/meals/${m.id}/pass`, { method: "DELETE" }); m.passed = 0; mealSheet(m); } catch (e) { toast(e.message); } } }, "Forget that")) : null,
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        const body = { name: name.value, kind: kind.value };
        if (m.kind !== "takeout" && m.kind !== "side") body.effort = effort.value;
        if (likes.value !== "") body.likes = Number(likes.value);
        if (m.kind !== "takeout") body.ingredients = ing.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
        try { await api(`/meals/${m.id}`, { method: "PATCH", body }); backToMeals(); } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: backToMeals }, "Cancel")),
    h("button", { class: "danger", style: "width:100%;margin-top:10px", onclick: async () => {
      if (!confirm(`Remove ${m.name} from our meals?`)) return;
      try { await api(`/meals/${m.id}`, { method: "DELETE" }); backToMeals(); } catch (e) { toast(e.message); } } }, "Remove this meal"));
  if (!sheet.open) sheet.showModal();
}

/* What a planning rule asks for, in a few words ("Sundays · 4+ stars · hard"), or that Ollie just keeps it in mind. */
const WEEKDAY_NAMES = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"];
function ruleSummary(r) {
  const bits = [r.days.length ? r.days.map(d => WEEKDAY_NAMES[d]).join(", ") : "Every night",
    r.min_stars ? `${r.min_stars}+ stars` : null, r.effort.length ? r.effort.join(" or ") : null,
    r.kinds.length ? r.kinds.join(" or ") : null, r.not_kinds.length ? "no " + r.not_kinds.join(" or ") : null,
    r.words.length ? r.words.join(" or ") : null, r.not_words.length ? "no " + r.not_words.join(" or ") : null];
  const checked = r.min_stars || r.effort.length || r.kinds.length || r.not_kinds.length || r.words.length || r.not_words.length;
  return checked ? bits.filter(Boolean).join(" · ") : `${bits[0]} · Ollie keeps it in mind`;
}

/* Rules for planning, told to Ollie in the chat. Open while there are none, so the hint is seen. */
function planRulesCard(rules, del) {
  const tell = () => { $("#sheet").close(); chat.draft = "New rule: "; setTab("chat"); };
  return h("details", { class: "card", open: !rules.length }, h("summary", {}, `Planning rules (${rules.length})`),
    rules.length ? rules.map(r => h("div", { class: "rowx" },
      h("span", { class: "name" }, r.text, h("span", { class: "sub" }, ruleSummary(r))),
      h("button", { class: "danger", "aria-label": "Remove rule", onclick: () => { if (confirm(`Drop the rule “${r.text}”?`)) del(`/plan-rules/${r.id}`)(); } }, "✕")))
      : h("p", { class: "muted" }, "Ollie follows these every time it plans. Just tell Ollie, like \u201cSundays should be a 4 or 5 star meal that's hard to make.\u201d"),
    h("button", { style: "width:100%;margin-top:10px", onclick: tell }, "Tell Ollie a rule"));
}

/* Our sides: kept apart from the dinners. Each can have its own ingredients (they go on "What we need" when the side
   is planned); without them the side's name goes on the list. */
function sidesCard(sides) {
  const name = h("input", { type: "text", placeholder: "e.g. Garlic bread", "aria-label": "Side name" });
  const ing = h("textarea", { rows: 2, placeholder: "Ingredients, one per line (optional)", "aria-label": "Side ingredients" });
  return h("details", { class: "card" }, h("summary", {}, `Our sides (${sides.length})`),
    sides.length ? sides.map(m => h("div", { class: "rowx", style: "cursor:pointer", onclick: () => mealSheet(m) },
      h("span", { class: "name" }, m.name, h("span", { class: "sub" }, m.ingredients.length ? m.ingredients.join(", ") : "Bought as is")),
      h("span", { class: "chev", "aria-hidden": "true" }, "›")))
      : h("p", { class: "muted" }, "None yet. Add the sides you usually make or buy, or save one while picking a side for a dinner."),
    h("h2", {}, "Add a side"), name, ing,
    h("button", { class: "primary", style: "width:100%;margin-top:8px", onclick: async () => {
      if (!name.value.trim()) return;
      const ingredients = ing.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
      try { await api("/meals", { method: "POST", body: { name: name.value, kind: "side", ingredients } }); toast("Added"); renderDinner(); } catch (e) { toast(e.message); } } }, "Add side"));
}

async function familySection() {
  let meals = [], fam = { people: [], rules: [], plan_rules: [] };
  try { [meals, fam] = [(await api("/meals")).meals, await api("/family")]; } catch { return null; }
  const mealName = h("input", { type: "text", placeholder: "New meal name", "aria-label": "Meal name" });
  const mealIng = h("textarea", { rows: 3, placeholder: "Main ingredients, one per line (optional)", "aria-label": "Main ingredients" });
  const mealKind = h("select", { "aria-label": "Kind of meal" }, Object.entries(MEAL_KINDS).filter(([k]) => k !== "side").map(([k, v]) => h("option", { value: k }, v)));
  const del = (url) => async () => { try { await api(url, { method: "DELETE" }); renderDinner(); } catch (e) { toast(e.message); } };
  const sides = meals.filter(m => m.kind === "side");
  meals = meals.filter(m => m.kind !== "side");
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
    planRulesCard(fam.plan_rules || [], del),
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
          try { await api("/meals/draft-ingredients", { method: "POST" }); toast("Working on it. Check back in a minute.", 4000); } catch (e) { toast(e.message); } } }, "Let Ollie fill them in")) : null,
      noEffort.length ? h("div", { class: "note", style: "margin:8px 0" }, `${noEffort.length} meal${noEffort.length > 1 ? "s have" : " has"} no effort rating yet. `,
        h("button", { class: "linkish", onclick: async () => {
          try { await api("/meals/draft-effort", { method: "POST" }); toast("Working on it. Check back in a minute.", 4000); } catch (e) { toast(e.message); } } }, "Let Ollie guess")) : null,
      Object.keys(MEAL_KINDS).filter(k => k !== "side").map(k => [h("h2", {}, MEAL_KINDS[k]), meals.filter(m => m.kind === k).map(m =>
        h("div", { class: "rowx", style: "cursor:pointer", onclick: () => mealSheet(m) },
          h("span", { class: "name" }, m.name,
            h("span", { class: "sub" }, k === "takeout" ? null : (m.ingredients.length ? m.ingredients.join(", ") : "No ingredients yet")),
            quickRate(m)),
          h("span", { class: "chev", "aria-hidden": "true" }, "›")))]),
      h("h2", {}, "Add a new meal"),
      recipePhotoButton("mealphoto", backToMeals),
      h("div", { class: "row" }, mealName, mealKind), mealIng,
      h("button", { class: "primary", style: "width:100%;margin-top:8px", onclick: async () => {
        if (!mealName.value.trim()) return;
        const ingredients = mealKind.value === "takeout" ? [] : mealIng.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
        try { await api("/meals", { method: "POST", body: { name: mealName.value, kind: mealKind.value, ingredients } }); toast("Added"); renderDinner(); } catch (e) { toast(e.message); } } }, "Add meal")),
    sidesCard(sides),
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
    if (!sheet.open) sheet.showModal();
  });
}

/* The name to put on a post: the saved one, asking once if this phone has none. */
async function ensureWho() { return savedWho() || pickWho(); }

/* "Posting as Sean" under the title of the Board and Chat tabs; tap to switch. */
function whoChip(rerender, as = "Posting as") {
  const n = savedWho();
  return h("button", { class: "linkish", style: "display:block;margin:2px 0 8px", onclick: async () => { if (await pickWho()) rerender(); } },
    n ? `${as} ${n} (change)` : "Who's this? Tap to choose your name");
}

/* Each person has their own conversation with Ollie, by the name this phone posts as. */
function chatPath(thread = "main") {
  const q = new URLSearchParams();
  if (thread !== "main") q.set("thread", thread);
  if (savedWho()) q.set("who", savedWho());
  return "/chat" + (q.toString() ? "?" + q : "");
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
  fill(view, h("h1", {}, "Board"),
    h("p", { class: "muted", style: "margin-bottom:0" }, "Anyone can add what we need. It goes on the shopping list too. Tick things off when you get them."),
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
const chat = { messages: null, waiting: false, error: null, done: new Map(), selected: null, held: false };   // selected: message showing Clear   // done: message id -> action indexes already run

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
    plan_rule_add: () => post("/plan-rules", a.rule),
    day_swap: () => post(`/plan/${a.day}/swaps`, { person: a.person, instead: a.instead }),
    side_usual: () => post(`/meals/${a.meal_id}/usual-sides`, { name: a.name }),
    side_not_usual: () => api(`/meals/${a.meal_id}/usual-sides?name=${encodeURIComponent(a.name)}`, { method: "DELETE" }),
    plan_rule_remove: () => api(`/plan-rules/${a.id}`, { method: "DELETE" }),
    request_add: async () => post("/requests", { text: a.text, author: await ensureWho() }),
    fixed_set: () => api(`/plan-fixed/${a.weekday}`, { method: "PUT", body: { title: a.title, options: a.options, kind: a.kind } }),
    fixed_clear: () => api(`/plan-fixed/${a.weekday}`, { method: "DELETE" }),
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
    side_add: () => post(`/plan/${a.day}/sides`, { name: a.name, have: a.have }),
    side_remove: () => api(`/plan/${a.day}/sides?name=${encodeURIComponent(a.name)}`, { method: "DELETE" }),
    use_up: () => post("/kitchen/use-up", { name: a.name }),
    always_have: () => post("/kitchen/on-hand", { name: a.name }),
    not_always: () => api(`/kitchen/on-hand?name=${encodeURIComponent(a.name)}`, { method: "DELETE" }),
    plan_generate: () => api("/plan/generate", { method: "POST", body: { days: a.days, todo: a.todo }, timeout: 120000 }),
    pending_edit: () => api(`/pending/${a.id}`, { method: "PATCH", body: a.changes }),
    pending_move: async () => { for (const id of a.ids) await api(`/pending/${id}`, { method: "PATCH", body: { location: a.location } }); },
    pending_add: () => post(`/batches/${a.batch_id}/pending`, a.fields),
  }[a.type];
  if (!run) return;
  try { await run(); } catch (e) { toast(e.message); return; }
  const done = chat.done.get(m.id) || new Set(); done.add(n); chat.done.set(m.id, done);
  toast("Done");
  if (a.type.startsWith("pending_") && state.tab === "review") renderReview();      // the found list behind the chat shows the fix
  if (done.size === m.actions.length) await resolveActions(m); else chatRedraw();
}

async function resolveActions(m) {
  try { await api(`/chat/${m.id}/resolve`, { method: "POST" }); } catch { /* the buttons just stay */ }
  m.actions = []; chat.done.delete(m.id); chatRedraw();
}

/* The chat shows in the Ollie tab or in the small sheet on the Add screens: redraw whichever is open. */
function chatRedraw(reload = false) {
  if (chat.mini) miniChat(); else if (state.tab === "chat") renderChat(reload);
}

async function deleteMessage(m) {
  if (!confirm(m.role === "user" ? `Clear this message and ${assistant.name}'s answer to it for everyone?` : "Clear this message for everyone?")) return;
  try { await api(`/chat/${m.id}`, { method: "DELETE" }); chat.selected = null; renderChat(); } catch (e) { toast(e.message); }
}

/* Press and hold a message to pick it (Clear / Copy show under it); a tap puts it back. */
const HOLD_MS = 500;
function holdToPick(m) {
  let timer = null, x = 0, y = 0;
  const stop = () => { clearTimeout(timer); timer = null; };
  return {
    onpointerdown: ev => {
      chat.held = false;
      if (ev.target.closest("button") || m.id < 0) return;
      x = ev.clientX; y = ev.clientY; stop();
      timer = setTimeout(() => { timer = null; chat.held = true; navigator.vibrate?.(15); chat.selected = m.id;
        chat.draft = $("#view textarea")?.value || ""; renderChat(false); }, HOLD_MS);       // keep anything half-typed
    },
    onpointermove: ev => { if (timer && Math.hypot(ev.clientX - x, ev.clientY - y) > 10) stop(); },     // scrolling, not holding
    onpointerup: stop, onpointercancel: stop,
    oncontextmenu: ev => ev.preventDefault(),
    onclick: ev => {
      if (chat.held) { chat.held = false; return; }                  // the click that ends a hold
      if (chat.selected === m.id && !ev.target.closest("button")) unpick();
    },
  };
}
function unpick() { chat.selected = null; chat.draft = $("#view textarea")?.value || ""; renderChat(false); }
const copyIcon = () => svgIcon('<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6.5a2 2 0 0 0-2-2h-7a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h2"/>', "cam-icon");
const closeIcon = () => svgIcon('<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>', "cam-icon");
/* The ✕ at the top right of a sheet: closes it and changes nothing. A tap on the dimmed background does the same. */
const closeBtn = onclick => h("button", { class: "icon-btn sheet-x", "aria-label": "Close", title: "Close", onclick }, closeIcon());

function bubble(m, mini = false) {
  const mine = m.role === "user";
  const done = chat.done.get(m.id) || new Set();
  const picked = !mini && chat.selected === m.id;
  return h("div", { class: "msgwrap " + (mine ? "me" : "ai") }, h("div", { class: "msg " + (mine ? "me" : "ai") + (picked ? " picked" : ""), ...(mini ? {} : holdToPick(m)) },
    h("div", { class: "who" }, mine ? (m.author || "Someone") : assistant.name, " · ", when(m.created_at)),
    h("div", { class: "text" }, m.text),
    !mine && m.actions.length ? h("div", { class: "acts" },
      m.actions.map((a, n) => h("button", { class: done.has(n) ? "" : "primary", disabled: done.has(n), onclick: () => runAction(m, n) }, (done.has(n) ? "✓ " : "") + a.label)),
      h("button", { onclick: () => resolveActions(m) }, done.size ? "That's all" : "No thanks")) : null),
    picked ? h("div", { class: "row msgmenu" },
      h("button", { class: "icon-btn msgdel danger", "aria-label": mine ? `Clear this and ${assistant.name}'s answer` : "Clear this message",
        title: "Clear", onclick: () => deleteMessage(m) }, trashIcon()),
      h("button", { class: "icon-btn msgdel", "aria-label": "Copy", title: "Copy", onclick: async () => {
        try { await navigator.clipboard.writeText(m.text); toast("Copied"); } catch { toast("Couldn't copy"); }
        unpick(); } }, copyIcon()),
      h("button", { class: "icon-btn msgdel", "aria-label": "Cancel", title: "Cancel", onclick: unpick }, closeIcon())) : null);
}

async function sendChat(text, context = null) {
  if (!text.trim() || chat.waiting) return;
  const author = await ensureWho();
  if (context === "add" && !chat.mini) await miniChat();  // the Who's this? sheet took the small chat's place: bring it back
  const key = context === "add" ? "addMessages" : "messages";                 // the Add screens' chat is its own thread
  chat[key] = chat[key] || [];
  chat[key].push({ id: -1, role: "user", author, text, actions: [], created_at: new Date().toISOString() });
  chat.waiting = true; chat.error = null; chatRedraw();
  try {
    const r = await api("/chat", { method: "POST", body: { text, author, context }, timeout: 130000 });
    chat[key] = chat[key].filter(m => m.id !== -1).concat(r.reply ? [r.message, r.reply] : [r.message]);
    chat.error = r.error;
  } catch (e) { chat[key] = chat[key].filter(m => m.id !== -1); chat.error = e.message; chat.draft = text; }
  chat.waiting = false;
  chatRedraw();
}

/* "Ask Ollie" on the Add screens: one slim bar, opens a small chat that sees the photos being checked and can fix them. */
function askOllieBar(hint) {
  return h("button", { class: "ask-bar", onclick: miniChat },
    svgIcon('<path d="M4 5h16v11H10l-4.5 3.5V16H4z"/><path d="M8.5 10.5h.01M12 10.5h.01M15.5 10.5h.01"/>', "ask-icon"),
    h("span", { class: "grow" }, h("b", {}, "Ask " + assistant.name), h("span", { class: "sub" }, hint)),
    h("span", { class: "chev", "aria-hidden": "true" }, "›"));
}

async function miniChat() {
  const sheet = $("#sheet");
  const opening = !chat.mini || !sheet.open;
  chat.mini = true;
  if (chat.owner !== savedWho()) { chat.messages = chat.addMessages = null; chat.owner = savedWho(); }    // someone else on this phone
  if (!chat.addMessages || opening) { try { chat.addMessages = (await api(chatPath("add"))).messages; } catch (e) { toast(e.message); chat.mini = false; return; } }
  const recent = chat.addMessages.slice(-8);
  const box = h("textarea", { rows: 2, placeholder: "e.g. The sauce is 2 jars, not 1", "aria-label": "Message to " + assistant.name, enterkeyhint: "send",
    onkeydown: ev => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); go(); } } });
  box.value = chat.draft || ""; chat.draft = "";
  const go = () => { const t = box.value; box.value = ""; sendChat(t, "add"); };
  const close = () => { chat.mini = false; sheet.close(); if (state.tab === "review") renderReview(); };
  fill(sheet, h("div", { class: "row" }, h("h2", { class: "grow", style: "margin:0" }, "Ask " + assistant.name),
      chat.addMessages.length ? h("button", { class: "linkish", onclick: async () => {
        if (!confirm("Clear this conversation?")) return;
        try { await api(chatPath("add"), { method: "DELETE" }); chat.addMessages = []; miniChat(); } catch (e) { toast(e.message); } } }, "Clear") : null,
      h("button", { onclick: close }, "Close")),
    h("p", { class: "sub wrap", style: "margin:4px 0 0" }, `Ask a question, or tell ${assistant.name} what to fix.`),
    h("div", { class: "chatlog mini" }, recent.map(m => bubble(m, true)),
      chat.waiting ? h("div", { class: "msg ai" }, h("span", { class: "spinner" }), "Thinking…") : null,
      chat.error ? h("p", { class: "muted" }, chat.error) : null),
    h("div", { class: "composer mini" }, box, h("button", { class: "primary", disabled: chat.waiting, onclick: go }, "Send")),
    h("button", { class: "linkish", style: "display:block;margin:10px auto 0", onclick: () => { close(); setTab("chat"); } }, "Open the full chat"));
  if (!sheet.open) { sheet.showModal(); sheet.addEventListener("close", () => { chat.mini = false; }, { once: true }); }
  const log = sheet.querySelector(".chatlog.mini"); if (log) log.scrollTop = log.scrollHeight;
  if (!chat.waiting) box.focus();
}

async function renderChat(reload = true) {
  const view = $("#view");
  if (!savedWho()) {                                   // whose chat is it? Ask before showing anyone's
    fill(view, h("h1", {}, "Ask " + assistant.name),
      h("p", { class: "muted wrap" }, `Everyone has their own chat with ${assistant.name}. Who's this?`),
      h("button", { class: "primary", style: "width:100%", onclick: async () => { if (await pickWho()) renderChat(); } }, "Choose your name"));
    return;
  }
  if (chat.owner !== savedWho()) { chat.messages = chat.addMessages = null; chat.owner = savedWho(); chat.selected = null; }
  if (!chat.messages || (reload && !chat.waiting)) {
    try { const r = await api(chatPath()); chat.messages = r.messages; chat.canChange = r.can_change !== false; } catch (e) { fill(view, h("p", {}, e.message)); return; }
  }
  const box = h("textarea", { rows: 2, placeholder: state.pantry ? "Ask anything about food, the pantry or the list" : "Ask anything about dinner or the list", "aria-label": "Message", enterkeyhint: "send",
    onkeydown: ev => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); go(); } } });
  box.value = chat.draft || ""; chat.draft = "";
  const go = () => { const t = box.value; box.value = ""; sendChat(t); };
  // Before today folds under "Earlier" (anything still waiting on a button stays out), so today's talk is what you see.
  const today = new Date().toDateString();
  const old = m => m.id > 0 && new Date(m.created_at).toDateString() !== today && !(m.actions && m.actions.length);
  const earlier = chat.messages.filter(old), recent = chat.messages.filter(m => !old(m));
  const ideas = !chat.canChange ? ["What's for dinner tonight?", "What's planned this week?", "We're out of snacks"]
    : state.pantry ? ["What can we make tonight?", "What's running low?", "Plan the rest of the week"]
    : ["What can we make tonight?", "We have extra ground beef", "Plan the rest of the week"];
  // The messages scroll in their own box between the title (with Clear) and the message box, so a long chat never
  // pushes Clear out of reach. Stay at the bottom when new messages come in; otherwise keep the place (tapping one).
  const prev = view.querySelector(".chatscroll");
  const stick = reload || !prev || prev.scrollHeight - prev.scrollTop - prev.clientHeight < 80, was = prev ? prev.scrollTop : 0;
  fill(view, h("div", { class: "row" }, h("h1", { class: "grow" }, "Ask " + assistant.name),
      chat.messages.length ? h("button", { onclick: async () => {
        if (!confirm("Clear your whole chat? Everyone else's stays.")) return;
        try { await api(chatPath(), { method: "DELETE" }); chat.messages = []; renderChat(); } catch (e) { toast(e.message); } } }, "Clear") : null),
    whoChip(() => renderChat(), "Chatting as"),
    chat.canChange ? null : h("p", { class: "muted", style: "font-size:.85rem;margin:-4px 0 8px" }, `You can ask ${assistant.name} questions and add things to the board.`),
    h("div", { class: "chatscroll" },
      earlier.length ? h("details", { class: "earlier" }, h("summary", {}, `Earlier (${earlier.length})`), h("div", { class: "chatlog" }, earlier.map(m => bubble(m)))) : null,
      recent.length ? h("p", { class: "muted", style: "font-size:.85rem;margin:0" }, "Press and hold a message to clear it.")
        : h("div", {}, h("p", { class: "muted", style: "margin-bottom:4px" }, (state.pantry ? "Ask about food, the pantry or the list." : "Ask about dinner, the plan or the list.") + " Tap the keyboard's mic to talk instead."),
            h("div", { class: "chips" }, ideas.map(t => h("button", { class: "chip small", onclick: () => sendChat(t) }, t)))),
      h("div", { class: "chatlog" }, recent.map(m => bubble(m)),
        chat.waiting ? h("div", { class: "msg ai" }, h("span", { class: "spinner" }), "Thinking…") : null,
        chat.error ? h("p", { class: "muted" }, chat.error) : null)),
    h("div", { class: "composer" }, box, h("button", { class: "primary", disabled: chat.waiting, onclick: go }, "Send")));
  const scroller = view.querySelector(".chatscroll");
  scroller.scrollTop = stick ? scroller.scrollHeight : was;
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
  // Weekly regulars (the sodas) fold into one row; their sale tags show inside it.
  const weekly = open.filter(i => i.source === "weekly");
  const onSale = weekly.filter(i => dealTag(D, i, where)).length;
  const weeklyCard = weekly.length ? h("details", { class: "card", open: store.get("weeklyOpen", false), ontoggle: ev => store.set("weeklyOpen", ev.target.open) },
    h("summary", {}, `This week's regulars (${weekly.length})`, onSale ? h("span", { class: "deal", style: "display:inline;margin-left:8px" }, `${onSale} on sale`) : null),
    weekly.map(i => line(i, false))) : null;
  const groups = Object.keys(L.sections).map(k => [k, open.filter(i => i.section === k && i.source !== "weekly")]).filter(([, g]) => g.length);
  fill(view, h("h1", {}, "Shopping list"),
    h("div", { class: "chips scroll" }, ["all", ...L.stores].map(s => h("button", { class: "chip", "aria-pressed": String(where === s),
      onclick: () => { state.listStore = s; renderList(); } }, s === "all" ? "All" : STORE_NAMES[s]))),
    h("div", { class: "row" }, h("div", { class: "grow" }, input),
      h("label", { class: "btn photo-btn", for: "listcam", "aria-label": "Add from a photo", title: "Add from a photo" }, camIcon()),
      h("input", { type: "file", accept: "image/*", multiple: true, id: "listcam", hidden: true,
        onchange: ev => { const files = [...ev.target.files]; ev.target.value = ""; if (files.length) photoToList(files, where === "all" ? null : where); } }),
      h("button", { class: "primary", onclick: add }, "Add")),
    dealsCard(D, L, where),
    weeklyCard,
    groups.length || weekly.length ? groups.map(([k, g]) => h("div", { class: "card" }, h("div", { class: "loc-title" }, L.sections[k]), g.map(i => line(i, false))))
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
  const day = h("select", { id: "weeklyday", "aria-label": "Day of the week", onchange: async () => { try { await api("/staples/day", { method: "PUT", body: { day: Number(day.value) } }); toast("Saved"); } catch (e) { toast(e.message); } } },
    days.map((d, n) => h("option", { value: n, selected: R.day === n }, d)));
  fill(box, h("summary", {}, `Manage weekly regulars (${R.items.length})`),
    h("p", { class: "muted", style: "margin:8px 0" }, "These go on the list by themselves once a week, and get tagged when a store has them on sale."),
    h("div", { class: "regulars" }, R.items.map(r => h("div", { class: "reg-row" }, h("span", { class: "reg-name" }, r.name),
      h("button", { class: "reg-x", "aria-label": "Stop buying weekly: " + r.name, onclick: async () => {
        try { await api(`/staples/${r.id}`, { method: "DELETE" }); await renderList(); } catch (e) { toast(e.message); } } }, "✕")))),
    h("div", { class: "row", style: "margin-top:12px" }, h("div", { class: "grow" }, input), h("button", { class: "primary", onclick: add }, "Add")),
    h("label", { class: "field-label", for: "weeklyday" }, "Put them on the list every"), day,
    R.items.length ? h("button", { style: "width:100%;margin-top:12px", onclick: async () => {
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
            toast(`Added ${n} to the list`); sheet.close(); if (state.tab === "list") renderList();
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
    h("span", { class: "name" }, a.name, h("span", { class: "sub" }, [a.size_text, a.sale_story, until(a)].filter(Boolean).join(" · ")), storeLink(a)),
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

/* "View at Walmart ↗" (the product's own page) or "Find at Harris Teeter ↗" (the store's search for it). */
function storeLink(d) {
  if (!d.link) return null;
  return h("a", { class: "store-link", href: d.link, target: "_blank", rel: "noopener noreferrer", onclick: ev => ev.stopPropagation() },
    `${d.link_kind === "product" ? "View" : "Find"} at ${STORE_NAMES[d.store]} ↗`);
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
  fill(sheet, h("h2", { style: "margin-top:0;outline:none", tabindex: "-1", autofocus: true }, "Edit"),   // focus the title, so the keyboard stays down until a field is tapped
    h("label", {}, "What"), f.name, h("label", {}, "How much (optional)"), f.qty, h("label", {}, "Store"), f.store, h("label", {}, "Aisle"), f.section,
    (() => { const ds = (state.deals && state.deals.lines[i.id]) || [];
      return ds.length ? [h("label", {}, "In this week's ads"), ds.map(d => h("div", { class: "rowx" },
        h("span", { class: "name" }, STORE_NAMES[d.store] + ": " + d.name,
          h("span", { class: "sub" }, [d.size_text, d.sale_story, until(d), d.match === "similar" ? "similar item" : null].filter(Boolean).join(" · ")), storeLink(d)),
        h("span", { class: "qty" }, fmtPrice(d))))] : null; })(),
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        try { await api(`/list/${i.id}`, { method: "PATCH", body: { name: f.name.value, qty_text: f.qty.value || null, store: f.store.value || null, section: f.section.value } });
          sheet.close(); renderList(); } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    h("button", { class: "danger", style: "width:100%;margin-top:10px", onclick: async () => {
      try { await api(`/list/${i.id}`, { method: "DELETE" }); sheet.close(); renderList(); } catch (e) { toast(e.message); } } }, "Take off the list"));
  if (!sheet.open) sheet.showModal();
}

async function finishTrip(all, L) {
  if (!state.pantry) {
    try { await api("/list/finish", { method: "POST", body: { pantry: [] } }); toast("Nice! Trip done"); renderList(); } catch (e) { toast(e.message); }
    return;
  }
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
  if (!sheet.open) sheet.showModal();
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
  let ready = 0;
  try { ready = (await api("/batches?status=review")).batches.length; } catch { /* offline */ }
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
  const pick = m => () => { state.mode = m; store.set("mode", m); renderCapture(); };
  const shelf = state.mode === "shelf";
  fill(view,
    h("h1", {}, "Add to the pantry"),
    readyBanner(ready),
    askOllieBar("Questions, or fixes like “that's 2 jars”"),
    h("section", { class: "step" },
      h("div", { class: "step-label" }, h("span", { class: "step-n" }, "1"), "What are you adding?"),
      h("div", { class: "tiles", role: "group", "aria-label": "What are you adding" },
        tile(shelf, pick("shelf"), shelfIcon(), "Shelf photos", "Fridge, freezer or pantry"),
        tile(!shelf, pick("receipt"), receiptIcon(), "Receipt", "From a shopping trip"))),
    shelf ? h("section", { class: "step" },
      h("div", { class: "step-label" }, h("span", { class: "step-n" }, "2"), "Where are you?"),
      seg(CAPTURE_PLACES.map(l => [l, cap(l)]), state.location, l => { state.location = l; store.set("location", l); renderCapture(); }, "Where")) : null,
    h("section", { class: "step" },
      h("div", { class: "step-label" }, h("span", { class: "step-n" }, shelf ? "3" : "2"), shelf ? `Photograph the ${state.location}` : "Photograph the receipt"),
      counter,
      h("label", { class: "btn primary big" + (blocked ? " off" : ""), for: "cam", "aria-disabled": String(blocked) },
        camIcon(), " ", blocked ? (full ? "Batch full" : "Reading photos…") : shelf ? "Take a photo" : "Take receipt photo"),
      input,
      h("p", { class: "muted", id: "capstatus" }, waiting ? [h("span", { class: "spinner" }), `${waiting} photo${waiting > 1 ? "s" : ""} uploading…`]
        : sessions ? "All photos uploaded." : (state.taken ? "Ready for the next shelf." : shelf ? "Take as many as you need. Photos send in the background." : "Get the whole receipt in, even if it takes two photos.")),
      h("button", { class: "primary", style: "width:100%", disabled: waiting > 0 || sessions === 0, onclick: finishCapture }, "Done: find the items")),
    h("p", { class: "muted", style: "font-size:.9rem" }, "Nothing goes into the pantry until you check what was found."));
  if (waiting) scheduleRetry();
}

const cap = s => s[0].toUpperCase() + s.slice(1);

/* A row of joined buttons for one choice among a few (where, which place). options: [[value, label], ...] */
function seg(options, current, onPick, label) {
  return h("div", { class: "seg", role: "group", "aria-label": label },
    options.map(([v, t]) => h("button", { type: "button", "aria-pressed": String(v === current), onclick: () => onPick(v) }, t)));
}

/* A big choice card with an icon, a name and a line saying what it's for. */
function tile(on, onclick, icon, title, sub) {
  return h("button", { type: "button", class: "tile", "aria-pressed": String(on), onclick },
    icon, h("span", { class: "tile-title" }, title), h("span", { class: "tile-sub" }, sub));
}

function svgIcon(paths, cls = "tile-icon") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", cls); svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = paths;
  return svg;
}
const shelfIcon = () => svgIcon('<path d="M4.5 3.5h15v17h-15z"/><path d="M4.5 9.5h15M4.5 15h15"/><path d="M8 7.5v-2M11 7.5v-2M14.5 13v-2M8 18.5v-1.5"/>');
const receiptIcon = () => svgIcon('<path d="M6 3h12v18l-2-1.5-2 1.5-2-1.5-2 1.5-2-1.5L6 21z"/><path d="M9 8h6M9 11.5h6M9 15h3"/>');

/* Photos read and waiting to be checked: shown on Add and Pantry (Review isn't a tab any more). */
function readyBanner(n) {
  if (!n) return null;
  return h("button", { class: "ready-banner", onclick: () => setTab("review") },
    h("span", { class: "grow" }, h("b", {}, `${n} batch${n > 1 ? "es" : ""} of photos ready`), h("span", { class: "sub wrap" }, "Check what was found, then save it to the pantry")),
    h("span", { class: "chev", "aria-hidden": "true" }, "›"));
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
  fill(view, h("button", { class: "back-link", onclick: () => setTab("capture") }, "‹ Add to the pantry"),
    h("h1", {}, "Check what we found"),
    batches.some(b => b.status === "review") ? askOllieBar("Tell Ollie what to fix, or ask about an item") : null,
    h("datalist", { id: "unitwords" }, PACKAGE_WORDS.map(u => h("option", { value: u }))),
    cards.length ? cards : h("p", { class: "muted" }, "Nothing waiting. Take some photos on the Add tab."));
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
  const sizes = detail.pending.filter(p => p.decision === "keep" && p.size_missing && p.size_needed_by.length).length;
  return h("div", { class: "card" },
    h("div", { class: "loc-title" }, title),
    h("p", { class: "muted" }, detail.pending.length ? "Untick anything wrong. Fix names or amounts directly." : "We didn't find any food. You can add items by hand."),
    sizes ? h("div", { class: "note", style: "margin-bottom:8px" }, `${sizes} item${sizes > 1 ? "s need" : " needs"} a size from the label so dinners can take ${sizes > 1 ? "them" : "it"} out by themselves.`) : null,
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
  const redraw = async fields => { const r = await patch(fields); if (r) row.replaceWith(pendingRow(b, r)); };   // flags follow the change
  const keep = h("input", { type: "checkbox", checked: p.decision !== "delete", "aria-label": "Keep " + p.name,
    onchange: async () => { const r = await patch({ decision: keep.checked ? "keep" : "delete" }); if (r) row.classList.toggle("deleted", !keep.checked); } });
  const name = h("input", { type: "text", class: "name", value: p.name, "aria-label": "What it is", onchange: () => redraw({ name: name.value }) });
  const qty = h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", placeholder: "Qty", value: p.qty_num ?? "", "aria-label": "How many",
    onchange: () => redraw({ qty_num: qty.value === "" ? null : Number(qty.value) }) });
  const unit = h("input", { type: "text", placeholder: "box, can…", value: p.qty_unit ?? "", list: "unitwords", "aria-label": "Unit", onchange: () => redraw({ qty_unit: unit.value || null }) });
  const size = h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", placeholder: "size", value: p.pkg_size ?? "", "aria-label": "One holds",
    onchange: () => redraw({ pkg_size: size.value === "" ? null : Number(size.value), pkg_unit: sizeUnit.value }) });
  const sizeUnit = h("select", { "aria-label": "Size unit", onchange: () => { if (size.value) redraw({ pkg_size: Number(size.value), pkg_unit: sizeUnit.value }); } },
    SIZE_UNITS.map(u => h("option", { value: u, selected: (p.pkg_unit || "oz") === u }, u)));
  const fields = h("div", { class: "fields" }, name, qty, unit,
    h("div", { class: "size-row" }, h("span", { class: "muted" }, "One holds"), size, sizeUnit));
  if (p.unsure_note) fields.append(h("div", { class: "note" }, "Not sure: " + p.unsure_note));
  if (p.size_missing && p.size_needed_by.length) fields.append(h("div", { class: "note" }, `Size not found. ${p.size_needed_by.join(", ")} measure${p.size_needed_by.length > 1 ? "" : "s"} this: add what one ${p.qty_unit || "package"} holds from the label.`));
  else if (p.used_by.length) fields.append(h("div", { class: "hint" }, "Used in: " + p.used_by.join(", ")));
  if (p.merge_with_item_id) fields.append(h("div", { class: "hint" }, `You already have this (${p.merge_amount_text || "some"}); saving ${b.kind === "receipt" ? "adds to it" : "updates the count"}.`));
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
  const fetchItems = q => api(`/items?${new URLSearchParams(q ? { q } : {})}`).then(r => r.items);
  let items, need = 0, ready = 0;
  try {
    [items, need, ready] = await Promise.all([fetchItems(state.pantryQuery), api("/needs").then(r => r.count).catch(() => 0),
      api("/batches?status=review").then(r => r.batches.length).catch(() => 0)]);
  } catch (e) { fill(view, h("p", {}, e.message)); return; }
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
  const draw = everywhere => {
    const q = state.pantryQuery;
    // Fridge / Freezer / Pantry with how many are in each (Counter only if something is there)
    const count = l => everywhere.filter(i => i.location === l).length;
    const places = ["fridge", "freezer", "pantry", ...(count("counter") ? ["counter"] : [])];
    if (state.pantryFilter !== "all" && !places.includes(state.pantryFilter)) state.pantryFilter = "all";
    const loc = state.pantryFilter;
    const found = loc === "all" ? everywhere : everywhere.filter(i => i.location === loc);
    const places_seg = seg([["all", "All"], ...places.map(l => [l, cap(l)])].map(([v, t]) =>
      [v, [t, h("span", { class: "seg-count" }, String(v === "all" ? everywhere.length : count(v)))]]),
      loc, l => { state.pantryFilter = l; draw(everywhere); }, "Where");
    const groups = LOCATIONS.map(l => [l, found.filter(i => i.location === l)]).filter(([, g]) => g.length);
    const allOn = found.length > 0 && found.every(i => state.selected.has(i.id));
    fill(results, places_seg,
      found.length || sel ? h("div", { class: "list-tools" },
        h("span", { class: "muted" }, sel ? `${state.selected.size} selected` : q ? `${found.length} found` : ""),
        sel ? h("button", { class: "tool-link", onclick: () => toggle(found.map(i => i.id), !allOn) }, allOn ? "Select none" : "Select all") : null,
        h("button", { class: "tool-link", "aria-pressed": String(sel), onclick: () => { state.selecting = !sel; state.selected = new Set(); renderPantry(); } },
          sel ? "Done" : [checkIcon(), "Select"])) : null,
      groups.length ? groups.map(([l, g]) => h("div", { class: "card" },
        loc === "all" || sel ? h("div", { class: "row" }, sel ? h("input", { type: "checkbox", "aria-label": "Select all in " + l, checked: g.every(i => state.selected.has(i.id)),
            onchange: ev => toggle(g.map(i => i.id), ev.target.checked) }) : null, h("div", { class: "loc-title" }, l)) : null,
        g.map(i => h("div", { class: "item one", style: "cursor:pointer", onclick: () => { if (sel) toggle([i.id], !state.selected.has(i.id)); else editItem(i, items); } },
          sel ? h("input", { type: "checkbox", checked: state.selected.has(i.id), "aria-label": "Select " + i.name,
            onclick: ev => ev.stopPropagation(), onchange: ev => toggle([i.id], ev.target.checked) }) : null,
          nameCell(i),
          h("div", { class: "qty" }, qtyShort(i)))))) : h("p", { class: "muted" }, q ? "Nothing matches." : "The pantry is empty so far."),
      sel ? selectionBar() : h("button", { class: "primary", style: "width:100%", onclick: () => editItem(null, items) }, "+ Add an item"));
  };
  draw(items);
  fill(view, h("div", { class: "row" }, h("h1", { class: "grow" }, "Pantry"),
      h("button", { class: "icon-btn", "aria-label": "Trash: restore removed items", title: "Trash", onclick: trashSheet }, trashIcon())),
    readyBanner(ready),
    need ? h("button", { class: "need-banner", onclick: needsSheet },
      h("span", { class: "grow" }, h("b", {}, `Needs info · ${need}`), h("span", { class: "sub wrap" }, "A few answers so dinners update the pantry by themselves")),
      h("span", { class: "chev", "aria-hidden": "true" }, "›")) : null,
    h("div", { class: "search-wrap" }, search, clear),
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

/* The garbage can, last two months: meals (everything a made meal took out, put back together or one at a time) and
   items removed or used up by hand. */
async function trashSheet() {
  const sheet = $("#sheet");
  fill(sheet, h("h2", { style: "margin-top:0" }, "Trash"), h("p", { class: "muted" }, [h("span", { class: "spinner" }), "Looking…"]));
  if (!sheet.open) sheet.showModal();
  let r;
  try { r = await api("/items/trash"); } catch (e) { toast(e.message); sheet.close(); return; }
  const when = i => { const d = new Date(i.updated_at); return isNaN(d) ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
  const btn = (label, run) => h("button", { onclick: async ev => { ev.target.disabled = true;
    try { if (await run() !== false) return trashSheet(); } catch (e) { toast(e.message); } ev.target.disabled = false; } }, label);
  const meal = m => h("div", { class: "card trash-meal" },
    h("div", { class: "row" },
      h("div", { class: "name grow" }, m.name, h("span", { class: "sub" }, [dayLabel(m.day), m.auto ? "marked made at 8 PM" : m.made_by ? "made by " + m.made_by : "made"].join(" · "))),
      btn("Put it all back", async () => {
        if (!confirm(`Put back everything ${m.name} took out?${m.plan_day ? " The day will show as not made." : ""}`)) return false;
        await api(`/cooked/${m.id}/undo`, { method: "POST" }); toast(`${m.name}: all put back`); })),
    m.used.map(u => h("div", { class: "rowx" },
      h("span", { class: "name" }, u.name, h("span", { class: "sub" }, u.ran_out ? "ran out" : `${u.before_text} → ${u.after_text}`)),
      btn("Restore", async () => { await api(`/uses/${u.id}/undo`, { method: "POST" }); toast(`${u.name} is back in the pantry`); }))));
  fill(sheet, h("h2", { style: "margin-top:0" }, "Trash"),
    h("p", { class: "muted" }, `The last ${r.days} days. Restore puts something back where it was.`),
    h("div", { class: "loc-title" }, "Meals"),
    r.meals.length ? r.meals.map(meal) : h("p", { class: "muted", style: "margin-top:4px" }, "No made meals have taken anything out."),
    h("div", { class: "loc-title", style: "margin-top:16px" }, "Items"),
    r.items.length ? r.items.map(i => h("div", { class: "item" },
      h("div", { class: "name" }, i.name, h("span", { class: "sub" }, `${i.status === "used" ? "Used up" : "Removed"} ${when(i)} · was in the ${i.location}${qtyShort(i) ? " · " + qtyShort(i) : ""}`)),
      btn("Restore", async () => { await api(`/items/${i.id}/restore`, { method: "POST" }); toast(`${i.name} is back in the ${i.location}`); })))
      : h("p", { class: "muted", style: "margin-top:4px" }, "Nothing removed by hand."),
    h("button", { style: "width:100%;margin-top:12px", onclick: () => { sheet.close(); renderPantry(); } }, "Close"));
}

/* "Needs info": the few questions that let the pantry keep itself right (package sizes recipes need, how much a recipe
   uses, photo items it wasn't sure about). Each is asked once; Skip means never again. */
async function needsSheet() {
  const sheet = $("#sheet");
  if (!sheet.open) { fill(sheet, h("p", { class: "muted" }, h("span", { class: "spinner" }), "Loading…")); sheet.showModal(); }
  let r;
  try { r = await api("/needs"); } catch (e) { toast(e.message); sheet.close(); return; }
  const skip = q => h("button", { class: "linkish", onclick: async () => { try { await api("/needs/skip", { method: "POST", body: { key: q.key } }); needsSheet(); } catch (e) { toast(e.message); } } }, "Skip");
  const question = (g, q) => {
    if (q.kind === "size") {
      const n = h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", placeholder: "16", "aria-label": "Amount", style: "width:90px" });
      const u = h("select", { "aria-label": "Unit", style: "width:96px" }, SIZE_UNITS.map(x => h("option", { value: x }, x)));
      return h("div", { class: "ask" },
        h("div", {}, `How much is in one ${q.unit}?`, h("span", { class: "sub wrap" }, `${q.meals.join(", ")} measure${q.meals.length > 1 ? "" : "s"} it by amount. Check the label.`)),
        h("div", { class: "row" }, n, u, h("button", { class: "primary", onclick: async () => {
          if (!Number(n.value)) { n.focus(); return; }
          try { await api(`/items/${g.item_id}`, { method: "PATCH", body: { pkg_size: Number(n.value), pkg_unit: u.value } }); toast("Saved"); needsSheet(); } catch (e) { toast(e.message); } } }, "Save"), skip(q)));
    }
    if (q.kind === "amount") return h("div", { class: "ask" }, amountAsk(q.meal_id, q.meal, q.line, g.item, q.unit, needsSheet), skip(q));
    return h("div", { class: "ask" },
      h("div", {}, "The photo wasn't sure about this one.", q.note ? h("span", { class: "sub wrap" }, q.note) : null),
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: async () => { try { await api(`/items/${g.item_id}`, { method: "PATCH", body: { confidence: 1 } }); needsSheet(); } catch (e) { toast(e.message); } } }, "Looks right"),
        h("button", { onclick: async () => { const items = (await api("/items")).items; editItem(items.find(i => i.id === g.item_id) || null, items); } }, "Fix it"), skip(q)));
  };
  fill(sheet, h("h2", { style: "margin-top:0" }, "Needs info"),
    h("p", { class: "muted" }, "Answer these once and dinners take things out of the pantry by themselves."),
    r.groups.length ? r.groups.map(g => h("div", { class: "card" },
      h("div", { class: "name" }, g.item, h("span", { class: "sub" }, [g.amount_text, g.location].filter(Boolean).join(" · "))),
      g.questions.map(q => question(g, q))))
      : h("p", { class: "muted" }, "All caught up."),
    h("button", { style: "width:100%;margin-top:12px", onclick: () => { sheet.close(); renderPantry(); } }, "Close"));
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

function qtyShort(i) { return i.amount_text ?? [i.qty_num != null ? String(+i.qty_num.toFixed(2)) : "", i.qty_unit || ""].filter(Boolean).join(" "); }
/* What the food is on top ("Spaghetti"), any short note underneath ("half full"). */
function nameCell(i, extra) {
  return h("div", { class: "name" }, i.name, extra || null, i.qty_note ? h("span", { class: "sub" }, i.qty_note) : null);
}
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

const PACKAGE_WORDS = ["box", "can", "jar", "bag", "bottle", "carton", "package", "tub", "loaf", "packet", "ct", "lb", "oz"];

function editItem(item, all = []) {
  const sheet = $("#sheet");
  const names = h("datalist", { id: "itemnames" }, [...new Set(all.map(i => i.name))].map(n => h("option", { value: n })));
  const units = h("datalist", { id: "unitwords" }, PACKAGE_WORDS.map(u => h("option", { value: u })));
  const f = {
    name: h("input", { type: "text", value: item?.name ?? "", list: "itemnames", placeholder: "What it is, e.g. Spaghetti", autocapitalize: "sentences" }),
    qty: h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", value: item?.qty_num ?? "", "aria-label": "How many" }),
    unit: h("input", { type: "text", value: item?.qty_unit ?? "", list: "unitwords", placeholder: "box, can, jar, lb…", "aria-label": "Unit" }),
    size: h("input", { type: "number", step: "any", min: "0", inputmode: "decimal", value: item?.pkg_size ?? "", placeholder: "16", "aria-label": "Size of one" }),
    sizeUnit: h("select", { "aria-label": "Size unit" }, SIZE_UNITS.map(u => h("option", { value: u, selected: (item?.pkg_unit || "oz") === u }, u))),
    useBy: h("input", { type: "date", value: item?.use_by ?? "" }),
  };
  let where = item?.location ?? (CAPTURE_PLACES.includes(state.pantryFilter) ? state.pantryFilter : "pantry");
  const whereSeg = h("div", {});
  const drawWhere = () => fill(whereSeg, seg(LOCATIONS.filter(l => l !== "counter" || where === "counter").map(l => [l, cap(l)]), where,
    l => { where = l; drawWhere(); }, "Where"));
  drawWhere();
  // "How much is left" is the usual change: − / + walk 2 → 1 → ½ → ¼ → 0 (and back up), or type a number.
  const left = h("span", { class: "sub wrap step-left" });
  const showLeft = () => {
    const q = Number(f.qty.value), s = Number(f.size.value);
    left.textContent = f.qty.value !== "" && s && q % 1 ? `about ${Math.round(q * s * 10) / 10} ${f.sizeUnit.value} left` : "";
  };
  const step = dir => {
    const v = Number(f.qty.value) || 0;
    const next = dir < 0 ? (v > 1 ? Math.ceil(v) - 1 : v > 0.5 ? 0.5 : v > 0.25 ? 0.25 : 0) : (v < 0.25 ? 0.25 : v < 0.5 ? 0.5 : v < 1 ? 1 : Math.floor(v) + 1);
    f.qty.value = String(next); showLeft();
  };
  f.qty.addEventListener("input", showLeft); f.size.addEventListener("input", showLeft);
  showLeft();
  const stepper = h("div", { class: "stepper" },
    h("button", { type: "button", "aria-label": "Less", onclick: () => step(-1) }, "−"),
    h("div", { class: "stepper-mid" }, f.qty, h("span", { class: "muted" }, f.unit.value || "")),
    h("button", { type: "button", "aria-label": "More", onclick: () => step(1) }, "+"));
  const details = h("div", { class: "details", hidden: !!item },
    h("label", {}, "What it is"), f.name,
    h("label", {}, "Counted in"), f.unit,
    h("label", {}, "One holds (from the label, optional)"), h("div", { class: "row" }, h("div", { style: "width:96px;flex:none" }, f.size), h("div", { class: "grow" }, f.sizeUnit)),
    h("label", {}, "Use by (optional)"), f.useBy);
  f.unit.addEventListener("input", () => { stepper.querySelector(".stepper-mid .muted").textContent = f.unit.value; });
  const body = () => ({ name: f.name.value, location: where, qty_num: f.qty.value === "" ? null : Number(f.qty.value),
                        qty_unit: f.unit.value || null, pkg_size: f.size.value === "" ? null : Number(f.size.value),
                        pkg_unit: f.size.value === "" ? null : f.sizeUnit.value, use_by: f.useBy.value || null });
  const gone = async (used) => {
    if (!confirm(used ? `Mark ${item.name} as used up? You can restore it from the trash.` : `Remove ${item.name}? It goes to the trash, so you can restore it.`)) return;
    try { await api(`/items/${item.id}${used ? "?used=true" : ""}`, { method: "DELETE" }); toast("Moved to the trash"); sheet.close(); renderPantry(); } catch (e) { toast(e.message); }
  };
  fill(sheet, names, units,
    item ? [h("h2", { style: "margin:0" }, item.name), h("div", { class: "sub wrap" }, [item.amount_text, item.qty_note].filter(Boolean).join(" · "))]
      : h("h2", { style: "margin-top:0" }, "Add an item"),
    item ? null : details,
    h("label", {}, item ? "How much is left" : "How many"), stepper, left,
    h("label", {}, "Where"), whereSeg,
    item ? details : h("p", { class: "sub wrap" }, "Already have it in that spot? This adds to it."),
    h("div", { class: "row", style: "margin-top:16px" },
      h("button", { class: "primary grow", onclick: async () => {
        if (!f.name.value.trim()) { details.hidden = false; f.name.focus(); toast("Say what it is"); return; }
        try {
          const r = await api(item ? `/items/${item.id}` : "/items", { method: item ? "PATCH" : "POST", body: body() });
          if (r.merged) toast(`Added to ${r.name}: now ${r.amount_text || "more"}`, 4000);
          sheet.close(); renderPantry();
        } catch (e) { toast(e.message); } } }, "Save"),
      h("button", { onclick: () => sheet.close() }, "Cancel")),
    item ? h("div", { class: "quiet-links" },
      h("button", { class: "linkish", onclick: () => gone(true) }, "Used it up"),
      h("button", { class: "linkish danger-link", onclick: () => gone(false) }, "Remove"),
      h("button", { class: "linkish", onclick: ev => { details.hidden = !details.hidden; ev.target.textContent = details.hidden ? "Edit name, size, use-by" : "Hide details"; } }, "Edit name, size, use-by")) : null);
  if (!sheet.open) sheet.showModal();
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
  if (/#(checkin|dinner)\b/.test(location.hash)) {           // opened from the evening reminder
    state.tab = "dinner"; state.openCheckin = /checkin/.test(location.hash);
    history.replaceState(null, "", location.pathname);
  }
  // No code saved is fine: at home the server lets this device in. Only a 401 (outside the house) asks for the code.
  try { const cfg = await api("/config"); if (cfg.assistant) assistant.name = cfg.assistant; if (cfg.max_photos_per_batch) maxPhotos = cfg.max_photos_per_batch;
    if (cfg.pantry === false) state.pantry = false; if (cfg.remind_at) state.remindAt = cfg.remind_at; } catch (e) { if (e.status === 401) return; toast(e.message); }
  // No pantry list kept: the Add and Pantry tabs hide (their screens are still here if tracking comes back).
  for (const t of ["capture", "pantry"]) { const b = $(`#tabs [data-tab=${t}]`); if (b) b.hidden = !state.pantry; }
  if (!state.pantry && ["capture", "review", "pantry"].includes(state.tab)) state.tab = "dinner";
  $("#tabs").hidden = false;
  document.querySelectorAll("#tabs button").forEach(b => { b.onclick = () => setTab(b.dataset.tab); });
  setTab(state.tab);
  refreshBoardBadge();
  if (state.pantry) { flushQueue(); refreshBadge(); }
}

/* "18:30" -> "6:30 PM", "15:00" -> "3 PM" */
function clock(hhmm) {
  const [hh, mm] = String(hhmm).split(":").map(Number);
  return `${hh % 12 || 12}${mm ? ":" + String(mm).padStart(2, "0") : ""} ${hh < 12 ? "AM" : "PM"}`;
}

async function refreshBadge() { try { updateBadge((await api("/batches?status=review")).batches); } catch { /* offline */ } }

// A tap on the dimmed background closes a sheet that has a ✕, the same way (sheets without one hold something being typed).
$("#sheet").addEventListener("click", ev => {
  const sheet = ev.currentTarget, r = sheet.getBoundingClientRect();
  if (ev.target !== sheet || (ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom)) return;
  const x = sheet.querySelector(".sheet-x");
  if (x) x.click();
});

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
  // The app was already open when the reminder was tapped: the service worker says which screen to show.
  navigator.serviceWorker.addEventListener("message", ev => {
    if (ev.data && ev.data.open) { state.openCheckin = ev.data.open === "checkin"; setTab("dinner"); }
  });
}
start();
