<!-- Author: Nishant Raj Anand -->
<div align="center">

# 3D Mania

**Turn a picture or a short description into a 3D model, by chatting with an AI agent.**

3D Mania is a local web app that runs 3D generation on your own GPU through ComfyUI.
Its chat agent, **Vox**, works out what you want, draws an image for you to approve when you don't have one,
then builds a `.glb` model you can rotate, download or push to GitHub.

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688?logo=fastapi&logoColor=white)
![ComfyUI](https://img.shields.io/badge/ComfyUI-3D%20workflows-6b4bb8)
![MongoDB](https://img.shields.io/badge/MongoDB-chat%20history-47A248?logo=mongodb&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)

<img src="docs/media/demo.gif" alt="3D Mania demo: attach an image, watch the progress, get a rotating 3D model" width="820">

<sub>Full-quality video: <a href="docs/media/demo.mp4">docs/media/demo.mp4</a> (the waiting part is sped up)</sub>

</div>

---

## Table of Contents

1. [About the Project](#about-the-project)
2. [Features](#features)
3. [Screenshots](#screenshots)
4. [Tech Stack](#tech-stack)
5. [Project Architecture](#project-architecture)
6. [Project Folder Structure](#project-folder-structure)
7. [Prerequisites](#prerequisites)
8. [Installation and Setup](#installation-and-setup)
9. [Environment Variables](#environment-variables)
10. [Running the Project](#running-the-project)
11. [How to Use](#how-to-use)
12. [API Reference](#api-reference)
13. [Troubleshooting](#troubleshooting)
14. [Future Scope](#future-scope)
15. [Contributing](#contributing)
16. [License](#license)
17. [Acknowledgements](#acknowledgements)

---

## About the Project

Image-to-3D models are powerful, but using them directly means building ComfyUI node graphs, finding the right
settings and preparing input images by hand. 3D Mania puts a chat window in front of that work.

**What it does**

- You describe an object (*"a low-poly treasure chest for a mobile game"*) or attach an image.
- The AI agent turns your words into a small, validated decision: which generation model to use and which
  settings to change (seed, polygon count, texture size, detail, background removal).
- If you have no image, the agent asks a few short questions, draws one with OpenAI's image API, checks the
  drawing itself, and waits for your approval.
- The approved image is sent to **ComfyUI**, which runs one of three 3D workflows on your GPU.
- The finished `.glb` appears in the chat in an interactive 3D viewer.

**How the AI generation works**

The language model never edits ComfyUI graphs. It only returns a JSON decision such as
`{"action": "generate", "model": "standard", "settings": {"face_count": 20000}}`. The backend validates every value
(`clean_settings` in `app.py`) and writes it into fixed workflow templates (`workflows/*.json`). This keeps the
generation predictable even when the AI makes mistakes.

**The role of ComfyUI**

ComfyUI is the 3D engine. 3D Mania talks to it through its HTTP and WebSocket API:

1. upload the image (`/upload/image`),
2. queue the filled-in workflow (`/prompt`),
3. follow live progress over `/ws`,
4. read the result from `/history` and download the mesh through `/view`.

ComfyUI runs separately from 3D Mania, either started by `start.bat` or by Comfy Desktop. 3D Mania finds it
automatically on the usual local ports.

---

## Features

### AI-powered 3D generation

- **Image to 3D**: attach an image (＋ button, drag and drop, or paste) and get a `.glb` model.
- **Text to 3D**: describe the object; Vox draws an image first, and nothing is built until you approve it.
- **Live progress**: a progress card shows the percentage, the current ComfyUI step and the elapsed time.
  A small Snake game plays itself while you wait and can be taken over with the arrow keys.
- **3D viewer in the chat**: rotate and zoom the result (Google `<model-viewer>`), download the `.glb`,
  or use the one-click **Try again** (new seed) and **Low poly** buttons.
- **One job at a time**: a GPU lock stops two builds from competing for video memory.
- **Retry after failures**: if ComfyUI was not running or a build failed, the approved image is kept and a
  **Retry** button rebuilds it with the same settings. A build interrupted by an app restart is marked as failed
  instead of staying stuck.

### Generation workflows

| Model | Pipeline (ComfyUI workflow) | Input | Output |
|---|---|---|---|
| **Fast** | Hunyuan3D v2 (`workflows/fast.json`) | 1 image | Untextured mesh, quickest |
| **Standard** | Pixal3D + TRELLIS 2 (`workflows/standard.json`) | 1 image | Textured mesh, good all-rounder |
| **High detail** | Pixal3D multi-view + TRELLIS 2 (`workflows/high.json`) | A 4-view turnaround sheet (front, left, back, right) | Most detailed textured mesh |

Each chat remembers its chosen model (Fast by default). Settings the agent can adjust:

| Setting | Values | Used by |
|---|---|---|
| `seed` | any integer | all |
| `face_count` | 1,000 – 2,000,000 (workflow default 700,000) | Standard, High |
| `texture_size` | 1024, 2048, 4096 (default 4096) | Standard, High |
| `detail` | 1024, 1280, 1536 (default 1024) | Standard, High |
| `remove_background` | true / false (default true) | Standard |

For **High detail**, the sheet is cut into four equal columns automatically before it goes into the workflow.

### AI chat (Vox)

- Works with any of **OpenAI, Google Gemini, NVIDIA (Nemotron), xAI Grok and OpenRouter** through their
  OpenAI-compatible APIs. Providers and models are tried in order; if one is rate-limited or busy, the next is used.
- **Asks before it draws**: up to three short questions about style, colours and key features, with clickable quick
  answers. Saying "just make it" skips the questions.
- **Self-checking drafts**: each drawn image is checked by a vision model against the rules for the selected 3D model
  (one object, fully visible, plain background, four matching views for High). A failing image is redrawn with a fix,
  up to `SELF_CHECK_RETRIES` extra times, and the check results are shown with the draft.
- **Human approval**: under each draft you can **Use this**, **Regenerate**, or ask for a change ("make it red"),
  which edits the existing drawing.
- **Guardrails**: unclear or off-topic messages get a short reply and suggestions. Requests for copyrighted
  characters (including lookalikes), real people, gore or sexual content are refused with a one-line reason.
  Requests already blocked by the image service are not retried.
- **Simple mode**: without any chat API key, an attached image is turned into a model with default settings.
  `start_no_ai.bat` starts the app in this mode on purpose.

### GitHub integration (optional)

- Sign in with a **GitHub App** using the **device flow**: you type a short code on github.com. No password or
  client secret is stored by the app.
- The access token is kept in the operating system's password store through `keyring`
  (Windows Credential Manager on Windows), never in `.env`, MongoDB or a project file.
- Ask Vox to "push it to my repo", or use the push button under a model. A card shows the repository, branch,
  files and commit message; nothing is sent until you press **Push**.
- Each push creates **one commit on a new `vox/...` branch and opens a pull request**. It never writes to the default
  branch. Files go under `GITHUB_ASSET_DIR` (default `assets/3d-mania/`), only in repositories you allowed when
  installing the app. Files over 100 MB are refused (GitHub's limit), and files over 50 MB show a warning.

### Profile and onboarding

- First launch shows a two-step setup: **your name** (required), then **GitHub** (optional).
- Both can be changed later from **Settings** or from your name at the bottom of the sidebar.
- The profile is stored locally in `data/profile.json`, separate from the chat history.
- Profiles from an earlier version that held more fields (email, organization, role, interests, experience) are
  cleaned automatically; the original file is kept once as `data/profile.backup-v2.json`.

### Chat history and status

- Chats, messages and generation records are stored in **MongoDB** and listed in the sidebar; old chats and their
  models can be reopened or deleted.
- If MongoDB is not running, the app still works, but chats are kept in memory only. The sidebar and the affected
  messages say that they were not saved.
- Status dots in the header show ComfyUI, the AI chat, image drawing and GitHub. Hovering a red ComfyUI dot explains
  why it could not be reached.

---

## Screenshots

> These screenshots and the demo were recorded with an earlier version of the interface. The current version has
> the same layout and flow, with Vox branding and the profile/settings dialog added.

| Start screen | Image attached |
|---|---|
| ![Start screen](docs/images/01-home.png) | ![Image attached in the message box](docs/images/03-attach.png) |
| **Generating (progress and Snake)** | **Result: interactive 3D model** |
| ![Progress card with percentage and Snake](docs/images/04-progress.png) | ![Finished 3D model in the chat](docs/images/05-result.png) |

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Frontend** | One page, `static/index.html`: HTML, CSS and vanilla JavaScript (no build step). 3D viewing with [`<model-viewer>`](https://modelviewer.dev/) 3.5.0, loaded from the jsDelivr CDN |
| **Backend** | Python, [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), `python-multipart` (uploads), `python-dotenv` (configuration) |
| **AI chat** | `openai` Python SDK against OpenAI-compatible endpoints: OpenAI, Google Gemini, NVIDIA NIM (Nemotron), xAI Grok, OpenRouter |
| **Image drawing** | OpenAI Images API (default model `gpt-image-2`) |
| **3D generation** | [ComfyUI](https://github.com/comfyanonymous/ComfyUI) with built-in Hunyuan3D v2, TRELLIS 2, Pixal3D, MoGe and BiRefNet nodes; `requests` + `websocket-client` for its API; Pillow for image handling |
| **Database** | [MongoDB](https://www.mongodb.com/) via `pymongo` (database `3dmania`, collections `chats` and `generations`) |
| **GitHub** | GitHub App with device-flow sign-in and the GitHub REST API (`requests`); `keyring` for token storage |
| **Launch scripts** | Windows batch files (`start.bat`, `start_no_ai.bat`) |

---

## Project Architecture

```mermaid
flowchart LR
    U([User]) --> P["Browser page<br/>static/index.html"]
    P -- "POST /api/chat<br/>GET /api/jobs/{id} (polling)" --> A["FastAPI server<br/>app.py :7860"]
    A -- "decide / check image" --> L["llm.py<br/>OpenAI · Gemini · NVIDIA · Grok · OpenRouter"]
    A -- "draw / edit draft" --> I["imagegen.py<br/>OpenAI Images API"]
    A -- "background job<br/>(one at a time)" --> C["comfy.py"]
    C -- "upload · /prompt · /ws progress<br/>/history · /view" --> Q[("ComfyUI<br/>local GPU")]
    A <-- "chats · generations" --> M[("MongoDB")]
    A <-- "name · GitHub login" --> F[("data/profile.json")]
    A -- "device flow · repos · branch + PR" --> G["github.py<br/>GitHub REST API"]
    G <-- "token" --> K[("OS password store<br/>keyring")]
```

**Request flow for one message**

1. The page sends the text and any image to `POST /api/chat` (form data).
2. `app.py` builds a short context (draft waiting, previous image, GitHub status, and so on) and asks `llm.py` for a
   JSON decision: `chat`, `make_image`, `edit_image`, `approve`, `generate` or `push_github`.
3. For `make_image`/`edit_image`, `imagegen.py` draws the image and `llm.py` checks it. The draft is shown for approval.
4. For `generate`/`approve`, `app.py` validates the settings and starts a background thread that holds the GPU lock.
5. `comfy.py` uploads the image, fills the workflow template, queues it and reports progress from ComfyUI's WebSocket.
   The finished mesh is downloaded into `outputs/`.
6. The page polls `GET /api/jobs/{id}` about once a second and shows the model in `<model-viewer>` when it is done.
7. Messages and generation records are written to MongoDB when it is available.

---

## Project Folder Structure

```
3D Mania/
├── app.py              FastAPI server: chat endpoint, agent loop, background 3D jobs, retry, GitHub push, history API
├── llm.py              Chat "brain" (Vox): provider fallback, JSON decisions, image self-check, guardrail prompts
├── imagegen.py         Text → draft image with OpenAI, using 3D-ready prompt templates (single object or 4-view sheet)
├── comfy.py            ComfyUI client: autodetect, upload, fill workflow, run with live progress, download mesh
├── db.py               MongoDB storage for chats and generations, with connection status
├── github.py           GitHub App device-flow sign-in, allowed repositories, push to a new branch + pull request
├── userprofile.py      Local profile (name, GitHub login) in data/profile.json; GitHub token via keyring
├── static/
│   ├── index.html      The complete UI: chat, onboarding, settings, progress card, 3D viewer, Snake
│   └── vox.png         Vox avatar
├── workflows/
│   ├── fast.json       Hunyuan3D v2 workflow (ComfyUI API format)
│   ├── standard.json   Pixal3D + TRELLIS 2 textured workflow
│   └── high.json       Multi-view (turnaround sheet) workflow
├── docs/
│   ├── images/         Screenshots used in this README
│   └── media/          Demo GIF and video
├── start.bat           Windows launcher: starts ComfyUI if needed, then 3D Mania
├── start_no_ai.bat     Same launcher with the AI chat switched off
├── requirements.txt    Python dependencies
├── .env.example        Configuration template (copy to .env)
└── .gitignore
```

Folders created at runtime (ignored by Git): `uploads/` (attached and drawn images), `outputs/` (generated meshes),
`data/` (local profile).

---

## Prerequisites

| Requirement | Notes |
|---|---|
| **Windows** | The launch scripts are Windows batch files. The Python code itself is not Windows-specific, but only Windows is documented and tested here. |
| **NVIDIA GPU** | Needed by the ComfyUI 3D workflows. The project was built and tested on an 8 GB card; Standard and High detail at high settings can run out of memory on 8 GB. |
| **Python 3.12 or newer** | Used for the 3D Mania server in its own virtual environment. |
| **ComfyUI** | A recent version that includes the Hunyuan3D, TRELLIS 2, Pixal3D, MoGe and background-removal nodes (developed against ComfyUI 0.37.x). [Comfy Desktop](https://www.comfy.org/download) or a manual install both work. No custom nodes are required. |
| **ComfyUI model files** | See the table below. |
| **MongoDB Community Server** | Optional. Without it chats are not kept after a restart. |
| **Git** | Optional, only for cloning the repository. |
| **Internet access** | For the AI chat and image APIs, GitHub, and the `<model-viewer>` script (loaded from a CDN). 3D generation itself runs locally. |
| **API keys** | Optional. At least one chat provider key enables the AI chat; an OpenAI key enables image drawing. |

### ComfyUI model files

Place these files in the listed folders under ComfyUI's `models` directory. The file names must match the
workflows exactly. They are published on Hugging Face (for example on the
[Comfy-Org pages](https://huggingface.co/Comfy-Org)).

| File | Folder | Used by |
|---|---|---|
| `hunyuan3d-dit-v2_fp16.safetensors` | `checkpoints` | Fast |
| `trellis_2_int8_convrot.safetensors` | `diffusion_models` | Standard |
| `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `diffusion_models` | Standard |
| `pixal3d_multiview_int8_convrot.safetensors` | `diffusion_models` | High detail |
| `trellis_2_shape_vae_bf16.safetensors` | `vae` | Standard, High detail |
| `trellis_2_texture_vae_bf16.safetensors` | `vae` | Standard, High detail |
| `dino_v3_L_naf_fp32.safetensors` | `clip_vision` | Standard, High detail |
| `moge_2_vitl_normal_fp16.safetensors` | `geometry_estimation` | Standard |
| `birefnet.safetensors` | `background_removal` | Standard, High detail |

If a file is missing, ComfyUI rejects the workflow and 3D Mania shows which model it could not find.

---

## Installation and Setup

All commands are for **PowerShell** in the project folder.

### 1. Get the code

```powershell
git clone https://github.com/OMTECH070/3D-Mania.git
cd 3D-Mania
```

Or download the repository as a ZIP from GitHub and extract it.

### 2. Create the virtual environment and install dependencies

The launch scripts expect the environment in a folder named `.venv` inside the project.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

To activate it in your shell (optional, the scripts call `.venv\Scripts\python.exe` directly):

```powershell
.\.venv\Scripts\Activate.ps1
```

### 3. Configure environment variables

```powershell
copy .env.example .env
```

Open `.env` and add at least one chat provider key (see [Environment Variables](#environment-variables)).
The app also runs without any key, in simple mode.

### 4. Configure ComfyUI

1. Install ComfyUI and put the [model files](#comfyui-model-files) in its `models` folder.
2. Tell 3D Mania where ComfyUI listens with `COMFY_URL` in `.env` (default `http://127.0.0.1:8188`).
   If the URL is local and nothing answers there, ports 8188–8191 and 8000 are also checked.
3. If you want `start.bat` to start ComfyUI for you, set `COMFY_DIR` at the top of `start.bat` to the folder that
   contains ComfyUI's `main.py` (the default is `C:\ComfyUI\Comfy\ComfyUI`). If you use Comfy Desktop, just start it
   yourself; `start.bat` detects it and does not start a second copy.

### 5. (Optional) Start MongoDB

Install MongoDB Community Server as a Windows service, or start it with:

```powershell
net start MongoDB
```

### 6. (Optional) Create a GitHub App

Only needed for pushing models to GitHub. Do this once:

1. GitHub → **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Give it any name and set the **Homepage URL** to `http://127.0.0.1:7860`.
3. Tick **Enable Device Flow** and untick **Webhook → Active**.
4. Untick **Expire user authorization tokens**. Refreshing expiring tokens needs a client secret, which a local app
   cannot keep safe; with expiry on you would have to reconnect regularly.
5. **Repository permissions**: *Contents* → Read and write, *Pull requests* → Read and write.
6. **Where can this app be installed?** → Only on this account. Create the app.
7. Copy the **Client ID** into `.env` as `GITHUB_CLIENT_ID`, and the app's URL name (the last part of
   `github.com/apps/<name>`) as `GITHUB_APP_SLUG`. Restart 3D Mania.

### 7. Start the application

```powershell
.\start.bat
```

See [Running the Project](#running-the-project) for other ways to start it.

---

## Environment Variables

`app.py` loads `.env` from the project folder at startup. All variables are optional.

### AI chat

| Variable | Default | Description |
|---|---|---|
| `LLM_PROVIDERS` | `openai,gemini,nvidia,grok,openrouter` | Order in which chat providers are tried. Providers without a key are skipped. `none` turns the AI chat off. |
| `OPENAI_API_KEY` | – | OpenAI key. Used for image drawing and, when `openai` is in `LLM_PROVIDERS`, for the chat. |
| `GEMINI_API_KEY` | – | Google Gemini key (can see images). |
| `NVIDIA_API_KEY` | – | NVIDIA NIM key (Nemotron, text only). |
| `GROK_API_KEY` | – | xAI Grok key. |
| `OPENROUTER_API_KEY` | – | OpenRouter key. |
| `OPENAI_MODEL`, `GEMINI_MODEL`, `NVIDIA_MODEL`, `GROK_MODEL`, `OPENROUTER_MODEL` | built-in lists in `llm.py` | Override a provider's model list (comma-separated, tried in order). |

### Image drawing

| Variable | Default | Description |
|---|---|---|
| `OPENAI_IMAGE_MODEL` | `gpt-image-2` | OpenAI image model used for drafts. |
| `OPENAI_IMAGE_QUALITY` | `medium` | `low`, `medium` or `high`. |
| `SELF_CHECK_RETRIES` | `2` | Extra redraws allowed when a draft fails the agent's own check. |

### ComfyUI

| Variable | Default | Description |
|---|---|---|
| `COMFY_URL` | `http://127.0.0.1:8188` | Address of the ComfyUI server. |
| `COMFY_AUTODETECT` | `1` | When `COMFY_URL` is local and does not answer, also try ports 8188–8191 and 8000. `0`, `false`, `no` or `off` disables it. |

### Database

| Variable | Default | Description |
|---|---|---|
| `MONGO_URL` | `mongodb://127.0.0.1:27017` | MongoDB connection string. |
| `MONGO_DB` | `3dmania` | Database name. |

### GitHub

| Variable | Default | Description |
|---|---|---|
| `GITHUB_CLIENT_ID` | – | Client ID of your GitHub App. Without it, the GitHub connection is disabled. |
| `GITHUB_APP_SLUG` | – | URL name of your GitHub App, used for the "Choose repos on GitHub" link. |
| `GITHUB_ASSET_DIR` | `assets/3d-mania` | The folder in your repositories that pushed models are written to. |

### Launcher settings (`start.bat`)

These are read by `start.bat` only, not from `.env`. Edit them at the top of the file or set them in the shell
before running it.

| Variable | Default | Description |
|---|---|---|
| `COMFY_DIR` | `C:\ComfyUI\Comfy\ComfyUI` | ComfyUI folder containing `main.py`. |
| `COMFY_PORT` | `8188` | Port used when `start.bat` starts ComfyUI. Keep it the same as `COMFY_URL`. |

### Example `.env`

```dotenv
# AI chat: providers are tried in this order
LLM_PROVIDERS=gemini,openrouter
GEMINI_API_KEY=your-gemini-key
OPENROUTER_API_KEY=your-openrouter-key

# Image drawing (optional, paid)
OPENAI_API_KEY=your-openai-key
OPENAI_IMAGE_QUALITY=medium

# ComfyUI
COMFY_URL=http://127.0.0.1:8188

# Chat history (optional)
MONGO_URL=mongodb://127.0.0.1:27017
MONGO_DB=3dmania

# GitHub (optional)
GITHUB_CLIENT_ID=your-github-app-client-id
GITHUB_APP_SLUG=your-github-app-name
```

`.env` is listed in `.gitignore`. Never commit real keys.

---

## Running the Project

### With `start.bat` (recommended)

Double-click `start.bat` or run:

```powershell
.\start.bat
```

It:

1. checks ports `COMFY_PORT`, 8188–8191 and 8000 for a running ComfyUI and uses it if found;
2. otherwise starts ComfyUI from `COMFY_DIR` in its own window (the first start can take a minute);
3. starts 3D Mania and opens **http://127.0.0.1:7860** in your browser.

If ComfyUI is not found, 3D Mania still starts and connects once ComfyUI is running.

To run without the AI chat (an attached image is built straight away with the model chosen in the header):

```powershell
.\start_no_ai.bat
```

### Manually

Start ComfyUI yourself (Comfy Desktop, or `python main.py --port 8188` in your ComfyUI folder), then:

```powershell
.\.venv\Scripts\python.exe app.py
```

The server listens on `127.0.0.1:7860` and opens the page automatically.
Interactive API documentation is available at **http://127.0.0.1:7860/docs**.

### Stopping

- Press **Ctrl+C** in the 3D Mania window, or close it.
- If `start.bat` started ComfyUI, close the **ComfyUI** window separately. Comfy Desktop is closed from its own app.

---

## How to Use

1. **Open** http://127.0.0.1:7860.
2. **Set up**: on first launch, enter your name, then optionally connect GitHub, and press **Start using 3D Mania**.
3. **Pick a model** with the model button in the header (Fast, Standard or High detail). The choice is saved per chat.
4. **Give Vox something to build**:
   - attach an image with **＋**, drag and drop, or paste it; or
   - describe the object. Vox may ask up to three quick questions, then draws an image.
5. **Approve the drawing**: press **Use this**, **Regenerate**, or type a change such as "make it blue".
   For High detail, the drawing is a four-view turnaround sheet.
6. **Wait for the build**: the progress card shows the percentage and current step. Play Snake if you like.
7. **Use the result**: rotate and zoom the model, press **Download .glb**, or try **Try again** / **Low poly**.
   You can also ask for changes in words ("lower poly", "smaller texture", "another try").
8. **Push to GitHub** (optional): ask "push it to my repo" or use the push button under the model. Check the card,
   change the repository or message if needed, and press **Push**. Vox replies with the pull request link.

**Connecting GitHub**: open **Settings** → **Connect GitHub**, copy the code, approve it on github.com, then use
**Choose repos on GitHub** to select the repositories Vox may use and press **Refresh**.

**Where files go**: uploaded and drawn images are saved in `uploads/`, generated meshes in `outputs/`. Both folders are
served by the app so the page can show them.

---

## API Reference

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/api/status` | ComfyUI, AI, image drawing, database and GitHub status, plus the model list |
| `POST` | `/api/chat` | Form fields `session_id`, `text`, `model`, optional `image`, optional `action` (`approve`, `regenerate`, `retry` with `job_id`, `prepare_push`) |
| `GET` | `/api/jobs/{job_id}` | Progress or result of a 3D job |
| `GET` | `/api/chats` | List of saved chats |
| `GET` | `/api/chats/{chat_id}` | One chat with its messages |
| `DELETE` | `/api/chats/{chat_id}` | Delete a chat and its generation records |
| `GET` / `POST` | `/api/profile` | Read or save the profile (`setup_done: true` finishes onboarding) |
| `POST` | `/api/profile/validate` | Check a name without saving it |
| `POST` | `/api/github/device/start` | Start the GitHub device-flow sign-in |
| `POST` | `/api/github/device/poll` | Check whether the sign-in has been approved |
| `GET` | `/api/github/repos` | Repositories the GitHub App may use (`?refresh=true` to reload) |
| `POST` | `/api/github/push` | Approve or cancel a prepared push |
| `POST` | `/api/github/disconnect` | Remove the stored GitHub token |

---

## Troubleshooting

| Problem | What to do |
|---|---|
| Red **ComfyUI** dot, or *"ComfyUI isn't running at …"* | Start ComfyUI (`start.bat` or Comfy Desktop) and hover the dot for the exact reason. If ComfyUI runs on another port (for example 8189), it is found automatically; set `COMFY_URL` to that address to skip the search. Then press **Retry**: the approved image is kept. |
| `start.bat` says ComfyUI was not found | Set `COMFY_DIR` at the top of `start.bat` to the folder with ComfyUI's `main.py`, or start ComfyUI yourself. |
| *"ComfyUI rejected the workflow"* | Usually a missing model file. Put the named file in the folder from the [model table](#comfyui-model-files), and make sure your ComfyUI version includes the TRELLIS 2 / Pixal3D nodes. |
| ComfyUI closes or the build fails during **Standard/High** | Out of GPU or system memory. Ask for a smaller texture (1024/2048), fewer faces or detail 1024, or use Fast. |
| *"The AI chat is busy / out of quota"* | A provider returned a rate limit (429) or was busy (503). Wait a minute or add another provider's key. Attached images still build with default settings. |
| Yellow **AI chat** dot / *"No API key: simple mode"* | No chat provider key was found. Add one to `.env` and restart. |
| *"I can't draw images yet"* | Add `OPENAI_API_KEY` to `.env` and restart, or attach your own image. |
| *"The OpenAI API key is wrong or missing"*, *"out of credit"*, *"organization must be verified"* | Check the key, billing and organization verification in your OpenAI account. |
| A drawing request is refused | The request matched a guardrail or OpenAI's safety filter (for example a copyrighted character). Ask for something clearly different. |
| *"MongoDB offline · chats not saved"* | Start MongoDB (`net start MongoDB`) or fix `MONGO_URL`. Until then chats are kept in memory only; the profile is not affected. |
| `pip install` fails | Make sure you use Python 3.12+ and the project's environment: `.\.venv\Scripts\python.exe -m pip install --upgrade pip`, then install `requirements.txt` again. |
| `start.bat` cannot find `.venv\Scripts\python.exe` | Create the virtual environment in the project folder with the name `.venv` (step 2 of the installation). |
| **Connect GitHub** says GitHub isn't set up | Add `GITHUB_CLIENT_ID` (and `GITHUB_APP_SLUG`) to `.env` and restart. |
| GitHub sign-in errors such as *"Device flow is off"* | Turn on **Enable Device Flow** in your GitHub App settings. |
| *"Your GitHub sign-in expired"* | Reconnect in Settings, and untick **Expire user authorization tokens** in the GitHub App. |
| *"The GitHub App can't see any repos yet"* or the repository is not listed | Use **Choose repos on GitHub** in Settings to install the app on the repositories, then press **Refresh**. |
| *"… is empty"* when pushing | Add a first commit (for example a README) to the repository on GitHub. |
| The 3D viewer stays blank | `<model-viewer>` is loaded from a CDN; check your internet connection. The `.glb` can still be downloaded. |
| *"The app was restarted during this generation."* | The app stopped while a build was running. Press **Retry**. |

---

## Future Scope

The following are **ideas for future work, not existing features**:

- Launch scripts for macOS and Linux.
- Export to more formats (for example `.obj` or `.stl` for 3D printing) from the result card.
- A queue view showing waiting and finished jobs across chats.
- Bundling `<model-viewer>` locally so the viewer works offline.
- Automated tests for the API and the workflow builder.
- Support for local language models as a chat provider.
- Multi-user support with accounts, instead of one local profile.

---

## Contributing

Contributions are welcome.

1. Fork the repository and create a branch for your change.
2. Set up the project as described in [Installation and Setup](#installation-and-setup).
3. Keep changes focused, and follow the existing style: plain Python modules, a single-page frontend without a build step.
4. Test your change locally with ComfyUI running (and MongoDB if it touches history).
5. Never commit `.env`, API keys, model weights, or files from `data/`, `uploads/` or `outputs/`.
6. Open a pull request that describes what changed and how you tested it.

For bugs or ideas, open an issue on the repository.

---

## License

No license file is included in this repository, so **no license has been specified**. Until the authors add one,
all rights are reserved by default. Contact the repository owners before reusing the code.

---

## Acknowledgements

- [ComfyUI](https://github.com/comfyanonymous/ComfyUI): the node-based engine that runs the 3D workflows
- [Hunyuan3D 2](https://github.com/Tencent-Hunyuan/Hunyuan3D-2) by Tencent: the Fast model
- [TRELLIS](https://github.com/microsoft/TRELLIS) by Microsoft: the family behind the TRELLIS 2 workflows
- Pixal3D, MoGe and BiRefNet: used through ComfyUI's built-in nodes in the Standard and High detail workflows
- [FastAPI](https://fastapi.tiangolo.com/) and [Uvicorn](https://www.uvicorn.org/)
- [MongoDB](https://www.mongodb.com/) and [PyMongo](https://pymongo.readthedocs.io/)
- [`<model-viewer>`](https://modelviewer.dev/) by Google
- [OpenAI Python SDK](https://github.com/openai/openai-python), and the OpenAI-compatible APIs of
  [Google Gemini](https://ai.google.dev/gemini-api/docs/openai), [NVIDIA NIM](https://build.nvidia.com),
  [xAI](https://console.x.ai) and [OpenRouter](https://openrouter.ai)
- [Pillow](https://python-pillow.org/), [Requests](https://requests.readthedocs.io/),
  [websocket-client](https://github.com/websocket-client/websocket-client),
  [python-dotenv](https://github.com/theskumar/python-dotenv) and [keyring](https://github.com/jaraco/keyring)
