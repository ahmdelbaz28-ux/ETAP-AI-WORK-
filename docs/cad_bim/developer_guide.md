# CAD/BIM Desktop Integration — Developer Guide

**Module Scope:** `cad_bim/`, `desktop_bridges/`, `api/cad_bim_routes.py`, `api/agent_executor.py`, `src/mastra/agents/index.ts`

---

## 1. Architecture Overview

```
ChatWorkspace / Mastra (cad_drafting_agent)
   │  request_canonical_execution(capability_id, source, args)
   ▼
FastAPI Gateway (api/agent_executor.py + api/cad_bim_routes.py)
   │  RBAC + Provenance + Feature Flags
   ▼
CadDraftingAgent (cad_bim/agents/cad_drafting_agent.py)
   ├── Cloud Synthesis ──► SldTranslator ─► DxfCloudGenerator ─► ServerPreviewRenderer
   │                   └── RevitSyncService (69-Category Mapper + M-1 element_registry)
   └── Desktop Bridge  ──► AutoCADBridge / RevitBridge (\\.\pipe\ahmedetap_*)
                             ├── AutoCADCommandDispatcher ─► AcadApi (STA COM)
                             └── RevitExternalEventHandler ─► RevitApi (UI Thread)
```

---

## 2. Adding a New CAD or Revit Command

1. **Declare in Contract Registry (`cad_bim/contracts/command_registry.json`):**
   - Set `target` (`AutoCAD` or `Revit`), `category`, `requires_approval`, `path_allowlist_required`, and `implemented: true`.
2. **Implement Execution Function:**
   - AutoCAD: add command handler in `cad_bim/autocad/commands/` using `AcadApi` and bind in `AutoCADCommandDispatcher._handlers` (`cad_bim/autocad/command_dispatcher.py`). Update `desktop_bridges/AhmedEtapAutoCADBridge/AutoCADCommandHandler.cs` for C# parity.
   - Revit: add command handler in `cad_bim/revit/commands/` using `RevitApi` with atomic transaction helpers (`cad_bim/revit/commands/transactions.py`), bind in `RevitExternalEventHandler` (`cad_bim/revit/external_event_handler.py`) and `cad_bim/addin/revit/`.
3. **Verify Contract Parity:**
   - Run `pytest tests/cad_bim/test_command_registry_contract.py` so every command in `command_registry.json` resolves dynamically.

---

## 3. Coding Standards & Safety Invariants

- **Ruff (`ruff.toml`):** Run `ruff check --config ruff.toml cad_bim/ tests/cad_bim/` before every commit. Zero `print()` statements in library code (`use structlog` / `logging`).
- **Zero-Guessing:** Missing study fields MUST emit `INSUFFICIENT_DATA:<field>` and NEVER fall back to assumed engineering defaults without explicit `ASSUMPTION:*` annotation and stamp downgrade.
- **Zero-Leak Branding:** `tests/test_cad_bim_phase2.py::test_zero_leak_branding_phase2` fails on external brand leaks inside `cad_bim/{transport,revit,agents}` and `desktop_bridges/`.
- **Dual-Control & Path Containment:** Any file-writing (`save_as`, `open_document`, `plot_pdf`) or capture command requires explicit `approved=True` and `file_path` strictly inside `project_root`.

---

## 4. Running the Test Suites

### Offline & CI Verification
```powershell
.venv-fix\Scripts\python.exe -m pytest tests/cad_bim/ -xv -k "not integration"
```

### Live AutoCAD 2021 Integration Verification (Windows Host)
```powershell
.venv-fix\Scripts\python.exe -m pytest tests/cad_bim/ -xvs --run-integration
```

### C# Desktop Bridge & Revit Add-in Builds
```powershell
dotnet build desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj -c Release
dotnet build cad_bim/addin/revit/BazSparkRevitBridge.csproj -c Release
```
