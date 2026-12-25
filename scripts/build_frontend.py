"""Build only public files for the CloudFront S3 origin."""
from hashlib import sha256
from pathlib import Path
import shutil

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "dist" / "frontend"


def static_url(endpoint, filename):
    if endpoint != "static":
        raise ValueError(f"No static URL for endpoint {endpoint}")
    return "/static/" + filename


def build():
    env = Environment(
        loader=FileSystemLoader(ROOT / "templates"), autoescape=True, undefined=StrictUndefined
    )
    html = env.get_template("index.html").render(url_for=static_url).encode("utf-8")
    if OUTPUT.resolve() != OUTPUT:
        raise ValueError(f"Build directory must resolve to {OUTPUT}")
    if OUTPUT.exists():
        shutil.rmtree(OUTPUT)

    shutil.copytree(ROOT / "static", OUTPUT / "static")
    (OUTPUT / "index.html").write_bytes(html)
    version = sha256(html)
    for asset in sorted((OUTPUT / "static").rglob("*")):
        if asset.is_file():
            version.update(asset.relative_to(OUTPUT).as_posix().encode("utf-8"))
            version.update(sha256(asset.read_bytes()).digest())
    for filename in ("sw.js", "manifest.webmanifest", "offline.html"):
        shutil.copy2(ROOT / "static" / filename, OUTPUT / filename)
    worker = OUTPUT / "sw.js"
    worker.write_text(
        f'self.UED_STATIC_VERSION = "{version.hexdigest()[:16]}";\n'
        + worker.read_text(encoding="utf-8"),
        encoding="utf-8",
    )


if __name__ == "__main__":
    build()
