# CAD/BIM Desktop Integration — Deployment & Operations Runbook

## 1. Feature Flag Governance

All desktop bridge capabilities default to fail-closed (`disabled` / `0%` rollout) in `api/feature_flags.py` until explicitly authorized:

| Flag Key | Default | Controls |
|---|---|---|
| `cad_desktop_bridge` | `false` (`pilot`) | Enables local Win32 Named Pipe / WSS desktop connectivity. |
| `autocad_drawing` | `false` (`pilot`) | Allows interactive AutoCAD COM drawing and DWG/PDF commands. |
| `revit_bim` | `false` (`pilot`) | Enables Revit ExternalEvent modeling, family placement, and parameters. |
| `revit_sync` | `false` (`pilot`) | Enables `RevitSyncService` bidirectional Revit <-> ETAP model synchronization. |

Override in controlled desktop deployments via environment variables (`FEATURE_FLAG_CAD_DESKTOP_BRIDGE=true`, etc.) or persistent flag configuration.

---

## 2. Workstation Setup (Windows Only)

### Prerequisites
- Windows 10/11 (x64) with Python 3.12+ (`pywin32`, `Pillow`, `pydantic`, `structlog`).
- Autodesk AutoCAD (2021+ verified) for live COM automation, and/or Autodesk Revit 2024+ with `.NET 8` desktop runtime for the Revit ExternalEvent Add-in.

### Installing Desktop Bridges
1. Build C# Release assemblies:
   ```powershell
   dotnet build desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj -c Release
   dotnet build cad_bim/addin/revit/BazSparkRevitBridge.csproj -c Release
   ```
2. Run the workstation installer script (`cad_bim/addin/install_cad_bim_bridges.ps1`) to stage the AutoCAD bundle and copy the Revit `.addin` manifest + DLL into `%APPDATA%\Autodesk\Revit\Addins\2024\`.

---

## 3. Security & Troubleshooting Checklist

- **Named Pipe ACL:** Verify callers authenticate with a valid `PipeCallerPrincipal` carrying `BUILTIN_ADMINISTRATORS_SID` (`S-1-5-32-544`) or `LOCAL_SYSTEM_SID` (`S-1-5-18`).
- **AutoCAD COM `RPC_E_CALL_REJECTED` (`0x80010001`):** Transient busy condition when AutoCAD initializes. `AcadApi._com_call()` retries automatically (up to 12 attempts); ensure `get_active_document(wait_ready_sec=25.0)` is awaited after fresh launch.
- **Locked Screen Capture:** If `ImageGrab.grab()` raises `OSError: screen grab failed`, `ScreenCapture` automatically falls back to `PrintWindow(GetDesktopWindow())`.
- **Cloud-Only Deployments (Docker / Linux):** Keep `cad_desktop_bridge=false`; cloud DXF generation (`ezdxf`), matplotlib preview PNGs, IEC conduit sizing, and `BimSyncPayload` operate cross-platform with zero Windows/CAD dependencies.
