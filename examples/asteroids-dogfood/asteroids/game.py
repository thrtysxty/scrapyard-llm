"""Headless, deterministic Asteroids core.

Stdlib only. A ``Game`` is stepped with discrete inputs, so it can be
played by a script, a terminal harness, or tests without any rendering or
input device.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

WIDTH = 800.0
HEIGHT = 600.0
SHIP_RADIUS = 12.0
SHIP_THRUST = 0.25
SHIP_TURN = 0.12  # radians per tick
BULLET_SPEED = 8.0
BULLET_LIFE = 60
FIRE_COOLDOWN = 8
INVULNERABLE_TICKS = 120
WAVE_DELAY_TICKS = 30

# size: 3=large, 2=medium, 1=small
SCORES = {3: 20, 2: 50, 1: 100}
RADII = {3: 36.0, 2: 22.0, 1: 12.0}


def wrap(value: float, limit: float) -> float:
    """Wrap ``value`` into ``[0, limit)``."""
    return value % limit


def _dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(ax - bx, ay - by)


def _heading(angle: float) -> tuple[float, float]:
    return (math.cos(angle), math.sin(angle))


@dataclass
class Ship:
    x: float = WIDTH / 2
    y: float = HEIGHT / 2
    vx: float = 0.0
    vy: float = 0.0
    angle: float = -math.pi / 2  # pointing up

    def rotate_left(self) -> None:
        self.angle -= SHIP_TURN

    def rotate_right(self) -> None:
        self.angle += SHIP_TURN

    def thrust(self) -> None:
        hx, hy = _heading(self.angle)
        self.vx += hx * SHIP_THRUST
        self.vy += hy * SHIP_THRUST

    def move(self) -> None:
        self.x = wrap(self.x + self.vx, WIDTH)
        self.y = wrap(self.y + self.vy, HEIGHT)


@dataclass
class Asteroid:
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    size: int = 3

    @property
    def radius(self) -> float:
        return RADII[self.size]

    def move(self) -> None:
        self.x = wrap(self.x + self.vx, WIDTH)
        self.y = wrap(self.y + self.vy, HEIGHT)


@dataclass
class Bullet:
    x: float
    y: float
    vx: float
    vy: float
    life: int = BULLET_LIFE

    def move(self) -> None:
        self.x = wrap(self.x + self.vx, WIDTH)
        self.y = wrap(self.y + self.vy, HEIGHT)
        self.life -= 1


@dataclass
class Game:
    ship: Ship = field(default_factory=Ship)
    asteroids: list = field(default_factory=list)
    bullets: list = field(default_factory=list)
    score: int = 0
    lives: int = 3
    state: str = "playing"  # "playing" | "game_over"
    tick: int = 0
    wave: int = 1
    invulnerable: int = 0
    _fire_cooldown: int = 0
    _wave_timer: int = 0
    _base_asteroid_count: int = 4
    _endless: bool = False
    rng: random.Random = field(default_factory=lambda: random.Random(42))

    # -- setup ---------------------------------------------------------
    def new_game(self, asteroid_count: int = 4, seed: int = 42) -> None:
        self.ship = Ship()
        self.bullets = []
        self.score = 0
        self.lives = 3
        self.state = "playing"
        self.tick = 0
        self.wave = 1
        self.invulnerable = INVULNERABLE_TICKS
        self._fire_cooldown = 0
        self._wave_timer = 0
        self._base_asteroid_count = max(1, asteroid_count)
        self._endless = asteroid_count > 0
        self.rng = random.Random(seed)
        self.spawn_asteroids(asteroid_count)

    def spawn_asteroids(self, count: int = 4, rng=None) -> list:
        rng = rng or self.rng
        spawned = []
        for _ in range(count):
            # Keep new asteroids away from the ship's starting area.
            while True:
                x, y = rng.uniform(0, WIDTH), rng.uniform(0, HEIGHT)
                if _dist(x, y, self.ship.x, self.ship.y) > 120:
                    break
            angle = rng.uniform(0, 2 * math.pi)
            speed = rng.uniform(0.5, 1.5)
            rock = Asteroid(x, y, math.cos(angle) * speed,
                             math.sin(angle) * speed, size=3)
            self.asteroids.append(rock)
            spawned.append(rock)
        return spawned

    # -- actions -------------------------------------------------------
    def fire(self) -> bool:
        if self.state != "playing" or self._fire_cooldown > 0:
            return False
        hx, hy = _heading(self.ship.angle)
        self.bullets.append(Bullet(
            self.ship.x + hx * (SHIP_RADIUS + 4),
            self.ship.y + hy * (SHIP_RADIUS + 4),
            self.ship.vx + hx * BULLET_SPEED,
            self.ship.vy + hy * BULLET_SPEED,
        ))
        self._fire_cooldown = FIRE_COOLDOWN
        return True

    def _split(self, rock: Asteroid) -> None:
        """Remove ``rock`` and replace it with two smaller rocks, if any."""
        self.asteroids.remove(rock)
        self.score += SCORES[rock.size]
        if rock.size <= 1:
            return
        for sign in (1, -1):
            self.asteroids.append(Asteroid(
                rock.x, rock.y,
                rock.vx + sign * 1.0, rock.vy - sign * 1.0,
                size=rock.size - 1,
            ))

    def _hit_ship(self) -> None:
        if self.invulnerable > 0:
            return
        self.lives -= 1
        if self.lives <= 0:
            self.state = "game_over"
            return
        self.ship = Ship()
        self.invulnerable = INVULNERABLE_TICKS

    # -- simulation ---------------------------------------------------
    def step(self, thrust: bool = False, left: bool = False,
             right: bool = False, fire: bool = False) -> None:
        if self.state != "playing":
            return
        self.tick += 1
        if self.invulnerable > 0:
            self.invulnerable -= 1
        if self._fire_cooldown > 0:
            self._fire_cooldown -= 1
        if left:
            self.ship.rotate_left()
        if right:
            self.ship.rotate_right()
        if thrust:
            self.ship.thrust()
        if fire:
            self.fire()
        self.ship.move()
        for rock in self.asteroids:
            rock.move()
        for bullet in self.bullets:
            bullet.move()
        self.bullets = [b for b in self.bullets if b.life > 0]

        # Bullet vs asteroid.
        for bullet in list(self.bullets):
            for rock in list(self.asteroids):
                if _dist(bullet.x, bullet.y, rock.x, rock.y) <= rock.radius:
                    self.bullets.remove(bullet)
                    self._split(rock)
                    break

        # Ship vs asteroid.
        if self.invulnerable == 0:
            for rock in self.asteroids:
                if _dist(self.ship.x, self.ship.y, rock.x, rock.y) <= rock.radius + SHIP_RADIUS:
                    self._hit_ship()
                    break

        # Endless waves: spawn the next escalating wave shortly after clearing the screen.
        if self.state == "playing" and self._endless:
            if not self.asteroids:
                self._wave_timer += 1
                if self._wave_timer >= WAVE_DELAY_TICKS:
                    self.wave += 1
                    self._wave_timer = 0
                    self.spawn_asteroids(min(12, self._base_asteroid_count + self.wave - 1))
            else:
                self._wave_timer = 0


def main() -> None:
    """Run a short deterministic demo: thrust, fire, and print state."""
    game = Game()
    game.new_game()
    for i in range(30):
        game.step(thrust=True, fire=(i % 10 == 0))
    print(f"tick={game.tick} score={game.score} lives={game.lives} "
          f"state={game.state} asteroids={len(game.asteroids)} "
          f"ship=({game.ship.x:.1f},{game.ship.y:.1f})")


if __name__ == "__main__":
    main()
