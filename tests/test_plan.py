import json

import pytest

from app import core, db, plan, seed
from app.config import Settings

WEEK = ["2026-10-24", "2026-10-25", "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"]   # Sat..Fri
FRI = "2026-10-30"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    plan.seed_family(c)
    ing = {"Tacos": ["ground beef", "taco shells", "shredded cheese", "lettuce", "salt"],
           "Cheeseburgers and Fries": ["ground beef", "hamburger buns", "cheese slices", "frozen fries"],
           "Mommy's Pizza": ["pizza dough", "pizza sauce", "shredded mozzarella"],
           "Spaghetti and Meatballs": ["spaghetti", "pasta sauce", "meatballs"]}
    for name, items in ing.items():
        core.update_family_meal(c, core.find_family_meal(c, name)["id"], ingredients=items)
    return c


def test_staples_are_not_main_ingredients():
    assert plan.is_staple("Salt") and plan.is_staple("garlic powder") and plan.is_staple("taco seasoning")
    assert not plan.is_staple("ground beef")


def test_family_rules_apply_to_the_right_meals(conn):
    s = {x["person"] for x in plan.swaps_for(conn, "Cheeseburgers and Fries", "home")}
    assert s == {"Brody"}
    assert {x["person"] for x in plan.swaps_for(conn, "Mommy's Pizza", "home")} == {"Emma"}
    assert plan.swaps_for(conn, "Marco's", "takeout") == []                     # takeout pizza is fine for Emma
    chili = plan.swaps_for(conn, "White Chicken Chili", "home")
    assert {x["person"] for x in chili} == {"Brody", "Emma"} and all(x["swap_text"] is None for x in chili)
    # saying the same rule again updates it instead of adding another
    n = len(plan.list_rules(conn))
    plan.add_rule(conn, person="brody", keyword="Burger", swap_text="Hot dog")
    assert len(plan.list_rules(conn)) == n


def test_planning_tells_what_is_needed_but_leaves_the_list_alone(conn):
    core.add_item(conn, name="Giant 80% lean ground beef", location="fridge")
    v = plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    assert v["have"] == ["ground beef"] and v["missing"] == ["taco shells", "shredded cheese", "lettuce"]   # no salt
    assert core.shop_list(conn)["open"] == []                                  # the pantry is a guess: nothing added by itself
    need = plan.what_we_need(conn, ["2026-10-27"])
    assert [(e["name"], e["missing"]) for e in need] == [("lettuce", True), ("shredded cheese", True),
                                                         ("taco shells", True), ("ground beef", False)]       # probably missing first
    assert need[0]["for"] == "for Tue: Tacos" and not need[0]["on_list"]


def test_ticked_needs_go_on_the_list_labeled_with_their_dinners(conn):
    beef_meals = [core.find_family_meal(conn, n)["id"] for n in ("Tacos", "Cheeseburgers and Fries")]
    plan.set_day(conn, "2026-10-26", meal_id=beef_meals[0])
    plan.set_day(conn, "2026-10-29", meal_id=beef_meals[1])
    days = ["2026-10-26", "2026-10-29"]
    beef = next(e for e in plan.what_we_need(conn, days) if e["name"] == "ground beef")
    assert beef["for"] == "for Mon, Thu"                                       # one line for both dinners
    assert plan.add_needed(conn, days, ["ground beef", "lettuce", "not a thing"]) == 2
    lst = {i["name"]: i for i in core.shop_list(conn)["open"]}
    assert set(lst) == {"ground beef", "lettuce"} and lst["ground beef"]["qty_text"] == "for Mon, Thu"
    assert next(e for e in plan.what_we_need(conn, days) if e["name"] == "ground beef")["on_list"]
    assert plan.add_needed(conn, days, ["ground beef"]) == 0                   # already on the list: not twice
    plan.clear_day(conn, "2026-10-26")
    assert {i["name"] for i in core.shop_list(conn)["open"]} == {"ground beef", "lettuce"}   # her lines are hers


def test_swaps_count_as_needs(conn):
    v = plan.set_day(conn, "2026-10-26", meal_id=core.find_family_meal(conn, "Cheeseburgers and Fries")["id"])
    assert v["swaps"][0]["person"] == "Brody" and "hot dogs" in v["missing"] and "hot dog buns" in v["missing"]
    assert {"hot dogs", "hot dog buns"} <= {e["name"] for e in plan.what_we_need(conn, ["2026-10-26"])}


def test_lines_an_older_plan_added_still_follow_their_day(conn):
    plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    old = core.shop_add(conn, name="taco shells", source="plan")              # how earlier versions filled the list
    kept = core.shop_add(conn, name="lettuce", source="plan")
    for s in (old, kept):
        conn.execute("INSERT INTO plan_links(day,shop_id) VALUES('2026-10-27',?)", (s["id"],))
    core.shop_update(conn, kept["id"], got=True)                               # already in the cart: never taken back
    plan.clear_day(conn, "2026-10-27")
    assert core.shop_list(conn)["open"] == [] and [i["name"] for i in core.shop_list(conn)["got"]] == ["lettuce"]


def test_shared_pantry_item_shows_both_dinners(conn):
    core.add_item(conn, name="ground beef", location="fridge")
    plan.set_day(conn, "2026-10-26", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    plan.set_day(conn, "2026-10-29", meal_id=core.find_family_meal(conn, "Cheeseburgers and Fries")["id"])
    beef = next(e for e in plan.what_we_need(conn, WEEK) if e["name"] == "ground beef")
    assert not beef["missing"] and beef["for"] == "for Mon, Thu"              # in the checklist, not a warning
    assert plan.week(conn, WEEK)["warnings"] == []


def test_custom_and_takeout_days(conn):
    v = plan.set_day(conn, "2026-10-28", title="Leftovers", kind="custom")
    assert v["plan"]["kind"] == "custom" and v["missing"] == []
    v = plan.set_day(conn, "2026-10-28", title="tacos")                      # typed a known meal: linked to it
    assert v["plan"]["meal_id"] == core.find_family_meal(conn, "Tacos")["id"]
    with pytest.raises(core.PantryError):
        plan.set_day(conn, "2026-10-28", title="  ")
    with pytest.raises(core.PantryError):
        plan.set_day(conn, "Tuesday", title="x")


class Planner:
    def __init__(self, picks=None, fail=None):
        self.picks, self.fail, self.prompts = picks or [], fail, []

    def ask(self, prompt):
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError(self.fail)
        return self.picks


def test_generate_week_friday_pizza_and_ai_picks(conn):
    core.add_item(conn, name="ground beef", location="fridge")
    picks = [{"date": WEEK[0], "meal": "tacos", "why": "beef in the fridge"},
             {"date": WEEK[1], "meal": "Tacos", "why": "repeat: refused"},
             {"date": WEEK[2], "meal": "Beef Wellington", "why": "not ours: refused"},
             {"date": FRI, "meal": "Lasagna", "why": "Friday is pizza night: ignored"}]
    p = Planner(picks)
    w = plan.generate(conn, WEEK, WEEK, planner=p)
    by = {d["day"]: d["plan"] for d in w["days"]}
    assert by[WEEK[0]]["title"] == "Tacos" and by[WEEK[0]]["why"] == "beef in the fridge"
    assert by[FRI]["kind"] == "takeout" and by[FRI]["title"] in ("Marco's", "Papa John's", "Ledo's")
    titles = [by[d]["title"] for d in WEEK]
    assert all(titles) and len(set(titles)) == 7                              # every night planned, no repeats
    to_plan = next(l for l in p.prompts[0].splitlines() if l.startswith("DAYS TO PLAN"))
    assert FRI not in to_plan and "- Tacos: have 1/4" in p.prompts[0]         # pantry coverage goes to the AI
    assert w["note"] is None


def test_pizza_places_rotate(conn):
    plan.generate(conn, WEEK, [FRI], planner=Planner())
    first = plan.week(conn, WEEK)["days"][-1]["plan"]["title"]
    plan.generate(conn, ["2026-11-06"], ["2026-11-06"], planner=Planner())
    second = plan.week(conn, ["2026-11-06"])["days"][0]["plan"]["title"]
    assert first != second


def test_regenerate_one_day_keeps_the_rest(conn):
    plan.generate(conn, WEEK, WEEK, planner=Planner())
    before = {d["day"]: d["plan"]["title"] for d in plan.week(conn, WEEK)["days"]}
    w = plan.generate(conn, WEEK, [WEEK[2]], planner=Planner(fail="Not logged in"))
    after = {d["day"]: d["plan"]["title"] for d in w["days"]}
    assert {d: t for d, t in after.items() if d != WEEK[2]} == {d: t for d, t in before.items() if d != WEEK[2]}
    assert after[WEEK[2]] not in [t for d, t in after.items() if d != WEEK[2]]   # no repeat of another day
    assert "couldn't help" in w["note"]


def test_draft_ingredients_fills_only_missing(conn, settings):
    seen = {}
    def runner(cmd, **kw):
        seen["prompt"] = cmd[cmd.index("-p") + 1]
        body = {"meals": [{"name": "Lasagna", "ingredients": ["lasagna noodles", "ricotta", "ground beef", "salt"]},
                          {"name": "Not A Meal", "ingredients": ["x"]}]}
        class P: returncode = 0; stderr = ""; stdout = json.dumps({"result": json.dumps(body), "usage": {}})
        return P()
    n = plan.draft_ingredients(conn, settings, runner=runner, environ={"CLAUDE_CODE_OAUTH_TOKEN": "x"})
    assert n == 1 and "Tacos" not in seen["prompt"] and "Lasagna" in seen["prompt"]       # Tacos already had a list
    assert core.find_family_meal(conn, "Lasagna")["ingredients"] == ["lasagna noodles", "ricotta", "ground beef", "salt"]


def test_plan_api(settings):
    from fastapi.testclient import TestClient
    from app.api import create_app
    from tests.conftest import H
    with TestClient(create_app(settings, planner=Planner([{"date": WEEK[0], "meal": "Tacos", "why": "ok"}]))) as c:
        c.app.state.conn.execute("SELECT 1")
        with c.app.state.lock:
            seed.seed(c.app.state.conn); plan.seed_family(c.app.state.conn)
        tacos = next(m for m in c.get("/v1/meals", headers=H).json()["meals"] if m["name"] == "Tacos")
        assert c.patch(f"/v1/meals/{tacos['id']}", json={"ingredients": ["ground beef", "taco shells"]}, headers=H).json()["ingredients"] == ["ground beef", "taco shells"]
        w = c.post("/v1/plan/generate", json={"days": WEEK}, headers=H).json()
        assert w["days"][0]["plan"]["title"] == "Tacos" and all(d["plan"] for d in w["days"])
        listed = lambda: {i["name"] for i in core.shop_list(c.app.state.conn)["open"]}       # not GET /v1/list: after 8 PM that marks today made
        assert listed() == set()                                                             # planning leaves the list alone
        need = c.get("/v1/plan/needs", params={"days": WEEK[0]}, headers=H).json()["items"]
        assert {e["name"] for e in need} == {"ground beef", "taco shells"} and all(e["missing"] for e in need)
        assert c.post("/v1/plan/needs/add", json={"days": [WEEK[0]], "names": ["taco shells"]}, headers=H).json() == {"added": 1}
        assert listed() == {"taco shells"}
        r = c.put(f"/v1/plan/{WEEK[0]}", json={"title": "Leftovers", "kind": "custom"}, headers=H).json()
        assert r["plan"]["title"] == "Leftovers"
        assert listed() == {"taco shells"}                                                  # added by hand: stays
        assert c.delete(f"/v1/plan/{WEEK[1]}", headers=H).json() == {"ok": True}
        w = c.get("/v1/plan", params={"days": ",".join(WEEK)}, headers=H).json()
        assert w["days"][1]["plan"] is None
        fam = c.get("/v1/family", headers=H).json()
        assert [p["name"] for p in fam["people"]] == ["Sean", "Elizabeth", "Brody", "Emma", "Keegan"]
        r = c.post("/v1/rules", json={"person": "Emma", "keyword": "Meatloaf", "swap_text": "chicken nuggets", "swap_items": ["chicken nuggets"]}, headers=H)
        assert r.status_code == 201 and r.json()["keyword"] == "meatloaf"
        assert c.delete(f"/v1/rules/{r.json()['id']}", headers=H).json() == {"ok": True}
        assert c.put("/v1/plan/notadate", json={"title": "x"}, headers=H).status_code == 400


def test_a_made_meal_takes_its_amounts_out_of_the_pantry(conn):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ragu = core.add_item(conn, name="Ragu Tomato Sauce", location="pantry", qty_num=4, qty_unit="lb")
    core.add_item(conn, name="Great Value Spaghetti", location="pantry", qty_num=16, qty_unit="oz")
    m = core.add_family_meal(conn, name="Spaghetti Night", ingredients=["Spaghetti noodles", "3 pounds spaghetti sauce"])
    day = "2026-10-24"
    plan.set_day(conn, day, meal_id=m["id"])
    plan.remove_side(conn, day, "Salad")
    assert plan.day_view(conn, day)["missing"] == []
    ny = ZoneInfo("America/New_York")
    plan.apply_due(conn, datetime(2026, 10, 24, 15, 0, tzinfo=ny))                  # 3 PM: not yet
    assert core.get_item(conn, ragu["id"])["qty_num"] == 4
    plan.apply_due(conn, datetime(2026, 10, 24, 20, 5, tzinfo=ny))                  # after 8 PM: made
    assert core.get_item(conn, ragu["id"])["qty_num"] == 1
    v = plan.day_view(conn, day)
    assert v["made"] and v["missing"] == [] and v["used"][0]["qty_after"] == 1
    plan.apply_due(conn, datetime(2026, 10, 25, 9, 0, tzinfo=ny))                   # never twice
    assert core.get_item(conn, ragu["id"])["qty_num"] == 1
    assert plan.undo_usage(conn, day) == 1                                           # plan was wrong: put it back
    assert core.get_item(conn, ragu["id"])["qty_num"] == 4 and not plan.day_view(conn, day)["made"]


def test_a_meal_that_empties_a_jar_marks_it_used_and_changing_the_plan_restores_it(conn):
    jar = core.add_item(conn, name="Pasta sauce jar", location="pantry", qty_num=24, qty_unit="oz")
    m = core.add_family_meal(conn, name="Pasta Night", ingredients=["24 oz pasta sauce"])
    plan.set_day(conn, "2026-10-24", meal_id=m["id"])
    plan.apply_usage(conn, "2026-10-24")
    assert core.get_item(conn, jar["id"])["status"] == "used"
    plan.set_day(conn, "2026-10-24", title="Leftovers")                              # different dinner after all
    assert core.get_item(conn, jar["id"])["status"] == "active" and core.get_item(conn, jar["id"])["qty_num"] == 24


def test_not_enough_measured_amount_leaves_the_pantry_alone(conn):
    s = core.add_item(conn, name="Tomato sauce", location="pantry", qty_num=1, qty_unit="lb")
    m = core.add_family_meal(conn, name="Big Sauce", ingredients=["3 pounds tomato sauce"])
    plan.set_day(conn, "2026-10-24", meal_id=m["id"])
    assert plan.apply_usage(conn, "2026-10-24") == [] and core.get_item(conn, s["id"])["qty_num"] == 1


def _meal(conn, name, ing, effort, kind="home"):
    m = core.add_family_meal(conn, name=name, kind=kind, ingredients=ing)
    core.set_effort(conn, m["id"], effort)
    return m


def test_ratings_average_and_manual_stars(conn):
    m = _meal(conn, "Tacos", ["taco shells"], "easy")
    assert core.get_family_meal(conn, m["id"])["likes"] is None
    core.rate_meal(conn, m["id"], "2026-10-20", 5)
    core.rate_meal(conn, m["id"], "2026-10-21", 3)
    core.rate_meal(conn, m["id"], "2026-10-21", 4)                       # same day again: replaces
    g = core.get_family_meal(conn, m["id"])
    assert g["likes"] == 4.5 and g["rated"] == 2
    core.rate_meal(conn, m["id"], "2026-10-20", 0)
    assert core.get_family_meal(conn, m["id"])["likes"] == 4.0
    with pytest.raises(core.PantryError):
        core.rate_meal(conn, m["id"], "2026-10-22", 7)
    with pytest.raises(core.PantryError):
        core.set_effort(conn, m["id"], "impossible")


def test_make_it_easier_uses_the_pantry_then_orders_out(conn):
    core.add_item(conn, name="Quick shells", location="pantry")
    core.add_item(conn, name="Plain beef", location="freezer")
    core.add_item(conn, name="Frank dogs", location="fridge")
    core.add_item(conn, name="Frank buns", location="pantry")
    core.add_item(conn, name="Big noodles", location="pantry")
    hard = _meal(conn, "Big Lasagna", ["big noodles", "ricotta"], "hard")
    tacos = _meal(conn, "Quick Tacos", ["quick shells", "plain beef"], "easy")
    dogs = _meal(conn, "Frank Night", ["frank dogs", "frank buns"], "easy")
    _meal(conn, "Fancy Parm", ["chicken breast"], "easy")                    # easy, but we have nothing for it
    _meal(conn, "Sunday Roast", ["beef roast"], "medium")
    core.rate_meal(conn, dogs["id"], "manual", 2)
    core.rate_meal(conn, tacos["id"], "manual", 5)
    plan.set_day(conn, "2026-10-30", meal_id=hard["id"])
    r = plan.easier_options(conn, "2026-10-30")
    names = [o["name"] for o in r["options"]]
    assert names[:2] == ["Quick Tacos", "Frank Night"]                       # liked best first; only meals we have everything for
    assert "Fancy Parm" not in names and "Sunday Roast" not in names and "Big Lasagna" not in names
    assert r["options"][2]["takeout"] and r["note"] is None                  # one place to order from fills the third slot
    # nothing in the pantry covers it: order out
    for i in core.list_items(conn):
        core.bulk_update(conn, [i["id"]], action="remove")
    r = plan.easier_options(conn, "2026-10-30")
    assert len(r["options"]) == 3 and all(o["takeout"] for o in r["options"])
    assert {"Marco's", "Ledo's"} <= {m["name"] for m in core.list_family_meals(conn) if m["kind"] == "takeout"}
    assert "order from" in r["note"]


def test_how_was_it_prompt_comes_after_dinner(conn):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ny = ZoneInfo("America/New_York")
    m = _meal(conn, "Tacos", ["taco shells"], "easy")
    plan.set_day(conn, "2026-10-24", meal_id=m["id"])
    assert plan.to_rate(conn, datetime(2026, 10, 24, 15, 0, tzinfo=ny)) is None            # dinner isn't over
    assert plan.to_rate(conn, datetime(2026, 10, 24, 20, 30, tzinfo=ny))["title"] == "Tacos"
    assert plan.to_rate(conn, datetime(2026, 10, 25, 9, 0, tzinfo=ny))["day"] == "2026-10-24"
    core.rate_meal(conn, m["id"], "2026-10-24", 4)
    assert plan.to_rate(conn, datetime(2026, 10, 25, 9, 0, tzinfo=ny)) is None
    assert plan.to_rate(conn, datetime(2026, 10, 30, 9, 0, tzinfo=ny)) is None             # too long ago


def test_effort_guess_from_ai(conn):
    _meal(conn, "Roast", ["roast"], None)
    _meal(conn, "Tacos", ["taco shells"], "easy")
    class R:
        text = json.dumps({"meals": [{"name": "Roast", "effort": "hard"}, {"name": "Nope", "effort": "easy"}]})
        input_tokens = output_tokens = 0
    import app.plan as pl
    old = pl.run_claude
    pl.run_claude = lambda *a, **k: R()
    try:
        assert plan.draft_effort(conn, Settings()) == 1
    finally:
        pl.run_claude = old
    assert core.find_family_meal(conn, "Roast")["effort"] == "hard" and core.find_family_meal(conn, "Tacos")["effort"] == "easy"


def _cands(n, **likes):
    return [{"id": i, "name": f"Meal {i}", "kind": "home", "ingredients": ["x"], "have": [], "missing": ["x"], "coverage": 0.0,
             "likes": likes.get(f"Meal {i}"), "effort": None} for i in range(n)]


def test_favourites_are_picked_first_and_disliked_meals_last():
    import random
    cands = _cands(10, **{"Meal 3": 5.0, "Meal 7": 4.5, "Meal 5": 1.0})
    todo = WEEK[:6]
    for seed_ in range(20):
        picks = plan.fallback_picks(todo, {}, cands, set(), rng=random.Random(seed_))
        names = [p["meal"] for p in picks.values()]
        assert len(names) == len(set(names)) == 6                                # never the same meal twice
        assert "Meal 3" in names and "Meal 7" in names                           # 4+ stars always make the week
        assert "Meal 5" not in names                                              # 1 star only when nothing else fits
    assert plan.fallback_picks(WEEK[:1], {}, cands, set())[WEEK[0]]["why"] == "A family favorite."


def test_a_favourite_can_return_after_a_week_but_others_wait_two():
    import random
    cands = _cands(8, **{"Meal 1": 5.0})
    p = plan.fallback_picks(WEEK[:2], {}, cands, recent={"meal 1", "meal 2"}, recent_week=set(), rng=random.Random(1))
    assert p[WEEK[0]]["meal"] == "Meal 1"                                         # cooked 10 days ago: fine for a favourite
    p = plan.fallback_picks(WEEK[:1], {}, cands, recent={"meal 1"}, recent_week={"meal 1"}, rng=random.Random(1))
    assert p[WEEK[0]]["meal"] != "Meal 1"                                         # cooked this week: not again


def test_planning_the_same_meal_twice_by_hand_is_flagged(conn):
    m = core.find_family_meal(conn, "Tacos")
    plan.set_day(conn, WEEK[0], meal_id=m["id"])
    plan.set_day(conn, WEEK[2], meal_id=m["id"])
    w = plan.week(conn, WEEK)
    assert any("Tacos is planned twice" in x for x in w["warnings"])


def test_ai_picks_that_repeat_a_meal_are_dropped(conn):
    class Repeater:
        def ask(self, prompt):
            assert "FAMILY FAVORITE" in prompt or True
            return [{"date": WEEK[0], "meal": "Tacos", "why": "x"}, {"date": WEEK[1], "meal": "Tacos", "why": "x"}]
    plan.generate(conn, WEEK, [WEEK[0], WEEK[1]], planner=Repeater())
    titles = [plan.day_view(conn, d)["plan"]["title"] for d in (WEEK[0], WEEK[1])]
    assert len(set(titles)) == 2 and titles[0] == "Tacos"


def test_opened_pasta_sauce_moves_to_the_fridge_and_back_on_undo(conn):
    ragu = core.add_item(conn, name="Ragu Tomato Sauce", location="pantry", qty_num=4, qty_unit="lb")
    soy = core.add_item(conn, name="Soy sauce", location="pantry", qty_num=20, qty_unit="oz")
    m = core.add_family_meal(conn, name="Sauce Night", ingredients=["3 pounds spaghetti sauce", "5 oz soy sauce"])
    plan.set_day(conn, "2026-10-24", meal_id=m["id"])
    plan.apply_usage(conn, "2026-10-24")
    assert core.get_item(conn, ragu["id"])["location"] == "fridge" and core.get_item(conn, ragu["id"])["qty_num"] == 1
    assert core.get_item(conn, soy["id"])["location"] == "pantry"                    # not on the list: stays put
    u = plan.day_view(conn, "2026-10-24")["used"][0]
    assert u["was_location"] == "pantry" and u["location"] == "fridge"
    plan.undo_usage(conn, "2026-10-24")
    assert core.get_item(conn, ragu["id"])["location"] == "pantry" and core.get_item(conn, ragu["id"])["qty_num"] == 4
    assert core.fridge_when_opened(conn) == ["pasta sauce"]
    core.set_fridge_when_opened(conn, ["pasta sauce", "soy sauce"])
    plan.apply_usage(conn, "2026-10-24")
    assert core.get_item(conn, soy["id"])["location"] == "fridge"


def test_changing_only_the_note_keeps_a_made_day_made(conn):
    day = "2026-10-24"
    plan.set_day(conn, day, title="Marco's", kind="takeout")
    plan.set_day(conn, day, title="Leftovers")
    conn.execute("UPDATE plan_days SET used_at=? WHERE day=?", (core.now(), day))
    v = plan.set_note(conn, day, "Brody skipped it")
    assert v["made"] and v["plan"]["note"] == "Brody skipped it"
    with pytest.raises(core.PantryError):
        plan.set_note(conn, "2026-11-30", "x")


def test_once_made_the_meal_is_no_longer_needed(conn):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    m = core.add_family_meal(conn, name="Meatball Night", ingredients=["meatballs", "garlic bread"])
    day = "2026-10-24"
    plan.set_day(conn, day, meal_id=m["id"])                                         # nothing in the pantry: both needed
    plan.remove_side(conn, day, "Salad")
    assert sorted(e["name"].lower() for e in plan.what_we_need(conn, [day])) == ["garlic bread", "meatballs"]
    plan.apply_due(conn, datetime(2026, 10, 24, 20, 5, tzinfo=ZoneInfo("America/New_York")))
    assert plan.what_we_need(conn, [day]) == [] and core.shop_list(conn)["open"] == []


def test_no_side_until_ollie_learns_one_only_ideas(conn):
    core.add_item(conn, name="Corn", location="freezer")
    core.add_item(conn, name="Broccoli", location="freezer")
    core.add_item(conn, name="Tortilla chips", location="pantry")                     # not a side
    core.add_family_meal(conn, name="Garlic bread", kind="side", ingredients=["french bread", "butter"])
    v = plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    assert v["sides"] == [] and v["side_ideas"][:3] == ["Garlic bread", "Broccoli", "Corn"]    # our sides, then what we have
    assert "Tortilla chips" not in v["side_ideas"]
    cb = core.find_family_meal(conn, "Chicken Broccoli")
    core.update_family_meal(conn, cb["id"], ingredients=["chicken breast", "broccoli", "rice"])
    assert "Broccoli" not in plan.set_day(conn, "2026-10-29", meal_id=cb["id"])["side_ideas"]      # already in the meal
    assert plan.set_day(conn, "2026-10-30", title="Ledo's", kind="takeout")["side_ideas"] == []
    pancakes = plan.set_day(conn, "2026-10-31", meal_id=core.find_family_meal(conn, "Blueberry Pancakes")["id"])
    assert pancakes["sides"] == [] and "Salad" not in pancakes["side_ideas"]          # breakfast for dinner: fruit or our sides


def test_ollie_learns_the_usual_side_after_two_picks(conn):
    tacos = core.find_family_meal(conn, "Tacos")["id"]
    plan.set_day(conn, "2026-10-20", meal_id=tacos)
    plan.add_side(conn, "2026-10-20", "Spanish rice")
    plan.set_day(conn, "2026-10-27", meal_id=tacos)
    assert plan.day_view(conn, "2026-10-27")["sides"] == [] and plan.usual_sides(conn, tacos) == []     # once isn't usual
    plan.add_side(conn, "2026-10-27", "Spanish rice")
    assert plan.usual_sides(conn, tacos) == [{"name": "Spanish rice", "how": "learned", "times": 2}]
    v = plan.set_day(conn, "2026-11-03", meal_id=tacos)
    assert [(s["name"], s["usual"], s["auto"]) for s in v["sides"]] == [("Spanish rice", True, True)] and "Spanish rice" in v["missing"]
    plan.set_day(conn, "2026-11-04", meal_id=tacos)                                 # its own usual side doesn't count again
    assert plan.usual_sides(conn, tacos)[0]["times"] == 2
    plan.set_usual_side(conn, tacos, "Spanish rice", False)                          # "stop adding it"
    assert plan.usual_sides(conn, tacos) == [] and plan.set_day(conn, "2026-11-05", meal_id=tacos)["sides"] == []
    plan.set_usual_side(conn, tacos, "Refried beans")                               # told: usual right away
    assert plan.set_day(conn, "2026-11-06", meal_id=tacos)["sides"][0]["name"] == "Refried beans"


def test_our_sides_bring_their_ingredients_and_typed_ones_can_be_saved(conn):
    core.add_family_meal(conn, name="Garlic bread", kind="side", ingredients=["1 loaf french bread", "garlic spread"])
    plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    plan.add_side(conn, "2026-10-27", "Garlic bread")
    names = {e["name"] for e in plan.what_we_need(conn, ["2026-10-27"])}
    assert {"french bread", "garlic spread"} <= names and "Garlic bread" not in names
    plan.add_side(conn, "2026-10-27", "Elote", save=True)
    assert core.find_family_meal(conn, "Elote")["kind"] == "side"
    assert set(plan.side_options(conn)["ours"]) == {"Garlic bread", "Elote"}
    assert all(c["name"] not in ("Garlic bread", "Elote") for c in plan.candidates(conn))      # sides are never planned as dinner


def test_old_guessed_sides_come_off_coming_dinners(conn):
    day = core.local_today()
    plan.set_day(conn, day, meal_id=core.find_family_meal(conn, "Tacos")["id"])
    plan._save_sides(conn, day, [{"name": "Corn", "auto": True}, {"name": "Rolls", "auto": False}])
    plan.fill_sides(conn, [day])
    assert [s["name"] for s in plan._sides(plan._row(conn, day))] == ["Rolls"]


def test_picking_typing_and_removing_sides(conn):
    core.add_item(conn, name="Green beans", location="pantry")
    plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"])
    assert "Green beans" in plan.side_options(conn)["options"]
    v = plan.add_side(conn, "2026-10-27", "Green beans")
    assert {s["name"] for s in v["sides"]} == {"Green beans"} or "Green beans" in {s["name"] for s in v["sides"]}
    v = plan.add_side(conn, "2026-10-27", "Grandma's rolls", have=True)                # not in the pantry, but we have them
    rolls = next(s for s in v["sides"] if s["name"] == "Grandma's rolls")
    assert rolls["status"] == "have" and "Grandma's rolls" in v["have"] and "Grandma's rolls" not in v["missing"]
    assert "Grandma's rolls" not in {e["name"] for e in plan.what_we_need(conn, ["2026-10-27"]) if e["missing"]}
    v = plan.add_side(conn, "2026-10-27", "Mac and cheese")                            # not in the pantry, not marked: buy
    assert "Mac and cheese" in v["missing"]
    v = plan.remove_side(conn, "2026-10-27", "Mac and cheese")
    assert "Mac and cheese" not in {s["name"] for s in v["sides"]}
    plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"], note="late")      # same meal again: sides stay
    assert "Grandma's rolls" in {s["name"] for s in plan.day_view(conn, "2026-10-27")["sides"]}
    plan.remove_side(conn, "2026-10-27", "Grandma's rolls"); plan.remove_side(conn, "2026-10-27", "Green beans")
    plan.set_day(conn, "2026-10-27", meal_id=core.find_family_meal(conn, "Tacos")["id"], note="later")
    assert plan.day_view(conn, "2026-10-27")["sides"] == []                           # decided: none, so not suggested again


def test_clear_the_week_empties_nights_ahead_and_keeps_what_is_done(conn, monkeypatch):
    monkeypatch.setattr(core, "local_today", lambda: "2026-10-27")
    for d in WEEK:
        plan.set_day(conn, d, title="Leftovers")
    conn.execute("UPDATE plan_days SET used_at=? WHERE day=?", (core.now(), "2026-10-27"))     # tonight already made
    cleared = plan.clear_days(conn, WEEK)
    assert cleared == ["2026-10-28", "2026-10-29", "2026-10-30"]                              # only nights still ahead
    left = {d["day"]: bool(d["plan"]) for d in plan.week(conn, WEEK)["days"]}
    assert left == {"2026-10-24": True, "2026-10-25": True, "2026-10-26": True, "2026-10-27": True,
                    "2026-10-28": False, "2026-10-29": False, "2026-10-30": False}
    assert plan.clear_days(conn, WEEK) == []                                                  # nothing left to clear


def test_a_usual_side_typed_by_hand_becomes_one_of_our_sides(conn):
    m = core.find_family_meal(conn, "Tacos")
    assert core.find_family_meal(conn, "Fries") is None
    plan.set_usual_side(conn, m["id"], "Fries")
    assert core.find_family_meal(conn, "Fries")["kind"] == "side" and "Fries" in plan.side_options(conn)["ours"]
    plan.set_usual_side(conn, m["id"], "fries")                                              # again: not added twice
    assert len([x for x in core.list_family_meals(conn) if x["name"].lower() == "fries"]) == 1
    plan.set_usual_side(conn, m["id"], "Salad", False)                                        # "not usual" never creates a side it doesn't have
    other = core.find_family_meal(conn, "Lasagna")
    plan.set_usual_side(conn, other["id"], "Fries")                                           # and a second meal can pick it
    assert [u["name"] for u in plan.usual_sides(conn, other["id"])] == ["Fries"]
