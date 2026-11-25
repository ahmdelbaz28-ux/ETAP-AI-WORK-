# C# Desktop Bridges Build & Reference Guide (F-PA-6)

**Status:** `unverified until Windows QA` (requires physical Windows QA sign-off on TC-01..TC-06 in `docs/cad_bim/windows_physical_qa_checklist.md`).

## 1. Projects & Pinned Reference Assemblies

| Bridge | Project File | Target Framework | Pinned Package References |
|---|---|---|---|
| AutoCAD Bridge | `desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj` | `net8.0-windows` (`UseWPF=true`) | `AutoCAD.NET` `24.3.0`, `AutoCAD.NET.Model` `24.3.0`, `AutoCAD.NET.Core` `24.3.0` |
| Revit Bridge | `desktop_bridges/AhmedEtapRevitBridge/AhmedEtapRevitBridge.csproj` | `net8.0-windows` (`UseWPF=true`) | `Revit_All_Main_Versions_API_x64` `2024.0.0` |

## 2. Reproducible Build Commands (Headless Reference Build vs. Full Host Build)

1. **Headless Reference Build (Gate N2.2 — no GUI AutoCAD/Revit installation required; `ExcludeAssets="runtime"`):**
   ```powershell
   dotnet build desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj
   dotnet build desktop_bridges/AhmedEtapRevitBridge/AhmedEtapRevitBridge.csproj
   ```
   > NuGet provides the pinned AutoCAD 24.3.0 and Revit 2024.0.0 reference assemblies with `ExcludeAssets="runtime"`, so `dotnet build` succeeds with `0 Error(s)` without installing the desktop CAD/BIM GUIs. Runtime execution remains **`unverified until Windows QA`**.

2. **Host-Runtime Build (on Windows workstation with local AutoCAD/Revit SDK DLLs):**
   ```powershell
   dotnet build desktop_bridges/AhmedEtapAutoCADBridge/AhmedEtapAutoCADBridge.csproj -c Release -p:AutoCADInstalled=false -p:AcadDir="C:\Program Files\Autodesk\AutoCAD 2024"
   dotnet build desktop_bridges/AhmedEtapRevitBridge/AhmedEtapRevitBridge.csproj -c Release -p:RevitInstalled=false -p:RevitDir="C:\Program Files\Autodesk\Revit 2024"
   ```

## 3. Physical QA Gate
Runtime execution inside AutoCAD and Revit remains **`unverified until Windows QA`** until all test cases `TC-01..TC-06` in `docs/cad_bim/windows_physical_qa_checklist.md` are signed off on Windows.
