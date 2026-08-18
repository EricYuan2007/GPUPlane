"""gpuctl-common: shared protocol models, ID generation, time utils.

This package is the frozen contract between server / agent / sdk / cli / mcp.
Keep it dependency-light (pydantic only) and backward-compatible: additive
changes only, never rename or repurpose existing fields.
"""

from gpuctl_common import enums, errors, ids, models, timeutil, ws

__all__ = ["enums", "errors", "ids", "models", "timeutil", "ws"]
