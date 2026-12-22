"""Pose-controlled, image-conditioned SDXL sprites. No LoRA is required."""

import copy
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw


MODEL_FILES = {
    "controlnet": {
        "node": "ControlNetLoader", "input": "control_net_name",
        "name": "xinsir-openpose-sdxl-1.0.safetensors",
        "url": "https://huggingface.co/xinsir/controlnet-openpose-sdxl-1.0/resolve/main/diffusion_pytorch_model.safetensors",
        "sha256": "b8524e557a7df60d081f5d4a0eb109967d107df217943bf88c2d99b9ebcc06c5",
    },
    "ipadapter": {
        "node": "IPAdapterModelLoader", "input": "ipadapter_file",
        "name": "ip-adapter-plus_sdxl_vit-h.safetensors",
        "url": "https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors",
        "sha256": "3f5062b8400c94b7159665b21ba5c62acdcd7682262743d7f2aefedef00e6581",
    },
    "clip_vision": {
        "node": "CLIPVisionLoader", "input": "clip_name",
        "name": "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
        "url": "https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors",
        "sha256": "6ca9667da1ca9e0b0f75e46bb030f7e011f44f86cbfb8d5a36590fcd7507b030",
    },
}
IPADAPTER_REPO = "https://github.com/cubiq/ComfyUI_IPAdapter_plus.git"
IPADAPTER_COMMIT = "a0f451a5113cf9becb0847b92884cb10cbdec0ef"
WORKFLOW_PATH = Path(__file__).with_name("workflow_sprites_api.json")


def load_sprite_workflow():
    return json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))


def sprite_dependencies(object_info):
    """Return actionable missing requirements and actual model paths (including subfolders)."""
    missing, models = [], {}
    required = {node["class_type"] for node in load_sprite_workflow().values()}
    for kind in sorted(required - object_info.keys()):
        missing.append(f"ComfyUI-Node {kind}" + (
            " (ComfyUI_IPAdapter_plus installieren und ComfyUI neu starten)"
            if kind.startswith("IPAdapter") else ""
        ))
    for folder, spec in MODEL_FILES.items():
        entries = object_info.get(spec["node"], {}).get("input", {}).get("required", {}).get(spec["input"], [[]])[0]
        names = entries if isinstance(entries, list) else []
        match = next((name for name in names if name.replace("\\", "/").split("/")[-1] == spec["name"]), None)
        if match:
            models[folder] = match
        else:
            missing.append(f"models/{folder}/{spec['name']}")
    return missing, models


# OpenPose COCO-18 joint ordering and RGB limb colors, matching the ControlNet annotator.
COLORS = [(255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0),
          (170, 255, 0), (85, 255, 0), (0, 255, 0), (0, 255, 85),
          (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255),
          (0, 0, 255), (85, 0, 255), (170, 0, 255), (255, 0, 255),
          (255, 0, 170), (255, 0, 85)]
LIMBS = [(1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7), (1, 8),
         (8, 9), (9, 10), (1, 11), (11, 12), (12, 13), (1, 0),
         (0, 14), (14, 16), (0, 15), (15, 17)]
FRONT = [(256, 105), (256, 155), (215, 164), (200, 230), (188, 290),
         (297, 164), (312, 230), (324, 290), (232, 280), (225, 365),
         (215, 448), (280, 280), (287, 365), (297, 448), (246, 98),
         (266, 98), (232, 105), (280, 105)]
SIDE = [(280, 105), (256, 155), (240, 165), (228, 230), (240, 290),
        (270, 165), (285, 230), (296, 285), (246, 280), (237, 365),
        (242, 448), (266, 280), (278, 365), (295, 448), (282, 98),
        None, (262, 105), None]


def pose_points(view):
    """Deterministic authored poses, all sharing a 512px canvas and a fixed ground line."""
    if view == "front":
        return list(FRONT)
    if view == "back":
        points = list(FRONT)
        for index in (0, 14, 15, 16, 17):
            points[index] = None
        return points
    points = list(SIDE)
    changes = {
        "right": {}, "left": {},
        "idle_1": {},
        "idle_2": {0: (280, 101), 1: (256, 151), 3: (224, 225), 4: (236, 280), 6: (289, 225), 7: (300, 280)},
        "idle_3": {0: (277, 108), 1: (254, 158), 3: (226, 235), 4: (234, 295), 6: (281, 235), 7: (292, 295)},
        "idle_4": {0: (279, 104), 1: (255, 154), 3: (227, 228), 4: (238, 286), 6: (287, 228), 7: (298, 283)},
        "walk_1": {3: (212, 210), 4: (185, 265), 6: (302, 210), 7: (330, 260),
                   9: (285, 350), 10: (337, 448), 12: (218, 350), 13: (170, 440)},
        "walk_2": {3: (231, 228), 4: (253, 290), 6: (280, 230), 7: (265, 290),
                   9: (253, 365), 10: (268, 448), 12: (300, 330), 13: (230, 380)},
        "walk_3": {3: (288, 212), 4: (322, 260), 6: (232, 218), 7: (190, 265),
                   9: (210, 355), 10: (171, 440), 12: (300, 350), 13: (346, 448)},
        "walk_4": {3: (239, 226), 4: (269, 285), 6: (279, 224), 7: (253, 286),
                   9: (302, 330), 10: (226, 382), 12: (268, 365), 13: (282, 448)},
        "combat_1": {3: (193, 169), 4: (204, 100), 6: (280, 214), 7: (318, 178),
                     9: (207, 358), 10: (183, 448), 12: (307, 355), 13: (329, 448)},
        "combat_2": {0: (309, 141), 1: (288, 190), 2: (265, 200), 3: (321, 213), 4: (405, 215),
                     5: (298, 198), 6: (343, 210), 7: (418, 213), 8: (253, 292), 11: (275, 292),
                     9: (213, 360), 10: (169, 448), 12: (337, 350), 13: (355, 448)},
        "combat_3": {0: (286, 130), 1: (267, 179), 3: (295, 250), 4: (351, 315),
                     6: (323, 249), 7: (370, 310), 9: (224, 362), 10: (190, 448), 12: (312, 354), 13: (342, 448)},
        "combat_4": {0: (276, 118), 1: (255, 168), 3: (214, 240), 4: (270, 260),
                     6: (296, 237), 7: (319, 194), 9: (230, 365), 10: (207, 448), 12: (299, 362), 13: (318, 448)},
    }
    if view not in changes:
        raise ValueError(f"Unknown sprite pose: {view}")
    for index, point in changes[view].items():
        points[index] = point
    # Keep visible eye/ear attached when the head moves.
    dx, dy = points[0][0] - SIDE[0][0], points[0][1] - SIDE[0][1]
    for index in (14, 16):
        points[index] = (SIDE[index][0] + dx, SIDE[index][1] + dy)
    if view == "left":
        points = [(512 - point[0], point[1]) if point else None for point in points]
    return points


def render_pose(view):
    points = [(point[0] * 2, point[1] * 2) if point else None for point in pose_points(view)]
    canvas = Image.new("RGB", (1024, 1024), "black")
    draw = ImageDraw.Draw(canvas)
    for index, (start, end) in enumerate(LIMBS):
        if points[start] and points[end]:
            draw.line((points[start], points[end]), fill=tuple(round(c * 0.6) for c in COLORS[index]), width=24)
    for index, point in enumerate(points):
        if point:
            x, y = point
            draw.ellipse((x - 12, y - 12, x + 12, y + 12), fill=COLORS[index])
    output = io.BytesIO()
    canvas.save(output, "PNG")
    return output.getvalue()


def build_sprite_workflow(template, checkpoint, models, prompt, negative, pose_name, reference_name, seed, retry=False):
    graph = copy.deepcopy(template)
    graph["checkpoint"]["inputs"]["ckpt_name"] = checkpoint
    graph["positive"]["inputs"]["text"] = prompt
    graph["negative"]["inputs"]["text"] = negative
    graph["pose_image"]["inputs"]["image"] = pose_name
    graph["controlnet"]["inputs"]["control_net_name"] = models["controlnet"]
    graph["sampler"]["inputs"]["seed"] = seed
    graph["pose_control"]["inputs"]["strength"] = 1.2 if retry else 1.0
    if reference_name:
        graph["reference_image"]["inputs"]["image"] = reference_name
        graph["ipadapter_loader"]["inputs"]["ipadapter_file"] = models["ipadapter"]
        graph["clip_vision"]["inputs"]["clip_name"] = models["clip_vision"]
        graph["identity"]["inputs"]["weight"] = 0.65 if retry else 0.8
    else:
        # The initial sprite is text + pose controlled, with no image reference yet.
        graph["sampler"]["inputs"]["model"] = ["checkpoint", 0]
        for key in ("reference_image", "ipadapter_loader", "clip_vision", "identity"):
            del graph[key]
    return graph


SPRITE_GRID_SIZE = 128
SPRITE_PALETTE_SIZE = 96


def reference_palette(data):
    """Use only the first character's foreground colors for the entire sprite set."""
    with Image.open(io.BytesIO(data)) as source:
        small = source.convert("RGBA").resize((SPRITE_GRID_SIZE, SPRITE_GRID_SIZE), Image.Resampling.BOX)
    colors = [pixel[:3] for pixel in small.getdata() if pixel[3] >= 128]
    if not colors:
        raise ValueError("Das Referenzsprite ist leer.")
    strip = Image.new("RGB", (len(colors), 1))
    strip.putdata(colors)
    return strip.quantize(colors=SPRITE_PALETTE_SIZE, dither=Image.Dither.NONE)


def pixelize_sprite(data, palette=None):
    """Keep the shared canvas/ground line; never rescale each pose by its bounding box."""
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA").resize((SPRITE_GRID_SIZE, SPRITE_GRID_SIZE), Image.Resampling.BOX)
    # Threshold alpha on the small grid to avoid semi-transparent pixel edges.
    image.putalpha(image.getchannel("A").point(lambda a: 255 if a >= 128 else 0))
    if not image.getchannel("A").getbbox():
        raise ValueError("Das erzeugte Sprite ist leer.")
    if palette is not None:
        alpha = image.getchannel("A")
        image = image.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE).convert("RGBA")
        image.putalpha(alpha)
    image = image.resize((512, 512), Image.Resampling.NEAREST)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def near_duplicate(first, second):
    """Compare foreground pixels, ignoring the large empty background. Not an identity/pose evaluator."""
    pixels = []
    for data in (first, second):
        with Image.open(io.BytesIO(data)) as image:
            pixels.append(list(image.convert("RGBA").resize((64, 64), Image.Resampling.NEAREST).getdata()))
    foreground = [(a, b) for a, b in zip(*pixels) if a[3] or b[3]]
    if not foreground:
        return True
    error = sum(1.0 if bool(a[3]) != bool(b[3]) else sum(abs(a[i] - b[i]) for i in range(3)) / 765
                for a, b in foreground) / len(foreground)
    return error < 0.025
