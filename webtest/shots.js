// Takes phone-size screenshots (dark mode, like Sean's iPhone) of the main screens into $OUT.
const { chromium } = require("playwright");
const BASE = process.env.BASE, TOKEN = process.env.TOKEN, OUT = process.env.OUT;
const hdr = { Authorization: "Bearer " + TOKEN, "Content-Type": "application/json" };
const post = (p, b) => fetch(BASE + "/v1" + p, { method: "POST", headers: hdr, body: JSON.stringify(b) }).then(r => r.json());
(async () => {
  const longNote = "Large tub that looks nearly empty, with only a thin layer left at the bottom. The size text on the label is too small to read.";
  for (const [n, loc, q, u, note] of [["Dannon Light + Fit Original Vanilla fat free yogurt", "fridge", 0.5, null, longNote],
      ["Great Value 100% Pure Pumpkin (canned)", "pantry", 3, "cans", "one in front and one behind it, possibly more"],
      ["La Banderita corn tortillas", "fridge", 1, "package", "tortilla count not visible"], ["Whole milk", "fridge", 1, "gallon", null],
      ["Great Value Jumbo Shells pasta", "pantry", 6, "oz", null]])
    await post("/items", { name: n, location: loc, qty_num: q, qty_unit: u, qty_note: note });
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark", isMobile: true, hasTouch: true });
  await ctx.addInitScript(t => { try { localStorage.setItem("token", JSON.stringify(t)); } catch {} }, TOKEN);
  const page = await ctx.newPage();
  page.on("pageerror", e => console.log("PAGE ERROR", e.message));
  await page.goto(BASE + "/"); await page.waitForTimeout(1200);
  const shot = async n => { await page.waitForTimeout(500); await page.screenshot({ path: `${OUT}/${n}.png` }); console.log("saved", n); };
  await shot("1-capture");
  await page.click('#tabs button[data-tab="pantry"]'); await shot("2-pantry");
  await page.fill("#view input[type=search]", "pum"); await page.waitForTimeout(800); await shot("2b-pantry-search"); await page.click("#view .search-clear"); await page.waitForTimeout(800);
  await page.click("text=Select"); await shot("3-pantry-select");
  await page.click("#view .tool-link[aria-pressed=true]");
  await page.click("text=Dannon"); await shot("4-edit-sheet");
  await page.keyboard.press("Escape");
  for (const [m, ing] of [["Tacos", ["ground beef", "taco shells", "shredded cheese", "lettuce"]],
                          ["Cheeseburgers and Fries", ["ground beef", "hamburger buns", "cheese slices", "frozen fries"]],
                          ["Mommy's Pizza", ["pizza dough", "pizza sauce", "shredded mozzarella"]]]) {
    const meal = (await (await fetch(BASE + "/v1/meals", { headers: hdr })).json()).meals.find(x => x.name === m);
    await fetch(BASE + "/v1/meals/" + meal.id, { method: "PATCH", headers: hdr, body: JSON.stringify({ ingredients: ing }) });
  }
  await post("/rules", { person: "Brody", keyword: "burger", swap_text: "Hot dog on a bun", swap_items: ["hot dogs", "hot dog buns"] });
  await post("/rules", { person: "Emma", keyword: "pizza", home_only: true, swap_text: "Ramen or chicken nuggets, with fruit", swap_items: ["ramen noodles"] });
  await post("/rules", { person: "Brody", keyword: "chili" });
  await page.click('#tabs button[data-tab="dinner"]'); await shot("5-dinner");
  await page.click("text=Plan the week"); await page.waitForTimeout(2500);
  // make the week show the interesting cases
  const days = await page.evaluate(() => nextDays(7));
  await fetch(BASE + "/v1/plan/" + days[1], { method: "PUT", headers: hdr, body: JSON.stringify({ title: "Cheeseburgers and Fries" }) });
  await fetch(BASE + "/v1/plan/" + days[2], { method: "PUT", headers: hdr, body: JSON.stringify({ title: "Mommy's Pizza" }) });
  await fetch(BASE + "/v1/plan/" + days[3], { method: "PUT", headers: hdr, body: JSON.stringify({ title: "Chili", kind: "custom" }) });
  await page.click('#tabs button[data-tab="list"]'); await page.click('#tabs button[data-tab="dinner"]'); await shot("6-week");
  await page.locator(".dayrow").nth(1).click(); await page.waitForTimeout(800); await shot("7-day-sheet");
  await page.keyboard.press("Escape");
  await page.click("summary:has-text('Family and who eats what')"); await page.waitForTimeout(400);
  await page.locator("summary:has-text('Family and who eats what')").scrollIntoViewIfNeeded(); await shot("8-family");
  await page.click("summary:has-text('Family and who eats what')");
  await page.keyboard.press("Escape");
  page.on("dialog", d => d.accept("Elizabeth"));
  for (const t of ["diapers", "paper towels", "Kids want the strawberry yogurt again"]) await post("/board", { text: t, author: "Sean" });
  await page.click('#tabs button[data-tab="board"]'); await shot("9-board");
  await page.click('#tabs button[data-tab="chat"]'); await shot("10-chat-empty");
  await page.fill("#view textarea", "We're out of milk. What can I make tonight with the shells?");
  await page.click("text=Send"); await page.waitForTimeout(500);
  await shot("10b-who");
  await page.click("#sheet .chip:has-text('Elizabeth')"); await page.waitForTimeout(1200); await page.click(".msg.me"); await page.waitForTimeout(300); await shot("11-chat");
  for (const n of ["bananas", "ground beef", "paper towels", "eggs"]) await post("/list", { name: n });
  await post("/list", { name: "chicken nuggets", store: "sams", qty_text: "big bag" });
  await page.click('#tabs button[data-tab="list"]'); await shot("13-list");
  await page.locator(".rowx .name", { hasText: /^eggs/ }).first().click(); await shot("13b-item-ads"); await page.keyboard.press("Escape");
  await page.click("details.card summary:has-text('ads')"); await page.waitForTimeout(300);
  await page.click(".rowx:has-text(' on sale') >> nth=0"); await shot("13c-giant");
  await page.click("summary:has-text('weekly ad')"); await page.waitForTimeout(600);
  await page.click("button.adbtn >> nth=1"); await page.waitForTimeout(600);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await shot("13d-giant-ad");
  await page.click(".chips.scroll .chip >> nth=0");
  await page.click(".rowx input[type=checkbox] >> nth=0"); await page.waitForTimeout(500);
  await page.click(".rowx input[type=checkbox] >> nth=0"); await page.waitForTimeout(500);
  await page.click("text=Done shopping"); await shot("14-put-away");
  await page.keyboard.press("Escape");
  const tab = await browser.newContext({ viewport: { width: 820, height: 1180 }, deviceScaleFactor: 1, colorScheme: "light", hasTouch: true });
  const tp = await tab.newPage();
  tp.on("pageerror", e => console.log("PAGE ERROR", e.message));
  tp.on("dialog", d => d.accept("Emma"));
  await tp.goto(BASE + "/board#code=kids"); await tp.waitForTimeout(1000);
  await tp.click("text=+ Name"); await tp.waitForTimeout(400);
  await tp.fill(".kiosk-input", "chocolate milk"); await tp.click(".kiosk-add"); await tp.waitForTimeout(800);
  await tp.screenshot({ path: `${OUT}/12-tablet.png` }); console.log("saved 12-tablet");
  const blocked = await tp.evaluate(async () => (await fetch("/v1/items", { headers: { Authorization: "Bearer kids" } })).status);
  console.log("tablet code on /v1/items ->", blocked);
  // the same main screens in light mode
  const lctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "light", isMobile: true, hasTouch: true });
  await lctx.addInitScript(t => { try { localStorage.setItem("token", JSON.stringify(t)); } catch {} }, TOKEN);
  const lp = await lctx.newPage();
  await lp.goto(BASE + "/"); await lp.waitForTimeout(1000);
  for (const t of ["dinner", "board", "chat", "list", "capture", "review", "pantry"]) {
    await lp.click(`#tabs button[data-tab="${t}"]`); await lp.waitForTimeout(700);
    await lp.screenshot({ path: `${OUT}/light-${t}.png` });
  }
  console.log("saved light-*");
  await browser.close();
})().catch(e => { console.error("ERROR", e); process.exit(2); });
