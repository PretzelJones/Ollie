// Loads the real web app in jsdom against a real local server (fake vision) and clicks through the screens.
require("fake-indexeddb/auto");
const { JSDOM } = require("jsdom");
const BASE = process.env.BASE, TOKEN = process.env.TOKEN;
const SHIFT = Number(process.env.WEBTEST_SHIFT_MS || 0);     // the checks run as if today were Monday noon (see serve_at_noon.py)
const nextDaysNode = n => [...Array(n)].map((_, i) => new Date(Date.now() + SHIFT + i * 864e5).toLocaleDateString("en-CA", { timeZone: "America/New_York" }));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const waitFor = async (fn, ms = 5000) => { const t = Date.now(); while (Date.now() - t < ms) { if (fn()) return true; await sleep(100); } return false; };
const api = (p, o = {}) => fetch(BASE + "/v1" + p, { ...o, headers: { Authorization: "Bearer " + TOKEN, ...(o.headers || {}) } }).then(r => r.json());
let failed = 0;
const check = (ok, msg) => { console.log((ok ? "ok   " : "FAIL ") + msg); if (!ok) failed++; };
const bad = t => /\[object|\bnull\b|\bundefined\b|NaN/.test(t);

(async () => {
  // seed: one reviewable batch through the real API
  const b = await api("/batches", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ location: "pantry" }) });
  const fd = new FormData();
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==", "base64");
  fd.append("photo", new Blob([png], { type: "image/png" }), "p.png");
  await api(`/batches/${b.id}/photos`, { method: "POST", body: fd });
  await api(`/batches/${b.id}/process`, { method: "POST" });
  await sleep(800);

  const dom = await JSDOM.fromURL(BASE + "/", {
    runScripts: "dangerously", resources: "usable", pretendToBeVisual: true,
    beforeParse(w) {
      w.fetch = (u, o) => fetch(new URL(u, BASE).href, o);
      const RealDate = w.Date;                              // the browser's clock: Monday noon, and tests can move it on (w.skewDays)
      w.skewDays = 0;
      w.Date = class extends RealDate { constructor(...a) { super(...(a.length ? a : [RealDate.now() + SHIFT + w.skewDays * 864e5])); } static now() { return RealDate.now() + SHIFT + w.skewDays * 864e5; } };
      w.indexedDB = indexedDB; w.IDBKeyRange = IDBKeyRange;
      w.localStorage.setItem("token", JSON.stringify(TOKEN));
      w.HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
      w.HTMLDialogElement.prototype.close = function () { const was = this.hasAttribute("open"); this.removeAttribute("open"); if (was) this.dispatchEvent(new w.Event("close")); };
      w.confirm = () => true; w.prompt = () => "tomatoes"; w.scrollTo = () => {};
      w.URL.createObjectURL = () => "blob:x"; w.URL.revokeObjectURL = () => {};
    },
  });
  const w = dom.window, $ = s => w.document.querySelector(s), view = () => $("#view").textContent;
  const click = el => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
  const tab = n => click($(`#tabs button[data-tab="${n}"]`));
  await sleep(1200);
  const segBtn = t => [...w.document.querySelectorAll("#view .seg button")].find(c => c.textContent === t);
  const tileBtn = t => [...w.document.querySelectorAll("#view .tile")].find(c => c.querySelector(".tile-title").textContent === t);

  check(/Dinner/.test(view()) && w.document.querySelectorAll("#tabs button").length === 6
    && [...w.document.querySelectorAll("#tabs .tab-label")].map(x => x.textContent).join() === "Dinner,List,Add,Board,Ollie,Pantry", "opens on Dinner with 6 labeled tabs");
  tab("capture"); await sleep(1000);
  check(/Add to the pantry/.test(view()) && /What are you adding\?/.test(view()) && /Where are you\?/.test(view()) && !bad(view()), "capture screen shows its steps");
  check(!segBtn("Counter") && !!segBtn("Fridge") && !!segBtn("Freezer") && !!segBtn("Pantry"), "places are Fridge, Freezer, Pantry");
  click($("#view .ask-bar")); await sleep(800);
  check($("#sheet").hasAttribute("open") && /Ask Ollie/.test($("#sheet").textContent) && !!$("#sheet textarea") && !bad($("#sheet").textContent),
    "'Ask Ollie' on the Add screen opens a small chat");
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Close")); await sleep(300);
  $("#sheet").removeAttribute("open");
  click(tileBtn("Receipt")); await sleep(300);
  check(/receipt/i.test(view()) && !/Where are you\?/.test(view()) && !bad(view()), "receipt mode hides the place step (no 'null')");
  click(tileBtn("Shelf photos")); await sleep(300);

  // photo counter and the block when a batch is full (the test server allows 3 per batch)
  check(/0 of 3/.test($("#photocount")?.textContent || "") && !$("#cam").disabled, "capture shows a photo counter and the camera is on");
  const zlib = require("zlib");
  const png1 = c => { const chunk = (t, d) => { const b = Buffer.concat([Buffer.from(t), d]); const o = Buffer.alloc(4); o.writeUInt32BE(zlib.crc32(b)); const l = Buffer.alloc(4); l.writeUInt32BE(d.length); return Buffer.concat([l, b, o]); };
    const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(1, 0); ihdr.writeUInt32BE(1, 4); ihdr[8] = 8; ihdr[9] = 2;
    return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(Buffer.from([0, c, 90, 40]))), chunk("IEND", Buffer.alloc(0))]); };
  const fb = await api("/batches", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ location: "fridge" }) });
  for (const c of [10, 80, 160]) { const f = new FormData(); f.append("photo", new Blob([png1(c)], { type: "image/png" }), "p.png"); await api(`/batches/${fb.id}/photos`, { method: "POST", body: f }); }
  w.localStorage.setItem("openBatches", JSON.stringify({ "shelf:fridge": fb.id }));
  click(segBtn("Fridge")); await sleep(600);
  check(/3 of 3/.test($("#photocount").textContent) && /full/i.test($("#photocount").textContent) && $("#cam").disabled, "full batch: counter says full and the camera is blocked");
  click(segBtn("Pantry")); await sleep(600);
  check(/0 of 3/.test($("#photocount").textContent) && !$("#cam").disabled, "another shelf has its own count and is not blocked");
  w.localStorage.removeItem("openBatches");

  w.setTab("review"); await sleep(1500);                // reached from the "ready" banner; not a tab any more
  const rows = w.document.querySelectorAll("#view .card .item");
  check(rows.length >= 3 && !bad(view()), `review screen shows ${rows.length} items, no placeholder text`);
  check(!!$("#view .card button.primary"), "review screen has the save button");
  const first = rows[0].querySelector('input[type=text]'); first.value = "Edited name";
  first.dispatchEvent(new w.Event("change", { bubbles: true })); await sleep(400);
  click([...w.document.querySelectorAll("#view button")].find(x => /add something/i.test(x.textContent))); await sleep(600);
  check(w.document.querySelectorAll("#view .card .item").length === rows.length + 1, "'add something we missed' adds a row");
  click($("#view .card button.primary")); await sleep(1200);
  check(/Nothing waiting/.test(view()), "after saving, the review list is empty");

  tab("pantry"); await sleep(1200);
  const prow = w.document.querySelectorAll("#view .card .item");
  check(prow.length >= 4 && !bad(view()), `pantry lists ${prow.length} saved items cleanly`);
  check(/Edited name/.test(view()) && /tomatoes/.test(view()), "edited and added names were saved");
  // typing in the search box keeps the same box (so the keyboard stays up) and filters the list under it
  const sbox = $('#view input[type=search]');
  sbox.focus(); sbox.value = "tomato"; sbox.dispatchEvent(new w.Event("input", { bubbles: true })); await sleep(900);
  check($('#view input[type=search]') === sbox && w.document.activeElement === sbox, "searching keeps the same box with focus");
  const found = w.document.querySelectorAll("#view .card .item").length;
  check(found >= 1 && found < prow.length, `and filters the list (${found} of ${prow.length})`);
  check(!$("#view .search-clear").hidden, "the search box shows a clear button while it has text");
  click($("#view .search-clear")); await sleep(900);
  check(sbox.value === "" && $("#view .search-clear").hidden && w.document.activeElement === sbox, "the clear button empties the box and keeps the keyboard");
  check(w.document.querySelectorAll("#view .card .item").length === prow.length && $('#view input[type=search]') === sbox, "clearing it brings everything back");
  const prow2 = w.document.querySelectorAll("#view .card .item");
  // removing asks first, goes to the trash, and Restore brings it back
  let asked = ""; w.confirm = m => { asked = m; return false; };
  const victim = prow2[0].querySelector(".name").firstChild.textContent;
  click(prow2[0]); await sleep(300);
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Remove")); await sleep(500);
  check(/Remove/.test(asked) && /trash/.test(asked), "Remove asks first and says it goes to the trash");
  check((await api("/items")).items.some(i => i.name === victim), "saying no keeps it in the pantry");
  w.confirm = () => true;
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Remove")); await sleep(1000);
  check(!(await api("/items")).items.some(i => i.name === victim), "saying yes removes it");
  click($('#view .icon-btn[aria-label^="Trash"]')); await sleep(800);
  check(/Trash/.test($("#sheet").textContent) && $("#sheet").textContent.includes(victim), "the trash lists it");
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Restore")); await sleep(800);
  check((await api("/items")).items.some(i => i.name === victim), "Restore puts it back in the pantry");
  $("#sheet").close ? $("#sheet").close() : $("#sheet").removeAttribute("open");
  await sleep(200); tab("pantry"); await sleep(800);
  const prow3 = w.document.querySelectorAll("#view .card .item");
  click(prow3[0]); await sleep(300);
  check($("#sheet").hasAttribute("open") && !bad($("#sheet").textContent) && /How much is left/.test($("#sheet").textContent) && !!$("#sheet .stepper"), "item sheet opens on 'how much is left'");
  $("#sheet").removeAttribute("open");
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Select")); await sleep(500);
  check(w.document.querySelectorAll('#view input[type=checkbox]').length >= 5 && !bad(view()), "select mode shows checkboxes");
  const boxes = [...w.document.querySelectorAll('#view .item input[type=checkbox]')];
  boxes[0].checked = true; boxes[0].dispatchEvent(new w.Event("change", { bubbles: true })); await sleep(500);
  const sel2 = [...w.document.querySelectorAll("#view select")].find(x => /Move/.test(x.textContent));
  check(sel2 && !sel2.disabled && /Move 1/.test(sel2.textContent), "selecting an item enables the Move menu");
  sel2.value = "counter"; sel2.dispatchEvent(new w.Event("change", { bubbles: true })); await sleep(1200);
  check(/counter/i.test(view()) && !bad(view()), "moved item now listed under counter");
  tab("dinner"); await sleep(1000);
  check(/This week/.test(view()) && !/Our meals \(/.test(view()) && !bad(view()), "dinner screen shows the week, not the setup lists");
  click([...w.document.querySelectorAll("#view button")].find(x => /Meals & family/.test(x.textContent))); await sleep(1000);
  check(/Our meals \(/.test($("#sheet").textContent) && /Family and who eats what/.test($("#sheet").textContent) && /Dinner reminder/.test($("#sheet").textContent),
    "'Meals & family' holds our meals, the family rules and the reminder");
  click($("#sheet .sheet-x")); await sleep(300);
  $("#sheet").removeAttribute("open");
  const listBefore = (await api("/list")).open.length;
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Plan the week")); await sleep(2500);
  const ns = $("#sheet");
  for (let n = 0; n < 30 && !/Not now|Done/.test([...ns.querySelectorAll("button")].map(b => b.textContent).join()); n++) await sleep(200);   // it opens after the plan
  check(ns.hasAttribute("open") && /What we need this week/.test(ns.textContent) && !bad(ns.textContent), "planning the week shows what we need");
  check((await api("/list")).open.length === listBefore, "and adds nothing to the shopping list by itself");
  // a dinner that surely needs shopping (the week's picks are random): the checklist ticks what's probably missing
  const jh = { method: "POST", headers: { "Content-Type": "application/json" } };
  const sm2 = await api("/meals", { ...jh, body: JSON.stringify({ name: "Smoke Test Supper", ingredients: ["zesty smoke sauce", "smoke noodles"] }) });
  const lastDay = nextDaysNode(7)[6];
  await api(`/plan/${lastDay}`, { ...jh, method: "PUT", body: JSON.stringify({ meal_id: sm2.id }) });
  w.whatWeNeedSheet([lastDay], "Smoke Test Supper");
  for (let n = 0; n < 30 && !/smoke noodles/.test(ns.textContent); n++) await sleep(200);
  const ticks = [...ns.querySelectorAll("input[type=checkbox]")].filter(x => x.checked);
  check(ticks.length >= 2 && /smoke noodles/.test(ns.textContent) && /zesty smoke sauce/.test(ns.textContent) && /for .*Smoke Test Supper/.test(ns.textContent), "a dinner's missing ingredients come ticked, with the dinner they're for");
  ticks.slice(1).forEach(x => { x.checked = false; x.dispatchEvent(new w.Event("change", { bubbles: true })); });
  const addB = [...ns.querySelectorAll("button")].find(x => /^Add 1 to the shopping list$/.test(x.textContent));
  check(!!addB, "unticking leaves 'Add 1 to the shopping list'");
  click(addB); await sleep(1000);
  check((await api("/list")).open.length === listBefore + 1, "tapping it adds just that one");
  ns.removeAttribute("open");
  const dayRows = [...w.document.querySelectorAll("#view .dayrow")];
  const planned = dayRows.filter(r => !/Not planned/.test(r.textContent));
  check(dayRows.length === 7 && planned.length === 7 && !bad(view()), `'Plan the week' plans all 7 nights (${planned.length})`);
  const friIdx = [0, 1, 2, 3, 4, 5, 6].find(i => new Date(Date.now() + SHIFT + i * 864e5).getDay() === 5);      // Friday is covered by the unit tests too
  check(/Marco's|Papa John's|Ledo's/.test(dayRows[friIdx].textContent), "Friday is takeout pizza night");
  const sheetText = () => $("#sheet").textContent, sbtn = t => [...w.document.querySelectorAll("#sheet button")].find(x => x.textContent.includes(t));
  const titleOn = async d => (await api(`/plan?days=${d}`)).days[0].plan?.title;
  const day1 = nextDaysNode(2)[1];
  click(dayRows[1]); await waitFor(() => /Change it/.test(sheetText()));
  check($("#sheet").hasAttribute("open") && /Let Ollie pick another/.test(sheetText()) && /Choose from our meals/.test(sheetText()) && !bad(sheetText()),
    "a planned day shows the meal, then 'Change it': Let Ollie pick another / Choose from our meals");
  check(!$("#sheet .meal-list"), "the meal list stays out of the way until asked for");
  const t0 = await titleOn(day1);
  const idea = () => $("#sheet .ollie-card .sugg-name")?.textContent;
  click(sbtn("Let Ollie pick another")); await waitFor(() => !!idea(), 20000);
  const s1 = idea();
  check(s1 && s1 !== t0 && /Ollie suggests/.test(sheetText()) && !!sbtn("Use it") && !!sbtn("Pick another") && (await titleOn(day1)) === t0,
    `'Let Ollie pick another' shows its idea (${s1}) right there, with Use it / Pick another, and changes nothing yet`);
  click(sbtn("Pick another")); await waitFor(() => idea() && idea() !== s1, 20000);
  const s2 = idea();
  check(s2 && s2 !== s1 && s2 !== t0, `'Pick another' brings a different idea (${s1} → ${s2})`);
  const passedMeal = (await api("/meals")).meals.find(m => m.name === s1);
  check(passedMeal && passedMeal.passed === 1, `and remembers that ${s1} was turned down`);
  click(sbtn("Use it")); await waitFor(() => !$("#sheet .ollie-card"), 10000);
  check((await titleOn(day1)) === s2 && $("#sheet .plan-card .sugg-name").textContent === s2, "'Use it' plans it and the card at the top shows it");
  click(sbtn("Choose from our meals")); await waitFor(() => /Choose dinner/.test(sheetText()));
  const picks = () => [...w.document.querySelectorAll("#sheet .meal-pick")];
  check(picks().length >= 10 && /Dinners at home/i.test($("#sheet .meal-list").textContent), "'Choose from our meals' lists our meals");
  const pb = $("#sheet .picker-box"); pb.value = "taco"; pb.dispatchEvent(new w.Event("input", { bubbles: true }));
  check(picks().length >= 1 && picks().every(x => /taco/i.test(x.textContent)), "typing narrows the list");
  click(picks()[0]); await waitFor(() => /Change it/.test(sheetText()));
  check(/taco/i.test(await titleOn(day1)) && /Change it/.test(sheetText()), "tapping one plans it right away and goes back to the night");
  click($("#sheet .sheet-x")); await sleep(300);
  // a dinner at home (breakfast for dinner only gets fruit if there is some, so it may have no side)
  const homeIds = new Set((await api("/meals")).meals.filter(m => m.kind === "home").map(m => m.id));
  const wk = (await api("/plan?days=" + nextDaysNode(7).join(","))).days;
  const homeIdx = wk.findIndex((d, i) => i > 0 && d.plan && homeIds.has(d.plan.meal_id));
  $("#sheet").replaceChildren();                      // the last sheet's rows are still in the closed dialog: don't click those
  const freshRow = () => [...w.document.querySelectorAll("#view .dayrow")][homeIdx];      // the rows were redrawn since dayRows was taken
  await waitFor(() => freshRow() && freshRow().textContent.includes(wk[homeIdx].plan.title));
  click(freshRow()); await waitFor(() => /Sides/.test(sheetText()));
  const chipsOf = () => [...w.document.querySelectorAll("#sheet .side-ideas button")];
  check(!$("#sheet .side-row") && chipsOf().length >= 3 && /learns what goes with/.test(sheetText()) && !!sbtn("More sides…"),
    `a dinner has no side until Ollie learns one, just ideas (${chipsOf().map(c => c.textContent).join(", ")})`);
  const sideIdea = chipsOf()[0].textContent.replace("+ ", "");
  click(chipsOf()[0]); await waitFor(() => !!$("#sheet .side-row"));
  check($("#sheet .side-row") && $("#sheet .side-row").textContent.includes(sideIdea), `tapping an idea adds it (${sideIdea})`);
  click(sbtn("More sides…"));
  await waitFor(() => /type a side/.test($("#sheet input[type=text]")?.placeholder || ""), 15000);
  check(/Add a side/.test($("#sheet").textContent) && !bad($("#sheet").textContent), "'More sides…' opens the side picker");
  const si = $("#sheet input[type=text]"); si.value = "Grandma's rolls"; si.dispatchEvent(new w.Event("input", { bubbles: true }));
  check(/Not listed\?/.test($("#sheet").textContent) && /We have it/.test($("#sheet").textContent) && $("#keepside")?.checked, "a side that isn't listed offers 'We have it' / 'Need to buy', saved to our sides");
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "We have it")); await sleep(1000);
  check(/Grandma's rolls/.test($("#sheet").textContent) && /We have it/.test($("#sheet").textContent), "it's added to the day, marked as one we have");
  check((await api("/meals")).meals.some(m => m.name === "Grandma's rolls" && m.kind === "side"), "and kept in our sides");
  click([...w.document.querySelectorAll("#sheet button")].find(x => (x.getAttribute("aria-label") || "") === "Take off Grandma's rolls")); await sleep(900);
  check(![...w.document.querySelectorAll("#sheet .side-row")].some(r => /Grandma's rolls/.test(r.textContent)) && /\+ Grandma's rolls/.test($("#sheet .side-ideas").textContent),
    "and can be taken off again (it stays an idea: it's one of our sides)");
  click(sbtn("Clear this night")); await waitFor(() => /Nothing planned yet/.test(sheetText()));
  check(/Let Ollie pick/.test(sheetText()) && !!$("#sheet .picker-box") && picks().length >= 10, "'Clear this night' empties it, and an empty night opens on Let Ollie pick and our meals");
  click($("#sheet .sheet-x")); await waitFor(() => /Not planned/.test(view()));
  check(/Not planned/.test(view()), "the week shows it as not planned");
  // a brand-new meal typed into a day, saved to "our meals" with ingredients
  click([...w.document.querySelectorAll("#view .dayrow")][homeIdx]); await waitFor(() => !!$("#sheet .picker-box"));
  const dm = $("#sheet .picker-box"); dm.value = "Zesty Test Spaghetti"; dm.dispatchEvent(new w.Event("input", { bubbles: true }));
  const kb = $("#keepmeal"); check(!!kb && /Use “Zesty Test Spaghetti”/.test(sheetText()), "typing a new meal offers 'Use …' and 'Also save it to our meals'");
  kb.checked = true; kb.dispatchEvent(new w.Event("change", { bubbles: true }));
  check(!$("#sheet textarea").hidden, "ticking it shows the ingredients box");
  $("#sheet textarea").value = "spaghetti noodles\nzesty sauce";
  click(sbtn("Use “Zesty")); await waitFor(() => /Change it/.test(sheetText()));
  click($("#sheet .sheet-x")); await waitFor(() => /Zesty Test Spaghetti/.test(view()));
  const saved = (await api("/meals")).meals.find(m => m.name === "Zesty Test Spaghetti");
  check(saved && saved.ingredients.join() === "spaghetti noodles,zesty sauce", "the new meal was saved to our meals with its ingredients");
  check(/Zesty Test Spaghetti/.test(view()), "and it is planned for that day");
  // "We made it" on today's meal takes the measured ingredient out of the pantry, and Undo puts it back
  await api("/items", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: "Test Tomato Sauce", location: "pantry", qty_num: 4, qty_unit: "lb" }) });
  await api("/meals", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: "Sauce Night", kind: "home", ingredients: ["3 pounds tomato sauce"] }) });
  const sm = (await api("/meals")).meals.find(m => m.name === "Sauce Night");
  const todayStr = nextDaysNode(1)[0];                  // home time, not UTC (after 8 PM it is already tomorrow in UTC)
  await api(`/plan/${todayStr}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ meal_id: sm.id }) });
  tab("pantry"); await sleep(300); tab("dinner"); await sleep(1000);
  click([...w.document.querySelectorAll("#view .dayrow")][0]); await sleep(800);
  const madeBtn = [...w.document.querySelectorAll("#sheet button")].find(x => /We made it/.test(x.textContent));
  check(!!madeBtn, "today's meal offers 'We made it'");
  click(madeBtn); await sleep(1200);
  const sauce = () => api("/items").then(r => r.items.find(i => i.name === "Test Tomato Sauce"));
  check((await sauce()).qty_num === 1, "tapping it takes 3 lb out of the 4 lb in the pantry");
  check($("#sheet").hasAttribute("open") && /Taken out of the pantry/.test($("#sheet").textContent), "and opens the check-in right away");
  const tr = await api("/items/trash");
  check(tr.meals.some(m => m.name === "Sauce Night" && m.used.length === 1), "the trash lists it under Meals, with what it took");
  click([...w.document.querySelectorAll("#view .dayrow")][0]); await sleep(800);
  const ms = $("#sheet").textContent;
  check(/Made/.test(ms) && /Taken out of the pantry/.test(ms) && /4 lb → 1 lb/.test(ms), "the made sheet says what was used");
  check(!/Something easier|Let Ollie pick|Clear this night/.test(ms) && !$("#sheet .picker-box"), "and drops the planning buttons and the meal picker");
  const mb = t => [...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === t);
  click([...w.document.querySelectorAll("#sheet .star")][3]); click(mb("Hard"));
  $("#sheet input[type=text]").value = "Brody skipped the crusts";
  click(mb("Save")); await sleep(1200);
  const sauceMeal = (await api("/meals")).meals.find(m => m.name === "Sauce Night");
  check(sauceMeal.likes === 4 && sauceMeal.effort === "hard", "Done saved 4 stars and 'hard' on the meal");
  check((await api(`/plan?days=${todayStr}`)).days[0].plan.note === "Brody skipped the crusts" && (await sauce()).qty_num === 1, "and the note, without undoing the pantry");
  click([...w.document.querySelectorAll("#view .dayrow")][0]); await sleep(800);
  click(mb("Not made: put it all back")); await sleep(1000);
  check((await sauce()).qty_num === 4, "Undo puts it back");
  check(/Not made/.test([...w.document.querySelectorAll("#view .dayrow")][0].textContent), "and the day says Not made (8 PM leaves it alone)");
  // "Something easier" on a day: ideas or somewhere to order from, one tap swaps it in
  click([...w.document.querySelectorAll("#view .dayrow")][2]); await sleep(800);
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent.startsWith("Something easier"))); await sleep(1200);
  const es = $("#sheet");
  const pickBtns = [...es.querySelectorAll("button.primary")];
  check(/Something easier/.test(es.textContent) && pickBtns.length >= 1 && !bad(es.textContent), `'Make it easier' offers ${pickBtns.length} ideas`);
  const pickedName = pickBtns[0].closest(".card").querySelector(".sugg-name").textContent;
  click(pickBtns[0]); await sleep(1200);
  check([...w.document.querySelectorAll("#view .dayrow")][2].textContent.includes(pickedName), `tapping one plans ${pickedName} for that day`);
  // "How was it?" after a finished dinner
  const nyDay = off => new Date(Date.now() + SHIFT + off * 864e5).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  const rm = (await api("/meals")).meals.find(m => m.kind === "home");
  await api(`/plan/${nyDay(-1)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ meal_id: rm.id }) });
  tab("pantry"); await sleep(300); tab("dinner"); await sleep(1200);
  check(/marked made at 8 PM/.test(view()) && view().includes(rm.name), "the day after, an untouched dinner shows as marked made at 8 PM");
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Check in")); await sleep(1200);
  click([...w.document.querySelectorAll("#sheet .star")][3]);
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Save")); await sleep(1500);
  check(!/marked made at 8 PM/.test(view()) && (await api("/meals")).meals.find(m => m.id === rm.id).likes === 4, "checking in with 4 stars saves the rating and clears the card");
  const ask = [...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Give me ideas");
  click(ask); await sleep(1500);
  const first3 = [...w.document.querySelectorAll("#view .card")].filter(c => /We're making this|We're ordering this/.test(c.textContent) && !/Tonight/.test(c.textContent)).map(c => c.querySelector(".sugg-name").textContent);
  check(first3.length === 3 && !bad(view()), `dinner shows 3 ideas: ${first3.join(", ")}`);
  click([...w.document.querySelectorAll("#view .chip")].find(x => /different/.test(x.textContent))); await sleep(1500);
  const second3 = [...w.document.querySelectorAll("#view .card")].filter(c => /We're making this|We're ordering this/.test(c.textContent) && !/Tonight/.test(c.textContent)).map(c => c.querySelector(".sugg-name").textContent);
  check(second3.length === 3 && !second3.some(n => first3.includes(n)), "'something different' gives new ideas");
  const ideaCards = [...w.document.querySelectorAll("#view .card")].filter(c => /We're making this|We're ordering this/.test(c.textContent) && !/Tonight/.test(c.textContent));
  click(ideaCards[0].querySelector("button.primary")); await sleep(1200);
  check(!/Something different/.test(view()) && !/Want something else tonight/.test(view()), "'we're making this' clears the ideas (dinner's settled)");
  await sleep(500);
  check($("#sheet").hasAttribute("open") && /Anything run out\?/.test($("#sheet").textContent) && !bad($("#sheet").textContent), "the check-in asks 'anything run out?'");
  const more = $("#sheet details"); more.open = true; more.dispatchEvent(new w.Event("toggle")); await sleep(800);
  const inSheet = [...w.document.querySelectorAll('#sheet input[type=checkbox]')];
  check(inSheet.length >= 3, `sheet lists pantry items to pick from (${inSheet.length})`);
  const before = (await api("/items")).items.length;
  inSheet[0].checked = true; inSheet[0].dispatchEvent(new w.Event("change", { bubbles: true }));
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Save")); await sleep(1000);
  const after = (await api("/items")).items.length;
  check(after === before - 1, `ticking one item and saving removes it (${before} -> ${after})`);

  tab("chat"); await sleep(800);
  check(w.document.body.dataset.view === "chat", "each tab sets its own theme");
  check(/Ask Ollie/.test(view()) && !bad(view()), "chat screen renders, titled with the assistant's name");
  check(/Everyone has their own chat with Ollie/.test(view()) && !$("#view textarea"), "a phone with no name asks who it is before showing a chat");
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Choose your name")); await sleep(800);
  check($("#sheet").hasAttribute("open") && /Who's this\?/.test($("#sheet").textContent) && !bad($("#sheet").textContent), "'Choose your name' asks who you are");
  check(["Sean", "Elizabeth", "Brody", "Emma", "Keegan"].every(n => $("#sheet").textContent.includes(n)), "the sheet offers the family's names");
  click([...w.document.querySelectorAll("#sheet .chip")].find(x => x.textContent === "Elizabeth")); await waitFor(() => !!$("#view textarea"));
  check(/Chatting as Elizabeth/.test(view()) && /Elizabeth/.test(w.document.cookie), "the name is remembered (storage and cookie)");
  check([...w.document.querySelectorAll("#view .chip")].some(x => /What can we make tonight/.test(x.textContent)), "an empty chat offers suggestions");
  $("#view textarea").value = "we're out of milk";
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Send")); await sleep(1800);
  check(/we're out of milk/.test(view()) && /put that on the board/.test(view()) && !bad(view()), "chat shows the question and the answer");
  check(/Ollie · /.test(view()), "Ollie's replies are labelled Ollie");
  check(!$("#sheet").hasAttribute("open") && /Elizabeth · /.test(view()), "the message is tagged 'Elizabeth'");
  const switchTo = async n => { click([...w.document.querySelectorAll("#view button")].find(x => /Chatting as /.test(x.textContent))); await sleep(800);
    click([...w.document.querySelectorAll("#sheet .chip")].find(x => x.textContent === n)); await waitFor(() => new RegExp("Chatting as " + n).test(view())); await sleep(500); };
  await switchTo("Sean");
  check(/Chatting as Sean/.test(view()) && !/we're out of milk/.test(view()), "tapping 'Chatting as' switches to Sean's own chat, without Elizabeth's");
  await switchTo("Elizabeth");
  check(/we're out of milk/.test(view()), "and back to Elizabeth's");
  const act = [...w.document.querySelectorAll("#view .acts button")].find(x => /Add to the board: milk/.test(x.textContent));
  check(!!act, "the answer offers an 'add to the board' button");
  click(act); await sleep(1200);
  check((await api("/board")).open.some(i => i.text === "milk") && !w.document.querySelector("#view .acts"), "tapping it adds milk to the board and the buttons go away");
  const msgCount = w.document.querySelectorAll("#view .msg").length;
  click(w.document.querySelector("#view .msg.me")); await sleep(300);
  check(!w.document.querySelector("#view button.msgdel"), "a quick tap on a message does nothing");
  const hold = el => el.dispatchEvent(new w.MouseEvent("pointerdown", { bubbles: true, clientX: 50, clientY: 50 }));
  hold([...w.document.querySelectorAll("#view .chatlog .msg")].pop()); await sleep(700);         // not just the first one
  const own = w.document.querySelector("#view button.msgdel.danger");
  check(own && own.getAttribute("aria-label") === "Clear this message" && w.document.querySelector("#view .msg.picked") === [...w.document.querySelectorAll("#view .chatlog .msg")].pop(),
    "holding Ollie's last message offers Clear for just that one");
  click(w.document.querySelector('#view .msgmenu button[aria-label="Cancel"]')); await sleep(300);
  check(!w.document.querySelector("#view .msgmenu"), "Cancel closes the buttons");
  hold([...w.document.querySelectorAll("#view .chatlog .msg")].pop()); await sleep(700);
  const tapEl = el => { for (const t of ["pointerdown", "pointerup", "click"]) el.dispatchEvent(new w.MouseEvent(t, { bubbles: true, clientX: 50, clientY: 50 })); };
  tapEl(w.document.querySelector("#view .msg.picked")); await sleep(700);
  check(!w.document.querySelector("#view .msgmenu"), "a tap puts it back");
  w.document.querySelector("#view .msg.me").dispatchEvent(new w.MouseEvent("pointerdown", { bubbles: true, clientX: 50, clientY: 50 })); await sleep(700);
  const del = w.document.querySelector("#view button.msgdel.danger");
  const labels = [...w.document.querySelectorAll("#view .msgmenu button")].map(b => b.getAttribute("aria-label"));
  check(del && labels.join() === "Clear this and Ollie's answer,Copy,Cancel" && del.querySelector("svg"), `press and hold shows trash, copy and cancel icons (${labels.join(" / ")})`);
  click(del); await sleep(1000);
  check(w.document.querySelectorAll("#view .msg").length === msgCount - 2 && !/we're out of milk/.test(view()) && !/put that on the board/.test(view()),
    "Clear removes the message and Ollie's answer to it");

  tab("list"); await sleep(1000);
  const listText = view();
  check(/Shopping list/.test(listText) && /Dairy & eggs/.test(listText) && /from the board/.test(listText) && !bad(listText), "list shows board items grouped by aisle");
  const li = $("#view input[type=text]"); li.value = "bananas";
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Add")); await sleep(1000);
  check(/Produce/.test(view()) && /bananas/.test(view()), "adding 'bananas' files it under Produce");
  // weekly regulars: add one, it lands on the list tagged weekly; remove it again
  const regs = [...w.document.querySelectorAll("#view details")].find(d => /Manage weekly regulars/.test(d.textContent)); check(!!regs, "list has a 'Manage weekly regulars' card");
  const rin = [...w.document.querySelectorAll("#view details input[type=text]")].pop(); rin.value = "Coke Zero";
  click([...w.document.querySelectorAll("#view details button")].find(x => x.textContent === "Add")); await sleep(1200);
  check(/Coke Zero/.test(view()) && /weekly/.test(view()) && /Manage weekly regulars \(1\)/.test(view()), "a new regular goes on this week's list");
  click([...w.document.querySelectorAll("#view details button")].find(x => /Stop buying weekly/.test(x.getAttribute("aria-label") || ""))); await sleep(1000);
  check(/Manage weekly regulars \(0\)/.test(view()), "a regular can be removed");
  // photo button: the AI names things, the user ticks, then they land on the list
  check(!!$("label.photo-btn") && !!$("#listcam"), "list has a photo button next to Add");
  const realFetch = w.fetch;
  w.fetch = (u, o) => /list\/photo/.test(String(u)) ? Promise.resolve({ ok: true, status: 200, json: async () => ({ items: [{ name: "dish soap", note: "" }, { name: "odd thing", note: "label unreadable" }] }) }) : realFetch(u, o);
  w.shrink = async f => f;                              // jsdom has no image support
  w.photoToList([new w.File([png], "p.png", { type: "image/png" })], null); await sleep(800);
  const ps = $("#sheet");
  const pnames = [...ps.querySelectorAll("input[type=text]")].map(x => x.value);
  check(pnames.includes("dish soap") && pnames.includes("odd thing"), "photo sheet lists what the AI saw");
  const pcb = [...ps.querySelectorAll("input[type=checkbox]")];
  check(pcb[0].checked && !pcb[1].checked, "sure items are ticked, unsure ones are not");
  click([...ps.querySelectorAll("button")].find(x => /^Add 1 to the list/.test(x.textContent))); await sleep(1000);
  w.fetch = realFetch;
  check(/dish soap/.test(view()) && !/odd thing/.test(view()), "ticked item from the photo is on the list");
  for (let n = 0; n < 10; n++) {                       // the list redraws after each tick, so find the next box each time
    const cb = [...w.document.querySelectorAll("#view .rowx input[type=checkbox]")].find(x => !x.checked);
    if (!cb) break;
    cb.checked = true; cb.dispatchEvent(new w.Event("change", { bubbles: true })); await sleep(600);
  }
  await sleep(600);
  check(/In the cart/.test(view()) && /Everything's in the cart/.test(view()), "ticking everything moves it to the cart");
  check((await api("/board")).open.length === 0, "ticking in the store ticks the board too");
  click([...w.document.querySelectorAll("#view button")].find(x => x.textContent === "Done shopping")); await sleep(500);
  check($("#sheet").hasAttribute("open") && /Put it away/.test($("#sheet").textContent) && !bad($("#sheet").textContent), "'done shopping' asks what to put away");
  const pBefore = (await api("/items")).items.length;
  click([...w.document.querySelectorAll("#sheet button")].find(x => x.textContent === "Save")); await sleep(1000);
  const pAfter = (await api("/items")).items.length;
  check(pAfter > pBefore && /Nothing on the list/.test(view()), `finishing the trip adds food to the pantry (${pBefore} -> ${pAfter}) and empties the list`);
  // the Dinner screen is one Monday-to-Sunday week: dates on top, arrows or a swipe between weeks, one button for the week on show
  const fmt = d => new Date(d + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" });
  const wkDays = nextDaysNode(7), nextWk = nextDaysNode(14).slice(7);
  const dinnerNow = async () => { tab("list"); await sleep(200); tab("dinner"); await waitFor(() => !!$("#view .weekcard")); await sleep(200); };
  const wkBtn = () => $("#view .weekcard .plan-gaps, #view .weekcard .primary.big");
  const arrow = l => $(`#view .week-arrow[aria-label="${l}"]`);
  await dinnerNow();
  const dates = () => $("#view .week-dates").textContent, word = () => $("#view .week-word").textContent;
  check(word() === "This week" && dates().startsWith(fmt(wkDays[0])) && dates().includes(fmt(wkDays[6]).split(" ").pop()), `the week is titled with its dates (${word()}, ${dates()})`);
  check([...w.document.querySelectorAll("#view .dayrow .daylabel")].length === 7 && /^Today/.test($("#view .dayrow .daylabel").textContent), "it lists Monday to Sunday, starting with today (it's Monday here)");
  check(wkBtn() && /Replan the week/.test(wkBtn().textContent), `a planned week offers '${wkBtn() && wkBtn().textContent}'`);
  const thisTitles = (await api("/plan?days=" + wkDays.join(","))).days.map(d => d.plan && d.plan.title).join("|");
  click(arrow("Next week")); await waitFor(() => word() === "Next week");
  check(word() === "Next week" && dates().startsWith(fmt(nextWk[0])) && !!$("#view .week-back"), `the next arrow shows next week (${dates()}) with a way back`);
  check(wkBtn() && /^Plan the week$/.test(wkBtn().textContent) && [...w.document.querySelectorAll("#view .dayrow")].every(r => /Not planned/.test(r.textContent)), "an empty week offers 'Plan the week'");
  check(!/Made tonight|Tonight/.test($("#view .weekcard").textContent) && !!$("#view .tonight, #view .ideas"), "tonight stays on top of the screen while another week shows");
  click(wkBtn()); await waitFor(() => $("#sheet").hasAttribute("open"), 20000);
  const nextPlan = (await api("/plan?days=" + nextWk.join(","))).days;
  check(nextPlan.every(d => d.plan), "'Plan the week' plans the 7 nights of the week on show");
  check((await api("/plan?days=" + wkDays.join(","))).days.map(d => d.plan && d.plan.title).join("|") === thisTitles, "and leaves this week alone");
  check(/What we need next week/.test($("#sheet").textContent), "then shows what we need next week");
  $("#sheet").removeAttribute("open");
  await waitFor(() => wkBtn() && /Replan the week/.test(wkBtn().textContent));
  check(/Replan the week/.test(wkBtn().textContent), "once planned, next week's button becomes 'Replan the week'");
  let clearAsked = ""; w.confirm = m => { clearAsked = m; return true; };
  click($("#view .weekcard .clear-week")); await waitFor(() => wkBtn() && /^Plan the week$/.test(wkBtn().textContent));
  w.confirm = () => true;
  check(/^Clear the plan for /.test(clearAsked) && (await api("/plan?days=" + nextWk.join(","))).days.every(d => !d.plan), "'Clear the week' empties next week after asking");
  check((await api("/plan?days=" + wkDays.join(","))).days.map(d => d.plan && d.plan.title).join("|") === thisTitles && !$("#view .weekcard .clear-week"), "and leaves this week alone, with nothing left to clear");
  click(wkBtn()); await waitFor(() => $("#sheet").hasAttribute("open"), 20000); $("#sheet").removeAttribute("open");
  await waitFor(() => wkBtn() && /Replan the week/.test(wkBtn().textContent));
  click($("#view .week-back")); await waitFor(() => word() === "This week");
  check(word() === "This week" && !$("#view .week-back"), "'Back to this week' returns");
  const swipe = (dx, dy = 0) => {
    const card = $("#view .weekcard"), pt = (t, x, y) => { const e = new w.Event(t, { bubbles: true }); const p = [{ clientX: x, clientY: y }]; e.touches = t === "touchend" ? [] : p; e.changedTouches = p; card.dispatchEvent(e); };
    pt("touchstart", 200, 300); pt("touchend", 200 + dx, 300 + dy);
  };
  swipe(-120, 10); await waitFor(() => word() === "Next week");
  check(word() === "Next week", "swiping left goes to next week");
  swipe(120, 10); await waitFor(() => word() === "This week");
  check(word() === "This week", "and swiping right goes back");
  swipe(-30, 0); await sleep(300); swipe(-120, 150); await sleep(300);
  check(word() === "This week", "a short swipe, or one that is mostly scrolling, stays put");
  for (let n = 0; n < 12 && !arrow("Next week").disabled; n++) { click(arrow("Next week")); await sleep(500); }
  check(arrow("Next week").disabled && /In 4 weeks/.test(word()), `weeks ahead stop at a month out (${word()})`);
  click($("#view .week-back")); await waitFor(() => word() === "This week");
  // part way through the week: days gone by are history, the button plans only what's ahead
  w.skewDays = 2; await dinnerNow();                    // pretend it's Wednesday
  const nights = () => [...w.document.querySelectorAll("#view .dayrow")];
  check(/^Today/.test(nights()[2].querySelector(".daylabel").textContent) && /Yesterday/.test(nights()[1].querySelector(".daylabel").textContent), "on Wednesday, Wednesday is Today and Tuesday is Yesterday");
  for (const d of wkDays.slice(2)) await api(`/plan/${d}`, { method: "DELETE" });
  await dinnerNow();
  check(wkBtn() && /^Plan the rest of the week$/.test(wkBtn().textContent), `with Wednesday to Sunday empty the button says '${wkBtn() && wkBtn().textContent}'`);
  check(!/Not planned/.test(nights()[0].textContent) && nights().slice(2).every(r => /Not planned/.test(r.textContent)), "Monday and Tuesday keep their dinners; the rest are open");
  click(wkBtn()); await waitFor(() => $("#sheet").hasAttribute("open"), 20000);
  const rest = (await api("/plan?days=" + wkDays.join(","))).days;
  check(rest.every(d => d.plan) && rest[0].plan.title === thisTitles.split("|")[0] && rest[1].plan.title === thisTitles.split("|")[1], "it plans Wednesday to Sunday and doesn't touch Monday or Tuesday");
  $("#sheet").removeAttribute("open");
  w.skewDays = 0;
  const boardHtml = await fetch(BASE + "/board").then(r => r.text());
  check(/board\.js/.test(boardHtml) && /kiosk/.test(boardHtml), "the tablet page is served with its script");
  console.log(failed ? `\n${failed} FAILED` : "\nall web checks passed");
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error("ERROR", e); process.exit(2); });
