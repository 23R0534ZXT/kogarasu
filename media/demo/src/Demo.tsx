import {Audio} from '@remotion/media';
import type {CSSProperties, ReactNode} from 'react';
import {AbsoluteFill, Easing, Img, interpolate, Sequence, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';

export const fps = 30;
export const duration = 145;

type Shot = {
  source: string;
  section: string;
  title: [string, string];
  description: string;
  detail: string;
  focus: [number, number];
  target: [number, number];
  zoom?: number;
  after?: string;
  afterDetail?: string;
  caseLabel?: string;
};

const intake: Shot = {
  source: 'import-preview.png', after: 'import.png', section: 'Evidence intake', title: ['Open the', 'collection.'],
  description: 'Bring Windows artifacts, Linux logs, disk images and tabular exports into a local case.',
  detail: 'Preview before importing', afterDetail: 'Unlock nested, password-protected ZIPs', focus: [54, 51], target: [72.5, 67], zoom: 1.20,
};
const tags: Shot = {
  source: 'grid.png', section: 'Analyses', title: ['Mark what', 'matters.'],
  description: 'Tag or bookmark a record. Group by tag to see the records that need review.',
  detail: 'Field-level links to the evidence', focus: [23, 30], target: [14, 33],
};
const timeline: Shot = {
  source: 'timeline.png', after: 'timeline-source.png', section: 'Timeline', title: ['Find the', 'sequence.'],
  description: 'Click a bar to explore its events. Open an event to return to the exact source record.',
  detail: 'Compare raw timestamps, source timezones and UTC', afterDetail: 'Open the record and inspect its original values', focus: [44, 37], target: [33, 38],
};
const detections: Shot = {
  source: 'hayabusa.png', after: 'hayabusa-detail.png', section: 'Hayabusa', title: ['Triage', 'detections.'],
  description: 'Scan Windows event logs with Hayabusa. Review severity, affected hosts and the records behind a detection.',
  detail: 'Review grouped findings', afterDetail: 'Check the evidence before escalating', focus: [38, 29], target: [21, 22],
  caseLabel: 'Public training EVTX · DeepBlueCLI',
};
const graph: Shot = {
  source: 'graph.png', section: 'Tagged evidence', title: ['Connect', 'the records.'],
  description: 'Map tagged observations by host and time, then open a supporting record from the graph.',
  detail: 'Filter the graph by your own tags', focus: [51, 44], target: [72, 51],
};
const layout: Shot = {
  source: 'layout.png', after: 'layout-split.png', section: 'Workspace', title: ['Follow the', 'same evidence.'],
  description: 'Split or reassemble one artifact family. Bookmarks, tags and source references follow the records.',
  detail: 'Inspect the contributing source files', afterDetail: 'Return to one grid when the review is done', focus: [77, 42], target: [65, 56],
};
const themes: Shot = {
  source: 'themes.png', after: 'timeline-docked.png', section: 'Workspace settings', title: ['Make the', 'view yours.'],
  description: 'Move the tree and row details, choose from 24 themes, and dock the timeline beside your grid.',
  detail: 'Choose a theme and adjust the panels', afterDetail: 'Compare events and source rows side by side', focus: [50, 49], target: [49, 51],
};
const reports: Shot = {
  source: 'report.png', after: 'template-import.png', section: 'Reporting', title: ['Share what', 'you can prove.'],
  description: 'Preview a client report, mask sensitive values and export it as Word, PDF or HTML.',
  detail: 'Generic layouts are ready to use', afterDetail: 'Import your own Office template from the export screen', focus: [50, 44], target: [50, 53],
};
const draft: Shot = {
  source: 'report-draft.png', after: 'report-draft-saved.png', section: 'Client report drafts', title: ['Write here.', 'Finish later.'],
  description: 'Start with the case evidence already on the page. Edit sections, format text, and work directly in the tables.',
  detail: 'Start from a prefilled document', afterDetail: 'Save, reopen or export the same draft', focus: [51, 17], target: [81, 8],
};
const handoff: Shot = {
  source: 'handoff-actions.png', after: 'handoff.png', section: 'Case handoff', title: ['Carry the', 'case forward.'],
  description: 'Track decisions and follow-up actions. Create a portable case with analysis context and verified source hashes.',
  detail: 'Keep owners, status and evidence together', afterDetail: 'Hand off a portable case archive', focus: [51, 40], target: [29, 34],
};

const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;
const ease = Easing.bezier(0.2, 0.7, 0.2, 1);
const blend = {...clamp, easing: ease};
const color = {ink: '#0c0c10', ivory: '#f7f0e5', paper: '#d7cebe', red: '#fb795f'};

export function Texture({accent = '#60322d'}: {accent?: string}) {
  return (
    <AbsoluteFill style={{
      overflow: 'hidden',
      background: `radial-gradient(ellipse at 86% 30%, ${accent}, transparent 56%), linear-gradient(132deg, #1a171b, #0b0b10 72%)`,
    }}>
      <AbsoluteFill style={{backgroundImage: 'url('+staticFile('grain.png')+')', opacity: .25}} />
      <AbsoluteFill style={{
        opacity: .15,
        background: 'repeating-linear-gradient(90deg, transparent 0 119px, #c9ab8840 120px, transparent 121px), repeating-linear-gradient(0deg, transparent 0 119px, #c9ab8840 120px, transparent 121px)',
      }} />
    </AbsoluteFill>
  );
}

export function Emblem({size, style}: {size: number; style?: CSSProperties}) {
  return (
    <div aria-hidden="true" style={{
      position: 'absolute', width: size, height: size, borderRadius: '50%',
      background: 'radial-gradient(circle at 34% 26%, #ffad83 0, #e9503b 48%, #972c2a 76%, #672123 100%)',
      boxShadow: '0 0 90px #cf422b33, inset 0 0 0 1px #ffcbb16b',
      overflow: 'hidden', ...style,
    }}>
      <AbsoluteFill style={{background: 'url('+staticFile('grain.png')+')', opacity: .85, mixBlendMode: 'overlay'}} />
      <div style={{
        position: 'absolute', width: '130%', height: '48%', borderRadius: '0 0 48% 58%',
        top: '-9%', left: '-11%', rotate: '-22deg', borderBottom: '4px solid #351817',
        boxShadow: '0 6px 0 #fda67f99, 0 8px 0 #35181788',
      }} />
      <div style={{
        position: 'absolute', right: '16%', top: '11%', font: `700 ${Math.round(size * .24)}px/1 "Kogarasu Kanji"`,
        color: '#281515', writingMode: 'vertical-rl', letterSpacing: '.015em', textShadow: '1px 2px #f7a78640',
      }}>小烏丸</div>
    </div>
  );
}

export function Label({children, style}: {children: ReactNode; style?: CSSProperties}) {
  return <div style={{font: '500 22px/1.2 var(--mono)', letterSpacing: '.12em', textTransform: 'uppercase', ...style}}>{children}</div>;
}

function Action({children}: {children: ReactNode}) {
  return (
    <div style={{display: 'inline-flex', alignItems: 'center', gap: 16, minHeight: 65, padding: '0 28px', background: color.ivory, color: color.ink, font: '600 25px/1 var(--body)'}}>
      <span style={{borderLeft: '14px solid #954133', borderTop: '9px solid transparent', borderBottom: '9px solid transparent'}} />{children}
    </div>
  );
}

export function Poster() {
  return (
    <AbsoluteFill style={{color: color.ivory}}>
      <Texture />
      <div style={{position: 'absolute', inset: '46px 48px', border: '1px solid #e8c1a449'}} />
      <Emblem size={576} style={{right: 87, top: 87}} />
      <div style={{position: 'absolute', left: 103, top: 118}}>
        <Label style={{color: color.red}}>Open-source digital forensics</Label>
        <div style={{
          font: '800 192px/.85 var(--display)', letterSpacing: '-.031em', margin: '21px 0 22px',
          textShadow: '0 6px 38px #23141cb0',
        }}>KOGARASU</div>
        <div style={{color: color.ivory, font: '600 33px/1.2 var(--body)', maxWidth: 705, marginBottom: 52}}>
          Follow the evidence from first import to final report.
        </div>
        <Action>Watch the 11:45 walkthrough</Action>
        <Label style={{marginTop: 40, fontSize: 18, color: color.paper}}>Host v0.16.1</Label>
      </div>
    </AbsoluteFill>
  );
}

export function Stage({children, accent}: {children: ReactNode; accent?: string}) {
  return (
    <AbsoluteFill style={{color: color.ivory, fontFamily: 'var(--body)'}}>
      <Texture accent={accent} />
      <div style={{position: 'absolute', inset: '51px 64px', border: '1px solid #e8c1a42b'}} />
      {children}
    </AbsoluteFill>
  );
}

export function Intro() {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const reveal = interpolate(frame, [5, .95 * fps], [0, 1], blend);
  const title = interpolate(frame, [.23 * fps, 1.32 * fps], [0, 1], blend);
  return (
    <Stage>
      <Emblem size={828} style={{top: 123, right: 113, scale: .92 + reveal * .08, opacity: reveal}} />
      <div style={{position: 'absolute', left: 135, top: 209, opacity: title, translate: `0 ${(1 - title) * 52}px`}}>
        <Label style={{color: color.red, fontSize: 25}}>Digital forensics and incident response</Label>
        <div style={{font: '800 241px/.88 var(--display)', letterSpacing: '-.031em', margin: '22px 0 38px', textShadow: '0 8px 60px #17131b'}}>KOGARASU</div>
        <div style={{font: '600 43px/1.19 var(--body)', maxWidth: 830}}>Trace the finding back to the evidence.</div>
        <Label style={{color: color.paper, marginTop: 114, fontSize: 19, textTransform: 'none', letterSpacing: '.055em'}}>
          Named for the Japanese sword Kogarasu Maru.
        </Label>
      </div>
    </Stage>
  );
}

function Walkthrough({shot, seconds, chapter}: {shot: Shot; seconds: number; chapter: number}) {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = interpolate(frame, [0, .6 * fps], [0, 1], blend);
  const cut = shot.after ? seconds * .59 : seconds - .1;
  const after = shot.after
    ? interpolate(frame, [cut * fps, (cut + .23) * fps], [0, 1], blend)
    : 0;
  const zoom = interpolate(frame, [.55 * fps, 3.2 * fps, (seconds - .45) * fps], [1, shot.zoom ?? 1.21, (shot.zoom ?? 1.21) + .025], blend) - after * .13;
  const callout = interpolate(frame, [2.4 * fps, 3.05 * fps, (cut - .52) * fps, cut * fps], [0, 1, 1, 0], clamp);
  const pulse = 1 + .18 * Math.sin(Math.max(0, frame - 3 * fps) / fps * Math.PI * 2);
  const [x, y] = shot.target;
  const [fx, fy] = shot.focus;
  return (
    <Stage accent={chapter % 2 ? '#522521' : '#343048'}>
      <div style={{position: 'absolute', left: 105, top: 86, display: 'flex', color: color.paper, alignItems: 'center', gap: 18}}>
        <div style={{width: 14, height: 14, background: color.red, borderRadius: '50%'}} />
        <Label style={{fontSize: 18}}>Kogarasu Host</Label>
      </div>
      <Label style={{position: 'absolute', right: 104, top: 91, color: color.paper, fontSize: 17}}>{shot.caseLabel ?? 'Synthetic investigation · Northwind'}</Label>
      <div style={{position: 'absolute', left: 103, top: 297, width: 429, opacity: enter, translate: `0 ${(1 - enter) * 28}px`}}>
        <Label style={{color: color.red, fontSize: 21}}>{shot.section}</Label>
        <div style={{font: '800 84px/.88 var(--display)', letterSpacing: '-.019em', margin: '23px 0 30px'}}>{shot.title[0]}<br />{shot.title[1]}</div>
        <div style={{color: color.paper, fontSize: 29, lineHeight: 1.29}}>{shot.description}</div>
        <div style={{background: '#fb795f72', width: 51, height: 2, margin: '32px 0 21px'}} />
        <div style={{color: color.ivory, font: '500 18px/1.45 var(--mono)'}}>{after >= .5 ? shot.afterDetail ?? shot.detail : shot.detail}</div>
      </div>
      <div style={{
        position: 'absolute', left: 565, top: 149, width: 1252, height: 750, overflow: 'hidden',
        borderRadius: 19, border: '1px solid #f1e4d24e', background: '#17171d',
        boxShadow: '0 28px 85px #000b',
        opacity: enter, translate: `${(1 - enter) * 30}px 0`,
      }}>
        <div style={{
          height: 46, display: 'flex', alignItems: 'center', gap: 9, padding: '0 17px',
          borderBottom: '1px solid #e8c1a44a', background: '#242127', position: 'relative', zIndex: 1,
        }}>
          {['#f37d68', '#ecb568', '#b9af7a'].map((dot) => <span key={dot} style={{width: 9, height: 9, borderRadius: '50%', background: dot}} />)}
          <div style={{font: '500 15px var(--mono)', color: '#e4d5c7', marginLeft: 12}}>Kogarasu Host / {shot.section}</div>
        </div>
        <div style={{position: 'absolute', inset: '46px 0 0', scale: zoom, transformOrigin: `${fx}% ${fy}%`}}>
          <Img src={staticFile(shot.source)} style={{width: '100%', height: '100%', display: 'block', objectFit: 'fill'}} />
          {shot.after && <Img src={staticFile(shot.after)} style={{position: 'absolute', inset: 0, width: '100%', height: '100%', opacity: after}} />}
          <div style={{
            position: 'absolute', zIndex: 1, left: `${x}%`, top: `${y}%`, height: 34, width: 34,
            translate: '-50% -50%', borderRadius: '50%', border: '3px solid #ff8c71', outline: '1px solid #221515da',
            boxShadow: '0 0 20px #ff5b53a8', opacity: callout * .94, scale: pulse,
          }} />
          <div style={{position: 'absolute', left: `${x}%`, top: `${y}%`, translate: '10px 9px', opacity: callout,
            borderLeft: '15px solid #fff4e8', borderBottom: '10px solid transparent', borderTop: '3px solid transparent', rotate: '29deg', filter: 'drop-shadow(1px 1px 2px #100f10)'}} />
        </div>
      </div>
      <div style={{position: 'absolute', left: 105, right: 105, bottom: 87, display: 'flex', gap: 7}}>
        {Array.from({length: 10}, (_, i) => <span key={i} style={{width: 41, height: 3, background: i < chapter ? color.red : '#aaa2b344'}} />)}
      </div>
    </Stage>
  );
}

export function Outro() {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = interpolate(frame, [0, .68 * fps], [0, 1], blend);
  const exit = interpolate(frame, [5.36 * fps, 6 * fps], [1, 0], clamp);
  return (
    <AbsoluteFill style={{background: '#100e12'}}>
      <AbsoluteFill style={{opacity: exit}}>
        <Stage accent="#4b272b">
          <Emblem size={676} style={{right: 167, top: 195, opacity: enter, scale: .95 + enter * .05}} />
          <div style={{position: 'absolute', left: 133, top: 218, opacity: enter}}>
            <Label style={{color: color.red}}>Kogarasu Host 0.16.1</Label>
            <div style={{font: '800 116px/.9 var(--display)', margin: '25px 0 36px'}}>
              Local by design.<br />Traceable by default.
            </div>
            <div style={{font: '600 31px/1.25 var(--body)', color: color.paper, marginBottom: 50}}>
              Run it with Docker. Try the sample case on GitHub.
            </div>
            <div style={{display: 'inline-block', padding: '16px 21px', border: '1px solid #f2d9c088', font: '500 25px var(--mono)'}}>
              github.com/23R0534ZXT/kogarasu
            </div>
          </div>
        </Stage>
      </AbsoluteFill>
    </AbsoluteFill>
  );
}

export function Demo({soundtrack = true}: {soundtrack?: boolean}) {
  const {fps} = useVideoConfig();
  return (
    <AbsoluteFill style={{background: color.ink}}>
      {soundtrack && <Audio src={staticFile('score.mp3')} />}
      <Sequence durationInFrames={7 * fps} premountFor={fps}><Intro /></Sequence>
      <Sequence from={7 * fps} durationInFrames={11 * fps} premountFor={fps}><Walkthrough shot={intake} seconds={11} chapter={1} /></Sequence>
      <Sequence from={18 * fps} durationInFrames={12 * fps} premountFor={fps}><Walkthrough shot={tags} seconds={12} chapter={2} /></Sequence>
      <Sequence from={30 * fps} durationInFrames={14 * fps} premountFor={fps}><Walkthrough shot={timeline} seconds={14} chapter={3} /></Sequence>
      <Sequence from={44 * fps} durationInFrames={13 * fps} premountFor={fps}><Walkthrough shot={detections} seconds={13} chapter={4} /></Sequence>
      <Sequence from={57 * fps} durationInFrames={14 * fps} premountFor={fps}><Walkthrough shot={graph} seconds={14} chapter={5} /></Sequence>
      <Sequence from={71 * fps} durationInFrames={13 * fps} premountFor={fps}><Walkthrough shot={layout} seconds={13} chapter={6} /></Sequence>
      <Sequence from={84 * fps} durationInFrames={12 * fps} premountFor={fps}><Walkthrough shot={themes} seconds={12} chapter={7} /></Sequence>
      <Sequence from={96 * fps} durationInFrames={16 * fps} premountFor={fps}><Walkthrough shot={reports} seconds={16} chapter={8} /></Sequence>
      <Sequence from={112 * fps} durationInFrames={17 * fps} premountFor={fps}><Walkthrough shot={draft} seconds={17} chapter={9} /></Sequence>
      <Sequence from={129 * fps} durationInFrames={10 * fps} premountFor={fps}><Walkthrough shot={handoff} seconds={10} chapter={10} /></Sequence>
      <Sequence from={139 * fps} durationInFrames={6 * fps} premountFor={fps}><Outro /></Sequence>
    </AbsoluteFill>
  );
}
