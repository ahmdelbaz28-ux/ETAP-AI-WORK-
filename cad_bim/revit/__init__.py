"""cad_bim/revit package — Revit spatial routing, ExternalEventHandler, 69-Category Mapper & BIM Sync."""

from cad_bim.revit.bim_sync_service import bim_sync_service
from cad_bim.revit.category_mapper import (
    CATEGORY_TO_MODEL_MAP,
    EQUIPMENT_TYPE_MAP,
    PARAMETER_TRANSFORMATIONS,
    CategoryMapper,
    ETAPModelType,
)
from cad_bim.revit.command_executor import RevitCommandExecutor
from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC
from cad_bim.revit.dto import (
    ElectricalAssetDTO,
    ModelMetadataDTO,
    RevitElementDTO,
    RevitProjectDTO,
    RevitSyncLogDTO,
    SyncStatusDTO,
)
from cad_bim.revit.electrical_extractor import RevitElectricalExtractor
from cad_bim.revit.element_registry import element_registry
from cad_bim.revit.external_event_handler import (
    RevitCommandQueueItem,
    RevitExternalEventHandler,
)
from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.sync_service import RevitSyncService

__all__ = [
    "CATEGORY_TO_MODEL_MAP",
    "CategoryMapper",
    "ConduitSizerIEC",
    "EQUIPMENT_TYPE_MAP",
    "ETAPModelType",
    "ElectricalAssetDTO",
    "ModelMetadataDTO",
    "PARAMETER_TRANSFORMATIONS",
    "RevitApi",
    "RevitApiError",
    "RevitCommandExecutor",
    "RevitCommandQueueItem",
    "RevitElectricalExtractor",
    "RevitElementDTO",
    "RevitExternalEventHandler",
    "RevitProjectDTO",
    "RevitSyncLogDTO",
    "RevitSyncService",
    "SyncStatusDTO",
    "bim_sync_service",
    "element_registry",
]
