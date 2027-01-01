<#
.SYNOPSIS
  ETAP Phase 0 discovery — READ-ONLY. Collects facts about the ETAP installation on this
  Windows machine so that the platform's ETAP integration is built on what really exists,
  not on assumptions.

.DESCRIPTION
  Collects, without changing anything on the machine:
    1. ETAP version (installed programs registry entry + the version of ETAP.exe)
    2. Whether the COM class "ETAP.Application" is registered (registry only; ETAP is not
       started unless -ProbeCom is given)
    3. Whether DataHub / etapAPI is present and answering: ETAP/DataHub services and
       processes, their listening ports, and the HTTP status of the etapAPI swagger endpoints
    4. openapi.json of the etapAPI, saved next to the report when it can be downloaded
    5. Licensing hints: services and files whose names mention licensing (HASP, CodeMeter,
       license), and whether a DataHub folder exists under the ETAP install directory

  The script never prints, reads or saves an API token or a password. It only issues
  unauthenticated GET requests to the URLs you pass with -EtapApiBaseUrl.

.PARAMETER OutputDir
  Where the report is written (default: Desktop\etap_phase0).
.PARAMETER EtapApiBaseUrl
  Base URL of the ETAP DataHub / etapAPI, for example https://etap-hostName or
  http://localhost:5000. Optional; without it the HTTP checks are skipped.
.PARAMETER EtapInstallDir
  ETAP install directory, if known. Otherwise it is read from the registry.
.PARAMETER ProbeCom
  Also start ETAP through COM ("ETAP.Application"), read its version and close it again.
  Off by default, because it launches ETAP. Nothing is opened or saved.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Invoke-ETAPDiscovery.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Invoke-ETAPDiscovery.ps1 -EtapApiBaseUrl https://etap01
#>
[CmdletBinding()]
param(
    [string]$OutputDir = (Join-Path $env:USERPROFILE 'Desktop\etap_phase0'),
    [string]$EtapApiBaseUrl = '',
    [string]$EtapInstallDir = '',
    [switch]$ProbeCom
)

$ErrorActionPreference = 'Continue'
# UTF-8 without BOM, so the files can be read by any tool
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$report = [ordered]@{
    schema = 'etap-phase0-report/1'
    created_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    host = [ordered]@{}
    etap_install = @()
    etap_exe = $null
    com = [ordered]@{}
    datahub = [ordered]@{}
    etap_api = [ordered]@{}
    licensing = [ordered]@{}
    openapi = $null
    errors = @()
}

function Add-ReportError([string]$Step, $Details) {
    $report.errors += [ordered]@{ step = $Step; details = ("{0}" -f $Details) }
}

# ── 1. host ────────────────────────────────────────────────────────────────────
try {
    $os = Get-CimInstance Win32_OperatingSystem
    $report.host = [ordered]@{
        os = $os.Caption
        os_version = $os.Version
        os_architecture = $os.OSArchitecture
        powershell = ("{0}.{1}" -f $PSVersionTable.PSVersion.Major, $PSVersionTable.PSVersion.Minor)
        computer_name = $env:COMPUTERNAME
    }
} catch { Add-ReportError 'host' $_ }

# ── 2. installed ETAP programs (registry) ──────────────────────────────────────
$uninstallRoots = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
$installs = @()
foreach ($root in $uninstallRoots) {
    try {
        $installs += Get-ItemProperty -Path $root -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName -and $_.DisplayName -match '^ETAP' }
    } catch { Add-ReportError "registry $($root)" $_ }
}
foreach ($i in $installs) {
    $report.etap_install += [ordered]@{
        name = $i.DisplayName
        version = $i.DisplayVersion
        publisher = $i.Publisher
        install_location = $i.InstallLocation
        install_source = $i.InstallSource
        registry_key = $i.PSPath
    }
}

# ── 3. ETAP.exe version ────────────────────────────────────────────────────────
$candidates = @()
if ($EtapInstallDir) { $candidates += $EtapInstallDir }
$candidates += ($report.etap_install | ForEach-Object { $_.install_location } | Where-Object { $_ })
$etapExe = $null
foreach ($dir in $candidates) {
    if (-not (Test-Path -LiteralPath $dir)) { continue }
    try {
        $etapExe = Get-ChildItem -LiteralPath $dir -Filter 'ETAP.exe' -Recurse -Depth 3 -ErrorAction SilentlyContinue |
            Select-Object -First 1
    } catch { Add-ReportError "ETAP.exe search under $dir" $_ }
    if ($etapExe) { break }
}
if ($etapExe) {
    $vi = $etapExe.VersionInfo
    $report.etap_exe = [ordered]@{
        path = $etapExe.FullName
        file_version = $vi.FileVersion
        product_version = $vi.ProductVersion
        product_name = $vi.ProductName
        last_write_time = $etapExe.LastWriteTime.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
} else {
    $report.etap_exe = $null
    $report.errors += [ordered]@{ step = 'ETAP.exe'; details = 'ETAP.exe not found under the known install locations' }
}

# ── 4. COM registration (registry only) ────────────────────────────────────────
$progId = 'ETAP.Application'
$com = [ordered]@{ prog_id = $progId; registered = $false; clsid = $null; local_server = $null; etap_prog_ids = @() }
try {
    $key = "Registry::HKEY_CLASSES_ROOT\$progId"
    if (Test-Path -LiteralPath $key) {
        $com.registered = $true
        $clsid = (Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).'(default)'
        $com.clsid = $clsid
        if ($clsid) {
            $serverKey = "Registry::HKEY_CLASSES_ROOT\CLSID\$clsid\LocalServer32"
            if (Test-Path -LiteralPath $serverKey) {
                $com.local_server = (Get-ItemProperty -LiteralPath $serverKey -ErrorAction SilentlyContinue).'(default)'
            }
        }
    }
    $com.etap_prog_ids = @(Get-ChildItem -Path 'Registry::HKEY_CLASSES_ROOT' -ErrorAction SilentlyContinue |
        Where-Object { $_.PSChildName -like 'ETAP.*' } | ForEach-Object { $_.PSChildName } | Sort-Object)
} catch { Add-ReportError 'COM registry' $_ }
if ($ProbeCom) {
    $com.probe = [ordered]@{ attempted = $true; started = $false; version = $null; error = $null }
    $app = $null
    try {
        $app = New-Object -ComObject $progId
        $com.probe.started = $true
        foreach ($propertyName in @('Version', 'ApplicationVersion', 'VersionString', 'ETAPVersion')) {
            try {
                $value = $app.$propertyName
                if ($value) { $com.probe.version = ("{0}" -f $value); break }
            } catch { }
        }
    } catch {
        $com.probe.error = $_.Exception.Message
    } finally {
        if ($app) {
            try { $app.Quit() } catch { }
            try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) } catch { }
        }
    }
}
$report.com = $com

# ── 5. DataHub / etapAPI presence ──────────────────────────────────────────────
$datahub = [ordered]@{ services = @(); processes = @(); listening_ports = @(); datahub_folders = @() }
try {
    $datahub.services = @(Get-CimInstance Win32_Service -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match 'ETAP|DataHub|etapapi' -or $_.DisplayName -match 'ETAP|DataHub|etapapi' -or $_.PathName -match 'ETAP|DataHub' } |
        ForEach-Object {
            [ordered]@{ name = $_.Name; display_name = $_.DisplayName; state = $_.State; start_mode = $_.StartMode; path_name = $_.PathName }
        })
} catch { Add-ReportError 'services' $_ }
$etapProcesses = @()
try {
    $etapProcesses = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match 'ETAP|DataHub' })
    $datahub.processes = @($etapProcesses | ForEach-Object {
        $p = [ordered]@{ name = $_.ProcessName; id = $_.Id; path = $null; file_version = $null }
        try { $p.path = $_.Path } catch { }
        try { if ($_.MainModule) { $p.file_version = $_.MainModule.FileVersionInfo.FileVersion } } catch { }
        $p
    })
} catch { Add-ReportError 'processes' $_ }
try {
    $ids = @($etapProcesses | ForEach-Object { $_.Id })
    if ($ids.Count -gt 0) {
        $datahub.listening_ports = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
            Where-Object { $ids -contains $_.OwningProcess } |
            ForEach-Object { [ordered]@{ address = $_.LocalAddress; port = $_.LocalPort; process_id = $_.OwningProcess } } |
            Sort-Object port)
    }
} catch { Add-ReportError 'listening ports' $_ }
foreach ($dir in $candidates) {
    if (-not (Test-Path -LiteralPath $dir)) { continue }
    try {
        $datahub.datahub_folders += @(Get-ChildItem -LiteralPath $dir -Recurse -Depth 3 -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match 'DataHub|etapapi' } | ForEach-Object { $_.FullName })
    } catch { Add-ReportError "DataHub folder search under $dir" $_ }
}
$report.datahub = $datahub

# ── 6. licensing hints ─────────────────────────────────────────────────────────
$lic = [ordered]@{ services = @(); license_files = @() }
try {
    $lic.services = @(Get-CimInstance Win32_Service -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match 'hasp|codemeter|license|LDS|lmadmin' -or $_.DisplayName -match 'hasp|CodeMeter|license' } |
        ForEach-Object { [ordered]@{ name = $_.Name; display_name = $_.DisplayName; state = $_.State } })
} catch { Add-ReportError 'license services' $_ }
foreach ($dir in $candidates) {
    if (-not (Test-Path -LiteralPath $dir)) { continue }
    try {
        $lic.license_files += @(Get-ChildItem -LiteralPath $dir -Recurse -Depth 3 -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '\.(lic|license|hasp|c2v|dln)$|^license' } |
            ForEach-Object { $_.FullName } | Select-Object -First 50)
    } catch { Add-ReportError "license file search under $dir" $_ }
}
$report.licensing = $lic

# ── 7. etapAPI HTTP checks (unauthenticated GET) and openapi.json ──────────────
$api = [ordered]@{ base_url = $EtapApiBaseUrl; endpoints = @(); openapi_downloaded = $false }
if (-not (Test-Path -LiteralPath $OutputDir)) { New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null }
if ($EtapApiBaseUrl) {
    $base = $EtapApiBaseUrl.TrimEnd('/')
    $urls = @(
        "$base/health",
        "$base/etapapi/health",
        "$base/etapapi/swagger/index.html",
        "$base/etapapi/swagger/v1/swagger.json",
        "$base/swagger/v1/swagger.json",
        "$base/openapi.json"
    )
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    foreach ($url in $urls) {
        $entry = [ordered]@{ url = $url; status = $null; note = $null }
        try {
            $resp = Invoke-WebRequest -Uri $url -Method Get -UseBasicParsing -TimeoutSec 15 -ErrorAction Stop
            $entry.status = [int]$resp.StatusCode
            if ($url -match 'swagger\.json$|openapi\.json$' -and $resp.StatusCode -eq 200 -and -not $api.openapi_downloaded) {
                $out = Join-Path $OutputDir 'openapi.json'
                [IO.File]::WriteAllText($out, $resp.Content, $Utf8NoBom)
                $api.openapi_downloaded = $true
                $api.openapi_source_url = $url
            }
        } catch {
            $ex = $_.Exception
            if ($ex.Response) { $entry.status = [int]$ex.Response.StatusCode }
            $entry.note = $ex.Message
        }
        $api.endpoints += $entry
    }
} else {
    $api.note = 'skipped: -EtapApiBaseUrl was not given'
}
$report.etap_api = $api

# ── 8. openapi summary ─────────────────────────────────────────────────────────
$openApiFile = Join-Path $OutputDir 'openapi.json'
if ($api.openapi_downloaded -and (Test-Path -LiteralPath $openApiFile)) {
    try {
        $doc = Get-Content -LiteralPath $openApiFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $paths = @()
        if ($doc.paths) { $paths = @($doc.paths.PSObject.Properties.Name) }
        $report.openapi = [ordered]@{
            info_title = $doc.info.title
            info_version = $doc.info.version
            path_count = $paths.Count
            paths = $paths
        }
    } catch { Add-ReportError 'openapi summary' $_ }
}

# ── 9. write the report ────────────────────────────────────────────────────────
try {
    if (-not (Test-Path -LiteralPath $OutputDir)) { New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null }
    $json = $report | ConvertTo-Json -Depth 8
    [IO.File]::WriteAllText((Join-Path $OutputDir 'etap_phase0_report.json'), $json, $Utf8NoBom)
    Write-Host ""
    Write-Host "Report written to: $OutputDir\etap_phase0_report.json"
    if ($api.openapi_downloaded) { Write-Host "openapi.json saved to: $openApiFile" }
    Write-Host ""
    Write-Host "ETAP programs found : $($report.etap_install.Count)"
    foreach ($i in $report.etap_install) { Write-Host ("  - {0} {1}" -f $i.name, $i.version) }
    if ($report.etap_exe) { Write-Host ("ETAP.exe version    : {0}" -f $report.etap_exe.file_version) }
    Write-Host ("COM ProgID registered: {0}" -f $report.com.registered)
    Write-Host ("ETAP/DataHub services: {0}, processes: {1}" -f $report.datahub.services.Count, $report.datahub.processes.Count)
    if ($api.endpoints.Count -gt 0) {
        foreach ($e in $api.endpoints) { Write-Host ("  {0}  {1}" -f $e.status, $e.url) }
    }
    if ($report.openapi) { Write-Host ("openapi.json: {0} paths ({1} {2})" -f $report.openapi.path_count, $report.openapi.info_title, $report.openapi.info_version) }
    Write-Host ""
    Write-Host "The report contains computer names and local paths. It is for the platform owner only:"
    Write-Host "send it privately, do not commit it to the public repository."
} catch {
    Write-Error ("Could not write the report: {0}" -f $_)
    exit 1
}
