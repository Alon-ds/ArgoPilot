"""Plot photo endpoints against a fake S3 (moto) and isolated SQLite databases."""

import json
import os
import sqlite3
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import boto3
from botocore.exceptions import ConnectTimeoutError, EndpointConnectionError, NoCredentialsError
from moto import mock_aws

import catalogs
import farms
import photos
import plots
from config import settings
from database import connect_database
from main import app

BUCKET = "agropilot-test-photos"
BOUNDARY = "----agropilot-test-boundary"
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-bytes" * 10
PNG = b"\x89PNG\r\n\x1a\n" + b"png-bytes" * 10


def multipart(field="file", filename="north.jpg", content_type="image/jpeg", data=JPEG):
    head = (
        f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{field}\"; "
        f"filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n"
    ).encode()
    return head + data + f"\r\n--{BOUNDARY}--\r\n".encode()


class PhotoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.database = Path(directory) / "test.db"
        seed = (Path(__file__).resolve().parents[1] / "seed_registry.sh").read_text()
        sql = seed.split("<<'SQL'\n", 1)[1].split("\nSQL", 1)[0]
        with closing(sqlite3.connect(self.database)) as connection:
            connection.executescript(sql)
        for module in (catalogs, farms, plots, photos):
            self.stack.enter_context(
                patch.object(module, "connect_database", lambda: connect_database(self.database))
            )
        self.stack.enter_context(mock_aws())
        self.stack.enter_context(patch.object(settings, "aws_s3_bucket", BUCKET))
        self.stack.enter_context(patch.object(settings, "aws_region", "us-east-1"))
        self.s3 = boto3.client("s3", region_name="us-east-1")
        self.s3.create_bucket(Bucket=BUCKET)
        with connect_database(self.database) as connection:
            self.plot = dict(connection.execute("SELECT * FROM plots LIMIT 1").fetchone())
            self.other_farm = connection.execute(
                "SELECT id FROM farms WHERE id != ?", (self.plot["farm_id"],)
            ).fetchone()[0]
        self.path = f"/v1/plots/{self.plot['id']}/photo"
        self.key = f"{self.plot['farm_id']}/{self.plot['id']}/photo"

    async def call(self, method, url, body=b"", content_type=None):
        url = urlsplit(url)
        messages = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        headers = [(b"content-type", content_type.encode())] if content_type else []
        await app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": method, "scheme": "http", "path": url.path, "raw_path": url.path.encode(),
            "query_string": b"", "root_path": "", "headers": headers,
            "server": ("test", 80), "client": ("test", 1),
        }, receive, send)
        return (messages[0]["status"], dict(messages[0]["headers"]),
                b"".join(message.get("body", b"") for message in messages[1:]))

    async def upload(self, path=None, **kwargs):
        status, headers, body = await self.call(
            "POST", path or self.path, multipart(**kwargs),
            f"multipart/form-data; boundary={BOUNDARY}")
        return status, headers, json.loads(body)

    def assert_problem(self, response, status, code):
        actual, headers, body = response
        self.assertEqual(actual, status)
        self.assertEqual(headers[b"content-type"], b"application/problem+json")
        self.assertEqual(body["code"], code)
        self.assertEqual(body["status"], status)
        return headers

    def bucket_keys(self):
        return [item["Key"] for item in self.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]

    def stored_row(self):
        with connect_database(self.database) as connection:
            row = connection.execute(
                "SELECT s3_key, content_type FROM plot_photos WHERE plot_id = ?", (self.plot["id"],)
            ).fetchone()
        return None if row is None else dict(row)

    def test_aws_is_isolated_from_the_developers_machine(self):
        credentials = boto3.Session().get_credentials()
        self.assertEqual(credentials.method, "env")  # never the shared file in ~/.aws
        self.assertFalse(Path(os.environ["AWS_SHARED_CREDENTIALS_FILE"]).exists())
        self.assertNotIn("AWS_PROFILE", os.environ)
        self.assertEqual(settings.aws_s3_bucket, BUCKET)

    async def test_upload_stores_the_object_the_key_and_the_row(self):
        status, _, body = await self.upload()
        self.assertEqual(status, 201)
        self.assertEqual(body, {"plot_id": self.plot["id"], "key": self.key, "content_type": "image/jpeg"})
        self.assertEqual(self.bucket_keys(), [self.key])
        stored = self.s3.get_object(Bucket=BUCKET, Key=self.key)
        self.assertEqual(stored["Body"].read(), JPEG)
        self.assertEqual(stored["ContentType"], "image/jpeg")
        self.assertEqual(self.stored_row(), {"s3_key": self.key, "content_type": "image/jpeg"})

    async def test_plot_json_gets_no_photo_fields(self):
        await self.upload()
        status, _, body = await self.call("GET", f"/v1/plots/{self.plot['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.plot)

    async def test_second_upload_overwrites_the_same_key(self):
        await self.upload()
        status, _, body = await self.upload(filename="north.png", content_type="image/png", data=PNG)
        self.assertEqual((status, body["content_type"]), (201, "image/png"))
        self.assertEqual(self.bucket_keys(), [self.key])
        stored = self.s3.get_object(Bucket=BUCKET, Key=self.key)
        self.assertEqual((stored["Body"].read(), stored["ContentType"]), (PNG, "image/png"))
        self.assertEqual(self.stored_row(), {"s3_key": self.key, "content_type": "image/png"})

    async def test_key_uses_the_plots_current_farm(self):
        with connect_database(self.database) as connection:
            connection.execute("UPDATE plots SET farm_id = ? WHERE id = ?",
                               (self.other_farm, self.plot["id"]))
        _, _, body = await self.upload()
        self.assertEqual(body["key"], f"{self.other_farm}/{self.plot['id']}/photo")
        self.assertEqual(self.bucket_keys(), [body["key"]])

    async def test_webp_and_the_five_megabyte_limit(self):
        status, _, _ = await self.upload(content_type="image/webp", data=b"x" * (5 * 1024 * 1024))
        self.assertEqual(status, 201)  # exactly 5 MB is allowed
        response = await self.upload(data=b"x" * (5 * 1024 * 1024 + 1))
        self.assert_problem(response, 422, "VALIDATION")
        self.assertEqual(self.s3.get_object(Bucket=BUCKET, Key=self.key)["ContentType"], "image/webp")

    async def test_download_returns_the_bytes_and_content_type(self):
        await self.upload(filename="a.png", content_type="image/png", data=PNG)
        status, headers, body = await self.call("GET", self.path)
        self.assertEqual((status, body), (200, PNG))
        self.assertEqual(headers[b"content-type"], b"image/png")

    async def test_unknown_plot_and_missing_photo_are_404(self):
        missing = f"/v1/plots/{uuid4()}/photo"
        self.assert_problem(await self.upload(path=missing), 404, "NOT_FOUND")
        status, headers, body = await self.call("GET", missing)
        self.assert_problem((status, headers, json.loads(body)), 404, "NOT_FOUND")
        status, headers, body = await self.call("GET", self.path)
        self.assert_problem((status, headers, json.loads(body)), 404, "NOT_FOUND")
        self.assertEqual(self.bucket_keys(), [])

    async def test_invalid_uploads_are_422_and_never_reach_s3(self):
        cases = {
            "empty file": dict(data=b""),
            "text file": dict(filename="a.txt", content_type="text/plain"),
            "gif": dict(filename="a.gif", content_type="image/gif"),
            "wrong field name": dict(field="photo"),
        }
        with patch.object(photos, "s3_client") as client:
            for name, kwargs in cases.items():
                with self.subTest(name):
                    self.assert_problem(await self.upload(**kwargs), 422, "VALIDATION")
            status, headers, body = await self.call("POST", self.path, b"", "multipart/form-data; boundary=x")
            self.assert_problem((status, headers, json.loads(body)), 422, "VALIDATION")
            status, headers, body = await self.call("GET", "/v1/plots/not-a-uuid/photo")
            self.assert_problem((status, headers, json.loads(body)), 422, "VALIDATION")
            client.assert_not_called()
        self.assertEqual(self.bucket_keys(), [])

    async def test_missing_credentials_is_503_and_keeps_the_stored_key(self):
        await self.upload()
        before = self.stored_row()
        with patch.object(photos.boto3, "client", side_effect=NoCredentialsError()), \
                self.assertLogs("photos", "ERROR") as logs:
            headers = self.assert_problem(await self.upload(data=PNG, content_type="image/png"),
                                          503, "UNAVAILABLE")
        self.assertEqual(headers[b"retry-after"], b"5")
        self.assertIn("Unable to locate credentials", logs.output[0])
        self.assertEqual(self.stored_row(), before)
        self.assertEqual(self.s3.get_object(Bucket=BUCKET, Key=self.key)["Body"].read(), JPEG)

    async def test_s3_down_is_503_on_upload_and_download(self):
        await self.upload()
        for error in (EndpointConnectionError(endpoint_url="https://s3.test"),
                      ConnectTimeoutError(endpoint_url="https://s3.test")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(photos.boto3, "client", side_effect=error), \
                    self.assertLogs("photos", "ERROR"):
                self.assert_problem(await self.upload(), 503, "UNAVAILABLE")
                status, headers, body = await self.call("GET", self.path)
                self.assert_problem((status, headers, json.loads(body)), 503, "UNAVAILABLE")

    async def test_client_errors_from_a_missing_bucket_or_object_are_503(self):
        await self.upload()
        self.s3.delete_object(Bucket=BUCKET, Key=self.key)  # row says photo, S3 lost it
        with self.assertLogs("photos", "ERROR"):
            status, headers, body = await self.call("GET", self.path)
        self.assert_problem((status, headers, json.loads(body)), 503, "UNAVAILABLE")
        with patch.object(settings, "aws_s3_bucket", "bucket-that-does-not-exist"), \
                self.assertLogs("photos", "ERROR"):
            self.assert_problem(await self.upload(), 503, "UNAVAILABLE")

    async def test_unconfigured_bucket_is_503(self):
        with patch.object(settings, "aws_s3_bucket", ""):
            self.assert_problem(await self.upload(), 503, "UNAVAILABLE")

    async def test_deleting_the_plot_removes_its_photo_row(self):
        await self.upload()
        status, _, _ = await self.call("DELETE", f"/v1/plots/{self.plot['id']}")
        self.assertEqual(status, 204)
        with connect_database(self.database) as connection:
            count = connection.execute("SELECT COUNT(*) FROM plot_photos").fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
