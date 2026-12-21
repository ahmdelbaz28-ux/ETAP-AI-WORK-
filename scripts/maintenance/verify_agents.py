"""Compatibility shim: the canonical agent-registry verifier lives in core/verify_agents.py.

History: the verifier was stdlib-only by design so minimal environments (Meta-CI,
scripts/check_workflows_meta.py) could load it directly by file path. Moving it under
core/ for image shipping (see .dockerignore exclusion of scripts/maintenance/) must not
reintroduce package-level dependencies, so this shim loads the canonical file directly
via importlib instead of importing the core package (whose __init__ pulls structlog).

Both invocation styles keep working:
    python scripts/maintenance/verify_agents.py
    spec_from_file_location("verify_agents", "scripts/maintenance/verify_agents.py")
"""
from __future__ import annotations

import importlib.util as _ilu
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_CANONICAL = _REPO_ROOT / "core" / "verify_agents.py"
_spec = _ilu.spec_from_file_location("_etap_canonical_verify_agents", _CANONICAL)
_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

# Re-export every public name: Meta-CI (check_workflows_meta.py) calls
# configure_verification_environment() before verify_agent_registry().
for _name in dir(_mod):
    if not _name.startswith("_"):
        globals()[_name] = getattr(_mod, _name)

main = _mod.main
verify_agent_registry = _mod.verify_agent_registry

__all__ = [n for n in dir(_mod) if not n.startswith("_")]

if __name__ == "__main__":
    sys.exit(main())
