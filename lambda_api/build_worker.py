"""Build the Lambda worker ZIP including its compressed native dependencies."""

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ZIP_LIMIT = 250 * 1024 * 1024


def write_zip(destination, files):
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in sorted(files):
            info = ZipInfo(name)
            info.external_attr = 0o644 << 16
            info.compress_type = ZIP_STORED if path.suffix == ".zip" else ZIP_DEFLATED
            with path.open("rb") as source, archive.open(info, "w") as output:
                shutil.copyfileobj(source, output)


def package_runtime(archive, dependencies):
    models = sorted((ROOT / "models").glob("*.onnx"))
    if not models:
        raise RuntimeError("Worker ONNX models are missing")
    files = [
        (path.relative_to(dependencies).as_posix(), path)
        for path in dependencies.rglob("*")
        if path.is_file() and path.suffix != ".pyc" and "__pycache__" not in path.parts
    ]
    files.extend((f"models/{model.name}", model) for model in models)
    write_zip(archive, files)
    with archive.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=ROOT / "dist" / "lambda")
    parser.add_argument("--find-links", type=Path, help="Install dependencies offline from this wheel directory")
    options = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64" or sys.version_info[:2] != (3, 12):
        parser.error("Build with Linux x86_64 Python 3.12 for the Lambda runtime")
    output = options.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    code = [ROOT / "db.py", ROOT / "utils.py", ROOT / "integrations" / "cloud_jobs.py",
            ROOT / "lambda_api" / "worker.py", ROOT / "lambda_api" / "worker_runtime.py"]
    for package in ("academics", "ocr"):
        code.extend((ROOT / package).rglob("*.py"))
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "dependencies"
        command = [
            sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--no-compile",
            "--target", str(target), "-r", str(ROOT / "lambda_api" / "requirements-worker.txt"),
        ]
        if options.find_links:
            command.extend(["--no-index", "--find-links", str(options.find_links.resolve())])
        subprocess.run(command, check=True)
        runtime = Path(directory) / "runtime.zip"
        digest = package_runtime(runtime, target)
        files = [(path.relative_to(ROOT).as_posix(), path) for path in code]
        files.append((f"lambda_api/runtime/{digest}.zip", runtime))
        extracted_size = sum(path.stat().st_size for _, path in files)
        if extracted_size > ZIP_LIMIT:
            raise RuntimeError(f"Extracted Lambda worker exceeds the 250 MiB limit: {extracted_size} bytes")
        with tempfile.TemporaryDirectory(dir=output) as staging:
            deployment = Path(staging) / "worker.zip"
            write_zip(deployment, files)
            deployment.replace(output / "worker.zip")

    print(f"worker.zip uses {extracted_size} / {ZIP_LIMIT} extracted Lambda bytes")


if __name__ == "__main__":
    main()
