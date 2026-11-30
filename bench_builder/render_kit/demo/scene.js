// An original test scene in the style browser builds use today: boxes, Lambert colours, a sun
// and a hemisphere light. ``kit`` is a RenderKit (or null for the untouched look).

export function buildScene(THREE, kit) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x9cc7ee);
  scene.fog = new THREE.Fog(0xb8d4ee, 60, 220);
  const sun = new THREE.DirectionalLight(0xfff1dc, 2.6);
  sun.position.set(-40, 60, 25);
  sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024);
  Object.assign(sun.shadow.camera, { left: -60, right: 60, top: 60, bottom: -60, near: 1, far: 200 });
  scene.add(sun, new THREE.HemisphereLight(0xcfe6ff, 0x8a7a66, 0.9));

  const lambert = (color) => new THREE.MeshLambertMaterial({ color });
  const box = (w, h, d, material, x, y, z) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = true;
    scene.add(mesh);
    mesh.updateMatrixWorld();
    return mesh;
  };
  // Surfaces that get a library set when the kit is on: [kit material id, options] per surface.
  const flat = typeof location !== 'undefined' && new URLSearchParams(location.search).get('tex') === '0';
  const surface = (color, id, options) => (kit && kit.enabled && !flat ? kit.pbr(id, { tint: color, ...options }) : lambert(color));
  const textured = [];
  const place = (mesh, meters) => { if (kit && kit.enabled) textured.push([mesh, meters]); return mesh; };

  place(box(200, 0.2, 14, surface(0x8d8d8d, 'asphalt_02', { tileMeters: 4 }), 0, -0.1, 0), 1);
  for (const z of [-10.5, 10.5]) {
    place(box(200, 0.35, 7, surface(0xd2cdc4, 'concrete_pavement', { tileMeters: 2 }), 0, 0.075, z), 1);
    box(200, 0.4, 0.3, lambert(0xbdb8ae), 0, 0.1, z > 0 ? 7.1 : -7.1);
  }
  const marking = lambert(0xf2f2ea);
  for (let x = -96; x < 100; x += 8) box(4, 0.03, 0.18, marking, x, 0.02, 0);
  place(box(60, 0.2, 60, surface(0x7da35a, 'leafy_grass', { tileMeters: 3 }), 40, -0.05, -48), 1);

  const facades = [
    [0xeee6d8, 'white_plaster_02'], [0xd9c3a0, 'beige_wall_001'], [0xb4523f, 'red_bricks_02'],
    [0xe6d2b5, 'white_stucco'], [0x9fb7c4, 'painted_plaster_wall'], [0xe8dfcf, 'white_plaster_02'],
  ];
  const glass = new THREE.MeshLambertMaterial({ color: 0x2d3d4c });
  const frame = lambert(0xf4f1ea);
  facades.forEach(([color, id], i) => {
    const x = -50 + i * 19;
    const height = 9 + ((i * 7) % 4) * 4;
    const z = 22;
    place(box(16, height, 12, surface(color, id, { tileMeters: 3 }), x, height / 2, z), 1);
    box(16.4, 0.5, 12.4, frame, x, height + 0.25, z);
    for (let floor = 0; floor < Math.floor(height / 3.5); floor++) {
      for (let column = -2; column <= 2; column++) {
        box(1.6, 1.8, 0.1, glass, x + column * 3, 2.2 + floor * 3.5, z - 6.02);
      }
    }
    box(4, 2.8, 0.12, glass, x, 1.4, z - 6.03);  // shop front
    box(5, 0.25, 1.4, lambert(0x2f7d6d), x, 3.1, z - 6.7);  // awning
  });

  for (let x = -70; x <= 70; x += 20) {
    box(0.2, 6, 0.2, lambert(0x3a3d40), x, 3, -8.2);
    box(1.4, 0.15, 0.4, lambert(0x3a3d40), x + 0.6, 6, -8.2);
    const bulb = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.08, 0.3), new THREE.MeshBasicMaterial({ color: 0xfff4d6 }));
    bulb.position.set(x + 1.1, 5.9, -8.2);
    scene.add(bulb);
  }
  for (let x = -60; x <= 60; x += 30) {
    box(2.4, 0.1, 0.6, lambert(0x7a5634), x, 0.75, -12.5);
    box(2.4, 0.6, 0.1, lambert(0x7a5634), x, 1.1, -12.8);
  }
  for (let x = -55; x <= 55; x += 22) {
    box(0.45, 4, 0.45, lambert(0x5b4632), x, 2.2, -13.5);
    const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(2.4, 1), lambert(0x3f7a3a));
    crown.position.set(x, 5.6, -13.5);
    crown.castShadow = true;
    scene.add(crown);
  }

  // A car: glossy paint, glass, tyres.
  const paint = new THREE.MeshPhongMaterial({ color: 0x8c1d1d, shininess: 90 });
  const car = new THREE.Group();
  const body = new THREE.Mesh(new THREE.BoxGeometry(4.4, 0.9, 1.9), paint);
  body.position.y = 0.75;
  const cabin = new THREE.Mesh(new THREE.BoxGeometry(2.4, 0.75, 1.7), new THREE.MeshPhongMaterial({ color: 0x1b2530, shininess: 120 }));
  cabin.position.set(-0.2, 1.5, 0);
  car.add(body, cabin);
  const tyre = lambert(0x1a1a1a);
  for (const [x, z] of [[1.4, 0.95], [1.4, -0.95], [-1.4, 0.95], [-1.4, -0.95]]) {
    const wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.42, 0.3, 20), tyre);
    wheel.rotation.x = Math.PI / 2;
    wheel.position.set(x, 0.42, z);
    car.add(wheel);
  }
  car.traverse((o) => { if (o.isMesh) o.castShadow = o.receiveShadow = true; });
  car.position.set(4, 0, -3.2);
  scene.add(car);

  // Pedestrians.
  const shirts = [0x2f5fa8, 0xd6a24a, 0x6b8f3a, 0xe0e0e0, 0x8a3b7a];
  shirts.forEach((shirt, i) => {
    const person = new THREE.Group();
    const legs = new THREE.Mesh(new THREE.CapsuleGeometry(0.17, 0.75, 4, 8), lambert(0x2b2f3a));
    legs.position.y = 0.55;
    const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.24, 0.5, 4, 8), lambert(shirt));
    torso.position.y = 1.3;
    const head = new THREE.Mesh(new THREE.SphereGeometry(0.15, 12, 10), lambert(0xc69c78));
    head.position.y = 1.85;
    person.add(legs, torso, head);
    person.traverse((o) => { if (o.isMesh) o.castShadow = true; });
    person.position.set(-12 + i * 6.5, 0.25, -10 + (i % 2) * 1.6);
    scene.add(person);
  });

  if (kit && kit.enabled) {
    for (const [mesh, meters] of textured) kit.worldUV(mesh, meters);
    kit.standardize(scene);
    kit.configureSun(sun, { extent: 70, far: 200 });
  }
  return { scene, sun, car };
}

/** The camera path used for screenshots and timing: a chase view down the street. */
export function cameraAt(camera, t) {
  const x = -6 + Math.sin(t * 0.25) * 4;
  camera.position.set(x - 9, 3.2, -4.5);
  camera.lookAt(x + 6, 2.2, 4);
}
