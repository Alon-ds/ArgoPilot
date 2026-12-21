"""Plot photos: bytes live in S3 under {farm_id}/{plot_id}/photo, the key in the database."""

import logging
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Response, UploadFile
from pydantic import BaseModel

import repository
from config import settings
from database import connect_database
from plots import find_plot

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/plots", tags=["photos"])

MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}

class PhotoUploaded(BaseModel):
    plot_id: UUID
    key: str
    content_type: str


def s3_client():
    # Created per request, never at import time, so settings and credentials
    # are read when they are used (and tests can fake them).
    if not settings.aws_s3_bucket:
        raise HTTPException(status_code=503, detail="Photo storage is not configured.")
    return boto3.client("s3", region_name=settings.aws_region)


def storage_unavailable(error: Exception) -> HTTPException:
    logger.error("S3 request failed: %s", error, exc_info=error)
    return HTTPException(status_code=503, detail="Photo storage is unavailable.")


@router.post("/{plot_id}/photo", response_model=PhotoUploaded, status_code=201)
def upload_photo(plot_id: UUID, file: UploadFile):
    with connect_database() as connection:
        repository.ensure_photo_table(connection)
        plot = find_plot(connection, str(plot_id))
    if file.content_type not in PHOTO_TYPES:
        raise HTTPException(status_code=422, detail="Photo must be image/jpeg, image/png or image/webp.")
    data = file.file.read(MAX_PHOTO_BYTES + 1)
    if not data:
        raise HTTPException(status_code=422, detail="Photo file is empty.")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=422, detail="Photo must be 5 MB or smaller.")

    key = f"{plot['farm_id']}/{plot['id']}/photo"
    try:
        s3_client().put_object(
            Bucket=settings.aws_s3_bucket, Key=key, Body=data, ContentType=file.content_type
        )
    except (BotoCoreError, ClientError) as error:
        raise storage_unavailable(error) from error

    with connect_database() as connection:
        repository.replace_photo(connection, plot["id"], key, file.content_type)
    return {"plot_id": plot["id"], "key": key, "content_type": file.content_type}


@router.get("/{plot_id}/photo")
def download_photo(plot_id: UUID) -> Response:
    with connect_database() as connection:
        repository.ensure_photo_table(connection)
        find_plot(connection, str(plot_id))
        photo = repository.get_photo(connection, str(plot_id))
    if photo is None:
        raise HTTPException(status_code=404, detail="This plot has no photo yet.")
    try:
        body = s3_client().get_object(Bucket=settings.aws_s3_bucket, Key=photo["s3_key"])["Body"].read()
    except (BotoCoreError, ClientError) as error:
        raise storage_unavailable(error) from error
    return Response(content=body, media_type=photo["content_type"])
