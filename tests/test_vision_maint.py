import os
import time
from types import SimpleNamespace

from app import core, db, maintenance, vision
from app.config import Settings


def test_fake_vision_is_repeatable():
    f = vision.FakeVision()
    a = f.identify([b"x"], location="fridge", kind="shelf")
    b = f.identify([b"x"], location="fridge", kind="shelf")
    assert a.items == b.items and 3 <= len(a.items) <= 6


def test_anthropic_vision_builds_request_and_reads_tool_result():
    seen = {}

    class Messages:
        def create(self, **kw):
            seen.update(kw)
            block = SimpleNamespace(type="tool_use", name="report_items",
                                    input={"items": [{"name": "milk", "qty_num": 1}, "junk"]})
            return SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=1500, output_tokens=120))

    client = SimpleNamespace(messages=Messages())
    s = Settings(vision_model="claude-sonnet-5-5")
    res = vision.AnthropicVision(s, client=client).identify([b"\xff\xd8abc"], location="pantry", kind="shelf")
    assert res.items == [{"name": "milk", "qty_num": 1}]
    assert (res.usage.model, res.usage.input_tokens, res.usage.output_tokens) == ("claude-sonnet-5-5", 1500, 120)
    assert seen["model"] == "claude-sonnet-5-5"
    assert seen["tool_choice"] == {"type": "tool", "name": "report_items"}
    content = seen["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    assert "pantry" in content[-1]["text"]


def test_receipt_prompt_differs():
    assert "receipt" in vision.prompt_for("receipt", "pantry")
    assert "fridge" in vision.prompt_for("shelf", "fridge")


def test_prune_and_backup(tmp_path):
    s = Settings(data_dir=tmp_path, photo_keep_days=14)
    conn = db.connect(s.db_path)
    b = core.create_batch(conn, location="fridge")
    old, new = tmp_path / "photos" / "20260101" / "old.jpg", tmp_path / "photos" / "20261022" / "new.jpg"
    for p in (old, new):
        p.parent.mkdir(parents=True)
        p.write_bytes(b"x")
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    core.add_photo(conn, b["id"], sha256="1" * 64, path=str(old), size=1)
    core.add_photo(conn, b["id"], sha256="2" * 64, path=str(new), size=1)
    assert maintenance.prune_photos(s) == 1
    assert not old.exists() and new.exists()
    assert core.photo_paths(conn, b["id"]) == [str(new)]
    core.add_item(conn, name="jam", location="pantry")
    out = maintenance.backup(s, tmp_path / "bk" / "copy.sqlite")
    assert db.connect(out).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


# ---- headless Claude Code backend
import json as _json
import subprocess as _sp
from pathlib import Path as _P

import pytest


def _proc(stdout="", returncode=0, stderr=""):
    return _sp.CompletedProcess(["claude"], returncode, stdout, stderr)


def _cc(tmp_path, runner):
    s = Settings(data_dir=tmp_path, vision_model="claude-sonnet-5-5")
    return vision.ClaudeCodeVision(s, runner=runner, environ={"CLAUDE_CODE_OAUTH_TOKEN": "sekret-token"})


def test_claude_code_backend_command_env_and_parse(tmp_path):
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        files = sorted(_P(kw["cwd"]).glob("photo*.jpg"))     # photos exist while Claude runs
        seen["files"] = [f.name for f in files]
        reply = 'Here you go:\n```json\n{"items":[{"name":"milk","qty_num":1},{"nope":1},"x"]}\n```'
        return _proc(_json.dumps({"is_error": False, "result": reply,
                                  "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}}))

    res = _cc(tmp_path, runner).identify([b"a", b"b"], location="fridge", kind="shelf")
    assert res.items == [{"name": "milk", "qty_num": 1}]
    assert (res.usage.input_tokens, res.usage.output_tokens) == (1000, 50)
    cmd, kw = seen["cmd"], seen["kw"]
    assert cmd[:2] == ["/opt/claude/claude", "-p"] and cmd[cmd.index("--allowedTools") + 1] == "Read"
    assert cmd[cmd.index("--tools") + 1] == "Read"                  # nothing but the Read tool exists for it
    assert "--no-session-persistence" in cmd
    assert seen["files"] == ["photo1.jpg", "photo2.jpg"]
    assert "sekret-token" not in " ".join(cmd)                      # token only in the environment, never on the command line
    assert kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "sekret-token"
    assert kw["env"]["HOME"] == str(tmp_path / "claude-home")       # does not touch anyone's ~/.claude
    assert not _P(kw["cwd"]).exists()                                # temp photos are cleaned up


@pytest.mark.parametrize("proc,expect", [
    (_proc("", 1, "boom"), "exited with an error"),
    (_proc(_json.dumps({"is_error": True, "result": "Not logged in"}), 1), "Not logged in"),
    (_proc("not json"), "not readable"),
    (_proc(_json.dumps({"is_error": True, "result": "login expired"})), "login expired"),
    (_proc(_json.dumps({"is_error": False, "result": "I could not see anything"})), "item list"),
])
def test_claude_code_backend_errors(tmp_path, proc, expect):
    with pytest.raises(RuntimeError, match=expect):
        _cc(tmp_path, lambda cmd, **kw: proc).identify([b"a"], location="fridge", kind="shelf")


def test_claude_code_timeout(tmp_path):
    def runner(cmd, **kw):
        raise _sp.TimeoutExpired(cmd, 1)
    with pytest.raises(RuntimeError, match="longer than"):
        _cc(tmp_path, runner).identify([b"a"], location="fridge", kind="shelf")


def test_make_backend_needs_token_and_binary(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path, vision_backend="claude-code", claude_bin=str(tmp_path / "claude"))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="no Claude token"):
        vision.make_backend(s)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "t")
    with pytest.raises(RuntimeError, match="not installed"):
        vision.make_backend(s)
    (tmp_path / "claude").write_text("x")
    assert isinstance(vision.make_backend(s), vision.ClaudeCodeVision)
