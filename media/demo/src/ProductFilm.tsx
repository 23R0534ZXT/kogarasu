import {Audio, Video} from '@remotion/media';
import type {CSSProperties, ReactNode} from 'react';
import {AbsoluteFill, Easing, Img, interpolate, Sequence, Series, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import chapters from './product-film.json';
import focusData from './product-focus.json';

export const productSeconds = chapters.reduce((n, c) => n + c.shots.reduce((s, v) => s + v.seconds, 0), 0);
export const productFps = 24;
type Shot = {id:string;kind:string;seconds:number;title:string;caption:string;file?:string;after?:string;motion?:string;motionSeconds?:number;motionStart?:number;eyebrow?:string;detail?:string};
type Rectangle = {left:number; top:number; width:number; height:number};
const focuses: Record<string, Rectangle> = focusData;
const C = {ink:'#111213', dark:'#1c1c1e', ash:'#a9a7a3', paper:'#f6eddd', red:'#f16b4b', line:'#53433d', gold:'#e6bc97'};
const clamp={extrapolateLeft:'clamp',extrapolateRight:'clamp'} as const;
const easing={...clamp,easing:Easing.bezier(.18,.82,.22,1)};
const asset=(name:string)=>staticFile(`product/${name}`);
const mono:CSSProperties={fontFamily:'var(--mono)',fontWeight:500,letterSpacing:'.13em',textTransform:'uppercase'};
const heading:CSSProperties={fontFamily:'var(--display)',fontWeight:800,letterSpacing:'-.015em',lineHeight:.94};

function Surface({children, quiet=false}:{children:ReactNode;quiet?:boolean}) {
  return <AbsoluteFill style={{background:`radial-gradient(ellipse at 88% 15%, #3b221b 0%, transparent 56%),linear-gradient(140deg,#1c1a19,#0f1011 68%)`,color:C.paper,fontFamily:'var(--body)',overflow:'hidden'}}>
    <AbsoluteFill style={{backgroundImage:`url(${staticFile('grain.png')})`,opacity:.09}}/>
    {!quiet && <AbsoluteFill style={{backgroundImage:'linear-gradient(#dec7ae0a 1px,transparent 1px),linear-gradient(90deg,#dec7ae0a 1px,transparent 1px)',backgroundSize:'120px 120px',maskImage:'linear-gradient(90deg,transparent,#000 40%,#000)'}}/>}
    {children}
  </AbsoluteFill>;
}
function Brand({size=40}:{size?:number}) {
  return <div style={{display:'flex',alignItems:'center',gap:size*.35}}><Img src={asset('mark.png')} style={{width:size,height:size}}/><div style={{...mono,fontSize:size*.39,letterSpacing:'.09em'}}>Kogarasu <span style={{color:C.red}}>HOST</span></div></div>;
}
function PulseLine({seconds,index,total}:{seconds:number;index:number;total:number}) {
  return <div style={{position:'absolute',left:0,right:0,bottom:0,height:5,display:'flex',gap:3}}>
    {Array.from({length:total},(_,i)=><div key={i} style={{flex:1,background:'#ece4d220',position:'relative'}}><div style={{position:'absolute',inset:0,background:C.red,width:i<index?'100%':i===index?'100%':'0%'}}/></div>)}
  </div>;
}
function SceneHeader({chapter,title,index,total}:{chapter:string;title:string;index:number;total:number}){
  const f=useCurrentFrame(),{fps}=useVideoConfig();
  return <div style={{position:'absolute',left:70,right:70,top:21,height:70,display:'flex',alignItems:'center',justifyContent:'space-between',gap:30}}>
    <div style={{display:'flex',gap:23,alignItems:'center',minWidth:0}}><div style={{width:5,height:53,background:C.red}}/>
      <div style={{minWidth:0,translate:`0 ${interpolate(f,[0,.30*fps],[10,0],easing)}px`,opacity:interpolate(f,[0,.30*fps],[.4,1],clamp)}}>
        <div style={{...mono,fontSize:15,color:C.gold,marginBottom:4}}>{chapter}</div>
        <div style={{...heading,fontSize:43,whiteSpace:'nowrap'}}>{title}</div>
      </div>
    </div>
    <div style={{display:'flex',alignItems:'center',gap:20,flexShrink:0}}><Brand size={37}/><span style={{...mono,fontSize:15,color:C.ash}}>0.16.3&nbsp; / &nbsp;{String(index+1).padStart(2,'0')}</span></div>
  </div>;
}
function Foot({caption}:{caption:string}) {
  return <div style={{position:'absolute',left:85,right:85,bottom:18,height:39,display:'flex',alignItems:'center',gap:13,fontSize:25,lineHeight:1.22,letterSpacing:'-.01em'}}><div style={{width:9,height:9,borderRadius:'50%',background:C.red,flex:'0 0 auto'}}/>{caption}</div>;
}
function ProductWindow({shot,panel=false}:{shot:Shot;panel?:boolean}) {
  const f=useCurrentFrame(),{fps}=useVideoConfig();
  const after=shot.after;
  const motionFrom=Math.round((shot.motionStart??3)*fps);
  const motionDuration=Math.round((shot.motionSeconds??2.25)*fps);
  const cut=shot.motion?motionFrom+motionDuration:shot.seconds*fps*.48;
  const fade=after?interpolate(f,[cut,cut+8],[0,1],easing):0;
  const rect=focuses[shot.id];
  const emphasis=rect?interpolate(f,[fps*.4,fps*1.15],[0,1],easing):0;
  const zoom=rect?interpolate(f,[fps*.55,fps*1.5],[1,rect.width>80?1.016:1.07],easing):interpolate(f,[0,fps*1.5],[1,1.028],clamp);
  const origin=rect?`${rect.left+rect.width/2}% ${rect.top+rect.height/2}%`:'50% 50%';
  const reveal=interpolate(f,[0,.38*fps],[0,1],easing);
  const pos:CSSProperties=panel?{left:548,top:174,width:1300,height:731}:{left:140,top:103,width:1640,height:922};
  return <div style={{position:'absolute',...pos,borderRadius:12,border:'1px solid #e4d8ca55',background:'#090a0b',overflow:'hidden',boxShadow:'0 28px 76px #0008',opacity:reveal,translate:`0 ${interpolate(f,[0,.38*fps],[16,0],easing)}px`}}>
    <div style={{position:'absolute',inset:0,scale:zoom,transformOrigin:origin}}>
      <Img src={asset(shot.file!)} style={{width:'100%',height:'100%',objectFit:'contain',display:'block'}}/>
      {rect && <div style={{position:'absolute',left:`${rect.left}%`,top:`${rect.top}%`,width:`${rect.width}%`,height:`${rect.height}%`,border:'3px solid #f16b4b',borderRadius:5,boxShadow:'0 0 0 2px #1118,0 0 25px #f16b4b55',opacity:emphasis*(1-fade)}}/>}
    </div>
    {after&&<Img src={asset(after)} style={{position:'absolute',inset:0,width:'100%',height:'100%',objectFit:'contain',background:'#101112',opacity:shot.motion&&f>=cut?1:fade}}/>}
    {shot.motion&&<Sequence from={motionFrom} durationInFrames={motionDuration} premountFor={fps}><Video src={asset(shot.motion)} muted premountFor={fps} style={{width:'100%',height:'100%',objectFit:'contain',background:'#101112'}}/></Sequence>}
  </div>;
}
function InterfaceScene({shot,chapter,index,total}:{shot:Shot;chapter:string;index:number;total:number}) {
  const f=useCurrentFrame(),{fps}=useVideoConfig(); const panel=shot.kind==='panel';
  return <Surface quiet={!panel}>
    {panel?<>
      <div style={{position:'absolute',left:76,top:42,right:76,display:'flex',justifyContent:'space-between',alignItems:'center'}}><Brand size={42}/><div style={{...mono,fontSize:17,color:C.gold}}>{chapter} &nbsp; / &nbsp; 0.16.3</div></div>
      <div style={{position:'absolute',left:78,top:220,width:433,opacity:interpolate(f,[0,.65*fps],[0,1],easing),translate:`0 ${interpolate(f,[0,.65*fps],[25,0],easing)}px`}}>
        <div style={{...mono,color:C.red,fontSize:20,marginBottom:22}}>{shot.eyebrow}</div>
        <div style={{...heading,fontSize:82,marginBottom:29}}>{shot.title}</div>
        <div style={{fontSize:29,lineHeight:1.4,color:'#ddd4c8'}}>{shot.caption}</div>
        <div style={{width:58,height:2,background:C.red,margin:'34px 0 20px'}}/>
        <div style={{...mono,fontSize:17,lineHeight:1.5,color:C.gold,letterSpacing:'.055em'}}>{shot.detail}</div>
      </div>
      <ProductWindow shot={shot} panel/>
      <div style={{...mono,position:'absolute',left:80,bottom:40,fontSize:17,color:C.ash}}>Actual Kogarasu Host interface • Synthetic case</div>
    </>:<><SceneHeader chapter={chapter} title={shot.title} index={index} total={total}/><ProductWindow shot={shot}/><Foot caption={shot.caption}/></>}
    <PulseLine seconds={shot.seconds} index={index} total={total}/>
  </Surface>;
}
function OrbitArt({poster=false}:{poster?:boolean}){
  const f=useCurrentFrame(),{fps}=useVideoConfig();
  const reveal=poster?1:interpolate(f,[0,2.1*fps],[0,1],easing);
  const scale=poster?1:interpolate(f,[0,2.5*fps],[.94,1.045],clamp);
  const points=[[143,115],[280,182],[482,105],[665,209],[690,420],[520,635],[281,720],[113,520],[370,383]];
  return <div style={{position:'absolute',right:105,top:90,width:770,height:820,opacity:reveal,scale}}>
    <svg viewBox="0 0 770 820" style={{position:'absolute',inset:0,width:'100%',height:'100%'}}>
      <circle cx="385" cy="410" r="348" fill="none" stroke="#deaa7742" strokeWidth="1"/><circle cx="385" cy="410" r="315" fill="none" stroke="#deaa7730" strokeDasharray="7 17" strokeWidth="1"/>
      <circle cx="385" cy="410" r="375" fill="none" stroke="#deaa771e" strokeWidth="1"/>
      {points.map(([x,y],i)=><g key={i}><line x1={x} y1={y} x2="385" y2="410" stroke={C.red} strokeWidth="1.25" opacity={.17+(.11*(i%3))}/><circle cx={x} cy={y} r={i%3===0?5:3} fill={i%2?C.red:C.gold} opacity={.72}/></g>)}
      <path d="M43 410 H727 M385 30 V790" stroke="#d7bb9333" strokeWidth="1"/>
      <path d="M25 25 H82 M25 25 V82 M745 25 H688 M745 25 V82 M25 795 H82 M25 795 V738 M745 795 H688 M745 795 V738" stroke={C.gold} opacity=".45" fill="none"/>
    </svg>
    <Img src={asset('mark.png')} style={{position:'absolute',left:115,top:140,width:540,height:540,filter:'drop-shadow(0 24px 64px #f06b4b25)'}}/>
    <div style={{...mono,position:'absolute',bottom:20,left:0,right:0,textAlign:'center',fontSize:17,color:C.gold}}>KOGARASU MARU &nbsp; / &nbsp; Digital forensics</div>
  </div>;
}
function Opening(){
  const f=useCurrentFrame(),{fps}=useVideoConfig(); const t=interpolate(f,[.22*fps,1.1*fps],[0,1],easing);
  return <Surface><OrbitArt/>
    <div style={{position:'absolute',left:112,top:110,right:110,display:'flex',justifyContent:'space-between',alignItems:'center'}}><div style={{...mono,fontSize:19,color:C.gold}}>OPEN SOURCE &nbsp; / &nbsp; LOCAL-FIRST</div><div style={{...mono,fontSize:19,color:C.gold}}>HOST 0.16.3</div></div>
    <div style={{position:'absolute',left:110,top:258,width:1060,opacity:t,translate:`0 ${(1-t)*38}px`}}>
      <div style={{...mono,fontSize:24,color:C.red}}>Digital forensics & incident response</div>
      <div style={{...heading,fontSize:207,margin:'35px 0 24px',letterSpacing:'-.035em'}}>KOGARASU</div>
      <div style={{fontSize:60,fontWeight:600,letterSpacing:'-.045em',lineHeight:1.13}}>Every trace.<br/>One coherent case.</div>
      <div style={{width:100,height:3,background:C.red,margin:'41px 0 26px'}}/>
      <div style={{fontSize:30,color:C.gold}}>A complete investigator's workspace.</div>
    </div>
    <div style={{position:'absolute',left:108,right:108,bottom:79,display:'flex',justifyContent:'space-between',borderTop:'1px solid #deaa7744',paddingTop:24,...mono,fontSize:17,color:C.ash}}><span>PRODUCT FILM · 2026</span><span>COLLECT / ANALYZE / CONNECT / DELIVER</span></div>
  </Surface>;
}
function Montage(){
  const f=useCurrentFrame(),{fps}=useVideoConfig();
  const cards=[{file:'checklist-review-queue.webp',x:80,y:175,label:'01 / REVIEW',rotation:-3},{file:'my-graphs-network-dark.webp',x:660,y:125,label:'02 / CONNECT',rotation:0},{file:'report-studio.webp',x:1230,y:188,label:'03 / DELIVER',rotation:3}];
  return <Surface><div style={{position:'absolute',left:83,top:65,color:C.gold,...mono,fontSize:20}}>One workspace / many perspectives</div>
    {cards.map((card,i)=>{const a=interpolate(f,[i*.2*fps,(i*.2+.8)*fps],[0,1],easing); return <div key={card.file} style={{position:'absolute',left:card.x,top:card.y,width:640,height:410,transform:`translateY(${(1-a)*70}px) rotate(${card.rotation}deg)`,opacity:a,boxShadow:'0 32px 65px #0009',borderRadius:10,background:'#1e2020',overflow:'hidden',border:'1px solid #bdb0a155'}}><Img src={asset(card.file)} style={{width:'100%',height:360,objectFit:'cover',objectPosition:'center top'}}/><div style={{height:50,padding:'12px 18px',...mono,color:C.red,fontSize:17}}>{card.label}</div></div>})}
    <div style={{position:'absolute',left:84,right:84,top:662,borderTop:'1px solid #deaa7755',paddingTop:39,opacity:interpolate(f,[fps*.7,1.6*fps],[0,1],easing)}}><div style={{...heading,fontSize:106}}>From evidence<br/>to understanding<span style={{color:C.red}}>.</span></div><div style={{fontSize:30,color:C.gold,marginTop:25}}>Collect evidence. Connect observations. Deliver what you can prove.</div></div>
  </Surface>;
}
function ReportFlow(){
  const f=useCurrentFrame(),{fps}=useVideoConfig(); const items=[['01','Prepare','Reviewed case scope'],['02','Edit','Write the assessment'],['03','Review','Check the client copy'],['04','Deliver','Export the saved revision']];
  return <Surface><div style={{position:'absolute',left:85,top:58,right:85,display:'flex',justifyContent:'space-between'}}><Brand size={46}/><div style={{...mono,fontSize:17,color:C.gold}}>REPORT STUDIO / BUILT INTO KOGARASU</div></div>
    <div style={{position:'absolute',left:86,top:150,right:86,...heading,fontSize:90}}>A clear narrative<span style={{color:C.red}}>.</span></div>
    <div style={{position:'absolute',left:86,top:315,right:86,display:'flex',gap:19}}>{items.map((item,i)=>{const a=interpolate(f,[i*.35*fps,(i*.35+.5)*fps],[0,1],easing);return <div key={item[0]} style={{flex:1,height:248,borderTop:'3px solid #f16b4b',background:'#f3e9d609',borderLeft:'1px solid #deaa7744',padding:25,opacity:a,translate:`0 ${(1-a)*28}px`}}><div style={{...mono,fontSize:24,color:C.red}}>{item[0]}</div><div style={{...heading,fontSize:54,margin:'26px 0 12px'}}>{item[1]}</div><div style={{fontSize:26,color:C.gold}}>{item[2]}</div></div>})}</div>
    <div style={{position:'absolute',left:86,top:640,right:86,display:'grid',gridTemplateColumns:'1fr 1fr',gap:40,borderTop:'1px solid #deaa7740',paddingTop:36}}><div><div style={{...mono,fontSize:17,color:C.red}}>IN THE CLIENT REPORT</div><div style={{fontSize:37,fontWeight:600,lineHeight:1.28,marginTop:20}}>Confirmed observations.<br/>Recorded assessment.<br/>Impact and next steps.</div></div><div><div style={{...mono,fontSize:17,color:C.red}}>IN THE TECHNICAL CASE</div><div style={{fontSize:37,fontWeight:600,lineHeight:1.28,marginTop:20}}>Raw detector output.<br/>Unresolved leads.<br/>False positives.</div></div></div>
    <div style={{position:'absolute',left:86,bottom:50,...mono,fontSize:18,color:C.gold}}>A report reflects the analyst's evidence-based judgment.</div>
  </Surface>;
}
function FutureRoadmap(){
  const f=useCurrentFrame(),{fps}=useVideoConfig();const a=interpolate(f,[0,.55*fps],[0,1],easing);return <Surface quiet><div style={{position:'absolute',top:42,left:86,...mono,color:C.red,fontSize:19}}>WHAT COMES NEXT / PLANNED MILESTONES</div><div style={{position:'absolute',left:110,right:110,top:127,height:744,opacity:a,translate:`0 ${(1-a)*16}px`}}><Img src={asset('product-roadmap.webp')} style={{width:'100%',height:'100%',objectFit:'contain'}}/></div><div style={{position:'absolute',left:86,bottom:65,...mono,color:C.gold,fontSize:19}}>Future plans • Not shipped in Host 0.16.3</div></Surface>;
}
function Closing(){
  const f=useCurrentFrame(),{fps}=useVideoConfig(); const a=interpolate(f,[0,.85*fps],[0,1],easing);
  return <Surface><OrbitArt/><div style={{position:'absolute',left:114,top:144,width:990,opacity:a,translate:`0 ${(1-a)*26}px`}}><Brand size={62}/><div style={{...heading,fontSize:164,margin:'80px 0 30px'}}>Follow<br/>the evidence<span style={{color:C.red}}>.</span></div><div style={{fontSize:35,color:C.gold,maxWidth:800,lineHeight:1.45}}>An open-source workspace for analysts.<br/>Built for evidence, context and clarity.</div><div style={{background:C.red,color:C.ink,fontSize:27,fontWeight:600,display:'inline-block',padding:'17px 32px',marginTop:38}}>Explore Kogarasu Host 0.16.3</div></div><div style={{position:'absolute',left:114,right:114,bottom:79,borderTop:'1px solid #deaa7755',paddingTop:27,display:'flex',justifyContent:'space-between',fontSize:26,color:C.paper}}><span>github.com/23R0534ZXT/kogarasu</span><span>23r0534zxt.github.io/kogarasu/</span></div></Surface>;
}
export function ProductFilm(){ const {fps}=useVideoConfig(); const shots=chapters.flatMap(ch=>ch.shots.map(shot=>({shot,chapter:ch.title})));return <AbsoluteFill><Audio src={asset('product-score.mp3')} premountFor={fps} volume={1}/><Series>{shots.map(({shot,chapter},i)=><Series.Sequence key={shot.id} durationInFrames={shot.seconds*fps} name={`${chapter} / ${shot.title}`} premountFor={fps}>{shot.kind==='intro'?<Opening/>:shot.kind==='montage'?<Montage/>:shot.kind==='report-flow'?<ReportFlow/>:shot.kind==='roadmap'?<FutureRoadmap/>:shot.kind==='outro'?<Closing/>:<InterfaceScene shot={shot} chapter={chapter} index={i} total={shots.length}/>}</Series.Sequence>)}</Series></AbsoluteFill>}
export function ProductPoster(){return <AbsoluteFill style={{background:'#121314',color:C.paper,fontFamily:'var(--body)',overflow:'hidden'}}><AbsoluteFill style={{background:'radial-gradient(ellipse at 75% 22%,#502c23,transparent 58%)'}}/><AbsoluteFill style={{backgroundImage:`url(${staticFile('grain.png')})`,opacity:.12}}/>
  <div style={{position:'absolute',left:62,top:50,width:730}}><Brand size={66}/><div style={{...mono,fontSize:17,color:C.red,marginTop:50}}>DIGITAL FORENSICS · HOST 0.16.3</div><div style={{...heading,fontSize:134,letterSpacing:'-.03em',marginTop:15}}>KOGARASU</div><div style={{...heading,fontSize:64,marginTop:22}}>Every trace.<br/>One coherent case.</div><div style={{marginTop:42,display:'inline-flex',alignItems:'center',gap:18,background:C.paper,color:C.ink,padding:'15px 24px',borderRadius:3,fontSize:26,fontWeight:600}}><span style={{width:0,height:0,borderTop:'9px solid transparent',borderBottom:'9px solid transparent',borderLeft:'14px solid #f16b4b'}}/> Watch the product film <span style={{fontSize:19,color:'#73584b'}}>4:20</span></div></div>
  <Img src={asset('mark.png')} style={{position:'absolute',width:410,height:410,right:112,top:35,opacity:.88}}/>
  <div style={{position:'absolute',right:65,top:218,width:730,height:410,overflow:'hidden',border:'2px solid #e0cebd65',borderRadius:9,boxShadow:'0 30px 70px #000b',rotate:'-4deg'}}><Img src={asset('my-graphs-network-dark.webp')} style={{width:'100%',height:'100%',objectFit:'contain',background:'#17191a'}}/></div>
  <div style={{position:'absolute',right:45,top:391,width:469,height:264,overflow:'hidden',border:'2px solid #e0cebd65',borderRadius:7,boxShadow:'0 22px 50px #0008',rotate:'3deg'}}><Img src={asset('report-studio.webp')} style={{width:'100%',height:'100%',objectFit:'cover'}}/></div>
  <div style={{position:'absolute',left:62,right:62,bottom:37,height:1,background:'#e4c4a54a'}}/>
</AbsoluteFill>}
