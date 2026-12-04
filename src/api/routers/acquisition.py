"""Capture preflight and data asset HTTP adapters; original I/O ownership is preserved."""

from typing import Literal

import cv2
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.api.commands import DatasetImportCommand
from src.api.deps import path_access, station
from src.datasets import Label, Text


class CaptureBatchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    description: str = Field(default="", max_length=2000)


class CaptureAnnotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split: Literal["baseline", "evaluation"]
    conditions: dict[Text, Text] = Field(default_factory=dict, max_length=27)
    label: Label = Field(default_factory=Label)

    @model_validator(mode="after")
    def reserved_conditions(self):
        if {"capture_source", "capture_batch_id", "capture_session"}.intersection(self.conditions):
            raise ValueError("采集条件不能使用 capture_source、capture_batch_id 或 capture_session 系统字段")
        return self


class SavePreviewCommand(CaptureAnnotation):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    origin: Literal["real", "synthetic"]


router = APIRouter()


@router.post("/api/acquisition/preview")
def acquisition_preview(request: Request):
    s = station(request)
    with s.lock:
        return s.preview_capture()


@router.get("/api/acquisition/preview/image")
def preview_image(request: Request, token: str = Query(pattern=r"^[a-f0-9]{32}$")):
    s = station(request)
    with s.lock:
        if s.preview is None or s.preview["token"] != token or s.preview_content is None:
            raise HTTPException(404, "预览已失效")
        return Response(s.preview_content, media_type="image/png")


@router.get("/api/acquisition/batches")
def capture_batches(request: Request):
    s = station(request)
    with s.shared_assets.read_scope(map_os_error=True):
        return s.acquisition.catalog()


@router.post("/api/acquisition/batches")
def create_capture_batch(command: CaptureBatchCommand, request: Request):
    s = station(request)
    with s.shared_assets.write_scope(bump_revision=True, map_os_error=True):
        return s.acquisition.create(command.name, command.description)


@router.get("/api/acquisition/batches/{batch_id}")
def capture_batch(batch_id: str, request: Request):
    s = station(request)
    with s.shared_assets.read_scope():
        return s.acquisition.load(batch_id)


@router.post("/api/acquisition/batches/{batch_id}/samples")
def save_capture(batch_id: str, command: SavePreviewCommand, request: Request):
    return station(request).save_preview(batch_id, **command.model_dump())


@router.patch("/api/acquisition/batches/{batch_id}/samples/{sample_id}")
def annotate_capture(batch_id: str, sample_id: str, command: CaptureAnnotation, request: Request):
    s = station(request)
    with s.shared_assets.write_scope(bump_revision=True, map_os_error=True):
        return s.acquisition.annotate(batch_id, sample_id, **command.model_dump())


@router.get("/api/acquisition/batches/{batch_id}/samples/{sample_id}/image")
def capture_image(batch_id: str, sample_id: str, request: Request):
    s = station(request)
    with s.shared_assets.read_scope():
        return Response(s.acquisition.image_bytes(batch_id, sample_id), media_type="image/png")


@router.post("/api/acquisition/batches/{batch_id}/publish")
def publish_capture(batch_id: str, request: Request):
    s = station(request)
    with s.shared_assets.write_scope(bump_revision=True, map_os_error=True):
        return s.acquisition.publish(batch_id)


@router.get("/api/datasets")
def datasets(request: Request):
    return station(request).datasets.catalog()


@router.post("/api/datasets/import")
def import_dataset(command: DatasetImportCommand, request: Request):
    # Import is isolated from capture; it never changes the active session.
    s = station(request)
    checked = path_access(request).dataset(command.path)
    with s.shared_assets.write_scope():
        return s.datasets.import_manifest(checked)


@router.get("/api/datasets/{dataset_id}")
def dataset(dataset_id: str, request: Request):
    return station(request).datasets.load(dataset_id)


@router.get("/api/datasets/{dataset_id}/images/{index}")
def dataset_image(dataset_id: str, index: int, request: Request):
    store = station(request).datasets
    manifest = store.load(dataset_id)
    if not 0 <= index < len(manifest["samples"]):
        raise HTTPException(404, "样本不存在")
    frame = store.image(dataset_id, manifest["samples"][index])
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError("样本图像无法编码")
    return Response(encoded.tobytes(), media_type="image/png")


@router.post("/api/inspection-results/import")
def import_results(command: DatasetImportCommand, request: Request):
    s = station(request)
    checked = path_access(request).checked(command.path)
    with s.shared_assets.write_scope():
        return s.results.import_file(checked)


@router.get("/api/datasets/{dataset_id}/inspection-results")
def result_catalog(dataset_id: str, request: Request):
    return station(request).results.catalog(dataset_id)


@router.get("/api/inspection-results/{result_id}")
def result_package(result_id: str, request: Request):
    return station(request).results.load(result_id)
