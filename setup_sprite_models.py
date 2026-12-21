"""Install ComfyUI conditioning models, IPAdapter nodes and local sprite segmentation."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import time

import httpx

from sprite_pipeline import IPADAPTER_COMMIT, IPADAPTER_REPO, MODEL_FILES
from sprite_cutout import MODEL_PATH, MODEL_SHA256


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install(root):
    root = root.resolve(strict=True)
    if not (root / "models").is_dir():
        raise ValueError(f"Kein ComfyUI-Modellordner unter {root}")
    custom_nodes = root / "custom_nodes"
    custom_nodes.mkdir(exist_ok=True)
    target = custom_nodes / "ComfyUI_IPAdapter_plus"
    if not target.exists():
        subprocess.run(["git", "clone", IPADAPTER_REPO, str(target)], check=True)
        subprocess.run(["git", "-C", str(target), "checkout", IPADAPTER_COMMIT], check=True)
    else:
        print(f"Vorhandene Custom-Nodes bleiben erhalten: {target}", flush=True)
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        downloads = [(MODEL_PATH, {
            "url": f"https://github.com/danielgatis/rembg/releases/download/v0.0.0/{MODEL_PATH.name}",
            "sha256": MODEL_SHA256,
        })]
        downloads.extend((root / "models" / folder / spec["name"], spec)
                         for folder, spec in MODEL_FILES.items())
        for destination, spec in downloads:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if sha256(destination) != spec["sha256"]:
                    raise ValueError(f"Vorhandene Datei hat eine andere Prüfsumme, bitte prüfen: {destination}")
                print(f"Bereits installiert: {destination.name}", flush=True)
                continue
            partial = destination.with_suffix(destination.suffix + ".part")
            print(f"Download: {spec['url']} -> {destination}", flush=True)
            digest, received, last_report = hashlib.sha256(), 0, time.monotonic()
            with client.stream("GET", spec["url"]) as response:
                response.raise_for_status()
                with partial.open("wb") as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        output.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        if time.monotonic() - last_report > 10:
                            print(f"  {destination.name}: {received // (1024 * 1024)} MiB", flush=True)
                            last_report = time.monotonic()
            if digest.hexdigest() != spec["sha256"]:
                raise ValueError(f"Download-Prüfsumme ungültig: {partial}. Erneut ausführen.")
            partial.replace(destination)
            print(f"SHA256 geprüft: {destination.name}", flush=True)
    print("Installation abgeschlossen. ComfyUI vollständig neu starten.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comfy-root", type=Path, required=True)
    install(parser.parse_args().comfy_root)
