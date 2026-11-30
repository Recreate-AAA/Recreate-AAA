// Known-answer walk: a first-person camera moves through the street scene on a path the page knows exactly.
// window.__step(i) poses and renders frame i and returns its true camera record.
import * as THREE from '../lib/three.module.js';
import { createLook, qualityFromQuery } from '../lib/render-kit/look.js';
import { buildScene } from './scene.js';

const query = new URLSearchParams(location.search);
const canvas = document.querySelector('canvas');
const width = canvas.clientWidth, height = canvas.clientHeight;
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
renderer.setSize(width, height, false);
const camera = new THREE.PerspectiveCamera(Number(query.get('fov') || 55), width / height, 0.1, 600);
const { scene, sun } = buildScene(THREE, null);
scene.remove(sun); scene.children.filter((o) => o.isHemisphereLight).forEach((o) => scene.remove(o));
scene.background = null; scene.fog = null;
const types = { 'generic-8d8d8d': 'asphalt', 'generic-d2cdc4': 'concrete', 'generic-b4523f': 'brick', 'generic-eee6d8': 'plaster',
  'generic-d9c3a0': 'plaster', 'generic-e6d2b5': 'plaster', 'generic-9fb7c4': 'plaster', 'generic-e8dfcf': 'plaster',
  'generic-8c1d1d': 'painted_metal', 'generic-7a5634': 'wood', 'generic-2d3d4c': 'glass', 'generic-7da35a': 'grass', 'generic-bdb8ae': 'concrete' };
const look = await createLook({ renderer, scene, camera, width, height, maxPixelRatio: 1, quality: qualityFromQuery(location.search),
  look: { sky: { sunAzimuth: 215, sunElevation: 34, clouds: 0.35 },
    surfaces: Object.fromEntries(Object.entries(types).map(([k, type]) => [k, { type, dirt: 0.45, variation: 0.2 }])) } });
look.adopt(scene);
const FRAMES = Number(query.get('frames') || 240), FPS = 10;
const hud = document.getElementById('hud');
// The walk: along the near pavement, looking around, then across the road toward the buildings.
function pose(i) {
  const t = i / FPS;                                   // seconds
  const along = Math.min(t, 16) * 2.6;                 // 2.6 m/s for 16 s
  const cross = Math.max(0, t - 16) * 2.2;             // then cross the road
  const x = -30 + along + Math.sin(t * 0.7) * 0.3, z = -9.6 + cross;
  const y = 1.6 + (z < -7 ? 0.25 : 0) + Math.sin(t * 5.2) * 0.02;   // eyes 1.6 m above the pavement, then above the road
  const yaw = (t < 16 ? 0.35 * Math.sin(t * 0.55) + 0.25 * Math.sin(t * 0.21) : -1.1 * Math.min(1, (t - 16) / 3)) ;
  const pitch = 0.06 * Math.sin(t * 0.4) - 0.03;
  return { x, y, z, yaw, pitch };
}
window.__frames = FRAMES;
window.__step = async (i) => {
  const p = pose(i);
  camera.position.set(p.x, p.y, p.z);
  camera.rotation.set(p.pitch, -Math.PI / 2 - p.yaw, 0, 'YXZ');     // facing +x when yaw = 0
  camera.updateMatrixWorld(true);
  if (query.get('hud') === '1') hud.textContent = `HP 100   AMMO ${30 - (i % 30)}   ${(i / FPS).toFixed(1)}s`;
  look.render(1 / FPS);
  await new Promise((r) => requestAnimationFrame(r));
  const e = new THREE.Euler().setFromQuaternion(camera.quaternion, 'YXZ'), D = Math.PI / 180;
  return { t: i / FPS, position: camera.position.toArray(), quaternion: camera.quaternion.toArray(),
    yaw_deg: -e.y / D, pitch_deg: e.x / D, hfov_deg: 2 * Math.atan(Math.tan(camera.fov * D / 2) * camera.aspect) / D };
};
// The scene's true geometry, for checking what a reconstruction recovers: world boxes of every mesh.
window.__boxes = () => { const out = []; scene.updateMatrixWorld(true);
  scene.traverse((o) => { if (!o.isMesh || o === look.sky) return; const b = new THREE.Box3().setFromObject(o);
    out.push({ min: b.min.toArray(), max: b.max.toArray() }); }); return out; };
document.body.dataset.ready = '1';
