# asteroids-dogfood

Playable Python standard-library Vector Asteroids repository built and verified end-to-end as the dogfood test for [Experiment #3: Dual-3060 Calibration and the OpenFugu + AEL Stack](https://thrtysxty.com/experiments/dual-3060-harness-and-fugu-team/).

- **Play live in your browser:** [thrtysxty.com/experiments/dual-3060-harness-and-fugu-team/asteroids/](https://thrtysxty.com/experiments/dual-3060-harness-and-fugu-team/asteroids/)
- **Calibration harness:** [github.com/thrtysxty/scrapyard-llm](https://github.com/thrtysxty/scrapyard-llm)

## What's Inside

- `.ael/intent.k` & `.ael/ael.pins` — machine-checked intent contract and pinned verifier invariants (`playable_single_player_game`, `stdlib_only_headless`, `screen_wrapping`, `lives_and_game_over`).
- `asteroids/game.py` — 170-line stdlib-only deterministic simulation core with `WAVE_DELAY_TICKS` escalating endless waves.
- `asteroids/server.py` — stdlib HTTP server + HTML5 Canvas vector-arcade frontend upgraded by a local `glimmer-iq3-dflash2` worker routed via `OpenFugu-Conductor-3B`.
- `tests/` — `25/25` `pytest` suite (`test_game.py`, `test_server.py`, `test_waves.py`).

## Run Locally

```bash
# Run the test suite
pytest -q

# Start the local browser server (http://127.0.0.1:8000/)
python3 -m asteroids
```

## License

MIT — see [LICENSE](LICENSE).
