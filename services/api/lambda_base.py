import json
import base64
import binascii
import logging
import os
import re
import uuid

import boto3  # pyright: ignore[reportMissingImports]
from botocore.config import Config  # pyright: ignore[reportMissingImports]
from botocore.exceptions import ClientError  # pyright: ignore[reportMissingImports]

# Environment variables
STORAGE_BUCKET = os.environ.get("STORAGE_BUCKET")
AWS_REGION = os.environ.get("AWS_REGION", "eu-west-2")
QUEUE_URL = os.environ.get("QUEUE_URL")


# AWS clients
s3 = boto3.client(
    "s3",
    region_name=AWS_REGION,
    endpoint_url=f"https://s3.{AWS_REGION}.amazonaws.com",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual"},
    ),
)

sqs = boto3.client(
    "sqs",
    region_name=AWS_REGION,
)


# Formats Convertix knows about
SUPPORTED_FORMATS = {
    "avif",
    "gif",
    "pdf",
    "docx",
    "txt",
    "xlsx",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "heic",
    "heif",
    "svg",
    "mp3",
    "wav",
    "mp4",
    "webm",
}


# Conversion routes that are actually implemented
SUPPORTED_CONVERSIONS = {
    ("jpg", "avif"),
    ("jpg", "gif"),
    ("jpg", "heic"),
    ("jpeg", "avif"),
    ("jpeg", "gif"),
    ("jpeg", "heic"),
    ("docx", "pdf"),
    ("xlsx", "pdf"),
    ("txt", "pdf"),
    ("txt", "docx"),
    ("png", "jpg"),
    ("png", "jpeg"),
    ("png", "webp"),
    ("png", "pdf"),
    ("jpg", "png"),
    ("jpg", "webp"),
    ("jpg", "pdf"),
    ("jpeg", "png"),
    ("jpeg", "webp"),
    ("jpeg", "pdf"),
    ("webp", "png"),
    ("webp", "jpg"),
    ("webp", "jpeg"),
    ("heic", "jpg"),
    ("heic", "jpeg"),
    ("heic", "png"),
    ("heic", "webp"),
    ("heif", "jpg"),
    ("heif", "jpeg"),
    ("heif", "png"),
    ("heif", "webp"),
    ("svg", "png"),
    ("svg", "jpg"),
    ("svg", "jpeg"),
    ("svg", "webp"),
    ("mp3", "wav"),
    ("wav", "mp3"),
    ("mp4", "webm"),
    ("webm", "mp4"),
}


# File types that can currently be uploaded
UPLOAD_FORMATS = {
    "pdf",
    "docx",
    "xlsx",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "heic",
    "heif",
    "svg",
    "txt",
    "mp3",
    "wav",
    "mp4",
    "webm",
}


UPLOAD_CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "heic": "image/heic",
    "heif": "image/heif",
    "svg": "image/svg+xml",
    "txt": "text/plain",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "mp4": "video/mp4",
    "webm": "video/webm",
}


# Logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

MAX_JSON_BYTES = 16384
UPLOAD_KEY_PATTERN = re.compile(
    r"uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/input\.[a-z0-9]+",
    re.IGNORECASE,
)


class InvalidRequest(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.status = status


def parse_request_body(event):
    raw = event.get("body") or "{}"
    if not isinstance(raw, str):
        raise InvalidRequest("invalid_json")
    if len(raw) > MAX_JSON_BYTES * 2:
        raise InvalidRequest("body_too_large", 413)
    try:
        payload = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") else raw.encode("utf-8")
        if len(payload) > MAX_JSON_BYTES:
            raise InvalidRequest("body_too_large", 413)
        body = json.loads(payload)
    except (json.JSONDecodeError, UnicodeError, binascii.Error) as error:
        raise InvalidRequest("invalid_json") from error
    if not isinstance(body, dict):
        raise InvalidRequest("json_object_required")
    for field in ("filename", "content_type", "source_format", "target_format", "input_key", "compression_level", "operation"):
        if field in body and not isinstance(body[field], str):
            raise InvalidRequest("invalid_field_type")
    if "input_keys" in body and (
        not isinstance(body["input_keys"], list)
        or not all(isinstance(key, str) for key in body["input_keys"])
    ):
        raise InvalidRequest("invalid_input_keys")
    return body


def is_upload_key(value):
    return isinstance(value, str) and UPLOAD_KEY_PATTERN.fullmatch(value) is not None


def response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {
            "content-type": "application/json",
            "cache-control": "private, no-store",
            "x-content-type-options": "nosniff",
        },
        "body": json.dumps(body),
    }



def wake_worker_after_enqueue():
    """Best-effort wake after durable enqueue; scheduled reconciliation is the fallback."""
    cluster = os.environ.get("WORKER_ECS_CLUSTER")
    service = os.environ.get("WORKER_ECS_SERVICE")
    if not cluster or not service:
        return
    try:
        ecs = boto3.client("ecs", region_name=AWS_REGION, config=Config(
            connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 2}
        ))
        services = ecs.describe_services(cluster=cluster, services=[service]).get("services", [])
        if len(services) != 1 or services[0].get("status") != "ACTIVE":
            raise RuntimeError("Worker service unavailable")
        if services[0]["desiredCount"] == 0:
            ecs.update_service(cluster=cluster, service=service, desiredCount=1)
    except Exception:
        logger.exception("Worker wake failed; scheduled reconciler will retry queued work")


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method")

    path = event.get("rawPath")

    # ---------------------------------------------------------
    # GET /health
    # ---------------------------------------------------------

    if method == "GET" and path == "/health":
        return response(
            200,
            {
                "status": "ok",
                "service": "convertix-api",
                "environment": "dev",
            },
        )

    # ---------------------------------------------------------
    # POST /uploads
    # ---------------------------------------------------------

    if method == "POST" and path == "/uploads":
        try:
            body = parse_request_body(event)

        except InvalidRequest as error:
            return response(
                error.status,
                {
                    "error": str(error),
                },
            )

        filename = str(body.get("filename", "")).strip()

        if len(filename) > 255 or re.search(r"[\x00-\x1f\x7f]", filename):
            return response(400, {"error": "invalid_filename"})

        browser_content_type = str(
            body.get(
                "content_type",
                "application/octet-stream",
            )
        ).strip()

        if not filename:
            return response(
                400,
                {
                    "error": "filename_required",
                },
            )

        filename_parts = filename.rsplit(".", 1)

        if len(filename_parts) != 2:
            return response(
                400,
                {
                    "error": "file_extension_required",
                },
            )

        source_format = filename_parts[1].lower()

        if source_format not in UPLOAD_FORMATS:
            return response(
                400,
                {
                    "error": "unsupported_upload_format",
                    "format": source_format,
                },
            )

        content_type = UPLOAD_CONTENT_TYPES.get(
            source_format,
            browser_content_type or "application/octet-stream",
        )

        if not STORAGE_BUCKET:
            logger.error("STORAGE_BUCKET environment variable is not configured")

            return response(
                500,
                {
                    "error": "storage_not_configured",
                },
            )

        upload_id = str(uuid.uuid4())

        object_key = f"uploads/{upload_id}/input.{source_format}"

        try:
            upload_url = s3.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": STORAGE_BUCKET,
                    "Key": object_key,
                    "ContentType": content_type,
                },
                ExpiresIn=900,
            )

        except Exception:
            logger.exception(
                "Failed to create upload URL for %s",
                upload_id,
            )

            return response(
                500,
                {
                    "error": "failed_to_create_upload_url",
                },
            )

        logger.info(
            "Created upload URL for %s at %s",
            upload_id,
            object_key,
        )

        return response(
            200,
            {
                "upload_id": upload_id,
                "object_key": object_key,
                "upload_url": upload_url,
                "content_type": content_type,
                "expires_in": 900,
            },
        )

    # ---------------------------------------------------------
    # GET /conversions/{conversion_id}
    # ---------------------------------------------------------

    if method == "GET" and path.startswith("/conversions/"):
        path_parameters = event.get("pathParameters") or {}

        conversion_id = str(path_parameters.get("conversion_id", "")).strip()

        if not conversion_id:
            return response(
                400,
                {
                    "error": "conversion_id_required",
                },
            )

        try:
            uuid.UUID(conversion_id)

        except ValueError:
            return response(
                400,
                {
                    "error": "invalid_conversion_id",
                },
            )

        if not STORAGE_BUCKET:
            logger.error("STORAGE_BUCKET environment variable is not configured")

            return response(
                500,
                {
                    "error": "storage_not_configured",
                },
            )

        output_prefix = f"conversions/{conversion_id}/"

        try:
            objects = s3.list_objects_v2(
                Bucket=STORAGE_BUCKET,
                Prefix=output_prefix,
                MaxKeys=2,
            )

            contents = objects.get("Contents", [])
            matching_objects = [
                item
                for item in contents
                if item["Key"].startswith(f"{output_prefix}output.")
            ]
            failure_key = f"{output_prefix}failure.json"
            has_failure = any(item["Key"] == failure_key for item in contents)

            if not matching_objects:
                if has_failure:
                    return response(
                        200,
                        {
                            "conversion_id": conversion_id,
                            "status": "failed",
                            "message": (
                                "Convertix couldn’t convert this file. "
                                "Check that the file is valid and try again."
                            ),
                        },
                    )

                return response(
                    200,
                    {
                        "conversion_id": conversion_id,
                        "status": "processing",
                    },
                )

            output_key = matching_objects[0]["Key"]

            object_metadata = s3.head_object(
                Bucket=STORAGE_BUCKET,
                Key=output_key,
            )

        except ClientError:
            logger.exception(
                "Failed to check conversion %s",
                conversion_id,
            )

            return response(
                500,
                {
                    "error": "failed_to_check_conversion",
                },
            )

        output_extension = output_key.rsplit(".", 1)[-1].lower()

        content_type = object_metadata.get(
            "ContentType",
            "application/octet-stream",
        )

        try:
            download_url = s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": STORAGE_BUCKET,
                    "Key": output_key,
                    "ResponseContentType": content_type,
                    "ResponseContentDisposition": (
                        f"attachment; "
                        f'filename="convertix-{conversion_id}.{output_extension}"'
                    ),
                },
                ExpiresIn=900,
            )

        except Exception:
            logger.exception(
                "Failed to create download URL for conversion %s",
                conversion_id,
            )

            return response(
                500,
                {
                    "error": "failed_to_create_download_url",
                },
            )

        return response(
            200,
            {
                "conversion_id": conversion_id,
                "status": "completed",
                "output_key": output_key,
                "content_type": content_type,
                "size": object_metadata.get("ContentLength"),
                "download_url": download_url,
                "download_expires_in": 900,
            },
        )

    # ---------------------------------------------------------
    # POST /conversions
    # ---------------------------------------------------------

    if method == "POST" and path == "/conversions":
        try:
            body = parse_request_body(event)

        except InvalidRequest as error:
            return response(
                error.status,
                {
                    "error": str(error),
                },
            )

        source_format = str(body.get("source_format", "")).lower().strip()
        target_format = str(body.get("target_format", "")).lower().strip()
        compression_level = str(body.get("compression_level", "")).lower().strip()
        input_key = str(body.get("input_key", "")).strip()
        raw_input_keys = body.get("input_keys")
        input_keys = (
            [str(value).strip() for value in raw_input_keys]
            if isinstance(raw_input_keys, list)
            else []
        )

        is_pdf_compression = source_format == "pdf" and target_format == "pdf"
        is_image_pdf_batch = (
            source_format in {"jpg", "jpeg", "png"}
            and target_format == "pdf"
            and bool(input_keys)
        )

        if is_pdf_compression:
            allowed_compression_levels = {
                "light",
                "balanced",
                "maximum",
            }

            if compression_level not in allowed_compression_levels:
                return response(
                    400,
                    {
                        "error": "invalid_compression_level",
                        "allowed": sorted(allowed_compression_levels),
                    },
                )

        if not source_format:
            return response(
                400,
                {
                    "error": "source_format_required",
                },
            )

        if not target_format:
            return response(
                400,
                {
                    "error": "target_format_required",
                },
            )

        if source_format not in SUPPORTED_FORMATS:
            return response(
                400,
                {
                    "error": "unsupported_source_format",
                    "format": source_format,
                },
            )

        if target_format not in SUPPORTED_FORMATS:
            return response(
                400,
                {
                    "error": "unsupported_target_format",
                    "format": target_format,
                },
            )

        if source_format == target_format and not is_pdf_compression:
            return response(
                400,
                {
                    "error": "source_and_target_formats_are_identical",
                },
            )

        if (
            not is_pdf_compression
            and (
                source_format,
                target_format,
            )
            not in SUPPORTED_CONVERSIONS
        ):
            return response(
                400,
                {
                    "error": "unsupported_conversion",
                    "source_format": source_format,
                    "target_format": target_format,
                },
            )

        if is_image_pdf_batch:
            if len(input_keys) > 20:
                return response(
                    400,
                    {
                        "error": "too_many_input_files",
                        "limit": 20,
                    },
                )

            if any(not key for key in input_keys):
                return response(
                    400,
                    {
                        "error": "invalid_input_key",
                    },
                )
        elif not input_key:
            return response(
                400,
                {
                    "error": "input_key_required",
                },
            )

        candidate_input_keys = input_keys if is_image_pdf_batch else [input_key]

        if any(not is_upload_key(key) for key in candidate_input_keys):
            return response(
                400,
                {
                    "error": "invalid_input_key",
                },
            )

        expected_extensions = {
            source_format,
        }

        if source_format == "jpg":
            expected_extensions.add("jpeg")

        if source_format == "jpeg":
            expected_extensions.add("jpg")

        if any(
            not any(
                key.lower().endswith(f".{extension}")
                for extension in expected_extensions
            )
            for key in candidate_input_keys
        ):
            return response(
                400,
                {
                    "error": "input_format_mismatch",
                    "source_format": source_format,
                },
            )

        if not QUEUE_URL:
            logger.error("QUEUE_URL environment variable is not configured")

            return response(
                500,
                {
                    "error": "queue_not_configured",
                },
            )

        conversion_id = str(uuid.uuid4())

        job = {
            "conversion_id": conversion_id,
            "source_format": source_format,
            "target_format": target_format,
        }

        if is_image_pdf_batch:
            job["input_keys"] = input_keys
        else:
            job["input_key"] = input_key

        if is_pdf_compression:
            job["compression_level"] = compression_level

        try:
            sqs_response = sqs.send_message(
                QueueUrl=QUEUE_URL,
                MessageBody=json.dumps(job),
            )

        except Exception:
            logger.exception(
                "Failed to queue conversion %s",
                conversion_id,
            )

            return response(
                500,
                {
                    "error": "failed_to_queue_conversion",
                },
            )

        wake_worker_after_enqueue()

        logger.info(
            "Queued conversion %s as SQS message %s",
            conversion_id,
            sqs_response.get("MessageId"),
        )

        response_body = {
            "conversion_id": conversion_id,
            "source_format": source_format,
            "target_format": target_format,
            "status": "queued",
        }

        if is_image_pdf_batch:
            response_body["input_keys"] = input_keys
        else:
            response_body["input_key"] = input_key

        if is_pdf_compression:
            response_body["compression_level"] = compression_level

        return response(
            202,
            response_body,
        )

    # ---------------------------------------------------------
    # Unknown route
    # ---------------------------------------------------------

    return response(
        404,
        {
            "error": "not_found",
        },
    )
