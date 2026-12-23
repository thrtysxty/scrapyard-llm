import json
import threading
import urllib.request

import pytest

from asteroids.game import Game
from asteroids.server import make_server, parse_inputs, state_to_dict


def test_parse_inputs_actions_and_booleans():
    assert parse_inputs({"actions": ["thrust", "fire"]}) == {
        "thrust": True, "left": False, "right": False, "fire": True}
    assert parse_inputs({"left": True, "w": True})["left"]
    assert parse_inputs("junk") == {
        "thrust": False, "left": False, "right": False, "fire": False}


def test_state_to_dict_shape():
    game = Game(); game.new_game()
    state = state_to_dict(game)
    assert state["state"] == "playing" and state["lives"] == 3
    assert len(state["asteroids"]) == 4
    assert set(state["ship"]) == {"x", "y", "vx", "vy", "angle"}
    json.dumps(state)  # fully serializable


@pytest.fixture
def server():
    game = Game(); game.new_game()
    srv = make_server("127.0.0.1", 0, game)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, game
    srv.shutdown(); srv.server_close()


def _get(srv, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{path}") as r:
        return r.status, r.read()


def _post(srv, path, payload):
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.server_address[1]}{path}",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return r.status, json.loads(r.read())


def test_index_serves_canvas_page(server):
    srv, _ = server
    status, body = _get(srv, "/")
    assert status == 200
    assert b"<canvas" in body and b"/api/step" in body


def test_api_state_and_step(server):
    srv, game = server
    status, _ = _get(srv, "/api/state")
    assert status == 200
    status, state = _post(srv, "/api/step", {"actions": ["thrust"]})
    assert status == 200 and state["tick"] == 1
    assert state["ship"]["vy"] < 0  # thrust along initial up-heading
    status, state = _post(srv, "/api/step", {"fire": True})
    assert state["tick"] == 2


def test_api_reset(server):
    srv, game = server
    _post(srv, "/api/step", {"thrust": True})
    status, state = _post(srv, "/api/reset", {})
    assert state["tick"] == 0 and state["score"] == 0
