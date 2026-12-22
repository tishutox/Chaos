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
from fastapi.responses import JSONResponse, Response, StreamingResponse
import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sprite_cutout import InvalidCutout, character_mask, has_cyan_costume, model_available, validate_silhouette
from sprite_pipeline import (
    build_sprite_workflow, load_sprite_workflow, near_duplicate,
    pixelize_sprite, reference_palette, render_pose, sprite_dependencies,
)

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
    "Describe identity only; style and background are added separately. Translate 'Umhang' "
    "as cape, not robe. Express exclusions positively: 'without helmet' becomes 'bareheaded, visible hair'. "
    "Keep it under 30 words (comma-separated tags). "
    "Return only the English image prompt tags, without explanation or markdown."
)

BACKGROUND_SYSTEM_PROMPT = (
    "You translate and expand game background concepts into short, precise visual "
    "English tags for Stable Diffusion. Describe only a distant wide establishing shot "
    "of a horizontal pixel-art game environment, viewed from a pulled-back camera. "
    "Show clear atmospheric depth, small landmarks in the distance, a horizon in the upper half, "
    "and level terrain in the bottom third. Place all scenery behind the walking path. "
    "Always include a clearly visible continuous horizontal walking path across the entire "
    "image from left edge to right edge, near the bottom, viewed from the side. "
    "Adapt its material to the scene: dirt trail, cobblestone street, sand track or paved walkway. "
    "The path must be flat, wide and empty, never a road receding toward the horizon. "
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

BACKGROUND_NEGATIVE_PROMPT = (
    "(people:1.5), (characters:1.5), (creatures:1.4), person, character silhouette, "
    "foreground subject, text, letters, logo, watermark, sprite sheet, collage, grid, "
    "multiple panels, frame, isolated object, white background, transparent background, "
    "close-up, zoomed-in camera, obstructed ground, cluttered center stage, large foreground objects, "
    "steep slope, cliff, blur, blurry, indistinct, messy composition, low detail, "
    "(blocked path:1.5), broken walkway, gaps in path, stairs, obstacles on path, "
    "vertical road, diagonal road, road receding into distance, winding path into horizon"
)

TURNAROUND_VIEWS = {
    "right": "(single right-facing side profile:1.5), facing right, clear side silhouette, relaxed standing pose",
}

WALK_FRAME_PROMPTS = {
    "walk_1": "right-facing side profile, dynamic walk cycle contact keyframe, left leg far forward with bent knee and planted foot, right leg extended far behind, left arm back and right arm forward, clearly separated limbs",
    "walk_2": "right-facing side profile, walk cycle passing keyframe, both legs close under the hips, rear knee lifted high, front foot flat, arms crossing past the torso in mid-swing, clearly different silhouette from contact pose",
    "walk_3": "right-facing side profile, opposite contact keyframe, right leg far forward with bent knee and planted foot, left leg extended far behind, right arm back and left arm forward, clearly separated limbs",
    "walk_4": "right-facing side profile, opposite passing keyframe, front knee lifted high, trailing heel raised behind, torso bobbing upward, arms reversed from previous passing pose",
}

def build_character_views():
    return {**TURNAROUND_VIEWS, **WALK_FRAME_PROMPTS}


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


def studio_mask(rgb):
    """Estimate the backdrop just inside the frame, ignoring thin export borders."""
    height, width = rgb.shape[:2]
    pad = max(1, width // 40)
    edges = np.concatenate((rgb[:, pad:2*pad], rgb[:, -2*pad:-pad]), axis=1)
    color = np.median(edges, axis=1).astype(np.int16)
    # A cape or a hat may reach one edge. Do not average it into the backdrop.
    sides = np.stack([np.median(part, axis=1) for part in np.split(edges, 2, axis=1)])
    typical = np.median(color, axis=0)
    disputed = np.abs(sides[0] - sides[1]).max(axis=1) > 24
    closest = np.abs(sides - typical).max(axis=2).argmin(axis=0)
    color[disputed] = sides[closest[disputed], np.flatnonzero(disputed)]
    deviation = np.abs(edges.astype(np.int16) - color[:, None]).max(axis=2)
    tolerance = np.clip(np.percentile(deviation, 95, axis=1) + 10, 14, 42)
    tolerance[disputed] = 24
    distance = np.abs(rgb.astype(np.int16) - color[:, None]).max(axis=2)
    # Ignore subtle color casts in smooth studio backgrounds.
    colorful = np.ptp(color, axis=1) > 12
    tolerance[colorful] = np.maximum(tolerance[colorful], 28)
    mask = (distance > tolerance[:, None]).astype(np.uint8)
    # A narrow frame can have a different color from the actual backdrop.
    border = max(1, min(height, width) // 128)
    mask[:border] = mask[-border:] = 0
    mask[:, :border] = mask[:, -border:] = 0

    # Close breaks in the outline before finding the outside. Avoid sealing
    # large openings between legs, weapons and capes below the hips.
    radius = max(1, round(min(height, width) / 80))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel,
                              borderType=cv2.BORDER_CONSTANT, borderValue=0)
    # Pale breastplates can be open at the waist. Bridge short horizontal
    # gaps only in the central torso, not across the stride or out to a staff.
    torso = np.s_[height//4:height*3//5, width*2//5:width*3//5]
    bridge = cv2.morphologyEx(closed, cv2.MORPH_CLOSE,
                              np.ones((1, max(3, width // 10)), np.uint8))
    closed[torso] = bridge[torso]
    count, labels, stats, _ = cv2.connectedComponentsWithStats(1 - closed, connectivity=4)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if x and y and x+w < width and y+h < height:
            if y+h <= height * .64 or area < mask.size * .001:
                closed[labels == label] = 1

    # Remove thin horizontal ground strokes where there is no leg above.
    foot = int(height * .78)
    depth = max(1, height // 40)
    horizontal = cv2.morphologyEx(closed, cv2.MORPH_OPEN,
                                  np.ones((1, max(3, width // 10)), np.uint8))
    support = cv2.dilate(closed, np.ones((1, max(1, width // 40)), np.uint8))
    unsupported = (horizontal[foot:] > 0) & (support[foot-depth:height-depth] == 0)
    closed[foot:][unsupported] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(closed)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if (x <= radius or x+w >= width-radius) and w < width * .04:
            closed[labels == label] = 0
        elif y >= foot and h < depth and (w > 3*h or area < mask.size * .0005):
            closed[labels == label] = 0
    return closed


def ensure_transparent_png(data, *, single_character=False, remove_cyan_ghost=False):
    """Segment generated poses before palette selection and pixelization."""
    with Image.open(io.BytesIO(data)) as source:
        rgba = np.array(source.convert("RGBA"))
    rgb = np.ascontiguousarray(rgba[:, :, :3])
    alpha = rgba[:, :, 3].copy()
    if single_character:
        # Never color-key an existing cutout: the costume itself may be white.
        mask = (character_mask(rgb, remove_cyan_ghost=remove_cyan_ghost)
                if alpha.all() else (alpha > 0).astype(np.uint8))
        validate_silhouette(mask)
        alpha = mask * 255
    else:
        alpha = _studio_alpha(rgb, alpha)
    rgba[:, :, 3] = alpha
    rgba[alpha == 0, :3] = 0
    output = io.BytesIO()
    Image.fromarray(rgba).save(output, "PNG")
    return output.getvalue()


def _studio_alpha(rgb, alpha):
    """Color-based extraction for legacy sheets with multiple sprites."""
    height, width = alpha.shape
    opaque = alpha > 0
    if opaque.all() and min(height, width) >= 64:
        alpha[studio_mask(rgb) == 0] = 0
    else:
        light = (cv2.inRange(rgb, (205, 205, 205), (255, 255, 255)) > 0) & opaque
        _, labels = cv2.connectedComponents(light.astype(np.uint8), connectivity=4)
        boundary = cv2.dilate((~opaque).astype(np.uint8), np.ones((3, 3), np.uint8))
        boundary[[0, -1], :] = 1
        boundary[:, [0, -1]] = 1
        outer = np.unique(labels[boundary > 0])
        alpha[np.isin(labels, outer[outer != 0])] = 0

    # A floor often shares a color with the costume. Work only in a low,
    # horizontally extended region, never with a global color replacement.
    lower_start = int(height * 0.70)
    for y in range(lower_start, height):
        xs = np.flatnonzero(alpha[y])
        if len(xs) < max(4, width * 0.45):
            continue
        left, right = int(xs[0]), int(xs[-1])
        edge_colors = rgb[y, [left, right]].astype(np.int16)
        if np.max(np.abs(edge_colors[0] - edge_colors[1])) > 32:
            continue
        similar = np.max(np.abs(rgb[y].astype(np.int16) - edge_colors[0]), axis=1) <= 32
        if np.count_nonzero(similar & (alpha[y] > 0)) < (right - left + 1) * 0.65:
            continue
        # Flood just this floor color in the lower region. Boots of a different
        # color remain foreground even when they touch the floor.
        candidate = ((np.max(np.abs(rgb.astype(np.int16) - edge_colors[0]), axis=2) <= 32)
                     & (alpha > 0)).astype(np.uint8)
        candidate[:lower_start] = 0
        _, floor_labels = cv2.connectedComponents(candidate, connectivity=8)
        floor_id = floor_labels[y, left]
        if floor_id:
            alpha[floor_labels == floor_id] = 0

    # Remove detached flat shadows/islands, but retain small hands/equipment.
    mask = (alpha > 0).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if (y >= height * 0.70 and w >= width * 0.25
                and w >= h * 4 and h <= height * 0.15):
            alpha[labels == label] = 0

    return alpha


def normalize_png(data):
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def ensure_horizontal_path(data):
    """Composite a continuous pixel-art walking lane into the exported backdrop.

    The canvas animation places feet at 500/540 of the scene height. Cover that
    baseline with a flat lane, rather than trusting a text-to-image road layout.
    """
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    width, height = image.size
    if min(width, height) < 32:
        return normalize_png(data)
    # Work on the same coarse pixel grid used by the background workflow.
    grid_width, grid_height = max(1, width // 8), max(1, height // 8)
    pixels = np.array(image.resize((grid_width, grid_height), Image.Resampling.NEAREST))
    top = int(grid_height * 0.82)
    sample = pixels[top:, :, :3].reshape(-1, 3).astype(np.int16)
    warm = sample[(sample[:, 0] > sample[:, 1] + 8)
                  & (sample[:, 1] > sample[:, 2] + 8)
                  & (sample[:, 0] > 100)]
    # Keep the local light and hue, even on snow or in night scenes.
    terrain = np.median(sample, axis=0)
    if len(warm) >= max(8, len(sample) * 0.08):
        base = np.median(warm, axis=0)
    else:
        base = terrain * 0.65 + terrain.mean() * 0.35
        base += 22 if terrain.mean() < 175 else -24
    rng = np.random.default_rng(42)
    lane_height = grid_height - top
    # Blend only the upper shoulder. The path continues past the bottom edge.
    y = (np.arange(top, grid_height)[:, None] + 0.5) / grid_height
    def clusters(rows, span):
        noise = rng.uniform(-1, 1, (rows, max(1, grid_width // span)))
        return cv2.resize(noise, (grid_width, rows), interpolation=cv2.INTER_NEAREST)

    upper = 0.863 + clusters(1, 5) * 0.014 + clusters(1, 1) * 0.009
    distance = y - upper
    blend = np.clip((distance + 0.026) / 0.039, 0, 1)
    ground = pixels[top:, :, :3].astype(float)
    light = cv2.blur(ground.mean(axis=2), (13, lane_height))
    shade = np.clip(light - light.mean(), -45, 45) * 0.45
    texture = clusters(lane_height, 4) * 9 + clusters(lane_height, 1) * 4
    lane = base + (shade + texture)[..., None]
    lane *= np.where(distance < 0.012, 0.81, 1.0)[..., None]
    mixed = ground + (lane - ground) * blend[..., None]
    pixels[top:, :, :3] = np.clip(mixed, 0, 255).astype(np.uint8)
    pixels[top:, :, 3][blend > 0] = 255
    # Replace only the lane; preserve the generated landscape above it exactly.
    overlay = Image.fromarray(pixels).resize(image.size, Image.Resampling.NEAREST)
    lane_top = (top * height + grid_height - 1) // grid_height
    image.paste(overlay.crop((0, lane_top, width, height)), (0, lane_top))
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
    is_xl = "xl" in ckpt_name.lower() or ckpt_name.replace("\\", "/").split("/")[-1].lower() == "pixel art diffusion ii.safetensors"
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
    is_xl = "xl" in ckpt_name.lower() or ckpt_name.replace("\\", "/").split("/")[-1].lower() == "pixel art diffusion ii.safetensors"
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
            "keep_alive": 0,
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
                errors = [event[1] for event in status.get("messages", [])
                          if isinstance(event, list) and len(event) == 2 and event[0] == "execution_error"]
                error = errors[-1] if errors else {}
                detail = str(error.get("exception_message", "Unbekannter Ausführungsfehler"))[:1000]
                raise HTTPException(502, f"ComfyUI-Workflow fehlgeschlagen, Node {error.get('node_type', '?')}: {detail}")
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
    result["sprite_pipeline"] = {"ready": False, "missing": ["ComfyUI ist nicht erreichbar."]}
    if result.get("comfyui"):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{comfy_url}/object_info")
                response.raise_for_status()
                missing, _ = sprite_dependencies(response.json())
                if not model_available():
                    missing.append("Lokale Freistellung: isnet-general-use.onnx (setup_sprite_models.py ausführen)")
                if not result.get("checkpoint"):
                    missing.append("Konfigurierter SDXL-Checkpoint fehlt.")
                if not result.get("ollama"):
                    missing.append("Ollama ist nicht erreichbar.")
                result["sprite_pipeline"] = {"ready": not missing, "missing": missing}
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            result["sprite_pipeline"] = {"ready": False, "missing": [str(exc)]}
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
    optimized, images = await generate_sprite_images(request)
    return JSONResponse(turnaround_payload(optimized, images),
                        headers={"X-Generated-Prompt": quote(optimized, safe="")})


def turnaround_payload(optimized, images):
    return {
            "ollama_prompt": optimized,
            **{
                view: base64.b64encode(images[view]).decode("ascii")
                for view in TURNAROUND_VIEWS
            },
            "walk_frames": [
                base64.b64encode(images[f"walk_{index}"]).decode("ascii")
                for index in range(1, 5)
            ],
    }


@app.post("/generate-turnaround-stream")
async def generate_turnaround_stream(request: GenerateRequest):
    async def stream():
        events = asyncio.Queue()

        async def generate():
            try:
                optimized, images = await generate_sprite_images(
                    request, on_reference=lambda png: events.put_nowait(
                        {"preview": base64.b64encode(png).decode("ascii")}))
                events.put_nowait({"result": turnaround_payload(optimized, images)})
            except HTTPException as exc:
                events.put_nowait({"error": exc.detail})
            finally:
                events.put_nowait(None)

        task = asyncio.create_task(generate())
        try:
            while (event := await events.get()) is not None:
                yield json.dumps(event) + "\n"
            await task
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(stream(), media_type="application/x-ndjson")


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


class DialogueCharacter(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(max_length=2000)


class DialogueRequest(BaseModel):
    keywords: str = Field(min_length=1, max_length=2000)
    characters: list[DialogueCharacter] = Field(min_length=1, max_length=4)


@app.post("/generate-dialogue")
async def generate_dialogue(request: DialogueRequest):
    if not request.keywords.strip():
        raise HTTPException(422, "Bitte Stichwörter für den Dialog eingeben.")
    names = [character.name for character in request.characters]
    schema = {"type": "object", "properties": {"lines": {"type": "array", "minItems": 4,
        "maxItems": 16, "items": {"type": "object", "properties": {
            "speaker": {"type": "string", "enum": names},
            "text": {"type": "string", "minLength": 1, "maxLength": 180}},
            "required": ["speaker", "text"], "additionalProperties": False}}},
        "required": ["lines"], "additionalProperties": False}
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            response = await client.post(f"{get_ollama_url()}/api/chat", json={
                "model": get_ollama_model(), "stream": False, "keep_alive": 0, "format": schema,
                "messages": [{"role": "system", "content":
                    "Schreibe einen zusammenhängenden deutschen Dialog mit 4 bis 16 kurzen Sätzen. "
                    "Nutze die Stichwörter als Handlung und die Figurenbeschreibungen als Kontext. "
                    "Vermeide Metakommentare zur Animation oder zur Bewegungsrichtung. "
                    "Jeder Eintrag ist genau eine "
                    "Sprecherzeile, maximal 180 Zeichen. Alle Figuren sollen zu Wort kommen. "
                    "Antworte ausschließlich im vorgegebenen JSON-Format."},
                    {"role": "user", "content": json.dumps(request.model_dump(), ensure_ascii=False)}]})
            response.raise_for_status()
            lines = json.loads(response.json()["message"]["content"])["lines"]
            if not isinstance(lines, list) or not 4 <= len(lines) <= 16 or any(
                not isinstance(line, dict) or line.get("speaker") not in names
                or not isinstance(line.get("text"), str) or not line["text"].strip()
                or len(line["text"]) > 180 for line in lines
            ):
                raise ValueError("Ungültige Sprecher oder Dialogzeilen")
            return {"lines": [{"speaker": line["speaker"], "text": line["text"].strip()} for line in lines]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, f"Ollama-Dialog konnte nicht erstellt werden: {exc}") from exc


async def generate_sprite_images(request, on_reference=None):
    """One design prompt and raw reference, then independent pose-controlled frames."""
    if not request.prompt.strip():
        raise HTTPException(422, "Bitte eine Asset-Idee eingeben.")
    optimized = None
    try:
        template = load_sprite_workflow()
        async with httpx.AsyncClient(timeout=600.0) as client:
            comfy_url = get_comfy_url()
            response = await client.get(f"{comfy_url}/object_info")
            response.raise_for_status()
            missing, models = sprite_dependencies(response.json())
            if not model_available():
                missing.append("Lokale Freistellung: isnet-general-use.onnx")
            if missing:
                raise HTTPException(503, "Sprite-Generierung noch nicht eingerichtet: " + "; ".join(missing)
                                    + ". setup_sprite_models.py ausführen, dann ComfyUI neu starten.")
            checkpoint = await pick_checkpoint(client, comfy_url, template)
            optimized = await expand_prompt(client, request.prompt.strip())
            negative = ", ".join(filter(None, (
                "blurry, photo, 3d render, cropped, text, watermark, extra limbs, missing limbs",
                "(detailed background:1.5), forest scenery, trees, buildings, landscape, floor line",
                "colored silhouette behind character, colored cast shadow, ghost figure",
                CHARACTER_NEGATIVE_PROMPT, request.negative_prompt.strip(),
            )))
            seed = random.randint(0, 2**63 - 2)
            images, reference_name, palette = {}, None, None
            remove_cyan_ghost = False
            for view, pose_prompt in build_character_views().items():
                pose_name = await upload_comfy_reference(client, render_pose(view), comfy_url)
                active_reference = reference_name
                # Put the pose before long style text; keep the exact identity description
                # in every frame. The adapter receives the original 1024px image.
                positive = ", ".join(filter(None, (
                    "(strict right-facing side profile:1.6), nose pointing toward the right edge",
                    pose_prompt, "pixel art, full body, solo character, (plain white backdrop:1.5)", optimized,
                    "same costume, same colors, same equipment, fixed camera distance",
                    sanitize_character_base_prompt(request.base_prompt),
                    "opaque, solid pure white background",
                )))
                for attempt in range(2):
                    graph = build_sprite_workflow(
                        template, checkpoint, models, positive,
                        negative + ", (left-facing profile:1.6), (looking left:1.4), "
                        "facing away, front view, facing viewer", pose_name,
                        active_reference, seed + attempt, retry=bool(attempt),
                    )
                    raw = await run_local_comfy(client, graph, comfy_url, "output")
                    try:
                        cleaned = await asyncio.to_thread(
                            ensure_transparent_png, raw, single_character=True,
                            remove_cyan_ghost=remove_cyan_ghost,
                        )
                    except InvalidCutout as exc:
                        if not attempt:
                            continue
                        raise HTTPException(502, f"Frame {view}: {exc} Bitte erneut generieren.") from exc
                    if palette is None:
                        palette = reference_palette(cleaned)
                    candidate = pixelize_sprite(cleaned, palette)
                    comparison_keys = [key for key in images if key in ("front", "right") or key.split("_")[0] == view.split("_")[0]]
                    repeated = view.startswith(("walk_", "combat_")) and any(
                        near_duplicate(candidate, images[key]) for key in comparison_keys
                    )
                    if not repeated:
                        break
                    if attempt:
                        raise HTTPException(502, f"Frame {view} bleibt trotz Posensteuerung nahezu identisch. "
                                            "Die Sequenz wurde nicht als erfolgreiche Animation übernommen. Bitte erneut generieren.")
                images[view] = candidate
                if reference_name is None:
                    with Image.open(io.BytesIO(cleaned)) as reference:
                        rgba = np.asarray(reference.convert("RGBA"))
                    remove_cyan_ghost = not has_cyan_costume(rgba[:, :, :3], rgba[:, :, 3] > 0)
                    if on_reference:
                        on_reference(candidate)
                    reference_name = await upload_comfy_reference(client, make_white_reference(cleaned), comfy_url)
            return optimized, images
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={
            **(exc.headers or {}), **({"X-Generated-Prompt": quote(optimized, safe="")} if optimized else {}),
        }) from exc
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError, cv2.error) as exc:
        raise HTTPException(502, f"Sprite-Generierung fehlgeschlagen: {exc}", headers=(
            {"X-Generated-Prompt": quote(optimized, safe="")} if optimized else {}
        )) from exc


async def generate_images(request, views, asset_type="character"):
    """Basic text-to-image for individual assets and backgrounds."""
    prompt = request.prompt.strip()
    if not prompt:
        raise HTTPException(422, "Bitte eine Asset-Idee eingeben.")
    workflow, node_id, output_id = load_workflow()
    optimized = None

    def prompt_headers():
        return {"X-Generated-Prompt": quote(optimized, safe="")} if optimized is not None else {}

    try:
        async with httpx.AsyncClient(timeout=600.0) as client:
            system_prompt = BACKGROUND_SYSTEM_PROMPT if asset_type == "background" else SYSTEM_PROMPT
            optimized = await expand_prompt(client, prompt, system_prompt)
            comfy_url = get_comfy_url()
            checkpoint = await pick_checkpoint(client, comfy_url, workflow)
            seed = random.randint(0, 2**63 - 1)
            images = {}
            for view, view_prompt in views.items():
                view_workflow = copy.deepcopy(workflow)
                if asset_type == "background":
                    final_prompt = ", ".join(part for part in (
                        "(continuous horizontal walking path from left edge to right edge:1.5), "
                        "path parallel to the lower image border, side-view pixel art",
                        optimized,
                        "distant wide establishing shot, horizon in upper half, layered scenery behind path, "
                        "flat unobstructed playable ground plane in bottom third, environment only",
                    ) if part)
                    apply_background_resolution(view_workflow, checkpoint)
                    apply_negative_prompt(view_workflow, request.negative_prompt, BACKGROUND_NEGATIVE_PROMPT)
                else:
                    final_prompt = ", ".join(part for part in (
                        "pixel art, game asset character", optimized,
                        "(solo character:1.4), (single character:1.4), (one full-body pose:1.3)",
                        view_prompt, "centered portrait, isolated",
                        sanitize_character_base_prompt(request.base_prompt),
                        "opaque, solid pure white background, no transparency",
                    ) if part)
                    apply_checkpoint(view_workflow, checkpoint)
                    apply_negative_prompt(view_workflow, request.negative_prompt)
                view_workflow[node_id]["inputs"]["text"] = final_prompt
                for node in view_workflow.values():
                    if isinstance(node, dict) and str(node.get("class_type", "")).startswith("KSampler"):
                        node.setdefault("inputs", {})["seed"] = seed
                data = await run_local_comfy(client, view_workflow, comfy_url, output_id)
                try:
                    images[view] = ensure_horizontal_path(data) if asset_type == "background" else extract_single_sprite(data)
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                    raise HTTPException(502, "ComfyUI hat kein gültiges PNG zurückgegeben.") from exc
            return optimized, images
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={**(exc.headers or {}), **prompt_headers()}) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Zeitüberschreitung bei Ollama oder ComfyUI.", headers=prompt_headers()) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Dienstfehler ({exc.response.status_code}): {exc.response.text[:500]}", headers=prompt_headers()) from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, f"Ollama oder ComfyUI ist nicht erreichbar: {exc}", headers=prompt_headers()) from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "Ungültige Antwort von Ollama oder ComfyUI.", headers=prompt_headers()) from exc
