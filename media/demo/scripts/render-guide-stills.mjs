import {mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {openBrowser, renderStill, selectComposition} from '@remotion/renderer';
import timing from '../src/timing.json' with {type: 'json'};

const [destination = 'out/guide-frames', ...requested] = process.argv.slice(2);
const folder = resolve(destination);
const entryPoint = fileURLToPath(new URL('../src/index.tsx', import.meta.url));
const browserExecutable = process.env.KOGARASU_CHROMIUM || undefined;
const serveUrl = await bundle({entryPoint});
const browser = await openBrowser('chrome', {browserExecutable});

try {
  await mkdir(folder, {recursive: true});
  const options = {serveUrl, puppeteerInstance: browser};
  const composition = await selectComposition({...options, id: 'KogarasuGuideCards'});
  const span = Math.round(timing.guideSeconds * composition.fps);
  const count = composition.durationInFrames / span;
  const cards = requested.length
    ? requested.map((index) => Number(index) - 1)
    : Array.from({length: count}, (_, index) => index);
  if (cards.some((index) => !Number.isInteger(index) || index < 0 || index >= count)) {
    throw new Error(`Choose card numbers from 1 through ${count}.`);
  }

  for (const card of cards) {
    for (const part of [0, 1]) {
      const index = card * 2 + part;
      await renderStill({
        ...options,
        composition,
        frame: card * span + Math.floor((part + 0.5) * span / 2),
        output: resolve(folder, `guide-${String(index).padStart(2, '0')}.jpg`),
        imageFormat: 'jpeg',
        jpegQuality: 94,
      });
    }
    process.stdout.write(`Card ${card + 1} of ${count}\n`);
  }
} finally {
  await browser.close({silent: true});
}
