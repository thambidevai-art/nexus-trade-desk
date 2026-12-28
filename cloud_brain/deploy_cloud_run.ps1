<#
[NEXUS] Isolated Google Cloud Run deployment helper for `nexus-trade-brain`.
Targets ONLY:
  - Service : nexus-trade-brain
  - Region  : me-central1
  - Project : mt5-sniper-v7-513912

Fail-closed guarantees:
  - Blocks any target string referencing legacy Gold `mt5-sniper-brain`.
  - Reads GEMINI_API_KEY and SECRET_TOKEN strictly from environment variables.
  - Rejects empty values, <REDACTED_...> placeholders, whitespace, or commas
    (protecting gcloud `--set-env-vars` parsing).
#>

param(
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ServiceName = "nexus-trade-brain"
$Region      = "me-central1"
$ProjectId   = "mt5-sniper-v7-513912"
$Forbidden   = "mt5-sniper-brain"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($ServiceName.ToLowerInvariant().Contains($Forbidden) -or
    $Region.ToLowerInvariant().Contains($Forbidden) -or
    $ProjectId.ToLowerInvariant().Contains($Forbidden)) {
    Write-Error "[NEXUS] FATAL: Blocked forbidden legacy Gold deployment target."
    exit 1
}

function Assert-CleanEnvSecret {
    param(
        [Parameter(Mandatory = $true)][string]$Name
    )
    $val = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrEmpty($val)) {
        Write-Error "[NEXUS] FATAL: Required environment variable '$Name' is missing or empty."
        exit 1
    }
    if ($val.ToUpperInvariant().Contains("<REDACTED")) {
        Write-Error "[NEXUS] FATAL: Environment variable '$Name' contains a redacted placeholder."
        exit 1
    }
    if ($val -match "\s") {
        Write-Error "[NEXUS] FATAL: Environment variable '$Name' contains whitespace (invalid for Cloud Run deploy)."
        exit 1
    }
    if ($val.Contains(",")) {
        Write-Error "[NEXUS] FATAL: Environment variable '$Name' contains a comma (unsafe for --set-env-vars)."
        exit 1
    }
    return $val
}

$GeminiApiKey = Assert-CleanEnvSecret -Name "GEMINI_API_KEY"
$SecretToken  = Assert-CleanEnvSecret -Name "SECRET_TOKEN"

$DisplayArgs = @(
    "run", "deploy", $ServiceName,
    "--source", $ScriptDir,
    "--region", $Region,
    "--project", $ProjectId,
    "--min-instances", "0",
    "--timeout", "120",
    "--allow-unauthenticated",
    "--set-env-vars", "GEMINI_API_KEY=<SET>,SECRET_TOKEN=<SET>"
)

Write-Output "[NEXUS] Cloud Run deploy target: service=$ServiceName | region=$Region | project=$ProjectId"
Write-Output ("[NEXUS] Command preview: gcloud " + ($DisplayArgs -join " "))

if ($DryRun) {
    Write-Output "[NEXUS] DRY-RUN COMPLETE (zero Cloud Run calls executed)."
    exit 0
}

$DeployArgs = @(
    "run", "deploy", $ServiceName,
    "--source", $ScriptDir,
    "--region", $Region,
    "--project", $ProjectId,
    "--min-instances", "0",
    "--timeout", "120",
    "--allow-unauthenticated",
    "--set-env-vars", "GEMINI_API_KEY=$GeminiApiKey,SECRET_TOKEN=$SecretToken"
)

& gcloud @DeployArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "[NEXUS] Cloud Run deploy failed with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}

Write-Output "[NEXUS] Cloud Run deploy complete for $ServiceName ($Region)."
