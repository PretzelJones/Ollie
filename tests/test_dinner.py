import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import core, db, seed, suggest
from app.api import create_app
from app.config import Settings
from tests.conftest import H


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed.seed(c)
    return c


def test_seed_is_repeatable(conn):
    n = len(core.list_family_meals(conn))
    assert n > 25 and seed.seed(conn) == 0
    kinds = {m["kind"] for m in core.list_family_meals(conn)}
    assert kinds == {"home", "breakfast_dinner", "dessert", "takeout"}


def test_family_meals_and_prefs(conn):
    m = core.add_family_meal(conn, name="Chili")
    assert core.add_family_meal(conn, name="chili")["id"] == m["id"]      # same name, any case: one row
    with pytest.raises(core.PantryError):
        core.add_family_meal(conn, name="x", kind="snack")
    p = core.add_pref(conn, kind="allergy", text="peanuts")
    assert core.list_prefs(conn) == [p]
    assert core.remove_pref(conn, p["id"]) and not core.remove_pref(conn, p["id"])
    with pytest.raises(core.PantryError):
        core.add_pref(conn, kind="hate", text="x")


def test_context_has_pantry_rules_and_recent(conn):
    core.add_item(conn, name="Penne pasta", location="pantry", qty_num=2, qty_unit="box")
    core.add_pref(conn, kind="allergy", text="tree nuts")
    core.add_pref(conn, kind="avoid", text="mushrooms")
    core.log_cooked(conn, "Tacos")
    text = suggest.build_context(conn, "quicker", ["Lasagna"])
    assert "Penne pasta (2 box)" in text and "tree nuts" in text and "mushrooms" in text
    assert "Tacos" in text and "ALREADY SHOWN: Lasagna" in text and "30 minutes" in text
    assert "Stuffed Shells" in text and "Marco's" in text
    assert "(nothing recorded yet)" in suggest.build_context(db.connect(":memory:"), "normal", [])


def test_clean_drops_junk_and_caps():
    raw = [{"name": " Tacos ", "minutes": "25", "have": ["tortillas"], "missing": "x"}, {"nope": 1}, "str",
           {"name": "B"}, {"name": "C"}, {"name": "D"}]
    out = suggest.clean(raw)
    assert [o["name"] for o in out] == ["Tacos", "B", "C"]
    assert out[0]["minutes"] == 25 and out[0]["have"] == ["tortillas"] and out[0]["missing"] == []
    assert suggest.clean("garbage") == []


def test_fallback_avoids_recent_and_excluded(conn):
    core.log_cooked(conn, "Tacos")
    for _ in range(20):
        names = {i["name"] for i in suggest.fallback(conn, "normal", ["Lasagna"])}
        assert len(names) == 3 and not names & {"Tacos", "Lasagna"}
        assert not names & {"Pumpkin Pie", "Marco's"}                    # desserts and takeout are not dinner picks
    assert all(i["takeout"] for i in suggest.fallback(conn, "low_energy", []))


def _client(tmp_path, ideas=None, fail=False):
    s = Settings(data_dir=tmp_path, api_token="test-token", vision_backend="fake", web_dir=tmp_path / "x", daily_dinner_cap=3)

    class Sug:
        prompts = []

        def ask(self, prompt):
            self.prompts.append(prompt)
            if fail:
                raise RuntimeError("down")
            return suggest.clean(ideas or []), {"model": "fake", "input_tokens": 10, "output_tokens": 5}

    sug = Sug()
    c = TestClient(create_app(s, suggester=sug))
    seed.seed(c.app.state.conn)
    return c, sug


def test_dinner_uses_ai_ideas(tmp_path):
    ideas = [{"name": "Tacos", "why": "easy", "minutes": 25, "have": ["tortillas"], "missing": ["salsa"]}]
    c, sug = _client(tmp_path, ideas)
    r = c.post("/v1/dinner", json={"mood": "quicker", "exclude": ["Lasagna"]}, headers=H).json()
    assert r["fallback"] is False and r["suggestions"][0]["name"] == "Tacos" and r["note"] is None
    assert "30 minutes" in sug.prompts[0] and "Lasagna" in sug.prompts[0]
    assert c.get("/v1/usage", headers=H).json()["last_30_days"][0]["feature"] == "dinner"


def test_dinner_falls_back_when_ai_fails_or_is_empty_or_capped(tmp_path):
    c, _ = _client(tmp_path, fail=True)
    r = c.post("/v1/dinner", json={}, headers=H).json()
    assert r["fallback"] is True and len(r["suggestions"]) == 3 and "family favorites" in r["note"]
    c2, _ = _client(tmp_path / "b", ideas=[])
    assert c2.post("/v1/dinner", json={}, headers=H).json()["fallback"] is True
    c3, _ = _client(tmp_path / "c", ideas=[{"name": "Tacos"}])
    for _ in range(3):
        assert c3.post("/v1/dinner", json={}, headers=H).json()["fallback"] is False
    r = c3.post("/v1/dinner", json={}, headers=H).json()
    assert r["fallback"] is True and "today" in r["note"]


def test_meals_prefs_and_cooked_endpoints(tmp_path):
    c, _ = _client(tmp_path)
    assert len(c.get("/v1/meals", headers=H).json()["meals"]) > 25
    m = c.post("/v1/meals", json={"name": "Chili"}, headers=H)
    assert m.status_code == 201 and c.delete(f"/v1/meals/{m.json()['id']}", headers=H).status_code == 200
    assert c.delete("/v1/meals/9999", headers=H).status_code == 404
    p = c.post("/v1/preferences", json={"kind": "allergy", "text": "peanuts"}, headers=H)
    assert p.status_code == 201 and len(c.get("/v1/preferences", headers=H).json()["preferences"]) == 1
    assert c.post("/v1/preferences", json={"kind": "bad", "text": "x"}, headers=H).status_code == 400
    assert c.post("/v1/dinner/cooked", json={"name": "Tacos"}, headers=H).status_code == 201
    assert core.recent_cooked(c.app.state.conn)[0]["name"] == "Tacos"
    assert c.post("/v1/dinner", json={}, headers={}).status_code == 401


def test_claude_suggester_command_has_no_tools_and_parses(tmp_path):
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        reply = '{"suggestions":[{"name":"Baked Ziti","why":"cheesy","minutes":45,"have":["pasta"],"missing":[]}]}'
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"is_error": False, "result": reply, "usage": {"input_tokens": 700, "output_tokens": 90}}), "")

    s = Settings(data_dir=tmp_path)
    ideas, usage = suggest.ClaudeSuggester(s, runner=runner, environ={"CLAUDE_CODE_OAUTH_TOKEN": "t"}).ask("prompt")
    cmd = seen["cmd"]
    assert ideas[0]["name"] == "Baked Ziti" and usage["input_tokens"] == 700
    assert cmd[cmd.index("--tools") + 1] == "" and "--allowedTools" not in cmd         # no tools at all
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5" and cmd[cmd.index("--effort") + 1] == "low"
    assert "--system-prompt" in cmd


def test_match_items_finds_pantry_items_by_words(conn):
    core.add_item(conn, name="Great Value Jumbo Shells pasta", location="pantry", qty_num=6, qty_unit="oz")
    core.add_item(conn, name="La Banderita corn tortillas", location="fridge")
    core.add_item(conn, name="Whole milk", location="fridge")
    core.add_item(conn, name="Evaporated milk (canned)", location="pantry")
    got = [i["name"] for i in core.match_items(conn, ["jumbo shells pasta", "corn tortillas", "milk", "nothing here", ""])]
    assert got == ["Great Value Jumbo Shells pasta", "La Banderita corn tortillas", "Whole milk"]     # milk isn't evaporated milk
    assert [i["name"] for i in core.match_items(conn, ["evaporated milk"])] == ["Evaporated milk (canned)"]
    assert core.match_items(conn, []) == []


def test_a_shared_word_is_not_the_same_food():
    """The live pantry's false matches from the October review."""
    m = core.ingredient_matches
    assert not m("tomatoes", "Great Value Tomato Ketchup") and not m("tomatoes", "Campbell's Condensed Tomato Soup")
    assert m("tomatoes", "Diced tomatoes") and m("2 cans diced tomatoes", "Diced tomatoes")
    assert not m("onion", "Ragú Chunky Tomato, Garlic & Onion Sauce") and not m("onion", "French onion soup")
    assert not m("milk", "Great Value Evaporated Milk") and not m("milk", "Nestle Carnation Malted Milk, Original")
    assert not m("milk", "Sweetened condensed milk") and m("milk", "Milk") and m("2 cups milk", "Whole milk")
    assert not m("rice", "Rice-A-Roni Chicken Flavor") and not m("rice", "Zatarain's Jambalaya Rice Mix") and m("rice", "Rice")
    assert not m("garlic", "McCain Garlic & Herb Crinkle Fries") and not m("garlic", "Garlic powder")
    assert not m("bread", "Italian-Style Bread Crumbs") and m("breadcrumbs", "Bread crumbs")
    assert not m("eggs", "Egg noodles") and m("2 large eggs", "Eggs") and m("egg noodles", "Egg noodles")
    assert m("Spaghetti noodles", "Spaghetti") and m("spaghetti", "Spaghetti noodles") and not m("spaghetti", "Spaghetti sauce")
    assert m("parmesan cheese", "Shredded parmesan") and m("shredded mozzarella", "Shredded mozzarella")
    assert not m("shredded mozzarella", "String cheese") and not m("cream cheese", "Sour cream")
    assert m("cream cheese", "Neufchâtel") and m("chicken broth", "Chicken stock") and m("mac and cheese", "Mac & Cheese")
    assert not m("chicken breast", "Canned chicken breast") and m("canned pumpkin", "Canned pumpkin")
    assert m("2 1/4 cups all-purpose flour", "Flour") and m("1 cup semi-sweet chocolate chips", "Chocolate chips")
    assert not m("sugar", "Powdered sugar") and m("powdered sugar", "Powdered sugar") and not m("taco shells", "Caramel dessert taco shells")
    assert not m("tomatoes", "Diced tomatoes and green chilies") and m("eggs", "Good & Gather Large Eggs, Grade A")
    assert not m("flour", "Flour tortillas") and not m("hot dogs", "Hot dog buns") and m("hot dog buns", "Hot dog buns")


def test_search_ignores_accents_plurals_and_word_order(conn):
    core.add_item(conn, name="Pasta sauce", location="fridge")
    core.add_item(conn, name="Diced tomatoes", location="pantry")
    core.add_item(conn, name="Ragú sauce", location="pantry")
    assert [i["name"] for i in core.list_items(conn, q="marinara")] == ["Pasta sauce", "Ragú sauce"]      # the same food
    assert [i["name"] for i in core.list_items(conn, q="ragu")] == ["Pasta sauce", "Ragú sauce"]
    assert [i["name"] for i in core.list_items(conn, q="sauce pasta")] == ["Pasta sauce"]
    assert [i["name"] for i in core.list_items(conn, q="tomatoes")] == ["Diced tomatoes"]


def test_cooked_returns_candidates_and_bulk_used_removes_them(tmp_path):
    c, _ = _client(tmp_path)
    rice = c.post("/v1/items", json={"name": "Long grain rice", "location": "pantry"}, headers=H).json()
    c.post("/v1/items", json={"name": "Butter", "location": "fridge"}, headers=H)
    r = c.post("/v1/dinner/cooked", json={"name": "Chicken Gravy", "have": ["rice"]}, headers=H).json()
    assert [i["id"] for i in r["candidates"]] == [rice["id"]]
    c.post("/v1/items/bulk", json={"ids": [rice["id"]], "action": "used"}, headers=H)
    assert [i["name"] for i in c.get("/v1/items", headers=H).json()["items"]] == ["Butter"]


def test_ingredient_names_match_real_pantry_names(conn):
    for n in ("Great Value Spaghetti", "Ragú Chunky Tomato, Garlic & Onion Sauce", "Rosina Italian Style Meatballs",
              "New York Bakery Five Cheese Texas Toast", "Good & Gather Large Eggs, Grade A", "Great Value Jumbo Shells pasta"):
        core.add_item(conn, name=n, location="pantry")
    def have(x): return bool(core.match_items(conn, [x]))
    assert have("Spaghetti noodles") and have("spaghetti")
    assert have("3 pounds spaghetti sauce") and have("pasta sauce") and have("marinara")
    assert have("Meatballs") and have("Garlic bread") and have("eggs") and have("pasta")
    assert not have("penne") and not have("egg noodles") and not have("alfredo sauce")      # not just any pasta, not eggs
    assert not have("milk") and not have("3 lb ground beef")
    assert core.clean_ingredients(["3 pounds spaghetti sauce", "2 cups rice"]) == ["3 pounds spaghetti sauce", "2 cups rice"]


def test_amounts_decide_whether_we_have_enough(conn):
    ragu = core.add_item(conn, name="Ragú Chunky Tomato Sauce", location="pantry", qty_num=4, qty_unit="lb")
    core.add_item(conn, name="Great Value Spaghetti", location="pantry", qty_num=16, qty_unit="oz")
    core.add_item(conn, name="Kraft Mac & Cheese", location="pantry", qty_num=3, qty_unit="box")
    assert core.split_amount("3 pounds spaghetti sauce") == (48.0, "spaghetti sauce")
    assert core.split_amount("1 1/2 cups rice") == (12.0, "rice")
    assert core.split_amount("2 eggs") == (None, "eggs") and core.split_amount("2 cans black beans") == (None, "black beans")
    assert core.covered(conn, "3 pounds spaghetti sauce")                 # 4 lb on the shelf
    assert not core.covered(conn, "5 lb spaghetti sauce")                 # 4 lb is not enough
    assert core.covered(conn, "spaghetti sauce")                          # no amount asked for: any is enough
    assert core.covered(conn, "1 lb spaghetti") and not core.covered(conn, "2 lb spaghetti")
    assert core.covered(conn, "2 boxes mac cheese")                       # boxes can't be compared, so the name is enough
    assert not core.covered(conn, "3 pounds ground beef")
    core.update_item(conn, ragu["id"], qty_num=1, qty_unit="lb")
    assert not core.covered(conn, "3 pounds spaghetti sauce")             # used up most of it: back on the list


def test_were_making_this_takes_measured_ingredients_out_instead_of_marking_them_gone(client):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    ragu = client.post("/v1/items", json={"name": "Ragu Tomato Sauce", "location": "pantry", "qty_num": 4, "qty_unit": "lb"}, headers=H).json()
    client.post("/v1/items", json={"name": "Great Value Spaghetti", "location": "pantry", "qty_num": 1, "qty_unit": "box"}, headers=H)
    meal = client.post("/v1/meals", json={"name": "Sauce Night", "ingredients": ["3 pounds spaghetti sauce", "spaghetti noodles"]}, headers=H).json()
    client.put(f"/v1/plan/{today}", json={"meal_id": meal["id"]}, headers=H)
    r = client.post("/v1/dinner/cooked", json={"name": "Sauce Night", "have": meal["ingredients"]}, headers=H).json()
    assert [u["item"] for u in r["used"]] == ["Ragu Tomato Sauce"]
    assert [i["name"] for i in r["candidates"]] == ["Great Value Spaghetti"]            # the sauce isn't offered as "all gone"
    assert not r["candidates"][0]["measured"]
    got = [i for i in client.get("/v1/items", headers=H).json()["items"] if i["id"] == ragu["id"]][0]
    assert got["qty_num"] == 1 and got["status"] == "active"
    assert client.get(f"/v1/plan?days={today}", headers=H).json()["days"][0]["made"] is True      # tonight's card shows it
    client.put(f"/v1/plan/{today}", json={"title": "Marco's", "kind": "takeout"}, headers=H)
    assert client.get(f"/v1/plan?days={today}", headers=H).json()["days"][0]["made"] is False
    client.post("/v1/dinner/cooked", json={"name": "Marco's"}, headers=H)
    assert client.get(f"/v1/plan?days={today}", headers=H).json()["days"][0]["made"] is True      # ordering out counts too
    # a weighed item that isn't tied to a plan is offered, but unticked by the app
    r = client.post("/v1/dinner/cooked", json={"name": "Anything", "have": ["spaghetti sauce"]}, headers=H).json()
    assert r["used"] == [] and r["candidates"][0]["measured"] is True
