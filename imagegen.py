"""Text -> image for the 3D models, using OpenAI's image API.

The chat AI (llm.py) only describes WHAT to draw. This file wraps that description
in a fixed template, so every image is ready for 3D: one object, plain background,
even light, and for the "high" model a 4-view turnaround sheet.
"""
import base64
import os
import uuid
from pathlib import Path

from openai import BadRequestError, OpenAI

ROOT = Path(__file__).parent
DRAFTS = ROOT / "uploads"
DRAFTS.mkdir(exist_ok=True)

MODEL = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2")
QUALITY = os.getenv("OPENAI_IMAGE_QUALITY", "medium")  # low | medium | high

SINGLE = (
    "Studio product render of {subject}. Exactly one object, fully visible and centered, "
    "three-quarter front view, filling about 80% of the frame. Plain pure white background, "
    "soft even lighting, no cast shadows, no floor, no scenery, no text, no watermark, no other objects. "
    "Clean shapes and clear silhouette, sharp focus."
)
SHEET = (
    "Turnaround reference sheet of {subject}. Exactly 4 views side by side in ONE horizontal row, "
    "4 equal-width panels, left to right: front view, left side view, back view, right side view. "
    "Same object, same scale, same pose in every panel, all standing on the same baseline, orthographic, "
    "no perspective. Plain pure white background, soft even lighting, no shadows, no labels, no text, "
    "no borders between panels."
)


def available() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


def build_prompt(subject: str, model: str) -> str:
    return (SHEET if model == "high" else SINGLE).format(subject=subject.strip().rstrip("."))


def _client() -> OpenAI:
    return OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=180, max_retries=1)


def _save(resp) -> str:
    path = DRAFTS / f"draft_{uuid.uuid4().hex[:10]}.png"
    path.write_bytes(base64.b64decode(resp.data[0].b64_json))
    return str(path)


def _call(fn, model: str, **kw):
    """Ask for a transparent background for single images; retry without it if the model refuses."""
    kw.update(model=MODEL, quality=QUALITY, size="1536x1024" if model == "high" else "1024x1024")
    if model != "high":
        try:
            return fn(background="transparent", output_format="png", **kw)
        except BadRequestError as e:
            if is_blocked(e):
                raise  # a safety block: retrying without transparency would just be blocked again
    return fn(**kw)


def generate(subject: str, model: str) -> str:
    """New image from a description. Returns the local file path."""
    c = _client()
    return _save(_call(c.images.generate, model, prompt=build_prompt(subject, model)))


def edit(image_path: str, change: str, model: str) -> str:
    """Change an existing draft ("make it red") while keeping everything else the same."""
    c = _client()
    prompt = (f"Edit this image: {change.strip()}. Keep everything else the same. "
              + ("Keep the 4-view turnaround layout (front, left, back, right) on a plain white background."
                 if model == "high" else
                 "Keep one centered object on a plain white background with even lighting and no shadows."))
    image = (Path(image_path).name, Path(image_path).read_bytes(), "image/png")
    return _save(_call(c.images.edit, model, image=image, prompt=prompt))


def is_blocked(e: Exception) -> bool:
    """True when OpenAI's safety system refused the request (not a technical failure)."""
    text = f"{getattr(e, 'code', '')} {e}".lower()
    return any(w in text for w in ("moderation_blocked", "safety system", "content_policy", "safety_violation"))


def describe_error(e: Exception) -> str:
    """One short, human sentence for technical failures."""
    code = getattr(e, "status_code", None)
    text = str(e).lower()
    if code == 401:
        return "The OpenAI API key is wrong or missing."
    if code == 403 and "verif" in text:
        return "Your OpenAI organization must be verified before it can use the image model."
    if code == 429:
        return ("The OpenAI account is out of credit." if "quota" in text or "billing" in text
                else "Too many image requests right now. Wait a minute and try again.")
    if "timed out" in text or "timeout" in text:
        return "The image service took too long to answer. Try again."
    return "The image service failed. Try again in a moment."
