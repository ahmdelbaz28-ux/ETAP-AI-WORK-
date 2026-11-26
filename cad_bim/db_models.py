"""cad_bim/db_models.py — SQLAlchemy ORM model for cad_bim_artifacts.

Enables Base.metadata.create_all to create cad_bim_artifacts during database boot
and provides durable DB BLOB storage support (BYTEA / BLOB) across container restarts.
"""

from __future__ import annotations

from sqlalchemy import Column, DateTime, Integer, LargeBinary, String, Text, func

from api.database import Base


class CadBimArtifact(Base):
    """Authoritative persistent record of a CAD or BIM artifact."""

    __tablename__ = "cad_bim_artifacts"

    id = Column(String(36), primary_key=True)
    tenant_id = Column(String(64), nullable=False, index=True)
    study_run_id = Column(String(128), nullable=False, index=True)
    artifact_type = Column(String(32), nullable=False, index=True)
    file_key = Column(String(512), nullable=False, index=True)
    file_size = Column(Integer, nullable=False, default=0)
    file_data = Column(LargeBinary, nullable=True)
    metadata_json = Column(Text, nullable=True, default="{}")
    created_by = Column(String(128), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
