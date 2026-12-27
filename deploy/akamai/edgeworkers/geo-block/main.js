// ─────────────────────────────────────────────────────────────────────────
// EdgeWorker: geo-block
// ─────────────────────────────────────────────────────────────────────────
// Geo-based access control at the edge. Reads the country code from
// Akamai's geo database (no header needed — Akamai exposes it natively
// via request.user.location.countryCode) and blocks sanctioned countries
// before the request reaches the origin.
//
// This complements backend/akamai_middleware.py which reads the
// Akamai-Geo-Country header (also injected by Property Manager) for a
// defense-in-depth approach.
//
// SECURITY (finding F-d27013b9b5): fail-closed geo enforcement.
// Previously an empty countryCode (missing/absent Akamai geo data) was an
// implicit ALLOW — any request that evaded the geo lookup bypassed the
// sanctioned-country block entirely. Now missing geo data is treated as
// UNSANCTIONED-UNKNOWN and denied (403) on every path except the same
// health allow-list used for sanctioned countries.
//
// Toggle: the Property Manager variable PMUSER_GEO_BLOCK_DENY_UNKNOWN
//   * unset / "true"  → deny requests with unknown geo data (DEFAULT,
//     keep this on production properties),
//   * "false"         → legacy allow-unknown behavior (staging/testing
//     properties ONLY, e.g. while geo data is not yet provisioned).
// Define the variable in Property Manager → Advanced → Variables with
// "Sensitive: no". Production properties MUST keep the default deny.
//
// Update the SANCTIONED_COUNTRIES list quarterly per OFAC updates.
// ─────────────────────────────────────────────────────────────────────────

import { URL } from 'node:url';
import { createResponse } from 'create-response';

// OFAC sanctioned countries (ISO 3166-1 alpha-2).
// Update from: https://www.treasury.gov/resource-center/sanctions/Programs/Pages/Programs.aspx
const SANCTIONED_COUNTRIES = new Set([
    'IR', // Iran
    'KP', // North Korea
    'SY', // Syria
    'CU', // Cuba
    'VE', // Venezuela (sanctioned regions)
    'BY', // Belarus
    'RU', // Russia (restricted regions)
]);

// Allowed paths even from sanctioned countries (e.g., UN humanitarian access).
// Also used as the escape hatch when geo data is missing (health probes).
const ALLOWED_PATHS_FOR_SANCTIONED = new Set(['/api/health', '/api/v1/health']);

// PM variable name holding the fail-closed toggle for unknown geo data.
const DENY_UNKNOWN_VARIABLE = 'PMUSER_GEO_BLOCK_DENY_UNKNOWN';

export function onClientRequest(request) {
    // Akamai exposes user geo info natively — no header parsing needed.
    const country = request.user?.location?.countryCode || '';
    const path = new URL(request.url).pathname;

    // Inject geo info into the request so backend can log it.
    request.addHeader('Akamai-Geo-Country', country);
    if (request.user?.location) {
        if (request.user.location.region) {
            request.addHeader('Akamai-Geo-Region', request.user.location.region);
        }
        if (request.user.location.city) {
            request.addHeader('Akamai-Geo-City', request.user.location.city);
        }
    }

    // F-d27013b9b5: fail-closed toggle. Unset variable ⇒ deny unknown geo
    // (production default). Only an explicit PMUSER_GEO_BLOCK_DENY_UNKNOWN
    // set to "false" on a non-production property restores legacy behavior.
    const denyUnknownRaw = request.getVariable(DENY_UNKNOWN_VARIABLE);
    const denyUnknown =
        denyUnknownRaw === null || denyUnknownRaw === undefined || denyUnknownRaw === ''
            ? true
            : denyUnknownRaw.toLowerCase() !== 'false';

    const geoDataMissing = !country;
    const onAllowedPath = ALLOWED_PATHS_FOR_SANCTIONED.has(path);
    const isSanctioned = SANCTIONED_COUNTRIES.has(country);

    let blockReason = null;
    let blockCode = null;
    if (isSanctioned && !onAllowedPath) {
        blockReason = `Access from ${country} is not permitted`;
        blockCode = 'GEO_BLOCKED';
    } else if (geoDataMissing && denyUnknown && !onAllowedPath) {
        // Unknown/absent geo data must not be an implicit allow.
        blockReason = 'Access cannot be geo-verified';
        blockCode = 'GEO_UNVERIFIED';
    }

    if (blockReason) {
        return createResponse(
            403,
            {
                'Content-Type': 'application/json',
                'Cache-Control': 'no-store',
            },
            JSON.stringify({
                success: false,
                error: 'Forbidden',
                message: blockReason,
                code: blockCode,
            })
        );
    }

    // Pass through (implicit return)
}
