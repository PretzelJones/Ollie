"""Variety in the plan: not two Italian dinners (or two of any kind) close together, and "Let Ollie pick" on one night
always brings something new."""
import random

import pytest

from app import core, db, plan, seed

WEEK = ["2026-10-24", "2026-10-25", "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"]   # Sat..Fri
ITALIAN = ["Lasagna", "Spaghetti", "Baked Ziti", "Stuffed Shells", "Chicken Parm with Spinach", "Mommy's Pizza"]
OTHERS = ["Tacos", "Enchiladas", "Grilled Chicken", "Chicken Broccoli", "Roast", "Bangers and Mash", "Jambalaya",
          "Cheeseburgers and Fries", "Baked Potato Soup"]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    plan.seed_family(c)
    plan.set_setting(c, "pantry_tracking", False)
    for n in ITALIAN + OTHERS:
        if not core.find_family_meal(c, n):
            core.add_family_meal(c, name=n, kind="home")
    for n in ITALIAN:                                          # the family's favourites are mostly Italian
        core.rate_meal(c, core.find_family_meal(c, n)["id"], "2026-09-01", 5)
    return c


def test_kinds_of_dinner():
    assert plan.meal_style("Lasagna") == "Italian" and plan.meal_style("Chicken Parm with Spinach") == "Italian"
    assert plan.meal_style("Marco's", "takeout", why="Pizza night") == "Italian"
    assert plan.meal_style("Tacos") == "Mexican" and plan.meal_style("Enchiladas") == "Mexican"
    assert plan.meal_style("Mystery bake", "home", ["ziti pasta", "pasta sauce"]) == "Italian"
    assert plan.meal_style("Blueberry Pancakes", "breakfast_dinner") == "Breakfast"
    assert plan.meal_style("Chinese", "takeout") == "Asian" and plan.meal_style("Jambalaya") == "Cajun"
    assert plan.meal_style("Grilled Chicken") is None and plan.meal_style("Roast") is None


def test_the_same_kind_is_spaced_out():
    taken = {"2026-10-30": "Italian"}                           # Friday pizza
    assert not plan.fits("2026-10-31", "Italian", taken)        # Saturday: back to back
    assert not plan.fits("2026-11-01", "Italian", taken)        # Sunday: only one night between
    assert plan.fits("2026-11-02", "Italian", taken) and plan.fits("2026-10-31", "Mexican", taken)
    assert not plan.fits("2026-10-27", "Italian", {"2026-10-24": "Italian", "2026-10-30": "Italian"})   # third in a week


def _week_kinds(conn, days):
    return [plan.row_style(conn, plan._row(conn, d)) for d in days]


@pytest.mark.parametrize("seed_", range(8))
def test_a_planned_week_never_puts_two_of_a_kind_next_to_each_other(conn, seed_):
    random.seed(seed_)
    plan.generate(conn, WEEK, WEEK)                             # no AI: plain-code picks
    kinds = _week_kinds(conn, WEEK)
    assert kinds[-1] == "Italian"                               # Friday pizza night
    for a, b in zip(kinds, kinds[1:]):
        assert not (a and a == b), kinds
    for a, b in zip(kinds, kinds[2:]):
        assert not (a and a == b), kinds                        # nor with one night between
    assert sum(k == "Italian" for k in kinds) <= 3


def test_ai_picks_that_crowd_one_kind_are_replaced(conn):
    class Italian:
        def ask(self, prompt):
            assert "VARIETY" in prompt and "[Italian" in prompt
            return [{"date": WEEK[0], "meal": "Lasagna", "why": "fav"}, {"date": WEEK[1], "meal": "Spaghetti", "why": "fav"}]
    plan.generate(conn, WEEK, WEEK[:2], planner=Italian())
    assert plan._row(conn, WEEK[0])["title"] == "Lasagna" and plan.row_style(conn, plan._row(conn, WEEK[1])) != "Italian"


def test_let_ollie_pick_again_always_brings_something_new(conn):
    day = WEEK[3]
    plan.set_day(conn, day, meal_id=core.find_family_meal(conn, "Lasagna")["id"])
    seen = ["Lasagna"]
    for _ in range(4):
        plan.generate(conn, WEEK, [day], avoid=seen)
        t = plan._row(conn, day)["title"]
        assert t not in seen
        seen.append(t)


def test_the_ai_is_told_what_not_to_pick(conn):
    class Ask:
        prompts = []

        def ask(self, prompt):
            self.prompts.append(prompt)
            return [{"date": WEEK[3], "meal": "Lasagna", "why": "again"}]       # refused: it's the one being replaced
    day = WEEK[3]
    plan.set_day(conn, day, meal_id=core.find_family_meal(conn, "Lasagna")["id"])
    a = Ask()
    plan.generate(conn, WEEK, [day], planner=a, avoid=["Tacos"])
    assert "DON'T PICK (they just asked for something different): lasagna, tacos" in a.prompts[0]
    assert plan._row(conn, day)["title"] not in ("Lasagna", "Tacos")


def test_suggest_shows_an_idea_without_saving_it(conn):
    day = WEEK[3]
    plan.set_day(conn, day, meal_id=core.find_family_meal(conn, "Lasagna")["id"])
    seen = ["Lasagna"]
    for _ in range(3):
        s = plan.suggest(conn, WEEK, day, avoid=seen)["suggestion"]
        assert s and s["title"] not in seen and s["meal_id"] and "style" in s
        assert plan._row(conn, day)["title"] == "Lasagna"                     # nothing changes until "Use it"
        seen.append(s["title"])
    assert plan.suggest(conn, WEEK, WEEK[6])["suggestion"]["kind"] == "takeout"      # Friday: a pizza place


def test_suggest_api_and_using_the_idea(client):
    from tests.conftest import H
    days = [f"2026-11-{n:02d}" for n in range(2, 9)]
    for n in ("Tacos", "Roast", "Lasagna"):
        client.post("/v1/meals", json={"name": n, "kind": "home", "ingredients": []}, headers=H)
    r = client.post(f"/v1/plan/{days[1]}/suggest", json={"days": days, "avoid": []}, headers=H).json()
    s = r["suggestion"]
    assert s and client.get(f"/v1/plan?days={days[1]}", headers=H).json()["days"][0]["plan"] is None
    v = client.put(f"/v1/plan/{days[1]}", json={"meal_id": s["meal_id"], "why": s["why"]}, headers=H).json()
    assert v["plan"]["title"] == s["title"] and v["plan"]["why"] == s["why"]
