"""GitHub: sign in with the device flow, list allowed repos, push files to a new branch and open a PR.

Uses a GitHub App (not a personal token):
- the user chooses which repos the app can see (when installing the app),
- the app only gets Contents + Pull requests permissions,
- the device flow means no password and no client secret inside this app.

Pushing never touches the default branch: files go to a new branch `vox/...` and a pull request is opened,
so there is a second human check on GitHub too.
"""
import base64
import os
import re
import time

import requests

import userprofile

CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "").strip()
APP_SLUG = os.getenv("GITHUB_APP_SLUG", "").strip()
ASSET_DIR = os.getenv("GITHUB_ASSET_DIR", "assets/3d-mania").strip("/ ")
API = "https://api.github.com"
MAX_FILE = 100 * 1024 * 1024   # GitHub blocks files above 100 MB
WARN_FILE = 50 * 1024 * 1024   # and warns above 50 MB

_device: dict = {}            # the sign-in in progress (one local user)
_repos_cache: dict = {"at": 0.0, "repos": []}


class GitHubError(RuntimeError):
    pass


def configured() -> bool:
    return bool(CLIENT_ID)


def install_url() -> str | None:
    return f"https://github.com/apps/{APP_SLUG}/installations/new" if APP_SLUG else None


# ---------- sign in (device flow) ----------
def start_device() -> dict:
    if not configured():
        raise GitHubError("GitHub isn't set up in this app: add GITHUB_CLIENT_ID to .env (see README).")
    r = requests.post("https://github.com/login/device/code", data={"client_id": CLIENT_ID},
                      headers={"Accept": "application/json"}, timeout=20)
    d = r.json() if r.ok else {}
    if "device_code" not in d:
        raise GitHubError(_device_error(d.get("error")) or f"GitHub didn't start the sign-in ({r.status_code}).")
    _device.clear()
    _device.update(device_code=d["device_code"], interval=int(d.get("interval", 5)),
                   expires_at=time.time() + int(d.get("expires_in", 900)), last_poll=0.0)
    return {"user_code": d["user_code"], "verification_uri": d.get("verification_uri", "https://github.com/login/device"),
            "interval": _device["interval"], "expires_in": int(d.get("expires_in", 900))}


def poll_device() -> dict:
    """One check. Returns {"status": pending | connected | expired | denied | error, ...}."""
    if not _device:
        return {"status": "error", "message": "No sign-in in progress. Press Connect GitHub again."}
    if time.time() > _device["expires_at"]:
        _device.clear()
        return {"status": "expired", "message": "The code expired. Press Connect GitHub to get a new one."}
    if time.time() - _device["last_poll"] < _device["interval"]:
        return {"status": "pending"}  # GitHub asks us not to poll faster than `interval`
    _device["last_poll"] = time.time()
    r = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"},
                      data={"client_id": CLIENT_ID, "device_code": _device["device_code"],
                            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, timeout=20)
    d = r.json() if r.ok else {"error": f"http_{r.status_code}"}
    err = d.get("error")
    if err == "authorization_pending":
        return {"status": "pending"}
    if err == "slow_down":
        _device["interval"] = int(d.get("interval", _device["interval"] + 5))
        return {"status": "pending"}
    if err:
        _device.clear()
        status = {"expired_token": "expired", "access_denied": "denied"}.get(err, "error")
        return {"status": status, "message": _device_error(err) or f"GitHub sign-in failed ({err})."}

    token = {"access_token": d["access_token"]}
    if d.get("expires_in"):
        token["expires_at"] = time.time() + int(d["expires_in"])
    _device.clear()
    stored = userprofile.save_token(token)
    login = api("GET", "/user")["login"]
    userprofile.update(github_login=login)
    _repos_cache["at"] = 0.0
    return {"status": "connected", "login": login, "stored": stored}


def _device_error(err: str | None) -> str | None:
    return {
        "access_denied": "You cancelled the sign-in on GitHub.",
        "expired_token": "The code expired. Press Connect GitHub to get a new one.",
        "device_flow_disabled": "Device flow is off: turn on 'Enable Device Flow' in your GitHub App settings.",
        "incorrect_client_credentials": "GITHUB_CLIENT_ID is wrong: copy the Client ID from your GitHub App.",
        "unsupported_grant_type": "GitHub rejected the sign-in request.",
    }.get(err or "")


def disconnect():
    userprofile.delete_token()
    userprofile.update(github_login=None)
    _repos_cache.update(at=0.0, repos=[])


def _expired(t: dict) -> bool:
    return bool(t.get("expires_at")) and time.time() > t["expires_at"] - 60


def connected() -> bool:
    t = userprofile.load_token()
    if t and _expired(t):
        disconnect()  # an expired token is not a connection: ask the user to reconnect
        return False
    return bool(t and userprofile.get().get("github_login"))


# ---------- REST API ----------
def _token() -> str:
    t = userprofile.load_token()
    if not t:
        raise GitHubError("GitHub isn't connected. Open ⚙️ Settings to connect it.")
    if _expired(t):
        disconnect()
        raise GitHubError("Your GitHub sign-in expired. Reconnect in ⚙️ Settings "
                          "(tip: turn off 'Expire user authorization tokens' in the GitHub App settings).")
    return t["access_token"]


def api(method: str, path: str, **kw):
    r = requests.request(method, API + path, timeout=60, **kw, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {_token()}"})
    if r.status_code == 401:
        disconnect()
        raise GitHubError("GitHub rejected the sign-in (revoked or expired). Reconnect in ⚙️ Settings.")
    if not r.ok:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise GitHubError(f"GitHub error {r.status_code}: {msg}")
    return r.json() if r.content else {}


def list_repos(force: bool = False) -> list[dict]:
    """Repos the user allowed this app to use (chosen when installing the GitHub App)."""
    if not force and time.time() - _repos_cache["at"] < 60:
        return _repos_cache["repos"]
    repos = []
    for inst in api("GET", "/user/installations", params={"per_page": 100}).get("installations", []):
        page = api("GET", f"/user/installations/{inst['id']}/repositories", params={"per_page": 100})
        repos += [{"full_name": r["full_name"], "default_branch": r.get("default_branch", "main"),
                   "private": r.get("private", False)} for r in page.get("repositories", [])]
    repos.sort(key=lambda r: r["full_name"].lower())
    _repos_cache.update(at=time.time(), repos=repos)
    return repos


# ---------- push ----------
def safe_name(text: str, fallback: str = "model") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40].strip("-")
    return s or fallback


def push(repo: str, branch: str, files: list[tuple[str, bytes]], message: str, pr_body: str) -> dict:
    """One commit with all files on a NEW branch from the default branch, then a pull request."""
    if repo not in {r["full_name"] for r in list_repos()}:
        raise GitHubError(f"{repo} isn't one of the repos you allowed. Pick another or add it in ⚙️ Settings.")
    for path, data in files:
        if len(data) > MAX_FILE:
            raise GitHubError(f"{path} is {len(data) / 2**20:.0f} MB. GitHub blocks files above 100 MB: "
                              "lower the face count or texture size and try again.")
    base = api("GET", f"/repos/{repo}")["default_branch"]
    try:
        head = api("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
    except GitHubError as e:
        if "409" in str(e) or "empty" in str(e).lower():
            raise GitHubError(f"{repo} is empty. Add a first commit (e.g. a README) on GitHub, then try again.")
        raise
    base_tree = api("GET", f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
    tree = []
    for path, data in files:
        blob = api("POST", f"/repos/{repo}/git/blobs",
                   json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
        tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    new_tree = api("POST", f"/repos/{repo}/git/trees", json={"base_tree": base_tree, "tree": tree})["sha"]
    commit = api("POST", f"/repos/{repo}/git/commits",
                 json={"message": message, "tree": new_tree, "parents": [head]})["sha"]
    api("POST", f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
    pr = api("POST", f"/repos/{repo}/pulls",
             json={"title": message.splitlines()[0][:120], "head": branch, "base": base, "body": pr_body})
    return {"pr_url": pr["html_url"], "pr_number": pr["number"], "branch": branch, "base": base}
