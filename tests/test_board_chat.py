import json

import pytest
from fastapi.testclient import TestClient

from app import chat, core, db
from app.api import create_app
from tests.conftest import H


@pytest.fixture
def conn():
    return db.connect(":memory:")


def test_board_add_dedupes_and_ticks_off(conn):
    a = core.board_add(conn, text="  Milk ", author="Sean")
    assert a["text"] == "Milk" and a["author"] == "Sean"
    assert core.board_add(conn, text="milk")["id"] == a["id"]            # same thing twice is one thing
    with pytest.raises(core.PantryError):
        core.board_add(conn, text="   ")
    core.board_update(conn, a["id"], done=True)
    b = core.board_list(conn)
    assert b["open"] == [] and b["done"][0]["id"] == a["id"]
    assert core.board_add(conn, text="milk")["id"] != a["id"]            # needed again after it was bought
    assert core.board_clear_done(conn) == 1
    assert core.board_update(conn, 999, done=True) is None


def test_board_api(client):
    r = client.post("/v1/board", json={"text": "diapers", "author": "Elizabeth"}, headers=H)
    assert r.status_code == 201
    i = r.json()["id"]
    assert client.patch(f"/v1/board/{i}", json={"done": True}, headers=H).json()["done_at"]
    assert client.get("/v1/board", headers=H).json()["done"][0]["text"] == "diapers"
    assert client.delete("/v1/board/done", headers=H).json() == {"removed": 1}
    assert client.delete(f"/v1/board/{i}", headers=H).status_code == 404
    assert client.post("/v1/board", json={"text": ""}, headers=H).status_code == 400
    assert client.get("/v1/board").status_code == 401


def test_prompt_has_context_and_history(conn):
    core.add_item(conn, name="Penne pasta", location="pantry", qty_num=2, qty_unit="box")
    core.board_add(conn, text="eggs")
    hist = [core.chat_add(conn, role="user", text="hi", author="Sean"), core.chat_add(conn, role="assistant", text="Hello!")]
    p = chat.build_prompt(conn, hist, "what can I make?", "Sean")
    assert "Penne pasta (2 boxes)" in p and "NEEDS BOARD (already requested): eggs" in p
    assert "Sean: hi" in p and "Ollie: Hello!" in p and "Sean (new message): what can I make?" in p


def test_resolve_actions_only_keeps_sane_ones(conn):
    milk = core.add_item(conn, name="Whole milk", location="fridge")
    raw = [{"type": "add_board", "text": " eggs "}, {"type": "mark_used", "name": "milk"}, {"type": "mark_used", "name": "caviar"},
           {"type": "add_item", "name": "bread", "location": "garage", "qty_num": "2"}, {"type": "rm -rf"}, "junk"]
    out = chat.resolve_actions(conn, raw)
    assert [a["type"] for a in out] == ["board_add", "item_used", "item_add"]
    assert out[0]["text"] == "eggs" and out[1]["ids"] == [milk["id"]]
    assert out[2]["location"] == "pantry" and out[2]["qty_num"] == 2.0
    assert chat.resolve_actions(conn, "nope") == []


def test_parse_reply_tolerates_plain_text():
    assert chat.parse_reply('```json\n{"reply": "Yes!", "actions": []}\n```') == ("Yes!", [])
    assert chat.parse_reply("Just chatting") == ("Just chatting", [])
    assert chat.parse_reply('{"other": 1}')[1] == []


def test_chat_api_saves_both_sides(settings):
    fake = chat.FakeChat(reply="Add eggs?", actions=[{"type": "add_board", "text": "eggs"}])
    with TestClient(create_app(settings, chatter=fake)) as c:
        r = c.post("/v1/chat", json={"text": "we're out of eggs", "author": "Sean"}, headers=H).json()
        assert r["error"] is None and r["reply"]["text"] == "Add eggs?"
        assert r["reply"]["actions"][0]["type"] == "board_add"
        msgs = c.get("/v1/chat?who=Sean", headers=H).json()["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant"]
        assert c.post(f"/v1/chat/{r['reply']['id']}/resolve", headers=H).json() == {"ok": True}
        assert c.get("/v1/chat?who=Sean", headers=H).json()["messages"][1]["actions"] == []
        c.post("/v1/chat", json={"text": "and milk", "author": "Sean"}, headers=H)
        assert "Sean: we're out of eggs" in fake.prompts[-1]                # earlier turns go along
        gone = c.delete(f"/v1/chat/{r['message']['id']}", headers=H).json()       # one message, and Ollie's answer to it
        assert gone == {"ok": True, "removed": [r["message"]["id"], r["reply"]["id"]]}
        assert c.delete(f"/v1/chat/{r['message']['id']}", headers=H).status_code == 404
        assert [m["text"] for m in c.get("/v1/chat?who=Sean", headers=H).json()["messages"]] == ["and milk", "Add eggs?"]
        last = c.get("/v1/chat?who=Sean", headers=H).json()["messages"][-1]
        assert c.delete(f"/v1/chat/{last['id']}", headers=H).json()["removed"] == [last["id"]]          # Ollie's alone
        assert c.delete("/v1/chat?who=Sean", headers=H).json()["removed"] == 1


def test_chat_api_when_ai_fails(settings):
    class Broken:
        def ask(self, prompt): raise RuntimeError("Not logged in")
    with TestClient(create_app(settings, chatter=Broken())) as c:
        r = c.post("/v1/chat", json={"text": "hello"}, headers=H).json()
        assert r["reply"] is None and "Couldn't reach" in r["error"] and r["message"]["text"] == "hello"


def test_claude_chat_runs_without_tools(settings):
    seen = {}
    def runner(cmd, **kw):
        seen["cmd"] = cmd
        class P: returncode = 0; stderr = ""; stdout = json.dumps({"result": '{"reply":"hi","actions":[]}', "usage": {"input_tokens": 5, "output_tokens": 2}})
        return P()
    text, actions, usage = chat.ClaudeChat(settings, runner=runner, environ={"CLAUDE_CODE_OAUTH_TOKEN": "x"}).ask("p")
    assert text == "hi" and actions == [] and usage["output_tokens"] == 2
    cmd = seen["cmd"]
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--model") + 1] == settings.chat_model


def test_board_only_code_is_limited(settings, monkeypatch):
    settings.board_token = "kids"
    K = {"Authorization": "Bearer kids"}
    with TestClient(create_app(settings, chatter=chat.FakeChat())) as c:
        r = c.post("/v1/board", json={"text": "juice boxes", "author": "Kid"}, headers=K)
        assert r.status_code == 201
        assert c.get("/v1/board", headers=K).json()["open"][0]["text"] == "juice boxes"
        for method, path in (("GET", "/v1/items"), ("GET", "/v1/chat"), ("POST", "/v1/chat"), ("DELETE", "/v1/board/done"),
                             ("PATCH", f"/v1/board/{r.json()['id']}")):
            assert c.request(method, path, headers=K, json={"text": "x", "done": True}).status_code == 401, path
        old = c.post("/v1/board", json={"text": "old thing"}, headers=H).json()
        with c.app.state.lock:
            c.app.state.conn.execute("UPDATE board_items SET created_at='2020-01-01T00:00:00Z' WHERE id=?", (old["id"],))
        assert c.delete(f"/v1/board/{old['id']}", headers=K).status_code == 400          # too old to undo
        assert c.delete(f"/v1/board/{r.json()['id']}", headers=K).status_code == 200     # fresh: undo works
        assert c.delete(f"/v1/board/{old['id']}", headers=H).status_code == 200          # the full code can remove anything
    settings.board_token = ""
    with TestClient(create_app(settings)) as c:
        assert c.get("/v1/board", headers={"Authorization": "Bearer "}).status_code == 401  # an empty board code never matches


def test_chat_can_propose_rules_meals_and_plan_days(conn):
    raw = [{"type": "add_rule", "person": "Brody", "keyword": " Meatloaf ", "home_only": False, "instead": "chicken nuggets",
            "instead_items": ["chicken nuggets"]},
           {"type": "add_rule", "person": "Emma", "keyword": ""},                         # no keyword: dropped
           {"type": "add_meal", "name": "Chili", "kind": "soup", "ingredients": ["ground beef", "kidney beans"]},
           {"type": "plan_day", "date": "2026-10-27", "meal": "Chili"},
           {"type": "plan_day", "date": "Tuesday", "meal": "Chili"}]                      # bad date: dropped
    out = chat.resolve_actions(conn, raw)
    assert [a["type"] for a in out] == ["rule_add", "meal_add", "plan_set"]
    assert out[0]["keyword"] == "meatloaf" and out[0]["label"] == "Save: Brody skips meatloaf meals, has chicken nuggets instead"
    assert out[1]["kind"] == "home" and out[1]["ingredients"] == ["ground beef", "kidney beans"]
    assert out[2]["day"] == "2026-10-27" and out[2]["label"] == "Plan Tue Oct 27: Chili"


def test_chat_prompt_knows_family_rules_and_plan(conn):
    from app import plan
    plan.add_rule(conn, person="Brody", keyword="burger", swap_text="Hot dog on a bun")
    p = chat.build_prompt(conn, [], "what's planned?", "Sean")
    assert "FAMILY: Brody" in p and "Brody: no burger -> Hot dog on a bun" in p and "DINNER PLAN (next 7 days)" in p


def test_assistant_has_a_name(settings):
    assert "You are Ollie" in chat.system_prompt(settings.assistant_name)
    c = db.connect(":memory:")
    hist = [core.chat_add(c, role="assistant", text="Hi, I can help!")]
    assert "Ollie: Hi, I can help!" in chat.build_prompt(c, hist, "hello", "Sean", "Ollie")
    with TestClient(create_app(settings)) as cl:
        assert cl.get("/v1/config", headers=H).json()["assistant"] == "Ollie"


def test_chat_can_do_what_the_buttons_do(conn):
    from app import plan
    from datetime import date, timedelta
    keep = core.add_item(conn, name="Ragu sauce", location="pantry", qty_num=4, qty_unit="lb")
    gone = core.add_item(conn, name="Old salsa", location="fridge")
    core.remove_item(conn, gone["id"])
    meal = core.add_family_meal(conn, name="Tacos", ingredients=["ground beef", "taco shells"])
    line = core.shop_add(conn, name="eggs")
    st = core.staple_add(conn, name="Coke Zero")
    rule = plan.add_rule(conn, person="Brody", keyword="chili")
    day = (date.today() + timedelta(days=1)).isoformat()
    plan.set_day(conn, day, meal_id=meal["id"])
    p = chat.build_prompt(conn, [], "hi", "Sean")
    assert f"Old salsa [id {gone['id']}] removed" in p and f"Ragu sauce (4 lb) [id {keep['id']}]" in p
    assert f"eggs [id {line['id']}]" in p and f"Coke Zero [id {st['id']}]" in p and f"Tacos [id {meal['id']}]" in p
    raw = [{"type": "restore_item", "id": gone["id"]}, {"type": "restore_item", "id": keep["id"]},     # active: not in the trash
           {"type": "edit_item", "id": keep["id"], "qty_num": 1, "location": "fridge"},
           {"type": "remove_item", "id": 99999},                                                          # made-up id: dropped
           {"type": "rate_meal", "meal_id": meal["id"], "stars": 5, "date": day},
           {"type": "set_effort", "meal_id": meal["id"], "effort": "easy"},
           {"type": "plan_day", "date": day, "meal": "Pizza"}]
    out = chat.resolve_actions(conn, raw)
    assert [a["type"] for a in out] == ["item_restore", "item_edit", "meal_rate", "meal_effort", "plan_set"]
    assert out[1]["changes"] == {"qty_num": 1.0, "location": "fridge"} and "move to the fridge" in out[1]["label"]
    assert out[2]["day"] == day and out[2]["stars"] == 5 and "confirm" not in out[0]
    assert out[4]["confirm"] == f"Replace Tacos with Pizza for {chat._dlabel(date.fromisoformat(day))}?"
    raw = [{"type": "remove_item", "id": keep["id"]}, {"type": "remove_list", "id": line["id"]},
           {"type": "remove_weekly", "id": st["id"]}, {"type": "remove_rule", "id": rule["id"]},
           {"type": "clear_day", "date": day}, {"type": "remove_meal", "meal_id": meal["id"]}]
    out = chat.resolve_actions(conn, raw)
    assert [a["type"] for a in out] == ["item_remove", "list_remove", "weekly_remove", "rule_remove", "plan_clear", "meal_remove"]
    assert all(a.get("confirm") for a in out)                 # anything that takes something away asks first
    raw = [{"type": "weekly_day", "day": "monday"}, {"type": "mark_made", "date": day}, {"type": "day_note", "date": day, "note": "late"},
           {"type": "plan_week", "dates": [day, "2001-01-01"]}, {"type": "edit_meal", "meal_id": meal["id"], "ingredients": ["1 lb ground beef"]},
           {"type": "add_list", "name": "milk", "store": "giant"}]
    out = chat.resolve_actions(conn, raw)
    assert [a["type"] for a in out] == ["weekly_day", "plan_made", "plan_note", "plan_generate", "meal_edit", "list_add"]
    assert out[0]["day"] == 0 and out[3]["todo"] == [day] and out[3]["confirm"] and out[4]["changes"] == {"ingredients": ["1 lb ground beef"]}


def test_add_screen_chat_sees_and_fixes_what_the_photos_found(client, scripted):
    from tests.conftest import jpeg
    scripted.items = [{"name": "Pasta sauce", "qty_num": 1, "qty_unit": "jar"}, {"name": "Mystery tub", "unsure_note": "label hidden"}]
    b = client.post("/v1/batches", json={"location": "pantry"}, headers=H).json()
    client.post(f"/v1/batches/{b['id']}/photos", files={"photo": ("a.jpg", jpeg(), "image/jpeg")}, headers=H)
    client.post(f"/v1/batches/{b['id']}/process", headers=H)
    conn = client.app.state.conn
    sauce, tub = core.list_pending(conn, b["id"])
    p = chat.build_prompt(conn, [], "the sauce is 2 jars", "Sean", context="add")
    assert f"Pasta sauce (1 jar; size not found) [pending {sauce['id']}]" in p and f"[batch {b['id']}]" in p and "edit_pending" in p
    assert "edit_pending" not in chat.build_prompt(conn, [], "hi", "Sean")                     # only on the Add screens
    acts = chat.resolve_actions(conn, [
        {"type": "edit_pending", "id": sauce["id"], "qty_num": 2, "size_num": 24, "size_unit": "oz"},
        {"type": "drop_pending", "id": tub["id"]},
        {"type": "move_pending", "ids": [sauce["id"], tub["id"]], "location": "fridge"},
        {"type": "add_pending", "batch": b["id"], "name": "Alfredo sauce", "qty_num": 1, "qty_unit": "jar"},
        {"type": "edit_pending", "id": 99999, "name": "nope"},                                  # made-up id: dropped
        {"type": "add_pending", "batch": b["id"], "name": "Coke Zero"}])                        # drinks aren't tracked
    assert [a["type"] for a in acts] == ["pending_edit", "pending_edit", "pending_move", "pending_add"]
    assert acts[0]["label"] == "Pasta sauce: amount 2 jars · 24 oz each" and acts[1]["changes"] == {"decision": "delete"}
    client.post(f"/v1/batches/{b['id']}/confirm", headers=H)
    assert chat.resolve_actions(conn, [{"type": "drop_pending", "id": sauce["id"]}]) == []     # already saved: nothing to fix


def test_ask_ollie_on_the_add_screens_is_its_own_thread(client):
    client.post("/v1/chat", json={"text": "what's for dinner?"}, headers=H)
    client.post("/v1/chat", json={"text": "the sauce is 2 jars", "context": "add"}, headers=H)
    main = [m["text"] for m in client.get("/v1/chat", headers=H).json()["messages"] if m["role"] == "user"]
    add = [m["text"] for m in client.get("/v1/chat?thread=add", headers=H).json()["messages"] if m["role"] == "user"]
    assert main == ["what's for dinner?"] and add == ["the sauce is 2 jars"]
    assert client.delete("/v1/chat?thread=add", headers=H).json()["removed"] >= 1        # clearing one leaves the other
    assert client.get("/v1/chat?thread=add", headers=H).json()["messages"] == []
    assert len(client.get("/v1/chat", headers=H).json()["messages"]) >= 1
    assert client.delete("/v1/chat", headers=H).json()["removed"] >= 1


def test_chat_sees_and_changes_sides(conn):
    from app import plan
    from datetime import date, timedelta
    d1, d2 = (date.today() + timedelta(days=1)).isoformat(), (date.today() + timedelta(days=2)).isoformat()
    tacos = core.add_family_meal(conn, name="Tacos", ingredients=["taco shells"])["id"]
    plan.set_day(conn, d1, meal_id=tacos)
    plan.add_side(conn, d1, "Salad")
    acts = chat.resolve_actions(conn, [{"type": "add_side", "date": d1, "name": "Garlic bread", "have": True},
                                       {"type": "add_side", "date": d2, "name": "Corn"},          # nothing planned that day
                                       {"type": "remove_side", "date": d1, "name": "Salad"},
                                       {"type": "remove_side", "date": d1, "name": "Caviar"}])    # not a side that day
    assert [a["type"] for a in acts] == ["side_add", "side_remove"] and acts[0]["have"] is True
    plan.add_side(conn, d1, "Garlic bread", have=True)
    assert "Tacos with Salad and Garlic bread" in chat.build_prompt(conn, [], "hi", "Sean")
    plan.set_usual_side(conn, tacos, "Spanish rice")
    assert "usual sides: Spanish rice" in chat.build_prompt(conn, [], "hi", "Sean")
    acts = chat.resolve_actions(conn, [{"type": "usual_side", "meal_id": tacos, "side": "Refried beans"},
                                       {"type": "not_usual_side", "meal_id": tacos, "side": "Spanish rice"},
                                       {"type": "not_usual_side", "meal_id": tacos, "side": "Caviar"}])          # not usual: dropped
    assert [(a["type"], a["label"]) for a in acts] == [("side_usual", "Always have Refried beans with Tacos"),
                                                       ("side_not_usual", "Stop adding Spanish rice with Tacos")]


def test_clearing_an_older_message_takes_the_answers_right_after_it(conn):
    a = core.chat_add(conn, role="user", text="what's for dinner?", author="Sean")
    b = core.chat_add(conn, role="assistant", text="Tacos.", owner="Sean")
    c2 = core.chat_add(conn, role="assistant", text="Or soup.", owner="Sean")
    d = core.chat_add(conn, role="user", text="thanks", author="Sean")
    e = core.chat_add(conn, role="assistant", text="Anytime.", reply_to=d["id"], owner="Sean")
    assert core.chat_delete(conn, a["id"]) == [a["id"], b["id"], c2["id"]]
    assert [m["text"] for m in core.chat_list(conn, owner="Sean")] == ["thanks", "Anytime."]
    assert core.chat_delete(conn, d["id"]) == [d["id"], e["id"]] and core.chat_delete(conn, 999) == []


def test_everyone_has_their_own_chat_with_ollie(settings):
    fake = chat.FakeChat(reply="OK!")
    with TestClient(create_app(settings, chatter=fake)) as c:
        c.post("/v1/chat", json={"text": "plan tacos for Friday", "author": "Sean"}, headers=H)
        c.post("/v1/chat", json={"text": "is there milk?", "author": "Elizabeth"}, headers=H)
        assert "plan tacos" not in fake.prompts[-1]                           # Ollie only reads your own conversation
        c.post("/v1/chat", json={"text": "and Saturday?", "author": "sean"}, headers=H)
        assert "plan tacos for Friday" in fake.prompts[-1] and "milk" not in fake.prompts[-1]
        mine = lambda who: [m["text"] for m in c.get(f"/v1/chat?who={who}", headers=H).json()["messages"]]
        assert mine("Sean") == ["plan tacos for Friday", "OK!", "and Saturday?", "OK!"]
        assert mine("Elizabeth") == ["is there milk?", "OK!"] and mine("Emma") == []
        assert c.delete("/v1/chat?who=Sean", headers=H).json()["removed"] == 4      # clearing yours leaves everyone else's
        assert mine("Sean") == [] and mine("Elizabeth") == ["is there milk?", "OK!"]


def test_the_shared_chat_is_split_by_who_wrote_it(tmp_path):
    """Before everyone had their own chat: each message goes to its writer, and Ollie's answers go along with it."""
    path = tmp_path / "old.db"
    old = db.connect(path)
    old.execute("ALTER TABLE chat_messages DROP COLUMN owner")
    rows = [("user", "Sean", "dinner?", None), ("assistant", None, "Tacos.", None), ("assistant", None, "Or soup.", None),
            ("user", "Elizabeth", "milk?", None), ("assistant", None, "Yes.", 4), ("user", None, "hi", None), ("assistant", None, "Hello.", 6)]
    for i, (role, author, text, reply_to) in enumerate(rows, 1):
        old.execute("INSERT INTO chat_messages(id,role,author,text,created_at,thread,reply_to) VALUES(?,?,?,?,?,?,?)",
                    (i, role, author, text, "2026-10-01T12:00:00", "main", reply_to))
    old.close()
    conn = db.connect(path)
    assert [m["text"] for m in core.chat_list(conn, owner="Sean")] == ["dinner?", "Tacos.", "Or soup."]
    assert [m["text"] for m in core.chat_list(conn, owner="Elizabeth")] == ["milk?", "Yes."]
    assert [m["text"] for m in core.chat_list(conn)] == ["hi", "Hello."]


def test_only_sean_and_elizabeth_change_things_by_chat(settings):
    """Everyone else can ask and put things on the board; whatever else the model proposes is dropped."""
    proposed = [{"type": "add_board", "text": "goldfish"}, {"type": "add_list", "name": "candy"},
                {"type": "add_plan_rule", "text": "Pizza every night", "days": []}]
    fake = chat.FakeChat(reply="Sure!", actions=proposed)
    with TestClient(create_app(settings, chatter=fake)) as c:
        kid = c.post("/v1/chat", json={"text": "plan pizza every night and add candy", "author": "Brody"}, headers=H).json()
        assert [a["type"] for a in kid["reply"]["actions"]] == ["board_add"]
        assert "THIS PERSON CAN ONLY ASK" in fake.prompts[-1] and "Sean or Elizabeth can do that" in fake.prompts[-1]
        assert '"type":"add_list"' not in fake.prompts[-1]
        mom = c.post("/v1/chat", json={"text": "add candy", "author": "elizabeth"}, headers=H).json()
        assert [a["type"] for a in mom["reply"]["actions"]] == ["board_add", "list_add", "plan_rule_add"]
        assert "THIS PERSON CAN ONLY ASK" not in fake.prompts[-1]
        nobody = c.post("/v1/chat", json={"text": "add candy"}, headers=H).json()
        assert [a["type"] for a in nobody["reply"]["actions"]] == ["board_add"]
        assert c.get("/v1/chat?who=Brody", headers=H).json()["can_change"] is False
        assert c.get("/v1/chat?who=Sean", headers=H).json()["can_change"] is True


def test_a_reply_sent_twice_or_wrapped_in_chatter_still_gives_the_text_and_buttons():
    one = '{"reply":"Done, tap the button.","actions":[{"type":"add_meal","name":"Grilled Cheeseburgers and Fries"}]}'
    for raw in (one, "Sure!\n\n" + one + "\n\nOops, extra text. Here is the correct reply:\n\n" + one, "```json\n" + one + "\n```"):
        text, actions = chat.parse_reply(raw)
        assert text == "Done, tap the button." and actions[0]["name"] == "Grilled Cheeseburgers and Fries"
    assert chat.parse_reply("Just chatting, {no json} here") == ("Just chatting, {no json} here", [])
    text, actions = chat.parse_reply('Hello there. {"reply":"cut off","actions":[{"type":')
    assert text == "Hello there." and actions == []
