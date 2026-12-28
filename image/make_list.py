#!/usr/bin/env python3
"""The files that tell Raspberry Pi Imager about the image.

  make_list.py facts ...               what is true for an image: sizes and sha256 values (used by build.sh)
  make_list.py local IMAGE.img.xz      a list for Imager on this computer; open it with a double click
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ICONS = "https://downloads.raspberrypi.com/imager/icons/"
# as in https://downloads.raspberrypi.com/os_list_imagingutility_v4.json: only the models that the image is for
MODELS = [
    ("Raspberry Pi 5", "pi5-64bit", "RPi_5.png", "Raspberry Pi 5, 500 / 500+, and Compute Module 5"),
    ("Raspberry Pi 4", "pi4-64bit", "RPi_4.png", "Raspberry Pi 4 Model B, 400, and Compute Module 4 / 4S"),
    ("Raspberry Pi 3", "pi3-64bit", "RPi_3.png", "Raspberry Pi 3 Model A+ / B / B+ and Compute Module 3 / 3+"),
]


def sha256(path):
    total = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            total.update(block)
    return total.hexdigest()


def facts(args):
    return {"file": args.image.name, "extract_size": args.extract_size, "extract_sha256": args.extract_sha256,
            "image_download_size": args.image.stat().st_size, "image_download_sha256": sha256(args.image),
            "release_date": time.strftime("%Y-%m-%d", time.gmtime()), "base": args.base}


def the_list(known, address, name, icon):
    """The whole list: the models, and our image in the group where Imager has the other music players."""
    system = {"name": name, "description": "Music box with internet radio and AirPlay, and for Spotify with your own key",
              "icon": icon, "url": address, "init_format": "cloudinit-rpi", "devices": [tag for _, tag, _, _ in MODELS],
              "capabilities": ["user_required"],  # Imager 2.1 and newer; without a user the first start waits 10 minutes
              **{key: known[key] for key in ("extract_size", "extract_sha256", "image_download_size", "image_download_sha256", "release_date")}}
    models = [{"name": model, "tags": [tag], "icon": ICONS + picture, "description": text, "matching_type": "inclusive", "capabilities": []}
              for model, tag, picture, text in MODELS]
    group = {"name": "Media player OS", "description": "Media player operating systems", "icon": "icons/cat_media_players.png", "subitems": [system]}
    return {"imager": {"devices": models}, "os_list": [group]}


def local(args):
    image = args.image.resolve()
    known = json.loads(image.with_name(image.name.removesuffix(".img.xz") + ".json").read_text(encoding="utf-8"))
    if sha256(image) != known["image_download_sha256"]:
        sys.exit(f"{image.name} is damaged: download it again.")
    target = image.with_name("spotify-dac.rpi-imager-manifest")
    found = the_list(known, image.as_uri(), args.name, (PROJECT / "web/static/icon-192.png").as_uri())
    target.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("facts")
    add.add_argument("--image", type=Path, required=True)
    add.add_argument("--extract-size", type=int, required=True)
    add.add_argument("--extract-sha256", required=True)
    add.add_argument("--base", required=True)
    add = commands.add_parser("local")
    add.add_argument("image", type=Path)
    add.add_argument("--name", default="Spotify DAC")
    args = parser.parse_args()
    print(json.dumps(facts(args), indent=2) if args.command == "facts" else local(args))


if __name__ == "__main__":
    main()
