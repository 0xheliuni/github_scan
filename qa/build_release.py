"""Build the source + offline models upgrade kit without Git metadata or local state."""

import gzip
import hashlib
import io
import runpy
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "repoatlas-automation"
OUTPUT = ROOT / ".dev" / f"{NAME}.tar.gz"
FILES = """
.dockerignore .env.example Dockerfile compose.yaml manage.py run.py start-demo.ps1
requirements.txt requirements-translation.txt install_translation.py qa/browser_smoke.py
qa/build_release.py README.md DEPLOY.md RUN.md SYSTEM_DESIGN.md AUTOMATION_PLAN.md UPGRADE.md
""".split()


def sources():
    paths = [ROOT / name for name in FILES]
    for app in ("config", "directory", "signups"):
        paths.extend(
            path
            for path in (ROOT / app).rglob("*")
            if path.suffix in {".py", ".css", ".js", ".html"} and path.is_file()
        )
    for path in sorted(paths):
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Unexpected release path: {path.name}")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if path.name == ".env.example":
            for line in data.decode().splitlines():
                key, _, value = line.partition("=")
                if key.endswith(("PASSWORD", "SECRET", "TOKEN", "_KEY", "_CLIENT_ID")) and value.strip():
                    raise ValueError("Only an unpopulated environment template can be packaged")
        yield path.relative_to(ROOT).as_posix(), data
    installer = runpy.run_path(str(ROOT / "install_translation.py"))
    for key, digest in (("PACKAGE", "DIGEST"), ("REVERSE", "REVERSE_DIGEST")):
        name = installer[key] + ".argosmodel"
        path = ROOT / name
        if not path.is_file():
            path = OUTPUT.parent / ("en-zh.argosmodel" if key == "PACKAGE" else name)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != installer[digest]:
            raise ValueError(f"Model checksum failed: {name}")
        yield name, data


def main():
    OUTPUT.parent.mkdir(exist_ok=True)
    manifest = {}
    with OUTPUT.open("wb") as out, gzip.GzipFile(fileobj=out, mode="wb", compresslevel=1, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w|") as archive:
            for name, data in sources():
                info = tarfile.TarInfo(f"{NAME}/{name}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
                manifest[info.name] = hashlib.sha256(data).digest()
    count = len(manifest)
    with tarfile.open(OUTPUT, "r|gz") as archive:
        for entry in archive:
            if (
                not entry.isfile()
                or manifest.pop(entry.name)
                != hashlib.file_digest(archive.extractfile(entry), "sha256").digest()
            ):
                raise ValueError(f"Archive verification failed: {entry.name}")
    if manifest:
        raise ValueError("Incomplete archive")
    with OUTPUT.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    Path(f"{OUTPUT}.sha256").write_text(f"{checksum}  {OUTPUT.name}\n", encoding="ascii", newline="\n")
    print(f"Verified {count} files, {OUTPUT.stat().st_size} bytes, SHA-256: {checksum}")


if __name__ == "__main__":
    main()
