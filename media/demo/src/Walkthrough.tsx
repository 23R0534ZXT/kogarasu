import {Audio} from '@remotion/media';
import {AbsoluteFill, Easing, Img, interpolate, Series, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {Emblem} from './Demo';
import chapters from './walkthrough.json';
import focus from './walkthrough-focus.json';
import './walkthrough.css';

type Shot = typeof chapters[number]['shots'][number];
type Bounds = {left: number; top: number; width: number; height: number};
const targets: Record<string, Bounds> = focus;
export const walkthroughSeconds = chapters.reduce(
  (total, chapter) => total + chapter.shots.reduce((sum, shot) => sum + shot.seconds, 0), 0,
);
const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;
const ease = {...clamp, easing: Easing.bezier(0.20, 0.72, 0.30, 1)};

function CaseTitle({poster = false, closing = false}: {poster?: boolean; closing?: boolean}) {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const reveal = poster ? 1 : interpolate(frame, [0, 0.55 * fps], [0, 1], ease);
  return <AbsoluteFill className={`walk-title${poster ? ' poster' : ''}`}>
    <div className="walk-ruled" />
    <div className="walk-title-copy" style={{opacity: .45 + reveal * .55, translate: `0 ${(1 - reveal) * 18}px`}}>
      <div className="walk-eyebrow">Kogarasu Host <b>/</b> 0.16.2</div>
      <h1>{closing ? <>Trace it<br /><em>yourself.</em></> : <>The morning<br /><em>inventory run.</em></>}</h1>
      <p>{closing ? <>Open a case and import the two demo fixtures.<br />Bookmark the launch of inventory.exe.</> :
        <>Which program launched the inventory run<br />on workstation LAB-07?</>}</p>
      <div className="walk-meta">{poster ? <><span className="walk-play" /> Watch the case walkthrough <b>·</b> {clock(walkthroughSeconds)}</> :
        closing ? <>README <b>/</b> Workflow preview</> : <>Analyst walkthrough <b>/</b> Synthetic case</>}</div>
    </div>
    <div className="walk-plate" style={{translate: `${(1 - reveal) * 16}px 0`}}>
      <div className="walk-cross a" /><div className="walk-cross b" />
      <div className="walk-plate-rule" />
      <div className="walk-stamp">
        <Emblem size={375} style={{inset: 0}} />
      </div>
      <div className="walk-docket">
        <div className="walk-eyebrow">Workstation record</div>
        <strong>LAB-07</strong>
        <span>14 APR 2026 &nbsp; / &nbsp; 08:14 UTC</span>
      </div>
    </div>
  </AbsoluteFill>;
}

function EvidenceFrame({shot, chapter}: {shot: Shot; chapter: string}) {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = interpolate(frame, [0, 0.38 * fps], [0, 1], ease);
  const before = `${shot.id}-before`;
  const cut = Math.round(shot.seconds * .42 * fps);
  const image = targets[before] && frame < cut ? before : shot.id;
  const target = targets[image];
  const shotFrame = targets[before] && frame >= cut ? frame - cut : frame;
  const attention = interpolate(shotFrame, [0.25 * fps, 0.65 * fps], [0, 1], ease);
  return <AbsoluteFill className="walk-frame">
    <header>
      <div className="walk-eyebrow">Kogarasu Host <b>/</b> 0.16.2</div>
      <strong>{chapter}</strong>
      <span className="walk-eyebrow">LAB-07 <b>/</b> Synthetic case</span>
    </header>
    <div className="walk-window">
      <Img src={staticFile(`walkthrough/${image}.webp`)} />
      {target && <div className="walk-focus" style={{
        left: `${target.left}%`, top: `${target.top}%`,
        width: `${target.width}%`, height: `${target.height}%`,
        opacity: attention,
      }} />}
    </div>
    <div className="walk-caption" style={{opacity: .5 + enter * .5, translate: `0 ${(1 - enter) * 5}px`}}>
      <span aria-hidden="true" />{shot.caption}
    </div>
  </AbsoluteFill>;
}

export function Walkthrough() {
  const {fps} = useVideoConfig();
  // One template keeps the burned-in instructions, chapter markers and subtitle track in sync.
  return <AbsoluteFill>
    <Audio src={staticFile('score.mp3')} premountFor={fps}
      volume={(f) => interpolate(f, [0, fps, (walkthroughSeconds - 2) * fps, walkthroughSeconds * fps], [0, .34, .34, 0], clamp)} />
    <Series>
      {chapters.flatMap((chapter) => chapter.shots.map((shot) =>
        <Series.Sequence key={shot.id} name={`${chapter.title} / ${shot.id}`} durationInFrames={shot.seconds * fps} premountFor={fps}>
          {shot.id === 'opening' ? <CaseTitle /> : shot.id === 'closing' ? <CaseTitle closing /> : <EvidenceFrame chapter={chapter.title} shot={shot} />}
        </Series.Sequence>,
      ))}
    </Series>
  </AbsoluteFill>;
}

export const WalkthroughPoster = () => <CaseTitle poster />;
