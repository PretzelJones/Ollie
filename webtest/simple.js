// The web app with pantry tracking off (run.sh turns it off after smoke.js): three tabs, the week's checklist with
// amounts and reasons, "What we keep", usual sides, and a shopping trip with no "put it away" step.
require("fake-indexeddb/auto");
const { JSDOM } = require("jsdom");
const BASE = process.env.BASE, TOKEN = process.env.TOKEN;
const SHIFT = Number(process.env.WEBTEST_SHIFT_MS || 0);     // the checks run as if today were Monday noon (see serve_at_noon.py)
const nextDaysNode = n => [...Array(n)].map((_, i) => new Date(Date.now() + SHIFT + i * 864e5).toLocaleDateString("en-CA", { timeZone: "America/New_York" }));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const waitFor = async (fn, ms = 5000) => { const t = Date.now(); while (Date.now() - t < ms) { if (fn()) return true; await sleep(100); } return false; };
const api = (p, o = {}) => fetch(BASE + "/v1" + p, { ...o, headers: { Authorization: "Bearer " + TOKEN, "Content-Type": "application/json", ...(o.headers || {}) } }).then(r => r.json());
let failed = 0;
const check = (ok, msg) => { console.log((ok ? "ok   " : "FAIL ") + msg); if (!ok) failed++; };
const bad = t => /\[object|\bnull\b|\bundefined\b|NaN/.test(t);

(async () => {
  const cfg = await api("/config");
  check(cfg.pantry === false, "server says pantry tracking is off");
  // two dinners that both want ground beef, and rice kept on hand
  const meals = (await api("/meals")).meals, byName = n => meals.find(m => m.name === n);
  await api(`/meals/${byName("Tacos").id}`, { method: "PATCH", body: JSON.stringify({ ingredients: ["2 lb ground beef", "taco shells", "rice"] }) });
  await api(`/meals/${byName("Cheeseburgers and Fries").id}`, { method: "PATCH", body: JSON.stringify({ ingredients: ["1 lb ground beef", "hamburger buns"] }) });
  const days = nextDaysNode(7);
  for (const d of days) await fetch(`${BASE}/v1/plan/${d}`, { method: "DELETE", headers: { Authorization: "Bearer " + TOKEN } });
  await api(`/plan/${days[1]}`, { method: "PUT", body: JSON.stringify({ meal_id: byName("Tacos").id }) });
  await api(`/plan/${days[2]}`, { method: "PUT", body: JSON.stringify({ meal_id: byName("Cheeseburgers and Fries").id }) });
  await api("/kitchen/on-hand", { method: "POST", body: JSON.stringify({ name: "Rice" }) });
  for (const i of (await api("/list")).open) await fetch(`${BASE}/v1/list/${i.id}`, { method: "DELETE", headers: { Authorization: "Bearer " + TOKEN } });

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
      w.confirm = () => true; w.scrollTo = () => {};
    },
  });
  const w = dom.window, $ = s => w.document.querySelector(s), $$ = s => [...w.document.querySelectorAll(s)], view = () => $("#view").textContent, sheet = () => $("#sheet").textContent;
  const click = el => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
  const btn = (t, root = w.document) => [...root.querySelectorAll("button")].find(b => b.textContent.includes(t));
  const tab = n => click($(`#tabs button[data-tab="${n}"]`));
  await sleep(1500);

  const shown = [...w.document.querySelectorAll("#tabs button")].filter(b => !b.hidden).map(b => b.querySelector(".tab-label").textContent);
  check(shown.join() === "Dinner,List,Board,Ollie", `four tabs: ${shown.join(", ")}`);
  check(/This week/.test(view()) && !/marked at 8 PM/.test(view()) && !bad(view()), "Dinner shows the week cleanly");

  click(btn("What we need this week")); await waitFor(() => !!$("#sheet .need-row"));
  check(/Untick anything we already have/.test(sheet()), "the checklist says to untick what we have");
  const beef = [...w.document.querySelectorAll("#sheet .need-row")].find(r => /ground beef/.test(r.textContent));
  check(beef && /3 lb/.test(beef.textContent) && /for /.test(beef.textContent), "ground beef for both dinners is added up to 3 lb");
  const rice = [...w.document.querySelectorAll("#sheet .need-row")].find(r => /^rice/i.test(r.querySelector(".name").textContent));
  check(rice && /Always have/.test(rice.textContent) && !rice.querySelector("input").checked, "rice is under Probably have, marked Always have, not ticked");

  click(btn("Things we always have")); await sleep(800);
  check(/What we keep/.test(sheet()) && /Always on hand/.test(sheet()) && /Use up this week/.test(sheet()), "'Things we always have' opens What we keep");
  const add = [...w.document.querySelectorAll("#sheet input")][1];
  add.value = "Ground beef"; click(btn("Add", $("#sheet").querySelectorAll(".row")[2])); await sleep(800);
  check((await api("/kitchen")).use_up.some(u => u.name === "Ground beef"), "Use up this week takes ground beef");
  click(btn("‹ Back")); await waitFor(() => /Using up/.test(sheet()));
  const beef2 = [...w.document.querySelectorAll("#sheet .need-row")].find(r => /ground beef/.test(r.textContent));
  check(beef2 && /Using up/.test(beef2.textContent), "back on the checklist, ground beef now says Using up");
  await api("/kitchen/use-up?name=Ground%20beef", { method: "DELETE" });

  // add the ticked ones
  $("#sheet").removeAttribute("open"); await sleep(200); click(btn("What we need this week")); await waitFor(() => !!btn("to the shopping list", $("#sheet")));
  click(btn("to the shopping list")); await sleep(1000);
  const L = await api("/list");
  const line = L.open.find(i => i.name === "ground beef");
  check(line && /^3 lb · for /.test(line.qty_text) && !L.open.some(i => /^rice$/i.test(i.name)), `the list gets 3 lb of ground beef and no rice (${line && line.qty_text})`);

  // a side: usual sides to pick from
  await sleep(300);
  click([...w.document.querySelectorAll("#view .dayrow")][1]); await waitFor(() => /Sides/.test(sheet()));
  check(/Sides/.test(sheet()) && !/We made it/.test(sheet()), "the day sheet shows Sides");
  check(btn("Done", $("#sheet .sheet-foot")) && /saved as you make them/.test($("#sheet .sheet-foot").textContent) && $("#sheet .sheet-x")?.getAttribute("aria-label") === "Close", "the day sheet ends with a Done that says changes are already saved, and keeps its ✕");
  const planBefore = JSON.stringify((await api("/plan?days=" + days.join(","))).days.map(d => [d.plan && d.plan.title, d.made]));
  $("#sheet").dispatchEvent(new w.MouseEvent("click", { bubbles: true, clientX: 5, clientY: 5 })); await sleep(500);   // the dimmed background
  check(!$("#sheet").hasAttribute("open") && JSON.stringify((await api("/plan?days=" + days.join(","))).days.map(d => [d.plan && d.plan.title, d.made])) === planBefore,
    "tapping outside closes it and changes nothing");
  $("#sheet").replaceChildren(); await sleep(300);     // the closed sheet still holds its rows: wait for the new ones
  click([...w.document.querySelectorAll("#view .dayrow")][1]); await waitFor(() => /Sides/.test(sheet()));
  click(btn("Done", $("#sheet .sheet-foot"))); await sleep(500);
  check(!$("#sheet").hasAttribute("open") && JSON.stringify((await api("/plan?days=" + days.join(","))).days.map(d => [d.plan && d.plan.title, d.made])) === planBefore, "Done closes the night and changes nothing");
  $("#sheet").replaceChildren(); await sleep(300);
  click([...w.document.querySelectorAll("#view .dayrow")][1]); await waitFor(() => /Sides/.test(sheet()));
  click(btn("More sides…")); await waitFor(() => /Other ideas/.test(sheet()));
  check(/Other ideas/.test(sheet()) && /Mashed potatoes/.test(sheet()) && /Search or type a side/.test($("#sheet input").placeholder), "the side picker offers other ideas");
  $("#sheet").removeAttribute("open");

  // the meal view rates with a row of stars (difficulty stays a list)
  const rm2 = (await api("/meals")).meals.find(m => m.kind === "home" && m.likes == null);
  w.mealSheet(rm2); await waitFor(() => /Edit meal/.test(sheet()));
  check($$("#sheet .stars .star").length === 5 && !$$("#sheet select").some(s => /Leave as is/.test(s.textContent)) && /Tap a star/.test(sheet()), "the meal view rates with five stars, not a list");
  click($$("#sheet .stars .star")[2]); click(btn("Save", $("#sheet"))); await sleep(800);
  check((await api("/meals")).meals.find(m => m.id === rm2.id).likes === 3, "tapping the third star and Save gives it 3 stars");
  const rm3 = (await api("/meals")).meals.find(m => m.id === rm2.id);
  w.mealSheet(rm3); await waitFor(() => /Edit meal/.test(sheet()));
  check($$('#sheet .stars .star[aria-pressed="true"]').length === 3, "opening it again shows the 3 stars");
  click(btn("Save", $("#sheet"))); await sleep(800);
  check((await api("/meals")).meals.find(m => m.id === rm2.id).likes === 3, "saving without touching the stars leaves the rating alone");

  // a meal's usual sides: pick one we already have, or type a new one and it is kept as one of our sides
  const ms = (await api("/meals")).meals, mm = ms.find(m => m.kind === "home" && !(m.usual_sides || []).length);
  w.mealSheet(mm); await waitFor(() => $("#sheet .usual-sides select:not([hidden])"));
  const pickSide = $("#sheet .usual-sides select");
  check(pickSide && [...pickSide.options].some(o => o.value === "Garlic bread"), "a meal's usual sides can be picked from the sides we have");
  pickSide.value = "Garlic bread"; pickSide.dispatchEvent(new w.Event("change")); await sleep(600);
  check(/Garlic bread/.test($("#sheet .usual-sides").textContent) && !([...$("#sheet .usual-sides select").options].some(o => o.value === "Garlic bread")), "picking one adds it, and it leaves the list");
  const typed = $("#sheet .usual-sides input"); typed.value = "Sweet potato fries";
  click(btn("Add", $("#sheet .usual-sides"))); await sleep(600);
  check(/Sweet potato fries/.test($("#sheet .usual-sides").textContent) && (await api("/meals")).meals.some(m => m.kind === "side" && m.name === "Sweet potato fries"), "a side typed in is added and kept as one of our sides");
  $("#sheet").removeAttribute("open");

  // Meals & family has What we keep
  click(btn("Meals & family")); await waitFor(() => !!btn("What we keep", $("#sheet")));
  check(!!btn("What we keep", $("#sheet")), "Meals & family has What we keep");
  check(/Our sides \(\d+\)/.test(sheet()), "Meals & family has Our sides, apart from Our meals");
  check(/Planning rules \(0\)/.test(sheet()) && /Just tell Ollie/.test(sheet()), "Meals & family has Planning rules, with how to add one");
  click($("#sheet .sheet-x")); await sleep(300);
  const rule = await api("/plan-rules", { method: "POST", body: JSON.stringify({ text: "Sundays: 4 or 5 stars, hard to make", days: [6], min_stars: 4, effort: ["hard"] }) });
  click(btn("Meals & family")); await waitFor(() => /Planning rules \(1\)/.test(sheet()));
  check(/Sundays: 4 or 5 stars, hard to make/.test(sheet()) && /Sundays · 4\+ stars · hard/.test(sheet()), "a saved rule shows with what it checks");
  click(btn("Tell Ollie a rule", $("#sheet"))); await waitFor(() => /Choose your name/.test(view()));
  check(/Everyone has their own chat with Ollie/.test(view()) && !$("#view textarea"), "with no name on this phone, the chat asks who it is first");
  w.localStorage.setItem("who", JSON.stringify("Sean")); tab("dinner"); await sleep(300); tab("chat");
  await waitFor(() => !!$("#view textarea"));
  check(!$("#sheet").hasAttribute("open") && $("#view textarea").value === "New rule: ", "'Tell Ollie a rule' opens the chat ready to type");
  await fetch(`${BASE}/v1/plan-rules/${rule.id}`, { method: "DELETE", headers: { Authorization: "Bearer " + TOKEN } });

  // shopping: tick, Done shopping, no put-away sheet
  tab("list"); await sleep(1200);
  const box = [...w.document.querySelectorAll("#view .rowx input[type=checkbox]")].find(c => /ground beef/.test(c.getAttribute("aria-label")));
  box.dispatchEvent(new w.Event("change", { bubbles: true })); await sleep(1000);
  click(btn("Done shopping")); await sleep(1000);
  check(!$("#sheet").hasAttribute("open") && !/Put it away/.test(sheet()), "Done shopping finishes the trip without a put-away step");
  const k = await api("/kitchen");
  check(k.bought.some(b => b.name === "ground beef"), "what was bought shows under Bought lately");

  // two nights picked by hand: "Plan N empty days" fills only the others
  tab("dinner"); await waitFor(() => !!$("#view .plan-gaps"));
  const gapBtn = $("#view .plan-gaps");
  check(gapBtn && /Plan the 5 empty days/.test(gapBtn.textContent) && /Replan the whole week/.test(view()), `the week offers '${gapBtn && gapBtn.textContent}'`);
  click(gapBtn); await waitFor(() => !$("#view .plan-gaps") && $("#sheet").hasAttribute("open"), 20000);
  const wk = (await api("/plan?days=" + days.join(","))).days;
  check(wk.every(d => d.plan) && wk[1].plan.title === "Tacos" && wk[2].plan.title === "Cheeseburgers and Fries", "it plans the empty nights and keeps the two picked by hand");
  check(/What we need this week/.test(sheet()), "then shows What we need this week");
  $("#sheet").removeAttribute("open");

  // someone having something else tonight; the same swap on a second night is offered as a rule
  const swapDays = days.slice(3, 5);
  for (const d of swapDays) await api(`/plan/${d}`, { method: "PUT", body: JSON.stringify({ meal_id: byName("Tacos").id }) });
  tab("dinner"); await waitFor(() => $("#view .dayrow"));
  click([...w.document.querySelectorAll("#view .dayrow")][3]); await waitFor(() => !!btn("Someone's having something else", $("#sheet")));
  click(btn("Someone's having something else", $("#sheet"))); await waitFor(() => /Having something else/.test(sheet()));
  click([...w.document.querySelectorAll("#sheet .chip")].find(x => x.textContent === "Brody"));
  $("#sheet input[type=text]").value = "Chicken nuggets"; click(btn("Save", $("#sheet"))); await waitFor(() => /Brody has Chicken nuggets/.test(sheet()));
  check(/Brody has Chicken nuggets/.test(sheet()) && /Just this night/.test(sheet()), "a swap for one night shows on the night");
  check(!(await api("/plan?days=" + days.join(","))).learned_swaps.length, "one swap isn't a pattern yet");
  $("#sheet").removeAttribute("open");
  await api(`/plan/${swapDays[1]}/swaps`, { method: "POST", body: JSON.stringify({ person: "Brody", instead: "chicken nuggets" }) });
  tab("list"); await sleep(300); tab("dinner"); await waitFor(() => !!$("#view .swap-rule"));
  check($("#view .swap-rule") && /Brody has chicken nuggets with Tacos/.test($("#view .swap-rule").textContent) && /2 nights/.test($("#view .swap-rule").textContent),
    "the same swap twice: Ollie offers to make it a rule");
  click(btn("Make it a rule", $("#view .swap-rule"))); await waitFor(() => !$("#view .swap-rule"));
  const made = (await api("/family")).rules.find(r => r.person === "Brody" && r.keyword === "tacos");
  check(made && made.swap_text === "chicken nuggets" && made.swap_items.join() === "chicken nuggets" && !$("#view .swap-rule"), "saving it makes the rule and the card goes away");
  await fetch(`${BASE}/v1/rules/${made.id}`, { method: "DELETE", headers: { Authorization: "Bearer " + TOKEN } });

  // the Board: anyone can add, and it lands on the shopping list
  w.localStorage.setItem("who", JSON.stringify("Emma"));
  tab("board"); await waitFor(() => /Board/.test(view()) && !!$("#view input[type=text]"));
  check(/Anyone can add/.test(view()) && /Posting as Emma/.test(view()) && !bad(view()), "the Board tab is back for everyone");
  $("#view input[type=text]").value = "Goldfish crackers"; click(btn("Add", $("#view"))); await waitFor(() => /Goldfish crackers/.test(view()));
  check(/Goldfish crackers/.test(view()) && (await api("/list")).open.some(i => i.name === "Goldfish crackers" && i.source === "board"), "adding to the Board puts it on the shopping list");
  check($("#board-badge") && !$("#board-badge").hidden, "the Board tab shows a count");

  tab("chat"); await sleep(1200);
  check(/Ask about dinner, the plan or the list/.test(view()) || /dinner or the list/.test($("#view textarea").placeholder), "the chat talks about dinner and the list, not the pantry");
  check(/Chatting as Emma/.test(view()) && /You can ask Ollie questions and add things to the board/.test(view()) && /What's for dinner tonight/.test(view()) && !/Plan the rest of the week/.test(view()),
    "a kid's chat says it can ask and add to the board, with suggestions to match");
  const scroller = $("#view .chatscroll");
  check(scroller && scroller.querySelector(".chatlog") && !scroller.contains($("#view h1")) && !scroller.contains($("#view .composer")),
    "chat messages scroll in their own box, between the title and the message box");

  console.log(failed ? `${failed} FAILED` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
