// Offline bridge to an existing nongyin @arcships/light-ocr installation.
// Usage: node ppocr-bridge.cjs <module-path> <image-path>
const fs = require('node:fs');
const path = require('node:path');
(async () => {
  const modulePath = process.argv[2];
  const imagePath = process.argv[3];
  if (!modulePath || !imagePath) throw new Error('MODULE_AND_IMAGE_REQUIRED');
  const { createEngine } = require(path.resolve(modulePath));
  const engine = await createEngine({ execution: { provider: 'cpu' } });
  try {
    const result = await engine.recognizeEncoded(fs.readFileSync(imagePath));
    process.stdout.write(JSON.stringify({ lines: (result.lines || []).map(line => ({
      text: String(line.text || ''), confidence: Number(line.confidence || 0),
      box: (line.box || []).map(p => ({ x: p.x, y: p.y }))
    })) }));
  } finally { await engine.close(); }
})().catch(() => { process.stderr.write('PPOCR_FAILED\n'); process.exitCode = 1; });
