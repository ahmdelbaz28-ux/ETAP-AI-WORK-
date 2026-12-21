"""Compatibility shim: the canonical agent-registry verifier lives in core.verify_agents.

scripts/maintenance/ is deliberately excluded from production images (see
.dockerignore), while startup verification (core/bootstrap.py, M1.6 fail-fast) must
run inside the image; the module therefore moved to core/verify_agents.py. This shim
keeps the documented CLI invocation working:
    python scripts/maintenance/verify_agents.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# Running as a script puts scripts/maintenance/ (not the repo root) on sys.path;
# make the repo root importable so `core` resolves for both CWDs.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.verify_agents import main, verify_agent_registry  # noqa: E402

__all__ = ["main", "verify_agent_registry"]

if __name__ == "__main__":
    sys.exit(main())
