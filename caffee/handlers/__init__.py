"""Login handlers. Importing a module here registers its handlers."""

from caffee.handlers import wi2  # noqa: F401
from caffee.handlers.base import (  # noqa: F401
    Handler,
    PortalContext,
    candidates,
    register,
    registry,
)

__all__ = ["Handler", "PortalContext", "candidates", "register", "registry"]
