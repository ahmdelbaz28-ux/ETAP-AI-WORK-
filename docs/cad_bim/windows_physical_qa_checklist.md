# Windows Physical Desktop Bridges QA Checklist (Gate B / F-P2-5)
## AhmedETAP CAD/BIM Desktop Automation Verification Suite

**Document Authority:** Platform Core Engineering & CAD/BIM Lead  
**Target Environment:** Windows 10/11 x64, AutoCAD 2021+ .NET Runtime, Autodesk Revit 2021+ API  
**Scaffold Projects:**
- AutoCAD Add-in: `desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj`
- Revit Add-in: `desktop_bridges/AhmedEtapRevitBridge/AhmedEtapRevitBridge.csproj`

---

## 0. Current Execution Status Declaration (Gate B.2)

> **STATUS:** `DEFERRED — C# desktop bridges remain "Scaffolded, unverified"; they are not advertised as features anywhere.`
> 
> *Reason for Deferral:* Automated CI and developer host environments operate headlessly without active Autodesk desktop CAD licenses. C# source bridges and transport protocols are fully scaffolded, typed, and unit-tested via `tests/test_cad_bim_transport.py` (7/7 passed), while live physical execution inside licensed AutoCAD/Revit GUI viewports is reserved for client-side staging drills. APS/CSP integration remains deferred behind the privacy consent key with zero CSP modifications.

---

## 1. Physical Verification Matrix (TC-01 through TC-05)

| Test Case | Description & Target | Prerequisites | Verification Steps | Expected Result | Sign-off |
|---|---|---|---|---|---|
| **TC-01** | **AutoCAD Add-in Load & Registration** | AutoCAD 2021+ installed, `netload` access | 1. Open AutoCAD.<br>2. Run `NETLOAD` command.<br>3. Select `AhmedEtapAutoCADBridge.dll`.<br>4. Enter `AHMEDETAP_CONNECT` on command line. | Command line prompts for WebSocket gateway URL and pairing token (`aet_...`). No unhandled CLR exceptions. | [ ] Date: ______ Initials: ___ |
| **TC-02** | **WSS Pairing & Authentication Handshake** | Backend WSS gateway running (`/ws/cad`), active pairing token issued via Web CadStudio | 1. Generate pairing token in Web CadStudio.<br>2. Provide token and tenant ID to AutoCAD prompt.<br>3. Initiate connection. | Connection successfully upgrades to WSS. Backend logs `Client paired: desktop_cad`. Desktop reports `Connected to AhmedETAP`. | [ ] Date: ______ Initials: ___ |
| **TC-03** | **Real-Time SLD Drawing Sync** | Active drawing canvas, valid Newton-Raphson study export | 1. Trigger DXF SLD generation from CadStudio.<br>2. Dispatch `SYNC_DRAWING` command over WSS.<br>3. Observe AutoCAD active model space. | AutoCAD imports/draws buses, branches, and stamped Title Block on corresponding IEEE layers (`ETAP_BUS`, `ETAP_BRANCH`). | [ ] Date: ______ Initials: ___ |
| **TC-04** | **Revit Add-in Load & External Event Binding** | Autodesk Revit 2021+ installed, Add-in manifest placed in `%APPDATA%\Autodesk\Revit\Addins` | 1. Launch Revit.<br>2. Open structural/electrical project.<br>3. Locate `AhmedETAP` tab on Ribbon.<br>4. Click `Connect to AhmedETAP`. | External application initializes. External event handler registers with Revit API thread loop. | [ ] Date: ______ Initials: ___ |
| **TC-05** | **3D Conduit Model Spatial Synthesis** | Revit active MEP document, valid conduit sizing calculation payload | 1. Run IEC 60364 conduit sizing in CadStudio.<br>2. Send `SYNCHRONIZE_CONDUIT` payload to Revit bridge.<br>3. Inspect active 3D view. | 3D conduit runs are modeled with correct calculated trade diameter, bend radii, and grouping derating factors. | [ ] Date: ______ Initials: ___ |

---

## 2. Sign-off Ledger & Execution Notes

- **Phase 2 Status:** Scaffolded, unverified in physical GUI viewports. Unit-level WebSocket command envelope and pairing protocol verified by 7 integration tests in `tests/test_cad_bim_transport.py`.
- **Phase 3 Physical Execution:** Deferred pending licensed Windows workstation QA window.
