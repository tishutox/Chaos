"""Local foreground segmentation for full-resolution, single-character frames."""

import hashlib
from pathlib import Path
from threading import Lock

import cv2
import numpy as np


MODEL_PATH = Path(__file__).parent / ".models" / "isnet-general-use.onnx"
MODEL_SHA256 = "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a"
_lock = Lock()
_net = None


class InvalidCutout(ValueError):
    """A new generation may give a better silhouette."""


def model_available():
    return MODEL_PATH.is_file()


def _predict(rgb):
    global _net
    blob = cv2.dnn.blobFromImage(rgb, 1 / 255, (1024, 1024), (127.5,) * 3)
    # OpenCV nets have mutable input/output buffers shared across requests.
    with _lock:
        if _net is None:
            digest = hashlib.sha256()
            with MODEL_PATH.open("rb") as model:
                for chunk in iter(lambda: model.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != MODEL_SHA256:
                raise ValueError(f"Ungültige Prüfsumme: {MODEL_PATH}")
            _net = cv2.dnn.readNetFromONNX(str(MODEL_PATH))
        _net.setInput(blob)
        score = _net.forward("output_image")[0, 0].copy()
    return cv2.resize(score, (rgb.shape[1], rgb.shape[0]))


def character_mask(rgb):
    """Use shape rather than a color key: white armor and green capes are foreground."""
    h, w = rgb.shape[:2]
    score = _predict(rgb)
    side = max(1, w // 10)
    edges = np.concatenate((rgb[:, :side], rgb[:, -side:]), axis=1)
    edge_variation = edges.std(axis=(0, 1)).max()
    if edge_variation > 25:
        # A detailed scene can camouflage parts of a costume. Also evaluate
        # the same contours without hue and with red/blue contrast reversed.
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        score = np.maximum(score, _predict(cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)))
        score = np.maximum(score, _predict(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)))
    mask = (score >= 0.25).astype(np.uint8)
    foot = int(h * .78)
    if edge_variation < 10:
        # On a plain backdrop, recover missed pieces of a colored outline
        # next to detected fabric. Never expand into distant scenery or floor.
        backdrop = np.median(edges, axis=(0, 1)).astype(np.int16)
        contrast = np.abs(rgb[:foot].astype(np.int16) - backdrop).max(axis=2)
        nearby = cv2.dilate(mask[:foot], np.ones((max(1, h//16), max(1, w//16)), np.uint8))
        mask[:foot] |= nearby & (contrast > 32)

    radius = max(1, min(h, w) // 128)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    depth = max(1, h // 30)
    flat = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(1, w // 7)), np.uint8))
    support = cv2.dilate(mask, np.ones((1, max(1, w // 32)), np.uint8))
    floor = (flat[foot:] > 0) & (support[foot-depth:h-depth] == 0)

    # A thin hem can look like a ground stroke. Label enclosed fabric while
    # its outline is still closed, before trimming anything under the feet.
    _, labels, stats, centers = cv2.connectedComponentsWithStats(1 - mask, connectivity=4)
    small = stats[:, cv2.CC_STAT_AREA] < h*w*.003
    central = np.abs(centers[:, 0] - w/2) < .09*w
    holes = small | (central & (centers[:, 1] < .76*h))
    # A gap above an unsupported floor line normally belongs between boots.
    # A central panel reaching up to the waist, however, can be a long robe.
    above_floor = labels[foot-depth:h-depth][floor]
    holes[above_floor] = False
    holes |= central & (stats[:, cv2.CC_STAT_TOP] < .56*h)
    holes[labels[[0, -1], :]] = False
    holes[labels[:, [0, -1]]] = False
    holes[0] = False
    mask[holes[labels]] = 1

    # Recheck support so the recovered fabric keeps its hem.
    mask[foot:][floor & (mask[foot-depth:h-depth] == 0)] = 0

    # Discard small detached scene fragments, keeping separate weapons/staves.
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    keep = (stats[:, cv2.CC_STAT_AREA] >= h*w*.001) & (stats[:, cv2.CC_STAT_HEIGHT] >= h*.08)
    keep[0] = False
    return keep[labels].astype(np.uint8)


def validate_silhouette(mask):
    h, w = mask.shape
    side = max(1, w // 20)
    if (not .035 < mask.mean() < .60 or np.count_nonzero(mask.any(axis=1)) < .55*h
            or mask[:, :side].mean() > .35 or mask[:, -side:].mean() > .35):
        raise InvalidCutout("Keine vollständige, freigestellte Figur erkannt.")
