"""Fetch pinned public ONNX artifacts, verifying SHA256 before installation."""

import argparse
import hashlib
import time
import urllib.request

from yolo_tennis_detector import MODELS, MODEL_DIRECTORY


def download_model(name):
    specification = MODELS[name]
    if not specification.get("url"):
        raise ValueError("KJFK is exported locally; run prepare_tennis_yolov8m.py in the export environment")
    destination = MODEL_DIRECTORY / specification["file"]
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != specification["sha256"]:
            raise ValueError(f"Existing {destination.name} has an unexpected SHA256; preserve it and inspect manually")
        print(f"{name}: already verified")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(".partial")
    url = specification["url"]
    if name == "camthink":
        # Avoid cached redirects with expired temporary storage signatures.
        url += "&fresh=" + str(time.time_ns())
    request = urllib.request.Request(url, headers={"User-Agent": "tennis-local-model-download/1.0", "Cache-Control": "no-cache"})
    digest, total = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 80 * 1024 * 1024:
                    raise ValueError("Unexpectedly large model download")
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != specification["sha256"]:
            raise ValueError("Downloaded SHA256 differs from the pinned model")
        partial.replace(destination)
        print(f"{name}: verified {total} bytes")
    finally:
        partial.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="*", metavar="MODEL", help="rjtpp / camthink; KJFK uses prepare_tennis_yolov8m.py")
    args = parser.parse_args(argv)
    if any(name not in MODELS for name in args.models):
        parser.error("model must be rjtpp or camthink")
    if any(not MODELS[name].get("url") for name in args.models):
        parser.error("KJFK requires local export: run prepare_tennis_yolov8m.py in the export environment")
    try:
        for name in args.models or [name for name, spec in MODELS.items() if spec.get("url")]:
            download_model(name)
    except (OSError, ValueError) as exc:
        # A vendor redirect exception may contain temporary authentication URLs.
        print(f"Download failed ({type(exc).__name__}); check network and model source. The failed artifact was not installed.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
