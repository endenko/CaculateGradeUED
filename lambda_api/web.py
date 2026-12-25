"""API Gateway HTTP API payload v2 entry point."""
import os

from apig_wsgi import make_lambda_handler
from flask import jsonify
from pymongo.errors import ServerSelectionTimeoutError

os.environ["OCR_BACKEND"] = "sqs"
from app import app
from db import MongoNotConfigured


@app.errorhandler(MongoNotConfigured)
@app.errorhandler(ServerSelectionTimeoutError)
def database_unavailable(_exc):
    return jsonify(success=False, error="MongoDB unavailable"), 503


handler = make_lambda_handler(app, binary_support=True)
