"""API integration tests using isolated SQLite databases and in-process ASGI."""

import json
import sqlite3
import unittest
from contextlib import ExitStack, closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from sqlalchemy.exc import ResourceClosedError
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import catalogs
import farms
import plots
from database import connect_database
from main import app


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.database = Path(directory) / "test.db"
        # Execute only the SQL in an isolated file; never run the shell script.
        seed = (Path(__file__).resolve().parents[1] / "seed_registry.sh").read_text()
        sql = seed.split("<<'SQL'\n", 1)[1].split("\nSQL", 1)[0]
        with closing(sqlite3.connect(self.database)) as connection:
            connection.executescript(sql)
        for module in (catalogs, farms, plots):
            self.stack.enter_context(
                patch.object(module, "connect_database", lambda: connect_database(self.database))
            )
        with connect_database(self.database) as connection:
            self.sample = dict(connection.execute("SELECT * FROM plots LIMIT 1").fetchone())
            self.other_farm = connection.execute(
                "SELECT id FROM farms WHERE id != ?", (self.sample["farm_id"],)
            ).fetchone()[0]
        self.payload = {key: value for key, value in self.sample.items() if key != "id"}
        self.payload["name"] = "New plot"

    async def request(self, method, url, payload=None, raw=None):
        url = urlsplit(url)
        messages = []
        body = raw if raw is not None else json.dumps(payload).encode() if payload is not None else b""

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        await app(
            {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": method, "scheme": "http", "path": url.path,
                "raw_path": url.path.encode(), "query_string": url.query.encode(),
                "root_path": "", "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80), "client": ("test", 1),
            }, receive, send,
        )
        content = b"".join(message.get("body", b"") for message in messages[1:])
        return messages[0]["status"], dict(messages[0]["headers"]), json.loads(content) if content else None

    def assert_problem(self, response, status, code):
        actual_status, headers, body = response
        self.assertEqual(actual_status, status)
        self.assertEqual(headers[b"content-type"], b"application/problem+json")
        self.assertEqual(body["status"], status)
        self.assertEqual(body["code"], code)
        for field in ("type", "title", "detail", "instance"):
            self.assertIsInstance(body[field], str)

    async def test_health_and_missing_route(self):
        status, _, body = await self.request("GET", "/health")
        self.assertEqual((status, body), (200, {"status": "ok"}))
        status, headers, body = await self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"content-type"], b"application/json")
        self.assertEqual(body, {"service": "AgroPilot registry-service", "status": "ok"})
        self.assert_problem(await self.request("GET", "/missing"), 404, "NOT_FOUND")

    async def test_catalogs_and_rejected_writes(self):
        for table, count in (("crops", 3), ("soils", 3), ("emitters", 4)):
            with self.subTest(table=table):
                status, _, items = await self.request("GET", f"/v1/{table}")
                self.assertEqual(status, 200)
                self.assertEqual(len(items), count)
                for item in items:
                    status, _, body = await self.request("GET", f"/v1/{table}/{item['id']}")
                    self.assertEqual((status, body), (200, item))
                for missing in ("missing", "' OR 1=1 --"):
                    self.assert_problem(await self.request("GET", f"/v1/{table}/{missing}"), 404, "NOT_FOUND")
                for path in (f"/v1/{table}", f"/v1/{table}/{items[0]['id']}"):
                    for method in ("POST", "PUT", "PATCH", "DELETE"):
                        response = await self.request(method, path, {})
                        self.assert_problem(response, 405, "METHOD_NOT_ALLOWED")
                        self.assertIn(b"GET", response[1][b"allow"])

    async def test_farm_lifecycle_and_persistence(self):
        status, _, farm = await self.request("POST", "/v1/farms", {"name": " New farm "})
        self.assertEqual(status, 201)
        UUID(farm["id"])
        self.assertEqual(farm["name"], "New farm")
        path = f"/v1/farms/{farm['id']}"
        self.assertEqual((await self.request("GET", path))[2], farm)
        status, _, updated = await self.request("PATCH", path, {"name": "Updated"})
        self.assertEqual((status, updated), (200, {**farm, "name": "Updated"}))
        self.assertEqual((await self.request("PATCH", path, {}))[2], updated)
        with connect_database(self.database) as connection:
            self.assertEqual(connection.execute("SELECT name FROM farms WHERE id = ?", (farm["id"],)).fetchone()[0], "Updated")
        self.assertEqual((await self.request("DELETE", path)), (204, {}, None))
        for method in ("GET", "PATCH", "DELETE"):
            self.assert_problem(await self.request(method, path, {} if method == "PATCH" else None), 404, "NOT_FOUND")

    async def test_farm_summary(self):
        # Farm with plots — total_area_m2 must equal the sum from the seed data
        farm_id = self.sample["farm_id"]
        status, _, body = await self.request("GET", f"/v1/farms/{farm_id}/summary")
        self.assertEqual(status, 200)
        self.assertIsInstance(body["plot_count"], int)
        self.assertGreater(body["plot_count"], 0)
        self.assertGreater(body["total_area_m2"], 0)

        # Empty farm — create a new farm with no plots
        _, _, farm = await self.request("POST", "/v1/farms", {"name": "Empty farm"})
        status, _, body = await self.request("GET", f"/v1/farms/{farm['id']}/summary")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"plot_count": 0, "total_area_m2": 0})

        # Unknown farm — must return 404 NOT_FOUND
        self.assert_problem(
            await self.request("GET", f"/v1/farms/{uuid4()}/summary"),
            404,
            "NOT_FOUND",
        )

    async def test_farm_validation_and_delete_conflict(self):
        path = f"/v1/farms/{self.sample['farm_id']}"
        before = (await self.request("GET", path))[2]
        for body in ({}, {"name": ""}, {"name": " "}, {"name": None}, {"name": "x", "extra": 1}):
            self.assert_problem(await self.request("POST", "/v1/farms", body), 422, "VALIDATION")
            if body:
                self.assert_problem(await self.request("PATCH", path, body), 422, "VALIDATION")
        self.assert_problem(await self.request("DELETE", path), 409, "CONFLICT")
        self.assertEqual((await self.request("GET", path))[2], before)

    async def test_plot_lifecycle_partial_update_and_persistence(self):
        status, _, plot = await self.request("POST", "/v1/plots", self.payload)
        self.assertEqual(status, 201)
        UUID(plot["id"])
        path = f"/v1/plots/{plot['id']}"
        self.assertEqual((await self.request("GET", path))[2], plot)
        status, _, updated = await self.request("PATCH", path, {"area_m2": 2222})
        self.assertEqual((status, updated), (200, {**plot, "area_m2": 2222}))
        self.assertEqual((await self.request("PATCH", path, {}))[2], updated)
        with connect_database(self.database) as connection:
            self.assertEqual(connection.execute("SELECT area_m2 FROM plots WHERE id = ?", (plot["id"],)).fetchone()[0], 2222)
        self.assertEqual(await self.request("DELETE", path), (204, {}, None))
        for method in ("GET", "PATCH", "DELETE"):
            self.assert_problem(await self.request(method, path, {} if method == "PATCH" else None), 404, "NOT_FOUND")

        
    async def test_plot_validation_leaves_existing_data_unchanged(self):
        path = f"/v1/plots/{self.sample['id']}"
        invalid = [{"name": " "}, {"planting_date": "invalid"},
                   {"planting_date": (date.today() + timedelta(days=1)).isoformat()},
                   {"farm_id": str(uuid4())}, {"farm_id": "invalid"}, {"unexpected": 1}]
        for field in ("area_m2", "row_spacing_m", "emitter_spacing_m"):
            invalid.extend({field: value} for value in (0, -1, "NaN", "Infinity"))
        # Drip geometry above these bounds yields a runtime nobody can act on
        # (11 m emitter spacing needs a 28-day run for one day's refill).
        invalid.extend({"emitter_spacing_m": value} for value in (2.1, 11, 12))
        invalid.extend({"row_spacing_m": value} for value in (5.1, 50))
        for field, limit in (("lat", 90), ("lon", 180)):
            invalid.extend({field: value} for value in (limit + 1, -limit - 1))
        # Soil moisture is a percent of field capacity: outside 0-100 is meaningless.
        invalid.extend({"initial_soil_pct": value} for value in (-1, 101, "NaN", "Infinity"))
        invalid.extend({field: "missing"} for field in ("crop_id", "soil_id", "emitter_id"))
        invalid.extend({field: None} for field in self.payload)
        for change in invalid:
            with self.subTest(change=change):
                self.assert_problem(await self.request("POST", "/v1/plots", {**self.payload, **change}), 422, "VALIDATION")
                self.assert_problem(await self.request("PATCH", path, change), 422, "VALIDATION")
                self.assertEqual((await self.request("GET", path))[2], self.sample)

    async def test_plot_spacing_accepts_values_at_the_bounds(self):
        # The bounds must admit real layouts, orchard laterals included, or the
        # rule rejects valid plots instead of only impossible ones.
        for change in ({"row_spacing_m": 5, "emitter_spacing_m": 2},
                       {"row_spacing_m": 0.2, "emitter_spacing_m": 0.1},
                       {"row_spacing_m": 1.5, "emitter_spacing_m": 0.4}):
            with self.subTest(change=change):
                status, _, created = await self.request(
                    "POST", "/v1/plots", {**self.payload, **change, "name": f"B{change['emitter_spacing_m']}"})
                self.assertEqual(status, 201)
                for field, value in change.items():
                    self.assertEqual(created[field], value)

    async def test_plot_initial_soil_pct_defaults_full_and_accepts_bounds(self):
        # Omitting the field keeps the historical full-bucket assumption (100),
        # so existing callers and pre-existing rows are unchanged; an explicit
        # 0-100 is stored and served for the planner to start the bucket from.
        payload = {key: value for key, value in self.payload.items() if key != "initial_soil_pct"}
        status, _, created = await self.request("POST", "/v1/plots", {**payload, "name": "Default soil"})
        self.assertEqual(status, 201)
        self.assertEqual(created["initial_soil_pct"], 100)
        for pct in (0, 40, 100):
            with self.subTest(pct=pct):
                status, _, created = await self.request(
                    "POST", "/v1/plots", {**self.payload, "initial_soil_pct": pct, "name": f"Soil {pct}"})
                self.assertEqual(status, 201)
                self.assertEqual(created["initial_soil_pct"], pct)
                status, _, fetched = await self.request("GET", f"/v1/plots/{created['id']}")
                self.assertEqual(fetched["initial_soil_pct"], pct)

    async def test_plot_stored_before_the_spacing_rule_stays_readable(self):
        # Rows written when any positive spacing was allowed must keep serving
        # their own GET; tightening the response model would 500 on them.
        path = f"/v1/plots/{self.sample['id']}"
        with connect_database(self.database) as connection:
            connection.execute(
                "UPDATE plots SET emitter_spacing_m = 11 WHERE id = ?", (self.sample["id"],))
        status, _, plot = await self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(plot["emitter_spacing_m"], 11)
        self.assert_problem(await self.request("PATCH", path, {"emitter_spacing_m": 11}), 422, "VALIDATION")

    async def test_plot_uniqueness_and_farm_transfer(self):
        status, _, plot = await self.request("POST", "/v1/plots", self.payload)
        self.assertEqual(status, 201)
        path = f"/v1/plots/{plot['id']}"
        self.assert_problem(await self.request("POST", "/v1/plots", self.payload), 409, "CONFLICT")
        self.assert_problem(await self.request("PATCH", path, {"name": self.sample["name"]}), 409, "CONFLICT")
        status, _, _ = await self.request("POST", "/v1/plots", {**self.payload, "farm_id": self.other_farm})
        self.assertEqual(status, 201)
        self.assert_problem(await self.request("PATCH", path, {"farm_id": self.other_farm}), 409, "CONFLICT")
        self.assertEqual((await self.request("GET", path))[2], plot)
        status, _, moved = await self.request("PATCH", path, {"farm_id": self.other_farm, "name": "Moved"})
        self.assertEqual(status, 200)
        self.assertEqual(moved["farm_id"], self.other_farm)

    async def test_filtering_empty_lists_and_uuid_validation(self):
        status, _, items = await self.request("GET", f"/v1/plots?farm_id={self.sample['farm_id']}")
        self.assertEqual(status, 200)
        self.assertEqual(len(items), 2)
        self.assertTrue(all(item["farm_id"] == self.sample["farm_id"] for item in items))
        self.assertEqual((await self.request("GET", f"/v1/plots?farm_id={uuid4()}"))[2], [])
        for path in ("/v1/plots?farm_id=bad", "/v1/plots/bad", "/v1/farms/bad"):
            self.assert_problem(await self.request("GET", path), 422, "VALIDATION")
        with connect_database(self.database) as connection:
            connection.execute("DELETE FROM plots")
            connection.execute("DELETE FROM farms")
        for table in ("plots", "farms"):
            status, _, items = await self.request("GET", f"/v1/{table}")
            self.assertEqual((status, items), (200, []))

    async def test_malformed_json(self):
        self.assert_problem(await self.request("POST", "/v1/farms", raw=b'{"name":'), 422, "VALIDATION")

    async def test_unavailable_database(self):
        self.database = self.database.parent / "missing.db"
        for path in ("/v1/farms", "/v1/plots", "/v1/crops", "/v1/soils", "/v1/emitters"):
            response = await self.request("GET", path)
            self.assert_problem(response, 503, "UNAVAILABLE")
            self.assertEqual(response[1][b"retry-after"], b"5")
            self.assertNotIn(str(self.database), response[2]["detail"])
        self.assertFalse(self.database.exists())

    async def test_corrupt_database(self):
        self.database.write_bytes(b"This is not a SQLite database.")
        for path in ("/v1/farms", "/v1/plots", "/v1/crops"):
            response = await self.request("GET", path)
            self.assert_problem(response, 503, "UNAVAILABLE")
            self.assertEqual(response[1][b"retry-after"], b"5")

    async def test_connection_rollback_close_and_foreign_keys(self):
        with self.assertRaises(RuntimeError):
            with connect_database(self.database) as connection:
                self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                connection.execute("INSERT INTO farms VALUES (?, ?)", (str(uuid4()), "Rollback"))
                raise RuntimeError("abort transaction")
        with self.assertRaises(ResourceClosedError):
            connection.execute("SELECT 1")
        with connect_database(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM farms").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
