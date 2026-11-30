// Minimal story game for replay_compare tests: hold D to walk right, press E at the door.
// Story rules and checkpoint states come from story.json, which FixtureBrowser in
// tests/test_fast_verification.py models in Python. Beats go through window.__gameBeats.
(async () => {
  const story = await (await fetch("story.json")).json();
  const canvas = document.querySelector("canvas");
  const context = canvas.getContext("2d");
  const beat = item => (window.__gameBeats = window.__gameBeats || []).push(item);
  const objectiveFor = stage => stage < 2 ? story.text.start : stage < 4 ? story.text.after_door : story.text.exit_objective;
  const state = {x: 0, stage: 0, objective: "", line: ""};
  const setObjective = text => { state.objective = text; beat({kind: "objective", text}); };
  const say = (kind, text) => { state.line = text; beat({kind, text}); };

  const requested = new URLSearchParams(location.search).get("checkpoint");
  const restored = story.checkpoints[requested];
  if (restored) {
    state.x = restored.x;
    state.stage = restored.stage;
    beat({kind: "checkpoint", id: requested});
  }
  setObjective(objectiveFor(state.stage));

  const held = new Set();
  addEventListener("keydown", event => {
    held.add(event.code);
    if (event.code === "KeyE" && state.stage === 1) {
      state.stage = 2;
      beat({kind: "interaction", id: "gameplay.door_opens"});
      setObjective(story.text.after_door);
    }
  });
  addEventListener("keyup", event => held.delete(event.code));

  let last = performance.now();
  const frame = now => {
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    if (held.has("KeyD")) {
      state.x += story.speed * dt;
      if (state.stage < 2) state.x = Math.min(state.x, story.door_x);
    }
    if (state.stage === 0 && state.x >= story.prompt_x) { state.stage = 1; say("prompt", story.text.prompt); }
    if (state.stage === 2 && state.x >= story.subtitle_x) { state.stage = 3; say("subtitle", story.text.subtitle); }
    if (state.stage === 3 && state.x >= story.exit_objective_x) { state.stage = 4; setObjective(story.text.exit_objective); }
    if (state.stage === 4 && state.x >= story.exit_x) { state.stage = 5; say("interaction", story.text.exit); }

    context.fillStyle = "#1d2330";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = state.stage < 2 ? "#a33" : "#3a3";
    context.fillRect(40 + story.door_x * 6, 120, 8, 160);
    context.fillStyle = "#ffd200";
    context.fillRect(40 + state.x * 6, 240, 16, 40);
    context.font = "18px sans-serif";
    context.fillText(state.objective, 380, 40);
    context.fillStyle = "#9ef";
    context.fillText(state.line, 40, 330);
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
})();
