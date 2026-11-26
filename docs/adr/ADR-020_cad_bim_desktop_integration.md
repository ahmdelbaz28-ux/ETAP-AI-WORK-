# ADR-020: AutoCAD & Revit Desktop Integration Architecture

- **Status:** Accepted
- **Date:** 2026-11-26
- **Decision Makers:** Eng. Ahmed Elbaz / AhmedETAP Core Architecture Team
- **Version:** `2.4.0`

---

## 1. Context

Electrical power-system studies executed in **AhmedETAP** (Load Flow, Short Circuit, Arc Flash, Protection Coordination, Cable Sizing) must flow cleanly into deliverables used by consulting and utility engineers:

1. **2D Engineering Drawings (AutoCAD):** Single-Line Diagrams (SLDs), Protection Schematics, Panel & Cable Schedules, DXF/DWG & PDF exports.
2. **3D Spatial BIM Coordination (Autodesk Revit):** Bi-directional sync across **69 Revit categories**, metric parameter normalization, IEC 60364-5-52 conduit sizing, and idempotent ETAP-to-Revit identity tracking.
3. **Cloud + Desktop Portability:** Server deployments (Linux/Docker/Cloud) must generate authoritative DXF, server PNG previews, and BIM payloads without desktop CAD installed, while Windows workstations can drive live AutoCAD COM and Revit Add-in instances.

## 2. Decision

We adopt a **fail-closed, contract-validated Windows Named Pipe Bridge + Cloud DXF/BIM Dual-Path Architecture**:

### 2.1 Named Pipe Transport (`cad_bim/transport/`)
- Local JSON-line framing (1 MiB max frame ceiling, `MAX_PARAM_DEPTH = 8`) over:
  - AutoCAD: `\\.\pipe\ahmedetap_autocad`
  - Revit: `\\.\pipe\ahmedetap_revit`
- **Zero-Leak Branding (`Gate C-1`):** Production modules use strictly `ahmedetap_*` identifiers.
- **Security Controls (`cad_bim/transport/security.py`):**
  - Windows SID / Administrator ACL validation (`BUILTIN_ADMINISTRATORS_SID`, `LOCAL_SYSTEM_SID`).
  - Input control-character / null-byte rejection and allowlisted `project_root` path containment.
  - Per-caller sliding-window rate limiting and `structlog` audit logs (zero `print`).
  - Mandatory Dual-Control (`approved=True`) enforced by `validate_command_dispatch()` for high-impact operations (`save_as`, `capture_screen`, `send_command`, Revit model mutations).

### 2.2 Desktop Runtimes & Threading Invariants
- **AutoCAD (`cad_bim/autocad/` & `desktop_bridges/AhmedEtapAutoCADBridge/`):**
  - Thread-safe COM attachment with retry on transient `RPC_E_CALL_REJECTED (-2147418111)` / `RPC_E_SERVERCALL_RETRYLATER (-2147417846)`.
  - Async command serialization via `asyncio.Lock` inside `AutoCADCommandDispatcher`.
- **Revit (`cad_bim/revit/` & `cad_bim/addin/revit/`):**
  - Strict main-thread affinity via `IExternalEventHandler` (`RevitExternalEventHandler`), preventing background-thread Revit API access exceptions.
  - Atomic transaction wrapping (`TransactionGroup` / `Transaction` rollback on failure).

### 2.3 Truthfulness, No-Guessing, and Feature Flag Governance
- Every translation (`SldTranslator`, `RevitElectricalExtractor`, `RevitSyncService`, `CadDraftingAgent`) enforces **Zero-Guessing**:
  - Empty studies emit zero fabricated buses/transformers (`EMPTY_STUDY_NO_ELEMENTS`, stamp `INCOMPLETE`).
  - Missing fields record explicit `INSUFFICIENT_DATA:<field>` markers in `data_gaps`.
  - Defaulted secondary attributes record `ASSUMPTION:*` markers and downgrade verification stamps (`PRELIMINARY`).
- **Feature Flags (`cad_bim/feature_flags.py`):** `cad_desktop_bridge`, `autocad_drawing`, `revit_bim`, and `revit_sync` are fail-closed when inactive (`is_strict_feature_enabled(..., default=False)`).

### 2.4 Unified Chat & Canonical Execution
- `CadDraftingAgent` exposes `generate_sld`, `dxf_export`, `draw_sld_detailed`, `draw_schematic`, `draw_protection_schematic`, `create_panel_schedule`, `create_cable_schedule`, `export_dwg`, `sync_bim`, `bim_payload`, `sync_revit_model`, `size_conduit`, and `create_conduit_layout`.
- Mastra (`src/mastra/agents/index.ts`) registers `cadDraftingAgent` (`cad_drafting_agent`) under `powerSystemCoordinatorAgent`, routing canonical calls (`CAD_SLD_DXF_EXPORT`, `BIM_REVIT_EXPORT`, `AUTOCAD_DRAWING`, `REVIT_SYNC`) through `api/agent_executor.py` with RBAC floor enforcement (`viewer` -> HTTP 403) and provenance validation.

### 2.5 Visual Verification (`ScreenCapture`)
- Win32 `PrintWindow` (`PW_CLIENTONLY | PW_RENDERFULLCONTENT`) captures target AutoCAD/Revit HWNDs without stealing focus, with `mss` -> `PIL.ImageGrab` -> `PrintWindow(GetDesktopWindow())` fallback for headless/locked Windows sessions (< 500 ms).

## 3. Consequences

### Positive
- Safe fail-closed isolation across tenants, roles, and disabled feature flags.
- Deterministic cloud DXF/PNG/BIM synthesis plus verified live AutoCAD 2021 COM execution.
- Complete audit trail and reconciliation (`source_without_drawing`, `drawing_without_source`, `matched`).

### Negative / Constraints
- Live Windows Named Pipe + COM automation requires a Windows host with Autodesk AutoCAD (verified on AutoCAD 2021) or Autodesk Revit installed; Linux containers rely exclusively on cloud DXF (`ezdxf`) and BIM payload synthesis.
