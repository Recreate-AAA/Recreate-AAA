// Renders the test scene on the main thread, or (?worker=1) in a worker on an OffscreenCanvas,
// and publishes timing on window.__renderKitDemo once the measured frames are done.
const params = new URLSearchParams(location.search);
const canvas = document.querySelector('canvas');
const width = canvas.clientWidth;
const height = canvas.clientHeight;
const dpr = window.devicePixelRatio || 1;

function publish(result) {
  window.__renderKitDemo = result;
  document.body.dataset.ready = '1';
}

if (params.get('worker') === '1') {
  const offscreen = canvas.transferControlToOffscreen();
  const worker = new Worker(new URL('./worker.js', import.meta.url), { type: 'module' });
  worker.onmessage = (event) => publish({ ...event.data, mode: 'worker' });
  worker.onerror = (event) => publish({ error: String(event.message), mode: 'worker' });
  worker.postMessage({ canvas: offscreen, search: location.search, dpr, width, height }, [offscreen]);
} else {
  const { run } = await import('./run.js');
  run({ canvas, search: location.search, dpr, width, height })
    .then((result) => publish({ ...result, mode: 'main' }))
    .catch((error) => publish({ error: String(error && error.stack || error), mode: 'main' }));
}
