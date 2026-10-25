"""Keeping the pantry right by itself: generic names with package sizes, one row per food, recipes in any unit, the
after-dinner check-in, the trash by meal, 'Needs info', and the evening reminder."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import core, db, needs, plan, tick, units
from app.config import Settings
from tests.conftest import H, jpeg

NY = ZoneInfo("America/New_York")
DAY = "2026-10-24"


@pytest.fixture
def conn():
    return db.connect(":memory:")


def test_amounts_read_any_way_a_recipe_writes_them():
    assert units.parse("3 pounds spaghetti sauce").unit == "lb"
    a = units.parse("2 (15 oz) cans black beans")
    assert (a.num, a.unit, a.rest, a.size_num, a.size_unit) == (2, "can", "black beans", 15, "oz")
    assert units.parse("1 stick butter").unit == "oz" and units.parse("1 stick butter").num == 4
    assert units.parse("a jar of pasta sauce").num == 1 and units.parse("½ cup sugar").num == 0.5
    assert units.parse("Meatballs").num is None
    assert [units.canon(u) for u in ("Oz", "fl. oz.", "Boxes", "pkg", "lbs")] == ["oz", "fl oz", "box", "package", "lb"]


def test_one_box_or_eight_ounces_both_come_out_of_a_box():
    box = {"name": "Spaghetti", "qty_num": 2, "qty_unit": "box", "pkg_size": 16, "pkg_unit": "oz"}
    assert units.describe(box) == "2 boxes · 16 oz each"
    assert units.amount_in(box, units.parse("1 box spaghetti")) == 2
    assert units.amount_in(box, units.parse("8 oz spaghetti")) == 32                # holds 32 oz
    assert units.take(box, units.parse("4 oz spaghetti")) == (1.75, 4)
    assert units.describe({**box, "qty_num": 0.75}) == "12 oz left"
    eggs = {"name": "Eggs", "qty_num": 1, "qty_unit": "carton", "pkg_size": 18, "pkg_unit": "ct"}
    assert units.amount_in(eggs, units.parse("2 eggs")) == 18
    flour = {"name": "Flour", "qty_num": 1, "qty_unit": "bag", "pkg_size": 5, "pkg_unit": "lb"}
    assert 18 < units.amount_in(flour, units.parse("1 cup flour")) < 20          # a 5 lb bag is about 19 cups
    assert units.amount_in({"name": "Spaghetti", "qty_num": 1, "qty_unit": "box"}, units.parse("8 oz spaghetti")) is None


def test_the_same_food_in_the_same_place_is_one_row(conn):
    a, merged = core.add_or_merge(conn, name="Spaghetti", location="pantry", qty_num=1, qty_unit="box", pkg_size=16,
                                  pkg_unit="oz", brand="Great Value")
    assert not merged
    b, merged = core.add_or_merge(conn, name="spaghetti", location="pantry", qty_num=1, qty_unit="box", pkg_size=12,
                                  pkg_unit="oz", brand="Barilla")
    assert merged and b["id"] == a["id"] and b["qty_num"] == 2 and b["pkg_size"] == 14       # 16 oz + 12 oz = 2 boxes of 14
    assert b["brand"] == "Great Value, Barilla"
    c, _ = core.add_or_merge(conn, name="Spaghetti", location="pantry", mode="set", qty_num=1, qty_unit="box")
    assert c["qty_num"] == 1                                            # a shelf photo is a recount
    d, merged = core.add_or_merge(conn, name="Spaghetti", location="fridge", qty_num=1, qty_unit="box")
    assert not merged                                                   # somewhere else: its own row


def test_receipts_add_and_shelf_photos_recount(client, scripted):
    client.post("/v1/items", json={"name": "Spaghetti", "location": "pantry", "qty_num": 1, "qty_unit": "box"}, headers=H)
    scripted.items = [{"name": "Spaghetti", "brand": "Great Value", "qty_num": 2, "qty_unit": "box", "size_num": 16, "size_unit": "oz"}]
    b = client.post("/v1/batches", json={"location": "pantry", "kind": "receipt"}, headers=H).json()
    client.post(f"/v1/batches/{b['id']}/photos", files={"photo": ("a.jpg", jpeg(), "image/jpeg")}, headers=H)
    client.post(f"/v1/batches/{b['id']}/process", headers=H)
    p = client.get(f"/v1/batches/{b['id']}", headers=H).json()["pending"][0]
    assert p["merge_with_item_id"] and p["pkg_size"] == 16 and p["brand"] == "Great Value" and not p["size_missing"]
    assert client.post(f"/v1/batches/{b['id']}/confirm", headers=H).json() == {"added": 0, "updated": 1, "skipped": 0}
    items = client.get("/v1/items", headers=H).json()["items"]
    assert len(items) == 1 and items[0]["qty_num"] == 3 and items[0]["amount_text"] == "3 boxes · 16 oz each"


def test_review_flags_a_missing_size_that_a_recipe_needs(client, scripted):
    client.post("/v1/meals", json={"name": "Spaghetti", "ingredients": ["8 oz spaghetti"]}, headers=H)
    scripted.items = [{"name": "Spaghetti", "qty_num": 1, "qty_unit": "box"}]
    b = client.post("/v1/batches", json={"location": "pantry"}, headers=H).json()
    client.post(f"/v1/batches/{b['id']}/photos", files={"photo": ("a.jpg", jpeg(), "image/jpeg")}, headers=H)
    client.post(f"/v1/batches/{b['id']}/process", headers=H)
    p = client.get(f"/v1/batches/{b['id']}", headers=H).json()["pending"][0]
    assert p["size_missing"] and p["used_by"] == ["Spaghetti"] and p["size_needed_by"] == ["Spaghetti"]
    p = client.patch(f"/v1/pending/{p['id']}", json={"pkg_size": 16, "pkg_unit": "ounces"}, headers=H).json()
    assert not p["size_missing"] and p["size_needed_by"] == [] and p["pkg_unit"] == "oz"


def test_typing_an_item_that_exists_adds_to_it(client):
    client.post("/v1/items", json={"name": "Eggs", "location": "fridge", "qty_num": 12, "qty_unit": "ct"}, headers=H)
    r = client.post("/v1/items", json={"name": "eggs", "location": "fridge", "qty_num": 6, "qty_unit": "count"}, headers=H).json()
    assert r["merged"] and r["qty_num"] == 18


def test_shopping_trip_adds_to_what_is_there(conn):
    core.add_item(conn, name="Eggs", location="fridge", qty_num=1, qty_unit="carton", pkg_size=18, pkg_unit="ct")
    s = core.shop_add(conn, name="eggs")
    core.shop_update(conn, s["id"], got=True)
    core.shop_finish(conn, [{"id": s["id"], "location": "fridge"}])
    items = core.list_items(conn)
    assert len(items) == 1 and items[0]["qty_num"] == 2


def _spaghetti_night(conn, ingredients):
    m = core.add_family_meal(conn, name="Spaghetti", ingredients=ingredients)
    plan.set_day(conn, DAY, meal_id=m["id"])
    return m


def test_a_box_recipe_takes_a_box_and_undo_keeps_later_edits(conn):
    box = core.add_item(conn, name="Spaghetti", location="pantry", qty_num=2, qty_unit="box", pkg_size=16, pkg_unit="oz")
    sauce = core.add_item(conn, name="Pasta sauce", location="pantry", qty_num=1, qty_unit="jar", pkg_size=24, pkg_unit="oz")
    _spaghetti_night(conn, ["1 box spaghetti", "24 oz pasta sauce", "meatballs"])
    r = plan.mark_made(conn, DAY, by="Elizabeth")
    assert {u["item"] for u in r["used"]} == {"Spaghetti", "Pasta sauce"}
    assert core.get_item(conn, box["id"])["qty_num"] == 1 and core.get_item(conn, sauce["id"])["status"] == "used"
    core.update_item(conn, box["id"], qty_num=3)                         # someone bought more since
    plan.undo_usage(conn, DAY)
    assert core.get_item(conn, box["id"])["qty_num"] == 4                # 3 + the 1 put back, not overwritten to 2
    assert core.get_item(conn, sauce["id"])["status"] == "active"


def test_not_made_means_8pm_leaves_it_alone(conn):
    core.add_item(conn, name="Pasta sauce", location="pantry", qty_num=4, qty_unit="lb")
    _spaghetti_night(conn, ["3 pounds pasta sauce"])
    plan.apply_due(conn, datetime(2026, 10, 24, 20, 5, tzinfo=NY))
    v = plan.day_view(conn, DAY)
    assert v["made"] and v["auto"] and not v["reviewed"] and plan.to_review(conn, datetime(2026, 10, 25, 9, tzinfo=NY))
    plan.undo_usage(conn, DAY)
    assert plan.apply_due(conn, datetime(2026, 10, 24, 20, 30, tzinfo=NY)) == []          # stays not made
    v = plan.day_view(conn, DAY)
    assert not v["made"] and v["skipped"]
    plan.mark_made(conn, DAY)                                            # "we made it after all"
    assert plan.day_view(conn, DAY)["made"] and not plan.day_view(conn, DAY)["skipped"]
    v = plan.skip_day(conn, "2026-10-24")                                # answered the reminder with "not tonight"
    assert v["skipped"] and not v["made"] and plan.apply_due(conn, datetime(2026, 10, 25, 9, tzinfo=NY)) == []


def test_check_in_lists_what_ran_out_and_trash_groups_it_by_meal(conn):
    core.add_item(conn, name="Pasta sauce", location="pantry", qty_num=4, qty_unit="lb")
    noodles = core.add_item(conn, name="Spaghetti", location="pantry", qty_num=1, qty_unit="box")
    salsa = core.add_item(conn, name="Salsa", location="pantry", qty_num=1, qty_unit="jar")
    m = _spaghetti_night(conn, ["3 pounds pasta sauce", "spaghetti noodles"])
    cid = plan.mark_made(conn, DAY)["cook_id"]
    v = plan.cook_view(conn, cid)
    assert [u["name"] for u in v["used"]] == ["Pasta sauce"] and [c["name"] for c in v["candidates"]] == ["Spaghetti"]
    assert v["no_amount"] == [{"line": "spaghetti noodles", "item": "Spaghetti", "unit": "box"}]
    plan.mark_ran_out(conn, cid, [noodles["id"]])
    core.remove_item(conn, salsa["id"])                                   # removed by hand: an item, not a meal
    t = plan.trash(conn)
    assert [x["name"] for x in t["meals"]] == ["Spaghetti"] and len(t["meals"][0]["used"]) == 2
    assert [i["name"] for i in t["items"]] == ["Salsa"]
    one = [u for u in t["meals"][0]["used"] if u["name"] == "Spaghetti"][0]
    plan.restore_use(conn, one["id"])                                     # the noodles didn't run out after all
    assert core.get_item(conn, noodles["id"])["status"] == "active" and plan.day_view(conn, DAY)["made"]
    plan.undo_cook(conn, cid)                                             # "Put it all back"
    assert core.get_item(conn, v["used"][0]["item_id"])["qty_num"] == 4 and plan.trash(conn)["meals"] == []
    core.set_ingredient_amount(conn, m["id"], "spaghetti noodles", "1 box")
    assert core.get_family_meal(conn, m["id"])["ingredients"] == ["3 pounds pasta sauce", "1 box spaghetti noodles"]


def test_making_something_outside_the_plan(client):
    for n, q, u, s, su in (("Flour", 1, "bag", 5, "lb"), ("Eggs", 1, "carton", 12, "ct"), ("Chocolate chips", 2, "bag", 12, "oz")):
        client.post("/v1/items", json={"name": n, "location": "pantry", "qty_num": q, "qty_unit": u, "pkg_size": s, "pkg_unit": su}, headers=H)
    draft = client.post("/v1/meals/from-photo", files=[("photos", ("r.jpg", jpeg(), "image/jpeg"))], headers=H).json()
    assert draft["name"] == "Chocolate Chip Cookies" and draft["kind"] == "dessert"
    m = client.post("/v1/meals", json=draft | {"notes": None}, headers=H).json()
    v = client.post("/v1/cooked", json={"meal_id": m["id"], "by": "Elizabeth"}, headers=H).json()
    took = {u["name"]: u for u in v["used"]}
    assert set(took) == {"Flour", "Eggs", "Chocolate chips"} and v["made_by"] == "Elizabeth" and not v["plan_day"]
    assert took["Eggs"]["after_text"] == "10 ct left" or took["Eggs"]["qty_after"] == pytest.approx(10 / 12, abs=0.01)
    assert took["Chocolate chips"]["qty_after"] == pytest.approx(2 - 12 / 12, abs=0.05)       # 2 cups ~ 12 oz = one bag
    assert client.post(f"/v1/cooked/{v['id']}/undo", headers=H).json()["restored"] == 3


def test_needs_info_asks_once_and_only_about_food_meals_use(conn):
    core.add_item(conn, name="Spaghetti", location="pantry", qty_num=1, qty_unit="box")
    core.add_item(conn, name="Meatballs", location="freezer", qty_num=1, qty_unit="bag")
    core.add_item(conn, name="Pretzels", location="pantry", qty_num=1, qty_unit="bag")          # no meal uses it
    core.add_item(conn, name="Mystery jar", location="fridge", confidence=0.6)
    m = core.add_family_meal(conn, name="Spaghetti", ingredients=["8 oz spaghetti", "meatballs"])
    q = {g["item"]: [x["kind"] for x in g["questions"]] for g in needs.questions(conn)}
    assert q == {"Spaghetti": ["size"], "Mystery jar": ["unsure"]}          # recipe amounts: only for dinners coming up
    plan.set_day(conn, core.local_today(), meal_id=m["id"])
    q = {g["item"]: [x["kind"] for x in g["questions"]] for g in needs.questions(conn)}
    assert q == {"Spaghetti": ["size"], "Meatballs": ["amount"], "Mystery jar": ["unsure"]}
    needs.skip(conn, "unsure:" + str(core.list_items(conn, q="mystery")[0]["id"]))
    assert needs.count(conn) == 2


def test_reminder_goes_out_once_and_8pm_marks_it_made(conn, tmp_path):
    s = Settings(data_dir=tmp_path, remind_at="18:30")
    _spaghetti_night(conn, ["meatballs"])
    sent = []
    sender = lambda info, data: sent.append((info["endpoint"], data)) or 201
    conn.execute("INSERT INTO push_subs(endpoint,p256dh,auth,who,created_at) VALUES('https://push.example/1','k','a','Elizabeth',?)", (core.now(),))
    assert tick.run(conn, s, datetime(2026, 10, 24, 18, 0, tzinfo=NY), sender)["reminded"] is None       # too early
    assert tick.run(conn, s, datetime(2026, 10, 24, 18, 35, tzinfo=NY), sender)["reminded"] == 1
    assert "Spaghetti tonight" in sent[0][1]
    assert tick.run(conn, s, datetime(2026, 10, 24, 18, 40, tzinfo=NY), sender)["reminded"] is None      # only once
    out = tick.run(conn, s, datetime(2026, 10, 24, 20, 0, tzinfo=NY), sender)
    assert out["made"] == [DAY] and plan.day_view(conn, DAY)["auto"]
    gone = lambda info, data: 410                                       # a phone that uninstalled the app
    plan.set_day(conn, "2026-10-25", title="Tacos")
    conn.execute("UPDATE plan_days SET kind='meal' WHERE day='2026-10-25'")
    tick.run(conn, s, datetime(2026, 10, 25, 18, 31, tzinfo=NY), gone)
    assert conn.execute("SELECT COUNT(*) FROM push_subs").fetchone()[0] == 0


def test_push_subscription_endpoints(client):
    assert len(client.get("/v1/push/key", headers=H).json()["key"]) > 80
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "x", "auth": "y"}}
    assert client.post("/v1/push/subscribe", json={"subscription": sub, "who": "Elizabeth"}, headers=H).status_code == 200
    assert client.post("/v1/push/status", json={"endpoint": sub["endpoint"]}, headers=H).json() == {"subscribed": True}
    assert client.post("/v1/push/subscribe", json={"subscription": {"endpoint": "http://x"}}, headers=H).status_code == 400
    assert client.post("/v1/push/unsubscribe", json={"endpoint": sub["endpoint"]}, headers=H).json() == {"removed": True}


def test_old_made_days_get_a_meal_row_when_the_database_upgrades(tmp_path):
    import sqlite3
    p = tmp_path / "old.sqlite"
    old = sqlite3.connect(p)
    old.executescript(db.SCHEMA.split("-- Phones that asked")[0])
    old.execute("ALTER TABLE plan_days ADD COLUMN used_at TEXT")
    old.execute("INSERT INTO items(id,name,key,location,source,created_at,updated_at,qty_num) VALUES(1,'Ragú Sauce','rag sauce','pantry','photo','x','x',1)")
    old.execute("INSERT INTO plan_days(day,title,kind,updated_at,used_at) VALUES('2026-10-24','Spaghetti','meal','x','2026-10-24T22:39:19Z')")
    old.execute("INSERT INTO meals_cooked(name,cooked_at) VALUES('Spaghetti','2026-10-24T22:11:50Z')")
    old.execute("INSERT INTO plan_use(day,item_id,ingredient,qty_before,qty_after,unit,was_status) VALUES('2026-10-24',1,'3 pounds sauce',4,1,'lb','active')")
    old.commit(); old.close()
    conn = db.connect(p)
    assert core.get_item(conn, 1)["key"] == "ragu sauce"
    ev = plan.day_cook(conn, "2026-10-24")
    assert ev["name"] == "Spaghetti" and ev["reviewed_at"] and len(plan.cook_view(conn, ev["id"])["used"]) == 1
