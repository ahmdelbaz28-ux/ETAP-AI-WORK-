"""cad_bim/revit/sync_service.py — Revit <-> ETAP Synchronization Service with Fidelity Tracking.

Integrates ``CategoryMapper``, ``RevitElectricalExtractor``, ``element_registry`` (M-1
idempotency), ``ExportFidelity``, and ``TruthMaintenanceTracker`` for full and
incremental Revit sync without fabricating missing elements.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Callable, Coroutine, Optional

import structlog

from cad_bim.cad_models import BimElementItem, BimSyncPayload
from cad_bim.revit.category_mapper import CategoryMapper
from cad_bim.revit.dto import (
    ElectricalAssetDTO,
    RevitElementDTO,
    RevitProjectDTO,
    SyncStatusDTO,
)
from cad_bim.revit.electrical_extractor import RevitElectricalExtractor
from cad_bim.revit.element_registry import element_registry
from cad_bim.truth import ExportFidelity, classify_export_fidelity

logger = structlog.get_logger("cad_bim.revit.sync_service")

EventCallback = Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]]


class RevitSyncService:
    """Orchestrates full and incremental Revit-to-ETAP model synchronization."""

    def __init__(
        self,
        *,
        category_mapper: Optional[CategoryMapper] = None,
        electrical_extractor: Optional[RevitElectricalExtractor] = None,
        event_callback: Optional[EventCallback] = None,
        storage_service: Optional[Any] = None,
    ) -> None:
        self.category_mapper = category_mapper or CategoryMapper()
        self.electrical_extractor = electrical_extractor or RevitElectricalExtractor(self.category_mapper)
        self._event_callback = event_callback
        self._storage_service = storage_service
        self.active_syncs: dict[str, SyncStatusDTO] = {}
        self.synced_elements: dict[str, dict[str, Any]] = {}
        self.synced_assets: dict[str, ElectricalAssetDTO] = {}
        self.sync_records: list[BimSyncPayload] = []

    async def _publish_event(self, event_name: str, payload: dict[str, Any]) -> None:
        if self._event_callback is not None:
            await self._event_callback(event_name, payload)

    async def sync_project(
        self,
        project_dto: RevitProjectDTO,
        *,
        elements: Optional[list[RevitElementDTO]] = None,
    ) -> SyncStatusDTO:
        """Execute full Revit project synchronization over provided elements."""
        sync_id = f"sync_{project_dto.project_id}_{uuid.uuid4().hex[:8]}"
        source_elements = list(elements or [])

        status = SyncStatusDTO(
            sync_id=sync_id,
            project_id=project_dto.project_id,
            status="in_progress",
            total_elements=len(source_elements),
            start_time=datetime.now(UTC),
        )
        self.active_syncs[sync_id] = status
        await self._publish_event("RevitSyncStarted", {"sync_id": sync_id, "project_id": project_dto.project_id})

        try:
            mapped_count, unsupported_count, dropped_props, failed_count = await self._process_batch(
                sync_id=sync_id,
                project_id=project_dto.project_id,
                elements=source_elements,
                status=status,
            )

            fidelity = classify_export_fidelity(
                total_elements=len(source_elements),
                mapped_elements=mapped_count,
                unsupported_elements=unsupported_count,
                dropped_properties=dropped_props,
            )
            status.fidelity = fidelity.value
            status.progress = 100.0
            status.end_time = datetime.now(UTC)
            status.status = (
                "no_elements"
                if not source_elements
                else "completed"
                if failed_count == 0 and unsupported_count == 0
                else "completed_with_warnings"
            )
            project_dto.last_sync = status.end_time

            bim_items = [
                BimElementItem(
                    element_id=el.id,
                    ahmedetap_element_id=element_registry.make_element_id(el.category, el.id),
                    category=el.category,
                    name=el.name,
                    parameters=self.synced_elements[el.id]["parameters"],
                    coordinates_start=[
                        float(el.location.get("x", 0.0)),
                        float(el.location.get("y", 0.0)),
                        float(el.location.get("z", 0.0)),
                    ]
                    if el.location
                    else [0.0, 0.0, 0.0],
                )
                for el in source_elements
                if el.id in self.synced_elements
            ]
            self.sync_records.append(
                BimSyncPayload(
                    study_run_id=sync_id,
                    project_name=project_dto.project_name,
                    elements=bim_items,
                    metadata={"project_id": project_dto.project_id, "fidelity": fidelity.value},
                )
            )
            await self._publish_event(
                "RevitSyncCompleted",
                {
                    "sync_id": sync_id,
                    "project_id": project_dto.project_id,
                    "fidelity": fidelity.value,
                    "successful_elements": mapped_count,
                    "unsupported_elements": unsupported_count,
                },
            )
            logger.info(
                "revit_full_sync_completed",
                sync_id=sync_id,
                total=len(source_elements),
                mapped=mapped_count,
                unsupported=unsupported_count,
                fidelity=fidelity.value,
            )
            return status
        finally:
            self.active_syncs.pop(sync_id, None)

    async def incremental_sync(
        self,
        project_id: str,
        changed_elements: list[RevitElementDTO],
    ) -> SyncStatusDTO:
        """Process only delta/changed elements, preserving prior synced state and idempotency."""
        sync_id = f"inc_{project_id}_{uuid.uuid4().hex[:8]}"
        status = SyncStatusDTO(
            sync_id=sync_id,
            project_id=project_id,
            status="in_progress",
            total_elements=len(changed_elements),
            start_time=datetime.now(UTC),
        )
        self.active_syncs[sync_id] = status
        try:
            mapped_count, unsupported_count, dropped_props, failed_count = await self._process_batch(
                sync_id=sync_id,
                project_id=project_id,
                elements=changed_elements,
                status=status,
            )
            fidelity = (
                classify_export_fidelity(
                    total_elements=len(changed_elements),
                    mapped_elements=mapped_count,
                    unsupported_elements=unsupported_count,
                    dropped_properties=dropped_props,
                )
                if changed_elements
                else ExportFidelity.LOSSLESS
            )
            status.fidelity = fidelity.value
            status.progress = 100.0
            status.end_time = datetime.now(UTC)
            status.status = "completed" if failed_count == 0 and unsupported_count == 0 else "completed_with_warnings"
            await self._publish_event(
                "RevitIncrementalSyncCompleted",
                {"sync_id": sync_id, "project_id": project_id, "changed_count": len(changed_elements)},
            )
            return status
        finally:
            self.active_syncs.pop(sync_id, None)

    async def _process_batch(
        self,
        *,
        sync_id: str,
        project_id: str,
        elements: list[RevitElementDTO],
        status: SyncStatusDTO,
    ) -> tuple[int, int, int, int]:
        mapped_count = 0
        unsupported_count = 0
        dropped_props = 0
        failed_count = 0

        for idx, element in enumerate(elements, start=1):
            validation = self.category_mapper.validate_mapping(element.model_dump())
            missing_params = validation.get("missing_parameters") or []
            if missing_params:
                dropped_props += len(missing_params)

            if not validation["valid"]:
                unsupported_count += 1
                failed_count += 1
                await self._publish_event(
                    "RevitElementSkipped",
                    {"sync_id": sync_id, "element_id": element.id, "issues": validation["issues"]},
                )
            else:
                etap_data = self.category_mapper.transform_for_etap(element.model_dump())
                etap_key = element_registry.make_element_id(element.category, element.id)
                element_registry.register_or_update(
                    etap_key,
                    revit_unique_id=element.id,
                    category=element.category,
                    metadata={"project_id": project_id, "etap_model_type": etap_data["etap_model_type"]},
                )
                self.synced_elements[element.id] = etap_data

                asset = self.electrical_extractor.extract_asset(element)
                if asset is not None:
                    self.synced_assets[element.id] = asset
                    await self._publish_event(
                        "ElectricalAssetSynced",
                        {"sync_id": sync_id, "element_id": element.id, "asset_type": asset.asset_type},
                    )

                mapped_count += 1
                await self._publish_event(
                    "RevitElementImported",
                    {"sync_id": sync_id, "element_id": element.id, "target_model": etap_data["etap_model_type"]},
                )

            status.processed_elements = idx
            status.successful_elements = mapped_count
            status.failed_elements = failed_count
            status.unsupported_elements = unsupported_count
            status.progress = round((idx / len(elements)) * 100.0, 2) if elements else 100.0

        return mapped_count, unsupported_count, dropped_props, failed_count
