<#
  etap_integration/phase0/Invoke-ETAPDiscovery.test.ps1 — Pester 5 tests of the Phase 0 script.

  Run on Windows (GitHub Actions runner) and locally with pwsh:

    $c = New-PesterConfiguration
    $c.Run.Path = 'etap_integration/phase0/Invoke-ETAPDiscovery.test.ps1'
    $c.CodeCoverage.Enabled = $true
    $c.CodeCoverage.Path = 'etap_integration/phase0/Invoke-ETAPDiscovery.ps1'
    Invoke-Pester -Configuration $c

  Three levels, each labelled for what it is:
    * the script parses in this engine (AST parser, no execution);
    * a real run on this machine, which has no ETAP installed: every fact is reported as
      not found, nothing but the report is written, ETAP is never started;
    * the "found" branches with SIMULATED facts — cmdlets mocked in Pester (registry entries,
      an ETAP.exe file, a DataHub service and process, an HTTP answer with an openapi document,
      a COM object). A simulation proves the logic of the script, never ETAP itself: the
      behaviour with a real installation is verified only when the owner runs Phase 0.
#>
BeforeAll {
    $Script:ScriptPath = Join-Path $PSScriptRoot 'Invoke-ETAPDiscovery.ps1'
    # Windows PowerShell 5.1 has no $IsWindows; it is always Windows
    $Script:OnWindows = ($PSVersionTable.PSEdition -eq 'Desktop') -or [bool]$IsWindows
    $Script:TopLevelKeys = @(
        'schema', 'created_at', 'host', 'etap_install', 'etap_exe', 'com', 'datahub',
        'etap_api', 'licensing', 'openapi', 'errors'
    )
    # 6>&1 captures Write-Host (information stream) so the test output stays readable
    # Named parameters of the script as a hashtable: array splatting would pass them positionally
    function Invoke-Discovery([hashtable]$Parameters) {
        & $Script:ScriptPath @Parameters 6>&1 | Out-Null
    }

    function Read-Report([string]$Directory) {
        Get-Content -LiteralPath (Join-Path $Directory 'etap_phase0_report.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    }
}


Describe "Invoke-ETAPDiscovery.ps1 — syntax" {
    It "parses without a syntax error in this PowerShell engine" {
        $tokens = $null
        $parseErrors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile($Script:ScriptPath, [ref]$tokens, [ref]$parseErrors)
        $parseErrors | Should -BeNullOrEmpty
    }
}

Describe "Invoke-ETAPDiscovery.ps1 — a real run on a machine without ETAP" {
    BeforeAll {
        $Script:EmptyOut = Join-Path ([IO.Path]::GetTempPath()) ('etap_phase0_' + [guid]::NewGuid().ToString('N'))
        $Script:LastExit = 0
        try {
            Invoke-Discovery -Parameters @{ OutputDir = $Script:EmptyOut }
            $Script:LastExit = $LASTEXITCODE
        } catch {
            $Script:RunError = $_
        }
        $Script:RealReport = Read-Report $Script:EmptyOut
    }

    AfterAll {
        if (Test-Path -LiteralPath $Script:EmptyOut) { Remove-Item -LiteralPath $Script:EmptyOut -Recurse -Force }
    }

    It "finishes without an error and writes the Phase 0 report" {
        $Script:RunError | Should -BeNullOrEmpty
        (Test-Path -LiteralPath (Join-Path $Script:EmptyOut 'etap_phase0_report.json')) | Should -BeTrue
    }

    It "reports the Phase 0 schema and every top-level section" {
        $RealReport.schema | Should -Be 'etap-phase0-report/1'
        foreach ($key in $Script:TopLevelKeys) {
            $RealReport.PSObject.Properties.Name | Should -Contain $key
        }
    }

    It "describes the Windows host it ran on" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        $RealReport.host.os | Should -Not -BeNullOrEmpty
        $RealReport.host.powershell | Should -Match '^\d+\.\d+$'
    }

    It "finds no ETAP program and no ETAP.exe, and says so in the report" {
        @($RealReport.etap_install).Count | Should -Be 0
        $RealReport.etap_exe | Should -BeNullOrEmpty
        @($RealReport.errors | Where-Object { $_.step -eq 'ETAP.exe' }).Count | Should -Be 1
    }

    It "reports the COM ProgID from the registry only and does not start ETAP" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        $RealReport.com.prog_id | Should -Be 'ETAP.Application'
        $RealReport.com.registered | Should -BeFalse
        $RealReport.com.clsid | Should -BeNullOrEmpty
        $RealReport.com.local_server | Should -BeNullOrEmpty
        $RealReport.com.PSObject.Properties.Name | Should -Not -Contain 'probe'
    }

    It "lists no DataHub service, process or folder" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        @($RealReport.datahub.services).Count | Should -Be 0
        @($RealReport.datahub.processes).Count | Should -Be 0
        @($RealReport.datahub.listening_ports).Count | Should -Be 0
        @($RealReport.datahub.datahub_folders).Count | Should -Be 0
    }

    It "skips the HTTP checks when no base URL is given" {
        $RealReport.etap_api.note | Should -Match 'skipped'
        @($RealReport.etap_api.endpoints).Count | Should -Be 0
        $RealReport.etap_api.openapi_downloaded | Should -BeFalse
        $RealReport.openapi | Should -BeNullOrEmpty
    }

    It "writes nothing but the report into the output directory" {
        @(Get-ChildItem -LiteralPath $Script:EmptyOut -Force).Name | Should -Be 'etap_phase0_report.json'
    }

    It "does not start an ETAP process" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^ETAP' }).Count | Should -Be 0
    }
}

Describe "Invoke-ETAPDiscovery.ps1 - simulated ETAP facts (Pester mocks, not ETAP)" {
    BeforeEach {
        # Plain locals captured by GetNewClosure(): a mock body runs in its own scope and does
        # not see the $script: variables of the test.
        $simOut = Join-Path ([IO.Path]::GetTempPath()) ('etap_phase0_sim_' + [guid]::NewGuid().ToString('N'))
        $installDir = Join-Path ([IO.Path]::GetTempPath()) ('etap_fake_install_' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path (Join-Path $installDir 'DataHub') -Force | Out-Null
        # a stand-in for ETAP.exe: a file with that name; its version info is empty
        Set-Content -LiteralPath (Join-Path $installDir 'ETAP.exe') -Value 'not a real executable'
        Set-Content -LiteralPath (Join-Path $installDir 'etap.lic') -Value 'not a real license'
        $clsid = '{11111111-1111-1111-1111-111111111111}'
        $openApiJson = '{"openapi":"3.0.1","info":{"title":"ETAP DataHub API","version":"21.0.1"},"paths":{"/api/v1/projects":{},"/api/v1/studies":{}}}'
        $comState = @{ QuitCalls = 0 }

        Mock Get-ItemProperty -ParameterFilter { $Path -eq 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' } {
            [pscustomobject]@{
                DisplayName = 'ETAP 2021'
                DisplayVersion = '21.0.1'
                Publisher = 'ETAP / OTI'
                InstallLocation = $installDir
                InstallSource = 'X:\'
                PSPath = 'Microsoft.PowerShell.Core\Registry::HKEY_LOCAL_MACHINE\...\ETAP 2021'
            }
        }.GetNewClosure()
        Mock Test-Path -ParameterFilter { $LiteralPath -like 'Registry::*' } { $true }
        Mock Get-ItemProperty -ParameterFilter { $LiteralPath -eq 'Registry::HKEY_CLASSES_ROOT\ETAP.Application' } {
            [pscustomobject]@{ '(default)' = $clsid }
        }.GetNewClosure()
        Mock Get-ItemProperty -ParameterFilter { $LiteralPath -like 'Registry::HKEY_CLASSES_ROOT\CLSID\*\LocalServer32' } {
            [pscustomobject]@{ '(default)' = (Join-Path $installDir 'ETAP.exe') }
        }.GetNewClosure()
        # the CIM cmdlets exist on Windows only
        if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
            Mock Get-CimInstance -ParameterFilter { $ClassName -eq 'Win32_Service' } {
                [pscustomobject]@{
                    Name = 'ETAPDataHub'
                    DisplayName = 'ETAP DataHub'
                    State = 'Running'
                    StartMode = 'Auto'
                    PathName = '"C:\ETAP\DataHub.exe" --service'
                }
            }
        }
        Mock Get-Process { [pscustomobject]@{ ProcessName = 'ETAPDataHub'; Id = 4242 } }
        if ($Script:OnWindows) {
            Mock Get-NetTCPConnection {
                [pscustomobject]@{ LocalAddress = '0.0.0.0'; LocalPort = 5000; OwningProcess = 4242 }
            }
        }
        Mock Invoke-WebRequest {
            [pscustomobject]@{ StatusCode = 200; Content = $openApiJson }
        }.GetNewClosure()
    }

    AfterEach {
        foreach ($dir in @($simOut, $installDir)) {
            if ($dir -and (Test-Path -LiteralPath $dir)) { Remove-Item -LiteralPath $dir -Recurse -Force }
        }
    }

    It "reports the installed program from the registry" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut }
        $report = Read-Report $simOut
        @($report.etap_install).Count | Should -Be 1
        $report.etap_install[0].name | Should -Be 'ETAP 2021'
        $report.etap_install[0].version | Should -Be '21.0.1'
        $report.etap_install[0].install_location | Should -Be $installDir
    }

    It "finds ETAP.exe under the install location given with -EtapInstallDir" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapInstallDir = $installDir }
        $report = Read-Report $simOut
        $report.etap_exe.path | Should -Be (Join-Path $installDir 'ETAP.exe')
        $report.etap_exe.product_name | Should -BeNullOrEmpty
        @($report.errors | Where-Object { $_.step -eq 'ETAP.exe' }) | Should -BeNullOrEmpty
    }

    It "reads the COM registration (ProgID, CLSID, local server) from the registry without starting ETAP" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut }
        $report = Read-Report $simOut
        $report.com.registered | Should -BeTrue
        $report.com.clsid | Should -Be $clsid
        $report.com.local_server | Should -Be (Join-Path $installDir 'ETAP.exe')
        $report.com.PSObject.Properties.Name | Should -Not -Contain 'probe'
    }

    # -ComObject exists on Windows only, so the two COM probe tests run there only
    It "with -ProbeCom starts the COM object, reads its version and closes it" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        $fakeApp = [pscustomobject]@{ Version = '21.0.1' }
        $fakeApp | Add-Member -MemberType ScriptMethod -Name Quit -Value { $comState.QuitCalls++ }.GetNewClosure()
        Mock New-Object -ParameterFilter { $ComObject } { $fakeApp }.GetNewClosure()
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; ProbeCom = $true }
        $report = Read-Report $simOut
        $report.com.probe.attempted | Should -BeTrue
        $report.com.probe.started | Should -BeTrue
        $report.com.probe.version | Should -Be '21.0.1'
        $report.com.probe.error | Should -BeNullOrEmpty
        $comState.QuitCalls | Should -Be 1
    }

    It "with -ProbeCom records the error when the COM object cannot be started" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        Mock New-Object -ParameterFilter { $ComObject } {
            throw [System.Runtime.InteropServices.COMException]::new('Invalid class string')
        }
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; ProbeCom = $true }
        $report = Read-Report $simOut
        $report.com.probe.attempted | Should -BeTrue
        $report.com.probe.started | Should -BeFalse
        $report.com.probe.error | Should -Match 'Invalid class string'
    }

    It "lists the DataHub service, its process and its listening port" {
        if (-not $Script:OnWindows) { Set-ItResult -Skipped -Because 'this check exists on Windows only' }
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapInstallDir = $installDir }
        $report = Read-Report $simOut
        @($report.datahub.services).Count | Should -Be 1
        $report.datahub.services[0].name | Should -Be 'ETAPDataHub'
        $report.datahub.services[0].state | Should -Be 'Running'
        @($report.datahub.processes).Count | Should -Be 1
        $report.datahub.processes[0].name | Should -Be 'ETAPDataHub'
        $report.datahub.listening_ports[0].port | Should -Be 5000
        @($report.datahub.datahub_folders) | Should -Contain (Join-Path $installDir 'DataHub')
    }

    It "lists the license file under the install location" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapInstallDir = $installDir }
        $report = Read-Report $simOut
        @($report.licensing.license_files) | Should -Contain (Join-Path $installDir 'etap.lic')
    }

    It "saves openapi.json from the API base URL and summarises its paths" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapApiBaseUrl = 'https://etap.example.test/' }
        $report = Read-Report $simOut
        $report.etap_api.base_url | Should -Be 'https://etap.example.test/'
        @($report.etap_api.endpoints).Count | Should -Be 6
        @($report.etap_api.endpoints | Where-Object { $_.status -ne 200 }).Count | Should -Be 0
        $report.etap_api.openapi_downloaded | Should -BeTrue
        $saved = Get-Content -LiteralPath (Join-Path $simOut 'openapi.json') -Raw
        $saved | Should -Be $openApiJson
        $report.openapi.info_title | Should -Be 'ETAP DataHub API'
        $report.openapi.info_version | Should -Be '21.0.1'
        $report.openapi.path_count | Should -Be 2
        @($report.openapi.paths) | Should -Contain '/api/v1/projects'
    }

    It "records the HTTP status of every endpoint that answers with an error" {
        # both health endpoints answer 503; the exception carries the response the script reads
        Mock Invoke-WebRequest -ParameterFilter { $Uri -like '*/health' } {
            $exception = [System.Net.WebException]::new('The remote server returned an error: (503) Server Unavailable.')
            $exception.Data['StatusCode'] = 503
            $exception | Add-Member -MemberType NoteProperty -Name Response -Value ([pscustomobject]@{ StatusCode = 503 }) -Force
            throw $exception
        }
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapApiBaseUrl = 'https://etap.example.test' }
        $report = Read-Report $simOut
        @($report.etap_api.endpoints | Where-Object { $_.status -eq 503 }).Count | Should -Be 2
        # the two swagger.json endpoints and the openapi.json endpoint still answer 200
        @($report.etap_api.endpoints | Where-Object { $_.status -eq 200 }).Count | Should -Be 4
        $report.etap_api.openapi_downloaded | Should -BeTrue
    }

    It "never writes a value that looks like a credential into the report" {
        Invoke-Discovery -Parameters @{ OutputDir = $simOut; EtapApiBaseUrl = 'https://etap.example.test'; ProbeCom = $true }
        $text = Get-Content -LiteralPath (Join-Path $simOut 'etap_phase0_report.json') -Raw
        $text | Should -Not -Match '(?i)authorization|bearer|api[_-]?key|password|token'
    }
}
