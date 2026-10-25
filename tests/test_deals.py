import pytest
from fastapi.testclient import TestClient

from app import core, db, deals
from app.api import create_app
from tests.conftest import H

FLYERS = {"flyers": [
    {"id": 1, "merchant": "Giant Food", "name": "Weekly Ad", "valid_from": "2026-10-23T00:00:00-04:00", "valid_to": "2099-01-01T00:00:00-04:00"},
    {"id": 2, "merchant": "Target", "name": "Weekly", "valid_from": "2026-10-18T00:00:00-04:00", "valid_to": "2099-01-01T00:00:00-04:00"},
    {"id": 3, "merchant": "Costco", "name": "not ours"},
]}
ITEMS = {
    1: [{"id": 11, "name": "Giant Grade A Large White Eggs", "price": "1.79", "valid_to": "2099-01-01T00:00:00-04:00"},
        {"id": 12, "name": "Milk-Bone Dog Biscuits", "price": "4.99"},
        {"id": 13, "name": "Hershey's Milk Chocolate", "price": "1.00"},
        {"id": 14, "name": "Pepsi", "price": ""},                          # price only in the picture: skipped
        {"id": 15, "name": "73% Lean Ground Beef", "price": "3.49"}],
    2: [{"id": 21, "name": "Good & Gather large eggs", "price": "2.49"},
        {"id": 22, "name": "Chobani Greek yogurt", "price": "6.0"},
        {"id": 23, "name": "Gallon whole milk", "price": "3.29"}],
}
DETAILS = {11: {"description": "12 ct. ctn."}, 21: {"description": "12 ct.", "sale_story": "Target Circle deal"},
           15: {"post_price_text": "/lb.", "description": "Family Size"}, 22: {"pre_price_text": "6/"}, 23: {}}


class FakeFetch:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if "/flyers?" in url:
            return FLYERS
        if "/flyers/" in url:
            return {"items": ITEMS[int(url.split("/flyers/")[1].split("?")[0])]}
        return {"item": DETAILS.get(int(url.split("/items/")[1].split("?")[0]), {})}


@pytest.fixture
def conn():
    return db.connect(":memory:")


def test_match_is_careful():
    ads = [{"name": n, "price": p} for n, p in (("Milk-Bone Dog Biscuits", 4.99), ("Hershey's Milk Chocolate", 1.0),
                                                 ("Gallon whole milk", 3.29), ("Chobani Greek yogurt", 6.0))]
    assert [a["name"] for a in deals.match("milk", ads)] == ["Gallon whole milk"]
    y = deals.match("strawberry yogurt", ads)
    assert [(a["name"], a["match"]) for a in y] == [("Chobani Greek yogurt", "similar")]
    assert deals.match("", ads) == []
    assert deals.match("pumpkin delights", [{"name": "International Delight creamer", "price": 3.99}]) == []


def test_refresh_and_report(conn, settings):
    for n in ("eggs", "milk", "strawberry yogurt", "paper towels"):
        core.shop_add(conn, name=n)
    core.board_add(conn, text="we need ground beef")
    beef = next(i for i in core.shop_list(conn)["open"] if i["name"] == "ground beef")
    core.shop_update(conn, beef["id"], got=True)                       # in the cart: not "open"
    fake = FakeFetch()
    r = deals.refresh(conn, settings, fetch=fake, pause=0)
    assert r["flyers"] == 2 and r["new_items"] == 7                    # Costco ignored, Pepsi skipped
    assert "postal_code=21114" in fake.urls[0]
    rep = deals.report(conn)
    eggs = next(i for i in core.shop_list(conn)["open"] if i["name"] == "eggs")
    lines = rep["lines"][eggs["id"]]
    assert [(d["store"], d["price"], d["size_text"]) for d in lines] == [("giant", 1.79, "12 ct. ctn."), ("target", 2.49, "12 ct.")]
    assert rep["summary"]["giant"]["on_sale"] == 1 and rep["summary"]["target"]["on_sale"] == 2   # eggs; eggs + milk
    assert rep["updated"] and rep["has_ads"]
    # a second refresh reuses this week's flyers (no re-download)
    n = len(fake.urls)
    deals.refresh(conn, settings, fetch=fake, pause=0)
    assert not any("/flyers/" in u for u in fake.urls[n:])


def test_usuals_show_deals_not_on_the_list(conn, settings):
    s = core.shop_add(conn, name="ground beef")
    core.shop_update(conn, s["id"], got=True)
    core.shop_finish(conn, [])                                          # bought once: now a usual
    deals.refresh(conn, settings, fetch=FakeFetch(), pause=0)
    rep = deals.report(conn)
    assert rep["usuals"][0]["term"] == "ground beef"
    assert rep["usuals"][0]["deals"][0]["unit_text"] == "/lb."


def test_old_flyers_are_dropped(conn, settings):
    deals.refresh(conn, settings, fetch=FakeFetch(), pause=0)
    conn.execute("UPDATE ad_flyers SET valid_to='2000-01-01T00:00:00Z' WHERE id=2")
    only_giant = {"flyers": FLYERS["flyers"][:1]}                       # next week: Target's ad is gone
    deals.refresh(conn, settings, fetch=lambda u: only_giant if "/flyers?" in u else FakeFetch()(u), pause=0)
    assert {r[0] for r in conn.execute("SELECT DISTINCT store FROM ad_items")} == {"giant"}


def test_size_text():
    assert deals.size_of("3 ct. pkg.") == "3 ct. pkg."
    assert deals.size_of("Carnation Evaporated Milk is the perfect addition to recipes. 12 fl. oz. cans, 8 pack") == "12 fl. oz."
    assert deals.size_of(None) is None


def test_deals_api(settings, monkeypatch):
    calls = []
    fake = FakeFetch()
    monkeypatch.setattr(deals, "http_json", fake)
    monkeypatch.setattr(deals.time, "sleep", lambda s: calls.append(s))
    with TestClient(create_app(settings)) as c:
        c.post("/v1/list", json={"name": "eggs"}, headers=H)
        assert c.get("/v1/deals", headers=H).json()["has_ads"] is False
        assert c.post("/v1/deals/refresh", headers=H).json()["started"] is True
        rep = c.get("/v1/deals", headers=H).json()
        assert rep["has_ads"] and rep["summary"]["giant"]["on_sale"] == 1
        assert fake.urls and all(u.startswith(deals.BASE) for u in fake.urls)        # the fake was used, not the internet
        assert c.post("/v1/deals/refresh", headers=H).json()["started"] is False       # once per 10 minutes
        assert c.get("/v1/deals").status_code == 401


def test_store_ad_is_grouped(conn, settings, client):
    deals.refresh(conn, settings, fetch=FakeFetch(), pause=0)
    ad = deals.store_ad(conn, "giant")
    assert ad["count"] == 4                                             # 5 items, Pepsi had no price
    labels = [g["label"] for g in ad["groups"]]
    assert labels.index("Meat & seafood") < labels.index("Dairy & eggs")       # store walking order
    eggs = next(i for g in ad["groups"] for i in g["items"] if "Eggs" in i["name"])
    assert eggs["size_text"] == "12 ct. ctn." and eggs["price"] == 1.79
    assert client.get("/v1/deals/ad/costco", headers=H).status_code == 404
    assert client.get("/v1/deals/ad/giant", headers=H).json()["count"] == 0       # the client's own empty database


def test_ad_items_link_to_the_store_site(conn, settings):
    assert deals.product_url("http://www.walmart.com/ip/5136011926?adid=1500&veh=dsn") == "https://www.walmart.com/ip/5136011926"
    assert deals.product_url("https://www.harristeeter.com/pr/3-day-sale") is None          # a savings page, not the product
    assert deals.search_words("14.5 - 15 oz Hunt's or 10 oz. Rotel Can Tomatoes") == "Hunt's or Rotel Can Tomatoes"
    assert deals.search_words("Farmers Market Honey Crisp Apples") == "Honey Crisp Apples"
    url, kind = deals.link({"store": "harris_teeter", "name": "Farmers Market Hass Avocados", "url": None})
    assert kind == "search" and url == "https://www.harristeeter.com/search?query=Hass%20Avocados"
    assert deals.link({"store": "sams", "name": "x", "url": "https://www.samsclub.com/ip/abc/123"}) == ("https://www.samsclub.com/ip/abc/123", "product")
    DETAILS[11]["ttm_url"] = "https://giantfood.com/savings"                                 # Giant's ads only point at this
    deals.refresh(conn, settings, fetch=FakeFetch(), pause=0)
    ad = deals.store_ad(conn, "giant")
    eggs = [i for g in ad["groups"] for i in g["items"] if "Eggs" in i["name"]][0]
    assert eggs["link_kind"] == "search" and eggs["link"].startswith("https://giantfood.com/product-search/")


def test_canned_produce_and_candy_go_in_the_right_aisle():
    from app import sections
    assert sections.guess("14.5 - 15 oz Hunt's or 10 oz. Rotel Can Tomatoes") == "pantry"
    assert sections.guess("Cento San Marzano Peeled Tomatoes") == "pantry"
    assert sections.guess("Brach's Candy Corn") == "snacks"
    assert sections.guess("Roma tomatoes") == "produce" and sections.guess("Sweet corn") == "produce"
