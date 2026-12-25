"""API Gateway HTTP API payload v2 entry point."""
import os

from apig_wsgi import make_lambda_handler
from flask import jsonify
from pymongo.errors import ServerSelectionTimeoutError

os.environ["OCR_BACKEND"] = "sqs"
from app import app
import db
from db import MongoNotConfigured


@app.errorhandler(MongoNotConfigured)
@app.errorhandler(ServerSelectionTimeoutError)
def database_unavailable(_exc):
    return jsonify(success=False, error="MongoDB unavailable"), 503


http_handler = make_lambda_handler(app, binary_support=True)


def handler(event, context):
    # A signed direct Lambda invocation from CI has no API Gateway envelope.
    if event == {"operation": "initialize-catalog"}:
        if not os.environ.get("MONGODB_URI"):
            return {"configured": False}
        stats = db.stats()
        if not stats.get("subjects"):
            db.seed_from_csv()
            stats = db.stats()
        return {"configured": True, "subjects": stats["subjects"]}
    return http_handler(event, context)
