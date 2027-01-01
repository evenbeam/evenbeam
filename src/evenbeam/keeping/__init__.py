"""How long the installation keeps data, and what deletes it for good."""

from .files import UnusedFiles
from .models import KeepingChange, KeepingSettings, Removed, RemoveThing
from .removal import Removal
from .service import KeepingService

__all__ = [
    "KeepingChange",
    "KeepingService",
    "KeepingSettings",
    "Removal",
    "RemoveThing",
    "Removed",
    "UnusedFiles",
]
