import {execFileSync} from 'node:child_process';
import {linkSync,mkdtempSync,mkdirSync,readdirSync,renameSync,rmSync,writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import chapters from '../src/product-film.json' with {type:'json'};
import french from '../src/product-captions-fr.json' with {type:'json'};

const root=fileURLToPath(new URL('../', import.meta.url));
const require=createRequire(import.meta.url);
const cli=join(dirname(require.resolve('@remotion/cli/package.json')),'remotion-cli.js');
const output=resolve(root,'out/kogarasu-0.16.3-product-film.mp4');
const fps=24;
mkdirSync(dirname(output),{recursive:true});
const temporary=mkdtempSync(join(dirname(output),'.product-film-'));
const path=name=>join(temporary,name);
const run=(binary,args)=>execFileSync(binary,args,{cwd:root,stdio:'inherit'});
const srtTime=seconds=>new Date(seconds*1000).toISOString().slice(11,23).replace('.',',');

// The composition animates branding and explicit transitions at native 24 fps,
// then deliberately holds the screen for reading. Render every changing frame,
// reuse the exact last Remotion frame during those stationary intervals, and
// encode a continuous 24 fps stream. Real browser motion clips retain every frame.
let time=0;
const frames=new Set(), metadata=[';FFMETADATA1'], subtitles=[], frenchSubtitles=[], webvtt=['WEBVTT',''], frenchVtt=['WEBVTT',''];
const add=(offset,first,last,limit)=>{for(let f=Math.max(0,first);f<=Math.min(last,limit-1);f++)frames.add(offset+f);};
for(const chapter of chapters){
  const start=time;
  for(const shot of chapter.shots){
    const offset=time*fps,limit=shot.seconds*fps;
    // Interface views are fixed and readable: no camera movement or image crop.
    // Keep the actual motion recordings at native frame rate; still-to-still
    // cuts and teaser alternates need only their exact boundary frames.
    const intro=shot.kind==='intro'||shot.kind==='outro'?2.6:shot.kind==='report-flow'?1.7:0;
    add(offset,0,Math.ceil(intro*fps),limit);
    if(shot.kind==='montage'){add(offset,Math.ceil(limit/3),Math.ceil(limit/3),limit);add(offset,Math.ceil(2*limit/3),Math.ceil(2*limit/3),limit);}
    if(shot.motion){const begin=Math.round(shot.motionStart*fps),end=begin+Math.round(shot.motionSeconds*fps);add(offset,begin,end,limit);}
    else if(shot.after){const cut=Math.ceil(shot.seconds*fps*.48);add(offset,cut,cut,limit);}
    add(offset,limit-1,limit-1,limit);
    const end=time+shot.seconds;
    subtitles.push(`${subtitles.length+1}\n${srtTime(time)} --> ${srtTime(end)}\n${shot.caption}\n`);
    webvtt.push(`${srtTime(time).replace(',','.')} --> ${srtTime(end).replace(',','.')}\n${shot.caption}\n`);
    if(!french[shot.id])throw new Error(`Missing French caption for ${shot.id}`);
    frenchSubtitles.push(`${frenchSubtitles.length+1}\n${srtTime(time)} --> ${srtTime(end)}\n${french[shot.id]}\n`);
    frenchVtt.push(`${srtTime(time).replace(',','.')} --> ${srtTime(end).replace(',','.')}\n${french[shot.id]}\n`);
    time=end;
  }
  metadata.push('[CHAPTER]','TIMEBASE=1/1000',`START=${start*1000}`,`END=${time*1000}`,`title=${chapter.title}`);
}
try{
  const chrome=process.env.KOGARASU_CHROMIUM;
  const selected=[...frames].sort((a,b)=>a-b);
  mkdirSync(path('selected'));mkdirSync(path('sequence'));
  console.log(`Rendering ${selected.length} changing or boundary frames; ${time*fps} frames at ${fps} fps will be encoded.`);
  run(process.execPath,[cli,'render','src/index.tsx','KogarasuProductFilm',path('selected'),`--frames=${selected.join(',')}`,'--sequence','--image-format=jpeg','--jpeg-quality=96','--concurrency=4','--muted','--image-sequence-pattern=frame-[frame].[ext]',...(chrome?[`--browser-executable=${chrome}`]:[]),...process.argv.slice(2)]);
  const rendered=new Map();
  for(const name of readdirSync(path('selected'))){const match=/^frame-(\d+)\.(?:jpg|jpeg)$/.exec(name);if(match)rendered.set(Number(match[1]),join(path('selected'),name));}
  if(rendered.size!==selected.length||selected.some(f=>!rendered.has(f)))throw new Error(`Frame sequence mismatch: wanted ${selected.length}, got ${rendered.size}.`);
  let last;
  for(let f=0;f<time*fps;f++){
    if(rendered.has(f))last=rendered.get(f);
    if(!last)throw new Error(`Missing first frame ${f}`);
    linkSync(last,join(path('sequence'),`frame-${String(f).padStart(5,'0')}.jpg`));
  }
  writeFileSync(path('chapters.txt'),metadata.join('\n')+'\n');writeFileSync(path('captions.srt'),subtitles.join('\n'));writeFileSync(path('captions-fr.srt'),frenchSubtitles.join('\n'));
  run('ffmpeg',['-hide_banner','-loglevel','warning','-y','-framerate',String(fps),'-i',join(path('sequence'),'frame-%05d.jpg'),'-i',join(root,'public/product/product-score.mp3'),'-f','ffmetadata','-i',path('chapters.txt'),'-i',path('captions.srt'),'-i',path('captions-fr.srt'),'-map','0:v:0','-map','1:a:0','-map','3:s:0','-map','4:s:0','-map_chapters','2','-c:v','libx264','-crf','17','-preset','fast','-pix_fmt','yuv420p','-threads','4','-c:a','aac','-b:a','192k','-c:s','mov_text','-disposition:s:0','0','-disposition:s:1','0','-metadata:s:s:0','language=eng','-metadata:s:s:1','language=fra','-metadata','title=Kogarasu Host 0.16.3 | Every trace. One coherent case.','-t',String(time),'-movflags','+faststart',path('release.mp4')]);
  const seconds=Number(execFileSync('ffprobe',['-v','error','-select_streams','v:0','-show_entries','stream=duration','-of','default=nw=1:nk=1',path('release.mp4')],{encoding:'utf8'}).trim());
  if(!Number.isFinite(seconds)||Math.abs(seconds-time)>1/fps)throw new Error(`Expected ${time}s; got ${seconds}s.`);
  renameSync(path('release.mp4'),output);writeFileSync(resolve(root,'product-film.en.vtt'),webvtt.join('\n').trimEnd()+'\n');writeFileSync(resolve(root,'product-film.fr.vtt'),frenchVtt.join('\n').trimEnd()+'\n');console.log(output);
}finally{rmSync(temporary,{recursive:true,force:true});}
