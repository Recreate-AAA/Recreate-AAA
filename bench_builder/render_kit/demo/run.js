// Shared by the main thread and the worker: build the scene, warm up, then time a fixed number
// of frames along the camera path and hold the last frame at the screenshot time.
import * as THREE from '../lib/three.module.js';
import { createRenderKit, qualityFromQuery } from '../lib/render-kit/render-kit.js';
import { buildScene, cameraAt } from './scene.js';

const nextFrame = () => new Promise((resolve) => (typeof requestAnimationFrame === 'function'
  ? requestAnimationFrame(() => resolve()) : setTimeout(resolve, 0)));

export async function run({ canvas, search, dpr, width, height }) {
  const params = new URLSearchParams(search);
  const quality = qualityFromQuery(search);
  const frames = Number(params.get('frames') || 120);
  const holdAt = Number(params.get('t') || 0);
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(2, dpr));
  renderer.setSize(width, height, false);
  renderer.shadowMap.enabled = true;
  const camera = new THREE.PerspectiveCamera(55, width / height, 0.1, 400);

  const started = performance.now();
  const kit = await createRenderKit({
    renderer, scene: new THREE.Scene(), camera, width, height, maxPixelRatio: dpr,
    assetBase: new URL('../assets/', import.meta.url).href, quality,
    environment: params.get('env') === 'none' ? null : (params.get('env') ?? 'wide_street_01'),
    ...(params.get('tune') ? { tune: JSON.parse(params.get('tune')) } : {}),
    environmentIntensity: Number(params.get('envi') ?? 1),
    ...(params.get('tm') ? { toneMapping: params.get('tm') } : {}),
    ...(params.get('exp') ? { exposure: Number(params.get('exp')) } : {}),
    ...(params.get('bt') ? { bloom: { threshold: Number(params.get('bt')) } } : {}),
  });
  const { scene, sun, car } = buildScene(THREE, kit);
  kit.setScene(scene);
  if (kit.enabled) {
    await Promise.all(scene.children.flatMap((o) => (o.material?.userData?.loaded ? [o.material.userData.loaded] : [])));
  }
  const setupMs = performance.now() - started;

  for (let i = 0; i < 10; i++) { cameraAt(camera, i / 60); kit.render(); await nextFrame(); }
  const times = [];
  let last = performance.now();
  for (let i = 0; i < frames; i++) {
    cameraAt(camera, i / 60);
    car.position.x = 4 + i * 0.05;
    if (kit.enabled) kit.followSun(sun, camera.position);
    kit.render();
    await nextFrame();
    const now = performance.now();
    times.push(now - last);
    last = now;
  }
  cameraAt(camera, holdAt);
  car.position.x = 4;
  if (kit.enabled) kit.followSun(sun, camera.position);
  kit.render();
  await nextFrame();
  kit.render();
  times.sort((a, b) => a - b);
  const mean = times.reduce((a, b) => a + b, 0) / times.length;
  const gl = renderer.getContext();
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  return {
    quality: kit.quality, requested: quality, frames, setupMs: Math.round(setupMs),
    frameMsMean: +mean.toFixed(2), frameMsP95: +times[Math.floor(times.length * 0.95)].toFixed(2),
    renderMsMean: +kit.stats.renderMs.toFixed(2),
    gpu: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    floatTargets: ['EXT_color_buffer_float', 'EXT_color_buffer_half_float', 'OES_texture_float_linear'].filter((name) => renderer.extensions.has(name)),
    drawCalls: renderer.info.render.calls, textures: renderer.info.memory.textures,
  };
}
