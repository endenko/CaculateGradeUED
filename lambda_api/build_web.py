"""Build the Python 3.12 x86_64 Lambda ZIP on Linux."""
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def build():
    if (sys.platform, platform.machine(), sys.version_info[:2]) != ("linux", "x86_64", (3, 12)):
        raise SystemExit("Use Linux x86_64 with Python 3.12 (see lambda_api/README.md).")
    output = ROOT / "dist/lambda"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        package = Path(temp) / "package"
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--no-compile",
            "--target", str(package), "-r", str(ROOT / "lambda_api/requirements-web.txt"),
        ], check=True)
        for name in ("app.py", "db.py", "utils.py", "lambda_api/web.py",
                     "ocr/__init__.py", "ocr/pipeline.py", "data/ke_hoach_dao_tao.json",
                     "data/danh_muc_mon.csv", "data/hoc_phan_ued.csv"):
            dest = package / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)
        for name in ("academics", "integrations"):
            shutil.copytree(ROOT / name, package / name, ignore=shutil.ignore_patterns("__pycache__"))
        files = sorted(path for path in package.rglob("*") if path.is_file())
        total = sum(path.stat().st_size for path in files)
        if total >= 250 * 1024**2:
            raise ValueError(f"Unpacked package exceeds Lambda ZIP quota: {total} bytes")
        archive = Path(temp) / "web.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as writer:
            for path in files:
                writer.write(path, path.relative_to(package))
        shutil.copyfile(archive, output / "web.zip")
        print(f"web.zip: {archive.stat().st_size:,} bytes, {total:,} bytes unpacked")


if __name__ == "__main__":
    build()
