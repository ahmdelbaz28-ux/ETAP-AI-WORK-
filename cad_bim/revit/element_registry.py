"""cad_bim/revit/element_registry.py — Idempotency engine for BIM & Revit elements.

Ensures that repeated synchronizations of the same electrical study do not create
duplicated conduits, switchgears, or equipment in Revit (Mitigation M-1).
Tracks the shared parameter 'AhmedEtap_ElementId' for each synthesized element.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)


class ElementRegistry:
    """Manages mapping between deterministic AhmedEtap element keys and Revit UniqueIds."""

    def __init__(self) -> None:
        # ahmedetap_element_id -> dict with revit_id, category, source_id, last_sync
        self._registry: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    @classmethod
    def make_element_id(cls, category: str, source_id: str) -> str:
        """Generate deterministic, sanitized element identifier.

        Example:
            category="CONDUIT", source_id="FEEDER-01" -> "AHMEDETAP_CONDUIT_FEEDER_01"
        """
        clean_cat = re.sub(r"[^A-Za-z0-9]", "_", category.upper()).strip("_")
        clean_src = re.sub(r"[^A-Za-z0-9]", "_", str(source_id).upper()).strip("_")
        return f"AHMEDETAP_{clean_cat}_{clean_src}"

    def register_or_update(
        self,
        ahmedetap_element_id: str,
        revit_unique_id: str,
        category: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Register newly created Revit element or update mapping for existing one.

        Returns True if newly created, False if updated.
        """
        with self._lock:
            is_new = ahmedetap_element_id not in self._registry
            self._registry[ahmedetap_element_id] = {
                "ahmedetap_element_id": ahmedetap_element_id,
                "revit_unique_id": revit_unique_id,
                "category": category,
                "metadata": metadata or {},
            }
            logger.debug(
                "ElementRegistry %s: %s -> Revit %s",
                "NEW" if is_new else "UPDATE",
                ahmedetap_element_id,
                revit_unique_id,
            )
            return is_new

    def get_revit_id(self, ahmedetap_element_id: str) -> Optional[str]:
        """Lookup Revit UniqueId for an AhmedEtap element key."""
        with self._lock:
            entry = self._registry.get(ahmedetap_element_id)
            return entry.get("revit_unique_id") if entry else None

    def exists(self, ahmedetap_element_id: str) -> bool:
        """Check if an element key has already been synchronized."""
        with self._lock:
            return ahmedetap_element_id in self._registry

    def count(self) -> int:
        with self._lock:
            return len(self._registry)

    def clear(self) -> None:
        """Clear all registry mappings (for testing)."""
        with self._lock:
            self._registry.clear()


# Global singleton instance
element_registry = ElementRegistry()
