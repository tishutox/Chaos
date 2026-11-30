"""Local 2D asset pipeline: Ollama (gemma3:4b) prompt expansion and local ComfyUI workflow generation."""

import asyncio
import io
import json
import os
import random
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from PIL import Image, ImageDraw, UnidentifiedImageError
from pydantic import BaseModel, Field

RENDER_ORIGIN = "https://chaos-pt2r.onrender.com"

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "gemma3:4b"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"


def _bypass_local_proxy():
    """Ensure loopback hosts bypass any configured HTTP(S) proxy."""
    local_hosts = ("127.0.0.1", "localhost", "::1")
    for key in ("NO_PROXY", "no_proxy"):
        existing = [item.strip() for item in os.environ.get(key, "").split(",") if item.strip()]
        existing_lower = {item.lower() for item in existing}
        if "*" in existing_lower:
            continue
        merged = existing + [host for host in local_hosts if host not in existing_lower]
        os.environ[key] = ",".join(merged)


_bypass_local_proxy()

app = FastAPI(title="Asset Generator Pipeline")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        "UI_ORIGINS", f"http://localhost:5000,http://127.0.0.1:5000,{RENDER_ORIGIN}"
    ).split(","),
    allow_origin_regex=r"http://(?:localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10(?:\.\d+){3}|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+):5000",
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def allow_private_network(request, call_next):
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network") == "true":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response

SYSTEM_PROMPT = (
    "You translate and expand game asset concepts into short, precise visual "
    "English tags for Stable Diffusion. Translate any German slang or concepts into "
    "evocative English (e.g. 'kranker hammer' -> 'epic glowing warhammer, heavy battle hammer'). "
    "Always include: pixel art, single isolated object, centered, clean silhouette, "
    "crisp pixel edges, limited color palette, solid pure white background. "
    "Keep it under 40 words (comma-separated tags). "
    "Return only the English image prompt tags, without explanation or markdown."
)


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    base_prompt: str = Field(default="", max_length=2000)


def load_workflow():
    path = Path((os.getenv("COMFY_WORKFLOW") or "workflow_api.json").strip() or "workflow_api.json")
    try:
        workflow = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, f"workflow_api.json fehlt oder ist ungültig ({path}): {exc}") from exc
    if not isinstance(workflow, dict):
        raise HTTPException(503, "Der Workflow muss im ComfyUI-API-Format vorliegen.")
    node_id = (os.getenv("COMFY_PROMPT_NODE_ID") or "").strip() or detect_prompt_node(workflow)
    output_id = (os.getenv("COMFY_OUTPUT_NODE_ID") or "").strip() or detect_output_node(workflow)
    if not node_id or not output_id:
        raise HTTPException(503, "Prompt- oder Ausgabe-Node nicht gefunden. Workflow prüfen oder COMFY_PROMPT_NODE_ID/COMFY_OUTPUT_NODE_ID setzen.")
    node = workflow.get(node_id)
    if not isinstance(node, dict) or node.get("class_type") != "CLIPTextEncode" or not isinstance(node.get("inputs"), dict) or not isinstance(node["inputs"].get("text"), str):
        raise HTTPException(503, "Der konfigurierte Prompt-Node muss ein CLIPTextEncode-Node mit Text sein.")
    if not isinstance(workflow.get(output_id), dict):
        raise HTTPException(503, "Der konfigurierte Ausgabe-Node fehlt im Workflow.")
    return workflow, node_id, output_id


def ensure_transparent_png(data):
    """Return a PNG with alpha; flood-fill the solid background from the corners if missing."""
    with Image.open(io.BytesIO(data)) as source:
        if "A" in source.getbands() and source.format == "PNG":
            source.load()
            return data
        image = source.convert("RGBA")
    width, height = image.size
    for corner in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if image.getpixel(corner)[3]:
            ImageDraw.floodfill(image, corner, (0, 0, 0, 0), thresh=48)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def detect_output_node(workflow):
    return next((key for key, node in workflow.items()
                 if isinstance(node, dict) and node.get("class_type") == "SaveImage"), None)


def detect_prompt_node(workflow):
    """Prefer the CLIPTextEncode feeding a sampler's positive input."""
    for node in workflow.values():
        if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler"):
            link = node.get("inputs", {}).get("positive")
            if isinstance(link, list) and link:
                target = workflow.get(str(link[0]))
                if isinstance(target, dict) and target.get("class_type") == "CLIPTextEncode":
                    return str(link[0])
    return next((key for key, node in workflow.items()
                 if isinstance(node, dict) and node.get("class_type") == "CLIPTextEncode"), None)


def get_ollama_url():
    return (os.getenv("OLLAMA_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/") or DEFAULT_OLLAMA_URL


def get_ollama_model():
    return (os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL


def get_comfy_url():
    return (os.getenv("COMFY_URL") or DEFAULT_COMFY_URL).strip().rstrip("/") or DEFAULT_COMFY_URL


async def pick_checkpoint(client, comfy_url):
    """Use COMFY_CHECKPOINT, else the best checkpoint ComfyUI has installed."""
    forced = (os.getenv("COMFY_CHECKPOINT") or "").strip()
    if forced:
        return forced
    response = await client.get(f"{comfy_url}/object_info/CheckpointLoaderSimple")
    response.raise_for_status()
    names = response.json()["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    if not names:
        raise HTTPException(503, "ComfyUI hat keine Checkpoints (Ordner models/checkpoints ist leer).")

    def score(name):
        lower = name.lower()
        value = 0
        if "pixel" in lower:
            value += 100
        if "xl" in lower:
            value += 20
        if any(bad in lower for bad in ("inpaint", "refiner", "turbo", "lcm", "lightning")):
            value -= 50
        return value

    return max(names, key=score)


def apply_checkpoint(workflow, ckpt_name):
    """Set the checkpoint and a matching latent size (SDXL: 1024, SD 1.x/2.x: 512)."""
    is_xl = "xl" in ckpt_name.lower()
    size = 1024 if is_xl else 512
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        kind = node.get("class_type")
        if kind == "CheckpointLoaderSimple":
            node.setdefault("inputs", {})["ckpt_name"] = ckpt_name
        elif kind == "EmptyLatentImage":
            node.setdefault("inputs", {}).update(width=size, height=size)


async def run_ollama_prompt(client, prompt, ollama_url):
    answer = await client.post(
        f"{ollama_url}/api/chat",
        json={
            "model": get_ollama_model(),
            "stream": False,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        },
    )
    answer.raise_for_status()
    text = answer.json().get("message", {}).get("content", "").strip()
    if not text:
        raise HTTPException(502, "Ollama hat keinen Prompt zurückgegeben.")
    return text


async def expand_prompt(client, prompt):
    """Expand the idea via local Ollama."""
    return await run_ollama_prompt(client, prompt, get_ollama_url())


async def run_local_comfy(client, workflow, comfy_url, output_id):
    """Queue the workflow on a self-hosted ComfyUI and return the raw PNG bytes."""
    queued = await client.post(f"{comfy_url}/prompt", json={"prompt": workflow})
    queued.raise_for_status()
    prompt_id = queued.json().get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id:
        raise HTTPException(502, "ComfyUI hat keine Auftrags-ID zurückgegeben.")
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        history = await client.get(f"{comfy_url}/history/{prompt_id}")
        history.raise_for_status()
        record = history.json().get(prompt_id)
        if record:
            status = record.get("status", {})
            if status.get("status_str") == "error":
                raise HTTPException(502, f"ComfyUI-Workflow fehlgeschlagen: {status.get('messages', [])}")
            if status.get("completed"):
                images = record.get("outputs", {}).get(output_id, {}).get("images", [])
                if not images:
                    raise HTTPException(502, "Der Ausgabe-Node hat kein Bild erzeugt.")
                image = images[0]
                result = await client.get(
                    f"{comfy_url}/view",
                    params={
                        "filename": image["filename"],
                        "subfolder": image.get("subfolder", ""),
                        "type": image.get("type", "output"),
                    },
                )
                result.raise_for_status()
                return result.content
        await asyncio.sleep(1)
    raise HTTPException(504, "Zeitüberschreitung beim Warten auf ComfyUI.")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/status")
async def status():
    """Report which of the local services and workflow are reachable."""
    result = {"backend": True, "image_api": "local", "llm_api": "ollama"}
    async with httpx.AsyncClient(timeout=5.0) as client:
        ollama_url = get_ollama_url()
        try:
            result["ollama"] = (await client.get(f"{ollama_url}/api/tags")).is_success
        except httpx.RequestError:
            result["ollama"] = False

        comfy_url = get_comfy_url()
        try:
            result["comfyui"] = (await client.get(f"{comfy_url}/system_stats")).is_success
        except httpx.RequestError:
            result["comfyui"] = False
    if result.get("comfyui"):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                result["checkpoint"] = await pick_checkpoint(client, comfy_url)
        except (httpx.HTTPError, HTTPException, KeyError, TypeError, ValueError):
            result["checkpoint"] = None
    try:
        load_workflow()
        result["workflow"] = True
    except HTTPException:
        result["workflow"] = False
    return result


@app.post("/generate")
async def generate(request: GenerateRequest):
    prompt = request.prompt.strip()
    if not prompt:
        raise HTTPException(422, "Bitte eine Asset-Idee eingeben.")
    workflow, node_id, output_id = load_workflow()
    try:
        async with httpx.AsyncClient(timeout=600.0) as client:
            optimized = await expand_prompt(client, prompt)
            final_prompt = ", ".join(
                part for part in ("pixel art, game asset sprite", optimized, request.base_prompt.strip()) if part
            )
            apply_checkpoint(workflow, await pick_checkpoint(client, get_comfy_url()))
            workflow[node_id]["inputs"]["text"] = final_prompt
            # Randomize seed on every KSampler so each generation is unique.
            for node in workflow.values():
                if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler"):
                    node.setdefault("inputs", {})["seed"] = random.randint(0, 2**63)
            data = await run_local_comfy(client, workflow, get_comfy_url(), output_id)
            try:
                data = ensure_transparent_png(data)
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise HTTPException(502, "ComfyUI hat kein gültiges PNG zurückgegeben.") from exc
            return Response(data, media_type="image/png")
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Zeitüberschreitung bei Ollama oder ComfyUI.") from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Dienstfehler ({exc.response.status_code}): {exc.response.text[:500]}") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, f"Ollama oder ComfyUI ist nicht erreichbar: {exc}") from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "Ungültige Antwort von Ollama oder ComfyUI.") from exc
