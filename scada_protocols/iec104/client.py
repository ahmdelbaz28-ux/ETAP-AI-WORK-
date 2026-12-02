"""
scada_protocols.iec104.client
=============================
IEC 60870-5-104 client (master) adapter — ``c104`` based.

Connects to one or more RTUs, registers callbacks on configured points,
and pushes decoded measurements into the SCADA bridge.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

from scada_protocols.common.base import (
    AdapterRole,
    MeasurementCallback,
    ProtocolAdapter,
    ProtocolType,
)
from scada_protocols.common.config import Iec104Config
from scada_protocols.iec104.asdu_mapper import (
    PointMap,
    decode_information,
    decode_quality,
)

logger = logging.getLogger(__name__)


def _build_receive_callback(c104_mod: Any, pt_meta: Any, src_name: str, adapter: Any) -> Any:
    """Build a receive callback with explicit closure bindings and type hints for c104."""

    def _cb(point: Any, previous_info: Any, message: Any) -> Any:
        try:
            val = decode_information(previous_info, pt_meta)
            q = decode_quality(previous_info)
            if val is None:
                return c104_mod.ResponseState.NONE
            adapter._ingest(
                pt_meta.element_id,
                pt_meta.measurement_type,
                float(val),
                quality=q,
                source="iec104:" + src_name,
            )
        except Exception as exc:
            adapter._mark_error("on_receive (ioa=" + str(pt_meta.ioa) + "): " + str(exc))
        return c104_mod.ResponseState.NONE

    _cb.__annotations__ = {
        "point": c104_mod.Point,
        "previous_info": c104_mod.Information,
        "message": c104_mod.IncomingMessage,
        "return": c104_mod.ResponseState,
    }
    return _cb


class IEC104ClientAdapter(ProtocolAdapter):
    """IEC 60870-5-104 master that ingests measurements from remote RTUs."""

    protocol = ProtocolType.IEC_104
    supports_server = False
    supports_client = True

    def __init__(
        self,
        config: Iec104Config,
        role: AdapterRole = AdapterRole.CLIENT,
        on_measurement: Optional[MeasurementCallback] = None,
    ) -> None:
        super().__init__(role=role, on_measurement=on_measurement, config={"config": config})
        if role != AdapterRole.CLIENT:
            raise ValueError("IEC104ClientAdapter is client-only")
        self._cfg = config
        # Point map shared across all connections. The point_map keys are
        # (ca, ioa) pairs; for client-side we look up by ioa within the
        # connection's CA scope.
        self._point_map = PointMap(config.point_map)
        self._client: Any = None
        self._connections: Dict[str, Any] = {}  # name -> Connection
        self._stations: Dict[str, Dict[int, Any]] = {}  # name -> {ca: Station}
        self._points: Dict[str, Dict[int, Any]] = {}  # name -> {ioa: Point}
        self._thread: Optional[threading.Thread] = None
        self._stop_event: Optional[threading.Event] = None
        self._interrogation_thread: Optional[threading.Thread] = None

    # -- lifecycle ----------------------------------------------------------

    def _resolve_asdu_type(self, c104: Any, pt: Any) -> Any:
        type_enum = getattr(c104.Type, pt.type_id, None)
        if type_enum is None:
            from scada_protocols.iec104.asdu_mapper import suggested_asdu_type

            type_enum = getattr(c104.Type, suggested_asdu_type(pt.measurement_type), None)
        if type_enum is None:
            self._mark_error(f"unknown ASDU type {pt.type_id!r} for ioa={pt.ioa}")
        return type_enum

    def _register_station_point(
        self, c104: Any, station: Any, name: str, ca_val: int, pt: Any
    ) -> None:
        if pt.ca != ca_val:
            return
        type_enum = self._resolve_asdu_type(c104, pt)
        if type_enum is None:
            return
        try:
            point = station.add_point(io_address=pt.ioa, type=type_enum)
        except Exception as exc:
            self._mark_error(f"add_point failed (ca={ca_val}, ioa={pt.ioa}): {exc}")
            return
        self._points[name][pt.ioa] = point

        # Register receive callback with actual c104 type objects in annotations.
        _cb = _build_receive_callback(c104, pt, name, self)
        try:
            point.on_receive(callable=_cb)
        except Exception as exc:
            self._mark_error(f"on_receive register (ca={ca_val}, ioa={pt.ioa}): {exc}")

    def _setup_connection(self, c104: Any, cli: Dict[str, Any]) -> None:
        name = str(cli.get("name", "rtu"))
        host = str(cli.get("host", "127.0.0.1"))
        port = int(cli.get("port", 2404))
        ca = int(cli.get("common_address", self._cfg.common_address))

        try:
            conn = self._client.add_connection(ip=host, port=port, init=c104.Init.ALL)
            if conn is None:
                self._mark_error(f"add_connection returned None for {name}")
                return
            self._connections[name] = conn
            self._stations[name] = {}
            self._points[name] = {}

            cas_to_add = {ca}
            if cli.get("common_address") is None:
                cas_to_add.update(pt.ca for pt in self._point_map.all_points())

            for ca_val in cas_to_add:
                station = conn.add_station(common_address=ca_val)
                if station is None:
                    continue
                self._stations[name][ca_val] = station
                for pt in self._point_map.all_points():
                    self._register_station_point(c104, station, name, ca_val, pt)
        except Exception as exc:
            self._mark_error(f"setup connection {name}: {exc}")

    def start_client(self) -> None:
        if self._thread is not None:
            return
        try:
            import c104  # type: ignore
        except Exception as exc:
            raise ImportError(f"c104 (iec104-python) not available: {exc}") from exc

        self._c104 = c104
        self._client = c104.Client(tick_rate_ms=100)

        for cli in self._cfg.clients:
            self._setup_connection(c104, cli)

        # Start the c104 client thread.
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run_client, name="iec104-client", daemon=True)
        self._thread.start()

        # Start an interrogation loop that periodically polls each connection.
        self._interrogation_thread = threading.Thread(
            target=self._interrogation_loop, name="iec104-interrogation", daemon=True
        )
        self._interrogation_thread.start()

    def _run_client(self) -> None:
        try:
            self._client.start()  # blocking
        except Exception as exc:
            self._mark_error(f"client thread: {exc}")

    def _interrogate_connection(self, name: str, conn: Any) -> None:
        try:
            # c104's Connection.is_connected is a property (bool), NOT a method.
            is_connected = getattr(conn, "is_connected", False)
            if callable(is_connected):
                is_connected = is_connected()
            if not is_connected:
                return
            try:
                conn.interrogation(common_address=self._cfg.common_address)
            except TypeError:
                # Older API: positional only.
                conn.interrogation(self._cfg.common_address)
        except Exception as exc:
            self._mark_error(f"interrogation {name}: {exc}")

    def _sleep_interruptible(self, interval: float) -> bool:
        slept = 0.0
        while slept < interval:
            if self._stop_event is not None and self._stop_event.is_set():
                return False
            time.sleep(0.1)
            slept += 0.1
        return True

    def _interrogation_loop(self) -> None:
        """Periodically issue interrogation commands on each connection."""
        time.sleep(0.5)
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                for name, conn in self._connections.items():
                    if self._stop_event is not None and self._stop_event.is_set():
                        break
                    self._interrogate_connection(name, conn)
            except Exception as exc:
                self._mark_error(f"interrogation loop: {exc}")
            if not self._sleep_interruptible(1.0):
                return

    def stop_client(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            if self._client is not None:
                self._client.stop()
        except Exception as exc:
            self._mark_error(f"client.stop: {exc}")
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._interrogation_thread is not None:
            self._interrogation_thread.join(timeout=3.0)
        self._thread = None
        self._interrogation_thread = None
        self._stop_event = None
        self._client = None
        self._connections.clear()
        self._stations.clear()
        self._points.clear()

    # -- server stubs (client-only adapter) ---------------------------------

    def start_server(self) -> None:
        pass  # pragma: no cover

    def stop_server(self) -> None:
        pass  # pragma: no cover

    # -- health -------------------------------------------------------------

    def health_check(self) -> bool:
        try:
            # c104's Client.is_running is a property (bool), not a method.
            is_running = getattr(self._client, "is_running", False)
            if callable(is_running):
                is_running = is_running()
            if is_running:
                return True
            return self._thread is not None and self._thread.is_alive()
        except Exception:
            return False


__all__ = ["IEC104ClientAdapter"]
