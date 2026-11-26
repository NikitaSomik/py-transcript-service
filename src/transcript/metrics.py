from prometheus_client import CollectorRegistry, PlatformCollector, ProcessCollector


def new_registry() -> CollectorRegistry:
    """A registry of the process' own, with Python's and the process' collectors in it."""
    registry = CollectorRegistry()
    PlatformCollector(registry=registry)
    ProcessCollector(registry=registry)
    return registry
