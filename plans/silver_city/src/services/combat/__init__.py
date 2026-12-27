"""Silver City combat. Both modes use the same observation, policy and input loop."""
from .defense import DefenseOptions
from .solo import SoloOptions

__all__ = ("run_combat", "SoloOptions", "DefenseOptions", "run_solo", "run_defense")


def __getattr__(name):
    # Offline policy/replay consumers need no Windows session or input dependencies.
    if name in ("run_combat", "run_defense", "run_solo"):
        from . import live

        return getattr(live, name)
    raise AttributeError(name)
