import ael
import ael.impl
import ael.ref

ael.Requirement("playable_single_player_game") {
    title = "Playable single player game"
    statement = "Players can steer, thrust, and shoot a ship to destroy asteroids and score points."
}

ael.Requirement("stdlib_only_headless") {
    title = "Stdlib only headless game"
    statement = "The game runs headlessly using only the Python standard library without external dependencies."
}

ael.Constraint("no_external_dependencies") {
    title = "No external dependencies"
    statement = "Only the Python standard library may be imported by the game package code."
    category = "platform"
    scope = [ref.component("game")]
}

ael.Invariant("screen_wrapping") {
    title = "Screen wrapping"
    statement = "Entities leaving one screen edge re-enter from the opposite screen edge."
    category = "safety"
    scope = [ref.component("game")]
}

ael.Invariant("lives_and_game_over") {
    title = "Lives and game over"
    statement = "A ship collision consumes one life and ends the game when no lives remain."
    category = "safety"
    scope = [ref.component("game")]
}

ael.Component("game") {
    title = "Asteroids game"
    statement = "Simulates ship, asteroid, and bullet motion, collisions, scoring, and lives headlessly."
    runtime = "python_stdlib"
    satisfies = [ref.requirement("playable_single_player_game"), ref.requirement("stdlib_only_headless")]
    preserves = [ref.invariant("screen_wrapping"), ref.invariant("lives_and_game_over")]
}

ael.Operation(ref.component("game"), "step") {
    title = "Step simulation"
    statement = "Advances the simulation one tick from ship inputs and resolves movement and collisions."
    pre = ["Game state is playing."]
    post = ["Tick count advances by one and positions are wrapped to the screen."]
    preserves = [ref.invariant("screen_wrapping"), ref.invariant("lives_and_game_over")]
}

ael.Operation(ref.component("game"), "spawn_asteroids") {
    title = "Spawn asteroids"
    statement = "Creates large asteroids at random positions away from the ship for play."
    post = ["Requested number of large asteroids is added to the game."]
}

ael.Decision("headless_stdlib_core") {
    title = "Headless stdlib core"
    statement = "The game core uses only Python standard library code and a discrete step interface."
    rationale = "Headless stdlib code keeps the game deterministic, testable, and free of rendering dependencies."
    motivated_by = [ref.requirement("stdlib_only_headless")]
    governs = [ref.component("game")]
    rejected_alternatives = {
        graphics_library = "A rendering dependency would prevent headless deterministic testing."
    }
}

impl.Bind(ref.component("game")) {
    owns = [impl.glob("asteroids/**"), impl.glob("tests/**"), impl.glob("conftest.py")]
    code = [impl.symbol("Game", file = "asteroids/game.py")]
}

impl.Bind(ref.component("game").operation("step")) {
    code = [impl.symbol("Game.step", file = "asteroids/game.py")]
}

impl.Bind(ref.component("game").operation("spawn_asteroids")) {
    code = [impl.symbol("Game.spawn_asteroids", file = "asteroids/game.py")]
}

impl.Bind(ref.invariant("screen_wrapping")) {
    verified_by = [impl.file("tests/test_game.py", purpose = "Tests ship and asteroid wrapping at screen edges.")]
}

impl.Bind(ref.invariant("lives_and_game_over")) {
    verified_by = [impl.file("tests/test_game.py", purpose = "Tests life loss, respawn, invulnerability, and game over.")]
}

impl.Bind(ref.requirement("playable_single_player_game")) {
    verified_by = [impl.file("tests/test_game.py", purpose = "Tests thrust, firing, splitting, scoring, and collisions.")]
}
