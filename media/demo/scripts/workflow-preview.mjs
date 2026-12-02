import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import chapters from '../src/walkthrough.json' with {type: 'json'};

const demo = fileURLToPath(new URL('../', import.meta.url));
const selected = new Set(['text', 'checklist-evidence', 'bookmark', 'clock', 'canvas', 'draft']);
const frames = [];
let seconds = 0;
for (const {shots} of chapters) {
  for (const shot of shots) {
    if (selected.has(shot.id)) {
      // Show the evidence list while the candidate and its source-row control are visible.
      const sample = shot.id === 'checklist-evidence' ? 2 : shot.seconds - 1;
      frames.push((seconds + sample) * 24);
    }
    seconds += shot.seconds;
  }
}
const select = frames.map((frame) => `eq(n,${frame})`).join('+');
execFileSync('ffmpeg', [
  '-v', 'error', '-y', '-threads', '2', '-i', 'out/kogarasu-0.16.2-walkthrough.mp4',
  '-filter_complex_threads', '2',
  '-filter_complex', `[0:v]select='${select}',setpts=3*N/TB,scale=900:-2,split[a][b];[a]palettegen=max_colors=192[p];[b][p]paletteuse=dither=bayer`,
  '-an', '-fps_mode', 'vfr', '-loop', '0', '-final_delay', '300', '../../docs/assets/host/kogarasu-workflow-preview.gif',
], {cwd: demo, stdio: 'inherit'});
