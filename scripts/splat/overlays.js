// What the recording drew on the screen over the place (overlays.json and overlays/, written by overlays.py): a HUD,
// a counter, a banner, each a picture with the stretch of time it was there.
//
//   const overlays = await loadOverlays(THREE);            // null when the recording drew nothing on the screen
//   overlays.show(seconds);                                // every frame: the game's time since its start
//   renderer.render(scene, camera); overlays.draw(renderer);     // over the place, in the same canvas
//
// They come and go by the clock, as the recording had them: right when the recording's keys are replayed, and no more
// than pictures. `overlays.elements` lists them ({ box, from, to, file, after, mesh }): `after` names the key that
// went down just before one came up, where one did; `id` is its name in events.json, and coming up is reported to the
// judge's replay (window.__gameBeats). Make a game's own of them: show a banner when what it
// announces happens, redraw a counter from the count (set `mesh.visible` yourself and leave `show` out, or drop the
// element from the list).
export async function loadOverlays(THREE, base = './') {
  const told = await fetch(base + 'overlays.json').then(r => (r.ok ? r.json() : null)).catch(() => null);
  if (!told || !told.elements.length) return null;
  const scene = new THREE.Scene(), camera = new THREE.OrthographicCamera(0, 1, 0, 1, -1, 1), loader = new THREE.TextureLoader();      // the picture: 0 0 top left, 1 1 bottom right
  const elements = [];
  for (const element of told.elements) {
    const map = await loader.loadAsync(base + element.file).catch(() => null); if (!map) continue;
    map.colorSpace = THREE.SRGBColorSpace;
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ map, transparent: true, depthTest: false, depthWrite: false, side: THREE.DoubleSide, toneMapped: false }));
    const [x0, y0, x1, y1] = element.box; mesh.position.set((x0 + x1) / 2, (y0 + y1) / 2, 0); mesh.scale.set(x1 - x0, -(y1 - y0), 1);
    scene.add(mesh); elements.push({ ...element, mesh, id: 'overlay-' + told.elements.indexOf(element) });
  }
  return {
    scene, camera, elements,
    show(seconds) {
      for (const e of elements) {
        e.mesh.visible = seconds >= e.from && (e.to === null || seconds < e.to);
        if (e.mesh.visible && e.from > 0 && !e.said) { e.said = true; (window.__gameBeats = window.__gameBeats || []).push({ kind: 'notification', id: e.id }); }      // (the judge's replay is told when it comes up: events.json)
      }
    },
    draw(renderer) { const clear = renderer.autoClear; renderer.autoClear = false; renderer.render(scene, camera); renderer.autoClear = clear; },
  };
}
