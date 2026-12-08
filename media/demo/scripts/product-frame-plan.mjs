import animation from '../src/product-animation.json' with {type:'json'};

// The same timing model drives the composition and sparse frame rendering.
export function changingFrames(shot, fps=animation.fps) {
  const limit=shot.seconds*fps;
  if(!Number.isSafeInteger(limit)||limit<1)throw new Error(`Invalid duration for ${shot.id}`);
  const frames=new Set([0,limit-1]);
  const add=(first,last=first)=>{
    for(let f=Math.max(0,first);f<=Math.min(last,limit-1);f++)frames.add(f);
  };
  if(shot.kind==='intro'||shot.kind==='outro'){
    add(0,Math.ceil(Math.max(animation.orbitRevealSeconds,animation.orbitScaleSeconds,
      shot.kind==='intro'?animation.openingTextEnd:animation.closingTextEnd)*fps));
  }
  if(shot.kind==='report-flow'){
    add(0,Math.ceil(((animation.reportItems.length-1)*animation.reportStaggerSeconds+
      animation.reportFadeSeconds)*fps));
  }
  if(shot.kind==='montage'){
    const count=animation.montageCards.length;
    for(let i=1;i<count;i++)add(Math.ceil(limit*i/count));
  }
  if(shot.motion){
    const begin=Math.round((shot.motionStart??animation.motionStart)*fps);
    const duration=Math.round((shot.motionSeconds??animation.motionSeconds)*fps);
    const end=begin+duration;
    if(!Number.isSafeInteger(begin)||!Number.isSafeInteger(duration)||begin<0||duration<1||end>limit){
      throw new Error(`Invalid motion timing for ${shot.id}`);
    }
    add(begin,end);
  }else if(shot.after){
    add(Math.ceil(limit*animation.stillCutFraction));
  }
  return [...frames].sort((a,b)=>a-b);
}
