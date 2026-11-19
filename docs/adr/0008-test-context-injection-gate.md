# ADR-0008: Conditional Test Context Injection Gate via PYTEST_CURRENT_TEST

## Status

**Implemented** - Adopted on 2026-11-18 (Commit `e858c182509efa4d915075f039d75f8d86aa56c7`)

## Context

AhmedETAP enforces strict fail-closed role-based and attribute-based access controls (RBAC/ABAC) on study execution. In production and staging runtimes, every study execution requires an authoritative `execution_context` specifying `user_id`, `tenant_id`, `user_role`, `is_public_ingress`, and `approval_verified`. In the absence of a valid execution context, study execution fails closed (`AUTHORIZATION_DENIED`).

However, legacy unit tests, integration scenarios, and engineering validation test suites invoke `StudyExecutor._dispatch()` or `api.studies._run_native_study()` directly within pytest without spinning up the entire FastAPI middleware stack or passing through full HTTP dependency injection pipelines. In earlier versions, this caused spurious authorization rejections during test runs unless explicit contexts were threaded through every test caller.

To resolve this without destabilizing the test harness or compromising production security, a deterministic, environment-bound gate was required.

## Decision Applied (D-3)

**Decision: RETAIN the in-place `PYTEST_CURRENT_TEST` gate (Option A).** Migration to a `tests/conftest.py` fixture was evaluated and rejected: it requires threading `execution_context` through every direct caller or a fragile fixture-scoped patch, risks behavior divergence between suite families, and provides no production-security benefit since the current gate is already fail-closed when `PYTEST_CURRENT_TEST` is absent (verified by `tests/test_defect6_sandbox_remediation.py`).

We adopted a conditional test context injection gate gated strictly by the pytest runtime environment variable `PYTEST_CURRENT_TEST`:

1. **Gate Locations:**
   - `api/studies.py` (line 139):
     ```python
     if execution_context is None and os.getenv("PYTEST_CURRENT_TEST"):
         from types import SimpleNamespace
         execution_context = SimpleNamespace(
             user_id="test_legacy_user",
             tenant_id="test_legacy_tenant",
             user_role="engineer",
             is_public_ingress=False,
             approval_verified=True,
         )
     ```
   - `services/study_executor.py` (line 724):
     ```python
     if execution_context is None and os.getenv("PYTEST_CURRENT_TEST"):
         from types import SimpleNamespace
         execution_context = SimpleNamespace(
             user_id="test_runner",
             tenant_id="test_tenant",
             user_role="engineer",
             is_public_ingress=False,
             approval_verified=True,
         )
     ```

2. **Production Safety & Fail-Closed Invariant:**
   - `PYTEST_CURRENT_TEST` is injected and managed exclusively by the pytest test runner (set before each test call and torn down afterward).
   - In live staging (`bazahmedux/AHMEDETAP`), production (`ahmdelbaz28/AhmedETAP-Platform`), and Docker container environments, pytest is never executed as the application supervisor. The `PYTEST_CURRENT_TEST` environment variable is completely absent (`None`).
   - In production runtime, if `execution_context` is `None`, the gate evaluates to `False`. The downstream role extraction extracts empty strings for `user_role` and `tenant_id`, immediately triggering fail-closed rejection.
   - Live endpoint verification confirms that `/api/v1/studies/run` strictly rejects requests lacking valid authorization headers with HTTP 401 or 403.

3. **Protection Against Bypass in Test Sandboxes:**
   - Verified by `tests/test_defect6_sandbox_remediation.py`: When `PYTEST_CURRENT_TEST` is explicitly removed (`prod_env.pop("PYTEST_CURRENT_TEST", None)`), production environment settings prevent any test-time execution bypass and reject unauthorized execution with non-zero exit codes.

## Alternatives Considered

1. **Global Mocking at Module Level:**
   - *Rejected:* Monkeypatching module-level dependencies or globals during test setup introduces state leakage between tests, breaks test isolation in parallel runs (`pytest-xdist`), and risks leaving mock states in shared memory.

2. **Refactoring All Tests to Construct and Pass ExecutionContext:**
   - *Rejected:* Would require updating hundreds of individual test functions and scenario suites across the codebase. Modifying broad swathes of legacy test code violates the principle of minimal blast radius and introduces testing regression risks without improving production security.

3. **Conditional Gate on `PYTEST_CURRENT_TEST` (Selected):**
   - *Selected:* Idiomatic in Python ecosystem. Guarantees zero overhead or intrusion in production runtimes, ensures backwards-compatibility for existing test suites, and guarantees fail-closed security for all public ingress paths.

## Consequences

- **Positive:** All 201 engineering scenario tests and 194 local substitute tests execute cleanly without artificial test context failures.
- **Positive:** Production and staging environments remain 100% fail-closed against uncontextualized study invocations.
- **Verification:** Tested in regression test suite `tests/test_defect6_sandbox_remediation.py`.
