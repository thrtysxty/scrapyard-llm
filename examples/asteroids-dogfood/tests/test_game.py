import math
import random

import pytest

from asteroids import Asteroid, Bullet, Game, Ship, wrap
from asteroids.game import WIDTH, HEIGHT


@pytest.fixture
def game():
    g = Game()
    g.new_game(asteroid_count=0)
    g.invulnerable = 0
    return g


def test_ship_thrust_moves_up():
    s = Ship()
    s.thrust()
    assert s.vy < 0 and s.vx == pytest.approx(0.0)
    s.move()
    assert s.y < HEIGHT / 2


def test_ship_rotation_changes_heading():
    s = Ship()
    start = s.angle
    s.rotate_left()
    assert s.angle < start
    s.rotate_right()
    s.rotate_right()
    assert s.angle > start


def test_ship_movement_via_step(game):
    g = game
    for _ in range(5):
        g.step(thrust=True)
    assert g.ship.vy < 0


def test_wrap_wraps_past_edges():
    assert wrap(805, 800) == 5
    assert wrap(-1, 800) == 799
    assert wrap(800, 800) == 0


def test_ship_wraps_right_edge():
    s = Ship(x=799, y=100, vx=5, vy=0)
    s.move()
    assert s.x == 4


def test_ship_wraps_top_edge():
    s = Ship(x=100, y=1, vx=0, vy=-5)
    s.move()
    assert s.y == 596


def test_asteroid_wraps():
    rock = Asteroid(799, 100, vx=5, vy=0)
    rock.move()
    assert rock.x == 4


def test_spawn_asteroids_count_and_distance_from_ship(game):
    g = game
    spawned = g.spawn_asteroids(5, rng=random.Random(1))
    assert len(spawned) == 5
    assert len(g.asteroids) == 5
    for rock in spawned:
        assert math.hypot(rock.x - g.ship.x, rock.y - g.ship.y) > 120
        assert rock.size == 3


def test_new_game_initial_state():
    g = Game()
    g.new_game(asteroid_count=4, seed=7)
    assert g.state == "playing"
    assert g.lives == 3 and g.score == 0 and len(g.asteroids) == 4


def test_fire_creates_bullet_and_cooldown_blocks_refire(game):
    g = game
    assert g.fire() is True
    assert len(g.bullets) == 1
    assert g.fire() is False  # on cooldown
    assert len(g.bullets) == 1


def test_bullet_hits_large_asteroid_splits_and_scores(game):
    g = game
    rock = Asteroid(g.ship.x, g.ship.y - 30, vx=0, vy=0, size=3)
    g.asteroids.append(rock)
    g.bullets.append(Bullet(rock.x, rock.y, 0, 0))
    g.step()
    assert g.score == 20
    assert rock not in g.asteroids
    assert len(g.asteroids) == 2
    assert all(r.size == 2 for r in g.asteroids)


def test_bullet_hits_small_asteroid_removes_without_split(game):
    g = game
    rock = Asteroid(100, 100, vx=0, vy=0, size=1)
    g.asteroids.append(rock)
    g.bullets.append(Bullet(100, 100, 0, 0))
    g.step()
    assert g.score == 100
    assert g.asteroids == []


def test_bullet_expires_after_life(game):
    g = game
    g.bullets.append(Bullet(100, 100, 0, 0, life=1))
    g.step()
    assert g.bullets == []


def test_ship_collision_loses_life_and_respawns(game):
    g = game
    g.asteroids.append(Asteroid(g.ship.x, g.ship.y, vx=0, vy=0, size=1))
    g.step()
    assert g.lives == 2
    assert g.state == "playing"
    assert g.ship.x == WIDTH / 2 and g.ship.y == HEIGHT / 2
    assert g.invulnerable > 0


def test_invulnerable_ship_takes_no_damage(game):
    g = game
    g.invulnerable = 10
    g.asteroids.append(Asteroid(g.ship.x, g.ship.y, vx=0, vy=0, size=1))
    g.step()
    assert g.lives == 3


def test_game_over_when_lives_exhausted(game):
    g = game
    g.lives = 1
    g.asteroids.append(Asteroid(g.ship.x, g.ship.y, vx=0, vy=0, size=1))
    g.step()
    assert g.lives == 0
    assert g.state == "game_over"


def test_step_is_noop_after_game_over(game):
    g = game
    g.state = "game_over"
    tick = g.tick
    g.step(thrust=True)
    assert g.tick == tick


def test_score_accumulates_across_hits(game):
    g = game
    for _ in range(2):
        rock = Asteroid(100, 100, vx=0, vy=0, size=1)
        g.asteroids.append(rock)
        g.bullets.append(Bullet(100, 100, 0, 0))
        g.step()
    assert g.score == 200