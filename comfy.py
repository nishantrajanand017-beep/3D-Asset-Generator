"""Talks to ComfyUI: fills a workflow template, runs it, downloads the 3D file."""
import copy
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests
import websocket
from PIL import Image

COMFY_URL = os.getenv("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")  # what the user configured
# Comfy Desktop starts ComfyUI on the next free port when 8188 is taken (8189, 8190...), and some
# installs use 8000. When the configured URL is local and nothing answers there, look on these too.
AUTODETECT = os.getenv("COMFY_AUTODETECT", "1").lower() not in ("0", "false", "no", "off")
FALLBACK_PORTS = (8188, 8189, 8190, 8191, 8000)
ROOT = Path(__file__).parent
WORKFLOW_DIR = ROOT / "workflows"
OUTPUT_DIR = ROOT / "outputs"
OUTPUT_DIR.mkdir(exist_ok=True)

# The 3 models the user can pick from.
MODELS = {
    "fast": {
        "file": "fast.json",
        "label": "Fast (Hunyuan3D, shape only)",
        "about": "Hunyuan3D v2. One image in, untextured mesh out. Quickest.",
        "short": "Shape only. Quickest.",
    },
    "standard": {
        "file": "standard.json",
        "label": "Standard (Pixal3D + TRELLIS2, textured)",
        "about": "One image in, textured game-style mesh out. Best default.",
        "short": "Textured. Good all-rounder.",
    },
    "high": {
        "file": "high.json",
        "label": "High detail (multi-view turnaround sheet)",
        "about": "Needs a turnaround sheet: 4 views side by side "
                 "(front, left, back, right). Highest quality.",
        "short": "4-view sheet. Most detail.",
    },
}

MESH_EXTS = (".glb", ".gltf", ".obj", ".fbx", ".ply", ".stl")
SAVE_NODES = ("SaveGLB", "Save3DAdvanced", "Save3D")


class ComfyError(RuntimeError):
    pass


_active = {"url": COMFY_URL}          # where ComfyUI was last found
_last = {"at": 0.0, "info": None}     # short cache so one request doesn't probe five times


def base() -> str:
    """The URL every request goes to: the configured one, or the port ComfyUI was found on."""
    return _active["url"]


def _probe(url: str, timeout: float = 3) -> tuple[bool, str, str | None]:
    """(is ComfyUI, why not, ComfyUI version)."""
    try:
        r = requests.get(f"{url}/system_stats", timeout=timeout)
    except requests.ConnectTimeout:
        return False, "the connection timed out", None
    except requests.ReadTimeout:
        return False, "something is listening but did not answer within 3 s (ComfyUI still starting, or busy?)", None
    except requests.ConnectionError:
        return False, "nothing is listening there (connection refused)", None
    except requests.RequestException as e:
        return False, f"request failed: {e}", None
    if not r.ok:
        return False, f"it answered HTTP {r.status_code}, so it isn't ComfyUI (or a very old version)", None
    try:
        d = r.json()
    except ValueError:
        return False, "it answered, but not like ComfyUI does (another program is using that port?)", None
    if not isinstance(d, dict) or "system" not in d:
        return False, "it answered, but not like ComfyUI does (another program is using that port?)", None
    return True, "", (d.get("system") or {}).get("comfyui_version")


def _candidates() -> list[str]:
    urls = [COMFY_URL]
    host = urlparse(COMFY_URL).hostname or ""
    if AUTODETECT and host in ("127.0.0.1", "localhost", "::1"):
        scheme = urlparse(COMFY_URL).scheme or "http"
        urls += [f"{scheme}://127.0.0.1:{p}" for p in FALLBACK_PORTS]
    if _active["url"] not in urls:
        urls.insert(1, _active["url"])
    return list(dict.fromkeys(urls))


def check(force: bool = False) -> dict:
    """Is ComfyUI running, and where? Result:
    {ok, url (where it runs or was expected), configured_url, autodetected, reason, version, tried}"""
    if not force and _last["info"] and time.time() - _last["at"] < 3:
        return _last["info"]
    first_reason, tried = "", []
    for url in _candidates():
        ok, reason, version = _probe(url)
        tried.append(url)
        if ok:
            if url != _active["url"]:
                print(f"[comfy] ComfyUI found at {url}" + ("" if url == COMFY_URL else
                      f" (COMFY_URL says {COMFY_URL}; set COMFY_URL={url} in .env to skip the search)"))
            _active["url"] = url
            info = {"ok": True, "url": url, "configured_url": COMFY_URL, "autodetected": url != COMFY_URL,
                    "reason": "", "version": version, "tried": tried}
            break
        if url == COMFY_URL:
            first_reason = reason
    else:
        info = {"ok": False, "url": COMFY_URL, "configured_url": COMFY_URL, "autodetected": False,
                "reason": first_reason or "not reachable", "version": None, "tried": tried}
    _last.update(at=time.time(), info=info)
    return info


def is_running() -> bool:
    return check()["ok"]


def unreachable_message(info: dict | None = None) -> str:
    """What to tell the user, with what to start and where to look."""
    info = info or check(force=True)
    others = [u for u in info.get("tried", []) if u != info["configured_url"]]
    also = f" I also looked on {', '.join(u.rsplit(':', 1)[-1] for u in others)}." if others else ""
    return (f"ComfyUI isn't running at {info['configured_url']}: {info['reason']}.{also}\n"
            "To fix it: start ComfyUI (double-click start.bat, or open Comfy Desktop and start your "
            "install), wait until its window says \"To see the GUI go to: http://127.0.0.1:<port>\", and "
            "if that port isn't the one above, set COMFY_URL to it in .env and restart 3D Mania.")


def _offline_error(e: Exception) -> "ComfyError":
    return ComfyError(f"Lost the connection to ComfyUI at {base()} ({type(e).__name__}). "
                      "Make sure ComfyUI is running, then press ↻ Retry: your image is kept.")


def upload_image(path: str) -> str:
    """Upload a local image to ComfyUI's input folder; returns the name to use in LoadImage."""
    if not Path(path).exists():
        raise ComfyError(f"The input image is missing on disk: {Path(path).name}")
    name = f"3dmania_{uuid.uuid4().hex[:8]}{Path(path).suffix or '.png'}"
    with open(path, "rb") as f:
        r = requests.post(f"{base()}/upload/image",
                          files={"image": (name, f)}, data={"overwrite": "true"}, timeout=60)
    if not r.ok:
        raise ComfyError(f"ComfyUI refused the image upload (HTTP {r.status_code}): {r.text[:300]}")
    d = r.json()
    return f"{d['subfolder']}/{d['name']}" if d.get("subfolder") else d["name"]


def _rejection(r: requests.Response) -> str:
    """ComfyUI's /prompt error, including the case where node_errors is empty
    (for example a node type that isn't installed)."""
    try:
        body = r.json()
    except ValueError:
        return r.text[:1500] or f"HTTP {r.status_code}"
    errs = []
    for e in (body.get("node_errors") or {}).values():
        for x in e.get("errors", []):
            errs.append(f"{e.get('class_type')}: {x.get('message', '')} {x.get('details', '')}".strip())
    top = body.get("error") or {}
    if isinstance(top, dict) and (top.get("message") or top.get("details")):
        errs.insert(0, f"{top.get('message', '')} {top.get('details', '')}".strip())
    return "\n- ".join(errs) or json.dumps(body)[:1500]


def build_workflow(model: str, image_name: str, image_path: str, settings: dict, job_id: str) -> dict:
    """Load the API-format template and write our values into the right nodes."""
    wf = json.loads((WORKFLOW_DIR / MODELS[model]["file"]).read_text(encoding="utf-8"))
    wf = copy.deepcopy(wf)

    seed = settings.get("seed")
    face_count = settings.get("face_count")
    texture_size = settings.get("texture_size")
    remove_bg = settings.get("remove_background")

    crop_nodes = []
    for node in wf.values():
        ct, inp, title = node["class_type"], node["inputs"], node.get("_meta", {}).get("title", "")
        if ct == "LoadImage":
            inp["image"] = image_name
        elif ct == "KSampler" and seed is not None:
            inp["seed"] = int(seed)
        elif ct == "Trellis2UpsampleStage" and settings.get("detail"):
            inp["target_resolution"] = int(settings["detail"])
        elif ct == "DecimateMesh" and face_count:
            inp["target_face_count"] = int(face_count)
        elif ct == "PrimitiveInt" and title == "Texture Resolution" and texture_size:
            inp["value"] = int(texture_size)
        elif ct == "ComfySwitchNode" and "remove background" in title.lower() and remove_bg is not None:
            inp["switch"] = bool(remove_bg)
        elif ct in SAVE_NODES:
            inp["filename_prefix"] = f"3dmania/{job_id}"
        elif ct == "ImageCropV2":
            crop_nodes.append(inp)

    # High-detail model: split the turnaround sheet into equal columns
    # (template order left->right is front, left, back, right).
    if crop_nodes:
        w, h = Image.open(image_path).size
        crop_nodes.sort(key=lambda i: i["crop_region"]["x"])
        col = w // len(crop_nodes)
        for i, inp in enumerate(crop_nodes):
            inp["crop_region"] = {"x": i * col, "y": 0, "width": col, "height": h}
    return wf


def run(model: str, image_path: str, settings: dict):
    """Generator: yields ("progress", percent, text) and finally ("done", local_mesh_path)."""
    job_id = uuid.uuid4().hex[:10]
    client_id = uuid.uuid4().hex
    info = check(force=True)
    if not info["ok"]:
        raise ComfyError(unreachable_message(info))
    url = base()
    try:
        image_name = upload_image(image_path)
        wf = build_workflow(model, image_name, image_path, settings, job_id)
        ws = websocket.create_connection(f"{url.replace('http', 'ws', 1)}/ws?clientId={client_id}", timeout=30)
    except FileNotFoundError as e:
        raise ComfyError(f"Workflow or image file missing: {e}")
    except (requests.ConnectionError, requests.Timeout, ConnectionError, OSError,
            websocket.WebSocketException) as e:
        raise _offline_error(e)
    try:
        r = requests.post(f"{url}/prompt", json={"prompt": wf, "client_id": client_id}, timeout=60)
    except requests.RequestException as e:
        ws.close()
        raise _offline_error(e)
    if not r.ok:
        ws.close()
        raise ComfyError("ComfyUI rejected the workflow (missing model files or custom nodes?):\n- "
                         + _rejection(r))
    prompt_id = r.json()["prompt_id"]

    total = len(wf)
    done_nodes: set[str] = set()
    yield ("progress", 0, "Queued in ComfyUI…")
    try:
        while True:
            try:
                msg = ws.recv()
            except websocket.WebSocketTimeoutException:
                if _finished(prompt_id):
                    break
                continue
            except (ConnectionError, OSError, websocket.WebSocketConnectionClosedException):
                raise ComfyError("ComfyUI stopped in the middle of the generation (it probably ran out of "
                                 "GPU/RAM memory). Restart ComfyUI, then press ↻ Retry, or ask for lower "
                                 "settings: smaller texture, fewer faces or detail 1024.")
            if not isinstance(msg, str):
                continue  # binary preview images
            m = json.loads(msg)
            t, d = m.get("type"), m.get("data", {})
            if d.get("prompt_id") not in (None, prompt_id):
                continue
            if t == "execution_cached":
                done_nodes.update(d.get("nodes", []))
            elif t == "executing":
                if d.get("node") is None:
                    break
                done_nodes.add(d["node"])
                title = wf.get(d["node"], {}).get("_meta", {}).get("title", d["node"])
                yield ("progress", int(100 * len(done_nodes) / total), f"Running: {title}")
            elif t == "progress":
                title = wf.get(d.get("node"), {}).get("_meta", {}).get("title", "")
                frac = (d.get("value") or 0) / max(1, d.get("max") or 1)
                yield ("progress", int(100 * (max(0, len(done_nodes) - 1) + frac) / total),
                       f"Running: {title} (step {d.get('value')}/{d.get('max')})")
            elif t == "execution_error":
                raise ComfyError(f"{d.get('node_type')}: {d.get('exception_message', '').strip()}")
            elif t == "execution_success":
                break
    finally:
        ws.close()

    yield ("done", _download_mesh(prompt_id, wf))


def _finished(prompt_id: str) -> bool:
    try:
        return prompt_id in requests.get(f"{base()}/history/{prompt_id}", timeout=10).json()
    except requests.RequestException:
        return False


def _history(prompt_id: str, wait: float = 60) -> dict:
    """ComfyUI can report "finished" a moment before it writes the job's history
    (more likely when another job is queued), so ask again for up to `wait` seconds."""
    deadline = time.time() + wait
    while True:
        try:
            hist = requests.get(f"{base()}/history/{prompt_id}", timeout=30).json()
        except (requests.RequestException, ValueError):
            hist = {}
        if prompt_id in hist:
            return hist[prompt_id]
        if time.time() > deadline:
            raise ComfyError("ComfyUI finished, but its result for this job never appeared in its history. "
                             "Look in ComfyUI's output/3dmania folder for the file.")
        time.sleep(1)


def _download_mesh(prompt_id: str, wf: dict) -> str:
    hist = _history(prompt_id)
    status = hist.get("status", {})
    if status.get("status_str") == "error":
        raise ComfyError(f"ComfyUI reported an error: {json.dumps(status.get('messages', []))[:1500]}")

    candidates = []
    for node_id, out in hist.get("outputs", {}).items():
        is_save = wf.get(node_id, {}).get("class_type") in SAVE_NODES
        for items in out.values():
            if not isinstance(items, list):
                continue
            for it in items:
                if isinstance(it, dict) and str(it.get("filename", "")).lower().endswith(MESH_EXTS):
                    candidates.append((is_save, it.get("type") == "output", it))
    if not candidates:
        raise ComfyError("The workflow finished but produced no 3D file.")
    candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
    it = candidates[0][2]

    try:
        r = requests.get(f"{base()}/view", params={
            "filename": it["filename"], "subfolder": it.get("subfolder", ""), "type": it.get("type", "output")},
            timeout=300)
    except requests.RequestException as e:
        raise ComfyError(f"The model was made, but downloading it from ComfyUI failed ({e}). "
                         f"It is in ComfyUI's output folder: {it.get('subfolder', '')}/{it['filename']}")
    if not r.ok or not r.content:
        raise ComfyError(f"Downloading {it['filename']} from ComfyUI failed (HTTP {r.status_code}).")
    name = Path(it["filename"]).name  # never let a server-supplied name escape the outputs folder
    if name.lower().endswith(".glb") and r.content[:4] != b"glTF":
        raise ComfyError(f"ComfyUI returned {name}, but it isn't a valid .glb file.")
    dest = OUTPUT_DIR / f"{prompt_id[:8]}_{name}"
    dest.write_bytes(r.content)
    return str(dest)
