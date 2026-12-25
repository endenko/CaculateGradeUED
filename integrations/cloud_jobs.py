"""Direct uploads and durable OCR tickets for the Lambda deployment."""
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import db

LIMIT = 32 * 1024 * 1024
MODES = {"computer", "handwriting", "phone", "exam", "timetable", "detail"}


def enabled():
    return os.getenv("OCR_BACKEND") == "sqs"


@lru_cache
def client(service):
    import boto3
    from botocore.config import Config
    return boto3.client(service, config=Config(signature_version="s3v4") if service == "s3" else None)


def now():
    return datetime.now(timezone.utc)


def prepare(data):
    if not isinstance(data, dict):
        return {"error": "Expected upload options"}, 400
    mode = data.get("mode", "computer")
    if not isinstance(mode, str) or mode not in MODES:
        return {"error": "Invalid OCR mode"}, 400
    job_id = secrets.token_urlsafe(24)
    key = "uploads/" + job_id
    jobs = db.mongo().ocr_jobs
    upload = client("s3").generate_presigned_post(
        os.environ["OCR_BUCKET"], key, Conditions=[["content-length-range", 1, LIMIT]], ExpiresIn=300)
    jobs.insert_one({"_id": job_id, "key": key, "mode": mode, "status": "upload",
                                    "expires": now() + timedelta(hours=24)})
    return {"id": job_id, "upload": upload}, 201


def submit(data):
    from botocore.exceptions import ClientError
    job_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(job_id, str):
        return {"error": "Expected upload id"}, 400
    jobs = db.mongo().ocr_jobs
    ticket = {"_id": job_id, "expires": {"$gt": now()}}
    job = jobs.find_one(ticket)
    if not job:
        return {"error": "Unknown upload"}, 404
    if job["status"] == "upload":
        try:
            head = client("s3").head_object(Bucket=os.environ["OCR_BUCKET"], Key=job["key"])
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return {"error": "Upload missing"}, 409
            raise
        if not 0 < head["ContentLength"] <= LIMIT:
            return {"error": "Invalid upload size"}, 400
        jobs.update_one({**ticket, "status": "upload"},
                        {"$set": {"status": "queued", "etag": head["ETag"]}})
        ticket["expires"]["$gt"] = now()
        job = jobs.find_one(ticket)
        if not job:
            return {"error": "Unknown upload"}, 404
    # Repeating submit after a send/ack failure is safe; the worker claims the ticket atomically.
    if job["status"] == "queued" and not job.get("sent"):
        client("sqs").send_message(QueueUrl=os.environ["OCR_QUEUE_URL"],
                                   MessageBody=json.dumps({"id": job_id, "key": job["key"]}))
        jobs.update_one({"_id": job_id}, {"$set": {"sent": True}})
    return {"id": job_id, "accepted": True}, 202


def status(job_id):
    record = db.mongo().ocr_jobs.find_one({"_id": job_id, "expires": {"$gt": now()}},
                                          {"status": 1, "result": 1, "error": 1})
    if record is None:
        return {"found": False}
    record.pop("_id")
    return {"found": True, "id": job_id, **record}
