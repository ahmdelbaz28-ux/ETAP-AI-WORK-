"""cad_bim/transport/revit_named_pipe_server.py — Windows Named Pipe Server for Revit.

Built on ``BaseNamedPipeServer`` sharing Win32 DACL, ``ImpersonateNamedPipeClient``
ACL verification, exponential backoff, overlapped I/O, and JSON-line protocol framing,
routing Revit commands onto the Revit Main Thread via ``RevitCommandExecutor``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Optional

from cad_bim.transport.named_pipe_protocol import REVIT_PIPE_NAME
from cad_bim.transport.pipe_utils import BaseNamedPipeServer
from cad_bim.transport.security import PipeCallerPrincipal

if TYPE_CHECKING:
    from cad_bim.revit.command_executor import RevitCommandExecutor


class RevitNamedPipeServer(BaseNamedPipeServer):
    """Fail-closed Windows Named Pipe server listening on ``\\\\.\\pipe\\ahmedetap_revit``."""

    server_name = "RevitNamedPipeServer"

    def __init__(
        self,
        *,
        pipe_name: str = REVIT_PIPE_NAME,
        executor: Optional[RevitCommandExecutor] = None,
        require_admin_acl: bool = True,
        allowed_sids: Optional[frozenset[str]] = None,
        base_backoff_sec: float = 0.25,
        max_backoff_sec: float = 10.0,
        command_timeout_sec: float = 30.0,
        principal_extractor: Optional[Callable[[Any], PipeCallerPrincipal]] = None,
        seed: int = 42,
    ) -> None:
        if executor is None:
            from cad_bim.revit.command_executor import RevitCommandExecutor

            executor = RevitCommandExecutor()
        self.executor = executor
        super().__init__(
            pipe_name=pipe_name,
            dispatcher=executor,
            require_admin_acl=require_admin_acl,
            allowed_sids=allowed_sids,
            base_backoff_sec=base_backoff_sec,
            max_backoff_sec=max_backoff_sec,
            command_timeout_sec=command_timeout_sec,
            principal_extractor=principal_extractor,
            seed=seed,
        )
