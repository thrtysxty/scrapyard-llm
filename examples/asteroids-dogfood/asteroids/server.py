"""Playable browser frontend: stdlib HTTP server + HTML5 Canvas page.

Run ``python3 -m asteroids`` then open http://127.0.0.1:8000/ in a browser.
Controls: W/Up thrust, A/Left and D/Right steer, Space fire, R restart.

Endpoints:
  GET  /           HTML5 Canvas page
  GET  /api/state  full game state as JSON
  POST /api/step   advance one tick; JSON body accepts boolean keys
                   (``thrust``/``left``/``right``/``fire``) or an
                   ``actions`` list such as ``["thrust", "fire"]``
  POST /api/reset  start a new game
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .game import HEIGHT, WIDTH, Game

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ASTEROIDS &mdash; Vector Arcade</title>
<style>
  :root{
    --bg:#02030a; --ink:#e8f6ff; --dim:#7fb8d8; --cyan:#4df3ff; --amber:#ffb454;
    --red:#ff5a6e; --panel:#070b18; --line:#1c3a52;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{
    min-height:100vh; background:
      radial-gradient(ellipse 80% 55% at 50% 38%, #0a1830 0%, var(--bg) 62%),
      var(--bg);
    color:var(--ink);
    font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    display:flex; flex-direction:column; align-items:center; justify-content:center;
    padding:24px 16px 32px; gap:14px;
  }
  header{text-align:center; line-height:1.1}
  header h1{
    margin:0; font-size:clamp(34px,6vw,54px); letter-spacing:.28em; text-indent:.28em;
    font-weight:700; color:#fff;
    text-shadow:0 0 6px var(--cyan), 0 0 18px rgba(77,243,255,.65), 0 0 42px rgba(77,243,255,.35);
  }
  header h1 .accent{color:var(--cyan)}
  header p{margin:8px 0 0; color:var(--dim); font-size:12px; letter-spacing:.22em; text-transform:uppercase}
  .hud{
    display:flex; gap:10px; flex-wrap:wrap; justify-content:center; width:min(800px,100%);
  }
  .hud .cell{
    flex:1 1 140px; min-width:130px; background:var(--panel); border:1px solid var(--line);
    border-radius:6px; padding:9px 12px 10px; text-align:center;
    box-shadow:inset 0 0 18px rgba(77,243,255,.05), 0 0 12px rgba(0,0,0,.5);
  }
  .hud .label{display:block; font-size:10px; letter-spacing:.24em; color:var(--dim); text-transform:uppercase}
  .hud .value{display:block; margin-top:3px; font-size:22px; font-weight:700; color:#fff;
    text-shadow:0 0 8px rgba(77,243,255,.8)}
  .hud .value.lives{color:var(--amber); text-shadow:0 0 8px rgba(255,180,84,.8)}
  .hud .value.over{color:var(--red); text-shadow:0 0 8px rgba(255,90,110,.8)}
  .frame{
    position:relative; width:min(800px,100%); padding:10px;
    background:linear-gradient(180deg,#0b1326,#05070f);
    border:1px solid var(--line); border-radius:10px;
    box-shadow:0 0 0 1px #000, 0 0 28px rgba(77,243,255,.18), 0 18px 50px rgba(0,0,0,.65);
  }
  .frame::after{
    content:""; position:absolute; inset:10px; pointer-events:none; border-radius:4px;
    background:repeating-linear-gradient(0deg, rgba(255,255,255,.028) 0 1px, transparent 1px 3px);
    box-shadow:inset 0 0 70px rgba(0,0,0,.75), inset 0 0 18px rgba(77,243,255,.06);
  }
  canvas{
    display:block; width:100%; height:auto; background:#020409; border:1px solid #2a5a78;
    border-radius:4px; outline:none;
  }
  .overlay{
    position:absolute; inset:10px; display:none; align-items:center; justify-content:center;
    flex-direction:column; gap:10px; text-align:center; z-index:2;
    background:rgba(2,4,10,.72); border-radius:4px;
  }
  .overlay.visible{display:flex}
  .overlay h2{margin:0; font-size:clamp(26px,5vw,40px); letter-spacing:.3em; text-indent:.3em;
    color:var(--red); text-shadow:0 0 12px rgba(255,90,110,.9), 0 0 34px rgba(255,90,110,.45)}
  .overlay p{margin:0; color:var(--ink); font-size:15px}
  .overlay .hint{color:var(--dim); font-size:12px; letter-spacing:.18em; text-transform:uppercase}
  footer{width:min(800px,100%); display:flex; flex-direction:column; align-items:center; gap:12px}
  .controls{color:var(--dim); font-size:12.5px; letter-spacing:.06em; text-align:center; line-height:1.7}
  kbd{
    display:inline-block; padding:1px 6px; border:1px solid #35597a; border-bottom-width:2px;
    border-radius:4px; background:#0a1424; color:var(--ink); font-family:inherit; font-size:11px;
  }
  button{
    font:inherit; cursor:pointer; letter-spacing:.18em; text-transform:uppercase;
    color:var(--cyan); background:#081426; border:1px solid #2a6a8a; border-radius:6px;
    padding:10px 22px; box-shadow:0 0 12px rgba(77,243,255,.18);
  }
  button:hover, button:focus-visible{background:#0c2140; color:#fff; outline:2px solid var(--cyan)}
  button:active{transform:translateY(1px)}
</style>
</head>
<body>
<header>
  <h1>ASTER<span class="accent">OIDS</span></h1>
  <p>Vector Arcade &middot; One Ship &middot; Endless Rocks</p>
</header>
<div class="hud" id="hud" aria-live="polite">
  <div class="cell"><span class="label">Score</span><span class="value" id="score">0</span></div>
  <div class="cell"><span class="label">Wave</span><span class="value" id="wave">1</span></div>
  <div class="cell"><span class="label">Lives</span><span class="value lives" id="lives">&#9650;&#9650;&#9650;</span></div>
  <div class="cell"><span class="label">Status</span><span class="value" id="state">PLAYING</span></div>
</div>
<div class="frame">
  <canvas id="game" width="800" height="600" tabindex="0" aria-label="Asteroids game canvas"></canvas>
  <div class="overlay" id="overlay" role="alert">
    <h2>GAME OVER</h2>
    <p>Final score: <span id="final-score">0</span></p>
    <p class="hint">Press <kbd>R</kbd> or restart below</p>
  </div>
</div>
<footer>
  <p class="controls"><kbd>W</kbd>/<kbd>&uarr;</kbd> thrust &middot; <kbd>A</kbd>/<kbd>&larr;</kbd> &amp; <kbd>D</kbd>/<kbd>&rarr;</kbd> steer &middot; <kbd>Space</kbd> fire &middot; <kbd>R</kbd> restart</p>
  <button id="restart" type="button">Restart</button>
</footer>
<script>
const canvas = document.getElementById('game');
const ctx = canvas.getContext('2d');
const overlay = document.getElementById('overlay');
const finalScore = document.getElementById('final-score');
const keys = new Set();
const keyMap = {ArrowUp:'thrust', w:'thrust', W:'thrust', ArrowLeft:'left', a:'left', A:'left',
  ArrowRight:'right', d:'right', D:'right', ' ':'fire', Spacebar:'fire'};
addEventListener('keydown', e => {
  if (keyMap[e.key] !== undefined) { keys.add(keyMap[e.key]); e.preventDefault(); }
  if (e.key === 'r' || e.key === 'R') restart();
});
addEventListener('keyup', e => { if (keyMap[e.key]) keys.delete(keyMap[e.key]); });
// Static starfield, generated once with a fixed-seed LCG (no per-frame flicker).
const stars = [];
let seed = 1337;
for (let i = 0; i < 90; i++) {
  seed = (seed * 1103515245 + 12345) % 2147483648;
  stars.push({x: seed % 800, y: Math.floor(seed / 800) % 600, r: 1 + ((seed >> 8) % 2) * 0.5});
}
// Ship trail: last few positions, drawn fading toward the tail.
const shipTrail = [];
function draw(state) {
  ctx.fillStyle = '#020409'; ctx.fillRect(0, 0, 800, 600);
  ctx.fillStyle = 'rgba(200,230,255,0.55)';
  for (const s of stars) { ctx.beginPath(); ctx.arc(s.x, s.y, s.r, 0, 7); ctx.fill(); }
  // Bullets: glowing heads with a short motion trail along velocity.
  for (const b of state.bullets) {
    const len = Math.hypot(b.vx, b.vy) || 1;
    const grad = ctx.createLinearGradient(b.x - b.vx / len * 14, b.y - b.vy / len * 14, b.x, b.y);
    grad.addColorStop(0, 'rgba(77,243,255,0)'); grad.addColorStop(1, 'rgba(77,243,255,0.9)');
    ctx.strokeStyle = grad; ctx.lineWidth = 2; ctx.shadowColor = '#4df3ff'; ctx.shadowBlur = 8;
    ctx.beginPath(); ctx.moveTo(b.x - b.vx / len * 14, b.y - b.vy / len * 14); ctx.lineTo(b.x, b.y); ctx.stroke();
    ctx.fillStyle = '#eaffff'; ctx.beginPath(); ctx.arc(b.x, b.y, 3, 0, 7); ctx.fill();
  }
  ctx.shadowBlur = 0;
  // Asteroids: stable irregular vector outlines (jitter depends only on vertex index).
  ctx.strokeStyle = '#ffb454'; ctx.lineWidth = 1.6; ctx.shadowColor = '#ffb454'; ctx.shadowBlur = 10;
  for (const a of state.asteroids) {
    ctx.beginPath();
    for (let i = 0; i <= 10; i++) {
      const ang = i / 10 * Math.PI * 2;
      const jitter = 0.82 + 0.18 * (Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1);
      const r = a.radius * jitter;
      const px = a.x + Math.cos(ang) * r, py = a.y + Math.sin(ang) * r;
      i ? ctx.lineTo(px, py) : ctx.moveTo(px, py);
    }
    ctx.stroke();
  }
  ctx.shadowBlur = 0;
  // Ship trail, then the glowing vector ship (thrust flame while thrusting).
  shipTrail.push({x: state.ship.x, y: state.ship.y});
  if (shipTrail.length > 12) shipTrail.shift();
  for (let i = 0; i < shipTrail.length - 1; i++) {
    ctx.strokeStyle = 'rgba(77,243,255,' + (i / shipTrail.length * 0.45).toFixed(3) + ')';
    ctx.lineWidth = 2; ctx.beginPath();
    ctx.moveTo(shipTrail[i].x, shipTrail[i].y); ctx.lineTo(shipTrail[i + 1].x, shipTrail[i + 1].y); ctx.stroke();
  }
  const s = state.ship;
  ctx.save(); ctx.translate(s.x, s.y); ctx.rotate(s.angle);
  if (keys.has('thrust')) {
    ctx.fillStyle = '#ffb454'; ctx.shadowColor = '#ff8a3d'; ctx.shadowBlur = 12;
    ctx.beginPath(); ctx.moveTo(-10, 4); ctx.lineTo(-20, 0); ctx.lineTo(-10, -4); ctx.closePath(); ctx.fill();
  }
  ctx.shadowColor = '#4df3ff'; ctx.shadowBlur = 12;
  ctx.strokeStyle = '#eaffff'; ctx.lineWidth = 2;
  ctx.globalAlpha = state.invulnerable > 0 ? 0.45 : 1;
  ctx.beginPath(); ctx.moveTo(14, 0); ctx.lineTo(-10, 8); ctx.lineTo(-6, 0);
  ctx.lineTo(-10, -8); ctx.closePath(); ctx.stroke();
  ctx.restore();
  // HUD + game-over overlay, both driven by the state returned from /api/step and /api/reset.
  document.getElementById('score').textContent = state.score;
  document.getElementById('wave').textContent = state.wave || 1;
  document.getElementById('lives').textContent = '\u25B2'.repeat(Math.max(0, state.lives));
  const stateEl = document.getElementById('state');
  stateEl.textContent = String(state.state).replace('_', ' ').toUpperCase();
  stateEl.classList.toggle('over', state.state === 'game_over');
  if (state.state === 'game_over') {
    finalScore.textContent = state.score;
    overlay.classList.add('visible');
  } else {
    overlay.classList.remove('visible');
  }
}
async function step() {
  const res = await fetch('/api/step', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({actions: [...keys]})});
  draw(await res.json());
}
async function restart() {
  shipTrail.length = 0;
  const res = await fetch('/api/reset', {method: 'POST'});
  draw(await res.json());
}
document.getElementById('restart').addEventListener('click', restart);
step();
setInterval(step, 50);
</script>
</body>
</html>"""

_ALIASES = {
    "thrust": "thrust", "up": "thrust", "w": "thrust", "accelerate": "thrust",
    "left": "left", "a": "left",
    "right": "right", "d": "right",
    "fire": "fire", "shoot": "fire", "space": "fire",
}


def parse_inputs(payload) -> dict:
    """Normalize a step payload into ``Game.step`` keyword arguments."""
    inputs = {"thrust": False, "left": False, "right": False, "fire": False}
    if not isinstance(payload, dict):
        return inputs
    for key in ("actions", "keys"):
        actions = payload.get(key)
        if isinstance(actions, (list, tuple, set)):
            for action in actions:
                name = _ALIASES.get(str(action).lower())
                if name:
                    inputs[name] = True
    for alias, name in _ALIASES.items():
        if payload.get(alias):
            inputs[name] = True
    return inputs


def state_to_dict(game: Game) -> dict:
    """Full serializable game state."""
    return {
        "width": WIDTH,
        "height": HEIGHT,
        "tick": game.tick,
        "wave": game.wave,
        "score": game.score,
        "lives": game.lives,
        "state": game.state,
        "invulnerable": game.invulnerable,
        "ship": {"x": game.ship.x, "y": game.ship.y, "vx": game.ship.vx,
                 "vy": game.ship.vy, "angle": game.ship.angle},
        "asteroids": [{"x": a.x, "y": a.y, "vx": a.vx, "vy": a.vy,
                       "size": a.size, "radius": a.radius}
                      for a in game.asteroids],
        "bullets": [{"x": b.x, "y": b.y, "vx": b.vx, "vy": b.vy,
                     "life": b.life} for b in game.bullets],
    }


def _handler_class():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep stdout clean
            pass

        def _send(self, status, body, content_type):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, obj):
            self._send(status, json.dumps(obj), "application/json")

        def _state(self):
            with self.server.game_lock:
                return state_to_dict(self.server.game)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                self._send(200, INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(200, self._state())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/api/reset":
                with self.server.game_lock:
                    self.server.game.new_game()
                    state = state_to_dict(self.server.game)
                self._json(200, state)
                return
            if path == "/api/step":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    self._json(400, {"error": "invalid JSON"})
                    return
                with self.server.game_lock:
                    self.server.game.step(**parse_inputs(payload))
                    state = state_to_dict(self.server.game)
                self._json(200, state)
                return
            self._json(404, {"error": "not found"})

    return Handler


def make_server(host: str = "127.0.0.1", port: int = 8000,
                game: Game | None = None) -> ThreadingHTTPServer:
    """Build (but do not start) an HTTP server backed by ``game``."""
    if game is None:
        game = Game()
        game.new_game()
    server = ThreadingHTTPServer((host, port), _handler_class())
    server.game = game
    server.game_lock = threading.Lock()
    return server


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    server = make_server(host, port)
    print(f"Asteroids at http://{host}:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Asteroids browser server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
