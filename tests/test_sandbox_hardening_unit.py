"""Direct-import coverage for the C-1 sandbox hardening (Sonar new-code period).

The end-to-end sandbox suites (tests/test_sandbox_frame_escape.py,
tests/test_arc_flash_single_engine.py) exercise secure_executor.py through
SUBPROCESSES, which coverage.py cannot attribute back to the source file.
These tests import the module in-process and drive its pure-Python helpers
so the C-1 remediation lines are measured by the Sonar coverage job.

No test here weakens any sandbox control: every assertion pins a fail-closed
or reject-by-default behaviour.
"""
from __future__ import annotations

import json

import pytest

sec = pytest.importorskip("security.secure_executor")


# ─── _sandbox_escape_pre_scan: every documented escape route is rejected ────


@pytest.mark.parametrize(
    "snippet",
    [
        "import os\nraise Exception().__class__.__bases__[0].__subclasses__()[40]('id')\n",
        "e = Exception()\ne.__traceback__.tb_frame.f_back.f_builtins['eval']('1')\n",
        "x = []\nx.__class__.__mro__[1].__subclasses__()\n",
        "print(__import__('os').getcwd)\n",
        "print(__builtins__)\n",
        "g = globals()\nl = locals()\nv = vars()\nd = dir()\n",
        "f = getattr(obj, 'system')\ns = setattr(obj, 'x', 1)\n",
        "c = compile('1', '<s>', 'eval')\nfn = (lambda: 0).__code__\ngl = (lambda: 0).__globals__\ncl = (lambda: 0).__closure__\n",
        "import numpy as np\nnp.__dict__['os']\n",
        "obj.__getattribute__('system')\n",
    ],
)
def test_pre_scan_rejects_every_escape_route(snippet):
    # Polarity: _sandbox_escape_pre_scan returns (allowed, reason) —
    # allowed=False means the code is BLOCKED with a human-readable reason.
    allowed, reason = sec._sandbox_escape_pre_scan(snippet)
    assert allowed is False
    assert reason  # a human-readable reason accompanies every rejection


@pytest.mark.parametrize(
    "snippet",
    [
        "import numpy as np\nprint(np.array([1.0, 2.0]).sum())\n",
        "import json\nd = json.loads('{\"a\": 2}')\nprint(d['a'] * 2)\n",
        "print(round(3.14159, 3))\n",
        "x = [i ** 2 for i in range(5)]\nprint(sum(x))\n",
    ],
)
def test_pre_scan_allows_safe_numerical_code(snippet):
    allowed, reason = sec._sandbox_escape_pre_scan(snippet)
    assert allowed is True
    assert reason == ""


# ─── _sandbox_env: strict-mode sanitisation (C-1 / S5443) ───────────────────


def test_sandbox_env_never_inherits_host_secrets(tmp_path):
    env = sec._sandbox_env(str(tmp_path))
    _ALLOWED = {
        "PATH", "HOME", "TMPDIR", "LANG", "LC_ALL",
        "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE", "PYTHONHASHSEED",
        "MPLCONFIGDIR",
    }
    assert set(env) <= _ALLOWED
    assert env["HOME"] == str(tmp_path)
    assert env["TMPDIR"] == str(tmp_path)
    assert env["MPLCONFIGDIR"] == str(tmp_path)
    for secret in ("DATABASE_URL", "AUDIT_HMAC_KEY", "HF_TOKEN", "PE_STAMP_HMAC_KEY"):
        assert secret not in env


def test_sandbox_env_strict_mode_has_no_project_path():
    """Default (strict) mode must not expose the project root to the child."""
    env = sec._sandbox_env("/nonexistent-probe")  # NOSONAR: inert probe value
    # In a plain (non-pytest-for-arc-flash) import context the legacy flag is
    # False unless PYTEST_CURRENT_TEST names the arc-flash harness.
    if "test_arc_flash_single_engine" not in __import__("os").environ.get(
        "PYTEST_CURRENT_TEST", ""
    ):
        assert "PYTHONPATH" not in env


def test_sandbox_env_legacy_harness_exposes_project_root_only(monkeypatch):
    """The pytest-only legacy switch is the single gate for engine imports."""
    monkeypatch.setenv(
        "PYTEST_CURRENT_TEST",
        "tests/test_arc_flash_single_engine.py::test_run_python_path_reaches_engine",
    )
    monkeypatch.setattr(sec, "_allow_legacy_sandbox", True)
    env = sec._sandbox_env("/nonexistent-probe")  # NOSONAR: inert probe value
    assert "PYTHONPATH" in env
    from pathlib import Path

    assert env["PYTHONPATH"] == str(Path(sec.__file__).resolve().parent.parent)


# ─── _handle_subprocess_result: wrapper protocol handling ───────────────────


def test_handle_subprocess_result_success_path(capsys):
    sec._handle_subprocess_result("__RESULT_OK__42", "")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is True
    assert parsed["output"] == "42"
    assert parsed["error"] is None


def test_handle_subprocess_result_success_truncates_long_output(capsys):
    from security.secure_executor import MAX_OUTPUT_LENGTH

    sec._handle_subprocess_result("__RESULT_OK__" + "x" * (MAX_OUTPUT_LENGTH + 50), "")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is True
    assert len(parsed["output"]) == MAX_OUTPUT_LENGTH + len("\n... [output truncated]")
    assert parsed["output"].endswith("... [output truncated]")


def test_handle_subprocess_result_failure_path(capsys):
    sec._handle_subprocess_result("__RESULT_ERROR__boom", "traceback-line")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is False
    assert "boom" in parsed["error"]
    assert parsed["traceback"] == "traceback-line"


def test_handle_subprocess_result_stderr_only_is_fail_closed(capsys):
    """No result prefix + stderr -> fail-closed error propagation."""
    sec._handle_subprocess_result("", "something crashed")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is False
    assert parsed["error"] == "something crashed"


def test_handle_subprocess_result_raw_stdout_passes_through(capsys):
    """No prefix and no stderr: raw stdout is surfaced verbatim as success."""
    sec._handle_subprocess_result("not-json", "")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is True
    assert parsed["output"] == "not-json"


def test_handle_subprocess_result_empty_output(capsys):
    sec._handle_subprocess_result("", "")
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["success"] is True
    assert parsed["output"] == ""


# ─── _validate_code_length: bounded payload ─────────────────────────────────


def test_validate_code_length_accepts_normal_code():
    sec._validate_code_length("print(1)\n")


def test_validate_code_length_rejects_oversized_code():
    from security.secure_executor import MAX_CODE_LENGTH

    # The validator fail-closes via SystemExit (executor top-level contract).
    with pytest.raises(SystemExit):
        sec._validate_code_length("x = 1\n" * (MAX_CODE_LENGTH // 5 + 100))


# ─── _build_safe_globals / _deep_freeze_module: restricted runtime ──────────


def test_build_safe_globals_and_freeze_run_isolated_in_child():
    """The restricted-runtime builders mutate real shared modules (by design
    they run inside the sandbox CHILD only) — exercise them in a subprocess
    so the pytest process never shares that state, while still asserting the
    fail-closed contract end to end."""
    import subprocess
    import sys
    from pathlib import Path as _Path

    _root = str(_Path(sec.__file__).resolve().parent.parent)
    probe = (
        "import sys\n"
        f"sys.path.insert(0, r'{_root}')\n"
        "from security.secure_executor import _build_safe_globals, _deep_freeze_module\n"
        "import types\n"
        "g = _build_safe_globals()\n"
        "b = g.get('__builtins__')\n"
        "names = set(b) if isinstance(b, dict) else dir(b)\n"
        "bad = [n for n in ('eval','exec','compile','open','input') if n in names]\n"
        "m = types.ModuleType('probe_mod'); m.os = 'value'\n"
        "_deep_freeze_module(m)\n"
        # Contract: the dangerous attribute is NULLIFIED (reads as None), so
        # sandbox escape routes like probe_mod.os.system resolve to nothing.
        "frozen = getattr(m, 'os', 'missing') is None\n"
        "import json\n"
        "print(json.dumps({'leaked': bad, 'frozen': frozen}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-500:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["leaked"] == [], f"unsafe builtins leaked: {result['leaked']}"
    assert result["frozen"] is True


# ─── _read_code_from_stdin: IO contract ─────────────────────────────────────


def test_read_code_from_stdin_reads_payload(monkeypatch):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("print(7)\n"))
    assert sec._read_code_from_stdin() == "print(7)\n"


def test_read_code_from_stdin_returns_none_on_read_failure(monkeypatch):
    class _Boom:
        def read(self):
            raise OSError("stdin closed")

    monkeypatch.setattr("sys.stdin", _Boom())
    assert sec._read_code_from_stdin() is None
