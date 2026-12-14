import base64
import io
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import backend
from sprite_pipeline import (
    MODEL_FILES, build_sprite_workflow, load_sprite_workflow, near_duplicate,
    pixelize_sprite, pose_points, reference_palette, render_pose, sprite_dependencies,
)


def available_nodes():
    info = {node["class_type"]: {} for node in load_sprite_workflow().values()}
    for spec in MODEL_FILES.values():
        info[spec["node"]] = {"input": {"required": {spec["input"]: [[spec["name"]]]}}}
    info["CheckpointLoaderSimple"] = {"input": {"required": {"ckpt_name": [["Pixel Art Diffusion II.safetensors"]]}}}
    return info


def sprite_image(variant=0):
    image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((200, 80, 264, 440), fill=(80 + variant * 8, 40 + variant * 8, 50, 255))
    x, y = 264 + variant * 6, 120 + (variant % 4) * 64
    draw.rectangle((x, y, x + 40, y + 40), fill=(40, 80, 200, 255))
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


class SpritePipelineTests(unittest.TestCase):
    def test_motion_pose_maps_have_distinct_limb_positions_and_fixed_canvas(self):
        for prefix in ("walk", "combat"):
            poses = [render_pose(f"{prefix}_{index}") for index in range(1, 5)]
            self.assertEqual(len(set(poses)), 4)
            for data in poses:
                with Image.open(io.BytesIO(data)) as image:
                    self.assertEqual(image.size, (1024, 1024))
                    self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(pose_points("left")[0][0], 512 - pose_points("right")[0][0])

    def test_graph_uses_pose_for_both_conditions_and_image_for_identity_only(self):
        template = load_sprite_workflow()
        missing, models = sprite_dependencies(available_nodes())
        self.assertFalse(missing)
        first = build_sprite_workflow(template, "model", models, "prompt", "negative", "pose.png", None, 42)
        following = build_sprite_workflow(template, "model", models, "prompt", "negative", "step.png", "hero.png", 42)
        self.assertNotIn("identity", first)
        self.assertEqual(first["sampler"]["inputs"]["model"], ["checkpoint", 0])
        sampler = following["sampler"]["inputs"]
        self.assertEqual(sampler["model"], ["identity", 0])
        self.assertEqual(sampler["positive"], ["pose_control", 0])
        self.assertEqual(sampler["negative"], ["pose_control", 1])
        self.assertEqual(sampler["latent_image"], ["latent", 0])
        self.assertEqual(following["latent"]["class_type"], "EmptyLatentImage")
        self.assertEqual(following["reference_image"]["inputs"]["image"], "hero.png")
        self.assertEqual(following["pose_image"]["inputs"]["image"], "step.png")
        self.assertEqual(template["checkpoint"]["inputs"]["ckpt_name"], "Pixel Art Diffusion II.safetensors")

    def test_duplicate_check_ignores_empty_background_but_detects_limb_changes(self):
        first, changed = sprite_image(0), sprite_image(12)
        self.assertTrue(near_duplicate(first, first))
        self.assertFalse(near_duplicate(first, changed))
        with Image.open(io.BytesIO(pixelize_sprite(changed))) as result:
            self.assertEqual(result.size, (512, 512))
            self.assertEqual(result.getchannel("A").getbbox()[3], 440)

    def test_preflight_supports_model_subfolders_and_reports_missing_nodes(self):
        nodes = available_nodes()
        spec = MODEL_FILES["ipadapter"]
        nodes[spec["node"]]["input"]["required"][spec["input"]] = [["sprites/" + spec["name"]]]
        missing, models = sprite_dependencies(nodes)
        self.assertFalse(missing)
        self.assertTrue(models["ipadapter"].startswith("sprites/"))
        del nodes["IPAdapterAdvanced"]
        self.assertTrue(any("IPAdapterAdvanced" in item for item in sprite_dependencies(nodes)[0]))

    def test_frames_use_only_reference_palette_without_changing_alpha(self):
        palette = reference_palette(sprite_image(0))
        first = Image.open(io.BytesIO(pixelize_sprite(sprite_image(0), palette)))
        second = Image.open(io.BytesIO(pixelize_sprite(sprite_image(12), palette)))
        colors = {p[:3] for p in first.getdata() if p[3]}
        self.assertTrue({p[:3] for p in second.getdata() if p[3]} <= colors)
        self.assertIsNone(second.getchannel("A").crop((0, 0, 64, 64)).getbbox())


class SpriteEndpointTests(unittest.TestCase):
    def setUp(self):
        self.graphs, self.uploads, self.calls = [], [], []
        self.nodes = available_nodes()
        self.duplicate = False
        self.client = TestClient(backend.app)
        self.addCleanup(self.client.close)

    def handler(self, request):
        path = request.url.path
        self.calls.append(path)
        if path == "/object_info":
            return httpx.Response(200, json=self.nodes)
        if path == "/object_info/CheckpointLoaderSimple":
            return httpx.Response(200, json={"CheckpointLoaderSimple": self.nodes["CheckpointLoaderSimple"]})
        if path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "white armor, brown hair, yellow cape"}})
        if path == "/upload/image":
            self.uploads.append(request.content)
            return httpx.Response(200, json={"name": f"input-{len(self.uploads)}.png"})
        if path == "/prompt":
            self.graphs.append(json.loads(request.content)["prompt"])
            return httpx.Response(200, json={"prompt_id": str(len(self.graphs))})
        if path.startswith("/history/"):
            return httpx.Response(200, json={str(len(self.graphs)): {
                "status": {"completed": True},
                "outputs": {"output": {"images": [{"filename": "sprite.png"}]}},
            }})
        if path == "/view":
            return httpx.Response(200, content=sprite_image(0 if self.duplicate else len(self.graphs)))
        raise AssertionError(path)

    def generate(self):
        original_client = httpx.AsyncClient
        with patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(
            transport=httpx.MockTransport(self.handler), **kwargs
        )), patch.dict("os.environ", {"COMFY_CHECKPOINT": ""}):
            return self.client.post("/generate-turnaround", json={"prompt": "Ritter", "base_prompt": "transparent background"})

    def test_five_sprites_use_one_side_reference_with_individual_poses(self):
        result = self.generate()
        self.assertEqual(result.status_code, 200, result.text[:500])
        payload = result.json()
        self.assertEqual(len(self.graphs), 5)
        self.assertEqual(self.calls.count("/api/chat"), 1)
        self.assertEqual(len(self.uploads), 6)
        references = {g["reference_image"]["inputs"]["image"] for g in self.graphs[1:]}
        self.assertEqual(references, {"input-2.png"})
        poses = {g["pose_image"]["inputs"]["image"] for g in self.graphs}
        self.assertEqual(len(poses), 5)
        self.assertEqual(set(payload), {"right", "walk_frames", "ollama_prompt"})
        for graph in self.graphs:
            self.assertIn("white armor, brown hair, yellow cape", graph["positive"]["inputs"]["text"])
            self.assertNotIn("transparent background", graph["positive"]["inputs"]["text"])
        for sequence in ("walk_frames",):
            self.assertEqual(len(payload[sequence]), 4)
            self.assertTrue(all(base64.b64decode(frame).startswith(b'\x89PNG') for frame in payload[sequence]))

    def test_missing_dependency_fails_before_ollama_or_image_generation(self):
        del self.nodes["IPAdapterAdvanced"]
        result = self.generate()
        self.assertEqual(result.status_code, 503)
        self.assertIn("IPAdapterAdvanced", result.json()["detail"])
        self.assertEqual(self.calls, ["/object_info"])

    def test_duplicate_walk_frame_retries_once_then_reports_failure(self):
        self.duplicate = True
        result = self.generate()
        self.assertEqual(result.status_code, 502)
        self.assertIn("walk_1", result.json()["detail"])
        self.assertEqual(len(self.graphs), 3)
        self.assertGreater(self.graphs[-1]["pose_control"]["inputs"]["strength"], self.graphs[-2]["pose_control"]["inputs"]["strength"])
        self.assertEqual(self.graphs[-1]["reference_image"], self.graphs[-2]["reference_image"])


class DialogueEndpointTests(unittest.TestCase):
    def test_dialogue_uses_keywords_and_validates_speakers(self):
        client_type = httpx.AsyncClient
        captured = []
        lines = [{"speaker": "Der Held", "text": "Wo ist der Schatz?"}] * 4
        def handler(request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"message": {"content": json.dumps({"lines": lines})}})
        with TestClient(backend.app) as client, patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kw:
                client_type(transport=httpx.MockTransport(handler), **kw)):
            request = {"keywords": "Schatz", "characters": [{"name": "Der Held", "description": "Ritter"}]}
            response = client.post("/generate-dialogue", json=request)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["lines"], lines)
            self.assertIn("Schatz", captured[0]["messages"][1]["content"])
            self.assertIn("Ritter", captured[0]["messages"][1]["content"])
            lines[0] = {"speaker": "Unbekannt", "text": "Hallo"}
            self.assertEqual(client.post("/generate-dialogue", json=request).status_code, 502)
            request["keywords"] = "   "
            self.assertEqual(client.post("/generate-dialogue", json=request).status_code, 422)
