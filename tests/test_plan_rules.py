"""Planning rules told to Ollie ("Sundays should be a 4 or 5 star meal that's hard to make") stick: they're saved, the AI
reads them, and plain code holds every plan to the parts it can check."""
import random

import pytest

from app import chat, core, db, plan, seed

WEEK = ["2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31", "2026-11-01"]   # Mon..Sun
SUNDAY = WEEK[-1]
MEALS = {"Lasagna": ("hard", 5), "Roast": ("hard", 4), "Tacos": ("easy", 5), "Grilled Chicken": ("medium", 4),
         "Chicken Broccoli": ("easy", 3), "Bangers and Mash": ("hard", 2), "Jambalaya": ("medium", None),
         "Baked Potato Soup": ("medium", 4), "Enchiladas": ("medium", 3)}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    plan.seed_family(c)
    plan.set_setting(c, "pantry_tracking", False)
    for n, (effort, stars) in MEALS.items():
        m = core.find_family_meal(c, n) or core.add_family_meal(c, name=n, kind="home")
        core.set_effort(c, m["id"], effort)
        if stars:
            core.rate_meal(c, m["id"], "2026-09-01", stars)
    return c


def sunday_rule(conn):
    return plan.add_plan_rule(conn, text="Sundays: a 4 or 5 star meal that's hard to make", days=[6], min_stars=4, effort=["hard"])


def test_rules_are_saved_and_can_be_dropped(conn):
    r = sunday_rule(conn)
    assert plan.list_plan_rules(conn) == [r] and r["days"] == [6] and r["min_stars"] == 4 and r["effort"] == ["hard"]
    assert plan.checked(r) and not plan.checked(plan.add_plan_rule(conn, text="Fish once a week"))
    assert plan.remove_plan_rule(conn, r["id"]) and [x["text"] for x in plan.list_plan_rules(conn)] == ["Fish once a week"]
    with pytest.raises(core.PantryError):
        plan.add_plan_rule(conn, text="  ")


@pytest.mark.parametrize("seed_", range(6))
def test_sunday_gets_a_favourite_hard_meal(conn, seed_):
    sunday_rule(conn)
    random.seed(seed_)
    plan.generate(conn, WEEK, WEEK)                             # no AI: plain-code picks
    row = plan._row(conn, SUNDAY)
    assert row["title"] in ("Lasagna", "Roast") and row["why"].startswith("Our rule:")


def test_other_nights_are_left_alone(conn):
    r = sunday_rule(conn)
    c = {"name": "Tacos", "likes": 5, "effort": "easy", "style": "Mexican"}
    assert plan.rule_allows(r, c, WEEK[0]) and not plan.rule_allows(r, c, SUNDAY)


def test_an_ai_pick_that_breaks_a_rule_is_replaced(conn):
    sunday_rule(conn)

    class Ask:
        prompt = None

        def ask(self, prompt):
            Ask.prompt = prompt
            return [{"date": SUNDAY, "meal": "Tacos", "why": "easy night"}]
    plan.generate(conn, WEEK, [SUNDAY], planner=Ask())
    assert "HOUSE RULES" in Ask.prompt and "Sundays: a 4 or 5 star meal that's hard to make" in Ask.prompt
    assert plan._row(conn, SUNDAY)["title"] in ("Lasagna", "Roast")


def test_let_ollie_pick_follows_the_rule_too(conn):
    sunday_rule(conn)
    seen = []
    for _ in range(2):
        s = plan.suggest(conn, WEEK, SUNDAY, avoid=seen)["suggestion"]
        assert s["title"] in ("Lasagna", "Roast")
        seen.append(s["title"])


def test_when_nothing_fits_the_plan_still_happens_and_says_so(conn):
    plan.add_plan_rule(conn, text="Sundays: something Cajun and hard", days=[6], kinds=["Cajun"], effort=["hard"])
    out = plan.generate(conn, WEEK, [SUNDAY])
    assert plan._row(conn, SUNDAY) and "No meal fits “Sundays: something Cajun and hard” yet" in out["note"]


def test_words_and_kinds(conn):
    plan.add_plan_rule(conn, text="Tacos every Tuesday", days=[1], words=["taco"])
    plan.add_plan_rule(conn, text="No soup on weeknights", days=[0, 1, 2, 3, 4], not_kinds=["Soup & chili"])
    plan.generate(conn, WEEK, WEEK)
    assert plan._row(conn, WEEK[1])["title"] == "Tacos"
    assert all(plan._row(conn, d)["title"] != "Baked Potato Soup" for d in WEEK[:5])


def test_chat_proposes_a_rule_and_knows_the_saved_ones(conn):
    raw = [{"type": "add_plan_rule", "text": "Sundays should be 4 or 5 stars and hard to make", "days": ["Sunday", "someday"],
            "min_stars": 4, "effort": ["hard", "impossible"], "kinds": ["Thai"]},
           {"type": "add_plan_rule", "text": ""}]                                    # no text: dropped
    out = chat.resolve_actions(conn, raw)
    assert len(out) == 1 and out[0]["type"] == "plan_rule_add" and out[0]["label"].startswith("Save rule: Sundays")
    assert out[0]["rule"]["days"] == [6] and out[0]["rule"]["effort"] == ["hard"] and out[0]["rule"]["kinds"] == []
    r = plan.add_plan_rule(conn, **out[0]["rule"])
    p = chat.build_prompt(conn, [], "what are our rules?", "Sean")
    assert f"Sundays should be 4 or 5 stars and hard to make [id {r['id']}]" in p and '"type":"add_plan_rule"' in p
    gone = chat.resolve_actions(conn, [{"type": "remove_plan_rule", "id": r["id"]}, {"type": "remove_plan_rule", "id": 99}])
    assert [a["type"] for a in gone] == ["plan_rule_remove"] and gone[0]["confirm"]


def test_rules_api(client):
    from tests.conftest import H
    r = client.post("/v1/plan-rules", json={"text": "Sundays: hard and loved", "days": [6], "min_stars": 4, "effort": ["hard"]}, headers=H)
    assert r.status_code == 201
    rid = r.json()["id"]
    assert client.get("/v1/family", headers=H).json()["plan_rules"][0]["text"] == "Sundays: hard and loved"
    assert client.delete(f"/v1/plan-rules/{rid}", headers=H).status_code == 200
    assert client.delete(f"/v1/plan-rules/{rid}", headers=H).status_code == 404


GRILL = dict(text="No grilled food October through March", not_words=["grill"], months=[10, 11, 12, 1, 2, 3])
APRIL = ["2027-04-05", "2027-04-06", "2027-04-07"]


def test_a_rule_can_hold_only_in_some_months(conn):
    r = plan.add_plan_rule(conn, **GRILL)
    assert r["months"] == [1, 2, 3, 10, 11, 12]
    assert plan.add_plan_rule(conn, text="x", words=["a"], months=[0, 13, True, "5", 6])["months"] == [6]       # junk months dropped
    chicken = {"name": "Grilled Chicken", "likes": 4, "effort": "medium", "style": None}
    assert not plan.follows_rules([r], chicken, WEEK[0]) and not plan.follows_rules([r], chicken, "2027-01-15")
    assert plan.follows_rules([r], chicken, APRIL[0]) and plan.follows_rules([r], chicken, "2026-09-30")          # grilling season
    assert plan.follows_rules([r], {"name": "Tacos", "likes": 5, "effort": "easy", "style": "Mexican"}, WEEK[0])


def test_no_grilled_meal_is_planned_in_the_cold_months(conn):
    plan.add_plan_rule(conn, **GRILL)
    for _ in range(5):
        plan.generate(conn, WEEK, WEEK)
        assert all("grill" not in plan._row(conn, d)["title"].lower() for d in WEEK)


def test_the_ai_only_hears_a_season_rule_when_it_is_in_season(conn):
    plan.add_plan_rule(conn, **GRILL)
    cands = plan.candidates(conn)
    assert GRILL["text"] in plan.build_prompt(conn, WEEK, {}, cands)
    assert GRILL["text"] not in plan.build_prompt(conn, APRIL, {}, cands)


def test_chat_can_set_a_rule_for_some_months(conn):
    raw = [{"type": "add_plan_rule", "text": GRILL["text"], "not_words": ["grill"], "months": [10, 11, 12, 1, 2, 3, 99, "x"]}]
    out = chat.resolve_actions(conn, raw)
    assert out[0]["rule"]["months"] == [1, 2, 3, 10, 11, 12] and out[0]["rule"]["not_words"] == ["grill"]
    assert '"months"' in chat.build_prompt(conn, [], "no grilling in winter", "Sean")


FRIDAY = WEEK[4]


def test_a_fixed_night_can_just_be_pizza_friday(conn):
    assert plan.fixed_days(conn)["4"]["options"]                                   # out of the box: Marco's, Papa John's, Ledo's take turns
    plan.set_fixed_day(conn, 4, "Pizza Friday!", [])
    plan.generate(conn, WEEK, WEEK)
    row = plan._row(conn, FRIDAY)
    assert row["title"] == "Pizza Friday!" and row["kind"] == "takeout" and not row["why"]
    assert plan.clear_fixed_day(conn, 4) and not plan.clear_fixed_day(conn, 4)
    plan.generate(conn, WEEK, [FRIDAY])
    assert plan._row(conn, FRIDAY)["title"] != "Pizza Friday!" and plan._row(conn, FRIDAY)["kind"] == "meal"          # planned like any other night
    with pytest.raises(core.PantryError):
        plan.set_fixed_day(conn, 7, "x")


def test_a_planning_rule_does_not_change_a_fixed_night_so_the_chat_is_told_so(conn):
    plan.add_plan_rule(conn, text="Pizza Friday", days=[4], words=["pizza"])
    plan.generate(conn, WEEK, [FRIDAY])
    assert plan._row(conn, FRIDAY)["title"] in plan.fixed_days(conn)["4"]["options"]             # still a brand: rules don't reach fixed nights
    p = chat.build_prompt(conn, [], "make Friday just pizza", "Sean")
    assert "FIXED NIGHTS" in p and "Friday: Pizza night (taking turns: Marco's, Papa John's, Ledo's)" in p and '"type":"set_fixed_night"' in p


def test_saying_a_rule_twice_saves_it_once(conn):
    a = plan.add_plan_rule(conn, text="Pizza Friday", days=[4], words=["pizza"])
    assert plan.add_plan_rule(conn, text="pizza friday", days=[4])["id"] == a["id"] and len(plan.list_plan_rules(conn)) == 1


def test_chat_sets_and_clears_a_fixed_night(conn):
    out = chat.resolve_actions(conn, [{"type": "set_fixed_night", "weekday": "friday", "title": "Pizza Friday!", "options": []},
                                      {"type": "set_fixed_night", "weekday": "someday", "title": "x"},
                                      {"type": "clear_fixed_night", "weekday": "Tuesday"}])            # Tuesday isn't fixed: dropped
    assert [a["type"] for a in out] == ["fixed_set"] and out[0]["weekday"] == 4 and out[0]["title"] == "Pizza Friday!"
    out = chat.resolve_actions(conn, [{"type": "clear_fixed_night", "weekday": "Friday"}])
    assert out[0]["type"] == "fixed_clear" and out[0]["confirm"]


def test_fixed_night_api(client):
    from tests.conftest import H
    r = client.put("/v1/plan-fixed/4", json={"title": "Pizza Friday!"}, headers=H)
    assert r.status_code == 200 and r.json() == {"title": "Pizza Friday!", "kind": "takeout", "options": []}
    assert client.delete("/v1/plan-fixed/4", headers=H).status_code == 200
    assert client.delete("/v1/plan-fixed/4", headers=H).status_code == 404


def test_a_request_for_something_the_app_cannot_do_is_kept(conn):
    out = chat.resolve_actions(conn, [{"type": "request_feature", "text": "  Fish at most once a week "}, {"type": "request_feature", "text": ""}])
    assert [a["type"] for a in out] == ["request_add"] and out[0]["text"] == "Fish at most once a week"
    assert chat.resolve_actions(conn, [{"type": "request_feature", "text": "x"}], ask_only=True) == []      # only Sean and Elizabeth
    r = plan.add_request(conn, out[0]["text"], "Sean")
    assert plan.list_requests(conn) == [r] and r["author"] == "Sean" and not r["done"]
    assert '"type":"request_feature"' in chat.build_prompt(conn, [], "hi", "Sean")


def test_requests_api(client):
    from tests.conftest import H
    assert client.post("/v1/requests", json={"text": "Fish at most once a week", "author": "Sean"}, headers=H).status_code == 201
    assert client.get("/v1/requests", headers=H).json()["requests"][0]["text"] == "Fish at most once a week"
