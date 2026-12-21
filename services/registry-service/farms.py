"""Farm lifecycle endpoints."""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response

import repository
from database import connect_database
from schemas import Farm, FarmCreate, FarmPatch


router = APIRouter(prefix="/v1/farms", tags=["farms"])


def find_farm(connection, farm_id: str) -> dict:
    farm = repository.get_farm(connection, farm_id)
    if farm is None:
        raise HTTPException(status_code=404, detail="Farm not found.")
    return farm


@router.post("", response_model=Farm, status_code=201)
def create_farm(body: FarmCreate):
    with connect_database() as connection:
        return repository.insert_farm(connection, str(uuid4()), body.name)


@router.get("", response_model=list[Farm])
def list_farms():
    with connect_database() as connection:
        return repository.list_farms(connection)


@router.get("/{farm_id}", response_model=Farm)
def get_farm(farm_id: UUID):
    with connect_database() as connection:
        return find_farm(connection, str(farm_id))


@router.get("/{farm_id}/summary")
def get_farm_summary(farm_id: UUID):
    with connect_database() as connection:
        find_farm(connection, str(farm_id))
        return repository.farm_summary(connection, str(farm_id))


@router.patch("/{farm_id}", response_model=Farm)
def update_farm(farm_id: UUID, body: FarmPatch):
    with connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        farm = find_farm(connection, str(farm_id))
        if "name" in body.model_fields_set:
            repository.rename_farm(connection, str(farm_id), body.name)
            farm["name"] = body.name
    return farm


@router.delete("/{farm_id}", status_code=204)
def delete_farm(farm_id: UUID) -> Response:
    with connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        find_farm(connection, str(farm_id))
        if repository.farm_has_plots(connection, str(farm_id)):
            raise HTTPException(status_code=409, detail="Cannot delete a farm with plots.")
        repository.delete_farm(connection, str(farm_id))
    return Response(status_code=204)
