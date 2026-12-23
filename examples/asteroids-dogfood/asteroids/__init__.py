"""Headless Asteroids game (Python stdlib only).

Exports are lazy (PEP 562) so ``python3 -m asteroids.game`` does not
re-import this package's submodule and emit a RuntimeWarning.
"""

from __future__ import annotations

__all__ = ["Asteroid", "Bullet", "Game", "Ship", "wrap"]


def __getattr__(name):
    if name in __all__:
        from . import game
        return getattr(game, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
