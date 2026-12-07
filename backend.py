"""Local 2D asset pipeline: Ollama (gemma3:4b) prompt expansion and local ComfyUI workflow generation."""

import asyncio
import base64
import copy
import io
import json
import os
import random
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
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
    expose_headers=["X-Generated-Prompt"],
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
    "Describe only persistent character identity: species, build, face, hair, clothing, colors, "
    "accessories and distinctive features. Do not describe pose, action, expression, camera angle "
    "or facing direction; these are supplied separately. Never request multiple "
    "characters, alternate poses, sprite sheets, character sheets, grids, or collages. "
    "Never request a transparent or absent background. "
    "Always include: pixel art, isolated, centered, clean silhouette, crisp pixel edges, "
    "limited color palette, opaque solid pure white background. "
    "Keep it under 40 words (comma-separated tags). "
    "Return only the English image prompt tags, without explanation or markdown."
)

BACKGROUND_SYSTEM_PROMPT = (
    "You translate and expand game background concepts into short, precise visual "
    "English tags for Stable Diffusion. Describe only a distant wide establishing shot "
    "of a horizontal pixel-art game environment, viewed from a pulled-back camera. "
    "Show clear atmospheric depth, small landmarks in the distance, a horizon in the upper half, "
    "and a broad, flat, level, unobstructed playable ground plane filling the bottom third. "
    "Keep foreground objects small and away from the center stage; use distinct foreground, "
    "midground, and far background layers, readable shapes, crisp pixel clusters, and a limited palette. "
    "Avoid close-ups, blur, and indistinct shapes. "
    "Never include people, characters, creatures, text, isolated objects, or a white/transparent "
    "background. Keep it under 40 words and return only comma-separated English tags."
)

CHARACTER_NEGATIVE_PROMPT = (
    "(multiple characters:1.5), (extra characters:1.4), crowd, character lineup, "
    "(character sheet:1.5), (sprite sheet:1.5), sprite atlas, (multiple poses:1.5), "
    "(multiple views:1.5), (turnaround:1.5), (front and back views:1.5), "
    "animation frames, (collage:1.4), (grid:1.4), panels, variations, "
    "(other characters:1.6), (second person:1.5), opponent, partner, duel, pair, crowd, spectators, "
    "scenery, landscape, environment, (ground:1.4), (floor:1.4), grass, terrain, "
    "platform, pedestal, stage, horizon, gray floor, horizontal ground band, "
    "cast shadow, gradient background, textured background"
)

IMG2IMG_NEGATIVE_PROMPT = (
    "(same pose as reference:1.5), near-identical pose, unchanged pose, duplicate image, "
    "static standing pose, arms hanging straight down, legs together"
)

BACKGROUND_NEGATIVE_PROMPT = (
    "(people:1.5), (characters:1.5), (creatures:1.4), person, character silhouette, "
    "foreground subject, text, letters, logo, watermark, sprite sheet, collage, grid, "
    "multiple panels, frame, isolated object, white background, transparent background, "
    "close-up, zoomed-in camera, obstructed ground, cluttered center stage, large foreground objects, "
    "steep slope, cliff, blur, blurry, indistinct, messy composition, low detail"
)

TURNAROUND_VIEWS = {
    "front": "(single front view:1.5), facing viewer, neutral ready stance, feet apart, arms slightly away from torso",
    "back": "(single rear view:1.5), rotate to face away, show back of clothing and head, same neutral ready stance",
    "left": "(single left-facing side profile:1.5), rotate to face left, clear side silhouette and visible limbs",
    "right": "(single right-facing side profile:1.5), rotate to face right, clear side silhouette and visible limbs",
}

WALK_FRAME_PROMPTS = {
    "walk_1": "right-facing side profile, exaggerated walk-cycle contact pose, left foot far forward and planted, right leg stretched far back, arms swinging opposite the legs, torso leaning forward, clear gaps between limbs",
    "walk_2": "right-facing side profile, distinct walk-cycle passing pose, back knee lifted high under the hips, front leg nearly straight, both arms crossing mid-swing, body lowered",
    "walk_3": "right-facing side profile, opposite exaggerated contact pose, right foot far forward and planted, left leg stretched far back, arms reversed from previous frame, clear gaps between limbs",
    "walk_4": "right-facing side profile, distinct raised passing pose, front knee lifted, trailing heel high, arms reversed from previous frame, body raised, clear gaps between limbs",
}

COMBAT_ACTIONS = {
    "Der Held": (
        "alone in a balanced guard facing right, knees bent, weapon held diagonally across the chest",
        "alone in a long forward lunge facing right, front knee bent, back leg stretched, weapon arm extended",
        "alone in a high follow-through pose, torso turned, weapon raised overhead, feet planted far apart",
        "alone recovering to a low guard facing right, weapon lowered beside the shoulder, knees bent",
    ),
    "Der Schurke": (
        "alone in a guarded stance facing left, knees bent, weapon held across the body",
        "alone stepping sharply left, front knee bent, back leg stretched, weapon arm extended",
        "alone staggering backward, torso leaning, one arm raised, one knee bending, feet apart",
        "alone falling backward, one knee near the ground, arms spread, full body visible",
    ),
    "Der Sidekick": (
        "alone in a compact ready stance facing right, knees bent, arms held close",
        "alone sidestepping right, one foot forward, swinging their own staff across the body",
        "alone leaning forward in a braced pose, staff held diagonally, feet planted wide",
        "alone recovering to a ready stance facing right, staff raised, feet apart",
    ),
    "Der Comic Relief": (
        "alone posing overconfidently facing right, chest out, knees uneven, arms in a clumsy guard",
        "alone making a wildly unbalanced swing, arms extended, legs spread, body tilted",
        "alone stumbling sideways, torso tilted, one foot lifted, arms windmilling",
        "alone tumbling backward comically, body horizontal, feet in the air, full body visible",
    ),
}

IMG2IMG_IDENTITY_PROMPT = (
    "exactly one character and no other figures; preserve the reference character's recognizable "
    "face, hair, costume design, accessories, weapon and palette; make a clearly different pose, "
    "not a near-copy of the reference; prioritize the specified facing direction and action; "
    "change the limb positions and torso angle while keeping the character identity; "
    "full-body silhouette with limbs visibly separated, centered sprite, pure white background"
)


def build_character_views(role):
    actions = COMBAT_ACTIONS.get(role, (
        "raises their guard",
        "lunges forward with an attack",
        "follows through on a hit",
        "returns to a balanced stance",
    ))
    views = {**TURNAROUND_VIEWS, **WALK_FRAME_PROMPTS}
    views.update({
        f"combat_{index}": f"combat animation frame {index} of 4, {action}"
        for index, action in enumerate(actions, 1)
    })
    return views


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    base_prompt: str = Field(default="", max_length=2000)
    negative_prompt: str = Field(default="", max_length=2000)
    role: str = Field(default="", max_length=80)


def sanitize_character_base_prompt(prompt):
    """Drop base-prompt clauses that contradict the required white sprite background."""
    conflicts = re.compile(
        r"\b(?:no|without|transparent|empty|alpha)\s+(?:background|backdrop)\b"
        r"|\b(?:background|backdrop)(?:less|free)\b|\btransparent\b",
        re.IGNORECASE,
    )
    clauses = re.split(r"[,;\n]+", prompt)
    return ", ".join(clause.strip() for clause in clauses if clause.strip() and not conflicts.search(clause))


def load_workflow(img2img=False):
    if img2img:
        workflow_variable = "COMFY_IMG2IMG_WORKFLOW"
        default_path = "workflow_img2img_api.json"
        prompt_variable = "COMFY_IMG2IMG_PROMPT_NODE_ID"
        output_variable = "COMFY_IMG2IMG_OUTPUT_NODE_ID"
    else:
        workflow_variable = "COMFY_WORKFLOW"
        default_path = "workflow_api.json"
        prompt_variable = "COMFY_PROMPT_NODE_ID"
        output_variable = "COMFY_OUTPUT_NODE_ID"
    path = Path((os.getenv(workflow_variable) or default_path).strip() or default_path)
    try:
        workflow = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, f"{path.name} fehlt oder ist ungültig ({path}): {exc}") from exc
    if not isinstance(workflow, dict):
        raise HTTPException(503, "Der Workflow muss im ComfyUI-API-Format vorliegen.")
    node_id = (os.getenv(prompt_variable) or "").strip() or detect_prompt_node(workflow)
    output_id = (os.getenv(output_variable) or "").strip() or detect_output_node(workflow)
    if not node_id or not output_id:
        raise HTTPException(503, f"Prompt- oder Ausgabe-Node in {path.name} nicht gefunden.")
    node = workflow.get(node_id)
    if not isinstance(node, dict) or node.get("class_type") != "CLIPTextEncode" or not isinstance(node.get("inputs"), dict) or not isinstance(node["inputs"].get("text"), str):
        raise HTTPException(503, "Der konfigurierte Prompt-Node muss ein CLIPTextEncode-Node mit Text sein.")
    if not isinstance(workflow.get(output_id), dict):
        raise HTTPException(503, "Der konfigurierte Ausgabe-Node fehlt im Workflow.")
    if img2img:
        validate_img2img_workflow(workflow)
    return workflow, node_id, output_id


def validate_img2img_workflow(workflow):
    load_image_id = next(
        (node_id for node_id, node in workflow.items()
         if isinstance(node, dict) and node.get("class_type") == "LoadImage"),
        None,
    )
    encode_id = next(
        (node_id for node_id, node in workflow.items()
         if isinstance(node, dict) and node.get("class_type") == "VAEEncode"),
        None,
    )
    checkpoint_id = next(
        (node_id for node_id, node in workflow.items()
         if isinstance(node, dict) and node.get("class_type") == "CheckpointLoaderSimple"),
        None,
    )
    sampler = next(
        (node for node in workflow.values()
         if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler")),
        None,
    )
    if not all((load_image_id, encode_id, checkpoint_id, sampler)):
        raise HTTPException(
            503,
            "Der Img2Img-Workflow benötigt LoadImage, VAEEncode, CheckpointLoaderSimple und KSampler.",
        )
    load_node = workflow[load_image_id]
    encode_node = workflow[encode_id]
    load_inputs = load_node.get("inputs") if isinstance(load_node, dict) else None
    encode_inputs = encode_node.get("inputs") if isinstance(encode_node, dict) else None
    sampler_inputs = sampler.get("inputs")
    if (
        not isinstance(load_inputs, dict)
        or not isinstance(encode_inputs, dict)
        or not isinstance(sampler_inputs, dict)
        or encode_inputs.get("pixels") != [str(load_image_id), 0]
        or encode_inputs.get("vae") != [str(checkpoint_id), 2]
        or sampler_inputs.get("latent_image") != [str(encode_id), 0]
        or not isinstance(load_inputs.get("image"), str)
    ):
        raise HTTPException(
            503,
            "Img2Img-Workflow-Verbindungen müssen LoadImage → VAEEncode → KSampler.latent_image sein.",
        )


def ensure_transparent_png(data):
    """Make border-connected and broad, uniform background regions transparent."""
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    width, height = image.size
    border = (
        [(x, 0) for x in range(width)]
        + [(x, height - 1) for x in range(width)]
        + [(0, y) for y in range(1, height - 1)]
        + [(width - 1, y) for y in range(1, height - 1)]
    )
    for point in border:
        if image.getpixel(point)[3]:
            ImageDraw.floodfill(image, point, (0, 0, 0, 0), thresh=48)

    row_backgrounds = []
    for y in range(height):
        opaque_x = [x for x in range(width) if image.getpixel((x, y))[3]]
        if len(opaque_x) < width * 0.55:
            continue
        left, right = opaque_x[0], opaque_x[-1]
        left_rgb = image.getpixel((left, y))[:3]
        right_rgb = image.getpixel((right, y))[:3]
        if max(abs(a - b) for a, b in zip(left_rgb, right_rgb)) > 32:
            continue
        span = right - left + 1
        similar = sum(
            image.getpixel((x, y))[3]
            and max(abs(a - b) for a, b in zip(image.getpixel((x, y))[:3], left_rgb)) <= 32
            for x in range(left, right + 1)
        )
        if similar < span * 0.6:
            continue
        near_white = min(left_rgb) >= 180 and max(left_rgb) - min(left_rgb) <= 64
        if near_white or y >= height * 0.72:
            row_backgrounds.append((y, left, right, left_rgb, right_rgb, near_white))

    for y, left, right, left_rgb, right_rgb, near_white in row_backgrounds:
        threshold = 48 if near_white else 32
        for point in ((left, y), (right, y)):
            if image.getpixel(point)[3]:
                ImageDraw.floodfill(image, point, (0, 0, 0, 0), thresh=threshold)
        if not near_white:
            for x in range(left, right + 1):
                pixel = image.getpixel((x, y))
                if pixel[3] and any(
                    max(abs(a - b) for a, b in zip(pixel[:3], background_rgb)) <= 64
                    for background_rgb in (left_rgb, right_rgb)
                ):
                    image.putpixel((x, y), (0, 0, 0, 0))

    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def normalize_png(data):
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def make_white_reference(data):
    """Composite a transparent sprite onto white before using it as an img2img reference."""
    with Image.open(io.BytesIO(data)) as source:
        sprite = source.convert("RGBA")
    background = Image.new("RGBA", sprite.size, (255, 255, 255, 255))
    background.alpha_composite(sprite)
    output = io.BytesIO()
    background.convert("RGB").save(output, "PNG")
    return output.getvalue()


def configure_img2img_reference(workflow, image_name, denoise=0.82):
    load_image = next(
        (node for node in workflow.values()
         if isinstance(node, dict) and node.get("class_type") == "LoadImage"),
        None,
    )
    sampler = next(
        (node for node in workflow.values()
         if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler")),
        None,
    )
    if load_image is None or sampler is None:
        raise HTTPException(503, "Img2Img-Workflow benötigt LoadImage und KSampler.")
    load_inputs = load_image.get("inputs")
    sampler_inputs = sampler.get("inputs")
    if not isinstance(load_inputs, dict) or not isinstance(sampler_inputs, dict):
        raise HTTPException(503, "Der Img2Img-Workflow hat ungültige Node-Eingaben.")
    load_inputs["image"] = image_name
    sampler_inputs["denoise"] = denoise
    sampler_inputs["steps"] = max(sampler_inputs.get("steps", 0), 40)
    sampler_inputs["cfg"] = max(sampler_inputs.get("cfg", 0), 8)


def active_segments(counts, threshold=2, max_gap=8):
    segments = []
    start = end = None
    for index, count in enumerate(counts):
        if count > threshold:
            if start is None:
                start = index
            end = index
        elif start is not None and index - end > max_gap:
            segments.append((start, end + 1))
            start = end = None
    if start is not None:
        segments.append((start, end + 1))
    return segments


def extract_single_sprite(data):
    """Crop the central sprite from a generated grid and center it on a transparent canvas."""
    data = ensure_transparent_png(data)
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    width, height = image.size
    alpha = image.getchannel("A").tobytes()
    y_counts = [0] * height
    for y in range(height):
        row_offset = y * width
        for x in range(width):
            if alpha[row_offset + x]:
                y_counts[y] += 1
    alpha_image = image.getchannel("A")
    cells = []
    y_threshold = max(2, min(8, int(width * 0.015)))
    min_cell_width = max(2, min(24, int(width * 0.05)))
    for top, bottom in active_segments(y_counts, y_threshold, max_gap=3):
        row_height = bottom - top
        x_counts = [
            sum(alpha[(y * width) + x] > 0 for y in range(top, bottom))
            for x in range(width)
        ]
        x_threshold = max(2, min(25, int(row_height * 0.12)))
        for left, right in active_segments(x_counts, x_threshold, max_gap=3):
            if right - left < min_cell_width:
                continue
            region = alpha_image.crop((left, top, right, bottom))
            bounds = region.getbbox()
            if bounds:
                cells.append((left, top, right, bottom, bounds))
    if len(cells) <= 1:
        return data
    left, top, right, bottom, bounds = min(
        cells,
        key=lambda cell: (
            (cell[0] + cell[2] - width) ** 2 + (cell[1] + cell[3] - height) ** 2,
            cell[1],
            cell[0],
        ),
    )
    sprite = image.crop((left, top, right, bottom)).crop(bounds)
    sprite_width, sprite_height = sprite.size
    if sprite_width * sprite_height < width * height * 0.02:
        return data

    scale = min(3, max(1, (width - 32) // sprite_width), max(1, (height - 32) // sprite_height))
    if scale > 1:
        sprite = sprite.resize(
            (sprite_width * scale, sprite_height * scale),
            Image.Resampling.NEAREST,
        )
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.alpha_composite(sprite, ((width - sprite.width) // 2, (height - sprite.height) // 2))
    output = io.BytesIO()
    canvas.save(output, "PNG")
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


def detect_negative_prompt_node(workflow):
    """Find the CLIPTextEncode node feeding a sampler's negative input."""
    for node in workflow.values():
        if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler"):
            link = node.get("inputs", {}).get("negative")
            if isinstance(link, list) and link:
                target = workflow.get(str(link[0]))
                if isinstance(target, dict) and target.get("class_type") == "CLIPTextEncode":
                    return str(link[0])
    return None


def apply_negative_prompt(workflow, negative_prompt, defaults=CHARACTER_NEGATIVE_PROMPT):
    node_id = detect_negative_prompt_node(workflow)
    if not node_id:
        if negative_prompt.strip():
            raise HTTPException(503, "Negativ-Prompt-Node nicht gefunden. Workflow prüfen.")
        return
    inputs = workflow[node_id].get("inputs")
    if not isinstance(inputs, dict) or not isinstance(inputs.get("text"), str):
        raise HTTPException(503, "Negativ-Prompt-Node muss ein CLIPTextEncode-Node mit Text sein.")
    existing = inputs["text"]
    inputs["text"] = ", ".join(
        part for part in (existing.strip(), negative_prompt.strip(), defaults) if part
    )


def get_ollama_url():
    return (os.getenv("OLLAMA_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/") or DEFAULT_OLLAMA_URL


def get_ollama_model():
    return (os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL


def get_comfy_url():
    return (os.getenv("COMFY_URL") or DEFAULT_COMFY_URL).strip().rstrip("/") or DEFAULT_COMFY_URL


def workflow_checkpoint(workflow):
    for node in workflow.values():
        if not isinstance(node, dict) or node.get("class_type") != "CheckpointLoaderSimple":
            continue
        inputs = node.get("inputs")
        checkpoint = inputs.get("ckpt_name") if isinstance(inputs, dict) else None
        if isinstance(checkpoint, str) and checkpoint.strip():
            return checkpoint.strip()
    return None


async def pick_checkpoint(client, comfy_url, workflow=None):
    """Prefer an explicit override, then the workflow's checkpoint, then automatic selection."""
    forced = (os.getenv("COMFY_CHECKPOINT") or "").strip()
    if forced:
        return forced
    if workflow is None:
        workflow, _, _ = load_workflow()
    configured = workflow_checkpoint(workflow)
    response = await client.get(f"{comfy_url}/object_info/CheckpointLoaderSimple")
    response.raise_for_status()
    names = response.json()["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    if not names:
        raise HTTPException(503, "ComfyUI hat keine Checkpoints (Ordner models/checkpoints ist leer).")
    if configured:
        if configured not in names:
            raise HTTPException(
                503,
                f"Der im Workflow konfigurierte Checkpoint '{configured}' ist in ComfyUI nicht installiert.",
            )
        return configured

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


def apply_checkpoint(workflow, ckpt_name, width=None, height=None):
    """Set the checkpoint and a matching latent size (SDXL: 1024, SD 1.x/2.x: 512)."""
    is_xl = "xl" in ckpt_name.lower()
    size = 1024 if is_xl else 512
    width = width or size
    height = height or size
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        kind = node.get("class_type")
        if kind == "CheckpointLoaderSimple":
            node.setdefault("inputs", {})["ckpt_name"] = ckpt_name
        elif kind == "EmptyLatentImage":
            node.setdefault("inputs", {}).update(width=width, height=height)


def apply_background_resolution(workflow, ckpt_name):
    """Keep the pixel grid detailed while scaling the scene to a 16:9 PNG."""
    is_xl = "xl" in ckpt_name.lower()
    width, height = (1536, 864) if is_xl else (1024, 576)
    apply_checkpoint(workflow, ckpt_name, width=width, height=height)
    pixel_width, pixel_height = width // 8, height // 8
    for node in workflow.values():
        if not isinstance(node, dict) or node.get("class_type") != "ImageScale":
            continue
        inputs = node.setdefault("inputs", {})
        if inputs.get("upscale_method") == "area":
            inputs.update(width=pixel_width, height=pixel_height)
        elif inputs.get("upscale_method") == "nearest-exact":
            inputs.update(width=width, height=height)


async def run_ollama_prompt(client, prompt, ollama_url, system_prompt=SYSTEM_PROMPT):
    answer = await client.post(
        f"{ollama_url}/api/chat",
        json={
            "model": get_ollama_model(),
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
        },
    )
    answer.raise_for_status()
    text = answer.json().get("message", {}).get("content", "").strip()
    if not text:
        raise HTTPException(502, "Ollama hat keinen Prompt zurückgegeben.")
    return text


async def expand_prompt(client, prompt, system_prompt=SYSTEM_PROMPT):
    """Expand the idea via local Ollama."""
    return await run_ollama_prompt(client, prompt, get_ollama_url(), system_prompt)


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


async def upload_comfy_reference(client, image, comfy_url):
    filename = f"asset-reference-{uuid.uuid4().hex}.png"
    response = await client.post(
        f"{comfy_url}/upload/image",
        data={"overwrite": "true"},
        files={"image": (filename, image, "image/png")},
    )
    response.raise_for_status()
    result = response.json()
    name = result.get("name")
    subfolder = result.get("subfolder", "")
    if not isinstance(name, str) or not name or not isinstance(subfolder, str):
        raise HTTPException(502, "ComfyUI hat den Referenzbild-Upload nicht bestätigt.")
    return f"{subfolder}/{name}" if subfolder else name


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
    try:
        load_workflow(img2img=True)
        result["img2img_workflow"] = True
    except HTTPException:
        result["img2img_workflow"] = False
    return result


@app.post("/generate")
async def generate(request: GenerateRequest):
    optimized, images = await generate_images(
        request,
        {"front": "(single front view:1.5), (facing viewer:1.3), front of character visible"},
    )
    return Response(
        images["front"],
        media_type="image/png",
        headers={"X-Generated-Prompt": quote(optimized, safe="")},
    )


@app.post("/generate-pair")
async def generate_pair(request: GenerateRequest):
    optimized, images = await generate_images(
        request,
        {
            "front": "(single front view:1.5), (facing viewer:1.3), front of character visible",
            "back": "(single rear view:1.5), (facing away from viewer:1.3), back of clothing and head visible",
        },
    )
    return JSONResponse(
        {
            "ollama_prompt": optimized,
            "front": base64.b64encode(images["front"]).decode("ascii"),
            "back": base64.b64encode(images["back"]).decode("ascii"),
        },
        headers={"X-Generated-Prompt": quote(optimized, safe="")},
    )


@app.post("/generate-turnaround")
async def generate_turnaround(request: GenerateRequest):
    optimized, images = await generate_images(
        request,
        build_character_views(request.role),
        asset_type="turnaround",
    )
    return JSONResponse(
        {
            "ollama_prompt": optimized,
            **{
                view: base64.b64encode(images[view]).decode("ascii")
                for view in TURNAROUND_VIEWS
            },
            "walk_frames": [
                base64.b64encode(images[f"walk_{index}"]).decode("ascii")
                for index in range(1, 5)
            ],
            "combat_frames": [
                base64.b64encode(images[f"combat_{index}"]).decode("ascii")
                for index in range(1, 5)
            ],
        },
        headers={"X-Generated-Prompt": quote(optimized, safe="")},
    )


@app.post("/generate-background")
async def generate_background(request: GenerateRequest):
    optimized, images = await generate_images(
        request,
        {"background": ""},
        asset_type="background",
    )
    return Response(
        images["background"],
        media_type="image/png",
        headers={"X-Generated-Prompt": quote(optimized, safe="")},
    )


async def generate_images(request, views, asset_type="character"):
    prompt = request.prompt.strip()
    if not prompt:
        raise HTTPException(422, "Bitte eine Asset-Idee eingeben.")
    workflow, node_id, output_id = load_workflow()
    img2img_config = load_workflow(img2img=True) if asset_type == "turnaround" else None
    optimized = None
    identity_reference_name = None
    walk_reference_name = None
    combat_reference_name = None

    def prompt_headers():
        return {"X-Generated-Prompt": quote(optimized, safe="")} if optimized is not None else {}

    try:
        async with httpx.AsyncClient(timeout=600.0) as client:
            system_prompt = BACKGROUND_SYSTEM_PROMPT if asset_type == "background" else SYSTEM_PROMPT
            optimized = await expand_prompt(client, prompt, system_prompt)
            comfy_url = get_comfy_url()
            checkpoint = await pick_checkpoint(client, comfy_url, workflow)
            img2img_checkpoint = (
                await pick_checkpoint(client, comfy_url, img2img_config[0])
                if img2img_config else None
            )
            seed = random.randint(0, 2**63 - 1)
            used_seeds = {seed}
            images = {}
            for view_index, (view, view_prompt) in enumerate(views.items()):
                is_img2img = asset_type == "turnaround" and identity_reference_name is not None
                reference_image_name = identity_reference_name
                if view.startswith("walk_") and walk_reference_name:
                    reference_image_name = walk_reference_name
                elif view.startswith("combat_") and combat_reference_name:
                    reference_image_name = combat_reference_name
                if is_img2img:
                    source_workflow, view_node_id, view_output_id = img2img_config
                else:
                    source_workflow, view_node_id, view_output_id = workflow, node_id, output_id
                view_checkpoint = img2img_checkpoint if is_img2img else checkpoint
                view_workflow = copy.deepcopy(source_workflow)
                if asset_type == "background":
                    final_prompt = ", ".join(
                        part for part in (
                            "pixel art, distant wide establishing shot, camera pulled far back, "
                            "wide 16:9 horizontal game environment, deep perspective, small distant landmarks, "
                            "horizon in upper half, broad flat level playable ground plane filling bottom third, "
                            "clear unobstructed center stage, crisp pixel clusters, limited palette",
                            optimized,
                            "environment only, empty open ground for animation, no people, no characters, no creatures",
                        ) if part
                    )
                    apply_background_resolution(view_workflow, view_checkpoint)
                    apply_negative_prompt(
                        view_workflow,
                        request.negative_prompt,
                        BACKGROUND_NEGATIVE_PROMPT,
                    )
                else:
                    final_prompt = ", ".join(
                        part for part in (
                            IMG2IMG_IDENTITY_PROMPT if asset_type == "turnaround" and reference_image_name else "",
                            "pixel art, game asset character",
                            optimized,
                            "(solo character:1.4), (single character:1.4), (one full-body pose:1.3)",
                            "the specified action and pose take priority over a neutral standing pose"
                            if is_img2img else "",
                            view_prompt,
                            "centered portrait, isolated",
                            sanitize_character_base_prompt(request.base_prompt),
                            "opaque, solid pure white background, no transparency",
                        ) if part
                    )
                    apply_checkpoint(view_workflow, view_checkpoint)
                    negative_defaults = CHARACTER_NEGATIVE_PROMPT
                    if is_img2img:
                        negative_defaults = f"{negative_defaults}, {IMG2IMG_NEGATIVE_PROMPT}"
                    apply_negative_prompt(view_workflow, request.negative_prompt, negative_defaults)
                    if is_img2img:
                        denoise = (
                            0.84 if view in TURNAROUND_VIEWS
                            else 0.9 if view.startswith("walk_")
                            else 0.9
                        )
                        configure_img2img_reference(view_workflow, reference_image_name, denoise)
                view_workflow[view_node_id]["inputs"]["text"] = final_prompt
                if asset_type == "turnaround" and view_index:
                    sampler_seed = random.randint(0, 2**63 - 1)
                    while sampler_seed in used_seeds:
                        sampler_seed = random.randint(0, 2**63 - 1)
                    used_seeds.add(sampler_seed)
                else:
                    sampler_seed = seed
                for node in view_workflow.values():
                    if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler"):
                        node.setdefault("inputs", {})["seed"] = sampler_seed
                data = await run_local_comfy(client, view_workflow, get_comfy_url(), view_output_id)
                try:
                    images[view] = normalize_png(data) if asset_type == "background" else extract_single_sprite(data)
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                    raise HTTPException(502, "ComfyUI hat kein gültiges PNG zurückgegeben.") from exc
                if asset_type == "turnaround" and view == "front":
                    reference = make_white_reference(images[view])
                    identity_reference_name = await upload_comfy_reference(client, reference, get_comfy_url())
                    walk_reference_name = identity_reference_name
                    combat_reference_name = identity_reference_name
                elif asset_type == "turnaround" and view.startswith("walk_") and view != "walk_4":
                    reference = make_white_reference(images[view])
                    walk_reference_name = await upload_comfy_reference(client, reference, get_comfy_url())
                elif asset_type == "turnaround" and view.startswith("combat_") and view != "combat_4":
                    reference = make_white_reference(images[view])
                    combat_reference_name = await upload_comfy_reference(client, reference, get_comfy_url())
            return optimized, images
    except HTTPException as exc:
        if optimized is None:
            raise
        raise HTTPException(
            exc.status_code,
            exc.detail,
            headers={**(exc.headers or {}), **prompt_headers()},
        ) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Zeitüberschreitung bei Ollama oder ComfyUI.", headers=prompt_headers()) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            502,
            f"Dienstfehler ({exc.response.status_code}): {exc.response.text[:500]}",
            headers=prompt_headers(),
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            502,
            f"Ollama oder ComfyUI ist nicht erreichbar: {exc}",
            headers=prompt_headers(),
        ) from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(
            502,
            "Ungültige Antwort von Ollama oder ComfyUI.",
            headers=prompt_headers(),
        ) from exc
