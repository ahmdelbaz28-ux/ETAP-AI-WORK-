"""cad_bim/transport package — Cloud-to-Desktop WSS & Local Named Pipe transport."""

from cad_bim.transport.autocad_bridge import AutoCADBridge
from cad_bim.transport.autocad_named_pipe_server import AutoCADNamedPipeServer
from cad_bim.transport.base_bridge import BaseDesktopBridge, BridgeFeatureDisabledError
from cad_bim.transport.named_pipe_protocol import (
    AUTOCAD_PIPE_NAME,
    MAX_PIPE_MESSAGE_BYTES,
    REVIT_PIPE_NAME,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeHeartbeat,
    PipeMessageType,
    PipeProtocolError,
    PipeTargetSoftware,
    decode_pipe_message,
    encode_pipe_message,
)
from cad_bim.transport.pairing_manager import (
    ApprovalStore,
    InMemoryApprovalStore,
    PairingManager,
    RedisApprovalStore,
    get_approval_store,
    pairing_manager,
)
from cad_bim.transport.pipe_utils import BaseNamedPipeServer
from cad_bim.transport.revit_bridge import RevitBridge
from cad_bim.transport.revit_named_pipe_server import RevitNamedPipeServer
from cad_bim.transport.screen_capture import ScreenCapture, ScreenCaptureError
from cad_bim.transport.security import (
    BUILTIN_ADMINISTRATORS_SID,
    LOCAL_SYSTEM_SID,
    PipeCallerPrincipal,
    PipeRateLimiter,
    PipeSecurityError,
    sanitize_pipe_payload,
    validate_pipe_acl,
)
from cad_bim.transport.wss_gateway import wss_gateway

__all__ = [
    "AUTOCAD_PIPE_NAME",
    "ApprovalStore",
    "AutoCADBridge",
    "AutoCADNamedPipeServer",
    "BUILTIN_ADMINISTRATORS_SID",
    "BaseDesktopBridge",
    "BaseNamedPipeServer",
    "BridgeFeatureDisabledError",
    "InMemoryApprovalStore",
    "LOCAL_SYSTEM_SID",
    "MAX_PIPE_MESSAGE_BYTES",
    "PairingManager",
    "PipeCallerPrincipal",
    "PipeCommandRequest",
    "PipeCommandResponse",
    "PipeErrorInfo",
    "PipeHeartbeat",
    "PipeMessageType",
    "PipeProtocolError",
    "PipeRateLimiter",
    "PipeSecurityError",
    "PipeTargetSoftware",
    "REVIT_PIPE_NAME",
    "RedisApprovalStore",
    "RevitBridge",
    "RevitNamedPipeServer",
    "ScreenCapture",
    "ScreenCaptureError",
    "decode_pipe_message",
    "encode_pipe_message",
    "get_approval_store",
    "pairing_manager",
    "sanitize_pipe_payload",
    "validate_pipe_acl",
    "wss_gateway",
]
