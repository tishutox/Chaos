import base64
import io
import json
import unittest
from unittest.mock import patch

import httpx
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import backend
import sprite_cutout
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


class CutoutTests(unittest.TestCase):
    def test_isolated_studio_patch_above_head_is_not_filled_as_clothing(self):
        rgb = np.full((256, 256, 3), 238, np.uint8)
        rgb[38:224, 110:146] = (24, 96, 42)
        rgb[20:40, 116:140] = 60
        rgb[23:38, 119:137] = 238  # enclosed space between touching horns
        scores = (rgb[:, :, 0] < 100).astype(np.float32)
        with patch.object(sprite_cutout, "_predict", return_value=scores):
            mask = sprite_cutout.character_mask(rgb)
        self.assertFalse(mask[25:36, 121:135].any())
        self.assertTrue(mask[21:40, 117].all())

    def test_white_strip_below_boot_does_not_glue_shadow_to_sole(self):
        rgb = np.full((256, 256, 3), 238, np.uint8)
        rgb[24:230, 103:143] = 45
        rgb[230:234, 103:157] = 45
        rgb[236:240, 100:158] = 120
        scores = np.zeros(rgb.shape[:2], np.float32)
        scores[24:230, 103:143] = 1
        scores[230:240, 103:157] = 1
        with patch.object(sprite_cutout, "_predict", return_value=scores):
            mask = sprite_cutout.character_mask(rgb)
        self.assertTrue(mask[232, 104:156].all())
        self.assertFalse(mask[234:].any())

    def test_white_fringe_and_partially_masked_staff_gap_do_not_reach_png(self):
        source = np.full((256, 256, 3), 238, np.uint8)
        source[24:230, 92:145] = (28, 54, 92)
        source[62:204, 106:139] = 238  # same white inside the outlined coat
        source[36:230, 160:165] = (84, 36, 12)
        source[110:120, 145:160] = source[224:230, 145:160] = 28
        scores = (source[:, :, 0] < 100).astype(np.float32)
        scores[120:163, 145:160] = .9  # only part of the gap was detected
        scores[42:206, 89:92] = .5  # fringe along the back
        raw = io.BytesIO()
        Image.fromarray(source).save(raw, "PNG")
        with patch.object(sprite_cutout, "_predict", return_value=scores):
            png = backend.ensure_transparent_png(raw.getvalue(), single_character=True)
        with Image.open(io.BytesIO(pixelize_sprite(png))) as result:
            alpha = result.getchannel("A")
            self.assertIsNone(alpha.crop((296, 248, 316, 440)).getbbox())
            self.assertIsNone(alpha.crop((0, 100, 184, 400)).getbbox())
            self.assertEqual(alpha.crop((216, 128, 274, 400)).getextrema(), (255, 255))
            self.assertEqual(alpha.getpixel((324, 302)), 255)

    def test_white_coat_connected_to_gap_by_open_hem_keeps_only_the_coat(self):
        rgb = np.full((256, 256, 3), 238, np.uint8)
        rgb[25:215, 83:173] = 45
        rgb[126:215, 91:165] = 238
        rgb[126:215, 127:132] = 45  # seam ends where the coat opens
        rgb[215:237, 80:102] = rgb[215:237, 154:176] = 45
        rgb[237:240, 80:176] = 45
        with patch.object(sprite_cutout, "_predict", return_value=(rgb[:, :, 0] == 45).astype(np.float32)):
            mask = sprite_cutout.character_mask(rgb)
        self.assertTrue(mask[130:212, 87:168].all())
        self.assertFalse(mask[218:240, 107:149].any())

    def test_colored_ground_strip_is_removed_even_directly_under_boot(self):
        rgb = np.full((256, 256, 3), 238, np.uint8)
        rgb[26:227, 110:136] = (96, 42, 18)
        rgb[221:227, 136:147] = (96, 42, 18)
        rgb[227:235, 82:169] = (12, 144, 244)
        rgb[231:235, 79:177] = (5, 68, 160)
        with patch.object(sprite_cutout, "_predict", return_value=(rgb[:, :, 0] < 200).astype(np.float32)):
            mask = sprite_cutout.character_mask(rgb)
        self.assertTrue(mask[223:227, 111:146].all())
        self.assertFalse(mask[227:].any())

    def test_enclosed_background_in_bow_and_between_boots_stays_clear(self):
        source = Image.new("RGB", (256, 256), (238, 237, 238))
        draw = ImageDraw.Draw(source)
        draw.rectangle((106, 20, 144, 145), fill="navy")
        draw.rectangle((112, 62, 132, 125), fill=(238, 237, 238))  # white sleeve
        draw.polygon([(123, 132), (65, 230), (86, 230), (127, 160),
                      (171, 230), (193, 230), (135, 132)], fill="navy")
        draw.line((49, 231, 205, 231), fill="blue", width=3)
        draw.line((144, 111, 178, 111), fill="navy", width=8)
        draw.polygon([(145, 105), (188, 42), (198, 83), (178, 112)],
                     fill=(253, 251, 253), outline="navy", width=4)
        rgb = np.asarray(source)
        with patch.object(sprite_cutout, "_predict", return_value=(rgb[:, :, 0] < 100).astype(np.float32)):
            mask = sprite_cutout.character_mask(rgb)
        self.assertTrue(mask[66:120, 115:130].all())
        self.assertTrue(mask[80, 194])
        self.assertFalse(mask[79:95, 169:182].any())
        self.assertFalse(mask[190:235, 113:142].any())

    def test_blank_side_panel_and_staff_gap_are_not_white_clothing(self):
        rgb = np.full((256, 256, 3), 238, np.uint8)
        rgb[20:233, 117:145] = 40
        rgb[38:194, 66:117] = 40
        rgb[42:190, 70:117] = 238  # same flat background inside a stray outline
        rgb[140:215, 121:141] = 238  # white leggings
        rgb[35:226, 168:173] = 40
        rgb[45:50, 145:168] = rgb[115:125, 145:168] = 40
        with patch.object(sprite_cutout, "_predict", return_value=(rgb[:, :, 0] == 40).astype(np.float32)):
            mask = sprite_cutout.character_mask(rgb)
        self.assertFalse(mask[60:170, 80:110].any())
        self.assertFalse(mask[56:110, 150:162].any())
        self.assertTrue(mask[141:212, 122:140].all())
        self.assertTrue(mask[40:220, 170].all())

    def test_pale_cape_is_retained_and_unreferenced_cyan_ghost_can_be_removed(self):
        source = np.full((256, 256, 3), 242, np.uint8)
        source[25:226, 109:146] = (32, 54, 80)
        source[95:202, 58:109] = (80, 115, 163)
        source[99:198, 62:109] = (235, 236, 248)
        source[48:184, 146:175] = (25, 255, 255)
        score = np.zeros((256, 256), np.float32)
        score[25:226, 109:146] = 1
        score[48:184, 146:175] = 1
        with patch.object(sprite_cutout, "_predict", return_value=score):
            mask = sprite_cutout.character_mask(source, remove_cyan_ghost=True)
            original = sprite_cutout.character_mask(source)
        self.assertTrue(mask[110:190, 65:103].all())
        self.assertFalse(mask[50:182, 146:175].any())
        self.assertTrue(original[50:182, 147:174].all())
        self.assertFalse(mask[:, :50].any())

    def test_missing_colored_seam_is_recovered_only_near_the_character(self):
        source = np.full((256, 256, 3), 240, np.uint8)
        source[24:220, 94:162] = (40, 20, 90)
        source[110:174, 104:152] = 240  # tabard matches the studio
        scores = (source[:, :, 0] < 100).astype(np.float32)
        scores[138:150, 152:162] = 0  # open seam at the right edge
        source[48:100, 30:54] = (40, 20, 90)  # unrelated prop
        with patch.object(sprite_cutout, "_predict", return_value=scores):
            mask = sprite_cutout.character_mask(source)
        self.assertTrue(mask[110:174, 104:162].all())
        self.assertFalse(mask[:, :90].any())
        self.assertFalse(mask[:, 166:].any())

    def test_white_robe_with_thin_hem_stays_opaque_to_the_bottom(self):
        source = Image.new("RGB", (256, 256), "white")
        # A low-confidence white panel widens below the waist. The thin
        # horizontal hem would be mistaken for a floor before filling it.
        draw = ImageDraw.Draw(source)
        draw.rectangle((82, 20, 173, 239), fill="indigo")
        draw.rectangle((120, 132, 135, 195), fill="white")
        draw.rectangle((90, 182, 165, 235), fill="white")
        scores = (np.asarray(source)[:, :, 0] < 255).astype(np.float32)
        raw = io.BytesIO()
        source.save(raw, "PNG")
        with patch.object(sprite_cutout, "_predict", return_value=scores):
            png = backend.ensure_transparent_png(raw.getvalue(), single_character=True)
        result = Image.open(io.BytesIO(pixelize_sprite(png)))
        self.assertEqual(result.getpixel((256, 420)), (255, 255, 255, 255))
        alpha = result.getchannel("A")
        self.assertEqual(alpha.crop((168, 264, 344, 480)).getextrema(), (255, 255))
        self.assertIsNone(alpha.crop((0, 480, 512, 512)).getbbox())
        self.assertIsNone(alpha.crop((0, 0, 160, 512)).getbbox())

    def test_scenery_removed_and_pale_costume_filled_before_pixelization(self):
        source = Image.new("RGB", (256, 256), "green")
        draw = ImageDraw.Draw(source)
        draw.rectangle((0, 0, 18, 245), fill="brown")
        draw.rectangle((96, 24, 159, 151), fill="white")
        draw.rectangle((96, 152, 111, 231), fill="navy")
        draw.rectangle((144, 152, 159, 231), fill="navy")
        raw = io.BytesIO()
        source.save(raw, "PNG")
        scores = np.zeros((256, 256), np.float32)
        scores[24:152, 96:160] = .95
        scores[65:105, 110:146] = 0  # same color as a white backdrop
        scores[152:232, 96:112] = .9
        scores[228:232, 45:210] = .9  # attached ground line
        extra = np.zeros_like(scores)
        extra[152:232, 144:160] = .9
        with patch.object(sprite_cutout, "_predict", side_effect=[scores, extra, extra]):
            png = backend.ensure_transparent_png(raw.getvalue(), single_character=True)
        result = Image.open(io.BytesIO(pixelize_sprite(png)))
        alpha = result.getchannel("A")
        self.assertEqual(set(alpha.getdata()), {0, 255})
        self.assertEqual(alpha.crop((192, 48, 320, 304)).getextrema(), (255, 255))
        self.assertIsNone(alpha.crop((0, 0, 170, 512)).getbbox())
        self.assertIsNone(alpha.crop((240, 324, 272, 512)).getbbox())
        self.assertEqual(alpha.getpixel((300, 410)), 255)

    def test_existing_alpha_retains_white_edges(self):
        source = Image.new("RGBA", (100, 100))
        ImageDraw.Draw(source).rectangle((35, 10, 65, 90), fill=(255, 255, 255, 120))
        raw = io.BytesIO()
        source.save(raw, "PNG")
        result = backend.ensure_transparent_png(raw.getvalue(), single_character=True)
        self.assertEqual(Image.open(io.BytesIO(result)).getpixel((35, 40)), (255, 255, 255, 255))

    def test_full_frame_and_missing_body_are_rejected(self):
        for mask in [np.ones((128, 128)), np.zeros((128, 128)), np.eye(128)]:
            with self.assertRaises(sprite_cutout.InvalidCutout):
                sprite_cutout.validate_silhouette(mask)


class SpriteEndpointTests(unittest.TestCase):
    def setUp(self):
        self.model = self.enterContext(patch.object(backend, "model_available", return_value=True))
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

    def generate(self, endpoint="/generate-turnaround"):
        original_client = httpx.AsyncClient
        with patch.object(backend.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(
            transport=httpx.MockTransport(self.handler), **kwargs
        )), patch.dict("os.environ", {"COMFY_CHECKPOINT": ""}):
            return self.client.post(endpoint, json={"prompt": "Ritter", "base_prompt": "transparent background"})

    def test_stream_sends_reference_before_completed_walk_cycle(self):
        response = self.generate("/generate-turnaround-stream")
        self.assertEqual(response.status_code, 200)
        preview, completed = map(json.loads, response.text.splitlines())
        self.assertEqual(preview["preview"], completed["result"]["right"])
        self.assertEqual(len(completed["result"]["walk_frames"]), 4)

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

    def test_missing_cutout_model_stops_before_generation(self):
        self.model.return_value = False
        result = self.generate()
        self.assertEqual(result.status_code, 503)
        self.assertIn("isnet-general-use.onnx", result.json()["detail"])
        self.assertEqual(self.calls, ["/object_info"])

    def test_invalid_cutout_retries_before_uploading_reference(self):
        with patch.object(backend, "validate_silhouette", side_effect=[
                sprite_cutout.InvalidCutout("Ungültig"), None, None, None, None, None]):
            result = self.generate()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.graphs), 6)
        self.assertNotIn("reference_image", self.graphs[1])
        self.assertEqual(len(self.uploads), 6)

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
