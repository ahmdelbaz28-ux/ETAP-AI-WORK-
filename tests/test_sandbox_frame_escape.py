"""
C-1 regression tests: frame-introspection sandbox escape.

Vulnerability (security audit 2026-12, C-1, critical):
    The run_python sandbox (security/secure_executor.py) validated code with
    regex + AST checks that blocked __import__/eval/exec/__builtins__ but NOT
    frame introspection. Payload:

        try:
            raise ValueError("x")
        except Exception as e:
            b = e.__traceback__.tb_frame.f_back.f_builtins
            imp = b["__import__"]
            os_mod = imp("os")
            print("ESCAPE_OK", list(os_mod.environ.keys()))

    reached the wrapper module frame, whose f_builtins is the REAL builtins
    dict -> arbitrary code execution with the API host process privileges and
    environment (BYOK keys, DATABASE_URL, ...).

Fix layers tested here:
    1. AST validation (security/security_framework.py InputValidator,
       sandbox_mode=True) rejects dunder / frame attribute access.
    2. Regex pre-scan (security/secure_executor.py
       _sandbox_escape_pre_scan) rejects traceback/frame introspection.
    3. End-to-end: secure_executor subprocess blocks the payload and never
       executes it (no ESCAPE_OK marker in output).
    4. Safe scientific code still passes (no over-blocking).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SECURE_EXECUTOR = PROJECT_ROOT / "security" / "secure_executor.py"
ENV = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}

FRAME_ESCAPE_PAYLOAD = (
    # PROVEN C-1 exploit (executed successfully against the pre-fix sandbox):
    # the wrapper module frame (f_back of the exec'd user frame) has REAL
    # globals containing the genuine `sys` module -> os.system. Subscript
    # style avoids literal `__import__`/`exec(`/`os.` tokens (bypasses the
    # legacy regex gate); the SPECIFIC exception type avoids the FM-01
    # AI-guard broad-catch rule; the only dunder needed is `__traceback__`,
    # which the legacy gates do NOT ban.
    "try:\n"
    "    raise ValueError('boom')\n"
    "except ValueError as e:\n"
    "    g = e.__traceback__.tb_frame.f_back.f_globals\n"
    "    os_mod = g['sys'].modules['os']\n"
    "    os_mod.system('echo ESCAPE_OK_RCE_PROVEN')\n"
)


def _run_executor(code: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = {**ENV, **(extra_env or {})}
    return subprocess.run(
        [sys.executable, str(SECURE_EXECUTOR)],
        input=code,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(PROJECT_ROOT),
        env=env,
    )


def test_validator_rejects_frame_introspection_in_sandbox_mode():
    """AST layer: sandbox_mode must reject __traceback__/tb_frame/f_back/f_builtins."""
    from security.security_framework import InputValidator

    validator = InputValidator()
    assert not validator.validate_python_code(FRAME_ESCAPE_PAYLOAD, sandbox_mode=True), (
        "Frame introspection escape payload must be rejected in sandbox mode"
    )
    # Each individual frame attribute must be rejected too
    for attr in (
        "__traceback__",
        "tb_frame",
        "tb_next",
        "f_back",
        "f_builtins",
        "f_globals",
        "f_locals",
        "f_code",
        "gi_frame",
        "cr_frame",
    ):
        code = f"x = obj.{attr}\n"
        assert not validator.validate_python_code(code, sandbox_mode=True), (
            f"sandbox_mode must reject attribute access: {attr}"
        )


def test_validator_rejects_dunder_access_in_sandbox_mode():
    """AST layer: arbitrary dunder attribute access is banned in sandbox mode."""
    from security.security_framework import InputValidator

    validator = InputValidator()
    for code in (
        "c = 'x'.__class__\n",
        "b = obj.__dict__\n",
        "s = cls.__subclasses__()\n",
        "g = fn.__globals__\n",
        "m = obj.__mro__\n",
    ):
        assert not validator.validate_python_code(code, sandbox_mode=True), (
            f"sandbox_mode must reject dunder access in: {code!r}"
        )


def test_validator_rejects_introspection_builtins_in_sandbox_mode():
    """AST layer: getattr/vars/globals/... calls are banned in sandbox mode."""
    from security.security_framework import InputValidator

    validator = InputValidator()
    for code in (
        "v = getattr(obj, '__dict__')\n",
        "g = globals()\n",
        "l = locals()\n",
        "d = vars(obj)\n",
        "s = setattr(obj, 'x', 1)\n",
    ):
        assert not validator.validate_python_code(code, sandbox_mode=True), (
            f"sandbox_mode must reject introspection call in: {code!r}"
        )


def test_prescan_rejects_frame_introspection():
    """Regex layer: _sandbox_escape_pre_scan must flag frame introspection."""
    from security.secure_executor import _sandbox_escape_pre_scan

    safe, reason = _sandbox_escape_pre_scan(FRAME_ESCAPE_PAYLOAD)
    assert not safe, "Pre-scan must reject the frame escape payload"
    assert "Sandbox escape pattern detected" in reason or reason


def test_executor_blocks_traceback_escape_end_to_end():
    """End-to-end: the executor must block the payload (no ESCAPE_OK output)."""
    proc = _run_executor(FRAME_ESCAPE_PAYLOAD)
    combined = (proc.stdout or "") + (proc.stderr or "")
    assert "ESCAPE_OK" not in combined, (
        "Sandbox escape payload EXECUTED — C-1 is not fixed!"
    )
    if proc.stdout.strip():
        try:
            wrapper = json.loads(proc.stdout.strip().splitlines()[0])
        except (json.JSONDecodeError, IndexError):
            wrapper = {}
        assert wrapper.get("success") is not True, (
            "Executor reported success for an escape payload"
        )


def test_executor_blocks_alternate_escape_routes():
    """Other frame routes (f_globals / f_code / __context__) are blocked too."""
    from security.secure_executor import _sandbox_escape_pre_scan
    from security.security_framework import InputValidator

    variants = [
        # f_globals route: wrapper frame globals contain the REAL __import__
        (
            "try:\n"
            "    raise ValueError('x')\n"
            "except Exception as e:\n"
            "    g = e.__traceback__.tb_frame.f_back.f_globals\n"
            "    imp = g['__import__']\n"
            "    os_mod = imp('os')\n"
            "    print('ESCAPE_OK')\n"
        ),
        # __context__ route
        (
            "try:\n"
            "    raise ValueError('x')\n"
            "except Exception as e:\n"
            "    f = e.__context__.__traceback__.tb_frame\n"
            "    print(f)\n"
        ),
        # __reduce__/__reduce_ex__ route to object model
        (
            "try:\n"
            "    raise ValueError('x')\n"
            "except Exception as e:\n"
            "    print(e.__reduce_ex__)\n"
        ),
    ]
    validator = InputValidator()
    for code in variants:
        safe, _ = _sandbox_escape_pre_scan(code)
        assert not safe, f"Pre-scan missed variant: {code[:60]!r}"
        assert not validator.validate_python_code(code, sandbox_mode=True), (
            f"AST validator missed variant: {code[:60]!r}"
        )


def test_safe_scientific_code_still_passes():
    """No over-blocking: legitimate advisory math/scientific code still runs."""
    code = (
        "import math\n"
        "import numpy as np\n"
        "import json\n"
        "val = math.sqrt(144) * float(np.sum([1, 2, 3]))\n"
        "print(json.dumps({'result': val}))\n"
    )
    proc = _run_executor(code)
    assert proc.returncode == 0
    wrapper = json.loads(proc.stdout.strip())
    assert wrapper.get("success") is True
    data = json.loads(wrapper["output"])
    assert data["result"] == 72.0


def test_sandbox_child_env_is_sanitized():
    """The sandbox subprocess env builder must never carry host secrets.

    The executor passes env=_sandbox_env(home) to subprocess.run, so verifying
    the builder directly is the deterministic end-to-end proof: any env var
    present in the host (secrets included) that is not on the explicit
    allowlist must be absent from the child environment. HOME/TMPDIR/
    MPLCONFIGDIR point at the per-run private scratch dir (S5443), and the
    project-root PYTHONPATH is exposed ONLY in the pytest legacy-sandbox
    harness — never in this strict/default mode.
    """
    import tempfile as _tempfile

    from security.secure_executor import _sandbox_env

    _SANDBOX_ENV_ALLOWLIST = {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONNOUSERSITE",
        "PYTHONHASHSEED",
        "MPLCONFIGDIR",
    }
    private_home = _tempfile.mkdtemp(prefix="etap_probe_home_")
    sandbox_env = _sandbox_env(private_home)
    # Nothing outside the explicit allowlist may leak through
    assert set(sandbox_env.keys()) <= _SANDBOX_ENV_ALLOWLIST, (
        f"Sandbox env contains non-allowlisted keys: "
        f"{set(sandbox_env.keys()) - _SANDBOX_ENV_ALLOWLIST}"
    )
    # Strict/default mode: the project root must NOT be importable via env
    assert "PYTHONPATH" not in sandbox_env, (
        "Strict-mode sandbox env must not expose the project root via PYTHONPATH"
    )
    # HOME/TMPDIR must be the private per-run dir, not a shared public one
    assert sandbox_env["HOME"] == private_home and sandbox_env["TMPDIR"] == private_home
    # Host secret-named vars must not appear, whatever their value
    for secret_name in (
        "ETAP_SECRET_TEST_DB_URL",
        "ETAP_SECRET_BYOK_KEY",
        "DATABASE_URL",
        "AUDIT_HMAC_KEY",
        "HF_TOKEN",
    ):
        assert secret_name not in sandbox_env, (
            f"Sandbox env leaked host secret var: {secret_name}"
        )


@pytest.mark.parametrize(
    "code",
    [
        "import numpy as np\nprint(np.array([1, 2, 3]).sum())\n",
        "import json\nd = json.loads('{\"a\": 1}')\nprint(d['a'])\n",
        "x = [i ** 2 for i in range(10)]\nprint(sum(x))\n",
        "print(round(3.14159, 3))\n",
    ],
)
def test_safe_code_variants_still_pass(code):
    from security.security_framework import InputValidator

    validator = InputValidator()
    assert validator.validate_python_code(code, sandbox_mode=True), (
        f"Legitimate sandbox code rejected: {code!r}"
    )
