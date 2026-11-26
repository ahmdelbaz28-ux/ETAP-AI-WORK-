# CAD/BIM Integration — API & Contract Reference

## 1. REST Endpoints (`api/cad_bim_routes.py`, Prefix `/api/v1/cad-bim`)

| Method & Path | Role Required | Description |
|---|---|---|
| `POST /api/v1/cad-bim/export/sld-dxf` | `engineer`, `lead_engineer`, `checker`, `admin` | Generate DXF + PNG preview + reconciliation JSON from explicit `SLDExportRequest`. |
| `POST /api/v1/cad-bim/export/from-study/{study_run_id}` | `engineer`, `lead_engineer`, `checker`, `admin` | Translate study dictionary (`ExportFromStudyPayload`) into SLD DXF/PNG artifacts. |
| `POST /api/v1/cad-bim/bim/sync-payload/{study_run_id}` | `engineer`, `lead_engineer`, `checker`, `admin` | Build `BimSyncPayload` with IEC 60364 conduit sizing (`409` on stale study unless `acknowledge_stale=true`). |
| `GET /api/v1/cad-bim/artifacts` | Authenticated tenant user | List generated CAD/BIM artifacts scoped to caller's `tenant_id`. |
| `GET /api/v1/cad-bim/artifacts/file/{file_path:path}` | Public/validated path | Download stored DXF, PNG, or PDF artifact (path-traversal guarded). |
| `POST /api/v1/cad-bim/sizing/conduit` | `engineer`+ | Run `ConduitSizerIEC.size_conduit()` over `ConduitSizingRequest`. |
| `POST /api/v1/cad-bim/pairing/generate` | `admin`, `lead_engineer` | Issue short-lived desktop pairing token for WSS channel. |
| `POST /api/v1/cad-bim/desktop/approvals` | `admin`, `lead_engineer` | Issue dual-control `ApprovalRecord` (<= 15 min TTL). |
| `POST /api/v1/cad-bim/desktop/dispatch-command` | `engineer`+ | Dispatch command envelope to connected desktop agent via WSS gateway. |
| `WS /api/v1/cad-bim/agent-channel` | Header token auth | Outbound WebSocket command channel (`X-Pairing-Token` / `Sec-WebSocket-Protocol`). |

---

## 2. Canonical Agent Capabilities (`request_canonical_execution`)

| Capability ID | Default Action | Handler / Executor |
|---|---|---|
| `CAD_SLD_DXF_EXPORT` | `generate_sld` | `_cad_bim_export_executor` / `CadDraftingAgent` |
| `BIM_REVIT_EXPORT` | `sync_bim` | `CadDraftingAgent` / `bim_sync_service` |
| `AUTOCAD_DRAWING` | `draw_sld_detailed` | `CadDraftingAgent` + `AutoCADCommandDispatcher` |
| `REVIT_SYNC` | `sync_revit_model` | `CadDraftingAgent` + `RevitSyncService` |
| `REVIT_DRAWING` | `create_conduit_layout` | `CadDraftingAgent` + `ConduitSizerIEC` |

---

## 3. `CadDraftingAgent` Supported Actions (`cad_bim/agents/cad_drafting_agent.py`)

- **SLD & DXF:** `generate_sld`, `dxf_export`, `draw_sld_detailed`
- **Schematics & Schedules:** `draw_schematic`, `draw_protection_schematic`, `create_panel_schedule`, `create_cable_schedule`
- **File Export:** `export_dwg` (requires explicit `output_path`, `project_root`, `approved=True`)
- **BIM & Revit:** `sync_bim`, `bim_payload`, `sync_revit_model`, `size_conduit`, `conduit_fill`, `create_conduit_layout`

---

## 4. Named Pipe Wire Protocol (`cad_bim/transport/named_pipe_protocol.py`)

- **AutoCAD Pipe:** `\\.\pipe\ahmedetap_autocad`
- **Revit Pipe:** `\\.\pipe\ahmedetap_revit`
- **Request Envelope (`PipeCommandRequest`):**
  ```json
  {
    "message_type": "command",
    "request_id": "<uuid>",
    "target_software": "AutoCAD",
    "action": "draw_sld",
    "params": {},
    "timeout_sec": 30.0,
    "approved": false,
    "undo_group_active": false,
    "file_path": null,
    "project_root": null,
    "session_id": null,
    "tenant_id": "tenant-alpha"
  }
  ```
- **Limits:** `MAX_PIPE_MESSAGE_BYTES = 1_048_576`, `MAX_PARAM_DEPTH = 8`, action regex `^[a-z][a-z0-9_]*$`.
