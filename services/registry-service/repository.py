"""Data access layer: every SQL statement of the registry lives here.

Functions take the connection from `database.connect_database()` and return plain
dicts or None. They never raise HTTP errors; the route handlers decide what a
missing row or a conflict means for the client.
"""

CATALOGS = ("crops", "soils", "emitters")
REFERENCE_TABLES = {
    "farm_id": "farms",
    "crop_id": "crops",
    "soil_id": "soils",
    "emitter_id": "emitters",
}

PHOTO_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS plot_photos (
  plot_id      TEXT PRIMARY KEY REFERENCES plots(id) ON DELETE CASCADE,
  s3_key       TEXT NOT NULL,
  content_type TEXT NOT NULL
)
"""


def _one(row) -> dict | None:
    return None if row is None else dict(row)


# --- catalogs ---------------------------------------------------------------

def list_catalog(connection, table: str) -> list[dict]:
    if table not in CATALOGS:
        raise ValueError(f"Unknown catalog: {table}")
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]


def get_catalog_item(connection, table: str, item_id: str) -> dict | None:
    if table not in CATALOGS:
        raise ValueError(f"Unknown catalog: {table}")
    return _one(connection.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone())


# --- farms ------------------------------------------------------------------

def insert_farm(connection, farm_id: str, name: str) -> dict:
    connection.execute("INSERT INTO farms (id, name) VALUES (?, ?)", (farm_id, name))
    return {"id": farm_id, "name": name}


def get_farm(connection, farm_id: str) -> dict | None:
    return _one(connection.execute("SELECT id, name FROM farms WHERE id = ?", (farm_id,)).fetchone())


def list_farms(connection) -> list[dict]:
    return [dict(row) for row in connection.execute("SELECT id, name FROM farms ORDER BY id")]


def rename_farm(connection, farm_id: str, name: str) -> None:
    connection.execute("UPDATE farms SET name = ? WHERE id = ?", (name, farm_id))


def farm_has_plots(connection, farm_id: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM plots WHERE farm_id = ? LIMIT 1", (farm_id,)
    ).fetchone() is not None


def delete_farm(connection, farm_id: str) -> None:
    connection.execute("DELETE FROM farms WHERE id = ?", (farm_id,))


def farm_summary(connection, farm_id: str) -> dict:
    row = connection.execute(
        "SELECT COUNT(*) AS plot_count, COALESCE(SUM(area_m2), 0) AS total_area_m2"
        " FROM plots WHERE farm_id = ?",
        (farm_id,),
    ).fetchone()
    return {"plot_count": row[0], "total_area_m2": row[1]}


# --- plots ------------------------------------------------------------------

def get_plot(connection, plot_id: str) -> dict | None:
    return _one(connection.execute("SELECT * FROM plots WHERE id = ?", (plot_id,)).fetchone())


def list_plots(connection, farm_id: str | None = None) -> list[dict]:
    if farm_id is None:
        rows = connection.execute("SELECT * FROM plots ORDER BY id")
    else:
        rows = connection.execute("SELECT * FROM plots WHERE farm_id = ? ORDER BY id", (farm_id,))
    return [dict(row) for row in rows]


def reference_exists(connection, field: str, value: str) -> bool:
    table = REFERENCE_TABLES[field]
    return connection.execute(f"SELECT 1 FROM {table} WHERE id = ?", (value,)).fetchone() is not None


def plot_name_taken(connection, farm_id: str, name: str, exclude_id: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM plots WHERE farm_id = ? AND name = ? AND id != ?",
        (farm_id, name, exclude_id),
    ).fetchone() is not None


def insert_plot(connection, plot: dict) -> None:
    columns = ", ".join(plot)
    placeholders = ", ".join("?" for _ in plot)
    connection.execute(
        f"INSERT INTO plots ({columns}) VALUES ({placeholders})", tuple(plot.values())
    )


def update_plot(connection, plot_id: str, changes: dict) -> None:
    if not changes:
        return
    assignments = ", ".join(f"{field} = ?" for field in changes)
    connection.execute(
        f"UPDATE plots SET {assignments} WHERE id = ?", (*changes.values(), plot_id)
    )


def delete_plot(connection, plot_id: str) -> None:
    connection.execute("DELETE FROM plots WHERE id = ?", (plot_id,))


# --- photos -----------------------------------------------------------------

def ensure_photo_table(connection) -> None:
    # The registry has no migration tool yet; creating the table on first use keeps
    # databases that were seeded before photos existed working.
    connection.execute(PHOTO_TABLE_SQL)


def get_photo(connection, plot_id: str) -> dict | None:
    return _one(connection.execute(
        "SELECT s3_key, content_type FROM plot_photos WHERE plot_id = ?", (plot_id,)
    ).fetchone())


def replace_photo(connection, plot_id: str, key: str, content_type: str) -> None:
    connection.execute("DELETE FROM plot_photos WHERE plot_id = ?", (plot_id,))
    connection.execute(
        "INSERT INTO plot_photos (plot_id, s3_key, content_type) VALUES (?, ?, ?)",
        (plot_id, key, content_type),
    )
