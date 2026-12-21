import io
import base64
import json
import os
import re
import tempfile
import unittest
from urllib.parse import unquote
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import backend


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = os.path.join(self.directory.name, "workflow.json")
        with open(path, "w", encoding="utf-8") as file:
            json.dump({
                "3": {"class_type": "KSampler", "inputs": {"positive": ["6", 0], "negative": ["15", 0]}},
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}},
                "15": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
                "17": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "test-checkpoint.safetensors"}},
                "1": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
                "18": {"class_type": "ImageScale", "inputs": {"upscale_method": "area", "width": 64, "height": 64}},
                "19": {"class_type": "ImageScale", "inputs": {"upscale_method": "nearest-exact", "width": 512, "height": 512}},
                "9": {"class_type": "SaveImage", "inputs": {}},
            }, file)
        img2img_path = os.path.join(self.directory.name, "workflow_img2img.json")
        with open(img2img_path, "w", encoding="utf-8") as file:
            json.dump({
                "3": {"class_type": "KSampler", "inputs": {
                    "positive": ["6", 0], "negative": ["15", 0], "latent_image": ["21", 0],
                }},
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}},
                "15": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
                "17": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "test-checkpoint.safetensors"}},
                "18": {"class_type": "ImageScale", "inputs": {"upscale_method": "area", "width": 64, "height": 64}},
                "19": {"class_type": "ImageScale", "inputs": {"upscale_method": "nearest-exact", "width": 512, "height": 512}},
                "22": {"class_type": "SaveImage", "inputs": {}},
                "20": {"class_type": "LoadImage", "inputs": {"image": "asset-reference-placeholder.png"}},
                "21": {"class_type": "VAEEncode", "inputs": {
                    "pixels": ["20", 0], "vae": ["17", 2],
                }},
            }, file)
        self.env = patch.dict(os.environ, {
            "COMFY_WORKFLOW": path, "COMFY_PROMPT_NODE_ID": "6",
            "COMFY_OUTPUT_NODE_ID": "9", "COMFY_CHECKPOINT": "test-checkpoint.safetensors",
            "COMFY_IMG2IMG_WORKFLOW": img2img_path,
            "COMFY_IMG2IMG_PROMPT_NODE_ID": "6",
            "COMFY_IMG2IMG_OUTPUT_NODE_ID": "22",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(backend.app)
        self.addCleanup(self.client.close)
        self.queued_workflow = None
        self.queued_workflows = []
        self.uploaded_references = []

    def png(self, mode="RGBA"):
        output = io.BytesIO()
        Image.new(mode, (2, 2)).save(output, "PNG")
        return output.getvalue()

    def run_pipeline(self, handler, negative_prompt="", path="/generate", base_prompt="centered", role=""):
        original_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(transport=transport, **kwargs)):
            return self.client.post(path, json={
                "prompt": "Schwert", "base_prompt": base_prompt,
                "negative_prompt": negative_prompt, "role": role,
            })

    def handler(self, request):
        if request.url.path == "/api/chat":
            data = json.loads(request.content)
            self.assertEqual(data["model"], "gemma3:4b")
            self.assertFalse(data["stream"])
            self.assertEqual(data["messages"][0]["content"], backend.SYSTEM_PROMPT)
            self.assertEqual(data["messages"][1]["content"], "Schwert")
            return httpx.Response(200, json={"message": {"content": "pixel art sword"}})
        if request.url.path == "/object_info/CheckpointLoaderSimple":
            return httpx.Response(200, json={
                "CheckpointLoaderSimple": {
                    "input": {
                        "required": {
                            "ckpt_name": [[
                                "test-checkpoint.safetensors",
                                "pixelartspritediffusion.safetensors",
                                "Pixel Art Diffusion II.safetensors",
                            ]],
                        },
                    },
                },
            })
        if request.url.path == "/prompt":
            self.queued_workflow = json.loads(request.content)["prompt"]
            self.queued_workflows.append(self.queued_workflow)
            return httpx.Response(200, json={"prompt_id": "job-1"})
        if request.url.path == "/upload/image":
            self.uploaded_references.append(request.content)
            return httpx.Response(200, json={
                "name": f"reference-{len(self.uploaded_references)}.png",
                "subfolder": "",
                "type": "input",
            })
        if request.url.path == "/history/job-1":
            output_node_id = "22" if "20" in self.queued_workflow else "9"
            return httpx.Response(200, json={"job-1": {
                "status": {"completed": True, "status_str": "success"},
                "outputs": {output_node_id: {
                    "images": [{"filename": "asset.png", "subfolder": "test", "type": "output"}],
                }},
            }})
        if request.url.path == "/view":
            self.assertEqual(request.url.params["subfolder"], "test")
            return httpx.Response(200, content=self.png())
        raise AssertionError(str(request.url))

    def test_pipeline_returns_png_and_replaces_only_positive_prompt(self):
        response = self.run_pipeline(self.handler)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(unquote(response.headers["x-generated-prompt"]), "pixel art sword")
        self.assertEqual(response.content, self.png())
        self.assertIn("single character:1.4", self.queued_workflow["6"]["inputs"]["text"])
        self.assertIn("solid pure white background", self.queued_workflow["6"]["inputs"]["text"])
        self.assertIn("sprite sheet", self.queued_workflow["15"]["inputs"]["text"])
        self.assertEqual(self.queued_workflow["9"]["class_type"], "SaveImage")

    def test_user_negative_prompt_is_applied_to_comfy_workflow(self):
        response = self.run_pipeline(self.handler, "red background, duplicate characters")
        self.assertEqual(response.status_code, 200)
        negative = self.queued_workflow["15"]["inputs"]["text"]
        self.assertIn("red background, duplicate characters", negative)
        self.assertIn("multiple characters:1.5", negative)
        self.assertIn("(ground:1.4), (floor:1.4), grass", negative)

    def test_generate_pair_returns_linked_front_and_back_pngs(self):
        with patch.dict(os.environ, {"COMFY_CHECKPOINT": "test-checkpoint.safetensors"}):
            response = self.run_pipeline(self.handler, path="/generate-pair")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["ollama_prompt"], "pixel art sword")
        self.assertEqual(set(payload) - {"ollama_prompt"}, {"front", "back"})
        for view in ("front", "back"):
            image = Image.open(io.BytesIO(base64.b64decode(payload[view])))
            self.assertEqual(image.size, (2, 2))
        front = self.queued_workflows[-2]
        back = self.queued_workflows[-1]
        self.assertIn("single front view", front["6"]["inputs"]["text"])
        self.assertIn("single rear view", back["6"]["inputs"]["text"])
        self.assertEqual(front["3"]["inputs"]["seed"], back["3"]["inputs"]["seed"])

    def test_character_prompt_forces_white_background_even_if_settings_conflict(self):
        response = self.run_pipeline(
            self.handler,
            path="/generate",
            base_prompt="isolated, centered, no background, transparent background",
        )
        self.assertEqual(response.status_code, 200)
        positive = self.queued_workflows[0]["6"]["inputs"]["text"]
        self.assertIn("opaque, solid pure white background", positive)
        self.assertNotIn("no background", positive)
        self.assertNotIn("transparent background", positive)

    def test_background_generation_uses_scene_prompts_and_preserves_the_image(self):
        def background_handler(request):
            if request.url.path == "/api/chat":
                data = json.loads(request.content)
                self.assertEqual(data["messages"][0]["content"], backend.BACKGROUND_SYSTEM_PROMPT)
                self.assertEqual(data["messages"][1]["content"], "Schwert")
                return httpx.Response(200, json={"message": {"content": "pixel art forest game background"}})
            return self.handler(request)

        with patch.dict(os.environ, {"COMFY_CHECKPOINT": "test-checkpoint.safetensors"}):
            response = self.run_pipeline(
                background_handler,
                negative_prompt="watermark",
                path="/generate-background",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(unquote(response.headers["x-generated-prompt"]), "pixel art forest game background")
        result = Image.open(io.BytesIO(response.content))
        self.assertEqual(result.size, (2, 2))
        positive = self.queued_workflow["6"]["inputs"]["text"]
        negative = self.queued_workflow["15"]["inputs"]["text"]
        latent = self.queued_workflow["1"]["inputs"]
        pixel_grid = self.queued_workflow["18"]["inputs"]
        output_scale = self.queued_workflow["19"]["inputs"]
        self.assertIn("distant wide establishing shot", positive)
        self.assertIn("environment only", positive)
        self.assertIn("playable ground plane", positive)
        self.assertIn("continuous horizontal walking path from left edge to right edge", positive)
        self.assertIn("path parallel to the lower image border", positive)
        self.assertIn("horizon in upper half", positive)
        self.assertIn("bottom third", positive)
        self.assertNotIn("single character", positive)
        self.assertEqual((latent["width"], latent["height"]), (1024, 576))
        self.assertEqual((pixel_grid["width"], pixel_grid["height"]), (128, 72))
        self.assertEqual((output_scale["width"], output_scale["height"]), (1024, 576))
        self.assertIn("watermark", negative)
        self.assertIn("characters:1.5", negative)
        self.assertIn("blurry", negative)
        self.assertNotIn("landscape", negative)

    def test_sdxl_background_resolution_preserves_eight_pixel_pixel_art(self):
        workflow = {
            "latent": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
            "grid": {"class_type": "ImageScale", "inputs": {"upscale_method": "area", "width": 64, "height": 64}},
            "output": {"class_type": "ImageScale", "inputs": {"upscale_method": "nearest-exact", "width": 512, "height": 512}},
        }
        backend.apply_background_resolution(workflow, "pixel-xl-checkpoint.safetensors")
        self.assertEqual((workflow["latent"]["inputs"]["width"], workflow["latent"]["inputs"]["height"]), (1536, 864))
        self.assertEqual((workflow["grid"]["inputs"]["width"], workflow["grid"]["inputs"]["height"]), (192, 108))
        self.assertEqual((workflow["output"]["inputs"]["width"], workflow["output"]["inputs"]["height"]), (1536, 864))

    def test_prompt_is_returned_when_comfy_generation_fails(self):
        def handler(request):
            if request.url.path == "/prompt":
                return httpx.Response(400, text="invalid workflow")
            return self.handler(request)

        with patch.dict(os.environ, {"COMFY_CHECKPOINT": "test-checkpoint.safetensors"}):
            response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(unquote(response.headers["x-generated-prompt"]), "pixel art sword")

    def test_missing_workflow_configuration_is_explicit(self):
        with patch.dict(os.environ, {"COMFY_WORKFLOW": os.path.join(self.directory.name, "missing.json")}):
            response = self.client.post("/generate", json={"prompt": "sword"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("missing.json", response.json()["detail"])

    def test_missing_img2img_workflow_is_explicit(self):
        with patch.dict(os.environ, {
            "COMFY_IMG2IMG_WORKFLOW": os.path.join(self.directory.name, "missing_img2img.json"),
        }):
            with self.assertRaises(backend.HTTPException) as raised:
                backend.load_workflow(img2img=True)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("missing_img2img.json", raised.exception.detail)

    def test_nodes_are_detected_without_configuration(self):
        workflow = {
            "3": {"class_type": "KSampler", "inputs": {"positive": ["6", 0], "negative": ["7", 0]}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "pos"}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "neg"}},
            "9": {"class_type": "SaveImage", "inputs": {}},
        }
        self.assertEqual(backend.detect_prompt_node(workflow), "6")
        self.assertEqual(backend.detect_output_node(workflow), "9")

    def test_checked_in_img2img_workflow_has_preconnected_reference_nodes(self):
        path = os.path.join(os.path.dirname(backend.__file__), "workflow_img2img_api.json")
        with open(path, encoding="utf-8") as file:
            workflow = json.load(file)
        backend.validate_img2img_workflow(workflow)
        self.assertEqual(
            backend.workflow_checkpoint(workflow),
            "Pixel Art Diffusion II.safetensors",
        )

    def test_checked_in_text_to_image_workflow_uses_pixelart_sprite_diffusion(self):
        path = os.path.join(os.path.dirname(backend.__file__), "workflow_api.json")
        with open(path, encoding="utf-8") as file:
            workflow = json.load(file)
        self.assertEqual(
            backend.workflow_checkpoint(workflow),
            "Pixel Art Diffusion II.safetensors",
        )

    def test_runtime_prefers_workflow_checkpoint_without_environment_override(self):
        with patch.dict(os.environ, {"COMFY_CHECKPOINT": ""}):
            response = self.run_pipeline(
                self.handler,
                path="/generate",
                role="Der Held",
            )
        self.assertEqual(response.status_code, 200)
        for workflow in self.queued_workflows:
            checkpoint = next(
                node["inputs"]["ckpt_name"]
                for node in workflow.values()
                if node["class_type"] == "CheckpointLoaderSimple"
            )
            self.assertEqual(checkpoint, "test-checkpoint.safetensors")

    def test_default_img2img_workflow_is_loaded_separately(self):
        with patch.dict(os.environ, {
            "COMFY_IMG2IMG_WORKFLOW": "",
            "COMFY_IMG2IMG_PROMPT_NODE_ID": "",
            "COMFY_IMG2IMG_OUTPUT_NODE_ID": "",
        }):
            workflow, prompt_id, output_id = backend.load_workflow(img2img=True)
        self.assertIn("20", workflow)
        self.assertEqual((prompt_id, output_id), ("13", "11"))

    def test_apply_checkpoint_accepts_landscape_dimensions(self):
        workflow = {
            "latent": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
        }
        backend.apply_checkpoint(workflow, "pixel-model.safetensors", width=768, height=512)
        self.assertEqual(workflow["latent"]["inputs"]["width"], 768)
        self.assertEqual(workflow["latent"]["inputs"]["height"], 512)

    def test_status_reports_unreachable_services(self):
        def handler(request):
            raise httpx.ConnectError("offline", request=request)
        original_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(transport=transport, **kwargs)):
            data = self.client.get("/status").json()
        self.assertEqual(data, {
            "backend": True, "image_api": "local", "llm_api": "ollama",
            "ollama": False, "comfyui": False, "workflow": True, "img2img_workflow": True,
            "sprite_pipeline": {"ready": False, "missing": ["ComfyUI ist nicht erreichbar."]},
        })

    def test_private_network_preflight_is_allowed(self):
        response = self.client.options("/generate", headers={
            "Origin": backend.RENDER_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
            "Access-Control-Request-Private-Network": "true",
        })
        self.assertEqual(response.headers["access-control-allow-origin"], backend.RENDER_ORIGIN)
        self.assertEqual(response.headers["access-control-allow-private-network"], "true")

    def test_blank_prompt_is_rejected(self):
        response = self.client.post("/generate", json={"prompt": "  "})
        self.assertEqual(response.status_code, 422)

    def test_opaque_png_gets_transparent_background(self):
        source = Image.new("RGB", (8, 8), "white")
        source.putpixel((4, 4), (200, 0, 0))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")

        def handler(request):
            if request.url.path == "/view":
                return httpx.Response(200, content=buffer.getvalue())
            return self.handler(request)
        response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 200)
        result = Image.open(io.BytesIO(response.content))
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((4, 4)), (200, 0, 0, 255))

    def test_white_sprite_background_is_removed_during_sprite_extraction(self):
        source = Image.new("RGB", (16, 16), "white")
        ImageDraw.Draw(source).rectangle((5, 3, 10, 12), fill=(200, 0, 0))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")

        result = Image.open(io.BytesIO(backend.extract_single_sprite(buffer.getvalue())))
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((8, 8)), (200, 0, 0, 255))

    def test_edge_connected_colored_floor_is_removed_without_erasing_the_character(self):
        source = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        draw = ImageDraw.Draw(source)
        draw.rectangle((4, 4, 35, 35), fill="white")
        draw.rectangle((16, 9, 23, 17), fill=(220, 20, 20))
        draw.rectangle((14, 18, 25, 24), fill=(30, 50, 90))
        draw.rectangle((17, 25, 19, 28), fill=(20, 20, 20))
        draw.rectangle((21, 25, 23, 28), fill=(20, 20, 20))
        draw.rectangle((4, 30, 35, 35), fill=(220, 20, 20))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")

        result = Image.open(io.BytesIO(backend.extract_single_sprite(buffer.getvalue())))
        self.assertEqual(result.getpixel((5, 32))[3], 0)
        self.assertEqual(result.getpixel((19, 13)), (220, 20, 20, 255))
        self.assertEqual(result.getpixel((18, 26)), (20, 20, 20, 255))

    def test_attached_floor_is_removed_but_boots_and_costume_survive(self):
        source = Image.new("RGB", (100, 100), "white")
        draw = ImageDraw.Draw(source)
        draw.rectangle((40, 10, 59, 55), fill=(180, 90, 40))
        draw.rectangle((42, 56, 47, 85), fill=(20, 30, 50))
        draw.rectangle((52, 56, 57, 85), fill=(20, 30, 50))
        # Floor touches both boots and repeats the torso color.
        draw.rectangle((8, 85, 91, 92), fill=(180, 90, 40))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        result = Image.open(io.BytesIO(backend.ensure_transparent_png(buffer.getvalue())))
        self.assertEqual(result.size, source.size)
        self.assertEqual(result.getpixel((20, 88))[3], 0)
        self.assertEqual(result.getpixel((50, 88))[3], 0)
        self.assertEqual(result.getpixel((44, 80)), (20, 30, 50, 255))
        self.assertEqual(result.getpixel((50, 40)), (180, 90, 40, 255))

    def test_colored_studio_backgrounds_are_removed(self):
        for backdrop in ((140, 100, 200), (230, 215, 180)):
            with self.subTest(backdrop=backdrop):
                source = Image.new("RGB", (100, 100), backdrop)
                draw = ImageDraw.Draw(source)
                draw.rectangle((38, 15, 62, 85), fill=(35, 15, 70))
                draw.rectangle((43, 20, 57, 35), fill="white")
                buffer = io.BytesIO()
                source.save(buffer, "PNG")
                result = Image.open(io.BytesIO(backend.ensure_transparent_png(buffer.getvalue())))
                self.assertEqual(result.getpixel((10, 30))[3], 0)
                self.assertEqual(result.getpixel((50, 50)), (35, 15, 70, 255))
                self.assertEqual(result.getpixel((50, 25)), (255, 255, 255, 255))

    def test_path_preserves_cold_night_palette(self):
        source = Image.new("RGB", (1024, 576), (14, 26, 52))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        result = Image.open(io.BytesIO(backend.ensure_horizontal_path(buffer.getvalue())))
        for x in range(result.width):
            r, g, b, a = result.getpixel((x, 533))
            self.assertTrue(r < g < b < 100)
            self.assertGreater(b, 52)
            self.assertEqual(a, 255)

    def test_horizontal_path_covers_full_width_from_feet_to_bottom_edge(self):
        source = Image.new("RGB", (960, 540), (40, 120, 55))
        ImageDraw.Draw(source).polygon([(450, 200), (480, 200), (800, 539), (620, 539)], fill=(210, 170, 110))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        result = Image.open(io.BytesIO(backend.ensure_horizontal_path(buffer.getvalue())))
        self.assertEqual(result.size, source.size)
        self.assertEqual(result.getpixel((20, 200))[:3], source.getpixel((20, 200)))
        path = result.crop((0, 500, result.width, result.height))
        for r, g, b, a in path.getdata():
            self.assertGreater(r, g)
            self.assertGreater(g, b)
            self.assertEqual(a, 255)

    def test_studio_mask_keeps_armor_opaque_and_background_transparent(self):
        source = Image.new("RGB", (160, 160), (238, 238, 238))
        draw = ImageDraw.Draw(source)
        draw.rectangle((50, 20, 100, 130), fill=(20, 40, 170))
        draw.rectangle((58, 30, 92, 75), fill=(250, 250, 250))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        result = Image.open(io.BytesIO(backend.ensure_transparent_png(buffer.getvalue())))
        self.assertEqual(result.getpixel((10, 80))[3], 0)
        self.assertEqual(result.getpixel((75, 50)), (250, 250, 250, 255))
        self.assertEqual(result.getpixel((75, 100)), (20, 40, 170, 255))

    def test_inset_gray_background_and_leg_gap_survive_pixelization_as_transparent(self):
        source = Image.new("RGB", (256, 256), "white")
        draw = ImageDraw.Draw(source)
        draw.rectangle((1, 1, 254, 254), fill=(165, 170, 170))
        draw.rectangle((90, 30, 165, 150), fill="navy")
        draw.rectangle((100, 55, 155, 125), fill=(165, 170, 170))
        draw.rectangle((90, 150, 110, 230), fill="navy")
        draw.rectangle((145, 150, 165, 230), fill="navy")
        draw.rectangle((60, 230, 200, 232), fill="black")
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        sprite = backend.pixelize_sprite(backend.ensure_transparent_png(buffer.getvalue()))
        alpha = Image.open(io.BytesIO(sprite)).getchannel("A")
        self.assertIsNone(alpha.crop((0, 0, 100, 512)).getbbox())
        self.assertEqual(alpha.crop((200, 120, 310, 240)).getextrema(), (255, 255))
        self.assertIsNone(alpha.crop((240, 330, 270, 440)).getbbox())

    def test_enclosed_white_costume_is_preserved(self):
        source = Image.new("RGB", (100, 100), "white")
        draw = ImageDraw.Draw(source)
        draw.rectangle((35, 10, 65, 80), fill=(25, 30, 40))
        draw.rectangle((40, 20, 60, 60), fill="white")
        buffer = io.BytesIO()
        source.save(buffer, "PNG")
        result = Image.open(io.BytesIO(backend.ensure_transparent_png(buffer.getvalue())))
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((50, 40)), (255, 255, 255, 255))

    def test_transparent_sprite_is_composited_over_white_for_img2img_reference(self):
        sprite = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
        sprite.putpixel((1, 1), (200, 0, 0, 255))
        source = io.BytesIO()
        sprite.save(source, "PNG")

        reference = Image.open(io.BytesIO(backend.make_white_reference(source.getvalue())))
        self.assertEqual(reference.mode, "RGB")
        self.assertEqual(reference.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(reference.getpixel((1, 1)), (200, 0, 0))

    def test_opaque_rgba_png_gets_transparent_background(self):
        source = Image.new("RGBA", (8, 8), (255, 255, 255, 255))
        source.putpixel((4, 4), (200, 0, 0, 255))
        buffer = io.BytesIO()
        source.save(buffer, "PNG")

        result = Image.open(io.BytesIO(backend.ensure_transparent_png(buffer.getvalue())))
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((4, 4)), (200, 0, 0, 255))

    def test_sprite_sheet_is_cropped_to_center_cell(self):
        image = Image.new("RGBA", (90, 80), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        colors = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]
        for x, color in zip((5, 40, 75), colors):
            draw.rectangle((x, 5, x + 10, 25), fill=color)
            draw.rectangle((x, 55, x + 10, 75), fill=color)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")

        result = Image.open(io.BytesIO(backend.extract_single_sprite(buffer.getvalue())))
        visible_colors = {
            result.getpixel((x, y))
            for x in range(result.width)
            for y in range(result.height)
            if result.getpixel((x, y))[3]
        }
        self.assertEqual(visible_colors, {(0, 255, 0, 255)})

    def test_sprite_sheet_rows_are_segmented_before_columns(self):
        image = Image.new("RGBA", (96, 80), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((24, 5, 36, 25), fill=(255, 0, 0, 255))
        draw.rectangle((60, 5, 72, 25), fill=(255, 255, 0, 255))
        draw.rectangle((5, 55, 17, 75), fill=(0, 0, 255, 255))
        draw.rectangle((42, 55, 54, 75), fill=(0, 255, 0, 255))
        draw.rectangle((80, 55, 92, 75), fill=(255, 0, 255, 255))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")

        result = Image.open(io.BytesIO(backend.extract_single_sprite(buffer.getvalue())))
        visible_colors = {
            result.getpixel((x, y))
            for x in range(result.width)
            for y in range(result.height)
            if result.getpixel((x, y))[3]
        }
        self.assertEqual(visible_colors, {(0, 255, 0, 255)})

    def test_comfy_execution_error_is_reported(self):
        def handler(request):
            if request.url.path == "/history/job-1":
                return httpx.Response(200, json={"job-1": {"status": {"status_str": "error", "messages": ["failed"]}}})
            return self.handler(request)
        response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 502)
        self.assertIn("fehlgeschlagen", response.json()["detail"])

    def test_completed_workflow_without_output_is_reported(self):
        def handler(request):
            if request.url.path == "/history/job-1":
                return httpx.Response(200, json={"job-1": {
                    "status": {"status_str": "success", "completed": True}, "outputs": {},
                }})
            return self.handler(request)
        response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 502)
        self.assertIn("kein Bild", response.json()["detail"])

    def test_missing_ollama_prompt_is_reported(self):
        def handler(request):
            return httpx.Response(200, json={"message": {"content": ""}})
        response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 502)
        self.assertIn("keinen Prompt", response.json()["detail"])

    def test_unavailable_service_is_reported(self):
        def handler(request):
            raise httpx.ConnectError("offline", request=request)
        self.assertEqual(self.run_pipeline(handler).status_code, 502)

    def test_ollama_model_can_be_overridden_via_env(self):
        seen_models = []

        def handler(request):
            if request.url.path == "/api/chat":
                seen_models.append(json.loads(request.content)["model"])
                return httpx.Response(200, json={"message": {"content": "pixel art shield"}})
            return self.handler(request)

        with patch.dict(os.environ, {"OLLAMA_MODEL": "gemma3:4b-it-qat"}):
            response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen_models, ["gemma3:4b-it-qat"])

    def test_comfy_url_can_be_overridden_via_env(self):
        seen_urls = []

        def handler(request):
            if request.url.path != "/api/chat":
                seen_urls.append(str(request.url).split("?", 1)[0])
            return self.handler(request)

        with patch.dict(os.environ, {"COMFY_URL": "http://127.0.0.1:9188/"}):
            response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen_urls, [
            "http://127.0.0.1:9188/prompt",
            "http://127.0.0.1:9188/history/job-1",
            "http://127.0.0.1:9188/view",
        ])

    def test_invalid_png_from_comfy_is_reported(self):
        def handler(request):
            if request.url.path == "/view":
                return httpx.Response(200, content=b"not-a-png")
            return self.handler(request)

        response = self.run_pipeline(handler)
        self.assertEqual(response.status_code, 502)
        self.assertIn("gültiges PNG", response.json()["detail"])

    @patch.object(backend, "model_available", return_value=True)
    def test_status_reports_reachable_ollama(self, _model_available):
        from sprite_pipeline import MODEL_FILES, load_sprite_workflow
        info = {node["class_type"]: {} for node in load_sprite_workflow().values()}
        for spec in MODEL_FILES.values():
            info[spec["node"]] = {"input": {"required": {spec["input"]: [[spec["name"]]]}}}
        def handler(request):
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "gemma3:4b"}]})
            if request.url.path == "/system_stats":
                return httpx.Response(200, json={})
            if request.url.path == "/object_info":
                return httpx.Response(200, json=info)
            raise AssertionError(str(request.url))

        original_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(transport=transport, **kwargs)):
            data = self.client.get("/status").json()
        self.assertEqual(data, {
            "backend": True, "image_api": "local", "llm_api": "ollama",
            "ollama": True, "comfyui": True,
            "checkpoint": "test-checkpoint.safetensors", "workflow": True,
            "img2img_workflow": True,
            "sprite_pipeline": {"ready": True, "missing": []},
        })

    def test_health_and_cors(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        response = self.client.options("/generate", headers={
            "Origin": "http://127.0.0.1:5000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"], "http://127.0.0.1:5000")


if __name__ == "__main__":
    unittest.main()
