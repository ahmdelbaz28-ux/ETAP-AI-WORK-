<#
.SYNOPSIS
    Rotates the Resend API key for AhmedETAP, validating with Resend API and guiding Hugging Face Space secret updates.
.DESCRIPTION
    Safely validates a new RESEND_API_KEY without leaking secrets, and optionally updates
    the secrets on Hugging Face Spaces via huggingface_hub or prints manual instructions.
#>

param (
    [Parameter(Mandatory=$false)]
    [string]$NewKey = "",
    [Parameter(Mandatory=$false)]
    [switch]$UpdateSpaces
)

$ErrorActionPreference = "Stop"

if (-not $NewKey) {
    $secureKey = Read-Host -Prompt "Enter new Resend API Key (re_...)" -AsSecureString
    $BSTR = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
    $NewKey = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($BSTR)
}

if (-not $NewKey -or -not $NewKey.StartsWith("re_")) {
    Write-Error "Invalid key format: Resend API keys must begin with 're_'."
    exit 1
}

$masked = "****" + $NewKey.Substring($NewKey.Length - 4)
Write-Host "Validating Resend API key ($masked) against https://api.resend.com/api-keys..."

try {
    $headers = @{
        "Authorization" = "Bearer $NewKey"
        "User-Agent" = "AhmedETAP-KeyRotator/2.3.0"
    }
    $response = Invoke-RestMethod -Uri "https://api.resend.com/api-keys" -Method Get -Headers $headers -TimeoutSec 10
    Write-Host "✅ Key validated successfully! Resend API returned HTTP 200." -ForegroundColor Green
} catch {
    Write-Error "Validation failed: Resend rejected the key. Error: $_"
    exit 1
}

Write-Host "`nTo complete key rotation across AhmedETAP deployment environments:"
Write-Host "1. Hugging Face Spaces Settings:"
Write-Host "   - Staging:    https://huggingface.co/spaces/bazahmedux/AHMEDETAP/settings"
Write-Host "   - Production: https://huggingface.co/spaces/ahmdelbaz28/AhmedETAP-Platform/settings"
Write-Host "   Update secret 'RESEND_API_KEY' with $masked."
Write-Host "`n2. Local / On-prem environment:"
Write-Host "   Set 'RESEND_API_KEY=$masked' in your .env file."

if ($UpdateSpaces) {
    Write-Host "`nAttempting automatic Space secret update using huggingface_hub..."
    $pyCmd = @"
import os, sys
from huggingface_hub import HfApi

key = sys.argv[1]
for repo, env_var in [('bazahmedux/AHMEDETAP', 'HF_STAGING_TOKEN'), ('ahmdelbaz28/AhmedETAP-Platform', 'HF_TOKEN')]:
    token = os.environ.get(env_var)
    if token:
        try:
            api = HfApi(token=token)
            api.add_space_secret(repo_id=repo, key='RESEND_API_KEY', value=key)
            print(f'✅ Space secret updated for {repo}')
        except Exception as e:
            print(f'⚠️ Failed to update {repo}: {e}')
    else:
        print(f'ℹ️ Token {env_var} not set; skipping automated update for {repo}')
"@
    & python -c $pyCmd $NewKey
}
