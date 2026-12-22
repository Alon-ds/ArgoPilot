"""Plot lifecycle endpoints and farm filtering."""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response

import repository
from database import connect_database
from schemas import Plot, PlotCreate, PlotPatch


router = APIRouter(prefix="/v1/plots", tags=["plots"])


def find_plot(connection, plot_id: str) -> dict:
    plot = repository.get_plot(connection, plot_id)
    if plot is None:
        raise HTTPException(status_code=404, detail="Plot not found.")
    return plot


def validate_references(connection, plot: dict) -> None:
    for field in ("farm_id", "crop_id", "soil_id", "emitter_id"):
        if not repository.reference_exists(connection, field, plot[field]):
            raise HTTPException(status_code=422, detail=f"{field} does not exist.")


def validate_unique_name(connection, plot: dict) -> None:
    if repository.plot_name_taken(connection, plot["farm_id"], plot["name"], plot["id"]):
        raise HTTPException(status_code=409, detail="A plot with this name already exists in the farm.")


@router.post("", response_model=Plot, status_code=201)
def create_plot(body: PlotCreate):
    plot = {"id": str(uuid4()), **body.model_dump(mode="json")}
    with connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        validate_references(connection, plot)
        validate_unique_name(connection, plot)
        repository.insert_plot(connection, plot)
    return plot


@router.get("", response_model=list[Plot])
def list_plots(farm_id: UUID | None = None):
    with connect_database() as connection:
        return repository.list_plots(connection, None if farm_id is None else str(farm_id))


@router.get("/{plot_id}", response_model=Plot)
def get_plot(plot_id: UUID):
    with connect_database() as connection:
        return find_plot(connection, str(plot_id))


@router.patch("/{plot_id}", response_model=Plot)
def update_plot(plot_id: UUID, body: PlotPatch):
    changes = body.model_dump(mode="json", exclude_unset=True)
    with connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        plot = find_plot(connection, str(plot_id))
        plot.update(changes)
        validate_references(connection, plot)
        validate_unique_name(connection, plot)
        repository.update_plot(connection, str(plot_id), changes)
    return plot


@router.delete("/{plot_id}", status_code=204)
def delete_plot(plot_id: UUID) -> Response:
    with connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        find_plot(connection, str(plot_id))
        repository.delete_plot(connection, str(plot_id))
    return Response(status_code=204)
