# Windows Physical Desktop Bridges QA Checklist (Gate B / N2 / T-B1.3)
## AhmedETAP CAD/BIM Desktop Automation Verification Suite

**Document Authority:** Platform Core Engineering & CAD/BIM Lead
**Target Environment:** Windows 10/11 x64, AutoCAD 2021+ .NET Runtime, Autodesk Revit 2021+ API
**Status:** `unverified until Windows QA` (headless `dotnet build` passes with `0 Error(s)`; physical host runtime execution requires TC-01..TC-06 sign-off).

---

## 1. Literal Windows Pre-Flight & Build Commands

```powershell
# 1. Build both bridges in Release mode on Windows QA workstation
dotnet build desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj -c Release
dotnet build desktop_bridges/AhmedEtapRevitBridge/AhmedEtapRevitBridge.csproj -c Release

# 2. Start backend API (single-process for in-memory _DESKTOP_APPROVALS during QA)
.\.venv-fix\Scripts\python.exe -m uvicorn engineering_service:app --host 127.0.0.1 --port 8000
```

---

## 2. Physical Verification Matrix (TC-01 through TC-06)

| Test Case | Description | Literal Windows Commands / Steps | Expected Result & Screenshot | Sign-off |
|---|---|---|---|---|
| **TC-01** | **AutoCAD Bridge Load (`netload`)** | 1. Launch AutoCAD.<br>2. Run `NETLOAD` and select `desktop_bridges\AhmedEtapAutoCADBridge\bin\Release\net8.0-windows\AhmedEtapAutoCADBridge.dll`.<br>3. Run `AHMEDETAP_CONNECT`.<br>4. Capture screenshot `TC-01_autocad_loaded.png`. | Command line prints `[AhmedETAP]` prompt with zero CLR exceptions. | [ ] Date: ___ Init: ___ |
| **TC-02** | **Header-Only WSS Pairing (`X-Pairing-Token`)** | 1. Issue token: `curl -X POST http://127.0.0.1:8000/api/v1/cad-bim/pairing/generate -H "Authorization: Bearer <ADMIN_JWT>" -H "Content-Type: application/json" -d "{\"client_software\":\"AutoCAD\"}"`<br>2. Enter `aet_...` token in `AHMEDETAP_CONNECT`.<br>3. Verify `X-Pairing-Token` header handshake succeeds AND query-string `?token=...` is rejected with close `4401`.<br>4. Capture screenshot `TC-02_wss_paired.png`. | Backend logs `Registered desktop client` (no token in URL/logs); legacy `?token=` rejected `4401`. | [ ] Date: ___ Init: ___ |
| **TC-03** | **Real `draw_sld` Execution in AutoCAD** | 1. Dispatch `draw_sld`: `curl -X POST http://127.0.0.1:8000/api/v1/cad-bim/desktop/dispatch-command -H "Authorization: Bearer <ENG_JWT>" -H "Content-Type: application/json" -d "{\"command_id\":\"qa-1\",\"study_run_id\":\"s1\",\"target_software\":\"AutoCAD\",\"action\":\"draw_sld\",\"idempotency_key\":\"k1\",\"payload\":{\"buses\":[{\"name\":\"BUS-1\",\"x\":0,\"y\":0}]}}"`<br>2. Capture screenshot `TC-03_autocad_sld.png`. | AutoCAD draws `BUS-1` polyline & label in ModelSpace and returns `COMPLETED`. | [ ] Date: ___ Init: ___ |
| **TC-04** | **Fail-Closed `NOT_IMPLEMENTED` Rejection** | 1. Attempt unimplemented action (`delete_entity` or `query_elements`) at gateway & bridge.<br>2. Verify backend returns HTTP `403 NOT_IMPLEMENTED` and bridge `AutoCADCommandHandler` returns `(false, 0, "NOT_IMPLEMENTED: ...")` with `tr.Abort()`.<br>3. Capture screenshot `TC-04_not_implemented.png`. | Zero fake `COMPLETED` responses; transaction aborted cleanly. | [ ] Date: ___ Init: ___ |
| **TC-05** | **Dual-Control Approval Gate (Two Principals)** | 1. Admin issues approval (`POST /api/v1/cad-bim/desktop/approvals?action=open_document`).<br>2. Same Admin attempts dispatch → expect `403 MAKER_CHECKER_VIOLATION`.<br>3. Second Engineer dispatches with `approval_id` → succeeds/reaches bridge; replay same `approval_id` → expect `403 APPROVAL_ALREADY_USED`.<br>4. Capture screenshot `TC-05_dual_control.png`. | Maker-Checker & consume-once enforced on both sides. | [ ] Date: ___ Init: ___ |
| **TC-06** | **Revit Add-in Load & `sync_bim` / `route_conduits`** | 1. Install `.addin` manifest in `%APPDATA%\Autodesk\Revit\Addins\2024\`, launch Revit, connect via `X-Pairing-Token`.<br>2. Dispatch `sync_bim` / `route_conduits`.<br>3. Capture screenshot `TC-06_revit_3d.png`. | Revit ExternalEvent executes `Transaction` and models conduit with `AhmedEtap_ElementId`. | [ ] Date: ___ Init: ___ |
