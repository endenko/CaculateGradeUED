"""SQS event handler. Enable ReportBatchItemFailures on the event source."""
import json
import logging
import os
import secrets
import tempfile
from contextlib import closing
from datetime import timedelta

import db
from integrations.cloud_jobs import client, now, LIMIT
from ocr.pipeline import _run_ocr_file

log = logging.getLogger(__name__)


def process(record, context):
    job_id = json.loads(record["body"])["id"]
    jobs = db.mongo().ocr_jobs
    started = now()
    ticket = {"_id": job_id, "expires": {"$gt": started}}
    available = {**ticket, "$or": [
        {"status": "queued"}, {"status": "running", "lease": {"$lte": started}}]}
    if record.get("eventSourceARN") == os.getenv("OCR_DLQ_ARN", "unset"):
        if not jobs.update_one(available, {"$set": {
                "status": "error", "error": "OCR retries exhausted"}}).matched_count:
            if jobs.find_one({**ticket, "status": "running"}):
                raise RuntimeError("OCR ticket is being processed")
        return
    owner = secrets.token_hex(12)
    lease = started + timedelta(milliseconds=context.get_remaining_time_in_millis())
    job = jobs.find_one_and_update(available, {"$set": {"status": "running", "owner": owner, "lease": lease}})
    if not job:
        if jobs.find_one({**ticket, "status": {"$in": ["queued", "running"]}}):
            raise RuntimeError("OCR ticket is being processed")
        return
    claim = {"_id": job_id, "owner": owner, "status": "running"}
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "image")
            obj = client("s3").get_object(Bucket=os.environ["OCR_BUCKET"], Key=job["key"], IfMatch=job["etag"])
            with closing(obj["Body"]) as stream, open(path, "wb") as output:
                if obj["ContentLength"] > LIMIT:
                    raise ValueError("Image exceeds upload limit")
                for chunk in stream.iter_chunks(65536):
                    output.write(chunk)
            result = _run_ocr_file(path, job["mode"])
        state = {"status": "done", "result": result} if result["success"] else {
            "status": "error", "error": result["error"]}
        jobs.update_one(claim, {"$set": state})
    except Exception:
        jobs.update_one(claim, {"$set": {"status": "queued"}})
        raise


def handler(event, context):
    failures = []
    for record in event["Records"]:
        try:
            process(record, context)
        except Exception:
            log.exception("OCR message failed: %s", record["messageId"])
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
