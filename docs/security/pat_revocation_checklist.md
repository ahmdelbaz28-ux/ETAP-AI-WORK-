# GitHub PAT Revocation Checklist (`O-10` — Token Ending `8eSX`)

**Status:** **OWNER-BLOCKED (`O-10 [P0]`) — Prepared for Owner Execution Only**
**Exposed Identifier:** GitHub Fine-Grained / Classic PAT ending in `8eSX` *(full token omitted by policy)*

---

## 1. Revocation Steps (GitHub Web UI)

1. Sign in to GitHub as the token owner (`ahmdelbaz28-ux`).
2. Navigate to **Settings → Developer settings → Personal access tokens** (check both **Fine-grained tokens** and **Tokens (classic)**).
3. Locate the token whose suffix/notes correspond to `8eSX`.
4. Click **Delete** / **Revoke** and confirm revocation immediately.

## 2. Audit Log & Secret Rotation

1. Open **GitHub Settings → Security log** (`https://github.com/settings/security-log`) and **Repository → Settings → Security → Audit log** (if org-scoped).
2. Inspect all events (`git.push`, `repo.access`, `dependabot_alerts`, `workflow_dispatch`) associated with the token between exposure and revocation.
3. Rotate any downstream secrets or deployment tokens that were accessed or stored in environments touched using `8eSX` (e.g., HF Space secrets, CI secrets, Cloudflare tokens if applicable).
4. Verify revocation from a clean terminal (expected HTTP `401 Unauthorized`):
   ```bash
   curl -i -H "Authorization: token <OLD_8eSX_TOKEN>" https://api.github.com/user
   ```

## 3. Ready-to-Sign Attestation Line

Once revoked and verified (`401`), append the following signed line to the closure log / security log:

```text
REVOKED — token ending 8eSX disabled at 2026-11-25T13:33:34+02:00; verified 401 on api.github.com/user; security-log reviewed by Eng. Ahmed Elbaz (O-10 Owner Sign-Off).
```
