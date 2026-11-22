#!/usr/bin/env bash
# scripts/rotate_resend_key.sh — Safely rotate RESEND_API_KEY for AhmedETAP
set -euo pipefail

NEW_KEY="${1:-}"

if [ -z "$NEW_KEY" ]; then
    read -s -p "Enter new Resend API Key (re_...): " NEW_KEY
    echo ""
fi

if [[ ! "$NEW_KEY" =~ ^re_ ]]; then
    echo "ERROR: Invalid key format: Resend API keys must begin with 're_'." >&2
    exit 1
fi

MASKED="****${NEW_KEY: -4}"
echo "Validating Resend API key ($MASKED) against https://api.resend.com/api-keys..."

STATUS=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $NEW_KEY" https://api.resend.com/api-keys)

if [ "$STATUS" -ne 200 ]; then
    echo "ERROR: Validation failed: Resend returned HTTP $STATUS" >&2
    exit 1
fi

echo "✅ Key validated successfully! Resend API returned HTTP 200."
echo ""
echo "To complete key rotation across AhmedETAP deployment environments:"
echo "1. Hugging Face Spaces Settings:"
echo "   - Staging:    https://huggingface.co/spaces/bazahmedux/AHMEDETAP/settings"
echo "   - Production: https://huggingface.co/spaces/ahmdelbaz28/AhmedETAP-Platform/settings"
echo "   Update secret 'RESEND_API_KEY' with $MASKED."
echo ""
echo "2. Local / On-prem environment:"
echo "   Set 'RESEND_API_KEY=$MASKED' in your .env file."
