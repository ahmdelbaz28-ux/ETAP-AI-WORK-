# ETAP from chat — Phase 0: discovery (read-only)

Owner round 4, part B. **Nothing of Phase 2 is built before the result of this phase is known.**
The platform's ETAP integration must be built on what exists on the owner's machine (ETAP 2021,
connected before through Data Hub), not on assumptions.

## What the code does today (verified, unchanged)

| path | where | what | status |
|---|---|---|---|
| COM | `etap_integration/etap_com.py:1785` | `win32com.client.Dispatch("ETAP.Application")`; studies, bus data, save/close through the COM object model | depends on the ProgID being registered on the machine — Phase 0 item 2 |
| DataHub / etapAPI REST | `etap_integration/etap_rest.py` | draw flow only (create elements, trigger Auto-Build, read back); endpoints in `_ENDPOINTS` are marked in the file itself as **expected** to exist in the customer's `openapi.json`; two dialects (`etapapi`, `datahub21`) | not verified against a real `openapi.json` — Phase 0 item 4 |
| Windows worker | `etap_integration/etap_worker_service.py` | a FastAPI service on the Windows host that the platform calls (inbound); its health check reports whether `ETAP.Application` is registered | running it needs the host to be reachable from the platform |
| Desktop bridges (Revit, AutoCAD) | `desktop_bridges/`, `cad_bim/transport/` | outbound WebSocket with an `X-Pairing-Token` header, heartbeat every 30 s; pairing tokens are generated/revoked by an admin (`api/cad_bim_routes.py`) | the pattern Phase 1 follows |

No file in this table is changed by this phase.

## Run on the ETAP machine

Windows PowerShell 5.1 or newer, as the user who runs ETAP. Nothing is installed and nothing is
changed; the script only reads the registry, the file system and service/process lists, and
issues unauthenticated `GET` requests to the address you pass.

```powershell
# from the repository root, on the Windows machine
powershell -ExecutionPolicy Bypass -File .\etap_integration\phase0\Invoke-ETAPDiscovery.ps1

# with the DataHub / etapAPI address, if it is known (adds the HTTP checks and downloads openapi.json)
powershell -ExecutionPolicy Bypass -File .\etap_integration\phase0\Invoke-ETAPDiscovery.ps1 -EtapApiBaseUrl https://etap-host-name

# optional: also start ETAP through COM to read its version (launches ETAP; opens and saves nothing)
powershell -ExecutionPolicy Bypass -File .\etap_integration\phase0\Invoke-ETAPDiscovery.ps1 -ProbeCom
```

## What it collects

| # | item | how |
|---|---|---|
| 1 | ETAP version | installed-programs registry entries whose name starts with `ETAP`, and the file version of `ETAP.exe` |
| 2 | is `ETAP.Application` (COM) registered | `HKEY_CLASSES_ROOT\ETAP.Application`, its CLSID and `LocalServer32`; lists every `ETAP.*` ProgID. With `-ProbeCom` it also starts ETAP through COM, reads its version and closes it |
| 3 | is DataHub / etapAPI present and working | ETAP/DataHub services and processes with their state and listening ports; DataHub folders under the install directory; HTTP status of `/health`, `/etapapi/health` and the swagger endpoints |
| 4 | `openapi.json` | downloaded when a swagger endpoint answers 200; the report lists its title, version and every path |
| 5 | licensing hints | services and files whose names mention HASP / CodeMeter / license (names only) |

Output, in `Desktop\etap_phase0` (or `-OutputDir`): `etap_phase0_report.json`, `openapi.json`
when downloaded.

**The report contains the computer name and local paths. It is for the platform owner only:
send it privately. Do not commit it, or `openapi.json`, to the public repository** — the
repository rule forbids pushing ETAP documents or project files.

## What happens with the result

| result | consequence |
|---|---|
| DataHub / etapAPI answers and `openapi.json` is present | Phase 2 tools are generated from that file, operation by operation; nothing is invented |
| etapAPI is not licensed or not reachable | Phase 2 is limited to what is proven available; unsupported requests answer "غير مدعوم آلياً" with the guide steps and page |
| `ETAP.Application` is registered | the COM path may be used **after** its object model is documented from the real installation |
| `ETAP.Application` is not registered | the COM path is not used |

## How the script is verified before you run it

On every pull request and push, the `Phase 0 script tests (Windows)` job of the SonarCloud
workflow runs the script on a Windows machine that has no ETAP installed:

- it is parsed and run in Windows PowerShell 5.1 (the engine of the example above) and its
  report is checked;
- Pester (`Invoke-ETAPDiscovery.test.ps1`, PowerShell 7) runs it once as is — every fact is
  reported as not found, nothing but the report is written, ETAP is never started — and once
  for each "found" branch with **simulated** facts: registry entries, an `ETAP.exe` file, a
  DataHub service and process, an HTTP answer carrying an `openapi.json`, and a COM object.
  A simulation proves the logic of the script, never ETAP itself.
- Pester's code coverage of these runs is what SonarCloud measures for the script (coverage
  tools for Python cannot see a PowerShell file).

## Verification status (2027-01-02)

- Parsed with the PowerShell parser: no syntax error (Windows PowerShell 5.1 and PowerShell 7).
- Run on a Windows machine without ETAP: the report is written, UTF-8 without BOM, with every
  fact reported as not found and no file but the report.
- The "found" branches pass with simulated facts (see above).
- The behaviour with a real ETAP 2021 installation — registry entries, services, DataHub,
  `openapi.json`, the COM object: **غير متحقق** until the script runs on the Windows machine
  with ETAP. That run is Phase 0.
