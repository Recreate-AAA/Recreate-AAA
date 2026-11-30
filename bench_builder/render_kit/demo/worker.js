// Worker entry: renders the same scene on the transferred OffscreenCanvas.
import { run } from './run.js';

self.onmessage = async (event) => {
  try {
    self.postMessage(await run(event.data));
  } catch (error) {
    self.postMessage({ error: String(error && error.stack || error) });
  }
};
