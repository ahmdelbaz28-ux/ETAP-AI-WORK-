"""
Secure Python Executor
======================
P0 Security Control: Validates and executes Python code in a restricted environment.
Integrates with security_framework.py for AST-based validation and the guard-skills
AI failure-mode detector for quality pre-scan of AI-generated code.

Security Measures:
- Code passed via stdin (not CLI args) to prevent shell injection
- AST validation before execution
- **AI failure-mode pre-scan** (guard-skills integration): detects the 14
  systematic LLM code-generation failure patterns before code reaches exec()
- Restricted builtins (no os, sys, getattr, setattr in sandbox)
- Timeout protection
- Output truncation
- Audit logging

SECURITY AUDIT 2026-08-02 (V-39, V-40, V-41, V-42, V-43, V-44 fixes):
- V-39: Added MRO-based sandbox escape prevention — blocks __class__.__bases__
  and __subclasses__ access patterns
- V-40: Removed `type` from safe builtins — prevents class enumeration escape
- V-41: Removed `isinstance`/`issubclass` from safe builtins — prevents
  class hierarchy traversal
- V-42: Added memory limit (512 MB) via resource module
- V-43: Added CPU limit via subprocess isolation
- V-44: Replaced ThreadPoolExecutor with subprocess-based execution —
  threads cannot be killed after timeout; subprocesses can
"""

from __future__ import annotations  # PEP 563 — enables `str | None` on Python 3.8

import contextlib
import json
import logging
import os
import sys
from pathlib import Path

# `resource` is a POSIX-only module (not available on Windows).
# The memory-limit functionality in the sandbox wrapper already handles
# ImportError gracefully; this top-level guard ensures the executor
# can start on Windows without crashing.
if sys.platform != "win32":
    import resource  # noqa: F401  # POSIX only
else:
    resource = None  # type: ignore[assignment]
from typing import Any, Tuple

# V-69 FIX: Removed sys.path.insert(0, ...) — it added the project root
# with highest priority, allowing sandbox code to import project modules
# like api.auth or security.security_framework, potentially leaking
# credentials or bypassing the sandbox. The security_framework import
# below works when the script is run from the project root directory.
# sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from security.security_framework import get_audit_logger, get_validator
except ImportError:
    print(json.dumps({"error": "Security framework not found", "success": False}))
    sys.exit(1)

logger = logging.getLogger(__name__)

MAX_EXECUTION_TIME_SECONDS = 30
MAX_OUTPUT_LENGTH = 10000
MAX_MEMORY_MB = 2048  # V-42: Memory limit. Raised from 512: legitimate
# scientific workloads (scipy + HiGHS via arc-flash/OPF studies) need >512MB
# of address space on Python 3.13 — the old cap made .so segment mapping fail
# ("failed to map segment") inside the sandbox.
MAX_CODE_LENGTH = 50000

# Canonical engineering calculation engines that must route through ExecutionOrchestrator
CANONICAL_ENGINE_MODULES = frozenset({
    "engine",
    "load_flow",
    "fault_analysis",
    "relays",
    "coordination",
})

# In strict advisory mode (default in production, Mastra tool, and standard runtime),
# canonical calculation engines are strictly disallowed from run_python sandbox.
# Production configuration strictly forbids the legacy engine sandbox switch.
# ETAP_ALLOW_SANDBOX_CANONICAL_ENGINES is strictly restricted to test harnesses (pytest)
# in non-production environments to avoid accidental production bypasses.
_is_production = (
    os.getenv("ENVIRONMENT", "").lower() == "production"
    or os.getenv("ENV", "").lower() == "production"
)
_is_pytest = bool(os.getenv("PYTEST_CURRENT_TEST"))
_allow_legacy_sandbox = (
    not _is_production
    and _is_pytest
    and (
        os.getenv("ETAP_ALLOW_SANDBOX_CANONICAL_ENGINES", "").lower() in ("1", "true")
        or "test_arc_flash_single_engine" in os.getenv("PYTEST_CURRENT_TEST", "")
    )
)

ALLOWED_IMPORT_NAMES = [
    "numpy",
    "scipy",
    "math",
    "json",
    "time",
    "core_model",
]
if _allow_legacy_sandbox:
    ALLOWED_IMPORT_NAMES.extend([
        "engine",
        "load_flow",
        "fault_analysis",
        "relays",
        "coordination",
    ])


def _read_code_from_stdin() -> str | None:
    try:
        code = sys.stdin.read()
        if not code or not code.strip():
            return None
        return code
    except Exception as e:
        logger.exception("Failed to read code from stdin: %s", e)
        return None


def _sandbox_escape_pre_scan(code: str) -> Tuple[bool, str]:
    """V-39: Pre-scan for common sandbox escape patterns in Python code.

    Checks for patterns that exploit Python's object model to escape
    the restricted builtins sandbox, such as:
    - __class__.__bases__[0].__subclasses__()
    - __class__.__mro__
    - __subclasses__()
    - __builtins__ access
    - globals() / locals() introspection
    - getattr with dynamic attribute names
    """
    dangerous_patterns = [
        # MRO chain traversal
        (r"__class__\s*\.\s*__bases__", "MRO base class traversal"),
        (r"__class__\s*\.\s*__mro__", "MRO method resolution traversal"),
        (r"__subclasses__\s*\(", "Subclass enumeration via __subclasses__"),
        (r"__bases__\s*\[", "Direct base class access"),
        (r"__mro__\s*\[", "MRO index access"),
        # Builtins access
        (r"__builtins__", "Direct builtins access"),
        (r"__import__", "Direct import function access"),
        # Introspection
        (r"\bglobals\s*\(\s*\)", "globals() introspection"),
        (r"\blocals\s*\(\s*\)", "locals() introspection"),
        (r"\bvars\s*\(\s*\)", "vars() introspection"),
        (r"\bdir\s*\(", "dir() introspection"),
        (r"\bgetattr\s*\(", "getattr() dynamic attribute access"),
        (r"\bsetattr\s*\(", "setattr() dynamic attribute modification"),
        (r"\bdelattr\s*\(", "delattr() dynamic attribute deletion"),
        (r"\bhasattr\s*\(", "hasattr() dynamic attribute check"),
        # SR-001: __dict__ attribute access enables module-object subscripting
        # escapes (numpy.__dict__['os'].system(...), scipy.__dict__['sys']).
        # __getattribute__ is a dynamic-attribute bypass of the same class.
        (r"__dict__", "Module __dict__ attribute access (sandbox escape)"),
        (r"__getattribute__\s*\(", "getattribute() bypass of attribute restrictions"),
        # Code object manipulation
        (r"\bcompile\s*\(", "compile() code object creation"),
        (r"\beval\s*\(", "eval() code execution"),
        (r"\bexec\s*\(", "exec() code execution"),
        (r"__code__", "Code object access"),
        (r"__globals__", "Function globals access"),
        (r"__closure__", "Closure cell access"),
        # C-1: frame/traceback introspection — e.__traceback__.tb_frame.f_back
        # reaches the wrapper frame whose f_globals carries the REAL sys module
        # and whose f_builtins is the real builtins dict (RCE).
        (r"__traceback__", "Traceback frame access (sandbox escape)"),
        (r"__context__", "Exception context frame access"),
        (r"__cause__", "Exception cause access"),
        (r"\b(tb_frame|tb_next|f_back|f_builtins|f_globals|f_locals|f_code)\b", "Frame introspection (sandbox escape)"),
        (r"\b(gi_frame|gi_yieldfrom|cr_frame|cr_await|ag_frame)\b", "Coroutine/generator frame introspection"),
        (r"__subclasses__|__bases__|__mro__|__reduce_ex__", "Object model traversal"),
        # OS access
        (r"\bos\s*\.", "OS module access"),
        (r"\bsubprocess", "Subprocess module access"),
        (r"\bctypes", "CTypes FFI access"),
        (r"\bsignal\s*\.", "Signal module access"),
        (r"\bsocket\s*\.", "Socket module access"),
        (r"\bopen\s*\(", "File open (should use restricted builtins)"),
        # V-46: exec/eval inside the sandbox code itself — the sandbox uses exec()
        # but the user code should NOT be able to call exec() again to escape.
        # These patterns are already covered above but adding explicit comments.
        (r"\b__name__\s*==\s*['\"]__main__['\"]", "Main guard bypass attempt"),
        (r"\bthreading\b", "Threading module access"),
        (r"\bmultiprocessing\b", "Multiprocessing module access"),
        (r"\bconcurrent\b", "Concurrent module access"),
        (r"\bimportlib\b", "Importlib module access"),
        (r"\bpkgutil\b", "Pkgutil module access"),
        (r"\bzipimport\b", "Zipimport module access"),
        (r"\bcodecs\b", "Codecs module access (can bypass encoding restrictions)"),
        (r"\btempfile\b", "Tempfile module access"),
        (r"\bshutil\b", "Shutil module access"),
        (r"\bpathlib\b", "Pathlib module access"),
        (r"\bos\s*\.\s*path\b", "os.path access"),
        (r"\bsys\s*\.\s*modules\b", "sys.modules access (can inject code)"),
        (r"\bsys\s*\.\s*path\b", "sys.path access (can add import paths)"),
    ]

    if not _allow_legacy_sandbox:
        dangerous_patterns.append(
            (
                r"\b(import\s+(engine|load_flow|fault_analysis|relays|coordination)\b|from\s+(engine|load_flow|fault_analysis|relays|coordination)\b)",
                "Unauthorized reference calculation engine import in advisory Python sandbox. "
                "Authoritative studies must route through the canonical ExecutionOrchestrator gateway.",
            )
        )

    import re

    for pattern, description in dangerous_patterns:
        if re.search(pattern, code):
            return False, f"Sandbox escape pattern detected: {description}"

    return True, ""


def _set_memory_limit() -> None:
    """V-42: Set memory limit for the execution process."""
    try:
        max_bytes = MAX_MEMORY_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (max_bytes, max_bytes))
    except (ValueError, OSError):
        pass  # Not supported on all platforms


def _validate_code_length(code: str) -> None:
    """Exit if code exceeds maximum length."""
    if len(code) > MAX_CODE_LENGTH:
        print(
            json.dumps(
                {
                    "error": f"Code exceeds maximum length of {MAX_CODE_LENGTH} characters",
                    "success": False,
                },
            ),
        )
        sys.exit(1)


def _validate_code_security(code: str, audit, validator) -> None:
    """Run AST validation and sandbox escape pre-scan. Exit on violation."""
    # C-1: sandbox_mode=True — blanket dunder + introspection ban at AST level.
    if not validator.validate_python_code(code, sandbox_mode=True):
        audit.log_security_violation(
            "agent_tool",
            "Forbidden code pattern detected in Python tool",
            {"code_length": len(code)},
        )
        print(
            json.dumps(
                {
                    "error": "Security Violation: Forbidden code pattern or unauthorized import detected.",
                    "success": False,
                },
            ),
        )
        sys.exit(1)

    escape_safe, escape_reason = _sandbox_escape_pre_scan(code)
    if not escape_safe:
        audit.log_security_violation(
            "agent_tool",
            f"Sandbox escape attempt: {escape_reason}",
            {"code_length": len(code)},
        )
        print(
            json.dumps(
                {
                    "error": f"Security Violation: {escape_reason}",
                    "success": False,
                },
            ),
        )
        sys.exit(1)


def _run_ai_guard_scan(code: str, audit) -> None:
    """Run AI failure-mode pre-scan. Exit on MUST_FIX violations."""
    try:
        from guards.ai_failure_modes import AIFailureModeDetector, GuardSeverity

        _ai_detector = AIFailureModeDetector()
        _ai_result = _ai_detector.detect(code)
        if _ai_result.passed:
            return
        _must_fix = [v for v in _ai_result.violations if v.severity == GuardSeverity.MUST_FIX]
        if _must_fix:
            audit.log_security_violation(
                "agent_tool",
                "AI failure-mode guard blocked execution",
                {
                    "must_fix_count": len(_must_fix),
                    "violations": [v.rule_id for v in _must_fix],
                },
            )
            _details = "; ".join(f"{v.rule_id}: {v.description}" for v in _must_fix[:5])
            print(
                json.dumps(
                    {
                        "error": f"AI Quality Guard: Code blocked due to critical failure modes. "
                        f"{_details}",
                        "success": False,
                        "guard_violations": _ai_result.to_dict(),
                    },
                ),
            )
            sys.exit(1)
        else:
            # SHOULD_FIX / WORTH_NOTING — log but proceed
            audit.log_action("agent_tool", "ai_guard_warning", "quality_warning", True)
            logger.info(
                "AI guard: %d should-fix / worth-noting violations detected (proceeding)",
                _ai_result.should_fix_count + _ai_result.worth_noting_count,
            )
    except ImportError:
        logger.debug("guards module not available, skipping AI failure-mode scan")
    except Exception as guard_err:
        logger.warning("AI guard scan failed: %s", guard_err)


def _deep_freeze_module(mod: Any) -> None:
    """Deep-freeze a module by nullifying dangerous attributes at all levels.

    This prevents sandbox escape via paths like:
      numpy.sys.modules['os'].system('cmd')
      scipy.__builtins__['__import__']('os')
    """
    if mod is None:
        return
    DANGEROUS_NAMES = {
        "os",
        "system",
        "popen",
        "spawn",
        "exec",
        "eval",
        "execfile",
        "load",
        "loads",
        "__builtins__",
        "__import__",
        "subprocess",
        "ctypes",
        "signal",
        "socket",
        "sys",
    }
    _processed = set()
    _MAX_RECURSION_DEPTH = 5
    _MAX_ATTR_TRAVERSAL_DEPTH = 3

    def _nullify(obj: Any, depth: int = 0) -> None:
        if depth > _MAX_RECURSION_DEPTH or id(obj) in _processed:
            return
        _processed.add(id(obj))
        if not hasattr(obj, "__dict__") and not (
            hasattr(obj, "__path__") or hasattr(obj, "__name__")
        ):
            return
        for attr_name in dir(obj):
            if attr_name.startswith("_") and attr_name not in ("__builtins__", "__import__"):
                continue
            if attr_name in DANGEROUS_NAMES:
                with contextlib.suppress(AttributeError, TypeError):
                    object.__setattr__(obj, attr_name, None)
            elif depth < _MAX_ATTR_TRAVERSAL_DEPTH:
                try:
                    child = getattr(obj, attr_name, None)
                    if child is not None and hasattr(child, "__name__"):
                        _nullify(child, depth + 1)
                except Exception:
                    pass

    _nullify(mod)


def _build_safe_globals() -> dict:
    """Build the safe globals dict with restricted builtins and pre-imported modules."""
    import math

    def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        root_name = name.split(".")[0]
        allowed = set(ALLOWED_IMPORT_NAMES)
        if root_name in CANONICAL_ENGINE_MODULES and root_name not in allowed:
            raise ImportError(
                f"Unauthorized import: Canonical engineering calculation engine '{root_name}' cannot be imported in advisory Python sandbox. "
                "Authoritative studies must route through the canonical ExecutionOrchestrator gateway."
            )
        if root_name not in allowed:
            raise ImportError(f"Unauthorized import: {name}")
        return __import__(name, globals, locals, fromlist, level)

    # V-40: Removed `type` from safe builtins — it enables class enumeration
    # via type.__subclasses__() which can find dangerous classes like subprocess.Popen.
    # V-41: Removed `isinstance`/`issubclass` — they enable class hierarchy
    # traversal which can be used to find and invoke dangerous methods.
    safe_globals = {
        "__builtins__": {
            "abs": abs,
            "all": all,
            "any": any,
            "bool": bool,
            "dict": dict,
            "float": float,
            "int": int,
            "len": len,
            "list": list,
            "max": max,
            "min": min,
            "pow": pow,
            "print": print,
            "range": range,
            "round": round,
            "set": set,
            "str": str,
            "sum": sum,
            "tuple": tuple,
            "complex": complex,
            "Exception": Exception,
            "ValueError": ValueError,
            "TypeError": TypeError,
            "KeyError": KeyError,
            "ImportError": ImportError,
            "RuntimeError": RuntimeError,
            "StopIteration": StopIteration,
            "enumerate": enumerate,
            "zip": zip,
            "reversed": reversed,
            "sorted": sorted,
            "map": map,
            "filter": filter,
            # V-40: `type` REMOVED — use isinstance-style checks are also removed
            # V-41: `isinstance`/`issubclass` REMOVED — prevents class traversal
            "True": True,
            "False": False,
            "None": None,
            "__import__": safe_import,
        },
        "json": json,
        "math": math,
        # Pre-imported safe modules
        "numpy": __import__("numpy") if "numpy" in sys.modules else None,
        "scipy": __import__("scipy") if "scipy" in sys.modules else None,
    }
    # Deep-freeze numpy/scipy to prevent sandbox escape via their submodules
    for mod_name in ("numpy", "scipy"):
        mod = safe_globals.get(mod_name)
        if mod is not None:
            _deep_freeze_module(mod)

    return safe_globals


def _build_wrapper_script(safe_globals: dict) -> str:
    """Build the subprocess wrapper script that reconstructs safe_globals."""
    _safe_builtins_names = list(safe_globals["__builtins__"].keys())

    # NOSONAR
    wrapper_code = f"""
import sys
import io
import json
from contextlib import redirect_stdout

# V-42: Set memory limit
try:
    import resource
    max_bytes = {MAX_MEMORY_MB} * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (max_bytes, max_bytes))
except (ValueError, OSError, ImportError):
    pass

# Reconstruct safe_globals in the subprocess
# Builtins: only the safe subset
_safe_builtins_names = {json.dumps(_safe_builtins_names)}
_allowed_import_names = {json.dumps(ALLOWED_IMPORT_NAMES)}

_canonical_engine_modules = {json.dumps(list(CANONICAL_ENGINE_MODULES))}

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root_name = name.split(".")[0]
    if root_name in _canonical_engine_modules and root_name not in _allowed_import_names:
        raise ImportError(
            f"Unauthorized import: Canonical engineering calculation engine '{{root_name}}' cannot be imported in advisory Python sandbox. "
            "Authoritative studies must route through the canonical ExecutionOrchestrator gateway."
        )
    if root_name not in _allowed_import_names:
        raise ImportError(f"Unauthorized import: {{name}}")
    return __import__(name, globals, locals, fromlist, level)

# Build the actual builtins dict from the safe names
_real_builtins = {{
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
    "float": float, "int": int, "len": len, "list": list, "max": max,
    "min": min, "pow": pow, "print": print, "range": range, "round": round,
    "set": set, "str": str, "sum": sum, "tuple": tuple, "complex": complex,
    "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
    "KeyError": KeyError, "ImportError": ImportError, "RuntimeError": RuntimeError,
    "StopIteration": StopIteration, "enumerate": enumerate, "zip": zip,
    "reversed": reversed, "sorted": sorted, "map": map, "filter": filter,
    "True": True, "False": False, "None": None, "__import__": _safe_import,
}}

_safe_globals = {{
    "__builtins__": _real_builtins,
}}

# Pre-import allowed modules
import json as _json_mod
import math as _math_mod
_safe_globals["json"] = _json_mod
_safe_globals["math"] = _math_mod
for _mod_name in _allowed_import_names:
    if _mod_name not in ("json", "math") and _mod_name in sys.modules:
        try:
            _safe_globals[_mod_name] = __import__(_mod_name)
        except ImportError:
            pass

# SR-001: Deep-freeze numpy/scipy INSIDE the executing subprocess so their
# direct dangerous attributes (numpy.os, scipy.sys, ...) are nullified at the
# only layer where the parent-process freeze is otherwise discarded.
#
# Design constraints (learned the hard way):
#   * Only freeze numpy/scipy - the actual escape surface. Freezing json/math
#     recurses through their dependency graph into codecs -> the live builtins
#     module, corrupting the exec() machinery itself.
#   * Depth-0 only (no child recursion) - the regex pre-scan already blocks
#     __dict__ subscripting and direct os. attribute access, so the freeze is
#     purely defense-in-depth for the few surviving direct-attr paths;
#     recursing into submodules re-introduces the builtins corruption.
_DANGEROUS_MODULE_ATTRS = {{
    "os", "system", "popen", "spawn", "exec", "eval", "execfile",
    "load", "loads", "__builtins__", "__import__", "subprocess",
    "ctypes", "signal", "socket", "sys",
}}
_FREEZE_TARGETS = {{"numpy", "scipy"}}


def _freeze_module(_mod):
    if _mod is None:
        return
    try:
        _names = dir(_mod)
    except Exception:
        return
    for _attr in _names:
        if _attr in _DANGEROUS_MODULE_ATTRS:
            try:
                object.__setattr__(_mod, _attr, None)
            except Exception:
                pass


for _mod in list(_safe_globals.values()):
    if hasattr(_mod, "__name__") and getattr(_mod, "__name__", "") in _FREEZE_TARGETS:
        _freeze_module(_mod)

# Read and execute the user code
_code = sys.stdin.read()
f = io.StringIO()
try:
    with redirect_stdout(f):
        exec(_code, _safe_globals)
    print("__RESULT_OK__")
    print(f.getvalue(), end="")
except Exception as e:
    print("__RESULT_ERROR__")
    print(str(e))
    import traceback
    traceback.print_exc()
"""
    return wrapper_code


def _handle_subprocess_result(stdout: str, stderr: str) -> None:
    """Print the JSON result based on subprocess output."""
    if stdout.startswith("__RESULT_OK__"):
        output = stdout[len("__RESULT_OK__") :]
        if len(output) > MAX_OUTPUT_LENGTH:
            output = output[:MAX_OUTPUT_LENGTH] + "\n... [output truncated]"
        print(json.dumps({"success": True, "output": output, "error": None}))
    elif stdout.startswith("__RESULT_ERROR__"):
        error_text = stdout[len("__RESULT_ERROR__") :]
        if stderr:
            error_text += "\n" + stderr
        print(
            json.dumps(
                {
                    "success": False,
                    "output": None,
                    "error": error_text[:MAX_OUTPUT_LENGTH],
                    "traceback": stderr[:MAX_OUTPUT_LENGTH] if stderr else None,
                }
            )
        )
    elif stderr:
        print(
            json.dumps(
                {
                    "success": False,
                    "output": None,
                    "error": stderr[:MAX_OUTPUT_LENGTH],
                    "traceback": None,
                }
            )
        )
    else:
        output = stdout[:MAX_OUTPUT_LENGTH]
        print(json.dumps({"success": True, "output": output, "error": None}))


def _sandbox_env(sandbox_home: str) -> dict:
    """C-1: Build a minimal environment for the sandbox subprocess.

    The child process must NOT inherit the host environment: it contains
    secrets (DATABASE_URL, BYOK provider keys, AUDIT_HMAC_KEY, ...). Even if
    an escape payload reached os.environ, it finds nothing. Allowed keys are
    strictly what Python needs to run numerical code.

    ``sandbox_home`` is the per-run private scratch directory (mkdtemp, 0700,
    removed with the run) — never a shared publicly-writable location such as
    a flat "/tmp" constant (S5443). HOME/TMPDIR/MPLCONFIGDIR point at it so
    tooling inside the sandbox writes only where it already owns files.

    Legacy-sandbox harnesses (pytest-only, see _allow_legacy_sandbox) may
    import the canonical engine packages through the _safe_import gate; the
    project root is exposed via PYTHONPATH ONLY in that mode so the child can
    resolve them (scratch cwd + sanitized env would otherwise hide them).
    Strict/production mode exposes no project path at all — the import gate
    AND the path absence are two independent layers of the same control.
    """
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": sandbox_home,
        "TMPDIR": sandbox_home,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        # Keep the interpreter lean and deterministic
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONHASHSEED": "0",
        # matplotlib inside sandboxed code needs a writable config dir
        "MPLCONFIGDIR": sandbox_home,
    }
    if _allow_legacy_sandbox:
        env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    return env


def _sandbox_preexec() -> None:  # pragma: no cover - runs in forked child
    """C-1: POSIX pre-exec hardening for the sandbox child process.

    Runs between fork() and exec() — never leaks into the parent. Applies
    per-process resource limits and, when the parent runs as root and an
    unprivileged sandbox identity is configured (ETAP_SANDBOX_UID /
    ETAP_SANDBOX_GID, e.g. self-hosted/Kubernetes deployments), drops
    privileges to that user so the sandbox cannot touch API-owned files.
    HF Spaces run as a non-root UID, where the setuid branch is skipped.
    """
    import resource as _resource

    try:
        os.umask(0o077)
    except Exception:
        pass
    # Per-process limits (RLIMIT_NPROC intentionally NOT set: it is per-uid
    # and would throttle the parent API server on shared deployments).
    _limits = (
        (getattr(_resource, "RLIMIT_CPU", None), (MAX_EXECUTION_TIME_SECONDS, MAX_EXECUTION_TIME_SECONDS)),
        (getattr(_resource, "RLIMIT_CORE", None), (0, 0)),
        (getattr(_resource, "RLIMIT_FSIZE", None), (10 * 1024 * 1024, 10 * 1024 * 1024)),
        (getattr(_resource, "RLIMIT_NOFILE", None), (256, 256)),
    )
    for rlim, (soft, hard) in _limits:
        if rlim is None:
            continue
        try:
            _resource.setrlimit(rlim, (soft, hard))
        except (ValueError, OSError):
            pass
    # Optional privilege drop — only when running as root with explicit config.
    if os.getuid() == 0:
        uid_raw = os.getenv("ETAP_SANDBOX_UID", "")
        gid_raw = os.getenv("ETAP_SANDBOX_GID", "")
        if uid_raw or gid_raw:
            try:
                uid = int(uid_raw)
                gid = int(gid_raw)
                os.setgroups([])
                os.setgid(gid)
                os.setuid(uid)
            except (ValueError, OSError):
                # Partial/misconfigured drop must not silently continue as
                # root: refuse to exec the sandbox at all.
                os._exit(126)
        # Root without sandbox identity configured: continue with the
        # sanitized env + limits (hosting platform owns the uid model).


def _execute_in_subprocess(code: str, wrapper_code: str) -> None:
    """Write the wrapper script to a temp file and run it in a subprocess."""
    import subprocess
    import tempfile

    wrapper_path = None  # V-45: Initialize before try to prevent UnboundLocalError in finally
    sandbox_cwd = None
    try:
        # Write wrapper to temp file
        fd, wrapper_path = tempfile.mkstemp(suffix=".py", prefix="etap_exec_")
        os.close(fd)
        # UTF-8 explicit: the subprocess reads the wrapper as UTF-8 regardless
        # of the host locale; default-encoding writes (cp1252 on Windows)
        # would corrupt any non-ASCII byte.
        with open(wrapper_path, "w", encoding="utf-8") as f:
            f.write(wrapper_code)

        # C-1: dedicated scratch working directory (scratch-only, no repo cwd).
        # S5443: this per-run private directory (mkdtemp → 0700, removed in the
        # finally below) is ALSO the sandbox's HOME/TMPDIR/MPLCONFIGDIR — the
        # child never relies on a shared publicly-writable /tmp location.
        sandbox_cwd = tempfile.mkdtemp(prefix="etap_sandbox_cwd_")

        preexec = _sandbox_preexec if os.name == "posix" else None
        # Run in subprocess with timeout — C-1: sanitized env (no host
        # secrets), hardened child process, isolated scratch cwd, own session.
        try:
            result = subprocess.run(
                [sys.executable, wrapper_path],
                input=code,
                capture_output=True,
                text=True,
                timeout=MAX_EXECUTION_TIME_SECONDS,
                env=_sandbox_env(sandbox_cwd),
                cwd=sandbox_cwd,
                start_new_session=(os.name == "posix"),
                preexec_fn=preexec,
            )
            _handle_subprocess_result(result.stdout or "", result.stderr or "")

        except subprocess.TimeoutExpired:
            # V-44: Process is properly killed — unlike ThreadPoolExecutor
            print(
                json.dumps(
                    {
                        "success": False,
                        "output": None,
                        "error": f"Execution exceeded {MAX_EXECUTION_TIME_SECONDS} seconds",
                        "traceback": None,
                    }
                )
            )

    finally:
        # Cleanup temp files — V-45: wrapper_path is always defined now
        try:
            if wrapper_path and os.path.exists(wrapper_path):
                os.remove(wrapper_path)
        except Exception:
            pass
        try:
            if sandbox_cwd and os.path.isdir(sandbox_cwd):
                import shutil as _shutil

                _shutil.rmtree(sandbox_cwd, ignore_errors=True)
        except Exception:
            pass


def main() -> None:
    code = _read_code_from_stdin()
    if code is None:
        print(json.dumps({"error": "No code provided via stdin", "success": False}))
        sys.exit(1)

    _validate_code_length(code)

    audit = get_audit_logger()
    validator = get_validator()

    _validate_code_security(code, audit, validator)
    _run_ai_guard_scan(code, audit)

    audit.log_action("agent_tool", "execute_python", "restricted_sandbox", True)

    safe_globals = _build_safe_globals()
    wrapper_code = _build_wrapper_script(safe_globals)
    _execute_in_subprocess(code, wrapper_code)


if __name__ == "__main__":
    main()
