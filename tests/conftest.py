import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import plan, vision
from app.api import create_app
from app.config import Settings

TOKEN = "test-token"
H = {"Authorization": f"Bearer {TOKEN}"}


class ScriptedVision:
    """Returns whatever the test sets; records what it was asked."""
    def __init__(self):
        self.items = []
        self.calls = []
        self.fail = None

    def identify(self, images, *, location, kind):
        self.calls.append({"n": len(images), "location": location, "kind": kind})
        if self.fail:
            raise RuntimeError(self.fail)
        return vision.VisionResult(list(self.items), vision.Usage("scripted", 1000, 200))

    def read_recipe(self, images):
        self.calls.append({"n": len(images), "kind": "recipe"})
        if self.fail:
            raise RuntimeError(self.fail)
        return vision.FakeVision().read_recipe(images)


def jpeg(color=(200, 30, 30), size=(3000, 2000)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def pantry_tracked(monkeypatch):
    """Most tests are about the pantry: keep tracking on unless a test turns it off (test_no_pantry.py)."""
    monkeypatch.setattr(plan, "PANTRY_DEFAULT", True)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_token=TOKEN, vision_backend="fake", web_dir=tmp_path / "noweb",
                    price_in_per_mtok=3.0, price_out_per_mtok=15.0)


@pytest.fixture
def scripted():
    return ScriptedVision()


@pytest.fixture
def client(settings, scripted):
    with TestClient(create_app(settings, backend=scripted)) as c:
        yield c
