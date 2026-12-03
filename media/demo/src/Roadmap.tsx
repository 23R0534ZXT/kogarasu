import {AbsoluteFill} from 'remotion';
import {Emblem, Label, Texture} from './Demo';

const milestones = [
  {phase: '01 / Now', title: 'Stabilize Kogarasu Host', text: 'Patch, fix and validate the forensic workflow.'},
  {phase: '02 / Next', title: 'Deploy Kogarasu Server', text: 'Work together in shared investigations.'},
  {phase: '03 / Planned', title: 'Integrate VolWeb', text: 'Bring memory forensics into the investigation.'},
  {phase: '04 / Later', title: 'Add the AI analyst assistant', text: 'Bring analyst assistance into the investigation.'},
];

export function Roadmap() {
  return (
    <AbsoluteFill style={{color: '#f7f0e5', fontFamily: 'var(--body)'}}>
      <Texture accent="#502e2f" />
      <div style={{position: 'absolute', inset: '34px 42px', border: '1px solid #e8c1a449'}} />
      <Emblem size={353} style={{top: -152, right: 104, opacity: .46}} />
      <div style={{position: 'absolute', left: 92, top: 62}}>
        <Label style={{color: '#fb795f', fontSize: 20}}>Kogarasu Host</Label>
        <div style={{font: '800 105px/.9 var(--display)', letterSpacing: '-.025em', marginTop: 16}}>Roadmap</div>
      </div>
      <div style={{position: 'absolute', left: 92, right: 92, top: 249, display: 'flex', gap: 20}}>
        {milestones.map(({phase, title, text}, index) => (
          <section aria-label={title} key={phase} style={{
            flex: 1, background: index === 0 ? '#ad402624' : '#12101567',
            border: `1px solid ${index === 0 ? '#f9866dad' : '#dfb7a448'}`, minWidth: 0,
            padding: '24px 21px 25px', minHeight: 258, position: 'relative',
          }}>
            <Label style={{color: '#fb795f', fontSize: 17}}>{phase}</Label>
            <div style={{font: '800 43px/.98 var(--display)', margin: '19px 0 17px'}}>{title}</div>
            <div style={{color: '#d7cebe', font: '500 21px/1.33 var(--body)'}}>{text}</div>
          </section>
        ))}
      </div>
      <div style={{
        position: 'absolute', left: 92, right: 92, bottom: 69, borderTop: '1px solid #e8c1a46b',
        display: 'flex', alignItems: 'center', justifyContent: 'space-between', paddingTop: 23,
      }}>
        <div style={{font: '800 38px/.9 var(--display)'}}>Contribute to Kogarasu</div>
        <div style={{color: '#e6ccbe', font: '500 22px/1.2 var(--body)'}}>Test a release · Report a bug · Improve a reader or the docs</div>
      </div>
    </AbsoluteFill>
  );
}
