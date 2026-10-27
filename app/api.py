"""HTTP API and the static web app. Bearer-token protected; the static files themselves hold no data."""
from __future__ import annotations

import functools
import hashlib
import io
import ipaddress
import logging
import secrets
import threading
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from PIL import Image, ImageOps, UnidentifiedImageError

from . import chat as chatmod, core, db, deals, needs as needsmod, plan, push, sections, suggest, vision
from .config import LOCATIONS, Settings

log = logging.getLogger("meals.api")


class NewBatch(BaseModel):
    location: str
    kind: str = "shelf"


class NewItem(BaseModel):
    name: str
    location: str
    qty_num: float | None = None
    qty_unit: str | None = None
    qty_note: str | None = None
    use_by: str | None = None
    pkg_size: float | None = None
    pkg_unit: str | None = None


class ItemPatch(BaseModel):
    name: str | None = None
    location: str | None = None
    qty_num: float | None = None
    qty_unit: str | None = None
    qty_note: str | None = None
    use_by: str | None = None
    category: str | None = None
    pkg_size: float | None = None
    pkg_unit: str | None = None
    confidence: float | None = None              # 1 = "looks right" (clears the unsure question)


class Made(BaseModel):
    by: str | None = None


class MadeOther(BaseModel):
    meal_id: int | None = None
    name: str | None = None
    by: str | None = None


class RanOut(BaseModel):
    ids: list[int]


class LineAmount(BaseModel):
    line: str
    amount: str


class SkipNeed(BaseModel):
    key: str


class PushSub(BaseModel):
    subscription: dict
    who: str | None = None


class PushEndpoint(BaseModel):
    endpoint: str


class BulkItems(BaseModel):
    ids: list[int]
    action: str = "move"
    location: str | None = None


class NewMeal(BaseModel):
    name: str
    kind: str = "home"
    notes: str | None = None
    ingredients: list[str] | None = None


class MealPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    ingredients: list[str] | None = None
    effort: str | None = None                    # easy, medium, hard ("" clears it)
    likes: int | None = None                     # a 1-5 rating typed into the edit sheet (0 clears it)


class Rating(BaseModel):
    day: str
    rating: int


class NewPerson(BaseModel):
    name: str


class NewRule(BaseModel):
    person: str
    keyword: str
    swap_text: str | None = None
    swap_items: list[str] = []
    home_only: bool = False


class NewPlanRule(BaseModel):
    text: str
    days: list[int] = []
    min_stars: int | None = None
    effort: list[str] = []
    kinds: list[str] = []
    not_kinds: list[str] = []
    words: list[str] = []
    not_words: list[str] = []
    months: list[int] = []


class NewRequest(BaseModel):
    text: str
    author: str | None = None


class FixedNight(BaseModel):
    title: str
    options: list[str] = []
    kind: str = "takeout"


class DaySwap(BaseModel):
    person: str
    instead: str


class SwapKey(BaseModel):
    key: str


class NewSide(BaseModel):
    name: str
    have: bool = False
    save: bool = False


class Named(BaseModel):
    name: str


class NeedsAdd(BaseModel):
    days: list[str]
    names: list[str]


class PlanAsk(BaseModel):
    days: list[str]                 # the week being shown (the family's local dates)
    todo: list[str] | None = None   # which of them to (re)plan; default all
    avoid: list[str] = []           # meals already turned down for these nights ("Let Ollie pick" again)


class PlanDay(BaseModel):
    meal_id: int | None = None
    title: str | None = None
    kind: str | None = None
    note: str | None = None
    why: str | None = None          # Ollie's reason, when an idea from "Let Ollie pick" is used


class DayNote(BaseModel):
    note: str | None = None


class NewPref(BaseModel):
    kind: str
    text: str


class DinnerAsk(BaseModel):
    mood: str = "normal"
    exclude: list[str] = []


class Cooked(BaseModel):
    name: str
    rating: int | None = None
    have: list[str] = []


class NewNeed(BaseModel):
    text: str
    author: str | None = None


class NeedPatch(BaseModel):
    text: str | None = None
    done: bool | None = None


class NewShop(BaseModel):
    name: str
    store: str | None = None
    qty_text: str | None = None
    source: str = "manual"


class NewStaple(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    qty_text: str | None = Field(default=None, max_length=60)


class StaplesDay(BaseModel):
    day: int


class ShopMany(BaseModel):
    names: list[str]
    source: str = "dinner"


class ShopPatch(BaseModel):
    name: str | None = None
    store: str | None = None
    qty_text: str | None = None
    section: str | None = None
    got: bool | None = None


class ShopFinish(BaseModel):
    pantry: list[dict] = []


class ChatSay(BaseModel):
    text: str
    author: str | None = None
    context: str | None = None                   # "add": asked from the Add screens (Ollie sees the photos being checked)


class PendingPatch(BaseModel):
    name: str | None = None
    location: str | None = None
    qty_num: float | None = None
    qty_unit: str | None = None
    qty_note: str | None = None
    decision: str | None = None
    pkg_size: float | None = None
    pkg_unit: str | None = None


class NewPending(BaseModel):
    name: str
    qty_num: float | None = None
    qty_unit: str | None = None
    qty_note: str | None = None
    location: str | None = None
    pkg_size: float | None = None
    pkg_unit: str | None = None


def resize_jpeg(data: bytes, max_edge: int) -> bytes:
    """Fix rotation, shrink to max_edge on the long side, re-encode as JPEG. Raises ValueError for non-images."""
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("not a usable image") from exc
    img = img.convert("RGB")
    img.thumbnail((max_edge, max_edge))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


_AUTO = object()


def create_app(settings: Settings | None = None, backend: vision.VisionBackend | None = None, suggester=None,
               chatter=None, planner=_AUTO) -> FastAPI:
    settings = settings or Settings()
    conn = db.connect(settings.db_path)
    lock = threading.RLock()
    state = {"backend": backend, "suggester": suggester, "chatter": chatter}

    def get_backend() -> vision.VisionBackend:
        if state["backend"] is None:
            state["backend"] = vision.make_backend(settings)
        return state["backend"]

    def get_suggester():
        if state["suggester"] is None:
            state["suggester"] = suggest.make_suggester(settings)
        return state["suggester"]

    def get_planner():
        if planner is not _AUTO:
            return planner
        if "planner" not in state:
            state["planner"] = plan.make_planner(settings)
        return state["planner"]

    class Unlocked:
        """Wraps the planner so the slow AI call lets other requests in (generate runs under the lock otherwise)."""
        def __init__(self, inner):
            self.inner = inner

        def ask(self, prompt):
            lock.release()
            try:
                return self.inner.ask(prompt)
            finally:
                lock.acquire()

    def get_chatter():
        if state["chatter"] is None:
            state["chatter"] = chatmod.make_chat(settings)
        return state["chatter"]

    app = FastAPI(title="Family Meal Helper", docs_url=None, redoc_url=None, openapi_url=None)

    def given_token(authorization: str) -> str:
        if not settings.api_token:
            raise HTTPException(503, "server has no token configured")
        scheme, _, given = authorization.partition(" ")
        return given.strip() if scheme.lower() == "bearer" else ""

    nets = [ipaddress.ip_network(n.strip()) for n in settings.trusted_nets.split(",") if n.strip()]
    never = {ipaddress.ip_address(h.strip()) for h in settings.untrusted_hosts.split(",") if h.strip()}

    def on_home_network(request: Request) -> bool:
        """True for a device on the home network. Behind Caddy the app only sees 127.0.0.1, so it reads the
        X-Real-IP that Caddy sets (Caddy overwrites whatever the client sent); a direct connection uses its own address."""
        peer = request.client.host if request.client else ""
        try:
            ip = ipaddress.ip_address(peer)
            if ip.is_loopback:
                real = request.headers.get("x-real-ip")
                if not real:
                    return False                      # unknown sender: if Caddy ever forgot the header, ask for the code
                ip = ipaddress.ip_address(real.strip())
        except ValueError:
            return False
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        return ip not in never and any(ip in n for n in nets)

    def deny(request: Request) -> None:
        peer = request.client.host if request.client else "?"
        log.warning("refused %s %s from %s (X-Real-IP %s): not on the home network and no valid code",
                    request.method, request.url.path, peer, request.headers.get("x-real-ip", "-"))
        raise HTTPException(401, "bad or missing token")

    def auth(request: Request, authorization: str = Header(default="")) -> None:
        if on_home_network(request):
            return
        if not secrets.compare_digest(given_token(authorization), settings.api_token):
            deny(request)

    def board_auth(request: Request, authorization: str = Header(default="")) -> str:
        """The full code, or the board-only code (shared tablet). Returns which one."""
        if on_home_network(request):
            return "full"
        given = given_token(authorization)
        if secrets.compare_digest(given, settings.api_token):
            return "full"
        if settings.board_token and secrets.compare_digest(given, settings.board_token):
            return "board"
        raise HTTPException(401, "bad or missing token")

    def synced(fn):
        """Run a sync handler under the database lock. The lock is taken and released in the same worker thread
        (a generator dependency would acquire in one thread and release in another, which wedges the lock)."""
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            with lock:
                return fn(*a, **kw)
        return wrapper

    def conn_dep():
        return conn

    api = [Depends(auth)]

    @app.exception_handler(core.PantryError)
    async def _pantry_error(_, exc: core.PantryError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    # ------------------------------------------------------------ misc
    @app.get("/v1/health")
    def health():
        return {"ok": True}

    @app.get("/v1/config", dependencies=api)
    @synced
    def config(c=Depends(conn_dep)):
        pantry = plan.tracking(c)
        return {"locations": list(LOCATIONS), "vision": settings.vision_backend, "max_photos_per_batch": settings.max_photos_per_batch,
                "assistant": settings.assistant_name, "pantry": pantry, "remind_at": settings.remind_at if pantry else settings.heads_up_at}

    @app.get("/v1/usage", dependencies=api)
    @synced
    def usage(c=Depends(conn_dep)):
        return {"spend_today": round(core.spend_today(c), 4), "daily_cap": settings.daily_cost_cap,
                "reads_today": core.calls_today(c), "daily_read_cap": settings.daily_call_cap,
                "last_30_days": core.usage_summary(c)}

    # ----------------------------------------------------------- items
    @app.get("/v1/items", dependencies=api)
    @synced
    def items(location: str | None = None, q: str | None = None, limit: int = 500, c=Depends(conn_dep)):
        plan.apply_due(c)                        # last night's dinner comes out of the pantry
        return {"items": core.list_items(c, location=location, q=q, limit=limit)}

    @app.post("/v1/items", dependencies=api, status_code=201)
    @synced
    def new_item(body: NewItem, c=Depends(conn_dep)):
        """Typed in by hand. The same food already in that spot gets the new amount added instead of a second row."""
        item, merged = core.add_or_merge(c, **body.model_dump(), mode="add", source="manual")
        return {**item, "merged": merged}

    @app.get("/v1/items/trash", dependencies=api)
    @synced
    def items_trash(c=Depends(conn_dep)):
        return plan.trash(c)

    @app.post("/v1/uses/{use_id}/undo", dependencies=api)
    @synced
    def undo_use(use_id: int, c=Depends(conn_dep)):
        item = plan.restore_use(c, use_id)
        if item is None:
            raise HTTPException(404, "already put back")
        return item

    @app.get("/v1/needs", dependencies=api)
    @synced
    def needs_list(c=Depends(conn_dep)):
        groups = needsmod.questions(c)
        return {"groups": groups, "count": sum(len(g["questions"]) for g in groups)}

    @app.post("/v1/needs/skip", dependencies=api)
    @synced
    def needs_skip(body: SkipNeed, c=Depends(conn_dep)):
        needsmod.skip(c, body.key)
        return {"ok": True}

    @app.post("/v1/items/{item_id}/restore", dependencies=api)
    @synced
    def restore_item(item_id: int, c=Depends(conn_dep)):
        item = core.restore_item(c, item_id)
        if item is None:
            raise HTTPException(404, "that item isn't in the trash")
        return item

    @app.post("/v1/items/bulk", dependencies=api)
    @synced
    def bulk_items(body: BulkItems, c=Depends(conn_dep)):
        return {"changed": core.bulk_update(c, body.ids, location=body.location, action=body.action)}

    @app.patch("/v1/items/{item_id}", dependencies=api)
    @synced
    def patch_item(item_id: int, body: ItemPatch, c=Depends(conn_dep)):
        item = core.update_item(c, item_id, **body.model_dump(exclude_unset=True))
        if item is None:
            raise HTTPException(404, "no such item")
        return item

    @app.delete("/v1/items/{item_id}", dependencies=api)
    @synced
    def delete_item(item_id: int, used: bool = False, c=Depends(conn_dep)):
        if not core.remove_item(c, item_id, used=used):
            raise HTTPException(404, "no such item")
        return {"ok": True}

    # ----------------------------------------------- meals and dinner
    @app.get("/v1/meals", dependencies=api)
    @synced
    def meals(c=Depends(conn_dep)):
        usual = plan.usual_sides_all(c)
        passed = plan.passed_counts(c)
        return {"meals": [{**m, "usual_sides": usual.get(m["id"], []), "passed": passed.get(m["id"], 0)} for m in core.list_family_meals(c)]}

    @app.post("/v1/meals/{meal_id}/pass", dependencies=api)
    @synced
    def pass_on_meal(meal_id: int, c=Depends(conn_dep)):
        """Someone turned down this idea ("Pick another"): it comes up less for a month."""
        try:
            return {"passed": plan.pass_on(c, meal_id)}
        except core.PantryError as e:
            raise HTTPException(404, str(e))

    @app.delete("/v1/meals/{meal_id}/pass", dependencies=api)
    @synced
    def forget_meal_passes(meal_id: int, c=Depends(conn_dep)):
        plan.forget_passes(c, meal_id)
        return {"passed": 0}

    @app.post("/v1/meals/{meal_id}/usual-sides", dependencies=api)
    @synced
    def add_usual_side(meal_id: int, body: Named, c=Depends(conn_dep)):
        return {"usual_sides": plan.set_usual_side(c, meal_id, body.name, True)}

    @app.delete("/v1/meals/{meal_id}/usual-sides", dependencies=api)
    @synced
    def drop_usual_side(meal_id: int, name: str, c=Depends(conn_dep)):
        return {"usual_sides": plan.set_usual_side(c, meal_id, name, False)}

    @app.post("/v1/meals", dependencies=api, status_code=201)
    @synced
    def new_meal(body: NewMeal, c=Depends(conn_dep)):
        return core.add_family_meal(c, **body.model_dump())

    @app.patch("/v1/meals/{meal_id}", dependencies=api)
    @synced
    def patch_meal(meal_id: int, body: MealPatch, c=Depends(conn_dep)):
        fields = body.model_dump(exclude_unset=True)
        effort, likes = fields.pop("effort", core.EFFORTS), fields.pop("likes", -1)
        m = core.update_family_meal(c, meal_id, **fields)
        if m is None:
            raise HTTPException(404, "no such meal")
        if effort != core.EFFORTS:
            core.set_effort(c, meal_id, effort)
        if likes != -1:
            core.rate_meal(c, meal_id, "manual", likes)
        m = core.get_family_meal(c, meal_id)
        plan._resync_all(c)                       # the plan's shopping lines follow the new ingredients
        return m

    @app.post("/v1/meals/{meal_id}/rate", dependencies=api)
    @synced
    def rate_meal(meal_id: int, body: Rating, c=Depends(conn_dep)):
        core.rate_meal(c, meal_id, body.day, body.rating)
        return {"ok": True, "meal": core.get_family_meal(c, meal_id)}

    @app.post("/v1/meals/{meal_id}/amount", dependencies=api)
    @synced
    def meal_line_amount(meal_id: int, body: LineAmount, c=Depends(conn_dep)):
        m = core.set_ingredient_amount(c, meal_id, body.line, body.amount)
        plan._resync_all(c)
        return m

    def read_photos(photos: list[UploadFile]) -> list[bytes]:
        if not photos or len(photos) > 6:
            raise HTTPException(400, "send 1 to 6 photos")
        images = []
        for ph in photos:
            data = ph.file.read(settings.max_upload_bytes + 1)
            if len(data) > settings.max_upload_bytes:
                raise HTTPException(413, "photo too large")
            try:
                images.append(resize_jpeg(data, settings.max_image_edge))
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        with lock:
            if settings.daily_cost_cap > 0 and core.spend_today(conn) >= settings.daily_cost_cap:
                raise HTTPException(429, "daily cost cap reached; try again tomorrow")
            if settings.daily_call_cap > 0 and core.calls_today(conn) >= settings.daily_call_cap:
                raise HTTPException(429, "daily read limit reached; try again tomorrow")
        return images

    @app.post("/v1/meals/from-photo", dependencies=api)
    def meal_from_photo(photos: list[UploadFile] = File(...)):
        """Reads a recipe card into a meal draft. Nothing is saved here: the app shows it to fix first."""
        images = read_photos(photos)
        try:
            draft, usage = get_backend().read_recipe(images)
        except Exception as exc:
            log.exception("recipe photo failed")
            raise HTTPException(502, f"couldn't read the recipe: {str(exc)[:150]}")
        with lock:
            core.log_usage(conn, feature="vision_recipe", model=usage.model, input_tokens=usage.input_tokens,
                           output_tokens=usage.output_tokens, est_cost=vision.estimate_cost(settings, usage))
        return draft

    @app.post("/v1/meals/draft-effort", dependencies=api, status_code=202)
    def draft_effort(tasks: BackgroundTasks):
        if state.get("drafting"):
            return {"started": False}
        def job():
            state["drafting"] = True
            own = db.connect(settings.db_path)
            try:
                log.info("guessed effort for %s meals", plan.draft_effort(own, settings))
            except Exception as exc:
                log.warning("effort guess failed: %s", exc)
            finally:
                own.close(); state["drafting"] = False
        tasks.add_task(job)
        return {"started": True}

    @app.post("/v1/meals/draft-ingredients", dependencies=api, status_code=202)
    def draft_ingredients(tasks: BackgroundTasks):
        if state.get("drafting"):
            return {"started": False}
        def job():
            state["drafting"] = True
            own = db.connect(settings.db_path)
            try:
                log.info("drafted ingredients for %s meals", plan.draft_ingredients(own, settings))
            except Exception as exc:
                log.warning("ingredient draft failed: %s", exc)
            finally:
                own.close(); state["drafting"] = False
        tasks.add_task(job)
        return {"started": True}

    # ------------------------------------------------- family and rules
    @app.get("/v1/family", dependencies=api)
    @synced
    def family(c=Depends(conn_dep)):
        return {"people": plan.list_people(c), "rules": plan.list_rules(c), "plan_rules": plan.list_plan_rules(c)}

    @app.post("/v1/people", dependencies=api, status_code=201)
    @synced
    def new_person(body: NewPerson, c=Depends(conn_dep)):
        return plan.add_person(c, body.name)

    @app.delete("/v1/people/{person_id}", dependencies=api)
    @synced
    def delete_person(person_id: int, c=Depends(conn_dep)):
        if not plan.remove_person(c, person_id):
            raise HTTPException(404, "no such person")
        plan._resync_all(c)
        return {"ok": True}

    @app.post("/v1/rules", dependencies=api, status_code=201)
    @synced
    def new_rule(body: NewRule, c=Depends(conn_dep)):
        return plan.add_rule(c, **body.model_dump())

    @app.delete("/v1/rules/{rule_id}", dependencies=api)
    @synced
    def delete_rule(rule_id: int, c=Depends(conn_dep)):
        if not plan.remove_rule(c, rule_id):
            raise HTTPException(404, "no such rule")
        return {"ok": True}

    @app.post("/v1/plan-rules", dependencies=api, status_code=201)
    @synced
    def new_plan_rule(body: NewPlanRule, c=Depends(conn_dep)):
        return plan.add_plan_rule(c, **body.model_dump())

    @app.post("/v1/requests", dependencies=api, status_code=201)
    @synced
    def new_request(body: NewRequest, c=Depends(conn_dep)):
        return plan.add_request(c, body.text, body.author)

    @app.get("/v1/requests", dependencies=api)
    @synced
    def list_requests(c=Depends(conn_dep)):
        return {"requests": plan.list_requests(c)}

    @app.put("/v1/plan-fixed/{weekday}", dependencies=api)
    @synced
    def set_fixed_night(weekday: int, body: FixedNight, c=Depends(conn_dep)):
        return plan.set_fixed_day(c, weekday, body.title, body.options, body.kind)

    @app.delete("/v1/plan-fixed/{weekday}", dependencies=api)
    @synced
    def clear_fixed_night(weekday: int, c=Depends(conn_dep)):
        if not plan.clear_fixed_day(c, weekday):
            raise HTTPException(404, "that night isn't fixed")
        return {"ok": True}

    @app.delete("/v1/plan-rules/{rule_id}", dependencies=api)
    @synced
    def delete_plan_rule(rule_id: int, c=Depends(conn_dep)):
        if not plan.remove_plan_rule(c, rule_id):
            raise HTTPException(404, "no such rule")
        return {"ok": True}

    # -------------------------------------------------------- meal plan
    @app.get("/v1/plan", dependencies=api)
    @synced
    def get_plan(days: str, c=Depends(conn_dep)):
        plan.apply_due(c)
        ds = [d for d in days.split(",") if d][:14]
        plan.fill_sides(c, ds)                    # dinners planned before sides existed get a suggested one
        return plan.week(c, ds)

    @app.get("/v1/plan/side-options", dependencies=api)
    @synced
    def side_options(c=Depends(conn_dep)):
        return plan.side_options(c)

    # What we probably have, with pantry tracking off: things always on hand, and extras to use up this week.
    def kitchen(c):
        return {"on_hand": plan.on_hand(c), "use_up": plan.use_up(c), "bought": plan.bought_lately(c)}

    @app.get("/v1/kitchen", dependencies=api)
    @synced
    def get_kitchen(c=Depends(conn_dep)):
        return kitchen(c)

    @app.post("/v1/kitchen/on-hand", dependencies=api)
    @synced
    def add_on_hand(body: Named, c=Depends(conn_dep)):
        plan.add_on_hand(c, body.name)
        return kitchen(c)

    @app.delete("/v1/kitchen/on-hand", dependencies=api)
    @synced
    def remove_on_hand(name: str, c=Depends(conn_dep)):
        plan.remove_on_hand(c, name)
        return kitchen(c)

    @app.post("/v1/kitchen/use-up", dependencies=api)
    @synced
    def add_use_up(body: Named, c=Depends(conn_dep)):
        plan.add_use_up(c, body.name)
        return kitchen(c)

    @app.delete("/v1/kitchen/use-up", dependencies=api)
    @synced
    def remove_use_up(name: str, c=Depends(conn_dep)):
        plan.remove_use_up(c, name)
        return kitchen(c)

    @app.post("/v1/plan/{day}/sides", dependencies=api)
    @synced
    def add_side(day: str, body: NewSide, c=Depends(conn_dep)):
        return plan.add_side(c, day, body.name, body.have, body.save)

    @app.delete("/v1/plan/{day}/sides", dependencies=api)
    @synced
    def remove_side(day: str, name: str, c=Depends(conn_dep)):
        return plan.remove_side(c, day, name)

    @app.post("/v1/plan/{day}/sides/another", dependencies=api)
    @synced
    def another_side(day: str, c=Depends(conn_dep)):
        return plan.another_side(c, day)

    @app.get("/v1/plan/needs", dependencies=api)
    @synced
    def plan_needs(days: str, c=Depends(conn_dep)):
        return {"items": plan.what_we_need(c, [d for d in days.split(",") if d][:14])}

    @app.post("/v1/plan/needs/add", dependencies=api)
    @synced
    def plan_needs_add(body: NeedsAdd, c=Depends(conn_dep)):
        return {"added": plan.add_needed(c, body.days[:14], body.names[:60])}

    @app.post("/v1/plan/generate", dependencies=api)
    @synced
    def generate_plan(body: PlanAsk, c=Depends(conn_dep)):
        p = get_planner()
        return plan.generate(c, body.days[:14], (body.todo or body.days)[:14], planner=Unlocked(p) if p else None, avoid=body.avoid[:30])

    @app.post("/v1/plan/clear", dependencies=api)
    @synced
    def clear_plan_days(body: PlanAsk, c=Depends(conn_dep)):
        return {"cleared": plan.clear_days(c, body.days[:14])}

    @app.post("/v1/plan/{day}/suggest", dependencies=api)
    @synced
    def suggest_day(day: str, body: PlanAsk, c=Depends(conn_dep)):
        p = get_planner()
        return plan.suggest(c, body.days[:14], day, planner=Unlocked(p) if p else None, avoid=body.avoid[:30])

    @app.post("/v1/plan/{day}/swaps", dependencies=api)
    @synced
    def add_day_swap(day: str, body: DaySwap, c=Depends(conn_dep)):
        try:
            return plan.add_day_swap(c, day, body.person, body.instead)
        except core.PantryError as e:
            raise HTTPException(400, str(e))

    @app.delete("/v1/plan/{day}/swaps", dependencies=api)
    @synced
    def remove_day_swap(day: str, person: str, c=Depends(conn_dep)):
        return plan.remove_day_swap(c, day, person)

    @app.post("/v1/swap-suggestions/dismiss", dependencies=api)
    @synced
    def dismiss_swap(body: SwapKey, c=Depends(conn_dep)):
        plan.dismiss_swap_suggestion(c, body.key)
        return {"ok": True}

    @app.put("/v1/plan/{day}", dependencies=api)
    @synced
    def put_plan_day(day: str, body: PlanDay, c=Depends(conn_dep)):
        return plan.set_day(c, day, **body.model_dump(exclude_unset=True))

    @app.patch("/v1/plan/{day}/note", dependencies=api)
    @synced
    def plan_note(day: str, body: DayNote, c=Depends(conn_dep)):
        try:
            return plan.set_note(c, day, body.note)
        except core.PantryError as e:
            raise HTTPException(404, str(e))

    @app.post("/v1/plan/{day}/easier", dependencies=api)
    @synced
    def plan_easier(day: str, c=Depends(conn_dep)):
        return plan.easier_options(c, day)

    @app.post("/v1/plan/{day}/made", dependencies=api)
    @synced
    def plan_made(day: str, body: Made | None = None, c=Depends(conn_dep)):
        r = plan.mark_made(c, day, by=body.by if body else None)
        return {"used": r["used"], "cook_id": r["cook_id"], "day": plan.day_view(c, day)}

    @app.post("/v1/plan/{day}/not-made", dependencies=api)
    @synced
    def plan_not_made(day: str, c=Depends(conn_dep)):
        return plan.skip_day(c, day)

    @app.post("/v1/plan/{day}/undo-made", dependencies=api)
    @synced
    def plan_undo_made(day: str, c=Depends(conn_dep)):
        n = plan.undo_usage(c, day)
        plan.sync_list(c, day)
        return {"restored": n, "day": plan.day_view(c, day)}

    # ------------------------------------------- made meals (the check-in)
    @app.post("/v1/cooked", dependencies=api, status_code=201)
    @synced
    def made_other(body: MadeOther, c=Depends(conn_dep)):
        r = plan.made_other(c, meal_id=body.meal_id, name=body.name, by=body.by)
        return plan.cook_view(c, r["cook_id"])

    @app.get("/v1/cooked/{cook_id}", dependencies=api)
    @synced
    def cooked_view(cook_id: int, c=Depends(conn_dep)):
        v = plan.cook_view(c, cook_id)
        if v is None:
            raise HTTPException(404, "no such meal")
        return v

    @app.post("/v1/cooked/{cook_id}/ran-out", dependencies=api)
    @synced
    def cooked_ran_out(cook_id: int, body: RanOut, c=Depends(conn_dep)):
        return {"changed": plan.mark_ran_out(c, cook_id, body.ids), "cook": plan.cook_view(c, cook_id)}

    @app.post("/v1/cooked/{cook_id}/reviewed", dependencies=api)
    @synced
    def cooked_reviewed(cook_id: int, c=Depends(conn_dep)):
        plan.mark_reviewed(c, cook_id)
        return {"ok": True}

    @app.post("/v1/cooked/{cook_id}/undo", dependencies=api)
    @synced
    def cooked_undo(cook_id: int, c=Depends(conn_dep)):
        if plan.cook_row(c, cook_id) is None:
            raise HTTPException(404, "no such meal")
        return {"restored": plan.undo_cook(c, cook_id)}

    @app.delete("/v1/plan/{day}", dependencies=api)
    @synced
    def delete_plan_day(day: str, c=Depends(conn_dep)):
        plan.clear_day(c, day)
        return {"ok": True}

    @app.delete("/v1/meals/{meal_id}", dependencies=api)
    @synced
    def delete_meal(meal_id: int, c=Depends(conn_dep)):
        if not core.remove_family_meal(c, meal_id):
            raise HTTPException(404, "no such meal")
        return {"ok": True}

    @app.get("/v1/preferences", dependencies=api)
    @synced
    def prefs(c=Depends(conn_dep)):
        return {"preferences": core.list_prefs(c)}

    @app.post("/v1/preferences", dependencies=api, status_code=201)
    @synced
    def new_pref(body: NewPref, c=Depends(conn_dep)):
        return core.add_pref(c, kind=body.kind, text=body.text)

    @app.delete("/v1/preferences/{pref_id}", dependencies=api)
    @synced
    def delete_pref(pref_id: int, c=Depends(conn_dep)):
        if not core.remove_pref(c, pref_id):
            raise HTTPException(404, "no such preference")
        return {"ok": True}

    @app.post("/v1/dinner/cooked", dependencies=api, status_code=201)
    @synced
    def cooked(body: Cooked, c=Depends(conn_dep)):
        """'We're making this': tonight's planned dinner (or takeout) is marked made; anything else is logged as made
        outside the plan. Either way it's one made-meal row the check-in can show."""
        today = core.local_today()
        planned = c.execute("SELECT kind, title FROM plan_days WHERE day=?", (today,)).fetchone()
        if planned and planned["title"].lower() == body.name.strip().lower():
            r = plan.mark_made(c, today)
        else:
            r = plan.made_other(c, name=body.name)
        if body.rating and r["cook_id"]:
            c.execute("UPDATE meals_cooked SET rating=? WHERE id=?", (body.rating, r["cook_id"]))
        taken = {u[0] for u in c.execute("SELECT item_id FROM plan_use WHERE cook_id=?", (r["cook_id"],))}
        cands = [i for i in core.match_items(c, body.have) if i["id"] not in taken]      # pantry items this meal probably uses up
        for i in cands:
            i["measured"] = core.measured(i)                                              # weighed items shouldn't be marked "all gone"
        return {**plan.cook_row(c, r["cook_id"]), "candidates": cands, "used": r["used"]}

    @app.post("/v1/dinner", dependencies=api)
    def dinner(body: DinnerAsk):
        """Returns ideas; always answers, even if the AI is unavailable (then `fallback` is true)."""
        mood = body.mood if body.mood in suggest.MOODS else "normal"
        exclude = [e[:80] for e in body.exclude][:20]
        note = None
        with lock:
            capped = settings.daily_dinner_cap > 0 and core.calls_today(conn, "dinner") >= settings.daily_dinner_cap
        if capped:
            note = "Ollie's out of suggestions for today, so here are some family favorites."
        else:
            try:
                with lock:                      # read the pantry under the lock; the (slow) model call runs outside it
                    prompt = suggest.build_context(conn, mood, exclude)
                ideas, usage = get_suggester().ask(prompt)
                if ideas:
                    with lock:
                        core.log_usage(conn, feature="dinner", model=usage["model"], input_tokens=usage["input_tokens"],
                                       output_tokens=usage["output_tokens"], est_cost=0.0)
                    return {"suggestions": ideas, "fallback": False, "note": None}
                note = "Ollie didn't find anything, so here are some family favorites."
            except Exception as exc:
                log.warning("dinner suggestions failed: %s", exc)
                note = "Couldn't reach Ollie just now, so here are some family favorites."
        with lock:
            ideas = suggest.fallback(conn, mood, exclude)
        return {"suggestions": ideas, "fallback": True, "note": note}

    # ------------------------------------------------------ needs board
    @app.get("/v1/board")
    @synced
    def board(c=Depends(conn_dep), who=Depends(board_auth)):
        return core.board_list(c, done_limit=30 if who == "full" else 0)

    @app.post("/v1/board", status_code=201)
    @synced
    def new_need(body: NewNeed, c=Depends(conn_dep), who=Depends(board_auth)):
        return core.board_add(c, text=body.text, author=body.author)

    @app.delete("/v1/board/done", dependencies=api)
    @synced
    def clear_done(c=Depends(conn_dep)):
        return {"removed": core.board_clear_done(c)}

    @app.patch("/v1/board/{item_id}", dependencies=api)
    @synced
    def patch_need(item_id: int, body: NeedPatch, c=Depends(conn_dep)):
        r = core.board_update(c, item_id, **body.model_dump(exclude_unset=True))
        if r is None:
            raise HTTPException(404, "no such board item")
        return r

    @app.delete("/v1/board/{item_id}")
    @synced
    def delete_need(item_id: int, c=Depends(conn_dep), who=Depends(board_auth)):
        if not core.board_remove(c, item_id, max_age_s=None if who == "full" else 120):
            raise HTTPException(404, "no such board item")
        return {"ok": True}

    # ---------------------------------------------------- shopping list
    @app.get("/v1/list", dependencies=api)
    @synced
    def shop_list(c=Depends(conn_dep)):
        plan.apply_due(c)
        core.staples_due(c)                      # weekly regulars show up on their day, whoever opens the list first
        return {**core.shop_list(c), "sections": sections.LABELS, "stores": list(core.STORES), "home": sections.HOME}

    @app.post("/v1/list", dependencies=api, status_code=201)
    @synced
    def shop_add(body: NewShop, c=Depends(conn_dep)):
        src = body.source if body.source in ("manual", "dinner", "chat") else "manual"
        return core.shop_add(c, name=body.name, store=body.store, qty_text=body.qty_text, source=src)

    @app.post("/v1/list/photo", dependencies=api)
    def shop_photo(photos: list[UploadFile] = File(...)):
        """Names what is in the photos so it can go on the list. Nothing is added here; the app asks first."""
        images = read_photos(photos)
        try:
            result = get_backend().identify(images, location="list", kind="list")
        except Exception as exc:
            log.exception("list photo failed")
            raise HTTPException(502, f"couldn't read the photo ({type(exc).__name__}): {str(exc)[:150]}")
        with lock:
            core.log_usage(conn, feature="vision_list", model=result.usage.model, input_tokens=result.usage.input_tokens,
                           output_tokens=result.usage.output_tokens, est_cost=vision.estimate_cost(settings, result.usage))
        items = [{"name": str(i["name"]).strip()[:80], "note": (i.get("unsure_note") or "")[:80]}
                 for i in result.items if str(i.get("name", "")).strip()]
        return {"items": items[:12]}

    @app.post("/v1/list/many", dependencies=api, status_code=201)
    @synced
    def shop_add_many(body: ShopMany, c=Depends(conn_dep)):
        src = body.source if body.source in ("manual", "dinner", "chat") else "manual"
        return {"items": [core.shop_add(c, name=n, source=src) for n in body.names[:30] if n and n.strip()]}

    @app.get("/v1/staples", dependencies=api)
    @synced
    def staples(c=Depends(conn_dep)):
        return core.staples_list(c)

    @app.post("/v1/staples", dependencies=api, status_code=201)
    @synced
    def staple_add(body: NewStaple, c=Depends(conn_dep)):
        r = core.staple_add(c, name=body.name, qty_text=body.qty_text)
        core.staples_due(c)                      # a new regular goes on this week's list right away
        return r

    @app.delete("/v1/staples/{sid}", dependencies=api)
    @synced
    def staple_delete(sid: int, c=Depends(conn_dep)):
        if not core.staple_remove(c, sid):
            raise HTTPException(404, "no such weekly regular")
        return {"ok": True}

    @app.put("/v1/staples/day", dependencies=api)
    @synced
    def staples_day(body: StaplesDay, c=Depends(conn_dep)):
        core.set_staples_day(c, body.day)
        return core.staples_list(c)

    @app.post("/v1/staples/add-now", dependencies=api)
    @synced
    def staples_add_now(c=Depends(conn_dep)):
        return {"added": len(core.staples_due(c, force=True))}

    @app.post("/v1/list/finish", dependencies=api)
    @synced
    def shop_finish(body: ShopFinish, c=Depends(conn_dep)):
        return core.shop_finish(c, body.pantry)

    @app.patch("/v1/list/{sid}", dependencies=api)
    @synced
    def shop_patch(sid: int, body: ShopPatch, c=Depends(conn_dep)):
        r = core.shop_update(c, sid, **body.model_dump(exclude_unset=True))
        if r is None:
            raise HTTPException(404, "no such list item")
        return r

    @app.delete("/v1/list/{sid}", dependencies=api)
    @synced
    def shop_delete(sid: int, c=Depends(conn_dep)):
        if not core.shop_remove(c, sid):
            raise HTTPException(404, "no such list item")
        return {"ok": True}

    # ------------------------------------------- dinner reminder (push)
    @app.get("/v1/push/key", dependencies=api)
    def push_key():
        with lock:
            return {"key": push.public_key(settings), "remind_at": settings.remind_at}

    @app.post("/v1/push/subscribe", dependencies=api)
    @synced
    def push_subscribe(body: PushSub, c=Depends(conn_dep)):
        push.subscribe(c, body.subscription, body.who)
        return {"ok": True}

    @app.post("/v1/push/status", dependencies=api)
    @synced
    def push_status(body: PushEndpoint, c=Depends(conn_dep)):
        return {"subscribed": push.subscribed(c, body.endpoint)}

    @app.post("/v1/push/unsubscribe", dependencies=api)
    @synced
    def push_unsubscribe(body: PushEndpoint, c=Depends(conn_dep)):
        return {"removed": push.unsubscribe(c, body.endpoint)}

    @app.post("/v1/push/test", dependencies=api)
    def push_test(body: PushEndpoint):
        with lock:
            n = push.send(conn, settings, {"title": "Ollie", "body": "Dinner reminders are on for this phone.",
                                           "tag": "test", "url": "./#dinner"}, endpoint=body.endpoint)
        if not n:
            raise HTTPException(502, "the phone's push service didn't take it; try turning reminders off and on")
        return {"sent": n}

    # ------------------------------------------------------------ deals
    @app.get("/v1/deals", dependencies=api)
    @synced
    def deals_report(c=Depends(conn_dep)):
        return deals.report(c)

    @app.get("/v1/deals/ad/{store}", dependencies=api)
    @synced
    def store_ad(store: str, c=Depends(conn_dep)):
        if store not in core.STORES:
            raise HTTPException(404, "unknown store")
        return deals.store_ad(c, store)

    def run_deals_refresh() -> None:
        own = db.connect(settings.db_path)        # its own connection: the network waits never hold the app's lock
        try:
            log.info("deals refresh: %s", deals.refresh(own, settings))
        except Exception as exc:
            log.warning("deals refresh failed: %s", exc)
        finally:
            own.close()

    @app.post("/v1/deals/refresh", dependencies=api, status_code=202)
    def deals_refresh(tasks: BackgroundTasks):
        with lock:
            last = deals.last_refresh(conn)
        if last and last >= core.ago(600):
            return {"started": False, "note": "Ads were checked in the last 10 minutes."}
        if state.get("deals_busy"):
            return {"started": False, "note": "Already checking."}
        def job():
            state["deals_busy"] = True
            try:
                run_deals_refresh()
            finally:
                state["deals_busy"] = False
        tasks.add_task(job)
        return {"started": True, "note": None}

    # ------------------------------------------------------------- chat
    @app.get("/v1/chat", dependencies=api)
    @synced
    def chat_history(thread: str = "main", who: str | None = None, c=Depends(conn_dep)):
        return {"messages": core.chat_list(c, thread=thread, owner=who), "can_change": chatmod.can_change(c, who)}

    @app.delete("/v1/chat", dependencies=api)
    @synced
    def chat_clear(thread: str = "main", who: str | None = None, c=Depends(conn_dep)):
        return {"removed": core.chat_clear(c, thread, owner=who)}

    @app.delete("/v1/chat/{message_id}", dependencies=api)
    @synced
    def chat_delete(message_id: int, c=Depends(conn_dep)):
        removed = core.chat_delete(c, message_id)
        if not removed:
            raise HTTPException(404, "no such message")
        return {"ok": True, "removed": removed}

    @app.post("/v1/chat/{message_id}/resolve", dependencies=api)
    @synced
    def chat_resolve(message_id: int, c=Depends(conn_dep)):
        if not core.chat_resolve(c, message_id):
            raise HTTPException(404, "no such message")
        return {"ok": True}

    @app.post("/v1/chat", dependencies=api)
    def chat(body: ChatSay):
        """Saves the message and the AI's answer. If the AI can't be reached, the message is kept and `error` says why."""
        with lock:
            thread = "add" if body.context == "add" else "main"
            history = core.chat_list(conn, limit=12, thread=thread, owner=body.author)       # only this person's conversation
            mine = core.chat_add(conn, role="user", text=body.text, author=body.author, thread=thread)
            capped = settings.daily_chat_cap > 0 and core.calls_today(conn, "chat") >= settings.daily_chat_cap
            ask_only = not chatmod.can_change(conn, mine["author"])           # only Sean and Elizabeth change things by chat
            prompt = None if capped else chatmod.build_prompt(conn, history, mine["text"], mine["author"], settings.assistant_name,
                                                               context="add" if body.context == "add" else None, ask_only=ask_only)
        if capped:
            return {"message": mine, "reply": None, "error": "That's all the chat with Ollie for today."}
        try:
            text, raw, usage = get_chatter().ask(prompt)           # slow: runs outside the lock
        except Exception as exc:
            log.warning("chat failed: %s", exc)
            return {"message": mine, "reply": None, "error": "Couldn't reach Ollie just now. Try again in a minute."}
        with lock:
            core.log_usage(conn, feature="chat", model=usage["model"], input_tokens=usage["input_tokens"],
                           output_tokens=usage["output_tokens"], est_cost=0.0)
            reply = core.chat_add(conn, role="assistant", text=text or "…", actions=chatmod.resolve_actions(conn, raw, ask_only=ask_only), thread=thread,
                                 reply_to=mine["id"], owner=mine["author"])
        return {"message": mine, "reply": reply, "error": None}

    # --------------------------------------------------------- batches
    @app.post("/v1/batches", dependencies=api, status_code=201)
    @synced
    def new_batch(body: NewBatch, c=Depends(conn_dep)):
        return core.create_batch(c, location=body.location, kind=body.kind)

    @app.get("/v1/batches", dependencies=api)
    @synced
    def batches(status: str | None = None, c=Depends(conn_dep)):
        return {"batches": core.list_batches(c, status=status)}

    @app.get("/v1/batches/{batch_id}", dependencies=api)
    @synced
    def batch(batch_id: int, c=Depends(conn_dep)):
        b = core.get_batch(c, batch_id)
        if b is None:
            raise HTTPException(404, "no such batch")
        b["pending"] = core.list_pending(c, batch_id)
        return b

    @app.post("/v1/batches/{batch_id}/photos", dependencies=api, status_code=201)
    async def upload_photo(batch_id: int, photo: UploadFile = File(...)):
        data = await photo.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(413, "photo too large")
        try:
            jpeg = resize_jpeg(data, settings.max_image_edge)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        sha = hashlib.sha256(jpeg).hexdigest()
        with lock:
            b = core.get_batch(conn, batch_id)
            if b is None:
                raise HTTPException(404, "no such batch")
            if b["photos"] >= settings.max_photos_per_batch:
                raise HTTPException(400, f"at most {settings.max_photos_per_batch} photos per batch")
            day = core.now()[:10].replace("-", "")
            path = settings.photo_dir / day / f"{sha}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(jpeg)
            row, is_new = core.add_photo(conn, batch_id, sha256=sha, path=str(path), size=len(jpeg))
        return {"photo_id": row["id"], "duplicate": not is_new}

    def run_vision(batch_id: int) -> None:
        with lock:
            b = core.get_batch(conn, batch_id)
            paths = core.photo_paths(conn, batch_id)
            over = settings.daily_cost_cap > 0 and core.spend_today(conn) >= settings.daily_cost_cap
            if over:
                core.set_status(conn, batch_id, "error", "daily cost cap reached; try again tomorrow")
                return
            if settings.daily_call_cap > 0 and core.calls_today(conn) >= settings.daily_call_cap:
                core.set_status(conn, batch_id, "error", "daily read limit reached; try again tomorrow")
                return
        try:
            images = [Path(p).read_bytes() for p in paths]
            result = get_backend().identify(images, location=b["location"], kind=b["kind"])
        except Exception as exc:  # the batch must never be left "processing"
            log.exception("vision failed for batch %s", batch_id)
            with lock:
                core.set_status(conn, batch_id, "error", f"{type(exc).__name__}: {str(exc)[:200]}")
            return
        with lock:
            core.log_usage(conn, feature=f"vision_{b['kind']}", model=result.usage.model, input_tokens=result.usage.input_tokens,
                           output_tokens=result.usage.output_tokens, est_cost=vision.estimate_cost(settings, result.usage))
            core.set_pending(conn, batch_id, result.items)

    @app.post("/v1/batches/{batch_id}/process", dependencies=api, status_code=202)
    @synced
    def process(batch_id: int, tasks: BackgroundTasks, c=Depends(conn_dep)):
        b = core.start_processing(c, batch_id)
        tasks.add_task(run_vision, batch_id)
        return b

    @app.post("/v1/batches/{batch_id}/pending", dependencies=api, status_code=201)
    @synced
    def add_pending(batch_id: int, body: NewPending, c=Depends(conn_dep)):
        return core.add_pending(c, batch_id, **body.model_dump())

    @app.patch("/v1/pending/{pending_id}", dependencies=api)
    @synced
    def patch_pending(pending_id: int, body: PendingPatch, c=Depends(conn_dep)):
        p = core.update_pending(c, pending_id, **body.model_dump(exclude_unset=True))
        if p is None:
            raise HTTPException(404, "no such pending item")
        return p

    @app.post("/v1/batches/{batch_id}/confirm", dependencies=api)
    @synced
    def confirm(batch_id: int, c=Depends(conn_dep)):
        return core.confirm_batch(c, batch_id)

    @app.post("/v1/batches/{batch_id}/discard", dependencies=api)
    @synced
    def discard(batch_id: int, c=Depends(conn_dep)):
        if not core.discard_batch(c, batch_id):
            raise HTTPException(404, "no such open batch")
        return {"ok": True}

    # ------------------------------------------------------ static app
    web = settings.web_dir
    if web.is_dir():
        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/board", include_in_schema=False)
        def board_page():
            return FileResponse(web / "board.html", headers={"Cache-Control": "no-cache"})

        class FreshFiles(StaticFiles):
            """Always revalidate: a phone must never keep running an old copy of the app after a deploy."""
            async def get_response(self, path, scope):
                resp = await super().get_response(path, scope)
                resp.headers["Cache-Control"] = "no-cache"
                return resp

        app.mount("/", FreshFiles(directory=str(web)), name="web")

    app.state.conn = conn
    app.state.lock = lock
    return app
