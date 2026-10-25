import pytest

from app import core, db, sections
from tests.conftest import H


@pytest.fixture
def conn():
    return db.connect(":memory:")


@pytest.mark.parametrize("text,name,section", [
    ("Kids want the strawberry yogurt again", "strawberry yogurt", "dairy"),
    ("we need bread", "bread", "bakery"),
    ("Out of paper towels!", "paper towels", "household"),
    ("get more milk please", "milk", "dairy"),
    ("chocolate ice cream", "chocolate ice cream", "frozen"),
    ("diapers", "diapers", "baby"),
    ("something odd", "something odd", "other"),
])
def test_board_text_becomes_a_list_line(text, name, section):
    assert core.list_name(text) == name and sections.guess(name) == section


def test_board_feeds_the_list_and_ticks_stay_in_step(conn):
    b = core.board_add(conn, text="we need milk", author="Kid")
    line = core.shop_list(conn)["open"][0]
    assert line["name"] == "milk" and line["board_id"] == b["id"] and line["section"] == "dairy"
    core.shop_update(conn, line["id"], got=True)                         # ticked in the store ...
    assert core.board_list(conn)["open"] == []                           # ... is ticked on the board
    core.board_update(conn, b["id"], done=False)                         # unticked on the board ...
    assert core.shop_list(conn)["open"][0]["id"] == line["id"]           # ... is back on the list
    core.board_remove(conn, b["id"])
    assert core.shop_list(conn)["open"] == []


def test_no_duplicate_lines_and_store_check(conn):
    a = core.shop_add(conn, name="Eggs", store="giant")
    assert core.shop_add(conn, name="egg")["id"] == a["id"]
    b = core.board_add(conn, text="eggs")
    assert core.shop_list(conn)["open"][0]["board_id"] == b["id"]          # the board line joins the existing one
    with pytest.raises(core.PantryError):
        core.shop_add(conn, name="x", store="costco")
    assert core.shop_update(conn, a["id"], store="")["store"] is None


def test_finish_trip_moves_cart_to_history_and_pantry(conn):
    m = core.shop_add(conn, name="milk")
    ice = core.shop_add(conn, name="ice cream")
    soap = core.shop_add(conn, name="dish soap")
    keep = core.shop_add(conn, name="bread")
    for x in (m, ice, soap):
        core.shop_update(conn, x["id"], got=True)
    r = core.shop_finish(conn, [{"id": m["id"]}, {"id": ice["id"]}, {"id": keep["id"]}])   # bread is not in the cart: ignored
    assert r == {"bought": 3, "added_to_pantry": 2}
    pantry = {i["name"]: i["location"] for i in core.list_items(conn)}
    assert pantry == {"milk": "fridge", "ice cream": "freezer"}
    lst = core.shop_list(conn)
    assert [i["name"] for i in lst["open"]] == ["bread"] and lst["got"] == []
    assert core.shop_update(conn, m["id"], got=False) is None            # history is read-only


def test_list_api(client):
    r = client.post("/v1/list", json={"name": "Bananas", "store": "giant"}, headers=H)
    assert r.status_code == 201 and r.json()["section"] == "produce"
    client.post("/v1/list/many", json={"names": ["ground beef", "taco shells", ""]}, headers=H)
    body = client.get("/v1/list", headers=H).json()
    assert [i["name"] for i in body["open"]] == ["Bananas", "ground beef", "taco shells"]
    assert body["sections"]["produce"] == "Produce" and "giant" in body["stores"]
    i = body["open"][0]["id"]
    assert client.patch(f"/v1/list/{i}", json={"got": True}, headers=H).json()["status"] == "got"
    assert client.post("/v1/list/finish", json={"pantry": [{"id": i, "location": "counter"}]}, headers=H).json() == {"bought": 1, "added_to_pantry": 1}
    assert client.get("/v1/items", headers=H).json()["items"][0]["location"] == "counter"
    assert client.post("/v1/list", json={"name": "x", "store": "costco"}, headers=H).status_code == 400
    assert client.delete("/v1/list/999", headers=H).status_code == 404


def test_photo_names_items_but_adds_nothing(client, scripted):
    from tests.conftest import jpeg
    scripted.items = [{"name": "paper towels"}, {"name": "  "}, {"name": "mystery jar", "unsure_note": "label unreadable"}]
    r = client.post("/v1/list/photo", files=[("photos", ("a.jpg", jpeg(), "image/jpeg"))], headers=H)
    assert r.status_code == 200
    assert r.json()["items"] == [{"name": "paper towels", "note": ""}, {"name": "mystery jar", "note": "label unreadable"}]
    assert scripted.calls == [{"n": 1, "location": "list", "kind": "list"}]
    assert client.get("/v1/list", headers=H).json()["open"] == []           # nothing added until the app asks


def test_photo_errors_are_plain(client, scripted):
    from tests.conftest import jpeg
    assert client.post("/v1/list/photo", files=[("photos", ("a.jpg", b"nope", "image/jpeg"))], headers=H).status_code == 400
    scripted.fail = "boom"
    r = client.post("/v1/list/photo", files=[("photos", ("a.jpg", jpeg(), "image/jpeg"))], headers=H)
    assert r.status_code == 502 and "boom" in r.json()["detail"]
    assert client.post("/v1/list/photo", files=[("photos", ("a.jpg", jpeg(), "image/jpeg"))]).status_code == 401


def test_weekly_regulars_go_on_the_list_once_a_week(conn):
    from datetime import date
    core.staple_add(conn, name="Coke Zero")
    core.staple_add(conn, name="Pepsi Zero")
    fri, sat, next_thu, next_fri = date(2026, 10, 23), date(2026, 10, 24), date(2026, 10, 29), date(2026, 10, 30)
    assert core.staples_day(conn) == 4                                          # Friday
    assert [l["name"] for l in core.staples_due(conn, fri)] == ["Coke Zero", "Pepsi Zero"]
    assert core.shop_list(conn)["open"][0]["source"] == "weekly"
    assert core.staples_due(conn, sat) == []                                    # same week: not again
    line = core.shop_list(conn)["open"][0]
    core.shop_update(conn, line["id"], got=True)
    core.shop_finish(conn, [])                                                  # trip done
    assert core.staples_due(conn, next_thu) == []                               # still the same Friday-week
    assert len(core.staples_due(conn, next_fri)) == 2                           # next week they are back


def test_weekly_regular_removed_from_the_list_stays_off_until_next_week(conn):
    from datetime import date
    core.staple_add(conn, name="Dr Pepper Zero")
    core.staples_due(conn, date(2026, 10, 23))
    line = core.shop_list(conn)["open"][0]
    core.shop_remove(conn, line["id"])
    assert core.staples_due(conn, date(2026, 10, 25)) == []
    assert len(core.staples_due(conn, date(2026, 10, 25), force=True)) == 1      # the "put them on the list now" button


def test_weekly_regulars_api(client):
    r = client.post("/v1/staples", json={"name": "A&W Root Beer Zero"}, headers=H)
    assert r.status_code == 201
    assert [l["name"] for l in client.get("/v1/list", headers=H).json()["open"]] == ["A&W Root Beer Zero"]
    assert client.put("/v1/staples/day", json={"day": 5}, headers=H).json()["day_name"] == "Saturday"
    assert client.put("/v1/staples/day", json={"day": 9}, headers=H).status_code == 400
    assert client.delete(f"/v1/staples/{r.json()['id']}", headers=H).status_code == 200
    assert client.get("/v1/staples", headers=H).json()["items"] == []


def test_zero_sodas_match_ads_and_aisle():
    from app import deals
    ads = [{"name": "Coca-Cola Zero Sugar 12 pk", "store": "giant", "price": 5.0},
           {"name": "Pepsi, Coke or Dr Pepper 12-pack soft drinks", "store": "target", "price": 6.0},
           {"name": "A&W Root Beer Zero Sugar 12 pk", "store": "walmart", "price": 4.5},
           {"name": "Milk-Bone dog biscuits", "store": "giant", "price": 3.0}]
    got = {a["store"]: a["match"] for a in deals.match("Coke Zero", ads)}
    assert got == {"giant": "exact", "target": "similar"}
    assert [a["store"] for a in deals.match("A&W root beer zero", ads)] == ["walmart"]
    assert [a["store"] for a in deals.match("Dr Pepper Zero", ads)] == ["target"]
    assert sections.guess("Coke Zero") == sections.guess("Dr Pepper Zero") == sections.guess("Canada Dry Zero") == "drinks"


@pytest.mark.parametrize("name,drink", [
    ("Dr Pepper Zero Sugar", True), ("A&W Root Beer", True), ("Schweppes Ginger Ale", True), ("Pepsi (cans)", True),
    ("Ocean Spray White Cran Strawberry juice", True), ("Planet Oat Vanilla Oatmilk", True), ("Martinelli's Sparkling Cider", True),
    ("International Delight Irish Crème coffee creamer", True), ("Nestlé Coffee mate coffee creamer (red bottle)", True),
    ("Welch's Sparkling Rosé grape juice", True), ("Energy drinks", True),
    ("Wegmans 100% Lemon Juice (from concentrate)", False), ("Whole milk", False), ("Great Value Evaporated Milk", False),
    ("Nestle Carnation Malted Milk, Original", False), ("Chef's Cupboard Chicken Cooking Stock", False),
    ("Good & Gather Distilled White Vinegar", False), ("Great Value Chocolate Syrup", False), ("Ground beef", False),
    ("Northern Catch Chunk Light Tuna in Water", False), ("Brookdale White Premium Chunk Chicken Breast in water", False),
    ("Dole pineapple chunks in juice", False), ("Bottled water", True),
])
def test_drinks_are_told_apart_from_cooking_liquids(name, drink):
    assert sections.is_drink(name) is drink


def test_drinks_skip_the_pantry(conn):
    b = core.create_batch(conn, location="fridge")
    names = [p["name"] for p in core.set_pending(conn, b["id"], [{"name": "Coke Zero"}, {"name": "Whole milk"}, {"name": "Oat milk"}])]
    assert names == ["Whole milk"]
    for n in ("Pepsi Zero", "Eggs"):
        s = core.shop_add(conn, name=n)
        conn.execute("UPDATE shopping_items SET status='got' WHERE id=?", (s["id"],))
    got = core.shop_list(conn)["got"]
    assert {i["name"]: i["drink"] for i in got} == {"Pepsi Zero": True, "Eggs": False}
    assert core.shop_finish(conn, [{"id": i["id"], "location": "fridge"} for i in got])["added_to_pantry"] == 1
    assert [i["name"] for i in core.list_items(conn)] == ["Eggs"]
