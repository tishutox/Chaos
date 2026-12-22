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


def _studio_outline(contrast, foreground):
    """Recover missed edges connected to the subject, without filling their interiors."""
    h, w = foreground.shape
    # Diffusion often tints a white backdrop slightly inside a bow or beside a staff.
    outline = (contrast > 48).astype(np.uint8)
    radius = max(1, min(h, w) // 80)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    outline = cv2.morphologyEx(outline, cv2.MORPH_CLOSE, kernel)
    count, labels = cv2.connectedComponents(outline)
    # A distant prop has no overlap with the semantic foreground.
    overlap = np.bincount(labels[foreground > 0], minlength=count)
    keep = overlap >= max(4, h*w*.0005)
    keep[0] = False
    return keep[labels]


def _studio_fabric(contrast, labels, stats, centers, above_floor):
    """Only repair likely clothing, not every loop formed by the character and gear."""
    h, w = labels.shape
    area = stats[:, cv2.CC_STAT_AREA]
    top = stats[:, cv2.CC_STAT_TOP]
    width = stats[:, cv2.CC_STAT_WIDTH]
    height = stats[:, cv2.CC_STAT_HEIGHT]
    # The pose map anchors the torso at the center. A long white robe may
    # reach the ground, but the opening between boots starts below the hips.
    central = np.abs(centers[:, 0] - w/2) < .08*w
    body = central & (top < .7*h)
    # Folds often form long winding slivers, unlike a flat blank side panel.
    folds = (area < .40 * width * height) & (height > .12*h)
    # Keep subtly colored fabric even when its luminance matches the studio.
    tint = np.bincount(labels[contrast > 5], minlength=len(stats))
    tinted = (tint > .85 * area) & (centers[:, 0] < .6*w)
    detail = (area < .006*h*w) & ((centers[:, 0] < .57*w) | (top > .65*h))
    holes = (area < .001*h*w) | body | detail
    # A horizontal hem can also look unsupported. Only reject a gap when
    # it extends down to boot level, not for lines higher up the garment.
    floor_gap = np.zeros(len(stats), dtype=bool)
    floor_gap[above_floor] = True
    boots = (top >= .68*h) | ((top >= .56*h) & (width > .1*w))
    holes[floor_gap & (top + height > .89*h) & boots] = False
    return holes | folds | tinted


def _clear_studio_residue(mask, contrast, score, rgb, backdrop):
    """Reopen background gaps after outline repair, before palette sampling."""
    radius = max(1, min(mask.shape) // 180)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    # Trace the actual studio color, not the dilated silhouette. Break hairline
    # connections first so a tiny seam cannot expose an entire white garment.
    studio = cv2.morphologyEx((contrast <= 17).astype(np.uint8), cv2.MORPH_OPEN, kernel)
    # A one-pixel strip between sole and shadow disappears under median blur.
    # Restore only long horizontal runs of the original backdrop at foot level.
    h, w = mask.shape
    bottom = slice(int(.88*h), h)
    raw = np.abs(rgb[bottom].astype(np.int16) - backdrop).max(axis=2)
    studio[bottom] |= cv2.morphologyEx((raw <= 22).astype(np.uint8), cv2.MORPH_OPEN,
                                       np.ones((1, 2*(w//6)+1), np.uint8))
    count, regions, stats, _ = cv2.connectedComponentsWithStats(studio, connectivity=4)
    exposed = np.bincount(regions[mask == 0], minlength=count)
    # Require substantial visible background: the opening below a long coat
    # can share a color component with the coat itself.
    outside = exposed > stats[:, cv2.CC_STAT_AREA] / 3
    outside[0] = False
    mask[outside[regions]] = 0
    # Touching horns can enclose studio color above the face. Keep light hats
    # if the model supports them or adjacent highlights share their color.
    head = (stats[:, cv2.CC_STAT_TOP] + stats[:, cv2.CC_STAT_HEIGHT]) < .2*h
    for label in np.flatnonzero(head & ~outside & (stats[:, cv2.CC_STAT_AREA] > .001*h*w)):
        x, y, width, height, area = stats[label]
        box = np.s_[y:y+height+h//10, max(0, x-w//20):x+width+w//20]
        patch = regions[box] == label
        nearby = (mask[box] != 0) & (contrast[box] <= 22) & ~patch
        if score[box][patch].mean() < .05 and nearby.sum() < .2*area:
            mask[box][patch] = 0

    # Catch tinted edge pixels that would otherwise be averaged into the sprite.
    edge = cv2.dilate(1 - mask, kernel)
    mask[(edge != 0) & (contrast <= 30) & (score < .65)] = 0


def _stride_opening(mask):
    """Split a white coat from the background when a missing hem connects both."""
    h, w = mask.shape
    mid = w // 2
    legs = mask[h*3//5:]
    left = legs[:, :mid][:, ::-1].argmax(axis=1)
    right = legs[:, mid:].argmax(axis=1)
    # Look for two substantial boots, not just the thin edges of a robe.
    boots = (legs[:, :mid].sum(axis=1) > .05*w) & (legs[:, mid:].sum(axis=1) > .05*w)
    wide = boots & (left + right > .14*w) & (left > 0) & (right > 0)
    wide[:h//4] = False
    opening = np.zeros_like(mask, dtype=bool)
    if wide.any():
        # Follow only the central gap, stopping at a seam or a crossing leg.
        end = np.flatnonzero(wide)[-1]
        start = np.flatnonzero((left[:end] == 0) | (right[:end] == 0))
        first = start[-1] + 1 if start.size else 0
        x = np.arange(w)
        opening[h*3//5 + first:] = ((x >= mid - left[first:, None]) &
                                    (x < mid + right[first:, None]))
    return opening


def _saturated_cyan(rgb):
    hue, saturation, value = cv2.split(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV))
    return (hue >= 82) & (hue <= 99) & (saturation >= 195) & (value >= 230)


def _trim_floor(rgb, mask, flat, foot, depth):
    """Sample exposed parts of a ground stroke to trace it beneath the boots."""
    h, w = mask.shape
    supported = cv2.dilate(mask, np.ones((1, max(1, w // 32)), np.uint8))
    exposed = (flat[foot:] > 0) & (supported[foot-depth:h-depth] == 0)
    for offset in np.flatnonzero(exposed.sum(axis=1) > .05*w):
        y = foot + offset
        samples = exposed[offset]
        # A toe on its own is not a floor. A colored line continues past
        # the toe and has the same hue even where the shadow gets darker.
        hsv = cv2.cvtColor(rgb[y:y+1], cv2.COLOR_RGB2HSV)[0].astype(np.int16)
        hue, sat, value = np.median(hsv[samples], axis=0)
        if sat > 50 and value > 75:
            diff = np.abs(hsv[:, 0] - hue)
            same = (np.minimum(diff, 180 - diff) < 20) & (hsv[:, 1] > 35)
            mask[y, same & (flat[y] != 0)] = 0
        mask[y, samples] = 0


def has_cyan_costume(rgb, foreground):
    return np.count_nonzero(_saturated_cyan(rgb) & foreground) >= foreground.size * .001


def _cyan_ghost(rgb):
    """Find large near-flat cyan pose artifacts, not small colored details."""
    cyan = _saturated_cyan(rgb)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(cyan.astype(np.uint8))
    remove = np.zeros(len(stats), dtype=bool)
    for label in np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] >= cyan.size*.003) + 1:
        colors = rgb[labels == label].astype(np.int16)
        if np.median(colors[:, 1]) >= 250 and np.median(colors[:, 2]) >= 250:
            remove[label] = True
    solid = remove[labels]
    if not solid.any():
        return solid
    # Include the antialiased edge of the same artifact, not other blue cloth.
    radius = max(1, min(cyan.shape) // 125)
    nearby = cv2.dilate(solid.astype(np.uint8), np.ones((2*radius+1, 2*radius+1), np.uint8)) > 0
    red, green, blue = cv2.split(rgb.astype(np.int16))
    fringe = (green >= 185) & (blue >= 220) & (green >= blue - 21) & (green - red >= 30)
    return solid | (nearby & fringe)


def character_mask(rgb, *, remove_cyan_ghost=False):
    """Use shape rather than a color key: white armor and green capes are foreground."""
    h, w = rgb.shape[:2]
    score = _predict(rgb)
    side = max(1, w // 10)
    edges = np.concatenate((rgb[:, :side], rgb[:, -side:]), axis=1)
    backdrop = np.median(edges, axis=(0, 1)).astype(np.int16)
    near_backdrop = np.abs(edges.astype(np.int16) - backdrop).max(axis=2) <= 24
    uniform_backdrop = near_backdrop.mean() >= .90
    if not uniform_backdrop:
        # A detailed scene can camouflage parts of a costume. Also evaluate
        # the same contours without hue and with red/blue contrast reversed.
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        score = np.maximum(score, _predict(cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)))
        score = np.maximum(score, _predict(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)))
    mask = (score >= 0.25).astype(np.uint8)
    foot = int(h * .78)
    if uniform_backdrop:
        contrast = np.abs(cv2.medianBlur(rgb, 5).astype(np.int16) - backdrop).max(axis=2)
        mask |= _studio_outline(contrast, mask)

    radius = max(1, min(h, w) // 128)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    depth = max(1, h // 20)
    flat = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, 2*(w // 8)+1), np.uint8))
    support = cv2.dilate(mask, np.ones((1, max(1, w // 32)), np.uint8))
    floor = (flat[foot:] > 0) & (support[foot-depth:h-depth] == 0)

    # A thin hem can look like a ground stroke. Label enclosed fabric while
    # its outline is still closed, before trimming anything under the feet.
    _, labels, stats, centers = cv2.connectedComponentsWithStats(1 - mask, connectivity=4)
    above_floor = labels[foot-depth:h-depth][floor]
    if uniform_backdrop:
        holes = _studio_fabric(contrast, labels, stats, centers, above_floor)
    else:
        small = stats[:, cv2.CC_STAT_AREA] < h*w*.003
        central = np.abs(centers[:, 0] - w/2) < .09*w
        holes = small | (central & (centers[:, 1] < .76*h))
        holes[above_floor] = False
        holes |= central & (stats[:, cv2.CC_STAT_TOP] < .56*h)
    holes[labels[[0, -1], :]] = False
    holes[labels[:, [0, -1]]] = False
    holes[0] = False
    repair = holes[labels]
    if uniform_backdrop:
        repair &= ~_stride_opening(mask)
    mask[repair] = 1

    # Recheck support so the recovered fabric keeps its hem.
    _trim_floor(rgb, mask, flat, foot, depth)
    if remove_cyan_ghost:
        mask[_cyan_ghost(rgb)] = 0
    if uniform_backdrop:
        _clear_studio_residue(mask, contrast, score, rgb, backdrop)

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
