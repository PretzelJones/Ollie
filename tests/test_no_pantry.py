"""Pantry tracking off (the default since 2026-10-26): the plan works from the recipes, things always on hand, what was
bought lately and what to use up. Nothing is taken out of a pantry."""
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import chat, core, db, plan, seed, tick
from app.api import create_app

from tests.conftest import H


def days_from_today(n):
    t = date.fromisoformat(core.local_today())
    return [(t + timedelta(days=i)).isoformat() for i in range(n)]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    plan.seed_family(c)
    plan.set_setting(c, "pantry_tracking", False)
    ing = {"Tacos": ["2 lb ground beef", "taco shells", "shredded cheese", "rice"],
           "Cheeseburgers and Fries": ["1 lb ground beef", "hamburger buns", "frozen fries"]}
    for name, items in ing.items():
        core.update_family_meal(c, core.find_family_meal(c, name)["id"], ingredients=items)
    return c


def meal(c, name):
    return core.find_family_meal(c, name)["id"]


def test_tracking_is_off_by_default_and_can_be_turned_back_on(conn, monkeypatch):
    monkeypatch.setattr(plan, "PANTRY_DEFAULT", False)
    c = db.connect(":memory:")
    assert not plan.tracking(c)
    plan.set_setting(c, "pantry_tracking", True)
    assert plan.tracking(c)


def test_what_we_need_adds_up_the_week_and_says_why_we_probably_have_things(conn):
    d = days_from_today(5)
    core.add_item(conn, name="Taco shells", location="pantry")                 # an old pantry row means nothing now
    plan.add_on_hand(conn, "Rice")
    plan.add_use_up(conn, "Hamburger buns")
    line = core.shop_add(conn, name="Shredded cheese")
    core.shop_update(conn, line["id"], got=True)                                # bought on this trip
    plan.set_day(conn, d[1], meal_id=meal(conn, "Tacos"))
    plan.set_day(conn, d[3], meal_id=meal(conn, "Cheeseburgers and Fries"))
    need = {e["name"]: e for e in plan.what_we_need(conn, d)}
    assert need["ground beef"]["amount"] == "3 lb" and need["ground beef"]["missing"]
    assert need["taco shells"]["missing"]
    assert (need["rice"]["why"], need["hamburger buns"]["why"], need["shredded cheese"]["why"]) == ("always", "use_up", "bought")
    assert need["shredded cheese"]["day"] == core.local_today()
    assert plan.add_needed(conn, d, ["ground beef"]) == 1
    beef = next(i for i in core.shop_list(conn)["open"] if i["name"] == "ground beef")
    assert beef["qty_text"].startswith("3 lb · for ")


def test_something_bought_counts_until_a_dinner_uses_it(conn):
    d = days_from_today(3)
    line = core.shop_add(conn, name="Ground beef")
    core.shop_update(conn, line["id"], got=True)
    core.shop_finish(conn, [])
    plan.set_day(conn, d[0], meal_id=meal(conn, "Tacos"))
    assert plan.probably_have(conn, "2 lb ground beef")["why"] == "bought"
    plan.mark_made(conn, d[0])
    conn.execute("UPDATE meals_cooked SET cooked_at=? WHERE day=?", ("2999-01-01T00:00:00Z", d[0]))   # made after the trip
    assert plan.probably_have(conn, "ground beef") is None


def test_making_dinner_leaves_the_pantry_alone_and_nothing_waits_to_be_checked(conn):
    item = core.add_item(conn, name="Ground beef", location="fridge", qty_num=2, qty_unit="lb")
    today = core.local_today()
    plan.set_day(conn, today, meal_id=meal(conn, "Tacos"))
    r = plan.mark_made(conn, today, auto=True)
    assert r["used"] == [] and core.get_item(conn, item["id"])["qty_num"] == 2
    assert plan.to_review(conn) is None and plan.week(conn, [today])["to_review"] is None
    assert plan.day_view(conn, today)["made"]


def test_sides_come_from_what_we_keep_or_the_usual_ones(conn):
    plan.add_on_hand(conn, "Mashed potatoes")
    v = plan.set_day(conn, days_from_today(4)[3], meal_id=meal(conn, "Cheeseburgers and Fries"))
    assert v["sides"][0]["name"] in plan.SIDE_FALLBACK                         # a vegetable, not the potatoes we always have
    plan.add_on_hand(conn, "Broccoli")
    d = days_from_today(2)[1]
    v = plan.set_day(conn, d, meal_id=meal(conn, "Tacos"))
    assert [(s["name"], s["status"]) for s in v["sides"]] == [("Broccoli", "likely")]
    opts = plan.side_options(conn)
    assert opts["have"] == ["Broccoli", "Mashed potatoes"] and "Green beans" in opts["options"] and opts["options"][0] == "Broccoli"
    v = plan.add_side(conn, d, "Corn")
    assert next(s for s in v["sides"] if s["name"] == "Corn")["status"] == "buy"


def test_use_up_and_on_hand_lists(conn):
    assert plan.add_on_hand(conn, "Eggs") == ["Eggs"] and plan.add_on_hand(conn, "eggs") == ["Eggs"]
    assert plan.remove_on_hand(conn, "EGGS") == []
    plan.add_use_up(conn, "Ground beef")
    assert [u["name"] for u in plan.use_up(conn)] == ["Ground beef"]
    plan.set_setting(conn, "use_up", [{"name": "Old ham", "until": "2020-01-01"}])
    assert plan.use_up(conn) == []                                              # a week later it's gone by itself
    plan.add_use_up(conn, "Ground beef")
    prompt = plan.build_prompt(conn, days_from_today(2), {}, plan.candidates(conn))
    assert "USE UP THIS WEEK (plan meals that use these, early in the week): Ground beef" in prompt
    assert "pantry mostly covers" not in prompt


def test_heads_up_names_the_side_and_what_to_thaw(conn):
    today = core.local_today()
    plan.set_day(conn, today, meal_id=meal(conn, "Tacos"))
    plan.add_side(conn, today, "Corn")
    text = plan.heads_up(conn, plan._row(conn, today))
    assert "corn" in text and "Take the ground beef out to thaw" in text


def test_the_reminder_is_an_afternoon_heads_up(conn, settings):
    today = core.local_today()
    plan.set_day(conn, today, meal_id=meal(conn, "Tacos"))
    sent = []
    now = datetime.now(plan.HOME_TZ).replace(hour=14, minute=50)
    conn.execute("INSERT INTO push_subs(endpoint,p256dh,auth,created_at) VALUES('https://push.example/1','k','a','x')")
    assert tick.run(conn, settings, now, sender=lambda info, data: sent.append(data) or 201)["reminded"] is None
    out = tick.run(conn, settings, now.replace(hour=15, minute=5), sender=lambda info, data: sent.append(data) or 201)
    assert out["reminded"] == 1 and '"Tacos tonight"' in sent[0] and "#dinner" in sent[0] and "thaw" in sent[0]


def test_chat_works_from_what_we_probably_have(conn):
    plan.add_on_hand(conn, "Rice")
    prompt = chat.build_prompt(conn, [], "what's for dinner?", "Elizabeth")
    assert "WHAT WE PROBABLY HAVE" in prompt and "always on hand: Rice" in prompt
    assert "add_item" not in prompt and '"use_up"' in prompt
    acts = chat.resolve_actions(conn, [{"type": "add_item", "name": "Milk"}, {"type": "use_up", "name": "ground beef"},
                                       {"type": "always_have", "name": "Eggs"}, {"type": "not_always", "name": "Bread"}])
    assert [a["type"] for a in acts] == ["use_up", "always_have"]


def test_api(settings, monkeypatch):
    monkeypatch.setattr(plan, "PANTRY_DEFAULT", False)
    with TestClient(create_app(settings)) as c:
        cfg = c.get("/v1/config", headers=H).json()
        assert cfg["pantry"] is False and cfg["remind_at"] == settings.heads_up_at
        assert c.post("/v1/kitchen/on-hand", json={"name": "Rice"}, headers=H).json()["on_hand"] == ["Rice"]
        assert [u["name"] for u in c.post("/v1/kitchen/use-up", json={"name": "Ham"}, headers=H).json()["use_up"]] == ["Ham"]
        k = c.delete("/v1/kitchen/use-up?name=ham", headers=H).json()
        assert k["use_up"] == [] and k["on_hand"] == ["Rice"]
        assert c.delete("/v1/kitchen/on-hand?name=Rice", headers=H).json()["on_hand"] == []
        assert "Green beans" in c.get("/v1/plan/side-options", headers=H).json()["options"]
