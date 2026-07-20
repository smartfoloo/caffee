"""Login handlers. Importing a module here registers its handlers."""

import importlib
import pkgutil

from caffee.handlers.base import (  # noqa: F401
    Handler,
    PortalContext,
    candidates,
    register,
    registry,
)

for _module_info in pkgutil.iter_modules(__path__):
    if _module_info.name == "base" or _module_info.name.startswith("_"):
        continue
    importlib.import_module(f"{__name__}.{_module_info.name}")

__all__ = ["Handler", "PortalContext", "candidates", "register", "registry"]
