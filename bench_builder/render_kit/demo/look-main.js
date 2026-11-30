// Test page: the plain street scene, adopted by the look. ?look=<json patch>&cam=x,y,z,tx,ty,tz&adopt=0|1&render=<quality>
import * as THREE from '../lib/three.module.js';
import { createLook, qualityFromQuery } from '../lib/render-kit/look.js';
import { buildScene } from './scene.js';

const params = new URLSearchParams(location.search);
const canvas = document.querySelector('canvas');
const width = canvas.clientWidth, height = canvas.clientHeight;
try {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  renderer.setSize(width, height, false);
  const camera = new THREE.PerspectiveCamera(55, width / height, 0.1, 600);
  const cam = (params.get('cam') || '-15,3.2,-4.5,0,2.2,4').split(',').map(Number);
  camera.position.set(cam[0], cam[1], cam[2]); camera.lookAt(cam[3], cam[4], cam[5]);
  const { scene, sun } = buildScene(THREE, null);
  // The scene's own lights and background are what the look replaces.
  scene.remove(sun); scene.children.filter((o) => o.isHemisphereLight).forEach((o) => scene.remove(o));
  scene.background = null; scene.fog = null;
  const look = await createLook({ renderer, scene, camera, width, height, maxPixelRatio: devicePixelRatio,
    quality: qualityFromQuery(location.search), look: params.get('look') ? JSON.parse(params.get('look')) : {} });
  const adopted = params.get('adopt') === '0' ? 0 : look.adopt(scene);
  look.apply();
  const times = [];
  for (let i = 0; i < 40; i++) { const t = performance.now(); look.render(1 / 60); await new Promise((r) => requestAnimationFrame(r)); times.push(performance.now() - t); }
  look.render(1 / 60);
  times.sort((a, b) => a - b);
  const gl = renderer.getContext(); const info = gl.getExtension('WEBGL_debug_renderer_info');
  window.__cameraRecord = () => { const e = new THREE.Euler().setFromQuaternion(camera.getWorldQuaternion(new THREE.Quaternion()), 'YXZ'); const D = Math.PI / 180;
    return { position: camera.position.toArray(), yaw_deg: -e.y / D, pitch_deg: e.x / D, roll_deg: e.z / D,
      hfov_deg: 2 * Math.atan(Math.tan(camera.fov * D / 2) * camera.aspect) / D }; };
  (function loop() { look.render(1 / 60); requestAnimationFrame(loop); })();
  window.__result = { adopted, surfaces: Object.keys(look.params.surfaces).length, frameMs: +times[20].toFixed(2), renderMs: +look.kit.stats.renderMs.toFixed(2),
    gpu: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : '', programs: renderer.info.programs.length };
} catch (error) { window.__result = { error: String(error && error.stack || error) }; }
document.body.dataset.ready = '1';
