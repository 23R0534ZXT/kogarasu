import {Audio} from '@remotion/media';
import {AbsoluteFill, Img, Sequence, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {Demo, Label, Outro, Stage} from './Demo';
import {guide, guideSeconds} from './guide';

const featureStart = 139;
const closingSeconds = 6;
export const cardDuration = guide.length * guideSeconds;
export const fullDuration = featureStart + cardDuration + closingSeconds;
const ink = '#16161d';
const paper = '#d7cebe';
const ivory = '#f7f0e5';
const accent = '#fb795f';

export function GuideCards() {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const span = guideSeconds * fps;
  const index = Math.min(guide.length - 1, Math.floor(frame / span));
  const beat = frame % span >= span / 2 ? 1 : 0;
  const card = guide[index];
  const shown = card.shots[beat] ?? card.shots[0];
  const repeated = shown === card.shots[0] && beat === 1;
  const [x, y] = card.focus ?? [51, 41];
  const sectionName = card.section;
  return (
    <Stage accent={['#393047', '#4b2827', '#263344'][Math.floor(index / 5) % 3]}>
      <div style={{position: 'absolute', top: 76, left: 103, right: 103, display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
        <Label style={{fontSize: 20, color: accent}}>Kogarasu Host · Complete walkthrough</Label>
        <Label style={{fontSize: 17, color: paper}}>{sectionName} / {String(index + 1).padStart(2, '0')} of {guide.length}</Label>
      </div>
      <div style={{position: 'absolute', top: 149, left: 103, width: 603}}>
        <div style={{font: '800 81px/.96 var(--display)', letterSpacing: '-.015em', color: ivory, minHeight: 159}}>{card.title}</div>
        <div style={{width: '100%', color: paper, borderTop: '1px solid #d5afa258', paddingTop: 22, marginTop: 20, font: '500 19px/1.35 var(--mono)'}}>
          {card.path}
        </div>
        <div style={{marginTop: 33, display: 'grid', rowGap: 18}}>
          {card.steps.map((text, i) => <div key={text} style={{
            display: 'grid', gridTemplateColumns: '45px 1fr', gap: 18, color: i === beat ? ivory : paper,
            border: `1px solid ${i === beat ? '#f3876f87' : '#f5e0d025'}`,
            background: i === beat ? '#d74f2c14' : '#08080c3d', padding: '22px 24px',
            fontSize: 28, lineHeight: 1.3, alignItems: 'start',
          }}>
            <Label style={{fontSize: 20, paddingTop: 5, color: i === beat ? accent : paper}}>{'0'+(i+1)}</Label>
            {text}
          </div>)}
        </div>
      </div>
      <div style={{
        position: 'absolute', top: 206, right: 103, width: 1072, height: 649,
        borderRadius: 16, overflow: 'hidden', border: '1px solid #f1e4d24e',
        background: ink, boxShadow: '0 26px 74px #000b',
      }}>
        <div style={{height: 45, padding: '0 20px', display: 'flex', alignItems: 'center', gap: 12, background: '#28242a', color: ivory}}>
          {['#f37d68', '#ecb568', '#b9af7a'].map(dot => <span key={dot} style={{width: 9, height: 9, borderRadius: '50%', background: dot}} />)}
          <div style={{font: '500 16px var(--mono)', marginLeft: 8}}>{sectionName}</div>
        </div>
        <div style={{height: 603, overflow: 'hidden'}}>
          <Img src={staticFile(shown)} style={{
            display: 'block', width: '100%', height: '100%', objectFit: shown.endsWith('.webp') ? 'contain' : 'cover',
            scale: repeated ? 1.14 : 1, transformOrigin: `${x}% ${y}%`,
          }} />
        </div>
      </div>
      <Label style={{position: 'absolute', top: 891, right: 103, fontSize: 15, color: paper}}>
        {sectionName === 'Findings' && index >= 29 && index <= 30 ? 'Public training evidence · DeepBlueCLI' : 'Synthetic case and demonstration fixtures'}
      </Label>
      <div style={{position: 'absolute', left: 103, right: 103, bottom: 87, height: 3, background: '#e0cab540'}}>
        <div style={{width: `${100 * (index + (beat + 1) / 2) / guide.length}%`, height: '100%', background: accent}} />
      </div>
    </Stage>
  );
}

export function FullGuide() {
  const {fps} = useVideoConfig();
  return <AbsoluteFill style={{background: ink}}>
    <Audio src={staticFile('guide-score.mp3')} />
    <Sequence durationInFrames={featureStart * fps} premountFor={fps}><Demo soundtrack={false} /></Sequence>
    <Sequence from={featureStart * fps} durationInFrames={cardDuration * fps} premountFor={fps}><GuideCards /></Sequence>
    <Sequence from={(featureStart + cardDuration) * fps} durationInFrames={closingSeconds * fps} premountFor={fps}><Outro /></Sequence>
  </AbsoluteFill>;
}
