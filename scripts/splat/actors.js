// The figures of a recording as bodies (actors.json, written by actors.py, and the models scripts.splat_build had made):
//
//   const actors = await loadActors(THREE, player, moving);   // null when the build has no figure with a model
//   if (actors) scene.add(actors);
//   actors.show(seconds, dt, camera);                          // every frame, after player.step and moving.show
//
// actors.json has, for each figure, where it stood, which way it faced and where each of its limbs pointed, frame
// by frame, as a pose model read them from the recording. Here those directions are put on the model's own
// skeleton (bones named as Mixamo names them): a bone is turned, from its rest pose, by the least turn that points
// it the way the recording's limb pointed. No clip is baked and no skeleton is assumed beyond the names, so any
// rigged model of the figure can stand in.
//
// A figure that is not the player does what it did in the recording, at the time it did it: `seconds` is the
// game's time since its start. One the player is up against (`role` "opponent" in actors.json: a figure, or a thing
// that stayed flat pictures) does so only while the player is where the recording had them; after that it is on its
// own, and does what it did when the player was as far from it as now (see `stand`). `gbb-hit` on the window says
// when a hand or what it holds reaches the other's body. The player's figure (third-person recordings) stands where the controller has the
// player and is moved by the recording's own motion too, but not by the clock and not by moves bound to keys: at
// every moment it goes on from the recorded frame at which the keys were most as they are now (see `show`). So the
// recording's keys give the recording's motion, a long or involved move as much as a step. `actors.cast` lists them
// ({ data, root, bones, pose(seconds, weight), cursor }): drive `root` yourself, call `pose` for any moment of a
// figure's recorded motion, set the player's `cursor` (seconds of the recording) to send it somewhere in its own;
// `actors.lights` are the two lamps the figures are lit by. A figure with a model here is taken out of `moving`'s
// flat pictures. Where the recording's view was locked onto a figure (actors.json's `lock`), `player.heading` is
// set to keep the camera on it (`actors.locked`; null it to let go).
import { GLTFLoader } from './lib/loaders/GLTFLoader.js';

const SPINE = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck', 'Head'];
const AIMED = [['Head', 'Neck', 'Head'], ['LeftArm', 'LeftArm', 'LeftForeArm'], ['LeftForeArm', 'LeftForeArm', 'LeftHand'], ['LeftHand', 'LeftHand', 'LeftHandMiddle1'],
  ['RightArm', 'RightArm', 'RightForeArm'], ['RightForeArm', 'RightForeArm', 'RightHand'], ['RightHand', 'RightHand', 'RightHandMiddle1'],
  ['LeftUpLeg', 'LeftUpLeg', 'LeftLeg'], ['LeftLeg', 'LeftLeg', 'LeftFoot'], ['LeftFoot', 'LeftFoot', 'LeftToeBase'],
  ['RightUpLeg', 'RightUpLeg', 'RightLeg'], ['RightLeg', 'RightLeg', 'RightFoot'], ['RightFoot', 'RightFoot', 'RightToeBase']];      // limb in actors.json, the bone it turns, the bone it points at

export async function loadActors(THREE, player, moving, base = './') {
  const listed = await fetch(base + 'actors.json').then(r => (r.ok ? r.json() : null)).catch(() => null);
  const wanted = listed ? listed.actors.filter(a => a.model) : [];
  // What the player is up against need not be a figure: a thing that stayed flat pictures (moving.js) can be an opponent too.
  const pictures = listed && moving ? listed.actors.filter(a => a.flat && a.role === 'opponent' && moving.children[a.thing]).map(data => ({ data, flat: moving.children[data.thing] })) : [];
  if (!wanted.length && !pictures.length) return null;
  const finder = t => {                      // the frame of some recorded motion at or before a moment, and how far to the next
    let last = 0;
    return seconds => {
      let k = last; if (t[k] > seconds) k = 0;
      while (k + 1 < t.length && t[k + 1] <= seconds) k++;
      last = k; const gap = t[Math.min(k + 1, t.length - 1)] - t[k];
      return [k, gap > 0 && gap <= 0.5 ? Math.min(1, Math.max(0, (seconds - t[k]) / gap)) : 0];
    };
  };
  for (const picture of pictures) picture.at = finder(picture.data.t);
  // An opponent, body or flat picture. While the player is about where the recording had them it does what it did, when
  // it did it, where it did it. Once the player is somewhere else (further from it or nearer than then, by a metre or a
  // quarter), or the recording has run out, it is on its own: it goes on from the recorded moment at which the player
  // was as far from it as now (and, for a body, its pose nearest the present one), comes at the player or backs off
  // and circles as fast as it did then, toward wherever the player now is, and faces as it then faced from the line
  // between them. So it closes in when the player is far, as it did, and does up close what it did up close.
  const stand = (who, data, seconds, dt, me, pose = () => 0) => {
    const t = data.t, mix = (row, k, u) => row[k] + (row[Math.min(k + 1, t.length - 1)] - row[k]) * u, end = t[t.length - 1];
    if (!who.free) {
      const [k, u] = who.at(seconds), x = mix(data.x, k, u), z = mix(data.z, k, u);
      if (!data.apart || (seconds <= end + 0.1 && Math.abs(Math.hypot(me.x - x, me.z - z) - mix(data.apart, k, u)) <= Math.max(1, 0.25 * data.apart[k]))) return { x, z, k, u, seconds, free: false };
      who.free = true; who.spot = { x, z }; who.cursor = Math.min(seconds, end);
    }
    const apart = Math.max(1e-6, Math.hypot(me.x - who.spot.x, me.z - who.spot.z)), unlike = j => Math.abs(apart - data.apart[j]) / 2;
    who.cursor += dt; let [k] = who.at(who.cursor);
    const here = who.cursor > end ? Infinity : Math.min(...[-3, -2, -1, 0, 1, 2, 3].map(d => unlike(Math.max(0, Math.min(t.length - 1, k + d)))));
    let best = here, to = k;
    for (let j = 0; j < t.length - 8; j++) { const sum = unlike(j) + pose(j, k); if (sum < best) { best = sum; to = j; } }
    who.turned = Math.abs(t[to] - who.cursor) > 0.25 && best + 0.5 < here && (here === Infinity || seconds - (who.went ?? -1e9) > 0.33);
    if (who.turned) { who.cursor = t[to]; k = to; who.went = seconds; }
    const ux = (me.x - who.spot.x) / apart, uz = (me.z - who.spot.z) / apart, on = apart > 0.6 || data.toward[k] < 0 ? data.toward[k] : 0;      // (not through the player)
    who.spot.x += (on * ux - data.aside[k] * uz) * dt; who.spot.z += (on * uz + data.aside[k] * ux) * dt;
    for (const other of [...cast, ...pictures]) {      // (and not into another that is on its own: each keeps a body's width, so several do not end up as one)
      if (other === who || !other.free || !other.spot) continue;
      const dx = who.spot.x - other.spot.x, dz = who.spot.z - other.spot.z, gap = Math.hypot(dx, dz), room = 0.25 * ((data.height || 1.8) + (other.data.height || 1.8));
      if (gap < room && gap > 1e-6) { who.spot.x += dx * (room - gap) / gap; who.spot.z += dz * (room - gap) / gap; }
    }
    return { x: who.spot.x, z: who.spot.z, k, u: 0, seconds: who.cursor, free: true, line: Math.atan2(ux, -uz) };
  };
  const V = () => new THREE.Vector3(), Q = () => new THREE.Quaternion(), loader = new GLTFLoader();
  const group = new THREE.Group(), cast = [], third = player.numbers.view === 'third';
  const frame = (across, up) => {            // a turn from two directions: x along `across` as far as it is square to `up`, y along `up`
    const y = up.clone().normalize(), x = across.clone().addScaledVector(y, -across.dot(y)).normalize(), z = V().crossVectors(x, y);
    return Q().setFromRotationMatrix(new THREE.Matrix4().makeBasis(x, y, z));
  };
  for (const data of wanted) {
    const gltf = await loader.loadAsync(base + data.model), model = gltf.scene, bones = {};
    model.traverse(o => {
      if (o.isBone) bones[o.name.replace(/^mixamorig:?/, '')] = o;
      if (o.isMesh) {                        // lit by `actors.lights` below. A metal is drawn as a painted surface: mirrors need a surrounding to show
        o.material.metalnessMap = null; o.material.metalness = 0; o.material.color.multiply(new THREE.Color(...(data.tint || [1, 1, 1])));
        o.frustumCulled = false;
      }
    });
    if (!['Hips', 'LeftUpLeg', 'RightUpLeg', 'LeftArm', 'RightArm'].every(name => bones[name])) continue;       // not a skeleton this can drive
    // Stood up as the game has figures: y up, facing -z, feet on the ground, as tall as the recording's figure.
    const fit = new THREE.Group(), root = new THREE.Group(); fit.add(model); root.add(fit); model.updateMatrixWorld(true);
    const where = name => bones[name].getWorldPosition(V());
    const side = where('RightUpLeg').sub(where('LeftUpLeg')), rise = where(bones.Head ? 'Head' : 'Spine').sub(where('Hips'));
    fit.quaternion.copy(frame(side, rise)).invert(); fit.updateMatrixWorld(true);
    // (Measured on the bones: a skinned mesh's own box says nothing of how large its skeleton draws it.)
    const sole = () => Math.min(...['LeftToeBase', 'RightToeBase', 'LeftFoot', 'RightFoot'].filter(name => bones[name]).map(name => where(name).y));
    const tall = () => bones.HeadTop_End ? where('HeadTop_End').y - sole() : (where(bones.Head ? 'Head' : 'Spine').y - sole()) / 0.9;
    fit.scale.setScalar(data.height / Math.max(1e-6, tall())); fit.updateMatrixWorld(true);
    const hips = where('Hips'); fit.position.set(-hips.x, 0.03 * data.height - sole(), -hips.z); root.updateMatrixWorld(true);
    // The rest pose, in the figure's own frame: each bone's turn, and where each limb points.
    const rest = {}, joint = {};
    for (const name in bones) { rest[name] = { local: bones[name].quaternion.clone(), turn: bones[name].getWorldQuaternion(Q()), at: bones[name].position.clone() }; joint[name] = where(name); }
    const between = (a, b) => joint[a].clone().add(joint[b]).multiplyScalar(0.5);
    const shoulders = between('LeftArm', 'RightArm'), thighs = between('LeftUpLeg', 'RightUpLeg'), spine = shoulders.clone().sub(thighs);
    const chest = ['Spine2', 'Spine1', 'Spine'].find(name => bones[name]);
    const trunk = { Hips: frame(joint.RightUpLeg.clone().sub(joint.LeftUpLeg), spine).invert(), [chest]: frame(joint.RightArm.clone().sub(joint.LeftArm), spine).invert() };
    const aims = AIMED.filter(([, bone, toward]) => bones[bone] && bones[toward]).map(([limb, bone, toward]) => ({ limb, bone, rest: joint[toward].clone().sub(joint[bone]).normalize() }));
    const order = Object.keys(bones).filter(name => name === 'Hips' || name === chest || aims.some(a => a.bone === name));       // parents before children, as the model lists them
    const actor = { data, root, bones, hip: joint.Hips.y, mixer: null, clips: {}, weights: {}, facing: null, fade: { left: 0, from: null } };
    const t = data.t, part = (name, k, u) => {
      const row = data.parts[name]; if (!row) return null;
      const a = V().fromArray(row, 3 * k), b = V().fromArray(row, 3 * Math.min(k + 1, t.length - 1));
      if (a.lengthSq() < 0.25) return b.lengthSq() < 0.25 ? null : b;
      return b.lengthSq() < 0.25 ? a : a.lerp(b, u).normalize();
    };
    actor.at = finder(t);
    // The recorded pose at a moment, over whatever pose the bones have (the rest pose, or a clip's), by `weight`.
    actor.pose = (seconds, weight = 1) => {
      const [k, u] = actor.at(seconds), turn = root.getWorldQuaternion(Q());
      const set = (name, own) => {           // the bone's turn in the figure's frame -> its own turn under its parent as it now is
        const bone = bones[name], above = bone.parent.getWorldQuaternion(Q()).invert().multiply(turn).multiply(own);
        bone.quaternion.slerp(above, weight);
      };
      for (const name of order) {
        if (trunk[name]) {
          const across = part(name === 'Hips' ? 'HipsAcross' : 'ChestAcross', k, u), up = part('Spine', k, u);
          if (across && up) set(name, frame(across, up).multiply(trunk[name]).multiply(rest[name].turn));
          if (name === 'Hips') {             // and as high above the ground as the recording's hips
            const high = data.hip[k] + (data.hip[Math.min(k + 1, t.length - 1)] - data.hip[k]) * u, lift = Math.max(0.2, Math.min(1.3, high / actor.hip)) - 1;
            const rise = V().set(0, lift * actor.hip, 0).applyQuaternion(bones.Hips.parent.getWorldQuaternion(Q()).invert()).divideScalar(bones.Hips.parent.getWorldScale(V()).y);
            bones.Hips.position.lerp(rise.add(rest.Hips.at), weight);
          }
        }
        for (const aim of aims) if (aim.bone === name) {
          const toward = part(aim.limb, k, u);
          if (toward) set(name, Q().setFromUnitVectors(aim.rest, toward).multiply(rest[name].turn));
        }
      }
    };
    actor.rested = () => { for (const name in bones) { bones[name].quaternion.copy(rest[name].local); bones[name].position.copy(rest[name].at); } };
    if (data.role === 'player' && third) {
      // Moved by the recording's own motion, chosen by the keys (see `show`). The model's clips stand in only where the
      // recording has nothing like what the keys ask for.
      actor.mixer = new THREE.AnimationMixer(model); actor.down = {}; actor.holding = new Set(); actor.cursor = null; actor.fade = { left: 0, from: null };
      for (const [name, file] of Object.entries(data.clips || {})) {
        const clip = await loader.loadAsync(base + file).then(g => g.animations[0]).catch(() => null);
        if (clip) { actor.clips[name] = actor.mixer.clipAction(clip); actor.clips[name].play(); actor.weights[name] = name === 'idle' ? 1 : 0; actor.clips[name].setEffectiveWeight(actor.weights[name]); }
      }
      const went = (key, down) => { if (!(data.keys || []).includes(key)) return; if (down) { actor.down[key] = group.now; actor.holding.add(key); } else actor.holding.delete(key); };
      addEventListener('keydown', e => { if (!e.repeat) went(e.code, true); }); addEventListener('keyup', e => went(e.code, false));
      addEventListener('mousedown', e => went('mouse:' + e.button, true)); addEventListener('mouseup', e => went('mouse:' + e.button, false));
    }
    actor.kept = () => ({ turns: order.map(name => bones[name].quaternion.clone()), hips: bones.Hips.position.clone() });       // the pose the bones have, to ease out of
    actor.eased = (kept, part) => { order.forEach((name, i) => bones[name].quaternion.slerp(kept.turns[i], part)); bones.Hips.position.lerp(kept.hips, part); };
    group.add(root); cast.push(actor);
    if (moving && moving.children[data.thing]) moving.children[data.thing].userData.gone = true;
  }
  if (!cast.length && !pictures.length) return null;
  if (moving) for (const flat of moving.children.filter(c => c.userData.gone)) moving.remove(flat);
  // The place is splats and has no lamps. The figures get an even light of their own, so that a model shows its form
  // and its own colours: brighter from above, and a little from one side. `data.tint` in actors.json scales a model's colours.
  const above = new THREE.HemisphereLight(0xffffff, 0x707070, 2.4), aside = new THREE.DirectionalLight(0xffffff, 1.0); aside.position.set(0.4, 1, 0.6);
  group.add(above, aside); group.lights = [above, aside];
  // A view that followed another figure instead of the look inputs (actors.py found which, and how far to the side
  // of it the view pointed): the camera is turned toward that figure as it stands now, not as the recording turned.
  const aimed = listed.lock && third ? (cast.find(a => a.data.thing === listed.lock.thing && !a.mixer) || pictures.find(p => p.data.thing === listed.lock.thing)) : null;      // (a figure, or what stayed flat pictures: a boss need not be a person)
  if (aimed) {
    const C = player.numbers, track = await fetch(base + C.heading_track).then(r => (r.ok ? r.json() : null)).catch(() => null);
    const pitched = seconds => {             // how high the view pointed stays the recording's, at that moment
      if (!track) return 0;
      let k = 0; while (k + 1 < track.t.length && track.t[k + 1] <= seconds) k++;
      const n = Math.min(k + 1, track.t.length - 1), u = track.t[n] > track.t[k] ? Math.min(1, Math.max(0, (seconds - track.t[k]) / (track.t[n] - track.t[k]))) : 0;
      return track.pitch[k] + (track.pitch[n] - track.pitch[k]) * u;
    };
    const stands = (aimed.root || aimed.flat).position;
    group.locked = (state, seconds = 0) => [Math.atan2(stands.x - state.x, -(stands.z - state.z)) + listed.lock.offset,
      pitched(seconds - (C.lead_frames || 0) / 30)];
    player.heading = group.locked;
  }
  group.blow = 6; group.cast = cast; group.pictures = pictures;       // the opponents that are flat pictures: { data, flat (moving's mesh), free, spot }
  group.show = (seconds, dt = 0, camera = null) => {
    group.now = seconds; const me = player.shown();
    for (const picture of pictures) {        // a flat opponent on its own: its picture of that recorded moment, stood where `stand` has it, turned to the camera
      const at = stand(picture, picture.data, seconds, dt, me), flat = picture.flat;
      if (!at.free) continue;                // (as recorded: moving.show has done it)
      const row = flat.userData.seen[at.k], sheet = flat.userData.sheets[row.sheet];
      const grown = picture.data.grown || 1;     // (as large as it is at the distance its feet give it, standing on the floor)
      flat.visible = true; flat.position.set(at.x, row.size[1] * grown / 2, at.z); flat.scale.set(row.size[0] * grown, row.size[1] * grown, 1); if (camera) flat.quaternion.copy(camera.quaternion);
      flat.material.map = sheet; sheet.repeat.set(row.cell[2], row.cell[3]); sheet.offset.set(row.cell[0], 1 - row.cell[1] - row.cell[3]);
    }
    for (const actor of cast) {
      const data = actor.data, root = actor.root;
      if (!actor.mixer) {                    // as the recording had it at that moment, or, an opponent on its own, as `stand` has it
        const limbs = ['LeftUpLeg', 'RightUpLeg', 'LeftLeg', 'RightLeg', 'LeftArm', 'RightArm', 'Spine'].map(name => data.parts[name]).filter(Boolean);
        const unlike = (j, k) => { let sum = 0; for (const row of limbs) sum += 1 - (row[3 * j] * row[3 * k] + row[3 * j + 1] * row[3 * k + 1] + row[3 * j + 2] * row[3 * k + 2]); return 0.25 * sum / Math.max(1, limbs.length); };
        const before = actor.kept(), at = stand(actor, data, seconds, dt, me, unlike), n = Math.min(at.k + 1, data.t.length - 1);
        if (actor.turned) actor.fade = { left: 0.15, from: before };
        root.position.set(at.x, data.lift ? data.lift[at.k] + (data.lift[n] - data.lift[at.k]) * at.u : 0, at.z);
        root.rotation.y = -(at.free && data.faced ? at.line + data.faced[at.k] : data.yaw[at.k] + (data.yaw[n] - data.yaw[at.k]) * at.u); root.updateMatrixWorld(true);
        actor.rested(); actor.pose(at.seconds);
        if (actor.fade && actor.fade.left > 0) { actor.eased(actor.fade.from, actor.fade.left / 0.15); actor.fade.left -= dt; }
        continue;
      }
      // The player's figure. Where in its recorded motion it is (`cursor`, seconds of the recording) runs on with the
      // clock while the keys are in the situation the recording's were at that moment: how long ago each key went
      // down, whether it is held, how the figure is going along and across the view. When they are not, it goes on
      // from the recorded moment whose situation is most like the present one (and whose pose is nearest the one it
      // is in). The recording's keys replay the recording's motion; any others get what the recording did when the
      // keys were most like them.
      const q = player.shown(), speed = Math.hypot(q.vx, q.vz), walk = player.numbers.walk_m_s || 1.5, t = data.t, keys = data.keys || [];
      // (how it is going: by where it has got to since the last frame, as the recording's was read, so that a wall it walks into counts)
      const was = actor.was || q, vx = dt > 0 ? (q.x - was.x) / dt : 0, vz = dt > 0 ? (q.z - was.z) / dt : 0; actor.was = { x: q.x, z: q.z };
      const fresh = age => Math.max(0, 1 - age / 1.5), along = vx * Math.sin(q.yaw) - vz * Math.cos(q.yaw), across = vx * Math.cos(q.yaw) + vz * Math.sin(q.yaw);
      const pressed = keys.map(key => fresh(seconds - (actor.down[key] ?? -1e9))), held = keys.map(key => (actor.holding.has(key) ? 1 : 0));
      const going = j => (Math.abs(along - data.going[2 * j]) + Math.abs(across - data.going[2 * j + 1])) / walk;
      const moving = pressed.some(v => v > 0) || held.some(v => v > 0);      // in a key's move the keys say where it is, more than how it is going
      const unlike = j => {
        let sum = going(j) * (moving ? 0.25 : 1);
        for (let i = 0; i < keys.length; i++) sum += 2 * Math.abs(pressed[i] - fresh(data.since[keys[i]][j])) + 0.5 * Math.abs(held[i] - data.held[keys[i]][j]);
        return sum;
      };
      const limbs = ['LeftUpLeg', 'RightUpLeg', 'LeftLeg', 'RightLeg', 'LeftArm', 'RightArm', 'Spine'].map(name => data.parts[name]).filter(Boolean);
      const apart = (j, k) => { let sum = 0; for (const row of limbs) sum += 1 - (row[3 * j] * row[3 * k] + row[3 * j + 1] * row[3 * k + 1] + row[3 * j + 2] * row[3 * k + 2]); return sum / Math.max(1, limbs.length); };
      if (actor.cursor === null) actor.cursor = seconds; else actor.cursor += dt;
      // (how unlike the keys are to where it is: at the best of the few frames either side, so that keys a frame or two early or late change nothing)
      let [k] = actor.at(actor.cursor), here = actor.cursor > t[t.length - 1] ? Infinity : Math.min(...[-3, -2, -1, 0, 1, 2, 3].map(d => unlike(Math.max(0, Math.min(t.length - 1, k + d))))), best = here, to = k;
      for (let j = 0; j < t.length - 8; j++) { const sum = unlike(j) + 0.25 * apart(j, k); if (sum < best) { best = sum; to = j; } }
      const before = actor.kept(), struck = Math.max(-1e9, ...Object.values(actor.down));
      // (it settles for a third of a second after going elsewhere, unless a key has gone down since or the recording has run out)
      if (Math.abs(t[to] - actor.cursor) > 0.25 && best + 0.5 < here && (here === Infinity || seconds - (actor.went ?? -1e9) > 0.33 || struck > (actor.went ?? -1e9))) {
        actor.cursor = t[to]; k = to; actor.went = seconds; actor.fade = { left: 0.15, from: before };
      }
      // The model's clips only for going about in a way the recording never went (backwards, say), and never over a key's move.
      const own = !Object.keys(actor.clips).length || moving || (actor.cursor <= t[t.length - 1] && going(k) <= 0.75);
      if (own !== actor.own) { if (actor.own !== undefined) actor.fade = { left: 0.15, from: before }; actor.own = own; }
      if (own) {
        const [, u] = actor.at(actor.cursor), n = Math.min(k + 1, t.length - 1), want = q.yaw + data.turned[k] + (((data.turned[n] - data.turned[k] + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI) * u;
        const turn = ((want - (actor.facing ?? want) + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
        actor.facing = (actor.facing ?? want) + Math.sign(turn) * Math.min(Math.abs(turn), 12 * Math.max(dt, 1e-3));      // faces as the recording's did, from the view
        const c = Math.cos(q.yaw), sn = Math.sin(q.yaw), right = data.carried[2 * k], ahead = data.carried[2 * k + 1];     // and is carried as a move carried it there
        player.state.x += (right * c + ahead * sn) * dt; player.state.z += (right * sn - ahead * c) * dt;
      } else if (speed > 0.3) {
        const want = Math.atan2(q.vx, -q.vz), turn = ((want - (actor.facing ?? want) + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
        actor.facing = (actor.facing ?? want) + Math.sign(turn) * Math.min(Math.abs(turn), 12 * dt);
      }
      root.position.set(q.x, own && data.lift ? data.lift[k] : 0, q.z); root.rotation.y = -(actor.facing ?? q.yaw); root.updateMatrixWorld(true);
      if (own) { actor.rested(); actor.pose(actor.cursor); }
      else {
        const fast = player.numbers.sprint_m_s || 2 * walk, share = { idle: speed < 0.3 ? 1 : 0, walk: speed >= 0.3 && speed < (walk + fast) / 2 ? 1 : 0, run: speed >= (walk + fast) / 2 ? 1 : 0 };
        if (!actor.clips.run) share.walk += share.run;
        for (const name in actor.clips) { actor.weights[name] += ((share[name] || 0) - actor.weights[name]) * Math.min(1, 8 * dt); actor.clips[name].setEffectiveWeight(actor.weights[name]); }
        if (actor.clips.walk) actor.clips.walk.timeScale = Math.max(0.6, Math.min(1.6, speed / walk));
        if (actor.clips.run) actor.clips.run.timeScale = Math.max(0.6, Math.min(1.6, speed / fast));
        actor.mixer.update(dt);
      }
      if (actor.fade.left > 0) { actor.eased(actor.fade.from, actor.fade.left / 0.15); actor.fade.left -= dt; }
    }
    // A hit, for a game to make something of: a hand of the player's figure or of an opponent, or the end of what it holds
    // (taken as `data.reach` metres, 0.6 unless set, on from the hand along the forearm), within 0.4 m of the other's
    // trunk while it is going at more than `actors.blow` m/s (6, over three frames: a pose read from pictures trembles,
    // and a hand that happens to be near is not a blow). `gbb-hit` on the window, with { by, on } (things' numbers;
    // 'player' where the player has no figure), where, and how fast.
    const struck = (a, x, z, tall, on) => {
      if (a.fade.left > 0) { a.tips = {}; return; }      // (easing from one recorded moment into another is not a swing)
      for (const side of ['Left', 'Right']) {
        const hand = a.bones[side + 'Hand'], fore = a.bones[side + 'ForeArm']; if (!hand || !fore) continue;
        const h = hand.getWorldPosition(V()), tip = h.clone().sub(fore.getWorldPosition(V())).normalize().multiplyScalar(a.data.reach ?? 0.6).add(h);
        const past = ((a.tips ||= {})[side] ||= []); past.push(tip.clone()); if (past.length > 4) past.shift();
        const fast = past.length === 4 && dt > 0 ? tip.distanceTo(past[0]) / (3 * dt) : 0;
        for (const p of [h, tip]) if (fast > group.blow && Math.hypot(p.x - x, p.z - z) < 0.4 && p.y > 0.1 * tall && p.y < 1.05 * tall && seconds - ((a.hit ||= {})[on] ?? -1e9) > 0.4) {
          a.hit[on] = seconds; dispatchEvent(new CustomEvent('gbb-hit', { detail: { by: a.data.thing, on, at: p.toArray(), speed: fast } })); return;
        }
      }
    };
    const mine = cast.find(a => a.mixer);
    for (const foe of cast.filter(a => !a.mixer && a.data.role === 'opponent')) {
      if (mine) { struck(foe, mine.root.position.x, mine.root.position.z, mine.data.height, mine.data.thing); struck(mine, foe.root.position.x, foe.root.position.z, foe.data.height, foe.data.thing); }
      else struck(foe, me.x, me.z, 1.07 * player.numbers.eye_m, 'player');
    }
  };
  return group;
}
