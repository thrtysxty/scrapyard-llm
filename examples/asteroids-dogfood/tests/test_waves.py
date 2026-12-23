import math

from asteroids import Game
from asteroids.game import WAVE_DELAY_TICKS


def test_endless_waves_spawn_after_clearing_asteroids():
    g = Game()
    g.new_game(asteroid_count=4, seed=7)
    assert g.wave == 1
    g.asteroids.clear()
    for _ in range(WAVE_DELAY_TICKS - 1):
        g.step()
    assert g.asteroids == []
    assert g.wave == 1
    g.step()
    assert g.wave == 2
    assert len(g.asteroids) == 5
    for rock in g.asteroids:
        assert rock.size == 3
        assert math.hypot(rock.x - g.ship.x, rock.y - g.ship.y) > 120


def test_empty_game_does_not_auto_spawn_when_started_with_zero_asteroids():
    g = Game()
    g.new_game(asteroid_count=0)
    for _ in range(WAVE_DELAY_TICKS + 5):
        g.step()
    assert g.asteroids == []
