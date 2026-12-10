"""The local user profile (onboarding + Settings) and the GitHub token.

- data/profile.json : the user's name, whether onboarding is done, the GitHub username and the last repo
                      used. Works without MongoDB and is kept apart from chat history on purpose:
                      deleting chats never touches the profile.
- GitHub token      : the operating system's password store via `keyring`
                      (Windows Credential Manager, macOS Keychain). Never in .env, MongoDB or a file.

The profile is just a name plus the GitHub connection. A previous version also asked for email,
organization, role, interests and experience level. Those fields are no longer used: the first time
such a profile is read, a copy of the file is kept as data/profile.backup-v2.json and the fields are
removed from profile.json. Name, onboarding status and GitHub data are kept, so existing users go
straight to the app.
"""
import json
import os
import shutil
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
PROFILE = DATA / "profile.json"
BACKUP_V2 = DATA / "profile.backup-v2.json"
_lock = threading.RLock()

SCHEMA_VERSION = 3
KEYRING_SERVICE = "3d-mania"
KEYRING_USER = "github-token"
_memory_token: dict | None = None  # fallback when no password store is available (lost on restart)

USER_FIELDS = ("name",)
SYSTEM_FIELDS = ("setup_done", "github_login", "last_repo")
STORED = USER_FIELDS + SYSTEM_FIELDS + ("schema_version", "created_at", "updated_at")
REMOVED_FIELDS = ("email", "organization", "role", "interests", "experience")  # from schema 2
NAME_MAX = 60


class ProfileError(ValueError):
    """Validation failed. `errors` maps field -> message for the form."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


# ---------- read / write ----------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_raw() -> dict:
    if not PROFILE.exists():
        return {}
    # A read error (file locked by antivirus / OneDrive for a moment) is NOT corruption: let it raise, so
    # nothing treats the user as new or overwrites their profile. Retrying a moment later works.
    for attempt in range(3):
        try:
            text = PROFILE.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return {}
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.2)
    try:
        p = json.loads(text)
        if not isinstance(p, dict):
            raise ValueError("profile.json is not a JSON object")
    except ValueError as e:
        # Keep the damaged file instead of silently overwriting it with an empty profile on the next save.
        bad = PROFILE.with_name(f"profile.corrupt-{int(time.time())}.json")
        try:
            PROFILE.replace(bad)
            print(f"[profile] {PROFILE} could not be read ({e}); moved it to {bad.name}")
        except OSError:
            print(f"[profile] {PROFILE} could not be read: {e}")
        return {}
    return _migrate(p)


def _migrate(p: dict) -> dict:
    """Drop the fields the old multi-step onboarding stored (email, organization, role, interests,
    experience). The original file is copied to profile.backup-v2.json first, once."""
    old = [k for k in p if k not in STORED]
    if not old:
        return p
    clean = {k: v for k, v in p.items() if k in STORED}
    try:
        if not BACKUP_V2.exists():
            shutil.copy2(PROFILE, BACKUP_V2)
        clean["schema_version"] = SCHEMA_VERSION
        _write_raw(clean)
        print(f"[profile] removed unused fields {old} from {PROFILE.name} (backup: {BACKUP_V2.name})")
    except OSError as e:  # can't write now: use the cleaned values, migrate on the next save
        print(f"[profile] couldn't migrate {PROFILE.name} yet: {e}")
    return clean


def _write_raw(p: dict):
    """Atomic: a crash or power cut mid-write never leaves a half-written profile."""
    tmp = PROFILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(p, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PROFILE)


def _shape(p: dict) -> dict:
    name = p.get("name") if isinstance(p.get("name"), str) else ""
    out = {
        "name": name,
        "github_login": p.get("github_login"),
        "last_repo": p.get("last_repo"),
        "created_at": p.get("created_at"),
        "updated_at": p.get("updated_at"),
        "is_new": not p,  # nothing on disk yet: a first-time user
    }
    out["missing"] = [] if name else ["name"]
    out["complete"] = bool(name)
    # Onboarding is done once the user finished it with a name. GitHub stays optional.
    out["setup_done"] = bool(p.get("setup_done")) and out["complete"]
    return out


def get() -> dict:
    with _lock:
        return _shape(_read_raw())


def update(**fields) -> dict:
    """Low-level write of already-validated values (also used for GitHub login / last repo)."""
    with _lock:
        p = _read_raw()
        allowed = USER_FIELDS + SYSTEM_FIELDS
        p.update({k: v for k, v in fields.items() if k in allowed})
        p["schema_version"] = SCHEMA_VERSION
        p.setdefault("created_at", _now())
        if any(k in USER_FIELDS for k in fields):
            p["updated_at"] = _now()
        _write_raw(p)
        return _shape(p)


# ---------- validation ----------
def clean_name(name: str) -> str:
    return " ".join(str(name or "").split())[:NAME_MAX]


def validate(body: dict) -> dict:
    """Checks the name, if present in `body`. Returns the cleaned values or raises ProfileError.
    Other keys (for example fields from the old onboarding) are ignored."""
    if "name" not in body:
        return {}
    v = body.get("name")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ProfileError({"name": "Must be text."})
    v = " ".join(v.split())  # trims and collapses whitespace, drops newlines/tabs
    if not v:
        err = "Please enter your name."
    elif any(unicodedata.category(c)[0] == "C" for c in v):
        err = "Contains characters that aren't allowed."
    elif len(v) > NAME_MAX:
        err = f"Keep it under {NAME_MAX} characters."
    elif len(v) < 2:
        err = "Please enter at least 2 characters."
    elif not any(c.isalpha() for c in v):
        err = "A name needs at least one letter."
    elif any(not (c.isalpha() or c in " .'-" or unicodedata.category(c) == "Mn") for c in v):
        err = "Use letters, spaces, apostrophes, dots or hyphens only."
    else:
        return {"name": v}
    raise ProfileError({"name": err})


def save(body: dict, finish: bool = False) -> dict:
    """Validate and store the name. finish=True marks onboarding done, which needs a name."""
    with _lock:
        fields = validate(body)
        if finish:
            if not (fields.get("name") or get()["name"]):
                raise ProfileError({"name": "Please enter your name."})
            fields["setup_done"] = True
        return update(**fields)


# ---------- token ----------
def save_token(token: dict) -> bool:
    """Returns True if stored in the OS password store, False if only kept in memory."""
    global _memory_token
    _memory_token = token
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, json.dumps(token))
        return True
    except Exception as e:  # no keyring package or no backend (some Linux setups)
        print("[profile] keyring unavailable, the GitHub token is kept in memory only:", e)
        return False


def load_token() -> dict | None:
    if _memory_token:
        return _memory_token
    try:
        import keyring
        raw = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def delete_token():
    global _memory_token
    _memory_token = None
    try:
        import keyring
        keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception:
        pass
