"""Database tests: the data access layer against a real database, with no HTTP.

They run on SQLite always, and on PostgreSQL when TEST_POSTGRES_URL points at a
throwaway database (CI does). The two engines differ in strictness, and these tests
are where that shows.
"""
import pytest
from sqlalchemy.exc import DataError, IntegrityError

import repository

FARM = "11111111-1111-1111-1111-111111111111"
OTHER_FARM = "22222222-2222-2222-2222-222222222222"
PLOT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def dialect(db):
    return db.connection.dialect.name


def plot_row(**overrides):
    row = {
        "id": PLOT, "farm_id": FARM, "name": "North block", "area_m2": 1000.0,
        "crop_id": "tomato", "planting_date": "2026-03-01", "soil_id": "loam",
        "row_spacing_m": 1.5, "emitter_spacing_m": 0.4, "emitter_id": "drip-1",
        "lat": 31.25, "lon": 34.79, "initial_soil_pct": 100.0,
    }
    row.update(overrides)
    return row


@pytest.fixture
def seeded(db):
    """Two farms and one row in each catalog."""
    repository.insert_farm(db, FARM, "Negev farm")
    repository.insert_farm(db, OTHER_FARM, "Arava farm")
    db.execute("INSERT INTO crops (id, name) VALUES (?, ?)", ("tomato", "Tomato"))
    db.execute("INSERT INTO soils (id, name, available_water_mm_per_m) VALUES (?, ?, ?)",
               ("loam", "Loam", 150))
    db.execute("INSERT INTO emitters (id, name, flow_lph) VALUES (?, ?, ?)",
               ("drip-1", "Drip 1", 1.0))
    return db


def rejected(db, error, statement_callable):
    """Run something that must fail without poisoning PostgreSQL's transaction."""
    savepoint = db.connection.begin_nested()
    with pytest.raises(error):
        statement_callable()
    savepoint.rollback()


# --- round trips ------------------------------------------------------------

def test_farm_round_trip_and_ordering(db):
    repository.insert_farm(db, OTHER_FARM, "Arava farm")
    repository.insert_farm(db, FARM, "Negev farm")
    assert repository.get_farm(db, FARM) == {"id": FARM, "name": "Negev farm"}
    assert [farm["id"] for farm in repository.list_farms(db)] == [FARM, OTHER_FARM]
    assert repository.get_farm(db, "missing") is None


def test_rename_and_delete_farm(db):
    repository.insert_farm(db, FARM, "Negev farm")
    repository.rename_farm(db, FARM, "Renamed")
    assert repository.get_farm(db, FARM)["name"] == "Renamed"
    repository.delete_farm(db, FARM)
    assert repository.get_farm(db, FARM) is None


def test_plot_round_trip_keeps_every_value(seeded):
    repository.insert_plot(seeded, plot_row())
    assert repository.get_plot(seeded, PLOT) == plot_row()
    assert repository.get_plot(seeded, "missing") is None


def test_initial_soil_pct_defaults_to_full(seeded):
    row = plot_row()
    del row["initial_soil_pct"]
    repository.insert_plot(seeded, row)
    assert repository.get_plot(seeded, PLOT)["initial_soil_pct"] == 100


def test_list_and_filter_plots(seeded):
    second = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    third = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    repository.insert_plot(seeded, plot_row(id=third, farm_id=OTHER_FARM, name="East"))
    repository.insert_plot(seeded, plot_row())
    repository.insert_plot(seeded, plot_row(id=second, name="South"))
    assert [p["id"] for p in repository.list_plots(seeded)] == [PLOT, second, third]
    assert [p["id"] for p in repository.list_plots(seeded, FARM)] == [PLOT, second]
    assert repository.list_plots(seeded, "no-such-farm") == []


def test_update_plot_changes_only_the_given_fields(seeded):
    repository.insert_plot(seeded, plot_row())
    repository.update_plot(seeded, PLOT, {"name": "Renamed", "area_m2": 1200.0})
    assert repository.get_plot(seeded, PLOT) == plot_row(name="Renamed", area_m2=1200.0)
    repository.update_plot(seeded, PLOT, {})  # no changes is a no-op, not a syntax error
    assert repository.get_plot(seeded, PLOT) == plot_row(name="Renamed", area_m2=1200.0)


def test_delete_plot(seeded):
    repository.insert_plot(seeded, plot_row())
    repository.delete_plot(seeded, PLOT)
    assert repository.get_plot(seeded, PLOT) is None


def test_catalogs(seeded):
    assert repository.list_catalog(seeded, "crops") == [{"id": "tomato", "name": "Tomato"}]
    assert repository.get_catalog_item(seeded, "soils", "loam")["available_water_mm_per_m"] == 150
    assert repository.get_catalog_item(seeded, "emitters", "nope") is None
    with pytest.raises(ValueError):
        repository.list_catalog(seeded, "plots; DROP TABLE plots")
    with pytest.raises(ValueError):
        repository.get_catalog_item(seeded, "farms", "x")


def test_farm_summary_sums_area_and_is_zero_for_an_empty_farm(seeded):
    assert repository.farm_summary(seeded, FARM) == {"plot_count": 0, "total_area_m2": 0}
    repository.insert_plot(seeded, plot_row())
    repository.insert_plot(seeded, plot_row(id="b" * 8 + "-bbbb-bbbb-bbbb-" + "b" * 12,
                                            name="South", area_m2=500.5))
    assert repository.farm_summary(seeded, FARM) == {"plot_count": 2, "total_area_m2": 1500.5}
    assert repository.farm_has_plots(seeded, FARM) is True
    assert repository.farm_has_plots(seeded, OTHER_FARM) is False


def test_reference_and_name_checks(seeded):
    repository.insert_plot(seeded, plot_row())
    for field, value in (("farm_id", FARM), ("crop_id", "tomato"), ("soil_id", "loam"),
                         ("emitter_id", "drip-1")):
        assert repository.reference_exists(seeded, field, value) is True
        assert repository.reference_exists(seeded, field, "missing") is False
    assert repository.plot_name_taken(seeded, FARM, "North block", "another-plot") is True
    assert repository.plot_name_taken(seeded, FARM, "North block", PLOT) is False  # itself
    assert repository.plot_name_taken(seeded, OTHER_FARM, "North block", "x") is False


# --- constraints ------------------------------------------------------------

def test_unknown_foreign_key_is_rejected(seeded):
    rejected(seeded, IntegrityError,
             lambda: repository.insert_plot(seeded, plot_row(farm_id="no-such-farm")))
    rejected(seeded, IntegrityError,
             lambda: repository.insert_plot(seeded, plot_row(crop_id="no-such-crop")))


def test_duplicate_name_in_one_farm_is_rejected_but_allowed_in_another(seeded):
    repository.insert_plot(seeded, plot_row())
    other_id = "dddddddd-dddd-dddd-dddd-dddddddddddd"
    rejected(seeded, IntegrityError,
             lambda: repository.insert_plot(seeded, plot_row(id=other_id)))
    repository.insert_plot(seeded, plot_row(id=other_id, farm_id=OTHER_FARM))


def test_duplicate_id_and_missing_required_fields_are_rejected(seeded):
    repository.insert_plot(seeded, plot_row())
    rejected(seeded, IntegrityError,
             lambda: repository.insert_plot(seeded, plot_row(name="Other name")))
    rejected(seeded, IntegrityError,
             lambda: repository.insert_plot(seeded, plot_row(id="e" * 36, name=None)))
    rejected(seeded, IntegrityError, lambda: repository.insert_farm(seeded, "f" * 36, None))


def test_names_that_differ_only_in_case_are_different_names(seeded):
    # UNIQUE is case-sensitive on both engines, so "north" and "North" may coexist.
    repository.insert_plot(seeded, plot_row(name="North"))
    repository.insert_plot(seeded, plot_row(id="c" * 36, name="north"))
    assert {p["name"] for p in repository.list_plots(seeded, FARM)} == {"North", "north"}


def test_text_in_a_numeric_column_differs_between_engines(seeded):
    """SQLite stores the string; PostgreSQL refuses it. Only the API layer's validation
    keeps this out of production on either engine."""
    attempt = lambda: repository.insert_plot(seeded, plot_row(area_m2="not a number"))
    if dialect(seeded) == "postgresql":
        rejected(seeded, DataError, attempt)
    else:
        attempt()
        assert repository.get_plot(seeded, PLOT)["area_m2"] == "not a number"


# --- photos -----------------------------------------------------------------

def test_photo_row_is_replaced_not_duplicated(seeded):
    repository.insert_plot(seeded, plot_row())
    repository.ensure_photo_table(seeded)
    repository.ensure_photo_table(seeded)  # idempotent
    assert repository.get_photo(seeded, PLOT) is None
    repository.replace_photo(seeded, PLOT, "k1", "image/jpeg")
    repository.replace_photo(seeded, PLOT, "k2", "image/png")
    assert repository.get_photo(seeded, PLOT) == {"s3_key": "k2", "content_type": "image/png"}
    assert seeded.execute("SELECT COUNT(*) FROM plot_photos").fetchone()[0] == 1


def test_photo_requires_an_existing_plot_and_follows_plot_deletion(seeded):
    repository.ensure_photo_table(seeded)
    rejected(seeded, IntegrityError,
             lambda: repository.replace_photo(seeded, "no-such-plot", "k", "image/png"))
    repository.insert_plot(seeded, plot_row())
    repository.replace_photo(seeded, PLOT, "k", "image/png")
    repository.delete_plot(seeded, PLOT)
    assert repository.get_photo(seeded, PLOT) is None
