"""Agricultural record domain used by the web adapter."""
from .models import AgriError
from .service import AgriService

__all__ = ["AgriError", "AgriService"]
