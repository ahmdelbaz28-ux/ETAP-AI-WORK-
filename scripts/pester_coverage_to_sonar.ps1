<#
.SYNOPSIS
  Convert Pester's Cobertura code coverage of one PowerShell script into the SonarQube
  generic coverage XML, so SonarCloud measures the script from a real execution.

.DESCRIPTION
  coverage.py cannot see a .ps1 file, so a PowerShell script inside a scanned source directory
  would always report 0 % new coverage. This converter takes the Cobertura report written by
  Pester's code coverage (breakpoints on every command of the script, hit counts recorded during
  the test run) and lists every line with at least one hit as covered. Lines Pester never hit are
  not listed, so SonarCloud counts them as uncovered; SonarCloud decides which lines are
  executable, this file only supplies the hits.

  Fails when the Cobertura report has no class for the script: a missing report must never
  look like an empty (passing) one.

.EXAMPLE
  pwsh -File scripts/pester_coverage_to_sonar.ps1 -CoberturaFile phase0-cobertura.xml `
      -ScriptName Invoke-ETAPDiscovery.ps1 `
      -RepoRelativePath etap_integration/phase0/Invoke-ETAPDiscovery.ps1 `
      -OutputFile phase0-coverage.xml
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$CoberturaFile,
    [Parameter(Mandatory)] [string]$ScriptName,
    [Parameter(Mandatory)] [string]$RepoRelativePath,
    [Parameter(Mandatory)] [string]$OutputFile
)
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $CoberturaFile)) {
    Write-Error "Cobertura report not found: $CoberturaFile"
    exit 1
}
[xml]$cobertura = Get-Content -LiteralPath $CoberturaFile -Raw
$classes = @($cobertura.SelectNodes("//class") | Where-Object { $_.filename -eq $ScriptName })
if ($classes.Count -eq 0) {
    Write-Error "The Cobertura report has no class named $ScriptName; classes found: $(@($cobertura.SelectNodes('//class') | ForEach-Object { $_.filename }) -join ', ')"
    exit 1
}

$covered = [System.Collections.Generic.SortedSet[int]]::new()
foreach ($node in @($classes | ForEach-Object { $_.SelectNodes('./lines/line') })) {
    if ([int]$node.hits -gt 0) { [void]$covered.Add([int]$node.number) }
}
$total = @($classes | ForEach-Object { $_.SelectNodes('./lines/line') }).Count

$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$builder = [System.Text.StringBuilder]::new()
[void]$builder.AppendLine('<coverage version="1">')
[void]$builder.AppendLine("  <file path=""$RepoRelativePath"">")
foreach ($line in $covered) {
    [void]$builder.AppendLine("    <lineToCover lineNumber=""$line"" covered=""true""/>")
}
[void]$builder.AppendLine('  </file>')
[void]$builder.AppendLine('</coverage>')
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($OutputFile)))
[IO.File]::WriteAllText($OutputFile, $builder.ToString(), $utf8NoBom)

$pesterRate = if ($total -gt 0) { $covered.Count / $total } else { 0 }
Write-Host ("{0}: {1} of {2} lines hit in Pester's run ({3:P1} by Pester's count of commands)" -f $OutputFile, $covered.Count, $total, $pesterRate)
exit 0
