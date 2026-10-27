"""Ollie learns from what the family turns down ("Pick another") and from swaps (one person eating something else)."""
import random

import pytest

from app import chat, core, db, plan, seed

WEEK = ["2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31", "2026-11-01"]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    plan.seed_family(c)
    plan.set_setting(c, "pantry_tracking", False)
    return c


def meal(conn, name):
    return core.find_family_meal(conn, name)["id"]


def test_a_meal_turned_down_a_lot_comes_up_less(conn):
    for n in ("Tacos", "Roast", "Grilled Chicken"):
        if not core.find_family_meal(conn, n):
            core.add_family_meal(conn, name=n, kind="home")
    cands = plan.candidates(conn)
    recent = set()
    random.seed(1)
    base = [plan.fallback_picks([WEEK[1]], {}, cands, recent, rng=random.Random(s))[WEEK[1]]["meal"] for s in range(30)]
    target = max(set(base), key=base.count)                   # whichever it likes best
    for _ in range(3):
        plan.pass_on(conn, meal(conn, target))
    cands = plan.candidates(conn)
    assert next(c for c in cands if c["name"] == target)["passed"] == 3
    after = [plan.fallback_picks([WEEK[1]], {}, cands, recent, rng=random.Random(s))[WEEK[1]]["meal"] for s in range(30)]
    assert after.count(target) < base.count(target)


def test_the_ai_is_told_which_meals_were_turned_down(conn):
    plan.pass_on(conn, meal(conn, "Tacos"))
    p1 = plan.build_prompt(conn, [WEEK[1]], {}, plan.candidates(conn))
    assert "TURNED DOWN LATELY" not in p1.split("MEALS")[1].split("Rules:")[0]       # once isn't a pattern
    plan.pass_on(conn, meal(conn, "Tacos"))
    p2 = plan.build_prompt(conn, [WEEK[1]], {}, plan.candidates(conn))
    assert "- Tacos" in p2 and "TURNED DOWN LATELY" in p2.split("- Tacos")[1].split("\n")[0]


def test_turned_down_ideas_are_forgotten_after_a_month_or_when_made(conn):
    tacos = meal(conn, "Tacos")
    plan.pass_on(conn, tacos)
    conn.execute("INSERT INTO meal_passes(meal_id, at) VALUES(?,?)", (tacos, core.ago(40 * 86400)))      # old: no longer counts
    assert plan.passed_counts(conn) == {tacos: 1}
    plan.set_day(conn, "2026-10-27", meal_id=tacos)
    plan.mark_made(conn, "2026-10-27")
    assert plan.passed_counts(conn) == {}
    plan.pass_on(conn, tacos)
    plan.forget_passes(conn, tacos)
    assert plan.passed_counts(conn) == {}
    with pytest.raises(core.PantryError):
        plan.pass_on(conn, 9999)


def test_pass_api_and_the_meals_list(client):
    from tests.conftest import H
    mid = client.post("/v1/meals", json={"name": "Tacos", "kind": "home", "ingredients": []}, headers=H).json()["id"]
    assert next(m for m in client.get("/v1/meals", headers=H).json()["meals"] if m["id"] == mid)["passed"] == 0
    assert client.post(f"/v1/meals/{mid}/pass", headers=H).json() == {"passed": 1}
    assert next(m for m in client.get("/v1/meals", headers=H).json()["meals"] if m["id"] == mid)["passed"] == 1
    assert client.delete(f"/v1/meals/{mid}/pass", headers=H).json() == {"passed": 0}
    assert client.post("/v1/meals/99999/pass", headers=H).status_code == 404


def test_a_swap_for_one_night(conn):
    plan.set_day(conn, WEEK[1], meal_id=meal(conn, "Tacos"))
    v = plan.add_day_swap(conn, WEEK[1], "brody", "Chicken nuggets")
    assert [(s["person"], s["instead"]) for s in v["day_swaps"]] == [("Brody", "Chicken nuggets")]
    v = plan.add_day_swap(conn, WEEK[1], "Brody", "Hot dog")                       # saying it again replaces it
    assert [s["instead"] for s in v["day_swaps"]] == ["Hot dog"]
    with pytest.raises(core.PantryError):
        plan.add_day_swap(conn, WEEK[1], "Nobody", "Cake")
    with pytest.raises(core.PantryError):
        plan.add_day_swap(conn, WEEK[1], "Emma", "  ")
    with pytest.raises(core.PantryError):
        plan.add_day_swap(conn, WEEK[2], "Emma", "Nuggets")                        # nothing planned that night
    assert plan.remove_day_swap(conn, WEEK[1], "Brody")["day_swaps"] == []
    plan.add_day_swap(conn, WEEK[1], "Emma", "Ramen")
    plan.set_day(conn, WEEK[1], meal_id=meal(conn, "Roast"))                         # a different dinner: the swap was for tacos
    assert plan.day_view(conn, WEEK[1])["day_swaps"] == []


def test_the_same_swap_twice_is_offered_as_a_rule(conn):
    for d in WEEK[1:3]:
        plan.set_day(conn, d, meal_id=meal(conn, "Tacos"))
    plan.add_day_swap(conn, WEEK[1], "Brody", "Chicken nuggets")
    assert plan.swap_suggestions(conn) == [] and plan.week(conn, WEEK)["learned_swaps"] == []         # once is a one-off
    plan.add_day_swap(conn, WEEK[2], "Brody", "chicken nuggets")
    [s] = plan.swap_suggestions(conn)
    assert (s["person"], s["meal"], s["times"], s["keyword"]) == ("Brody", "Tacos", 2, "tacos") and s["instead"] == "chicken nuggets"
    assert plan.week(conn, WEEK)["learned_swaps"][0]["key"] == s["key"]
    plan.dismiss_swap_suggestion(conn, s["key"])                                       # "No thanks": not asked again
    assert plan.swap_suggestions(conn) == []


def test_saving_the_rule_ends_the_offer_and_a_rule_already_there_means_no_offer(conn):
    for d in WEEK[1:3]:
        plan.set_day(conn, d, meal_id=meal(conn, "Roast"))
        plan.add_day_swap(conn, d, "Emma", "Ramen")
    [s] = plan.swap_suggestions(conn)
    plan.add_rule(conn, person=s["person"], keyword=s["keyword"], swap_text=s["instead"], swap_items=[s["instead"]])
    assert plan.swap_suggestions(conn) == []
    v = plan.day_view(conn, WEEK[1])                                                    # and the rule now plans for it, with the shopping
    assert any(x["person"] == "Emma" and x["swap_text"] == "Ramen" for x in v["swaps"]) and "Ramen" in v["missing"] + v["have"]


def test_clearing_a_night_forgets_its_swap(conn):
    plan.set_day(conn, WEEK[1], meal_id=meal(conn, "Tacos"))
    plan.add_day_swap(conn, WEEK[1], "Brody", "Nuggets")
    plan.clear_day(conn, WEEK[1])
    assert conn.execute("SELECT COUNT(*) FROM day_swaps").fetchone()[0] == 0


def test_swaps_through_the_api_and_chat(client, conn):
    from tests.conftest import H
    day = "2026-11-03"
    mid = client.post("/v1/meals", json={"name": "Tacos", "kind": "home", "ingredients": []}, headers=H).json()["id"]
    client.post("/v1/people", json={"name": "Emma"}, headers=H)
    client.put(f"/v1/plan/{day}", json={"meal_id": mid}, headers=H)
    v = client.post(f"/v1/plan/{day}/swaps", json={"person": "Emma", "instead": "Ramen"}, headers=H).json()
    assert v["day_swaps"][0]["instead"] == "Ramen"
    assert client.post(f"/v1/plan/{day}/swaps", json={"person": "Zed", "instead": "Ramen"}, headers=H).status_code == 400
    assert client.delete(f"/v1/plan/{day}/swaps?person=Emma", headers=H).json()["day_swaps"] == []
    from datetime import date, timedelta
    d1, d2 = [(date.fromisoformat(core.local_today()) + timedelta(days=n)).isoformat() for n in (1, 2)]
    plan.set_day(conn, d1, meal_id=meal(conn, "Tacos"))
    acts = chat.resolve_actions(conn, [{"type": "day_swap", "date": d1, "person": "emma", "instead": "Ramen"},
                                       {"type": "day_swap", "date": d1, "person": "Zed", "instead": "Ramen"},      # not family
                                       {"type": "day_swap", "date": d2, "person": "Emma", "instead": "Ramen"}])    # nothing planned
    assert [(a["type"], a["person"]) for a in acts] == [("day_swap", "Emma")] and acts[0]["label"].startswith("Emma has Ramen instead of Tacos")
    plan.add_day_swap(conn, d1, "Emma", "Ramen")
    assert "(Emma has Ramen instead)" in chat.build_prompt(conn, [], "hi", "Sean")
