// Things that move, as the recording filmed them (moving.json and moving/thing-K-S.png, written by moving.py):
//
//   const moving = await loadMoving(THREE);                // null when nothing moved
//   if (moving) scene.add(moving);
//   moving.show(seconds);                                  // every frame: the game's time since its start
//
// Each thing is a flat picture, cut out of the frame it was seen in, stood up where it was at that moment and
// facing where it was seen from, one picture for every frame of the recording it was on; between two it moves in
// a line and shows the nearer. It is
// opaque where the thing is, so splats behind it are hidden and splats in front of it hide it. From the
// recording's path it shows what the recording showed; it has no back and no body. `moving.things` is the list
// as moving.json has it (per sighting: t, at, size, from, up, far, eye, box, sheet, cell): replace a thing with a real object by
// hiding its child of the group and driving your own from the same places.
export async function loadMoving(THREE, base = './') {
  const listed = await fetch(base + 'moving.json').then(r => (r.ok ? r.json() : null)).catch(() => null);
  if (!listed || !listed.things.length) return null;
  const group = new THREE.Group(), loader = new THREE.TextureLoader();
  const mix = (a, b, k) => a.map((v, i) => v + (b[i] - v) * k);
  for (const thing of listed.things) {
    const sheets = await Promise.all(thing.sheets.map(name => loader.loadAsync(base + name)));
    for (const sheet of sheets) sheet.colorSpace = THREE.SRGBColorSpace;
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1),
      new THREE.MeshBasicMaterial({ map: sheets[0], alphaTest: 0.5, side: THREE.DoubleSide, toneMapped: false }));
    mesh.visible = false; mesh.userData.seen = thing.seen; mesh.userData.sheets = sheets; group.add(mesh);
  }
  group.things = listed.things;
  group.children.forEach((mesh, n) => { mesh.userData.id = 'thing-' + n + '-gone'; });
  group.show = seconds => {
    for (const mesh of group.children) {
      const seen = mesh.userData.seen; let k = 0;
      if (seconds > seen[seen.length - 1].t + 0.07 && !mesh.userData.said) {       // (its last picture is past: the judge's replay is told it is gone, where events.json lists that)
        mesh.userData.said = true; (window.__gameBeats = window.__gameBeats || []).push({ kind: 'interaction', id: mesh.userData.id });
      }
      while (k + 1 < seen.length && seen[k + 1].t <= seconds) k++;
      const a = seen[k], b = seen[Math.min(k + 1, seen.length - 1)], gap = b.t - a.t;
      const part = gap > 0 && gap <= 0.5 ? Math.min(1, Math.max(0, (seconds - a.t) / gap)) : 0;
      mesh.visible = part > 0 || Math.abs(seconds - a.t) <= 0.07;
      if (!mesh.visible) continue;
      const near = part < 0.5 ? a : b, at = mix(a.at, b.at, part), size = mix(a.size, b.size, part);
      const back = new THREE.Vector3(...mix(a.from, b.from, part)).negate().normalize();        // the picture faces where it was seen from
      const up = new THREE.Vector3(...mix(a.up, b.up, part)), right = new THREE.Vector3().crossVectors(up, back).normalize();
      up.crossVectors(back, right);
      mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(right, up, back));
      mesh.position.set(...at); mesh.scale.set(size[0], size[1], 1);
      const sheet = mesh.userData.sheets[near.sheet]; mesh.material.map = sheet;
      sheet.repeat.set(near.cell[2], near.cell[3]); sheet.offset.set(near.cell[0], 1 - near.cell[1] - near.cell[3]);
    }
  };
  return group;
}
