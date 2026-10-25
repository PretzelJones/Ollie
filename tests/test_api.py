import io

import pytest

from PIL import Image

from app import core
from tests.conftest import H, jpeg


def mk_batch(client, location="fridge", kind="shelf"):
    r = client.post("/v1/batches", json={"location": location, "kind": kind}, headers=H)
    assert r.status_code == 201
    return r.json()["id"]


def upload(client, bid, data=None):
    return client.post(f"/v1/batches/{bid}/photos", files={"photo": ("p.jpg", data or jpeg(), "image/jpeg")}, headers=H)


def test_auth_required(client):
    assert client.get("/v1/health").status_code == 200
    assert client.get("/v1/items").status_code == 401
    assert client.get("/v1/items", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/v1/items", headers=H).status_code == 200


def test_no_token_configured_refuses(tmp_path):
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.config import Settings
    with TestClient(create_app(Settings(data_dir=tmp_path, api_token="", web_dir=tmp_path / "x"))) as c:
        assert c.get("/v1/items", headers=H).status_code == 503


def test_photo_is_resized_and_deduped(client, settings):
    bid = mk_batch(client)
    r = upload(client, bid)
    assert r.status_code == 201 and r.json()["duplicate"] is False
    assert upload(client, bid).json()["duplicate"] is True
    path = next(settings.photo_dir.rglob("*.jpg"))
    assert max(Image.open(path).size) == settings.max_image_edge


def test_bad_upload(client):
    bid = mk_batch(client)
    r = client.post(f"/v1/batches/{bid}/photos", files={"photo": ("x.jpg", b"not an image", "image/jpeg")}, headers=H)
    assert r.status_code == 400
    assert client.post("/v1/batches/999/photos", files={"photo": ("p.jpg", jpeg(), "image/jpeg")}, headers=H).status_code == 404


def test_full_flow_photo_to_pantry(client, scripted):
    scripted.items = [{"name": "whole milk", "qty_num": 1, "qty_unit": "gallon"},
                      {"name": "leftovers", "unsure_note": "can't tell what this is"}]
    bid = mk_batch(client)
    upload(client, bid)
    upload(client, bid, jpeg((10, 200, 10)))
    r = client.post(f"/v1/batches/{bid}/process", headers=H)
    assert r.status_code == 202
    b = client.get(f"/v1/batches/{bid}", headers=H).json()
    assert b["status"] == "review"                        # background task has run by now in the test client
    assert scripted.calls == [{"n": 2, "location": "fridge", "kind": "shelf"}]
    assert [p["name"] for p in b["pending"]] == ["whole milk", "leftovers"]
    assert b["pending"][1]["unsure_note"]
    # nothing is in the pantry until confirmed
    assert client.get("/v1/items", headers=H).json()["items"] == []
    # fix one, delete one, confirm
    client.patch(f"/v1/pending/{b['pending'][0]['id']}", json={"qty_num": 2}, headers=H)
    client.patch(f"/v1/pending/{b['pending'][1]['id']}", json={"decision": "delete"}, headers=H)
    assert client.post(f"/v1/batches/{bid}/confirm", headers=H).json() == {"added": 1, "updated": 0, "skipped": 1}
    items = client.get("/v1/items?location=fridge", headers=H).json()["items"]
    assert [(i["name"], i["qty_num"], i["source"]) for i in items] == [("whole milk", 2.0, "photo")]
    # usage was logged with the estimated cost (1000 in * $3 + 200 out * $15 per million)
    u = client.get("/v1/usage", headers=H).json()
    assert u["last_30_days"][0]["feature"] == "vision_shelf"
    assert abs(u["spend_today"] - 0.006) < 1e-6


def test_vision_failure_is_reported_not_stuck(client, scripted):
    scripted.fail = "boom"
    bid = mk_batch(client)
    upload(client, bid)
    client.post(f"/v1/batches/{bid}/process", headers=H)
    b = client.get(f"/v1/batches/{bid}", headers=H).json()
    assert b["status"] == "error" and "boom" in b["error"]
    scripted.fail = None
    scripted.items = [{"name": "jam"}]
    assert client.post(f"/v1/batches/{bid}/process", headers=H).status_code == 202   # retry works
    assert client.get(f"/v1/batches/{bid}", headers=H).json()["status"] == "review"


def test_daily_cost_cap(client, settings, scripted):
    settings.daily_cost_cap = 0.001
    scripted.items = [{"name": "jam"}]
    for _ in range(2):
        bid = mk_batch(client)
        upload(client, bid)
        client.post(f"/v1/batches/{bid}/process", headers=H)
    b = client.get(f"/v1/batches/{bid}", headers=H).json()
    assert b["status"] == "error" and "cap" in b["error"]


def test_items_crud(client):
    r = client.post("/v1/items", json={"name": "Rice", "location": "pantry", "qty_num": 2}, headers=H)
    assert r.status_code == 201
    iid = r.json()["id"]
    assert client.patch(f"/v1/items/{iid}", json={"qty_num": 1}, headers=H).json()["qty_num"] == 1
    assert client.post("/v1/items", json={"name": "x", "location": "garage"}, headers=H).status_code == 400
    assert client.delete(f"/v1/items/{iid}", headers=H).status_code == 200
    assert client.delete(f"/v1/items/{iid}", headers=H).status_code == 404
    assert client.patch("/v1/items/999", json={"qty_num": 1}, headers=H).status_code == 404


def test_cannot_edit_pending_after_confirm(client, scripted):
    scripted.items = [{"name": "jam"}]
    bid = mk_batch(client)
    upload(client, bid)
    client.post(f"/v1/batches/{bid}/process", headers=H)
    pid = client.get(f"/v1/batches/{bid}", headers=H).json()["pending"][0]["id"]
    client.post(f"/v1/batches/{bid}/confirm", headers=H)
    assert client.post(f"/v1/batches/{bid}/confirm", headers=H).status_code == 400
    assert client.patch(f"/v1/pending/{pid}", json={"name": "x"}, headers=H).status_code == 404


def test_photo_limit(client, settings):
    settings.max_photos_per_batch = 2
    bid = mk_batch(client)
    for c in [(1, 1, 1), (2, 2, 2)]:
        assert upload(client, bid, jpeg(c)).status_code == 201
    assert upload(client, bid, jpeg((3, 3, 3))).status_code == 400


def test_daily_read_cap(client, settings, scripted):
    settings.daily_call_cap = 1
    scripted.items = [{"name": "jam"}]
    for _ in range(2):
        bid = mk_batch(client)
        upload(client, bid)
        client.post(f"/v1/batches/{bid}/process", headers=H)
    b = client.get(f"/v1/batches/{bid}", headers=H).json()
    assert b["status"] == "error" and "read limit" in b["error"]
    assert client.get("/v1/usage", headers=H).json()["reads_today"] == 1


def test_concurrent_requests_on_a_real_server(settings, scripted):
    """The in-process test client hid a lock bug (acquire and release in different threads) that hung the real server."""
    import socket
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import httpx
    import uvicorn

    from app.api import create_app

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(create_app(settings, backend=scripted), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        base = f"http://127.0.0.1:{port}"

        def work(i):
            with httpx.Client(base_url=base, headers=H, timeout=10) as c:
                assert c.post("/v1/items", json={"name": f"thing {i}", "location": "pantry"}).status_code == 201
                bid = c.post("/v1/batches", json={"location": "fridge"}).json()["id"]
                assert c.post(f"/v1/batches/{bid}/photos", files={"photo": ("p.jpg", jpeg((i, i, i), (400, 300)), "image/jpeg")}).status_code == 201
                assert c.get("/v1/items").status_code == 200
                return True

        with ThreadPoolExecutor(12) as ex:
            assert all(ex.map(work, range(40)))
        with httpx.Client(base_url=base, headers=H, timeout=10) as c:
            assert len(c.get("/v1/items").json()["items"]) == 40
    finally:
        server.should_exit = True
        t.join(5)


def test_static_files_are_never_cached(tmp_path, settings):
    from fastapi.testclient import TestClient
    from app.api import create_app
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html>x</html>")
    (tmp_path / "web" / "app.js").write_text("1")
    settings.web_dir = tmp_path / "web"
    with TestClient(create_app(settings)) as c:
        assert c.get("/app.js").headers["cache-control"] == "no-cache"
        assert c.get("/").headers["cache-control"] == "no-cache"


def test_bulk_move_and_remove(client):
    ids = [client.post("/v1/items", json={"name": n, "location": "fridge"}, headers=H).json()["id"] for n in ("rice", "pasta", "jam")]
    r = client.post("/v1/items/bulk", json={"ids": ids[:2], "action": "move", "location": "pantry"}, headers=H)
    assert r.json() == {"changed": 2}
    locs = {i["name"]: i["location"] for i in client.get("/v1/items", headers=H).json()["items"]}
    assert locs == {"rice": "pantry", "pasta": "pantry", "jam": "fridge"}
    assert client.post("/v1/items/bulk", json={"ids": ids, "action": "move", "location": "garage"}, headers=H).status_code == 400
    assert client.post("/v1/items/bulk", json={"ids": [ids[2], 9999], "action": "remove"}, headers=H).json() == {"changed": 1}
    assert client.post("/v1/items/bulk", json={"ids": ids[:1], "action": "used"}, headers=H).json() == {"changed": 1}
    assert client.post("/v1/items/bulk", json={"ids": [], "action": "move", "location": "pantry"}, headers=H).json() == {"changed": 0}
    assert client.post("/v1/items/bulk", json={"ids": ids}, headers=H).status_code == 400   # move needs a location


@pytest.mark.parametrize("peer,real_ip,ok", [
    ("192.168.2.50", None, True),            # phone on the home Wi-Fi, straight to the app
    ("127.0.0.1", "192.168.2.50", True),     # same phone through Caddy
    ("127.0.0.1", None, False),              # through Caddy with no real address: fail closed
    ("127.0.0.1", "10.10.10.2", True),       # phone on cellular through WireGuard
    ("127.0.0.1", "10.10.11.2", False),      # a neighbouring range is not WireGuard
    ("127.0.0.1", "192.168.2.1", False),     # the router (port forwards, hairpin NAT) never counts
    ("127.0.0.1", "96.244.52.110", False),   # the internet, through Caddy
    ("10.0.0.5", None, False),               # another network
])
def test_home_network_needs_no_code(settings, peer, real_ip, ok):
    from fastapi.testclient import TestClient
    from app.api import create_app
    headers = {"X-Real-IP": real_ip} if real_ip else {}
    with TestClient(create_app(settings), client=(peer, 50000)) as c:
        assert (c.get("/v1/items", headers=headers).status_code == 200) is ok
        assert c.get("/v1/items", headers={**headers, **H}).status_code == 200          # the code always works
        assert (c.post("/v1/board", json={"text": "x"}, headers=headers).status_code == 201) is ok


def test_lan_device_cannot_fake_its_address(settings):
    from fastapi.testclient import TestClient
    from app.api import create_app
    with TestClient(create_app(settings), client=("10.0.0.5", 50000)) as c:     # X-Real-IP only counts from Caddy
        assert c.get("/v1/items", headers={"X-Real-IP": "192.168.2.50"}).status_code == 401


def test_trust_can_be_turned_off(settings):
    from fastapi.testclient import TestClient
    from app.api import create_app
    settings.trusted_nets = ""
    with TestClient(create_app(settings), client=("192.168.2.50", 50000)) as c:
        assert c.get("/v1/items").status_code == 401


def test_removed_and_used_items_go_to_the_trash_and_can_be_restored(client):
    a = client.post("/v1/items", json={"name": "Old Salsa", "location": "pantry"}, headers=H).json()
    b = client.post("/v1/items", json={"name": "Old Milk", "location": "fridge"}, headers=H).json()
    c = client.post("/v1/items", json={"name": "Keeper", "location": "pantry"}, headers=H).json()
    client.delete(f"/v1/items/{a['id']}", headers=H)
    client.delete(f"/v1/items/{b['id']}?used=true", headers=H)
    trash = client.get("/v1/items/trash", headers=H).json()["items"]
    assert {i["name"]: i["status"] for i in trash} == {"Old Milk": "used", "Old Salsa": "removed"}
    assert "Old Salsa" not in [i["name"] for i in client.get("/v1/items", headers=H).json()["items"]]
    r = client.post(f"/v1/items/{a['id']}/restore", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["location"] == "pantry"
    assert "Old Salsa" in [i["name"] for i in client.get("/v1/items", headers=H).json()["items"]]
    assert [i["name"] for i in client.get("/v1/items/trash", headers=H).json()["items"]] == ["Old Milk"]
    assert client.post(f"/v1/items/{c['id']}/restore", headers=H).status_code == 404          # not in the trash
    assert client.post("/v1/items/999999/restore", headers=H).status_code == 404
