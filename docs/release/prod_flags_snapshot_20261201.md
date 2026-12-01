# Production & Staging Feature Flags + RBAC Snapshot (2026-12-01)

- **Captured:** `2026-12-01T15:23Z` (`17:23+02:00`) via read-only Supabase Management API inspection & live HTTPS probes.
- **Production Space (`ahmdelbaz28/AhmedETAP-Platform`):** `version=2.4.1`, `commit_sha=91b5480fdc417d2a4237e1749899732062077418`, `/healthz=200`, `/readyz=200` (`project_ref=kuqwgxzkscqqftcrcuqe`, `schema_head=026_add_kill_switch_state`), `/docs=404`, `/api/v1/diagnostics/ui-build=401` (fail-closed). Untouched during run because hosted `Release Gate` / `cd.yml` (`release-gate/authoritative`) is `BLOCKED_ON_HOSTED_CI_QUOTA` (`EXC-015`).
- **Staging Space (`bazahmedux/AHMEDETAP`):** `version=2.4.1`, `commit_sha=767d8446b7702c330a18456e4634922418b72b02`, `/healthz=200`, `/readyz=200` (`project_ref=guunodspzhcxpmdwwyjv`, `schema_head=026_add_kill_switch_state`), `/docs=200`, `UI_BUILD_FINGERPRINT=c509a5f64381f91ed9a900acf183e4902d1aa164d43b4b0e868ee781dae9ce35` (`in_sync=true`).

## Key Findings Before W-05 Promotion

1. **Production Flag State (`42` total):** Only `chat_first_ui` (`True`, `ga`, `100%`) and `production_hardening` (`True`, `ga`, `100%`) are enabled in `kuqwgxzkscqqftcrcuqe.feature_flags`. All A-class (`earth_grid`, `chat_history_prune`), GA study flags (`harmonic_analysis`, `motor_starting`, `optimal_power_flow`, `transient_stability`, `cable_sizing`, `renewable_integration`, `battery_storage`), P9 (`data_export`, `data_import`), and `chat_structured` remain `False` (`0%`).
2. **Staging Flag State (`42` total):** GA study flags (`harmonic_analysis`, `optimal_power_flow`, `motor_starting`, `transient_stability`, `cable_sizing`, `renewable_integration`, `battery_storage`), A-class flags (`earth_grid`, `chat_history_prune`), `chat_first_ui`, and `production_hardening` are `True` (`ga`, `100%`); `data_export` is `True` (`beta`, `100%`); `data_import` & `chat_structured` remain `False` (`beta`, `0%`).
3. **Production RBAC Tables Unseeded:** `kuqwgxzkscqqftcrcuqe` currently has `roles=0`, `permissions=0`, `role_permissions=0`, `user_roles=0`. Only 1 active admin account (`e2e_5489ffcb@ahmedetap.com`) exists in `users`. Any non-admin Production user hitting `require_permission(...)` endpoints (such as `export:create`) will fail closed (`403`) until `scripts/seed_rbac.py` + pre-M4-B `user_roles` backfill executes alongside the post-CI Production promotion.

## Side-by-Side Feature Flag Snapshot (`42` Flags)

| Flag Key | Prod Enabled | Prod Status (%) | Staging Enabled | Staging Status (%) |
|---|---|---|---|---|
| `adms_ecostruxure_connector` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
| `ahmed_etap` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `ahmed_etap_orchestration` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `arcfm_connector` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
| `arcgis_provider` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `autocad_drawing` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `battery_storage` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `breaker_duty` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `cable_sizing` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `cad_desktop_bridge` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `chat_first_ui` | `True` | `ga` (100%) | `True` | `ga` (100%) |
| `chat_history_prune` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `chat_structured` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `chat_system_prompt` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `data_export` | `False` | `beta` (0%) | `True` | `beta` (100%) |
| `data_export_cim` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `data_import` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `digital_twin` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `earth_grid` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `etap_draw_full_network` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
| `etap_gui` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `etap_rest_draw` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
| `generative_design` | `False` | `experimental` (0%) | `False` | `experimental` (0%) |
| `gis_write` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `harmonic_analysis` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `langfuse_output_capture` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `motor_starting` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `optimal_power_flow` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `optimization` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `production_hardening` | `True` | `ga` (100%) | `True` | `ga` (100%) |
| `rag_model2vec` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `renewable_integration` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `revit_bim` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `revit_sync` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `scada` | `False` | `pilot` (0%) | `False` | `pilot` (0%) |
| `token_governance` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `transient_stability` | `False` | `beta` (0%) | `True` | `ga` (100%) |
| `use_bandit_router` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `use_pso_coordination` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `use_warm_start` | `False` | `beta` (0%) | `False` | `beta` (0%) |
| `zenon_import` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
| `zenon_live_values` | `False` | `alpha` (0%) | `False` | `alpha` (0%) |
