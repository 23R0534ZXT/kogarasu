import {execFileSync} from 'node:child_process';
import {mkdtempSync, mkdirSync, renameSync, rmSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import chapters from '../src/walkthrough.json' with {type: 'json'};

const root = fileURLToPath(new URL('../', import.meta.url));
const require = createRequire(import.meta.url);
const cli = join(dirname(require.resolve('@remotion/cli/package.json')), 'remotion-cli.js');
const output = resolve(root, 'out/kogarasu-0.16.2-walkthrough.mp4');
mkdirSync(dirname(output), {recursive: true});
const temporary = mkdtempSync(join(dirname(output), '.walkthrough-'));
const path = (name) => join(temporary, name);
const run = (binary, args) => execFileSync(binary, args, {cwd: root, stdio: 'inherit'});
const srtTime = (seconds) => new Date(seconds * 1000).toISOString().slice(11, 23).replace('.', ',');

try {
  const chrome = process.env.KOGARASU_CHROMIUM;
  run(process.execPath, [
    cli, 'render', 'src/index.tsx', 'KogarasuDemo', path('footage.mp4'),
    '--codec=h264', '--crf=18', '--x264-preset=fast', '--concurrency=2',
    ...(chrome ? [`--browser-executable=${chrome}`] : []), ...process.argv.slice(2),
  ]);
  let time = 0;
  const metadata = [';FFMETADATA1'];
  const subtitles = [];
  for (const chapter of chapters) {
    const start = time;
    for (const shot of chapter.shots) {
      const end = time + shot.seconds;
      subtitles.push(`${subtitles.length + 1}\n${srtTime(time)} --> ${srtTime(end)}\n${shot.caption}\n`);
      time = end;
    }
    metadata.push('[CHAPTER]', 'TIMEBASE=1/1000', `START=${start * 1000}`, `END=${time * 1000}`, `title=${chapter.title}`);
  }
  const seconds = Number(execFileSync('ffprobe', [
    '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=duration',
    '-of', 'default=nw=1:nk=1', path('footage.mp4'),
  ], {encoding: 'utf8'}).trim());
  if (!Number.isFinite(seconds) || Math.abs(seconds - time) > 1 / 24) {
    throw new Error(`The video lasts ${seconds}s. The full chapter timeline lasts ${time}s.`);
  }
  writeFileSync(path('chapters.txt'), metadata.join('\n') + '\n');
  writeFileSync(path('captions.srt'), subtitles.join('\n'));
  run('ffmpeg', [
    '-hide_banner', '-loglevel', 'error', '-y', '-i', path('footage.mp4'),
    '-f', 'ffmetadata', '-i', path('chapters.txt'), '-i', path('captions.srt'),
    '-map', '0:v:0', '-map', '0:a:0', '-map', '2:s:0', '-map_chapters', '1',
    '-c:v', 'copy', '-c:a', 'copy', '-c:s', 'mov_text', '-disposition:s:0', '0',
    '-metadata:s:s:0', 'language=eng', '-metadata', 'title=Kogarasu Host 0.16.2 | The morning inventory run',
    '-movflags', '+faststart', path('release.mp4'),
  ]);
  renameSync(path('release.mp4'), output);
  console.log(output);
} finally {
  rmSync(temporary, {recursive: true, force: true});
}
