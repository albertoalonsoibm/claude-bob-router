"""Router explícito Claude -> IBM Bob: decide quién se queda cada query y genera el encargo."""
from .router import Decision, Settings, classify, load_catalog, load_settings, route

__all__ = ["Decision", "Settings", "classify", "load_catalog", "load_settings", "route"]
__version__ = "0.1.0"
