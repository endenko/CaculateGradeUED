"""Expand the packaged native OCR dependencies into Lambda's scratch space."""

import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile


@lru_cache(maxsize=1)
def _load_worker():
    packaged = Path(__file__).resolve().with_name("runtime")
    archive, = packaged.glob("*.zip")
    scratch = Path(tempfile.gettempdir())
    target = scratch / f"ocr-runtime-{archive.stem}"
    if not target.is_dir():
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            extracted = Path(directory) / "extracted"
            with ZipFile(archive) as zipped:
                zipped.extractall(extracted)
            extracted.rename(target)
    sys.path.insert(0, str(target))
    os.environ.setdefault("MODELS_DIR", str(target / "models"))
    os.environ.setdefault("OCR_LIGHT", "1")
    os.environ.setdefault("OCR_HANDWRITING_ENGINE", "rapid")
    os.environ.setdefault("OMP_NUM_THREADS", "1")

    from lambda_api.worker import handler
    return handler


def handler(event, context):
    return _load_worker()(event, context)
