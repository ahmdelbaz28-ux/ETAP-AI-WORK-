# AhmedETAP Dead Code & Retained Helper Register (`DEAD_CODE_REGISTER.md`)

> **Stage 3 Deliverable (`C-02` — AST Inventory & Zero-Deletion Governance)**
> **Compliance Rule (`G3`):** **Zero deletions** were performed. Every candidate from the post-Stage-2 AST scan (`137` public top-level undecorated functions with `0` non-test AST references) is classified into:
> - **`CONNECTED`** (**12 items**): Wired directly into active production code paths in Stage 3 (`C-02`) and Directive v2.0 tracing closure, verified by [`tests/test_c02_dead_code_wiring.py`](file:///c:/Users/EWS-01/Desktop/etap/tests/test_c02_dead_code_wiring.py).
> - **`REGISTERED-KEEP`** (**109 items**): Intentionally retained public SDK/middleware/security/lifecycle/test-reset APIs and library primitives (key modules annotated inline with `# REGISTERED-IDLE:`).
> - **`OWNER-REVIEW`** (**16 items**): Legacy/secondary or potentially superseded entrypoints preserved intact under `G3` for explicit owner decision in future milestones.

---

## Summary Statistics

| Classification | Count | Notes |
|---|---:|---|
| **`CONNECTED` (Wired in C-02)** | **12** | Exceeds `>= 6` directive requirement; includes OTel tracing wiring (`create_span`, `record_canonical_execution_attributes`) |
| **`REGISTERED-KEEP`** | **109** | Public security, compliance, Redis, OTel, email, unit, and test-reset APIs |
| **`OWNER-REVIEW`** | **16** | Legacy compatibility & shared serverless handlers preserved without deletion |
| **Deleted (`Rule G3`)** | **0** | Strict non-deletion compliance |
| **Total Audited AST Candidates** | **137** | Matches 100% of post-C-01 non-test AST scan (`candidates = 137`) |

---

## 1. Newly Connected Functions (`CONNECTED` — 12 Items)

| # | Source (`file:line`) | Symbol | Production Caller Wired | Verification |
|---:|---|---|---|---|
| 1 | `api/environment.py:233` | `precheck_deployment_environment` | `core/bootstrap.py:_validate_environment()` | `test_bootstrap_wires_precheck_deployment_environment` |
| 2 | `core/metrics.py:157` | `set_app_info` | `core/bootstrap.py:lifespan()` startup | `test_bootstrap_lifespan_wires_app_info_and_aclose_all` |
| 3 | `integrations/__init__.py:362` | `aclose_all` | `core/bootstrap.py:lifespan()` shutdown | `test_bootstrap_lifespan_wires_app_info_and_aclose_all` |
| 4 | `integrations/__init__.py:285` | `health_check_all` | `api/health.py:platform_info()` (auth only) | `test_health_platform_info_wires_integration_diagnostics` |
| 5 | `integrations/langfuse_llm.py:716` | `get_untraced_llm_call_count` | `api/health.py:platform_info()` (auth only) | `test_health_platform_info_wires_integration_diagnostics` |
| 6 | `core/metrics.py:384` | `set_cache_entries` | `api/semantic_cache.py:_sync_cache_metric()` (`store`, `clear`) | `test_semantic_cache_wires_set_cache_entries` |
| 7 | `core/metrics.py:389` | `record_validation_failure` | `api/chat_stream.py:_chat_event_stream()` (`EngineerAnswer` failure) | `test_chat_stream_wires_record_validation_failure` |
| 8 | `engine/benchmarks/ieee_cases.py:309` | `build_iec60909_benchmark_system` | `api/export.py:_get_project_studies()` (`iec-60909` / `*60909*`) | `test_export_wires_build_iec60909_benchmark_system` |
| 9 | `core/units.py:422` | `awg_to_mm2` | `agents/cable_sizing_agent.py:CableSizingAgent.execute()` | `test_cable_sizing_wires_awg_unit_converters` |
| 10 | `core/units.py:428` | `mm2_to_nearest_awg` | `agents/cable_sizing_agent.py:CableSizingAgent.recommend_cable()` | `test_cable_sizing_wires_awg_unit_converters` |
| 11 | `core/tracing.py:263` | `create_span` | `services/study_executor.py:StudyExecutor.execute_native()` | `test_study_executor_wires_create_span_and_canonical_attributes` |
| 12 | `core/tracing.py:417` | `record_canonical_execution_attributes` | `services/study_executor.py:StudyExecutor.execute_native()` | `test_study_executor_wires_create_span_and_canonical_attributes` |

---

## 2. Full Classification Register (All 137 Baseline AST Candidates)

### A. `api/` Runtime, Security & Endpoint Support Modules

| Source (`file:line`) | Symbol | Classification | Owner | Rationale |
|---|---|---|---|---|
| `api/_rate_limit.py:233` | `create_rate_limit_response` | `REGISTERED-KEEP` | Platform Security | Reusable 429 JSONResponse builder for custom route limiters & tests |
| `api/_rate_limit.py:261` | `check_rate_limit` | `REGISTERED-KEEP` | Platform Security | Core rate-limit predicate exported for endpoints & security tests |
| `api/_rate_limit.py:293` | `check_scada_rate_limit` | `REGISTERED-KEEP` | SCADA / Security | Dedicated SCADA control rate-limit helper for fail-closed gating |
| `api/agent_executor.py:321` | `get_state_store` | `REGISTERED-KEEP` | Orchestrator Team | Runtime DI accessor for agent execution state store |
| `api/agent_executor.py:326` | `set_state_store` | `REGISTERED-KEEP` | Orchestrator Team | Runtime DI mutator for isolated state stores & tests |
| `api/agent_executor.py:350` | `reset_agent_exec_state` | `REGISTERED-KEEP` | QA / Platform Core | Test fixture teardown reset helper |
| `api/akamai_protection.py:113` | `is_akamai_enabled` | `REGISTERED-KEEP` | Platform Security | Deployment flag probe for Akamai edge WAF mode |
| `api/akamai_protection.py:156` | `akamai_protection_middleware` | `REGISTERED-KEEP` | Platform Security | Opt-in FastAPI middleware when fronted by Akamai EdgeWorkers |
| `api/approvals.py:703` | `set_session_auto_approve` | `REGISTERED-KEEP` | Security / Governance | Session approval mode setter exercised by governance tests |
| `api/approvals.py:824` | `transition_status` | `REGISTERED-KEEP` | Security / Governance | State machine validator for approval workflow transitions |
| `api/cad_bim_routes.py:554` | `consume_desktop_approval` | `REGISTERED-KEEP` | CAD/BIM Integration | Single-use approval ticket consumer for desktop CAD actuation |
| `api/chat_stream.py:460` | `reset_chat_rate_limiter` | `REGISTERED-KEEP` | QA / Chat Core | Test isolation reset for SSE chat rate limiter |
| `api/cloudflare_protection.py:103` | `is_cloudflare_enabled` | `REGISTERED-KEEP` | Platform Security | Deployment probe for Cloudflare edge tunnel mode |
| `api/cloudflare_protection.py:153` | `cloudflare_protection_middleware` | `REGISTERED-KEEP` | Platform Security | Opt-in Cloudflare origin verification middleware |
| `api/data_import.py:111` | `safe_parse_form` | `REGISTERED-KEEP` | API Core | Bounded multipart form parser utility for upload routes |
| `api/database_migrations.py:84` | `run_alembic_startup_gate` | `REGISTERED-KEEP` | Platform Infra | Alembic migration head verification helper & DB migration tests |
| `api/dependencies.py:563` | `set_session_tenant_context` | `REGISTERED-KEEP` | Security / DB | PostgreSQL RLS tenant GUC binder helper |
| `api/dual_control.py:566` | `get_approval_request_qr` | `REGISTERED-KEEP` | Maker-Checker Owners | Dual-control approval QR metadata helper |
| `api/dual_control.py:596` | `rehydrate_pending_approvals_from_db` | `REGISTERED-KEEP` | Maker-Checker Owners | Restart recovery helper for pending dual-control approvals |
| `api/dual_control.py:657` | `create_approval_request` | `REGISTERED-KEEP` | Maker-Checker Owners | Programmatic approval creation helper used in security tests |
| `api/dual_control.py:738` | `approve_request` | `REGISTERED-KEEP` | Maker-Checker Owners | Programmatic checker approval primitive (`Rule G7`) |
| `api/dual_control.py:807` | `reject_request` | `REGISTERED-KEEP` | Maker-Checker Owners | Programmatic checker rejection primitive (`Rule G7`) |
| `api/dual_control.py:876` | `get_pending_approvals` | `REGISTERED-KEEP` | Maker-Checker Owners | Pending approval query API helper |
| `api/dual_control.py:931` | `get_audit_trail` | `REGISTERED-KEEP` | Maker-Checker Owners | Approval audit trail query API helper |
| `api/dual_control.py:940` | `register_websocket` | `REGISTERED-KEEP` | Maker-Checker Owners | WebSocket subscriber registration for dual-control updates |
| `api/environment.py:67` | `normalize_environment` | `OWNER-REVIEW` | Platform Infra | Check overlap with `resolve_environment`; retain for backwards API compat |
| `api/environment.py:233` | `precheck_deployment_environment` | **`CONNECTED`** | Platform Infra | Wired into `core/bootstrap.py:_validate_environment()` in C-02 |
| `api/environment.py:274` | `is_staging_environment` | `REGISTERED-KEEP` | Platform Infra | Explicit staging-environment predicate for guards & Stage 4 probes |
| `api/error_debugger.py:321` | `lookup_error_code` | `OWNER-REVIEW` | Observability Team | Error-code taxonomy lookup utility; candidate for admin diagnostics |
| `api/error_debugger.py:1109` | `setup_structured_logging` | `OWNER-REVIEW` | Observability Team | Alternative structured logger configurator; kept pending consolidation |
| `api/feature_flags.py:677` | `get_disabled_studies` | `REGISTERED-KEEP` | Feature Flag Owners | Programmatic disabled-study list helper & flag suite tests |
| `api/feature_flags.py:732` | `evaluate_flag_with_rollout` | `REGISTERED-KEEP` | Feature Flag Owners | Deterministic tenant/user rollout evaluator tested in rollout suite |
| `api/pe_stamp.py:136` | `generate_pe_stamp` | `REGISTERED-KEEP` | Compliance / Reporting | `# REGISTERED-IDLE:` PE seal dictionary generator (`api/pe_stamp.py`) |
| `api/pe_stamp.py:163` | `verify_pe_stamp` | `REGISTERED-KEEP` | Compliance / Reporting | `# REGISTERED-IDLE:` PE cryptographic integrity verifier |
| `api/pe_stamp.py:192` | `create_pe_stamp` | `REGISTERED-KEEP` | Compliance / Reporting | `# REGISTERED-IDLE:` Typed `PEStampRecord` factory |
| `api/pe_stamp.py:224` | `requires_stamp` | `REGISTERED-KEEP` | Compliance / Reporting | `# REGISTERED-IDLE:` Study regulatory stamp policy predicate |
| `api/prompt_registry_redis.py:426` | `get_distributed_prompt_registry` | `REGISTERED-KEEP` | Prompt Ops | Multi-replica Redis prompt registry factory |
| `api/prompt_registry_redis.py:434` | `reset_distributed_prompt_registry` | `REGISTERED-KEEP` | QA / Prompt Ops | Test isolation reset for distributed prompt registry |
| `api/r2_storage.py:551` | `ensure_bucket_exists` | `REGISTERED-KEEP` | Storage / Infra | Cloudflare R2 bucket initialization utility for deployments |
| `api/rag_retriever.py:236` | `reset_rag_retriever` | `REGISTERED-KEEP` | QA / RAG | Test isolation reset for in-memory RAG retriever |
| `api/rag_retriever_redis.py:259` | `reset_distributed_rag_retriever` | `REGISTERED-KEEP` | QA / RAG | Test isolation reset for Redis RAG retriever |
| `api/redis_client.py:116` | `is_redis_available` | `REGISTERED-KEEP` | Cache / Infra | Lightweight Redis reachability predicate |
| `api/redis_client.py:138` | `close_redis` | `REGISTERED-KEEP` | Cache / Infra | Graceful Redis client shutdown helper |
| `api/request_context.py:37` | `get_correlation_id` | `REGISTERED-KEEP` | Observability Team | ContextVar correlation ID reader for structured logs |
| `api/request_context.py:47` | `get_project_id` | `REGISTERED-KEEP` | Observability Team | ContextVar project ID reader |
| `api/request_context.py:52` | `get_user_id` | `REGISTERED-KEEP` | Observability Team | ContextVar user ID reader |
| `api/request_context.py:62` | `set_project_id` | `REGISTERED-KEEP` | Observability Team | ContextVar project ID setter |
| `api/request_context.py:67` | `set_user_id` | `REGISTERED-KEEP` | Observability Team | ContextVar user ID setter |
| `api/semantic_cache.py:458` | `reset_semantic_cache` | `REGISTERED-KEEP` | QA / Cache | Test isolation reset for semantic cache singleton |
| `api/semantic_cache_redis.py:427` | `reset_distributed_semantic_cache` | `REGISTERED-KEEP` | QA / Cache | Test isolation reset for Redis semantic cache singleton |
| `api/session_ownership.py:131` | `admin_set` | `REGISTERED-KEEP` | Security / Chat | Admin override setter for session ownership debugging/tests |
| `api/session_ownership.py:225` | `reset_session_ownership` | `REGISTERED-KEEP` | QA / Security | Test isolation reset for session ownership registry |
| `api/session_stream.py:297` | `reset_hub` | `REGISTERED-KEEP` | QA / Realtime | Test isolation reset for session WebSocket hub |
| `api/session_stream.py:458` | `consume_dual_control_ticket` | `REGISTERED-KEEP` | Security / Realtime | Single-use WS ticket consumer helper & security tests |
| `api/session_stream.py:501` | `reset_ws_tickets` | `REGISTERED-KEEP` | QA / Security | Test isolation reset for WS dual-control tickets |
| `api/shared_handlers.py:407` | `verify_api_key` | `OWNER-REVIEW` | API Architecture | Legacy sync API-key checker preserved for `hf-space`/compat imports |
| `api/shared_handlers.py:492` | `verify_api_key_async` | `OWNER-REVIEW` | API Architecture | Legacy async API-key checker preserved without deletion (`G3`) |
| `api/shared_handlers.py:547` | `build_health_response` | `OWNER-REVIEW` | API Architecture | Lightweight handler helper used by compact HF snapshot |
| `api/shared_handlers.py:563` | `build_ready_response` | `OWNER-REVIEW` | API Architecture | Lightweight readiness helper preserved for HF entrypoint parity |
| `api/shared_handlers.py:568` | `build_metrics_response` | `OWNER-REVIEW` | API Architecture | Lightweight metrics helper preserved for HF entrypoint parity |
| `api/shared_handlers.py:582` | `build_platform_info` | `OWNER-REVIEW` | API Architecture | Lightweight platform info builder preserved for compat callers |
| `api/shared_handlers.py:1175` | `run_study_lightweight` | `OWNER-REVIEW` | API Architecture | Serverless fallback study runner preserved per `G3` |
| `api/shared_handlers.py:1203` | `handle_etap_expert_chat` | `OWNER-REVIEW` | API Architecture | Shared ETAP Expert handler kept pending full router consolidation |
| `api/shared_handlers.py:1222` | `handle_etap_gui_chat` | `OWNER-REVIEW` | API Architecture | Shared ETAP GUI handler kept pending full router consolidation |
| `api/shared_handlers.py:1246` | `handle_ml_capabilities` | `OWNER-REVIEW` | API Architecture | Shared ML capability handler kept for HF compat |
| `api/shared_handlers.py:1283` | `handle_predict_load` | `OWNER-REVIEW` | API Architecture | Shared predictive load handler kept for HF compat |
| `api/shared_handlers.py:1350` | `handle_detect_anomalies` | `OWNER-REVIEW` | API Architecture | Shared anomaly detection handler kept for HF compat |
| `api/token_budget_redis.py:228` | `get_distributed_budget_manager` | `REGISTERED-KEEP` | FinOps / AI Core | Multi-replica Redis token budget singleton accessor |
| `api/token_budget_redis.py:235` | `reset_distributed_budget_manager` | `REGISTERED-KEEP` | QA / FinOps | Test isolation reset for Redis token budget manager |
| `api/tool_policy.py:342` | `estimate_tool_tokens` | `REGISTERED-KEEP` | AI Core | Deterministic tool-definition token counter utility |

### B. `agents/`, `engine/`, `fault_analysis/` & `cad_bim/`

| Source (`file:line`) | Symbol | Classification | Owner | Rationale |
|---|---|---|---|---|
| `agents/ahmed_etap_orchestrator.py:1955` | `load_reference_text` | `REGISTERED-KEEP` | Orchestrator Team | Reference documentation loader for skill/QA tests |
| `agents/browser_cua_executor.py:503` | `execute_browser_cua_loop_async` | `REGISTERED-KEEP` | CUA / Automation | Async browser CUA execution loop public entrypoint |
| `agents/cua_executor.py:335` | `ocr_screenshot` | `REGISTERED-KEEP` | CUA / Automation | Screenshot OCR helper exported for desktop UI verification |
| `agents/life_safety.py:634` | `default_production_rollback_handler` | `REGISTERED-KEEP` | Safety / CUA | Fail-closed emergency rollback callback registered for CUA actuation |
| `agents/prompt_loader.py:680` | `clear_prompt_cache` | `REGISTERED-KEEP` | Prompt Ops | Prompt cache invalidation helper for hot reload & tests |
| `agents/prompt_loader.py:686` | `get_prompt_cache_info` | `REGISTERED-KEEP` | Prompt Ops | Prompt cache telemetry inspection helper |
| `agents/router.py:246` | `route_user_goal` | `OWNER-REVIEW` | Orchestrator Team | Functional wrapper around router; evaluate merge with `api/chat_stream.py` |
| `engine/benchmarks/ieee_cases.py:309` | `build_iec60909_benchmark_system` | **`CONNECTED`** | Fault Engine Team | Wired into `api/export.py:_get_project_studies()` in C-02 |
| `engine/capability_registry.py:1051` | `reset_capability_registry` | `REGISTERED-KEEP` | QA / Engine | Test isolation reset for capability registry |
| `fault_analysis/ieee1584_database.py:365` | `calculate_enclosure_correction_factor` | `REGISTERED-KEEP` | Arc Flash Engine | `# REGISTERED-IDLE:` IEEE 1584-2018 §5.5 CF formula for library & tests |
| `cad_bim/contracts/command_registry.py:108` | `get_planner_exposed_commands` | `REGISTERED-KEEP` | CAD/BIM Integration | Public command-registry filter exposing planner-safe CAD commands |

### C. `core/` Cross-Cutting Utilities

| Source (`file:line`) | Symbol | Classification | Owner | Rationale |
|---|---|---|---|---|
| `core/error_tracking.py:310` | `set_user_context` | `REGISTERED-KEEP` | Observability Team | Sentry user context binder for production error tracking |
| `core/error_tracking.py:383` | `setup_fastapi_error_tracking` | `REGISTERED-KEEP` | Observability Team | Opt-in Sentry middleware initializer when `SENTRY_DSN` configured |
| `core/metrics.py:157` | `set_app_info` | **`CONNECTED`** | Observability Team | Wired into `core/bootstrap.py:lifespan()` startup in C-02 |
| `core/metrics.py:311` | `track_execution_duration` | `REGISTERED-KEEP` | Observability Team | Reusable Prometheus execution-timer decorator |
| `core/metrics.py:379` | `observe_memory` | `REGISTERED-KEEP` | Observability Team | Reusable RSS memory gauge reporter |
| `core/metrics.py:384` | `set_cache_entries` | **`CONNECTED`** | Observability / Cache | Wired into `api/semantic_cache.py:_sync_cache_metric()` in C-02 |
| `core/metrics.py:389` | `record_validation_failure` | **`CONNECTED`** | Observability / AI | Wired into `api/chat_stream.py:_chat_event_stream()` in C-02 |
| `core/redis_state.py:101` | `close_redis_state_client` | `REGISTERED-KEEP` | Cache / Infra | Graceful Redis state client teardown |
| `core/redis_state.py:325` | `save_workflow_state` | `REGISTERED-KEEP` | Orchestrator / Infra | Distributed workflow state checkpoint writer |
| `core/redis_state.py:359` | `load_workflow_state` | `REGISTERED-KEEP` | Orchestrator / Infra | Distributed workflow state checkpoint reader |
| `core/redis_state.py:384` | `delete_workflow_state` | `REGISTERED-KEEP` | Orchestrator / Infra | Distributed workflow state checkpoint cleaner |
| `core/retry.py:38` | `network_retry` | `REGISTERED-KEEP` | Platform Core | `# REGISTERED-IDLE:` Tenacity sync network retry decorator library |
| `core/retry.py:65` | `async_network_retry` | `REGISTERED-KEEP` | Platform Core | `# REGISTERED-IDLE:` Tenacity async network retry decorator library |
| `core/retry.py:91` | `conditional_retry` | `REGISTERED-KEEP` | Platform Core | `# REGISTERED-IDLE:` Tenacity result-predicate retry decorator |
| `core/retry.py:110` | `skill_retry` | `REGISTERED-KEEP` | Platform Core | `# REGISTERED-IDLE:` Fixed-delay skill-loading retry decorator |
| `core/retry.py:132` | `bounded_retry` | `REGISTERED-KEEP` | Platform Core | `# REGISTERED-IDLE:` Delay-capped retry decorator |
| `core/security_logging.py:254` | `configure_log_rotation` | `REGISTERED-KEEP` | Security / Ops | Size-based rotating file logger configurator for on-prem deployments |
| `core/security_logging.py:271` | `configure_timed_rotation` | `REGISTERED-KEEP` | Security / Ops | Time-based rotating file logger configurator |
| `core/tracing.py:263` | `create_span` | **`CONNECTED`** | Observability Team | Wired into `services/study_executor.py:execute_native()` under Directive v2.0 `C-02` |
| `core/tracing.py:354` | `extract_context` | `REGISTERED-KEEP` | Observability Team | `# REGISTERED-IDLE:` W3C traceparent context extractor |
| `core/tracing.py:359` | `inject_traceparent` | `REGISTERED-KEEP` | Observability Team | `# REGISTERED-IDLE:` W3C traceparent context injector |
| `core/tracing.py:409` | `get_current_trace_id` | `REGISTERED-KEEP` | Observability Team | `# REGISTERED-IDLE:` Active OTel trace ID accessor |
| `core/tracing.py:417` | `record_canonical_execution_attributes` | **`CONNECTED`** | Observability Team | Wired into `services/study_executor.py:execute_native()` under Directive v2.0 `C-02` |
| `core/tracing.py:541` | `log_canonical_execution` | `REGISTERED-KEEP` | Observability Team | `# REGISTERED-IDLE:` Structured canonical execution logger |
| `core/units.py:404` | `normalize_angle` | `REGISTERED-KEEP` | Physics / Engine | Pint-backed degree/radian normalizer utility |
| `core/units.py:422` | `awg_to_mm2` | **`CONNECTED`** | Cable Sizing / Units | Wired into `agents/cable_sizing_agent.py:execute()` in C-02 |
| `core/units.py:428` | `mm2_to_nearest_awg` | **`CONNECTED`** | Cable Sizing / Units | Wired into `agents/cable_sizing_agent.py:recommend_cable()` in C-02 |
| `core/units.py:437` | `ft_to_m` | `REGISTERED-KEEP` | Physics / Units | Imperial-to-SI cable/line length converter utility |
| `core/units.py:442` | `m_to_ft` | `REGISTERED-KEEP` | Physics / Units | SI-to-Imperial length converter utility |

### D. `services/`, `security/` & `integrations/`

| Source (`file:line`) | Symbol | Classification | Owner | Rationale |
|---|---|---|---|---|
| `services/agent_safety.py:33` | `verify_audit_chain` | `REGISTERED-KEEP` | Security / Safety | Audit hash-chain integrity verifier re-exported for Ops |
| `services/agent_safety.py:38` | `get_siem_health` | `REGISTERED-KEEP` | Security / SIEM | SIEM forwarder health inspection wrapper |
| `services/email_service.py:240` | `send_email_verification` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Verification link dispatcher via Resend |
| `services/email_service.py:266` | `send_login_alert` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Security login alert email template dispatcher |
| `services/email_service.py:307` | `send_account_lockout` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Brute-force lockout alert email dispatcher |
| `services/email_service.py:381` | `send_study_complete_email` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Long-running study completion notification |
| `services/email_service.py:421` | `send_study_failed_email` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Long-running study failure notification |
| `services/email_service.py:459` | `send_role_change_email` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` RBAC privilege change audit notification |
| `services/email_service.py:530` | `send_critical_alert` | `REGISTERED-KEEP` | Identity / Comms | `# REGISTERED-IDLE:` Critical incident email escalation |
| `services/execution_orchestrator.py:276` | `set_execution_state_store` | `REGISTERED-KEEP` | Orchestrator Team | DI state-store setter for execution orchestrator tests/deployments |
| `services/execution_request.py:395` | `is_authoritative_production_result` | `REGISTERED-KEEP` | Engine Governance | Truthfulness gate predicate validating authoritative vs scaffold output |
| `services/provider_probe.py:286` | `invalidate_probe_cache` | `REGISTERED-KEEP` | LLM Infra | Probe cache invalidator when provider config changes |
| `services/provider_probe.py:1044` | `probe_message_is_honest` | `REGISTERED-KEEP` | LLM Infra / QA | Sanity guard ensuring provider errors are non-misleading |
| `security/abac.py:74` | `method_to_canonical_action` | `REGISTERED-KEEP` | Platform Security | HTTP method -> ABAC action canonicalizer tested in `test_abac.py` |
| `security/secrets_manager.py:807` | `get_secrets_manager` | `REGISTERED-KEEP` | Platform Security | Encrypted secrets manager singleton accessor |
| `security/security_framework.py:888` | `get_rate_limiter` | `REGISTERED-KEEP` | Platform Security | Security framework rate-limiter singleton accessor |
| `security/ssrf_guard.py:283` | `get_ssrf_guard` | `REGISTERED-KEEP` | Platform Security | Outbound SSRF validator singleton accessor |
| `integrations/__init__.py:285` | `health_check_all` | **`CONNECTED`** | Observability / API | Wired into `api/health.py:platform_info()` in C-02 |
| `integrations/__init__.py:362` | `aclose_all` | **`CONNECTED`** | Platform Infra | Wired into `core/bootstrap.py:lifespan()` shutdown in C-02 |
| `integrations/gemini_vision.py:250` | `encode_screenshot_base64` | `REGISTERED-KEEP` | CUA / Vision | Pure utility converting screenshot bytes for Gemini Vision API |
| `integrations/langfuse_llm.py:716` | `get_untraced_llm_call_count` | **`CONNECTED`** | Observability / AI | Wired into `api/health.py:platform_info()` in C-02 |
| `integrations/neo4j_integration.py:171` | `get_neo4j_db` | `REGISTERED-KEEP` | Knowledge Graph | Lazy Neo4j driver accessor when graph DB is enabled |
| `integrations/neo4j_integration.py:270` | `get_neo4j_db_helper` | `REGISTERED-KEEP` | Knowledge Graph | Async/sync Neo4j helper factory |
| `integrations/notion_client.py:345` | `is_configured` | `REGISTERED-KEEP` | Integrations | Notion token configuration check predicate |
| `integrations/provider_policy.py:371` | `iter_policy_providers` | `REGISTERED-KEEP` | LLM Policy | Ordered provider-policy iterator helper |
| `integrations/provider_policy.py:406` | `provider_probe` | `REGISTERED-KEEP` | LLM Policy | Policy-level provider probe wrapper |
| `integrations/provider_policy.py:450` | `provider_user_supplied` | `REGISTERED-KEEP` | LLM Policy / BYOK | BYOK vs hosted provider origin classifier |
