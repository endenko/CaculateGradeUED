"""Run with OCR_TEST_MONGO_URI and moto installed to exercise the cloud queue."""

import json
import os
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from integrations import cloud_jobs
from lambda_api import worker


@unittest.skipUnless(os.environ.get("OCR_TEST_MONGO_URI"), "Requires a test MongoDB instance and moto")
class CloudJobTests(unittest.TestCase):
    def setUp(self):
        from moto import mock_aws
        from pymongo import MongoClient

        mongo = MongoClient(os.environ["OCR_TEST_MONGO_URI"], serverSelectionTimeoutMS=5000)
        self.addCleanup(mongo.close)
        database = mongo[f"ocr_test_{uuid4().hex}"]
        self.addCleanup(mongo.drop_database, database.name)
        self.enterContext(patch("db.mongo", return_value=database))
        self.enterContext(patch.dict(os.environ, {
            "AWS_DEFAULT_REGION": "us-east-1", "OCR_BUCKET": "ued-test", "OCR_DLQ_ARN": "dlq",
        }))
        self.enterContext(mock_aws())
        cloud_jobs.client.cache_clear()
        self.addCleanup(cloud_jobs.client.cache_clear)
        self.jobs = database.ocr_jobs
        self.s3 = cloud_jobs.client("s3")
        self.s3.create_bucket(Bucket="ued-test")
        self.sqs = cloud_jobs.client("sqs")
        self.queue = self.sqs.create_queue(QueueName="ocr")["QueueUrl"]
        self.enterContext(patch.dict(os.environ, {"OCR_QUEUE_URL": self.queue}))
        self.context = SimpleNamespace(get_remaining_time_in_millis=lambda: 90000)

    def upload(self, image):
        ticket, status_code = cloud_jobs.prepare({"mode": "computer"})
        self.assertEqual(status_code, 201)
        self.s3.put_object(Bucket="ued-test", Key=ticket["upload"]["fields"]["key"], Body=image)
        return ticket["id"]

    def delivery(self, job_id, source="queue"):
        return worker.handler({"Records": [{
            "messageId": "message", "body": json.dumps({"id": job_id}), "eventSourceARN": source,
        }]}, self.context)

    def test_submit_retries_and_duplicate_deliveries_complete_once(self):
        job_id = self.upload(b"test image bytes")
        with patch.object(self.sqs, "send_message", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                cloud_jobs.submit({"id": job_id})
        self.assertEqual(cloud_jobs.status(job_id)["status"], "queued")
        for _ in range(2):
            self.assertEqual(cloud_jobs.submit({"id": job_id})[1], 202)
        messages = self.sqs.receive_message(QueueUrl=self.queue, MaxNumberOfMessages=10)["Messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(json.loads(messages[0]["Body"])["id"], job_id)

        def run(path, mode):
            self.assertEqual(mode, "computer")
            self.assertEqual(Path(path).read_bytes(), b"test image bytes")
            with self.assertLogs(worker.log, level="ERROR"):
                duplicate = self.delivery(job_id)
            self.assertEqual(duplicate, {"batchItemFailures": [{"itemIdentifier": "message"}]})
            return {"success": True, "data": []}

        with patch.object(worker, "_run_ocr_file", side_effect=run) as runner:
            self.assertEqual(self.delivery(job_id), {"batchItemFailures": []})
            self.assertEqual(self.delivery(job_id), {"batchItemFailures": []})
            self.assertEqual(self.delivery(job_id, "dlq"), {"batchItemFailures": []})
            runner.assert_called_once()
        self.assertEqual(cloud_jobs.status(job_id)["status"], "done")

    def test_timed_out_claim_retries_and_dlq_finishes_failed_job(self):
        job_id = self.upload(b"test image bytes")
        cloud_jobs.submit({"id": job_id})
        self.jobs.update_one({"_id": job_id}, {"$set": {
            "status": "running", "owner": "old", "lease": cloud_jobs.now() - timedelta(seconds=1),
        }})
        with patch.object(worker, "_run_ocr_file", side_effect=RuntimeError("unavailable")) as runner:
            with self.assertLogs(worker.log, level="ERROR"):
                failed = self.delivery(job_id)
            self.assertEqual(failed, {"batchItemFailures": [{"itemIdentifier": "message"}]})
            runner.assert_called_once()
        self.assertEqual(cloud_jobs.status(job_id)["status"], "queued")
        self.assertEqual(self.delivery(job_id, "dlq"), {"batchItemFailures": []})
        self.assertEqual(cloud_jobs.status(job_id)["error"], "OCR retries exhausted")

    def test_invalid_image_and_expired_ticket(self):
        job_id = self.upload(b"not an image")
        self.assertEqual(cloud_jobs.submit({"id": job_id})[1], 202)
        self.assertEqual(self.delivery(job_id), {"batchItemFailures": []})
        self.assertEqual(cloud_jobs.status(job_id)["status"], "error")

        expired = self.upload(b"expired")
        self.jobs.update_one({"_id": expired}, {"$set": {
            "status": "queued", "expires": cloud_jobs.now() - timedelta(seconds=1),
        }})
        self.assertEqual(cloud_jobs.submit({"id": expired})[1], 404)
        self.assertFalse(cloud_jobs.status(expired)["found"])
        with patch.object(worker, "_run_ocr_file") as runner:
            self.assertEqual(self.delivery(expired), {"batchItemFailures": []})
            runner.assert_not_called()
