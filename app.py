"""3D Mania server: chat API + background 3D jobs + MongoDB history. Open http://127.0.0.1:7860"""
import os
import random
import re
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import comfy  # noqa: E402
import db  # noqa: E402
import github  # noqa: E402
import imagegen  # noqa: E402
import llm  # noqa: E402
import userprofile  # noqa: E402

ROOT = Path(__file__).parent
UPLOADS = ROOT / "uploads"
UPLOADS.mkdir(exist_ok=True)

app = FastAPI(title="3D Mania")
SESSIONS: dict[str, dict] = {}   # in-memory cache of each chat's state
JOBS: dict[str, dict] = {}       # live progress of running jobs
JOB_INPUTS: dict[str, str] = {}  # job id -> input image on disk (kept out of JOBS: the page sees JOBS)
JOB_CHATS: dict[str, str] = {}   # job id -> chat it belongs to
RETRY_LOCK = threading.Lock()    # one retry decision at a time (double clicks)
GPU_LOCK = threading.Lock()      # one 3D job at a time (8 GB VRAM)
db.mark_interrupted()


def clean_settings(s: dict | None) -> dict:
    s = s or {}
    out = {}
    if isinstance(s.get("seed"), (int, float)):
        out["seed"] = int(s["seed"]) % (2**32)
    if isinstance(s.get("face_count"), (int, float)):
        out["face_count"] = max(1000, min(2_000_000, int(s["face_count"])))
    if s.get("texture_size") in (1024, 2048, 4096):
        out["texture_size"] = s["texture_size"]
    if s.get("detail") in (1024, 1280, 1536):
        out["detail"] = s["detail"]
    if isinstance(s.get("remove_background"), bool):
        out["remove_background"] = s["remove_background"]
    return out


def session(chat_id: str) -> dict:
    """Chat state from memory, or from MongoDB after a restart."""
    if chat_id not in SESSIONS:
        saved = db.get_chat(chat_id) or {}
        SESSIONS[chat_id] = {"last_image": saved.get("last_image"), "last_job": saved.get("last_job"),
                             "history": saved.get("llm_history", []), "draft": saved.get("draft"),
                             "blocked": saved.get("blocked", []), "last_output": saved.get("last_output"),
                             "push": saved.get("push"), "subject": saved.get("subject"),
                             "pending_job": saved.get("pending_job")}
    return SESSIONS[chat_id]


def bot_reply(chat_id: str, s: dict, text: str, job: dict | None = None, draft: dict | None = None,
              suggestions: list[str] | None = None, push: dict | None = None, retry: dict | None = None):
    """retry: a button under the reply, e.g. {"action": "approve"} or {"action": "retry", "job_id": "..."}."""
    suggestions = llm._clean_suggestions(suggestions)
    push = _public_push(push)
    s["history"].append({"role": "assistant", "content": text})
    saved = db.add_message(chat_id, {"role": "bot", "text": text, "job_id": job["id"] if job else None,
                                     "push": push,
                                     "suggestions": suggestions,
                                     "retry": retry,
                                     "image_url": draft["url"] if draft else None,
                                     "draft_id": draft["id"] if draft else None,
                                     "checks": draft.get("checks") if draft else None})
    saved = bool(db.save_state(chat_id, s)) and bool(saved)
    return {"reply": text, "job": job, "draft": draft, "suggestions": suggestions, "push": push,
            "retry": retry, "saved": saved}


@app.get("/api/status")
def status():
    c = comfy.check()
    d = db.status()
    return {
        "comfy": c["ok"],
        "comfy_url": c["url"],
        "comfy_info": c | {"message": "" if c["ok"] else comfy.unreachable_message(c)},
        "llm": llm.has_any_key(),
        "agent": llm.AGENT_NAME,
        "imagegen": imagegen.available(),
        "db": d["up"],
        "db_info": d,
        "github": github.connected(),
        "models": [{"key": k, "label": m["label"], "about": m["about"], "short": m["short"]}
                   for k, m in comfy.MODELS.items()],
    }


@app.post("/api/chat")
def chat(session_id: str = Form(...), text: str = Form(""), model: str = Form("auto"),
         action: str = Form(""), job_id: str = Form(""), image: UploadFile | None = File(None)):
    prof = userprofile.get()
    if not prof["setup_done"]:
        raise HTTPException(428, "Please finish the first-launch setup first (enter your name).")
    chat_id = session_id
    s = session(chat_id)
    text = text.strip()
    forced = model if model in comfy.MODELS else None

    if action == "retry":  # "↻ Retry" after ComfyUI was down or a job failed: same image, same settings
        db.add_message(chat_id, {"role": "user", "text": text or "↻ Retry"}, title_hint=text)
        s["history"].append({"role": "user", "content": "[pressed Retry for the 3D build]"})
        with RETRY_LOCK:  # two quick clicks must not start two GPU jobs
            return retry_job(chat_id, s, job_id.strip() or None, forced)

    if action == "prepare_push":  # "Push to GitHub" button under a finished model
        db.add_message(chat_id, {"role": "user", "text": text or "Push to GitHub"}, title_hint=text)
        s["history"].append({"role": "user", "content": text or "Push to GitHub"})
        return prepare_push(chat_id, s)

    # Buttons under a draft image (Use this / Regenerate) skip the AI: the human decides.
    if action in ("approve", "regenerate"):
        db.add_message(chat_id, {"role": "user", "text": text or action}, title_hint=text)
        s["history"].append({"role": "user", "content": text or action})
        if action == "approve":
            return approve_draft(chat_id, s, "Approved! Building the 3D model now.", forced)
        d = s.get("draft")
        if not d:
            return bot_reply(chat_id, s, "There's no image waiting for approval.")
        key = forced or d["model"]  # the dropdown wins: switching to High redraws as a 4-view sheet
        msg = ("Here's a 4-view turnaround sheet for High detail. Do you like it?"
               if key == "high" and d["model"] != "high" else "Here's another version. Do you like this one?")
        return draw(chat_id, s, msg, d["subject"], key)

    new_image = None
    if image is not None and image.filename:
        new_image = UPLOADS / f"{uuid.uuid4().hex[:10]}{Path(image.filename).suffix.lower() or '.png'}"
        new_image.write_bytes(image.file.read())
        new_image = str(new_image)
        s["last_image"] = new_image
        s["draft"] = None  # the user brought their own image: the waiting draft is dropped
        s["subject"] = None
    if not text and not new_image:
        raise HTTPException(400, "Empty message")

    db.add_message(chat_id, {"role": "user", "text": text,
                             "image_url": f"/uploads/{Path(new_image).name}" if new_image else None},
                   title_hint=text or "Image to 3D")

    img = s["last_image"]
    draft = s.get("draft")

    # 1) Human words -> decision
    if llm.has_any_key():
        gh = (f"connected as @{prof['github_login']}" if github.connected() else "not connected")
        context = (f"user's name: {prof['name'] or 'unknown'}; GitHub: {gh}; "
                   f"something to push: {'yes' if s.get('last_output') else 'no'}; "
                   f"push waiting for approval: {'yes' if s.get('push') else 'no'}; "
                   f"detail questions asked about the current idea: {s.get('asked', 0)} (max 3); "
                   f"uploaded/approved image available: {'NEW upload' if new_image else ('previous image' if img else 'none')}; "
                   f"draft image waiting for approval: "
                   f"{'yes (' + draft['model'] + ' layout, showing: ' + draft['subject'] + ')' if draft else 'no'}; "
                   f"blocked by the image service (never retry or suggest anything similar): "
                   f"{'; '.join(s.get('blocked', [])[-5:]) or 'none'}; "
                   f"image drawing available: {'yes' if imagegen.available() else 'no (no OpenAI key)'}; "
                   f"previous generation: {s['last_job'] or 'none'}; user forced model: {forced or 'no (auto)'}")
        try:
            d = llm.decide(s["history"], text, context, new_image)
        except Exception as e:
            print("LLM failed:", getattr(e, "errors", e))
            if not new_image:
                return bot_reply(chat_id, s, f"⚠️ {e} Try again in a minute, or just attach an image: "
                                             "I can still generate without the AI chat.")
            # an image was uploaded: don't block the user, generate with defaults
            d = {"reply": f"⚠️ {e} Generating anyway with default settings.",
                 "action": "generate", "model": None, "settings": {}}
    elif img:
        d = {"reply": "Generating from your image…", "action": "generate", "model": None, "settings": {}}
    elif imagegen.available() and text and not draft:
        d = {"reply": "Drawing an image of that first. Check it before I build the 3D model.",
             "action": "make_image", "image_prompt": text, "model": None}
    else:
        d = {"reply": "Attach an image and I'll turn it into a 3D model.", "action": "chat"}

    reply = d.get("reply") or "OK!"
    act = d.get("action")
    if act == "chat" and "?" in reply and not draft and not new_image:
        s["asked"] = s.get("asked", 0) + 1   # one more round of "what do you picture?"
    elif act in ("make_image", "generate"):
        s["asked"] = 0
    s["history"].append({"role": "user", "content": text + (" [uploaded an image]" if new_image else "")})
    key = forced or (d.get("model") if d.get("model") in comfy.MODELS else None)

    # 2) Draft image (human in the loop)
    if act in ("make_image", "edit_image"):
        prompt = (d.get("image_prompt") or text).strip()
        if act == "edit_image" and draft:
            return draw(chat_id, s, reply, draft["subject"], key or draft["model"], change=prompt)
        return draw(chat_id, s, reply, prompt, key or "standard")
    if act == "approve":
        return approve_draft(chat_id, s, reply, forced, d.get("settings"))
    if act == "push_github":
        return prepare_push(chat_id, s, repo=d.get("repo"), name=d.get("file_name"),
                            message=d.get("commit_message"))
    if act == "generate" and draft and not new_image:
        # hard rule in code, not just in the prompt: a drawn image needs a click / a "yes" first
        return bot_reply(chat_id, s, "Please check the image above first: press ✅ Use this, "
                                     "or tell me what to change.")
    if act != "generate" or not img:
        return bot_reply(chat_id, s, reply, suggestions=d.get("suggestions"))

    # 3) Decision -> ComfyUI job
    return start_job(chat_id, s, reply, img, key or "standard", d.get("settings"))


SELF_CHECK_RETRIES = int(os.getenv("SELF_CHECK_RETRIES", "2"))  # extra drawings if the check fails


def draw(chat_id: str, s: dict, reply: str, subject: str, key: str, change: str | None = None):
    """Agent loop: draw -> check the drawing itself -> redraw with a fix if needed -> ask the human."""
    if not imagegen.available():
        return bot_reply(chat_id, s, "I can't draw images yet: add OPENAI_API_KEY to the .env file "
                                     "and restart. Or attach your own image.")
    if not subject:
        return bot_reply(chat_id, s, "What should I draw? Describe the object you want in 3D.")
    old = s.get("draft")
    full = f"{subject}; {change}" if change else subject
    if _like_blocked(full, s.get("blocked", [])):
        # don't pay for (and fail) the same request again
        return bot_reply(chat_id, s, "❌ That's too close to something the image service already blocked. "
                                     "Let's try something clearly different.",
                         suggestions=["A robot owl wearing a fedora", "A low-poly treasure chest"])
    checks, fix, path = [], "", None
    for attempt in range(1, SELF_CHECK_RETRIES + 2):
        try:
            if attempt == 1 and change:
                path = imagegen.edit(old["path"], change, key)
            else:
                path = imagegen.generate(full + (f". Important: {fix}" if fix else ""), key)
        except Exception as e:
            print("Image generation failed:", e)
            if path:  # a later attempt failed: keep the last image we have
                checks.append(f"Attempt {attempt}: couldn't redraw ({imagegen.describe_error(e)})")
                break
            if imagegen.is_blocked(e):
                s.setdefault("blocked", []).append(full[:120])
                why = llm.explain_block(full) if llm.has_any_key() else {"reason": "", "suggestions": []}
                reason = why["reason"] or ("The image you asked for was blocked by the image service's safety "
                                           "filter (for example copyrighted characters, real people or violence).")
                s["history"].append({"role": "assistant", "content": f"[the image service BLOCKED: {full}. "
                                     "Never retry or suggest this or anything similar.]"})
                return bot_reply(chat_id, s, f"❌ {reason} Let's try something clearly different.",
                                 suggestions=why["suggestions"])
            return bot_reply(chat_id, s, "⚠️ " + imagegen.describe_error(e))
        # Self-check with the vision model. If the checker itself fails, show the image anyway.
        try:
            verdict = llm.check_image(path, full, key)
        except Exception as e:
            print("Self-check failed:", e)
            checks.append(f"Attempt {attempt}: not checked (AI checker unavailable)")
            break
        if verdict["ok"]:
            checks.append(f"Attempt {attempt}: passed ✓")
            break
        checks.append(f"Attempt {attempt}: {verdict['problems'] or 'did not pass'}")
        fix = verdict["fix"] or verdict["problems"]
    else:
        checks.append("Showing the last attempt: please check it carefully.")

    s["draft"] = {"id": uuid.uuid4().hex[:10], "path": path, "subject": full, "model": key,
                  "url": f"/uploads/{Path(path).name}", "model_label": comfy.MODELS[key]["label"],
                  "checks": checks}
    s["history"].append({"role": "assistant", "content": f"[drew a draft image for the {key} model: {full}. "
                                                         f"Self-check: {' | '.join(checks)}. "
                                                         "Waiting for the user to approve it.]"})
    return bot_reply(chat_id, s, reply, draft=s["draft"])


STOP = {"the", "and", "with", "wearing", "for", "that", "this", "make", "create", "draw", "model",
        "original", "new", "some", "very", "its", "his", "her", "from", "into", "like", "style", "important"}


def _like_blocked(subject: str, blocked: list[str]) -> bool:
    """Same or nearly the same text as a request the image service already refused."""
    words = lambda t: {w for w in re.findall(r"[a-z]+", t.lower()) if len(w) > 2 and w not in STOP}  # noqa: E731
    new = words(subject)
    for b in blocked:
        old = words(b)
        if old and len(new & old) / len(old) >= 0.75:
            return True
    return False


def approve_draft(chat_id: str, s: dict, reply: str, forced: str | None, settings: dict | None = None):
    d = s.get("draft")
    if not d:
        return bot_reply(chat_id, s, "There's no image waiting for approval. Describe something or attach an image.")
    key = forced or d["model"]
    if (key == "high") != (d["model"] == "high"):
        # High needs a 4-view sheet, the others need one view: the image must be redrawn first
        need = "a 4-view turnaround sheet" if key == "high" else "a single view"
        return bot_reply(chat_id, s, f"{comfy.MODELS[key]['label']} needs {need}, but this image isn't one. "
                                     "Press 🔄 Regenerate and I'll redraw it in the right layout.")
    info = comfy.check(force=True)
    if not info["ok"]:  # keep the draft: the same image can be approved again once ComfyUI is up
        return bot_reply(chat_id, s, "⚠️ " + comfy.unreachable_message(info) +
                         "\n\nYour approved image is kept. Press ↻ Retry once ComfyUI is running: "
                         "no need to draw it again.", retry={"action": "approve", "label": "↻ Retry 3D build"})
    s["draft"] = None
    s["subject"] = d["subject"]
    s["last_image"] = d["path"]  # approved: from now on it's a normal input image
    s["history"].append({"role": "assistant", "content": "[the user approved the draft image]"})
    return start_job(chat_id, s, reply, d["path"], key, settings)


def start_job(chat_id: str, s: dict, reply: str, img: str, key: str, settings: dict | None,
              retry_of: str | None = None):
    """Runs in the background; the page polls /api/jobs/<id>."""
    settings = clean_settings(settings)
    settings.setdefault("seed", random.randint(0, 2**31))
    info = comfy.check(force=True)
    if not info["ok"]:
        # Remember exactly what to build, so ↻ Retry works without a new image (also after a restart).
        s["pending_job"] = {"image": img, "model": key, "settings": settings}
        return bot_reply(chat_id, s, reply + "\n\n⚠️ " + comfy.unreachable_message(info) +
                         "\n\nYour image is kept. Press ↻ Retry once ComfyUI is running.",
                         retry={"action": "retry", "label": "↻ Retry 3D build"})
    s["pending_job"] = None

    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"id": job_id, "status": "queued", "percent": 0, "label": "Waiting for the GPU…",
                    "model": comfy.MODELS[key]["label"], "model_key": key, "settings": settings,
                    "started": time.time(), "mesh_url": None, "error": None, "retry_of": retry_of}
    JOB_INPUTS[job_id] = img
    JOB_CHATS[job_id] = chat_id
    db.add_generation(JOBS[job_id], chat_id, img)
    threading.Thread(target=_worker, args=(job_id, key, img, settings, s, chat_id), daemon=True).start()
    return bot_reply(chat_id, s, reply, JOBS[job_id])


def _worker(job_id, key, img, settings, s, chat_id):
    j = JOBS[job_id]
    with GPU_LOCK:
        j.update(status="running", label="Starting…", started=time.time())
        db.update_generation(job_id, status="running")
        try:
            for ev in comfy.run(key, img, settings):
                if ev[0] == "progress":
                    j.update(percent=max(j["percent"], min(99, ev[1])), label=ev[2])
                else:
                    secs = round(time.time() - j["started"], 1)
                    j.update(status="done", percent=100, label="Done",
                             mesh_url="/outputs/" + Path(ev[1]).name, duration_sec=secs)
                    s["last_job"] = f"model={key}, settings={settings}"
                    s["last_output"] = {"glb": ev[1], "image": img, "model": key, "settings": settings,
                                        "subject": s.get("subject")}
                    db.update_generation(job_id, status="done", output_glb=ev[1], mesh_url=j["mesh_url"],
                                         duration_sec=secs)
                    db.save_state(chat_id, s)
        except Exception as e:
            j.update(status="error", error=str(e))
            db.update_generation(job_id, status="error", error=str(e),
                                 duration_sec=round(time.time() - j["started"], 1))


def retry_job(chat_id: str, s: dict, job_id: str | None, forced: str | None):
    """Build again from an image the user already has: a failed job's input, or the build that
    couldn't start because ComfyUI was down. Never draws a new image."""
    if job_id:
        g = JOBS.get(job_id) or {}
        rec = db.get_generation(job_id) or {}
        owner = JOB_CHATS.get(job_id) or rec.get("chat_id")
        if not (g or rec) or (owner and owner != chat_id):
            return bot_reply(chat_id, s, "I can't find that 3D build in this chat, so I can't retry it.")
        newer = next((k for k, v in JOBS.items() if v.get("retry_of") == job_id), None) or db.retried_by(job_id)
        if newer:  # a double click, or the card was already retried further down
            return bot_reply(chat_id, s, "That build was already retried: see the newer progress card below.")
        img = JOB_INPUTS.get(job_id) or rec.get("input_image")
        key = g.get("model_key") or rec.get("model")
        settings = g.get("settings") or rec.get("settings") or {}
        status_ = g.get("status") or rec.get("status")
        if status_ in ("queued", "running"):
            return bot_reply(chat_id, s, "That 3D build is still running.")
        if status_ == "done":
            return bot_reply(chat_id, s, "That 3D build already finished. Ask me to try again with a "
                                         "different seed if you want another version.")
    elif s.get("pending_job"):
        p = s["pending_job"]
        img, key, settings = p.get("image"), p.get("model"), p.get("settings") or {}
    elif s.get("draft"):  # ComfyUI was down when the draft was approved
        return approve_draft(chat_id, s, "Retrying with your approved image.", forced)
    else:
        return bot_reply(chat_id, s, "There's nothing waiting to be retried in this chat.")
    if not img or not Path(img).exists():
        return bot_reply(chat_id, s, "I can't find that image on disk anymore, so I can't retry it. "
                                     "Attach it again, or describe it and I'll draw a new one.")
    if key not in comfy.MODELS:
        key = "standard"
    s["last_image"] = img
    return start_job(chat_id, s, "Retrying the 3D build with the same image and settings.", img, key,
                     settings, retry_of=job_id)


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    retried = next((k for k, v in JOBS.items() if v.get("retry_of") == job_id), None)
    if job_id in JOBS:
        return JOBS[job_id] | {"retried_by": retried}
    g = db.get_generation(job_id)
    if not g:
        raise HTTPException(404)
    return {"id": job_id, "status": g["status"], "percent": 100 if g["status"] == "done" else 0,
            "label": "", "model": g.get("model_label", g["model"]), "settings": g.get("settings", {}),
            "mesh_url": g.get("mesh_url"), "error": g.get("error"), "duration_sec": g.get("duration_sec"),
            "retry_of": g.get("retry_of"), "retried_by": retried or db.retried_by(job_id)}


# ---------- GitHub push (human in the loop) ----------
def _public_push(p: dict | None) -> dict | None:
    """What the page may see: no local paths."""
    if not p:
        return None
    return {k: p[k] for k in ("id", "repo", "branch", "message", "warning")} | {
        "files": [{"path": f["path"], "size": f["size"]} for f in p["files"]]}


def prepare_push(chat_id: str, s: dict, repo: str | None = None, name: str | None = None,
                 message: str | None = None):
    """Vox prepares the push; nothing is sent until the user presses ✅ Push on the card."""
    if not github.connected():
        return bot_reply(chat_id, s, "GitHub isn't connected (or the sign-in expired). Open ⚙️ Settings "
                                     "to connect it, then ask me again.")
    out = s.get("last_output")
    if not out:
        return bot_reply(chat_id, s, "There's no finished 3D model in this chat yet. "
                                     "Make one first, then I can push it.")
    try:
        repos = [r["full_name"] for r in github.list_repos()]
    except github.GitHubError as e:
        return bot_reply(chat_id, s, f"⚠️ {e}")
    if not repos:
        return bot_reply(chat_id, s, "The GitHub App can't see any repos yet. Choose repos in ⚙️ Settings "
                                     "(Choose repos on GitHub), then try again.")
    slug = github.safe_name(name or out.get("subject") or "", fallback=f"model-{uuid.uuid4().hex[:4]}")
    files = []
    for local, ext in ((out.get("glb"), Path(out.get("glb") or "").suffix or ".glb"), (out.get("image"), ".png")):
        if local and Path(local).exists():
            files.append({"path": f"{github.ASSET_DIR}/{slug}/{slug}{ext}", "local": local,
                          "size": Path(local).stat().st_size})
    if not files:
        return bot_reply(chat_id, s, "I can't find the model files on disk anymore. Generate it again first.")
    big = [f for f in files if f["size"] > github.WARN_FILE]
    label = comfy.MODELS.get(out.get("model"), {}).get("label", out.get("model"))
    s["push"] = {"id": uuid.uuid4().hex[:10], "repo": next(r for r in (repo, userprofile.get()["last_repo"], repos[0]) if r in repos),
                 "branch": f"vox/{slug}-{uuid.uuid4().hex[:4]}", "files": files,
                 "message": (message or f"Add {slug.replace('-', ' ')} 3D model").strip()[:120],
                 "warning": ("Large file: GitHub warns above 50 MB and blocks above 100 MB." if big else None),
                 "details": f"Model: {label}. Settings: {out.get('settings')}. Prompt: {out.get('subject') or 'uploaded image'}."}
    return bot_reply(chat_id, s, "Here's what I'd push. Check it, then press ✅ Push. "
                                 "It goes to a new branch with a pull request, never straight to the main branch.",
                     push=s["push"])


@app.post("/api/github/push")
def github_push(body: dict = Body(...)):
    chat_id = str(body.get("session_id", ""))
    s = session(chat_id)
    p = s.get("push")
    if not p or p["id"] != body.get("push_id"):
        raise HTTPException(409, "This push is no longer waiting for approval.")
    if body.get("cancel"):
        s["push"] = None
        db.add_message(chat_id, {"role": "user", "text": "✕ Cancel push"})
        return bot_reply(chat_id, s, "Cancelled. Nothing was pushed.")
    repo = str(body.get("repo") or p["repo"])
    message = " ".join(str(body.get("message") or p["message"]).split())[:120] or p["message"]
    db.add_message(chat_id, {"role": "user", "text": f"✅ Push to {repo}"})
    s["history"].append({"role": "user", "content": f"[approved the push to {repo}]"})
    try:
        files = [(f["path"], Path(f["local"]).read_bytes()) for f in p["files"]]
        res = github.push(repo, p["branch"], files, message,
                          f"Made with 3D Mania by {llm.AGENT_NAME}.\n\n{p['details']}")
    except (github.GitHubError, OSError) as e:
        return bot_reply(chat_id, s, f"⚠️ Push failed: {e}")  # the card stays, so the user can retry
    s["push"] = None
    userprofile.update(last_repo=repo)  # next time the card suggests the same repo
    return bot_reply(chat_id, s, f"Pushed to **{repo}** on branch `{res['branch']}` and opened "
                                 f"pull request #{res['pr_number']}: {res['pr_url']}")


# ---------- profile + GitHub sign-in ----------
@app.get("/api/profile")
def get_profile():
    try:
        p = userprofile.get()
    except OSError as e:
        raise HTTPException(503, f"Couldn't read your profile ({userprofile.PROFILE}): {e}. "
                                 "It is left untouched; close any program locking it and reload.")
    return p | {"github_configured": github.configured(), "github_connected": github.connected(),
                "install_url": github.install_url(), "asset_dir": github.ASSET_DIR}


def _profile_error(e: userprofile.ProfileError):
    return HTTPException(422, {"message": "Please check your name.", "errors": e.errors})


@app.post("/api/profile")
def set_profile(body: dict = Body(...)):
    """Save the name. `setup_done: true` finishes onboarding (needs a name; GitHub stays optional).
    Any other keys are ignored."""
    try:
        userprofile.save(body, finish=body.get("setup_done") is True)
    except userprofile.ProfileError as e:
        raise _profile_error(e)
    except OSError as e:
        raise HTTPException(500, f"Couldn't write {userprofile.PROFILE}: {e}")
    return get_profile()


@app.post("/api/profile/validate")
def validate_profile(body: dict = Body(...)):
    """Checks the name without saving, so the rules live only on the server."""
    try:
        return {"ok": True, "values": userprofile.validate(body)}
    except userprofile.ProfileError as e:
        raise _profile_error(e)


@app.post("/api/github/device/start")
def github_start():
    try:
        return github.start_device()
    except (github.GitHubError, OSError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/github/device/poll")
def github_poll():
    try:
        return github.poll_device()
    except (github.GitHubError, OSError, ValueError) as e:
        return {"status": "error", "message": str(e)}


@app.get("/api/github/repos")
def github_repos(refresh: bool = False):
    try:
        return {"repos": github.list_repos(force=refresh), "install_url": github.install_url()}
    except github.GitHubError as e:
        raise HTTPException(400, str(e))


@app.post("/api/github/disconnect")
def github_disconnect():
    github.disconnect()
    return get_profile()


# ---------- history ----------
@app.get("/api/chats")
def chats():
    return db.list_chats() or []


@app.get("/api/chats/{chat_id}")
def chat_detail(chat_id: str):
    c = db.get_chat(chat_id)
    if not c:
        raise HTTPException(404)
    st = session(chat_id)
    return {"id": chat_id, "title": c.get("title"), "pending_draft": (st.get("draft") or {}).get("id"),
            "pending_push": (st.get("push") or {}).get("id"), "messages": [
        {k: m.get(k) for k in ("role", "text", "image_url", "job_id", "draft_id", "checks", "suggestions", "push",
                               "retry")} for m in c.get("messages", [])],
        "pending_retry": bool(st.get("pending_job") or st.get("draft"))}


@app.delete("/api/chats/{chat_id}")
def chat_delete(chat_id: str):
    db.delete_chat(chat_id)
    SESSIONS.pop(chat_id, None)
    return {"ok": True}


app.mount("/outputs", StaticFiles(directory=comfy.OUTPUT_DIR), name="outputs")
app.mount("/uploads", StaticFiles(directory=UPLOADS), name="uploads")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


if __name__ == "__main__":
    import uvicorn
    threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:7860")).start()
    uvicorn.run(app, host="127.0.0.1", port=7860)
