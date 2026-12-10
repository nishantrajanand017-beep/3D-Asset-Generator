"""MongoDB storage for chats and generations.

Collections (database "3dmania"):
  chats:        {_id, title, created_at, updated_at, messages: [...], last_image, last_job, draft, llm_history: [...]}
  generations:  {_id, chat_id, model, model_label, settings, status, input_image, output_glb, mesh_url,
                 duration_sec, error, created_at}

The user profile is NOT stored here: it lives in data/profile.json (userprofile.py), so it never depends on
MongoDB and deleting chats never touches it.

If MongoDB is not running the app still works, but nothing is remembered after a restart. That is reported,
not hidden: status() says why, every write returns True/None, and the page shows "not saved" warnings.
"""
import os
import re
import time
from datetime import datetime, timezone

from pymongo import DESCENDING, MongoClient
from pymongo.errors import PyMongoError

MONGO_URL = os.getenv("MONGO_URL", "mongodb://127.0.0.1:27017")
DB_NAME = os.getenv("MONGO_DB", "3dmania")

_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=1500)
_db = _client[DB_NAME]
chats = _db["chats"]
generations = _db["generations"]


def now():
    return datetime.now(timezone.utc)


_state = {"up": False, "checked": 0.0, "error": "", "failed_writes": 0}
RECHECK_DOWN, RECHECK_UP = 10, 30  # seconds between pings: retry sooner while it's down


def available() -> bool:
    """Ping at most every 10-30 s. When MongoDB is down every call would otherwise wait 1.5 s."""
    wait = RECHECK_UP if _state["up"] else RECHECK_DOWN
    if time.time() - _state["checked"] > wait:
        was, first = _state["up"], not _state["checked"]
        try:
            _client.admin.command("ping")
            _state.update(up=True, error="")
        except PyMongoError as e:
            _state.update(up=False, error=_short(e))
        _state["checked"] = time.time()
        if first or was != _state["up"]:
            print(f"[db] MongoDB at {safe_url()} is " + ("up" if _state["up"] else f"DOWN: {_state['error']}"))
    return _state["up"]


def _short(e: Exception) -> str:
    msg = str(e).split(", Timeout:")[0].split(" (configured timeouts")[0]
    return f"{type(e).__name__}: {msg[:200]}"


def safe_url() -> str:
    """MONGO_URL without a password, for messages."""
    return re.sub(r"//([^:/@]+):[^@]+@", r"//:***@", MONGO_URL)


def status() -> dict:
    up = available()
    return {"up": up, "url": safe_url(), "db": DB_NAME, "error": "" if up else _state["error"],
            "failed_writes": _state["failed_writes"],
            "message": (f"Chats are saved in MongoDB ({DB_NAME})." if up else
                        f"MongoDB isn't reachable at {safe_url()}. Chats, approved images waiting for 3D and "
                        "generation records are kept in memory only and will be lost when 3D Mania restarts. "
                        "Start the MongoDB service (Windows: `net start MongoDB`), or set MONGO_URL in .env. "
                        "Your profile is not affected: it is stored in data/profile.json.")}


def _safe(fn):
    """Never let a database problem break the chat or a generation (or slow it down).
    Returns the function's result, or None when the database is down / the call failed."""
    def wrapper(*a, **kw):
        if not available():
            _state["failed_writes"] += fn.__name__ in WRITES
            return None
        try:
            return fn(*a, **kw)
        except PyMongoError as e:
            print(f"[db] {fn.__name__} failed: {e}")
            _state.update(checked=0.0, error=_short(e))  # re-check on the next call
            _state["failed_writes"] += fn.__name__ in WRITES
            return None
    return wrapper


WRITES = {"add_message", "save_state", "delete_chat", "add_generation", "update_generation"}


# ---------- chats ----------
@_safe
def get_chat(chat_id: str) -> dict | None:
    return chats.find_one({"_id": chat_id})


@_safe
def add_message(chat_id: str, msg: dict, title_hint: str = ""):
    msg = {**msg, "at": now()}
    chats.update_one(
        {"_id": chat_id},
        {"$push": {"messages": msg}, "$set": {"updated_at": now()},
         "$setOnInsert": {"created_at": now(), "title": (title_hint or "New chat")[:60]}},
        upsert=True,
    )
    return True


@_safe
def save_state(chat_id: str, state: dict):
    chats.update_one({"_id": chat_id}, {"$set": {
        "last_image": state.get("last_image"), "last_job": state.get("last_job"), "draft": state.get("draft"), "blocked": state.get("blocked", [])[-20:],
        "last_output": state.get("last_output"), "push": state.get("push"), "subject": state.get("subject"),
        "pending_job": state.get("pending_job"),
        "llm_history": state.get("history", [])[-20:]}})
    return True


@_safe
def list_chats(limit: int = 50) -> list[dict]:
    cur = chats.find({}, {"title": 1, "updated_at": 1}).sort("updated_at", DESCENDING).limit(limit)
    return [{"id": c["_id"], "title": c.get("title", "Chat"), "updated_at": c.get("updated_at")} for c in cur]


@_safe
def delete_chat(chat_id: str):
    chats.delete_one({"_id": chat_id})
    generations.delete_many({"chat_id": chat_id})
    return True


# ---------- generations ----------
@_safe
def add_generation(job: dict, chat_id: str, input_image: str):
    generations.insert_one({
        "_id": job["id"], "chat_id": chat_id, "model": job["model_key"], "model_label": job["model"],
        "settings": job["settings"], "status": job["status"], "input_image": input_image,
        "output_glb": None, "mesh_url": None, "duration_sec": None, "error": None, "created_at": now(),
        "retry_of": job.get("retry_of")})
    return True


@_safe
def update_generation(job_id: str, **fields):
    generations.update_one({"_id": job_id}, {"$set": fields})
    return True


@_safe
def get_generation(job_id: str) -> dict | None:
    return generations.find_one({"_id": job_id})


@_safe
def retried_by(job_id: str) -> str | None:
    """The job that retried this one, if any."""
    g = generations.find_one({"retry_of": job_id}, {"_id": 1})
    return g["_id"] if g else None


@_safe
def mark_interrupted():
    """Jobs that were running when the app stopped will never finish."""
    generations.update_many({"status": {"$in": ["queued", "running"]}},
                            {"$set": {"status": "error", "error": "The app was restarted during this generation."}})
