import pytest

from app import core, db


@pytest.fixture
def conn():
    return db.connect(":memory:")


def test_normalize_matches_plurals():
    assert core.normalize_key("Eggs") == core.normalize_key("egg")
    assert core.normalize_key("Cherries") == core.normalize_key("cherry")
    assert core.normalize_key("Whole  Milk!") == "whole milk"
    assert core.normalize_key("hummus") == "hummu" or core.normalize_key("hummus")  # no crash on odd words
    assert core.normalize_key("glass") == "glass"


def test_add_list_update_remove(conn):
    it = core.add_item(conn, name="Whole Milk", location="fridge", qty_num=1, qty_unit="gallon")
    assert core.list_items(conn, location="fridge")[0]["name"] == "Whole Milk"
    assert core.list_items(conn, q="milk")[0]["id"] == it["id"]
    assert core.list_items(conn, location="pantry") == []
    core.update_item(conn, it["id"], qty_num=0.5, location="freezer")
    assert core.get_item(conn, it["id"])["location"] == "freezer"
    assert core.remove_item(conn, it["id"], used=True)
    assert core.list_items(conn) == []
    assert core.get_item(conn, it["id"])["status"] == "used"   # history is kept
    assert not core.remove_item(conn, it["id"])


def test_bad_location_and_name(conn):
    with pytest.raises(core.PantryError):
        core.add_item(conn, name="x", location="garage")
    with pytest.raises(core.PantryError):
        core.add_item(conn, name="  ", location="fridge")


def _review_batch(conn, location="fridge", kind="shelf", detected=()):
    b = core.create_batch(conn, location=location, kind=kind)
    core.add_photo(conn, b["id"], sha256="a" * 64, path="/nope", size=1)
    core.start_processing(conn, b["id"])
    core.set_pending(conn, b["id"], list(detected))
    return b["id"]


def test_pending_dedupes_and_suggests_merge(conn):
    existing = core.add_item(conn, name="Eggs", location="fridge", qty_num=6)
    bid = _review_batch(conn, detected=[
        {"name": "eggs", "qty_num": 12}, {"name": "Egg", "qty_num": 10}, {"name": "butter"}])
    pend = core.list_pending(conn, bid)
    assert [p["name"] for p in pend] == ["eggs", "butter"]
    assert pend[0]["qty_num"] == 12            # the larger count wins
    assert pend[0]["merge_with_item_id"] == existing["id"]
    assert pend[1]["merge_with_item_id"] is None


def test_confirm_shelf_photo_recounts_not_doubles(conn):
    core.add_item(conn, name="Eggs", location="fridge", qty_num=6)
    bid = _review_batch(conn, detected=[{"name": "eggs", "qty_num": 12}, {"name": "butter", "qty_num": 1}])
    out = core.confirm_batch(conn, bid)
    assert out == {"added": 1, "updated": 1, "skipped": 0}
    eggs = core.list_items(conn, q="eggs")
    assert len(eggs) == 1 and eggs[0]["qty_num"] == 12
    assert core.get_batch(conn, bid)["status"] == "confirmed"
    assert core.list_pending(conn, bid) == []


def test_confirm_receipt_adds_to_stock(conn):
    core.add_item(conn, name="Eggs", location="fridge", qty_num=6)
    bid = _review_batch(conn, kind="receipt", detected=[{"name": "eggs", "qty_num": 12}])
    core.confirm_batch(conn, bid)
    item = core.list_items(conn, q="eggs")[0]
    assert item["qty_num"] == 18 and item["purchased_at"]


def test_delete_decision_is_skipped_and_edits_apply(conn):
    bid = _review_batch(conn, detected=[{"name": "mystery jar"}, {"name": "jam"}])
    jar, jam = core.list_pending(conn, bid)
    core.update_pending(conn, jar["id"], decision="delete")
    core.update_pending(conn, jam["id"], name="Strawberry Jam", qty_num=2)
    core.add_pending(conn, bid, name="rice", qty_num=1)
    out = core.confirm_batch(conn, bid)
    assert out["added"] == 2 and out["skipped"] == 1
    assert {i["name"] for i in core.list_items(conn)} == {"Strawberry Jam", "rice"}


def test_state_rules(conn):
    b = core.create_batch(conn, location="pantry")
    with pytest.raises(core.PantryError):
        core.start_processing(conn, b["id"])           # no photos yet
    with pytest.raises(core.PantryError):
        core.confirm_batch(conn, b["id"])               # not in review
    core.add_photo(conn, b["id"], sha256="b" * 64, path="/x", size=1)
    _, is_new = core.add_photo(conn, b["id"], sha256="b" * 64, path="/x", size=1)
    assert not is_new                                   # same photo twice is kept once
    with pytest.raises(core.PantryError):
        core.create_batch(conn, location="pantry", kind="video")


def test_discard(conn):
    bid = _review_batch(conn, detected=[{"name": "jam"}])
    assert core.discard_batch(conn, bid)
    assert core.list_items(conn) == []
    assert not core.discard_batch(conn, bid)


def test_long_notes_are_cut_short(conn):
    long = "Large tub that looks nearly empty, with only a thin layer left at the bottom. The size text is too small to read."
    it = core.add_item(conn, name="Yogurt", location="fridge", qty_note=long)
    assert len(it["qty_note"]) <= 60 and not it["qty_note"].endswith(" ")
    assert core.update_item(conn, it["id"], qty_note=long)["qty_note"] == it["qty_note"]
