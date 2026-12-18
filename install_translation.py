"""Install pinned Argos OPUS-MT data for offline English ↔ Chinese translation."""

import hashlib
from io import BytesIO
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

PACKAGE = "translate-en_zh-1_9"
REVERSE = "translate-zh_en-1_9"
DIGEST = "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab"
REVERSE_DIGEST = "62e7af5a3a48b530e47b7b3e5c78c2de79073ecd815750d2bf3ab35b4a67da2d"
ROOT = Path(__file__).resolve().parent / ".models"
FILES = (
    "sentencepiece.model",
    "model/config.json",
    "model/model.bin",
    "model/shared_vocabulary.json",
    "README.md",
)


def install(data, package=PACKAGE, digest=DIGEST):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Unexpected translation model checksum")
    ROOT.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT) as staging, ZipFile(BytesIO(data)) as archive:
        for name in FILES:
            target = Path(staging) / package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with (
                archive.open(f"{package}/{name}") as source,
                target.open("wb") as output,
            ):
                copyfileobj(source, output)
        (Path(staging) / package).rename(ROOT / package)


if __name__ == "__main__":
    for package, digest in (
        (PACKAGE, DIGEST),
        (REVERSE, REVERSE_DIGEST),
    ):
        if (ROOT / package).exists():
            continue
        archive = ROOT.parent / f"{package}.argosmodel"
        if archive.is_file():
            install(archive.read_bytes(), package, digest)
        else:
            with urlopen(f"https://argos-net.com/v1/{package}.argosmodel", timeout=150) as response:
                install(response.read(80_000_000), package, digest)
