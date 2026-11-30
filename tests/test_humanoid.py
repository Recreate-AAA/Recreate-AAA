"""The render kit's procedural humanoid: its skeleton, its mesh, and a gait whose feet stay where they land."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from bench_builder import render_kit as rk

ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN_THREE = sorted(ROOT.glob("runs/agent-toolchain/*/node_modules/three"))
needs_three = pytest.mark.skipif(not TOOLCHAIN_THREE or shutil.which("node") is None, reason="needs the toolchain's three.js and node")

BONES = ["Hips", "Spine", "Spine1", "Spine2", "Neck", "Head"] + [
    f"{side}{part}" for parts in (("Shoulder", "Arm", "ForeArm", "Hand"), ("UpLeg", "Leg", "Foot", "ToeBase"))
    for side in ("Left", "Right") for part in parts
]


def test_the_animation_reads_no_clock_and_no_random_numbers():
    source = (rk.WEB_ROOT / "humanoid.js").read_text(encoding="utf-8")
    code = re.sub(r"//[^\n]*|/\*.*?\*/", "", source, flags=re.S)
    assert not re.search(r"Math\.random|Date\.now|performance\.now|new Date|requestAnimationFrame", code)
    imports = re.findall(r"""from\s+['"]([^'"]+)['"]""", code)
    assert imports == ["./three.js"]  # the game's own three.js, nothing else


def test_the_readme_and_the_demo_page_describe_the_humanoid():
    readme = (rk.WEB_ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## People: `humanoid.js`", 1)[1].split("\n## ", 1)[0]
    assert "createHumanoid" in section and "gaitFor" in section and len(section.strip().splitlines()) <= 30
    demo = rk.PACKAGE_ROOT / "demo"
    assert "humanoid-main.js" in (demo / "humanoid.html").read_text(encoding="utf-8")
    main = (demo / "humanoid-main.js").read_text(encoding="utf-8")
    assert "../lib/render-kit/humanoid.js" in main and "../lib/render-kit/look.js" in main
    assert "dataset.ready" in main and "__result" in main and "params.get('t')" in main and "params.get('cam')" in main


def _site(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    (site / "lib").mkdir(parents=True)
    for name in ("three.module.js", "three.core.js"):
        shutil.copy2(TOOLCHAIN_THREE[-1] / "build" / name, site / "lib" / name)
    kit = site / "lib" / "render-kit"
    shutil.copytree(rk.WEB_ROOT, kit)
    rk._write_three_shim(kit, "../three.module.js")
    return site


def _node(site: Path, script: str) -> dict:
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=site, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout)


_PRELUDE = """
  const THREE = await import('./lib/three.module.js');
  const { createHumanoid, gaitFor, BONE_NAMES } = await import('./lib/render-kit/humanoid.js');
  const DT = 1 / 60;
  const matrices = (h) => { h.root.updateMatrixWorld(true); return h.skeleton.bones.flatMap((bone) => bone.matrixWorld.toArray()); };
  // The shoe vertices of each foot (the left side is at -x in the bind pose).
  const shoes = (h) => { const g = h.mesh.geometry, group = g.groups.find((x) => x.materialIndex === 4), out = { left: new Set(), right: new Set() };
    for (let i = group.start; i < group.start + group.count; i++) { const v = g.index.array[i]; out[g.attributes.position.getX(v) < 0 ? 'left' : 'right'].add(v); }
    return out; };
"""


@needs_three
def test_one_skinned_mesh_on_a_named_skeleton_shared_between_equal_people(tmp_path):
    out = _node(_site(tmp_path), _PRELUDE + """
      const a = createHumanoid({ seed: 1 }), b = createHumanoid({ seed: 2, colors: { top: 0xff0000 } });
      const tall = createHumanoid({ height: 1.9, build: 0.9, hair: 'long', sleeves: 'short' }), bald = createHumanoid({ hair: 'none' });
      const g = a.mesh.geometry, p = g.attributes.position, box = new THREE.Box3().setFromBufferAttribute(p);
      const weights = g.attributes.skinWeight; let worst = 0;
      for (let i = 0; i < weights.count; i++) worst = Math.max(worst, Math.abs(weights.getX(i) + weights.getY(i) + weights.getZ(i) + weights.getW(i) - 1));
      // outward faces: the mesh encloses a positive volume about the size of a person
      let volume = 0; const u = new THREE.Vector3(), v = new THREE.Vector3(), w = new THREE.Vector3(), index = g.index.array;
      for (let i = 0; i < index.length; i += 3) { u.fromBufferAttribute(p, index[i]); v.fromBufferAttribute(p, index[i + 1]); w.fromBufferAttribute(p, index[i + 2]); volume += u.dot(v.cross(w)) / 6; }
      const toe = new THREE.Vector3(), ankle = new THREE.Vector3(); a.root.updateMatrixWorld(true);
      a.bones.LeftToeBase.getWorldPosition(toe); a.bones.LeftFoot.getWorldPosition(ankle);
      const before = g.attributes.position.version; let disposed = 0; g.addEventListener('dispose', () => disposed++);
      a.dispose(); const afterOne = disposed; b.dispose();
      console.log(JSON.stringify({
        names: a.skeleton.bones.map((bone) => bone.name), exported: BONE_NAMES, skinned: a.mesh.isSkinnedMesh === true, children: a.root.children.length,
        materials: a.mesh.material.map((m) => m.type), vertexColors: a.mesh.material.every((m) => m.vertexColors), shadows: [a.mesh.castShadow, a.mesh.receiveShadow],
        triangles: [a.triangles, tall.triangles, bald.triangles], counted: g.index.count / 3, box: [...box.min.toArray(), ...box.max.toArray()], volume, worst,
        sharedGeometry: a.mesh.geometry === b.mesh.geometry, ownSkeleton: a.skeleton !== b.skeleton && a.bones.Hips !== b.bones.Hips,
        sharedSkin: a.mesh.material[0] === b.mesh.material[0], ownTop: a.mesh.material[2] !== b.mesh.material[2],
        otherGeometry: tall.mesh.geometry !== a.mesh.geometry && bald.mesh.geometry !== a.mesh.geometry,
        facesMinusZ: toe.z < ankle.z, leftIsMinusX: toe.x < 0, disposed: [afterOne, disposed], tallBox: new THREE.Box3().setFromBufferAttribute(tall.mesh.geometry.attributes.position).max.y,
      }));
    """)
    assert out["names"] == [f"mixamorig{name}" for name in BONES] == out["exported"]
    assert out["skinned"] and out["children"] == 2  # the hips bone and the mesh
    assert set(out["materials"]) == {"MeshStandardMaterial"} and out["vertexColors"] and out["shadows"] == [True, True]
    assert all(2000 <= count <= 4000 for count in out["triangles"]) and out["counted"] == out["triangles"][0]
    min_x, min_y, min_z, max_x, max_y, max_z = out["box"]
    assert min_y == pytest.approx(0, abs=0.002) and max_y == pytest.approx(1.75, abs=0.02)  # feet on the ground, 1.75 m tall
    assert max_x == pytest.approx(-min_x, abs=1e-6) and 1.6 < max_x - min_x < 1.9  # a T-pose: arm span about the height
    # faces outward (a positive volume; parts overlap, so more than a body's 70 litres); weights sum to one
    assert 0.06 < out["volume"] < 0.12 and out["worst"] < 1e-5
    assert out["tallBox"] == pytest.approx(1.9, abs=0.02)
    assert out["sharedGeometry"] and out["ownSkeleton"] and out["sharedSkin"] and out["ownTop"] and out["otherGeometry"]
    assert out["facesMinusZ"] and out["leftIsMinusX"]
    assert out["disposed"] == [0, 1]  # the shared geometry goes with its last user


@needs_three
def test_the_same_steps_give_the_same_pose(tmp_path):
    out = _node(_site(tmp_path), _PRELUDE + """
      const run = (seed) => { const h = createHumanoid({ seed }); const target = new THREE.Vector3(2, 1.5, -3); let finite = true;
        const script = [[0, { speed: 1.4 }], [90, { speed: 5, turn: 0.6 }], [200, { speed: 0, turn: 0, action: 'wave', lookAt: target }], [280, { action: 'point' }],
          [330, { action: 'aim', aimPitch: 0.3, lookAt: null }], [380, { action: 'talk', speed: 1 }], [450, { action: 'crouch', speed: 0.8 }], [520, { action: 'sit', speed: 0 }],
          [600, { action: 'hit' }], [640, { action: 'fall' }], [760, { action: 'none', speed: -0.8 }], [900, { speed: 0, turn: 1.5 }]];
        const frames = [];
        for (let i = 0; i < 1000; i++) {
          for (const [at, state] of script) if (at === i) h.set(state);
          const dt = [1 / 60, 1 / 30, 1 / 120, 0.021, 0][i % 5];
          h.root.rotation.y += h._turn * dt; h.root.translateZ(-h._speed * dt);
          h.update(dt);
          const m = matrices(h); finite = finite && m.every(Number.isFinite);
          if (i % 50 === 49) frames.push(m);
        }
        return { frames, finite }; };
      const a = run(7), b = run(7), c = run(8);
      const differs = (x, y) => x.frames.some((frame, i) => frame.some((value, j) => value !== y.frames[i][j]));
      const still = createHumanoid({ seed: 3 }); still.update(DT); const before = matrices(still); still.update(0); still.update(NaN);
      console.log(JSON.stringify({ finite: a.finite && c.finite, same: !differs(a, b), seedMatters: differs(a, c), frames: a.frames.length,
        zeroStepHolds: matrices(still).every((value, i) => value === before[i]) }));
    """)
    assert out["finite"] and out["frames"] == 20
    assert out["same"], "two people with the same seed and the same calls must have identical bone matrices"
    assert out["seedMatters"] and out["zeroStepHolds"]


@needs_three
@pytest.mark.parametrize("speed,turn", [(0.8, 0), (1.4, 0), (2.0, 0), (3.5, 0), (6.0, 0), (1.4, 0.8), (3.5, -1.0)])
def test_planted_feet_stay_put_and_the_pelvis_rides_over_them(tmp_path, speed, turn):
    out = _node(_site(tmp_path), _PRELUDE + f"const SPEED = {speed}, TURN = {turn};" + """
      const h = createHumanoid({ seed: 4 }), sole = shoes(h), v = new THREE.Vector3(), hip = new THREE.Vector3(), knee = new THREE.Vector3(), ankle = new THREE.Vector3();
      h.set({ speed: SPEED, turn: TURN });
      const stats = { slide: 0, low: [9, -9], pelvis: [9, -9], steps: 0, kneeBehind: 0, flight: 0, both: 0, frames: 0, strideSum: 0, strides: 0 };
      const planted = { left: null, right: null }; let lastLeft = null;
      for (let i = 0; i < 60 * 10; i++) {
        h.root.rotation.y += TURN * DT; h.root.translateZ(-SPEED * DT);   // the game moves the root as it reports
        h.update(DT);
        h.root.updateMatrixWorld(true);
        for (const [side, name] of [['left', 'Left'], ['right', 'Right']]) {
          const toe = h.bones[`${name}ToeBase`].getWorldPosition(v);
          if (!h.footDown[side]) { planted[side] = null; }
          else {
            if (!planted[side]) { planted[side] = toe.clone(); if (i > 120) { stats.steps++; if (side === 'left') { if (lastLeft !== null) { stats.strideSum += lastLeft.distanceTo(toe); stats.strides++; } lastLeft = toe.clone(); } } }
            stats.slide = Math.max(stats.slide, Math.hypot(toe.x - planted[side].x, toe.z - planted[side].z));
            let low = 9; for (const id of sole[side]) low = Math.min(low, h.mesh.getVertexPosition(id, v).y);
            stats.low[0] = Math.min(stats.low[0], low); stats.low[1] = Math.max(stats.low[1], low);
          }
          // the knee never folds backwards: seen from the person, it stays in front of the line from hip to ankle
          for (const [bone, point] of [['UpLeg', hip], ['Leg', knee], ['Foot', ankle]]) h.root.worldToLocal(h.bones[name + bone].getWorldPosition(point));
          const f = (knee.y - hip.y) / (ankle.y - hip.y || 1), lineZ = hip.z + (ankle.z - hip.z) * f;
          stats.kneeBehind = Math.max(stats.kneeBehind, knee.z - lineZ);
        }
        if (i < 180) continue;                               // steady gait from here
        stats.frames++; stats.flight += !h.footDown.left && !h.footDown.right; stats.both += h.footDown.left && h.footDown.right;
        const y = h.bones.Hips.position.y; stats.pelvis[0] = Math.min(stats.pelvis[0], y); stats.pelvis[1] = Math.max(stats.pelvis[1], y);
      }
      console.log(JSON.stringify({ ...stats, gait: gaitFor(SPEED, 1.75), stride: stats.strideSum / Math.max(1, stats.strides) }));
    """)
    gait = out["gait"]
    assert out["steps"] >= 8
    assert out["slide"] < 0.02, f"a planted foot moved {out['slide'] * 100:.1f} cm over the ground"
    assert -0.01 < out["low"][0] and out["low"][1] < 0.01, f"the stance foot's sole was at {out['low']} m"
    assert out["kneeBehind"] < 0.005
    low, high = out["pelvis"]
    assert 0.44 * 1.75 < low and high < 0.57 * 1.75 and 0.008 < high - low < 0.11  # bobs, a few centimetres
    if not turn:
        assert out["stride"] == pytest.approx(gait["strideLength"], rel=0.03)  # the feet land a stride apart
    assert gait["stepLength"] * gait["cadence"] == pytest.approx(speed)
    if speed <= 2.0:
        assert out["flight"] == 0 and out["both"] > 0  # walking: always a foot down, sometimes both
    else:
        assert out["flight"] > 0 and out["both"] == 0  # running: a flight phase


@needs_three
def test_standing_still_keeps_both_feet_down_and_actions_change_the_pose(tmp_path):
    out = _node(_site(tmp_path), _PRELUDE + """
      const head = new THREE.Vector3(), hand = new THREE.Vector3(), other = new THREE.Vector3();
      const settle = (state, seconds = 2.5) => { const h = createHumanoid({ seed: 5 }); h.set(state); for (let i = 0; i < seconds * 60; i++) h.update(DT); h.root.updateMatrixWorld(true); return h; };
      const idle = settle({}), sole = shoes(idle); let low = 9, high = -9, moved = 0; const first = matrices(idle);
      for (let i = 0; i < 240; i++) { idle.update(DT); for (const side of ['left', 'right']) { let y = 9; for (const id of sole[side]) y = Math.min(y, idle.mesh.getVertexPosition(id, head).y); low = Math.min(low, y); high = Math.max(high, y); } }
      matrices(idle).forEach((value, i) => { moved = Math.max(moved, Math.abs(value - first[i])); });
      const at = (h, bone) => h.bones[bone].getWorldPosition(new THREE.Vector3()).toArray();
      const wave = settle({ action: 'wave' }), point = settle({ action: 'point' }), aim = settle({ action: 'aim' }), crouch = settle({ action: 'crouch' });
      const sit = settle({ action: 'sit' }), fall = settle({ action: 'fall' }), stood = settle({});
      const look = settle({ lookAt: new THREE.Vector3(-5, 1.6, -5) }); const nose = new THREE.Vector3(0, 0, -1).transformDirection(look.bones.Head.matrixWorld);
      const stopped = settle({ speed: 3 }, 2); stopped.set({ speed: 0 }); for (let i = 0; i < 150; i++) stopped.update(DT);
      console.log(JSON.stringify({ idleDown: idle.footDown, low, high, breathes: moved,
        hips: at(stood, 'Hips'), waveHand: at(wave, 'RightHand'), waveHead: at(wave, 'Head'), pointHand: at(point, 'RightHand'), pointShoulder: at(point, 'RightArm'),
        aimLeft: at(aim, 'LeftHand'), aimRight: at(aim, 'RightHand'), crouchHips: at(crouch, 'Hips'), sitHips: at(sit, 'Hips'), sitKnee: at(sit, 'LeftLeg'),
        fallHips: at(fall, 'Hips'), fallHead: at(fall, 'Head'), nose: nose.toArray(), stoppedDown: stopped.footDown, stoppedFeet: [at(stopped, 'LeftFoot'), at(stopped, 'RightFoot')] }));
    """)
    assert out["idleDown"] == {"left": True, "right": True}
    assert -0.005 < out["low"] and out["high"] < 0.005  # soles on the ground
    assert 0.001 < out["breathes"] < 0.05  # idle is alive but small
    hips = out["hips"][1]
    assert 0.94 < hips < 0.98
    assert out["waveHand"][1] > out["waveHead"][1] and out["waveHand"][0] > 0.25  # right hand up beside the head
    assert out["pointHand"][2] < out["pointShoulder"][2] - 0.5 and abs(out["pointHand"][1] - out["pointShoulder"][1]) < 0.1  # arm out in front
    assert out["aimLeft"][2] < -0.3 and out["aimRight"][2] < -0.3 and abs(out["aimLeft"][0] - out["aimRight"][0]) < 0.12  # hands together ahead
    assert hips - 0.45 < out["crouchHips"][1] < hips - 0.25
    assert out["sitHips"][1] == pytest.approx(0.26 * 1.75 + 0.085 * 1.75, abs=0.02) and out["sitKnee"][2] < -0.3  # on a chair, knees forward
    assert out["fallHips"][1] < 0.2 and out["fallHead"][1] < 0.25 and out["fallHead"][2] > 0.8  # on the ground, head behind the feet
    assert out["nose"][0] < -0.4 and out["nose"][2] < -0.4  # looks left and ahead at the target
    assert out["stoppedDown"] == {"left": True, "right": True}
    assert all(abs(foot[2]) < 0.12 for foot in out["stoppedFeet"])  # the feet come together after stopping
