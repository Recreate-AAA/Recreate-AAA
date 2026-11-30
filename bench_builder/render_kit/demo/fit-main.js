// Known-answer test: render the scene with a hidden "truth" look, keep only the pictures, reset the
// numbers, and let the fitter find them again from the pictures.
import * as THREE from '../lib/three.module.js';
import { createLook, qualityFromQuery } from '../lib/render-kit/look.js';
import { fitLook } from '../lib/render-kit/look-fit.js';
import { buildScene } from './scene.js';

const query = new URLSearchParams(location.search);
const canvas = document.querySelector('canvas');
const width = canvas.clientWidth, height = canvas.clientHeight;
try {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  renderer.setSize(width, height, false);
  const camera = new THREE.PerspectiveCamera(55, width / height, 0.1, 600);
  const { scene, sun } = buildScene(THREE, null);
  scene.remove(sun); scene.children.filter((o) => o.isHemisphereLight).forEach((o) => scene.remove(o));
  scene.background = null; scene.fog = null;
  // The discrete choices (which surface is what) are the game's and are the same in both states.
  const types = { 'generic-8d8d8d': 'asphalt', 'generic-d2cdc4': 'concrete', 'generic-b4523f': 'brick', 'generic-eee6d8': 'plaster',
    'generic-d9c3a0': 'plaster', 'generic-e6d2b5': 'plaster', 'generic-9fb7c4': 'plaster', 'generic-e8dfcf': 'plaster',
    'generic-8c1d1d': 'painted_metal', 'generic-7a5634': 'wood', 'generic-2d3d4c': 'glass', 'generic-7da35a': 'grass' };
  const look = await createLook({ renderer, scene, camera, width, height, maxPixelRatio: 1, quality: qualityFromQuery(location.search),
    look: { surfaces: Object.fromEntries(Object.entries(types).map(([k, type]) => [k, { type }])) } });
  look.adopt(scene);
  const start = JSON.parse(JSON.stringify(look.params));
  const truth = {
    sky: { sunAzimuth: 250, sunElevation: 21, haze: 0.4, clouds: 0.45, brightness: 1.15 },
    fog: { density: 0.006, height: 30 },
    post: { exposure: 1.3, contrast: 1.12, saturation: 0.85, temperature: 0.25, vignette: 0.2 },
    surfaces: {
      'generic-8d8d8d': { color: '#5f646b', wet: 0.6, roughness: 0.8 }, 'generic-d2cdc4': { color: '#b9ae9c', dirt: 0.55 },
      'generic-eee6d8': { color: '#d8c9a8', dirt: 0.4 }, 'generic-9fb7c4': { color: '#6f95ad' }, 'generic-b4523f': { color: '#8f3a2c', dirt: 0.3 },
      'generic-8c1d1d': { color: '#1d4f8c', rust: 0.35, wear: 0.4 }, 'generic-7da35a': { color: '#5e7d3a' },
    },
  };
  const poses = [
    { position: [-15, 3.2, -4.5], target: [0, 2.2, 4] }, { position: [20, 2, -2], target: [-10, 3, 10] },
    { position: [-30, 6, -6], target: [10, 4, 22] }, { position: [10, 1.7, -9], target: [40, 1.5, -30] },
    { position: [0, 12, -14], target: [0, 2, 10] }, { position: [35, 2.5, 3], target: [5, 4, 20] },
  ];
  const W = 160, H = 90;
  const preview = (pose) => { look.capture(pose, 480, 270); return look._captureCanvas.convertToBlob({ type: 'image/png' }).then((b) => new Promise((r) => { const f = new FileReader(); f.onload = () => r(f.result); f.readAsDataURL(b); })); };
  look.set(truth);
  const shots = poses.map((pose) => ({ pose, pixels: new Uint8ClampedArray(look.capture(pose, W, H)) }));
  const images = { truth: await preview(poses[0]) };
  // Reset every number to the starting state.
  look.params = JSON.parse(JSON.stringify(start)); look._skyKey = ''; look.apply();
  images.before = await preview(poses[0]);
  const result = fitLook(look, shots, { width: W, height: H, sweeps: Number(query.get('sweeps') || 8), budgetMs: Number(query.get('budget') || 240000) });
  images.after = await preview(poses[0]);
  const pick = (p) => ({ sunAzimuth: p.sky.sunAzimuth, sunElevation: p.sky.sunElevation, haze: p.sky.haze, clouds: p.sky.clouds, brightness: p.sky.brightness,
    fogDensity: p.fog.density, exposure: p.post.exposure, contrast: p.post.contrast, saturation: p.post.saturation, temperature: p.post.temperature,
    road: p.surfaces['generic-8d8d8d'].color, roadWet: p.surfaces['generic-8d8d8d'].wet, pavement: p.surfaces['generic-d2cdc4'].color,
    car: p.surfaces['generic-8c1d1d'].color, wallBlue: p.surfaces['generic-9fb7c4'].color, grass: p.surfaces['generic-7da35a'].color });
  const merged = JSON.parse(JSON.stringify(start)); (function m(t, s) { for (const k in s) { if (s[k] && typeof s[k] === 'object') m(t[k] = t[k] || {}, s[k]); else t[k] = s[k]; } })(merged, truth);
  window.__result = { before: result.before, after: result.after, evaluations: result.evaluations, ms: result.ms, perShot: result.perShot,
    truth: pick(merged), start: pick(start), fitted: pick(result.params), untouched: result.untouched.length, images };
} catch (error) { window.__result = { error: String(error && error.stack || error) }; }
document.body.dataset.ready = '1';
