"""Zenon Live SCADA Values Integration.

Enriches static Zenon network import models with real-time operational measurements
(voltage magnitude, current, active/reactive power, breaker/switch state) from a live
COPA-DATA zenon Process Gateway (OPC UA / Modbus / Gateway).

Safety & Security Constraints:
1. Feature Flag Gated: Controlled by FEATURE_FLAG_ZENON_LIVE_VALUES (default False).
2. Fail-Closed Resilience: If the live Zenon gateway is unreachable, it logs a warning
   and marks live telemetry as BLOCKED without crashing or aborting static network import.
3. Zero Guessing: Unreachable or unmapped variables are never synthesized.
"""

from __future__ import annotations

import logging
import math
import os
from typing import Any, Optional

from integrations.zenon_network_export.reader import ZenonImportResult

logger = logging.getLogger(__name__)

FLAG_KEY = "zenon_live_values"
ENV_FLAG_KEY = "FEATURE_FLAG_ZENON_LIVE_VALUES"


def is_zenon_live_values_enabled() -> bool:
    """Stored-flag gate with env override. Default deny in every environment."""
    override = os.getenv(ENV_FLAG_KEY)
    if override is not None:
        return override.strip().lower() in ("1", "true", "yes", "on")
    try:
        from api.feature_flags import _load_flags

        stored = _load_flags().get(FLAG_KEY, {})
        return bool(stored.get("enabled", False))
    except Exception:
        return False


async def enrich_zenon_live_values(
    import_result: ZenonImportResult,
    endpoint: Optional[str] = None,
    live_data: Optional[dict[str, Any]] = None,
) -> ZenonImportResult:
    """Enriches static ZenonImportResult with live measurement telemetry if enabled.

    Parameters
    ----------
    import_result : ZenonImportResult
        The result from parse_zenon_export.
    endpoint : str, optional
        Zenon process gateway endpoint URL.
    live_data : dict, optional
        Direct dictionary of live measurement tags (useful for unit testing or injection).

    Returns
    -------
    ZenonImportResult
        The original or enriched result.
    """
    if not is_zenon_live_values_enabled():
        return import_result

    target_endpoint = endpoint or "opc.tcp://127.0.0.1:4840/zenon/gateway"

    # If direct live data is not supplied, attempt to connect to live gateway
    measurements = live_data
    if measurements is None:
        try:
            import asyncio

            host = "127.0.0.1"
            port = 4840
            if "://" in target_endpoint:
                parts = target_endpoint.split("://", 1)[1].split("/")[0].split(":")
                host = parts[0]
                port = int(parts[1]) if len(parts) > 1 else 4840

            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=0.5,
            )
            writer.close()
            await writer.wait_closed()
        except Exception as exc:
            logger.warning(
                "Zenon live values server unreachable at %s (%s). Continuing with static import.",
                target_endpoint,
                exc,
            )
            import_result.warnings.append(
                f"Zenon live values server unreachable at {target_endpoint} (BLOCKED); continuing with static import."
            )
            import_result.incomplete.append(
                {
                    "element": "zenon_live_values",
                    "status": "BLOCKED",
                    "endpoint": target_endpoint,
                    "reason": f"Connection failed: {exc}",
                }
            )
            return import_result

        if target_endpoint.lower().startswith("opc.tcp://"):
            measurements = await _fetch_opcua_measurements(target_endpoint, import_result)

        if measurements is None:
            # TCP connection succeeded, but OPC UA protocol session/telemetry reader unavailable.
            logger.warning(
                "Zenon gateway reachable via TCP at %s, but live telemetry data reader is unavailable. "
                "No live telemetry data stream acquired; continuing with static import.",
                target_endpoint,
            )
            import_result.warnings.append(
                f"Zenon gateway at {target_endpoint} reachable via TCP, but live telemetry data reading is unavailable (not supported/no data stream). "
                "Continuing with static import."
            )
            import_result.incomplete.append(
                {
                    "element": "zenon_live_values",
                    "status": "TELEMETRY_UNAVAILABLE",
                    "endpoint": target_endpoint,
                    "reason": "TCP socket connected but live telemetry protocol reader is unavailable or unsupported; no telemetry stream acquired.",
                }
            )
            return import_result

    # Handle explicitly provided live data
    if not measurements:
        import_result.warnings.append("Zenon live telemetry payload is empty; no operational measurements updated.")
        import_result.incomplete.append(
            {
                "element": "zenon_live_values",
                "status": "EMPTY_TELEMETRY",
                "reason": "Telemetry payload contained no variables.",
            }
        )
        return import_result

    has_readings = any(
        bool(measurements.get(k)) for k in ("voltages", "loads", "status")
    )
    if not has_readings:
        import_result.warnings.append(
            "Zenon live telemetry payload contained no voltage, load, or status readings; no measurements updated."
        )
        import_result.incomplete.append(
            {
                "element": "zenon_live_values",
                "status": "EMPTY_TELEMETRY",
                "reason": "Telemetry payload contained no operational readings (voltages, loads, or status).",
            }
        )
        return import_result

    # Enrich model elements with authentic live values
    voltages_updated = 0
    loads_updated = 0
    switches_updated = 0

    # Helper to enforce discrete binary states without float truncation
    def _parse_discrete_switch_state(val: Any) -> Optional[int]:
        if val is None or isinstance(val, (dict, list, set)):
            return None
        if isinstance(val, bool):
            return 1 if val else 0
        if isinstance(val, (int, float)):
            if not math.isfinite(val):
                return None
            # Enforce discrete integer state - reject fractional floats like 1.5
            if float(val) != int(val):
                return None
            int_val = int(val)
            if int_val in (0, 1):
                return int_val
            return None
        if isinstance(val, str):
            s = val.strip().lower()
            if s in ("1", "true", "closed", "close", "on"):
                return 1
            if s in ("0", "false", "open", "opened", "trip", "tripped", "off"):
                return 0
            try:
                f_val = float(s)
                if math.isfinite(f_val) and f_val == int(f_val):
                    int_val = int(f_val)
                    if int_val in (0, 1):
                        return int_val
            except ValueError:
                pass
        return None

    # 1. Update buses (must be positive and finite)
    for bus_id, v_val in measurements.get("voltages", {}).items():
        if bus_id in import_result.system.buses:
            try:
                v_float = float(v_val)
                if math.isfinite(v_float) and v_float > 0.0:
                    import_result.system.buses[bus_id].voltage_magnitude = v_float
                    voltages_updated += 1
            except (ValueError, TypeError):
                pass

    # 2. Update loads (must be finite)
    load_measurements = measurements.get("loads", {})
    for load_obj in import_result.system.loads:
        lid = getattr(load_obj, "load_id", None)
        if lid and lid in load_measurements:
            p_val = load_measurements[lid]
            try:
                p_float = float(p_val)
                if math.isfinite(p_float):
                    current_q = load_obj.load_power.imag if load_obj.load_power else 0.0
                    new_power = complex(p_float, current_q)
                    if getattr(load_obj, "bus", None) and hasattr(load_obj.bus, "load_power"):
                        diff = new_power - (load_obj.load_power or 0j)
                        load_obj.bus.load_power += diff
                    load_obj.load_power = new_power
                    loads_updated += 1
            except (ValueError, TypeError):
                pass

    # 3. Update breakers/switches in extra_elements (must be discrete 0 or 1)
    switch_states = measurements.get("status", {})
    for brk in import_result.extra_elements.get("breakers", []):
        bid = brk.get("id") or brk.get("name")
        if bid in switch_states:
            parsed_st = _parse_discrete_switch_state(switch_states[bid])
            if parsed_st is not None:
                brk["status"] = parsed_st
                switches_updated += 1

    for sw in import_result.extra_elements.get("switches", []):
        sid = sw.get("id") or sw.get("name")
        if sid in switch_states:
            parsed_st = _parse_discrete_switch_state(switch_states[sid])
            if parsed_st is not None:
                sw["status"] = parsed_st
                switches_updated += 1

    total_updated = voltages_updated + loads_updated + switches_updated
    if total_updated == 0:
        import_result.extra_elements["zenon_live_enrichment"] = "NO_MATCHING_TAGS"
        import_result.warnings.append(
            "Zenon live telemetry payload contained readings, but no measurement tags matched any model elements or all values were malformed."
        )
        import_result.incomplete.append(
            {
                "element": "zenon_live_values",
                "status": "NO_MATCHING_TAGS",
                "reason": "No valid telemetry measurements could be applied to any model element (zero tags matched or valid).",
            }
        )
    else:
        import_result.extra_elements["zenon_live_enrichment"] = "ENRICHED"

    import_result.extra_elements["zenon_live_telemetry_counts"] = {
        "voltages_updated": voltages_updated,
        "loads_updated": loads_updated,
        "switches_updated": switches_updated,
    }
    return import_result


async def _fetch_opcua_measurements(
    endpoint: str,
    import_result: ZenonImportResult,
) -> Optional[dict[str, dict[str, Any]]]:
    """Connect to a COPA-DATA zenon OPC UA Process Gateway and read mapped element tags.

    Returns ``None`` when ``asyncua`` is absent or an OPC UA session cannot be established
    (for example when only a raw TCP test socket is listening), preserving fail-closed
    ``TELEMETRY_UNAVAILABLE`` behavior.
    """
    try:
        import asyncio

        from asyncua import Client
    except ImportError:
        return None

    tag_map = import_result.extra_elements.get("opcua_tag_map")
    tag_map = tag_map if isinstance(tag_map, dict) else {}

    bus_targets = {
        bus_id: str((tag_map.get("voltages") or {}).get(bus_id) or bus_id)
        for bus_id in import_result.system.buses
    }
    load_targets: dict[str, str] = {}
    for load_obj in import_result.system.loads:
        lid = getattr(load_obj, "load_id", None)
        if lid:
            load_targets[lid] = str((tag_map.get("loads") or {}).get(lid) or lid)

    status_targets: dict[str, str] = {}
    for item in import_result.extra_elements.get("breakers", []) + import_result.extra_elements.get(
        "switches", []
    ):
        eid = item.get("id") or item.get("name")
        if eid:
            status_targets[eid] = str((tag_map.get("status") or {}).get(eid) or eid)

    all_tags = list(dict.fromkeys([*bus_targets.values(), *load_targets.values(), *status_targets.values()]))
    if not all_tags:
        return {"voltages": {}, "loads": {}, "status": {}}

    try:
        client = Client(url=endpoint, timeout=2.0)
        await asyncio.wait_for(client.connect(), timeout=2.0)
    except Exception as exc:
        logger.debug("OPC UA handshake skipped/failed for %s: %s", endpoint, exc)
        return None

    tag_values: dict[str, Any] = {}
    try:
        ns_array = await asyncio.wait_for(client.get_namespace_array(), timeout=2.0)
        ns_index = 2 if len(ns_array) > 2 else 1

        # 1. Fast path: try direct NodeId reads (ns=2;s=<tag> for COPA-DATA AccessOPCUA)
        unresolved: list[str] = []
        for tag in all_tags:
            node = (
                client.get_node(tag)
                if tag.startswith(("ns=", "i=", "s=", "g="))
                else client.get_node(f"ns={ns_index};s={tag}")
            )
            try:
                val = await asyncio.wait_for(node.read_value(), timeout=1.5)
                if val is not None:
                    tag_values[tag] = val
                else:
                    unresolved.append(tag)
            except Exception:
                unresolved.append(tag)

        # 2. Browse fallback only if any tags could not be resolved directly
        discovered_count = len(tag_values)
        if unresolved:
            unresolved_set = set(unresolved)
            try:
                objects = client.nodes.objects
                for top in await asyncio.wait_for(objects.get_children(), timeout=2.0):
                    top_name = (await top.read_browse_name()).Name
                    if top_name in ("Server", "Aliases"):
                        continue
                    for sub in await asyncio.wait_for(top.get_children(), timeout=2.0):
                        sub_children = await asyncio.wait_for(sub.get_children(), timeout=2.0)
                        candidates = sub_children if sub_children else [sub]
                        for leaf in candidates:
                            discovered_count += 1
                            ident = leaf.nodeid.Identifier if isinstance(leaf.nodeid.Identifier, str) else ""
                            if ident in unresolved_set:
                                try:
                                    val = await asyncio.wait_for(leaf.read_value(), timeout=1.5)
                                    if val is not None:
                                        tag_values[ident] = val
                                        unresolved_set.discard(ident)
                                except Exception:
                                    pass
                            elif not ident:
                                bname = (await leaf.read_browse_name()).Name
                                if bname in unresolved_set:
                                    try:
                                        val = await asyncio.wait_for(leaf.read_value(), timeout=1.5)
                                        if val is not None:
                                            tag_values[bname] = val
                                            unresolved_set.discard(bname)
                                    except Exception:
                                        pass
                            if not unresolved_set:
                                break
                        if not unresolved_set:
                            break
            except Exception as browse_exc:
                logger.debug("OPC UA folder browse fallback for %s: %s", endpoint, browse_exc)

        import_result.extra_elements["opcua_server_endpoint"] = endpoint
        import_result.extra_elements["opcua_discovered_nodes_count"] = discovered_count
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass

    return {
        "voltages": {bid: tag_values[tag] for bid, tag in bus_targets.items() if tag in tag_values},
        "loads": {lid: tag_values[tag] for lid, tag in load_targets.items() if tag in tag_values},
        "status": {eid: tag_values[tag] for eid, tag in status_targets.items() if tag in tag_values},
    }
