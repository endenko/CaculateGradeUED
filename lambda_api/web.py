"""API Gateway HTTP API payload v2 entry point."""
import os

from apig_wsgi import make_lambda_handler
import db

if not db.MONGO_ENABLED:
    raise RuntimeError("Set MONGODB_URI for the Lambda API")
os.environ["OCR_BACKEND"] = "sqs"
from app import app

handler = make_lambda_handler(app, binary_support=True)
