/* Analyst-authored diagrams. Only linked source rows are citations. */
const analystGraphs = (() => {
  const panel = $("analyst-workspace");
  const stage = $("diagram-stage"), canvas = stage.parentElement;
  const width = 202, height = 72;
  const colours = { slate:"#8294a8", blue:"#2589ce", cyan:"#0896a6", green:"#23976d", amber:"#ca8b21", red:"#d2635e", purple:"#9679d3" };
  const stencilGroups = [
    ["Infrastructure", ["workstation","server","router","switch","firewall","cloud","database","storage"]],
    ["People & evidence", ["user","document","generic"]],
    ["Network areas", ["network","zone"]],
    ...additionalDiagramStencils.groups
  ];
  const stencils = {
    workstation:["Workstation","blue",'<rect x="3" y="3" width="18" height="13" rx="2"/><path d="M12 16v4m-5 0h10"/>'],
    server:["Server","blue",'<rect x="4" y="3" width="16" height="8" rx="2"/><rect x="4" y="13" width="16" height="8" rx="2"/><path d="M7 7h.01M7 17h.01M12 7h5m-5 10h5"/>'],
    router:["Router","cyan",'<rect x="3" y="12" width="18" height="8" rx="2"/><path d="M7 16h.01m4 0h.01m4 0h2M12 12V3m-4 4 4-4 4 4"/>'],
    switch:["Switch","cyan",'<rect x="2" y="7" width="20" height="10" rx="2"/><path d="M5 10h3v4H5zm6 0h3v4h-3zm6 0h2v4h-2z"/>'],
    firewall:["Firewall","amber",'<path d="M3 4h18v16H3zM3 9h18M3 15h18M9 4v5m6 0v6m-6 0v5"/>'],
    cloud:["Cloud","blue",'<path d="M7 18a5 5 0 0 1-1-10 6.5 6.5 0 0 1 12.6 1.4A4.3 4.3 0 0 1 18 18Z"/>'],
    database:["Database","purple",'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>'],
    storage:["Storage","purple",'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 14h18M7 16.5h.01m4 0h.01M7 8h10"/>'],
    user:["User","green",'<circle cx="12" cy="7" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>'],
    document:["Document","slate",'<path d="M5 3h9l5 5v13H5zM14 3v6h5M8 13h8m-8 4h8"/>'],
    generic:["Generic","slate",'<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8 12h8m-4-4v8"/>'],
    network:["Network","cyan",'<rect x="9" y="2" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="16" y="16" width="6" height="6" rx="1"/><path d="M12 8v4M5 16v-4h14v4"/>'],
    ...additionalDiagramStencils.stencils,
    zone:["Zone","slate",'<rect x="3" y="3" width="18" height="18" rx="3" stroke-dasharray="3 3"/><rect x="7" y="7" width="10" height="4" rx="1"/>']
  };
  stencils.custom=["Imported component","slate",stencils.generic[2]];
  const uuid = () => [...crypto.getRandomValues(new Uint8Array(16))]
    .map((byte) => byte.toString(16).padStart(2, "0")).join("");
  const fresh = () => ({ id:uuid(), name:"", nodes:[], edges:[] });
  const point = () => draft?.nodes.find((node) => node.id === selected);
  const position = (value) => Math.max(0, Math.min(8000, Math.round(value)));
  const kind = node => Object.hasOwn(stencils,node.kind) ? node.kind : "generic";
  let components=[];
  const componentById=id=>components.find(item=>item.id===id);
  const customChoice=id=>"custom:"+id;
  function choiceInfo(value) {
    if(value.startsWith("custom:")){
      const component=componentById(value.slice(7));
      return component?{kind:"custom",label:component.name,component_id:component.id,accent:"slate"}:null;
    }
    return Object.hasOwn(stencils,value)&&value!=="custom"
      ? {kind:value,label:stencils[value][0],accent:stencils[value][1]}:null;
  }
  const componentImage=id=>{
    const image=componentById(id)?.image;
    return typeof image==="string"&&/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(image)?image:"";
  };
  const componentName=node=>kind(node)==="custom"?(componentById(node.component_id)?.name||stencils.custom[0]):stencils[kind(node)][0];
  const accent = node => Object.hasOwn(colours,node.accent) ? node.accent : stencils[kind(node)][1];
  const dimension = node => kind(node) === "zone"
    ? {w:node.width || 420,h:node.height || 250} : {w:width,h:height};
  const icon = (type,componentId) => type==="custom"&&componentImage(componentId)?'<img src="'+escapeHtml(componentImage(componentId))+'" alt="" draggable="false">':'<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'+stencils[type][2]+'</svg>';
  let owner = null, saved = [], draft = null, selected = "", dirty = false, epoch = 0, drag = null;
  let selectedIds = new Set(), marquee = null;
  let zoom = 1, pan = false, snapped = false, linking = "", edgeIndex = -1;
  let past = [], future = [], baseline = "", panDrag = null, portDrag = null;

  function status(message) { $("diagram-status").textContent = message; }
  const snapshot = () => JSON.stringify({name:draft.name,nodes:draft.nodes,edges:draft.edges});
  function updateHistory() {
    $("diagram-undo").disabled = !past.length;
    $("diagram-redo").disabled = !future.length;
  }
  function remember() {
    if (!draft) return;
    past.push(snapshot());
    if (past.length > 80) past.shift();
    future = [];
    updateHistory();
  }
  function changed() {
    dirty = snapshot() !== baseline;
    status(dirty ? "Unsaved changes" : saved.some(item=>item.id===draft.id) ? "Saved in this case" : "");
  }
  function history(from,to) {
    if (!draft || !from.length) return;
    to.push(snapshot());
    Object.assign(draft,JSON.parse(from.pop()));
    selectedIds=new Set([...selectedIds].filter(id=>draft.nodes.some(node=>node.id===id)));
    selected=selectedIds.has(selected)?selected:[...selectedIds].at(-1)||"";
    linking=""; edgeIndex=-1;
    $("diagram-name").value=draft.name;
    updateHistory(); changed(); render();
  }
  function refreshPicker() {
    const picker = $("diagram-picker");
    picker.replaceChildren(new Option("New diagram",""), ...saved.map(item=>new Option(item.name,item.id)));
    picker.value=saved.some(item=>item.id===draft.id)?draft.id:"";
  }
  function use(item) {
    draft=item?structuredClone(item):fresh();
    selected=linking=""; selectedIds.clear(); clearMarquee(); edgeIndex=-1; dirty=false; drag=null; clearPortDrag();
    past=[];future=[];baseline=snapshot();updateHistory();
    $("diagram-name").value=draft.name;
    $("diagram-new-label").value="";
    $("diagram-edge-label").value="";
    refreshPicker(); configureEdge(null); setZoom(1,false);render();
    status(item?"Saved in this case":"");
    canvas.scrollTo(0,0);
  }
  function extent() {
    return draft.nodes.reduce((area,node)=>{
      const {w,h}=dimension(node);
      return {w:Math.max(area.w,node.x+w+36),h:Math.max(area.h,node.y+h+36)};
    },{w:0,h:0});
  }
  function edgeGeometry(a,b,route) {
    const ad=dimension(a),bd=dimension(b);
    const ax=a.x+ad.w/2,ay=a.y+ad.h/2,bx=b.x+bd.w/2,by=b.y+bd.h/2;
    const dx=bx-ax,dy=by-ay;
    if (Math.abs(dx)<1 && Math.abs(dy)<1) return null;
    const horizontal=Math.abs(dx)/(ad.w+bd.w)>=Math.abs(dy)/(ad.h+bd.h);
    let x1,y1,x2,y2;
    if (route==="straight" || !route) {
      const d1=Math.max(Math.abs(dx)/(ad.w/2+3),Math.abs(dy)/(ad.h/2+3));
      const d2=Math.max(Math.abs(dx)/(bd.w/2+3),Math.abs(dy)/(bd.h/2+3));
      if(d1<1 || d2<1) return null;
      x1=ax+dx/d1;y1=ay+dy/d1;x2=bx-dx/d2;y2=by-dy/d2;
      return {path:`M${x1} ${y1} L${x2} ${y2}`,lx:(x1+x2)/2,ly:(y1+y2)/2};
    }
    if(horizontal) {
      const sign=Math.sign(dx);
      x1=ax+sign*(ad.w/2+3);y1=ay;x2=bx-sign*(bd.w/2+3);y2=by;
      const mid=(x1+x2)/2;
      return {path:route==="curved"?`M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`:`M${x1} ${y1} H${mid} V${y2} H${x2}`,lx:mid,ly:(y1+y2)/2};
    }
    const sign=Math.sign(dy);
    x1=ax;y1=ay+sign*(ad.h/2+3);x2=bx;y2=by-sign*(bd.h/2+3);
    const mid=(y1+y2)/2;
    return {path:route==="curved"?`M${x1} ${y1} C${x1} ${mid} ${x2} ${mid} ${x2} ${y2}`:`M${x1} ${y1} V${mid} H${x2} V${y2}`,lx:(x1+x2)/2,ly:mid};
  }
  function markers(prefix) {
    return Object.entries(colours).map(([name,colour])=>`<marker id="${prefix}-${name}" viewBox="0 0 10 10" refX="8.4" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="${colour}"/></marker>`).join("");
  }
  function wires(prefix,interactive) {
    const nodes=new Map(draft.nodes.map(node=>[node.id,node]));
    return draft.edges.map((edge,index)=>{
      const a=nodes.get(edge.source),b=nodes.get(edge.target);
      if(!a||!b) return "";
      const geo=edgeGeometry(a,b,edge.route);
      if(!geo)return "";
      const colour=Object.hasOwn(colours,edge.accent)?edge.accent:"blue";
      const marker=`url(#${prefix}-${colour})`;
      const selectedEdge=interactive&&index===edgeIndex;
      return `<path class="diagram-wire${selectedEdge?" is-selected":""}" d="${geo.path}" fill="none" stroke="${colours[colour]}" stroke-width="${selectedEdge?4:2}" ${edge.dashed?'stroke-dasharray="7 5"':""} ${edge.direction!=="none"?`marker-end="${marker}"`:""} ${edge.direction==="both"?`marker-start="${marker}"`:""}/>`+
        (edge.label?`<text x="${geo.lx}" y="${geo.ly-7}" text-anchor="middle" font-size="11" font-weight="600" fill="#263647" stroke="#fff" stroke-width="5" paint-order="stroke">${interactive?escapeHtml(edge.label):xmlText(edge.label)}</text>`:"")+
        (interactive?`<path class="diagram-wire-hit" data-edge="${index}" d="${geo.path}"/>`:"");
    }).join("");
  }
  function draw() {
    if(!draft)return;
    const area=extent();
    stage.style.width=Math.max(canvas.clientWidth/zoom,area.w)+"px";
    stage.style.height=Math.max(canvas.clientHeight/zoom,area.h)+"px";
    $("diagram-wires").querySelector("g").innerHTML=wires("diagram-arrow",true);
    drawOverview();
  }
  function drawOverview() {
    if(!draft)return;
    $("diagram-overview").hidden=!draft.nodes.length;
    if(!draft.nodes.length)return;
    const area=extent(),w=Math.max(area.w,canvas.clientWidth/zoom),h=Math.max(area.h,canvas.clientHeight/zoom);
    const map=$("diagram-overview-map");
    map.setAttribute("viewBox",`0 0 ${w} ${h}`);
    const rect=node=>{
      const {w,h}=dimension(node);
      return `<rect x="${node.x}" y="${node.y}" width="${w}" height="${h}" rx="5" fill="${colours[accent(node)]}" opacity="${kind(node)==="zone"?.2:.85}"/>`;
    };
    const nodes=new Map(draft.nodes.map(node=>[node.id,node]));
    map.innerHTML=draft.nodes.filter(n=>kind(n)==="zone").map(rect).join("")+
      draft.edges.map(edge=>{
        const a=nodes.get(edge.source),b=nodes.get(edge.target);
        if(!a||!b)return "";
        const ad=dimension(a),bd=dimension(b);
        return `<path d="M${a.x+ad.w/2} ${a.y+ad.h/2} L${b.x+bd.w/2} ${b.y+bd.h/2}" stroke="#8294a8" stroke-width="4"/>`;
      }).join("")+draft.nodes.filter(n=>kind(n)!=="zone").map(rect).join("")+
      `<rect x="${canvas.scrollLeft/zoom}" y="${canvas.scrollTop/zoom}" width="${canvas.clientWidth/zoom}" height="${canvas.clientHeight/zoom}" fill="none" stroke="#2589ce" stroke-width="5"/>`;
  }
  const overview=$("diagram-overview-map");
  function overviewJump(event) {
    const matrix=overview.getScreenCTM();
    if(!matrix)return;
    const point=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse());
    canvas.scrollTo(point.x*zoom-canvas.clientWidth/2,point.y*zoom-canvas.clientHeight/2);
  }
  overview.addEventListener("pointerdown",event=>{overview.setPointerCapture(event.pointerId);overviewJump(event);});
  overview.addEventListener("pointermove",event=>{if(overview.hasPointerCapture(event.pointerId))overviewJump(event);});
  canvas.addEventListener("scroll",drawOverview,{passive:true});
  $("diagram-overview-fit").addEventListener("click",fit);
  function setZoom(value,center=true,minimum=.005) {
    const x=(canvas.scrollLeft+canvas.clientWidth/2)/zoom;
    const y=(canvas.scrollTop+canvas.clientHeight/2)/zoom;
    zoom=Math.max(minimum,Math.min(2,Math.floor(value*10000)/10000));
    stage.style.zoom=String(zoom);
    $("diagram-zoom").textContent=Math.round(zoom*100)+"%";
    draw();
    if(center) canvas.scrollTo(x*zoom-canvas.clientWidth/2,y*zoom-canvas.clientHeight/2);
  }
  function fit() {
    const area=extent();
    if(!area.w){setZoom(1,false);return;}
    setZoom(Math.min(1,canvas.clientWidth/area.w,canvas.clientHeight/area.h),false,.005);
    canvas.scrollTo(0,0);
  }
  function connectionMode(id="") {
    linking=id;
    $("diagram-connect-canvas").setAttribute("aria-pressed",String(Boolean(id)));
    $("diagram-canvas-tip").textContent=id?"Select a destination component · Esc to cancel":"";
  }
  function configureEdge(edge) {
    $("diagram-edge-label").value=edge?.label||"";
    $("diagram-route").value=edge?.route||"orthogonal";
    $("diagram-direction").value=edge?.direction||"forward";
    $("diagram-edge-accent").value=edge?.accent||"blue";
    $("diagram-dashed").checked=Boolean(edge?.dashed);
  }
  function connectionButton() {
    $("diagram-connect").querySelector('button[type="submit"]').textContent=edgeIndex>=0?"Update connection":"Connect nodes";
  }
  function selection() {
    const node=point();
    const multiple=selectedIds.size>1;
    $("diagram-inspector").hidden=!node||multiple;
    $("diagram-group-selection").hidden=!multiple;
    $("diagram-selection-title").textContent=multiple?`${selectedIds.size} components selected`:node?node.label:"No selection";
    for(const button of panel.querySelectorAll(".diagram-node"))button.setAttribute("aria-pressed",String(selectedIds.has(button.dataset.point)));
    connectionButton();
    if(!node||multiple)return;
    $("diagram-label").value=node.label;
    $("diagram-kind").value=kind(node)==="custom"?customChoice(node.component_id):kind(node);
    $("diagram-accent").value=accent(node);
    $("diagram-details").value=node.details||"";
    $("diagram-zone-size").hidden=kind(node)!=="zone";
    $("diagram-zone-width").disabled=$("diagram-zone-height").disabled=kind(node)!=="zone";
    $("diagram-zone-width").value=dimension(node).w;
    $("diagram-zone-height").value=dimension(node).h;
    const target=$("diagram-target"),previous=target.value;
    target.replaceChildren(...draft.nodes.filter(other=>other.id!==node.id).map(other=>new Option(other.label,other.id)));
    if([...target.options].some(option=>option.value===previous))target.value=previous;
    $("diagram-connect").querySelector('button[type="submit"]').disabled=!target.options.length;
    $("diagram-connect-canvas").disabled=!target.options.length;
    const ready=state.selected!=null&&state.analysis!=null&&state.selection.size===1;
    $("diagram-attach").disabled=!ready;
    $("diagram-source-hint").textContent=ready?`Selected in Analyses · row ${state.selected}`:"Select one row in Analyses to attach it here.";
    if(node.reference?.unavailable)$("diagram-source-hint").textContent=`Source row ${node.reference.line} was unavailable when this case was transferred.`;
    $("diagram-source").hidden=!node.reference||node.reference.unavailable===true;
    if(node.reference)$("diagram-source").textContent=`Open source row ${node.reference.line}`;
  }
  function nodeMarkup(node) {
    const label=escapeHtml(node.label),type=kind(node),{w,h}=dimension(node);
    return `<button type="button" class="diagram-node" data-point="${node.id}" data-kind="${type}" aria-label="${label}" title="${label}" style="left:${node.x}px;top:${node.y}px;width:${w}px;height:${h}px;--node-colour:var(--diagram-${accent(node)})"><span class="node-icon">${icon(type,node.component_id)}</span><span class="node-copy"><span class="node-title">${label}</span><span class="node-subtitle">${escapeHtml(node.details||componentName(node))}</span>${node.reference?'<span class="node-citation">Source linked</span>':""}</span>${type!=="zone"?'<span class="node-port" aria-hidden="true" title="Drag to connect components"></span>':""}</button>`;
  }
  function render() {
    if(!draft)return;
    $("diagram-empty").hidden=draft.nodes.length>0;
    $("diagram-zones").innerHTML=draft.nodes.filter(node=>kind(node)==="zone").map(nodeMarkup).join("");
    $("diagram-nodes").innerHTML=draft.nodes.filter(node=>kind(node)!=="zone").map(nodeMarkup).join("");
    const nodes=new Map(draft.nodes.map(node=>[node.id,node.label]));
    $("diagram-links").hidden=!draft.edges.length;
    $("diagram-links").querySelector("ul").innerHTML=draft.edges.map((edge,index)=>{
      const label=escapeHtml(`${nodes.get(edge.source)} → ${nodes.get(edge.target)}${edge.label?" · "+edge.label:""}`);
      return `<li><button type="button" data-edit-edge="${index}">${label}</button><button class="btn" type="button" data-disconnect="${index}" aria-label="Remove connection ${label}">Remove connection</button></li>`;
    }).join("");
    $("diagram-count").textContent=`${draft.nodes.length} components · ${draft.edges.length} connections`;
    selection();draw();
  }
  function renderPalette(query="") {
    const term=query.trim().toLowerCase();
    const imported=components.filter(item=>item.name.toLowerCase().includes(term)).sort((a,b)=>a.name.localeCompare(b.name));
    const custom=imported.length?`<section class="diagram-stencil-group"><h4>My components</h4><div class="diagram-stencil-grid">${imported.map(item=>`<div class="diagram-custom-tile"><button type="button" class="diagram-stencil" data-stencil="${customChoice(item.id)}" draggable="true" style="--node-colour:var(--diagram-slate)">${icon("custom",item.id)}<span>${escapeHtml(item.name)}</span></button><button type="button" class="diagram-component-remove" data-remove-component="${item.id}" title="Remove unused component" aria-label="Remove component ${escapeHtml(item.name)}">×</button></div>`).join("")}</div></section>`:"";
    $("diagram-stencils").innerHTML=custom+stencilGroups.map(([title,types])=>{
      const visible=types.filter(type=>stencils[type][0].toLowerCase().includes(term)).sort((a,b)=>stencils[a][0].localeCompare(stencils[b][0]));
      if(!visible.length)return "";
      return `<section class="diagram-stencil-group"><h4>${title}</h4><div class="diagram-stencil-grid">${visible.map(type=>`<button type="button" class="diagram-stencil" data-stencil="${type}" draggable="true" style="--node-colour:var(--diagram-${stencils[type][1]})">${icon(type)}<span>${stencils[type][0]}</span></button>`).join("")}</div></section>`;
    }).join("");
  }
  function refreshComponentOptions() {
    const builtins=Object.entries(stencils).filter(([type])=>type!=="custom")
      .map(([type,info])=>new Option(info[0],type));
    const options=components.map(item=>new Option(item.name+" (custom)",customChoice(item.id)));
    $("diagram-kind").replaceChildren(...[...builtins,...options].sort((a,b)=>a.text.localeCompare(b.text)));
    renderPalette($("diagram-component-search").value);
  }
  function componentStatus(message,error=false) {
    const control=$("diagram-component-status");
    control.textContent=message;control.classList.toggle("is-error",error);
  }
  function clearComponentForm() {
    $("diagram-component-form").reset();
    $("diagram-component-save").disabled=false;
    $("diagram-component-import").open=false;
    componentStatus("");
  }
  const palette=$("diagram-stencils");
  refreshComponentOptions();
  for(const id of ["diagram-accent","diagram-edge-accent"])$(id).replaceChildren(...Object.keys(colours).map(name=>new Option(name[0].toUpperCase()+name.slice(1),name)));
  $("diagram-wires").querySelector("defs").innerHTML=markers("diagram-arrow");
  $("diagram-component-search").addEventListener("input",event=>renderPalette(event.target.value));
  $("diagram-component-file").addEventListener("change",event=>{
    const file=event.target.files[0];
    if(file&&!$("diagram-component-name").value.trim())$("diagram-component-name").value=file.name.replace(/\.[^.]+$/,"").slice(0,80);
  });
  $("diagram-component-form").addEventListener("submit",async event=>{
    event.preventDefault();
    const id=owner,token=epoch,file=$("diagram-component-file").files[0];
    const name=$("diagram-component-name").value.trim();
    if(!id||!file||!name){componentStatus("Choose an image and enter a component name.",true);return;}
    $("diagram-component-save").disabled=true;
    componentStatus("Importing component…");
    try{
      const image=await diagramComponentImport.prepare(file);
      if(epoch!==token||owner!==id)return;
      const item=await apiPost(`/api/cases/${id}/graph/components`,{name,image});
      if(epoch!==token||owner!==id)return;
      components.push(item);
      clearComponentForm();
      $("diagram-component-search").value="";
      refreshComponentOptions();selection();
      componentStatus(`Added ${item.name} to My components.`);
    }catch(error){
      if(epoch===token&&owner===id)componentStatus(error.message,true);
    }finally{
      if(epoch===token&&owner===id)$("diagram-component-save").disabled=false;
    }
  });
  function add(type,label,x,y,details="",componentId=null) {
    if(!draft||draft.nodes.length>=250)return;
    remember();
    const index=draft.nodes.length;
    const node={id:uuid(),kind:type,label,accent:stencils[type][1],details,
      x:position(x??(canvas.scrollLeft/zoom+24+(index%3)*224)),
      y:position(y??(canvas.scrollTop/zoom+30+Math.floor(index/3)*98))};
    if(type==="zone")Object.assign(node,{width:420,height:250});
    if(type==="custom")node.component_id=componentId;
    draft.nodes.push(node);selected=node.id;selectedIds=new Set([selected]);edgeIndex=-1;connectionMode();changed();render();
  }
  function addChoice(value,x,y) {
    const info=choiceInfo(value);
    if(info)add(info.kind,info.label,x,y,"",info.component_id);
  }
  async function removeComponent(button){
    const id=owner,token=epoch,component=componentById(button.dataset.removeComponent);
    if(!component||!id)return;
    const uses=graph=>graph?.nodes.some(node=>node.component_id===component.id);
    if(uses(draft)||saved.some(uses)){
      componentStatus("This component is used in a diagram. Remove or replace those nodes first.",true);
      return;
    }
    const hasCustom=snapshot=>uses(JSON.parse(snapshot));
    const oldEdits=past.some(hasCustom)||future.some(hasCustom);
    const warning=oldEdits?" Some undo/redo steps that used it will also be removed.":"";
    if(!window.confirm(`Remove “${component.name}” from this case's component library?${warning}`))return;
    button.disabled=true;panel.inert=true;
    try{
      await api(`/api/cases/${id}/graph/components/${component.id}`,{method:"DELETE"});
      if(epoch!==token||owner!==id)return;
      components=components.filter(item=>item.id!==component.id);
      past=past.filter(item=>!hasCustom(item));future=future.filter(item=>!hasCustom(item));updateHistory();
      refreshComponentOptions();selection();
      componentStatus(`Removed ${component.name}.`);
    }catch(error){
      if(epoch===token&&owner===id)componentStatus(error.message,true);
    }finally{
      if(epoch===token&&owner===id){button.disabled=false;panel.inert=false;}
    }
  }
  palette.addEventListener("click",event=>{
    const remove=event.target.closest("[data-remove-component]");
    if(remove){removeComponent(remove);return;}
    const type=event.target.closest("[data-stencil]")?.dataset.stencil;
    if(type)addChoice(type);
  });
  palette.addEventListener("dragstart",event=>{
    const type=event.target.closest("[data-stencil]")?.dataset.stencil;
    if(type){event.dataTransfer.setData("application/x-kogarasu-diagram",type);event.dataTransfer.effectAllowed="copy";}
  });
  canvas.addEventListener("dragover",event=>{
    if(event.dataTransfer.types.includes("application/x-kogarasu-diagram")){event.preventDefault();event.dataTransfer.dropEffect="copy";}
  });
  canvas.addEventListener("drop",event=>{
    const type=event.dataTransfer.getData("application/x-kogarasu-diagram");
    if(!choiceInfo(type))return;
    event.preventDefault();
    const point=canvasPoint(event);
    addChoice(type,point.x-40,point.y-20);
  });
  // These are empty review frameworks, not assertions about a real case.
  const reviewTemplates = {
    custody: {
      name:"Evidence custody", description:"Original, working copy and review record",
      nodes:[
        ["disk","Original evidence",35,75,"Original source · add acquisition reference"],
        ["document","Acquisition record",310,75,"Record custodian and date"],
        ["storage","Working copy",35,235,"Record integrity verification"],
        ["log","Handling log",310,235,"Document access and transfers"],
        ["document","Review record",585,235,"Cite original evidence"]
      ],
      edges:[[0,1,"Document"],[0,2,"Verify copy"],[2,3,"Record handling"],[3,4,"Cite"]]
    },
    chronology: {
      name:"Event chronology", description:"Source-linked observations and gaps",
      nodes:[
        ["log","Earlier observation",30,125,"Time and source required"],
        ["log","Later observation",305,125,"Time and source required"],
        ["generic","Unresolved interval",580,125,"Unknown until corroborated"],
        ["document","Chronology notes",305,280,"Record timezone and uncertainty"]
      ],
      edges:[[0,1,"Compare times"],[1,2,"Review gap"],[1,3,"Document"]]
    },
    identity: {
      name:"Identity review", description:"Compare account, host and source records",
      nodes:[
        ["identity","Account under review",300,45,"Identity not yet attributed"],
        ["workstation","Observed endpoint",30,225,"Add source reference"],
        ["log","Authentication record",300,225,"Add time and source reference"],
        ["document","Corroborating record",570,225,"Identity evidence"]
      ],
      edges:[[1,0,"Review"],[2,0,"Compare"],[3,0,"Corroborate"]]
    },
    provenance: {
      name:"Process provenance", description:"Parentage and source corroboration",
      nodes:[
        ["process","Process under review",305,35,"Record host, process ID and time"],
        ["process","Parent candidate",30,205,"Unconfirmed parentage"],
        ["log","Creation record",305,205,"Add original record"],
        ["file","Image metadata",580,205,"Record source and identity"]
      ],
      edges:[[1,0,"Unconfirmed",{dashed:true}],[2,0,"Corroborate"],[3,0,"Compare"]]
    },
    hypotheses: {
      name:"Hypothesis review", description:"Separate interpretation from supporting or conflicting evidence",
      nodes:[
        ["generic","Working hypothesis",305,40,"Analyst interpretation · unverified"],
        ["document","Supporting observation",30,210,"Link a source row"],
        ["document","Conflicting observation",305,210,"Link a source row"],
        ["generic","Open question",580,210,"Specify missing evidence"]
      ],
      edges:[[1,0,"Review support"],[2,0,"Review conflict"],[3,0,"Unresolved",{dashed:true}]]
    },
    inventory: {
      name:"Asset inventory", description:"Document devices, services and inventory sources",
      nodes:[
        ["network","Asset register",305,40,"Scope and collection date"],
        ["server","System under review",30,210,"Record identifiers"],
        ["application","Application inventory",305,210,"Record versions and source"],
        ["document","Inventory source",580,210,"Link source record"]
      ],
      edges:[[1,0,"Inventory"],[2,0,"Inventory"],[3,0,"Cite"]]
    }
  };
  const moreTemplates=$("diagram-more-templates");
  for(const [key,item] of Object.entries(reviewTemplates)){
    const button=document.createElement("button");
    button.type="button";button.className="diagram-template";
    button.setAttribute("aria-label",item.name+" template");
    const heading=document.createElement("strong"),description=document.createElement("small");
    heading.textContent=item.name;description.textContent=item.description;
    button.append(heading,description);button.addEventListener("click",()=>template(key));
    moreTemplates.append(button);
  }
  function template(type) {
    if(!draft)return;
    if(draft.nodes.length&&!window.confirm("Replace this diagram with the template? You can undo this."))return;
    remember();
    const nodes=[],edges=[];
    const node=(type,label,x,y,details,extra={})=>{
      const id=uuid();nodes.push({id,kind:type,label,x,y,details,accent:stencils[type][1],...extra});return id;
    };
    const connect=(source,target,label="",extra={})=>edges.push({source,target,label,route:"orthogonal",direction:"both",accent:"slate",...extra});
    if(type==="network") {
      node("zone","Perimeter zone",28,116,"Segment A",{width:832,height:148,accent:"amber"});
      node("zone","Internal network",28,288,"Segment B",{width:832,height:310,accent:"cyan"});
      const cloud=node("cloud","External network",343,18,"Upstream");
      const firewall=node("firewall","Gateway",343,170,"Perimeter firewall");
      const sw=node("switch","Core switch",343,346,"Distribution");
      const workstation=node("workstation","Workstation",75,475,"Client endpoint");
      const server=node("server","Application server",343,475,"Internal service");
      const database=node("database","Data store",611,475,"Inventory records");
      connect(cloud,firewall,"WAN");connect(firewall,sw,"LAN");connect(sw,workstation,"Access");connect(sw,server,"Service");connect(sw,database,"Data");
      draft.name="Network topology";
    } else if(reviewTemplates[type]){
      const item=reviewTemplates[type];
      const ids=item.nodes.map(values=>node(...values));
      for(const [source,target,label,extra={}] of item.edges)connect(ids[source],ids[target],label,{direction:"none",...extra});
      draft.name=item.name;
    } else {
      const data=node("storage","Evidence",35,155,"Original collection");
      const review=node("document","Source review",260,155,"Relevant records");
      const note=node("generic","Findings",485,155,"Analyst interpretation");
      const report=node("document","Client report",710,155,"Verified delivery");
      connect(data,review,"Import",{direction:"forward"});connect(review,note,"Review",{direction:"forward"});connect(note,report,"Cite",{direction:"forward"});
      draft.name="Investigation flow";
    }
    draft.nodes=nodes;draft.edges=edges;selected="";selectedIds.clear();edgeIndex=-1;connectionMode();
    $("diagram-name").value=draft.name;changed();render();fit();
  }
  $("diagram-network-template").addEventListener("click",()=>template("network"));
  $("diagram-flow-template").addEventListener("click",()=>template("flow"));
  $("diagram-undo").addEventListener("click",()=>history(past,future));
  $("diagram-redo").addEventListener("click",()=>history(future,past));
  const zoomStep=()=>zoom<.5?zoom*.25:.25;
  $("diagram-zoom-out").addEventListener("click",()=>setZoom(zoom-zoomStep()));
  $("diagram-zoom-in").addEventListener("click",()=>setZoom(zoom+zoomStep()));
  $("diagram-fit").addEventListener("click",fit);
  $("diagram-snap").addEventListener("click",event=>{snapped=!snapped;event.currentTarget.setAttribute("aria-pressed",String(snapped));});
  $("diagram-pan").addEventListener("click",event=>{pan=!pan;event.currentTarget.setAttribute("aria-pressed",String(pan));canvas.classList.toggle("is-panning",pan);});
  canvas.addEventListener("wheel",event=>{if(event.ctrlKey||event.metaKey){event.preventDefault();setZoom(zoom*(event.deltaY<0?1.1:1/1.1));}},{passive:false});
  canvas.addEventListener("pointerdown",event=>{
    if(!(pan||event.button===1)||!event.isPrimary)return;
    event.preventDefault();event.stopPropagation();
    const scale=canvas.getBoundingClientRect().width/canvas.offsetWidth||1;
    panDrag={id:event.pointerId,x:event.clientX,y:event.clientY,left:canvas.scrollLeft,top:canvas.scrollTop,scale};
    canvas.setPointerCapture(event.pointerId);
  },true);
  canvas.addEventListener("pointermove",event=>{
    if(panDrag?.id===event.pointerId)canvas.scrollTo(panDrag.left+(panDrag.x-event.clientX)/panDrag.scale,panDrag.top+(panDrag.y-event.clientY)/panDrag.scale);
  });
  canvas.addEventListener("lostpointercapture",event=>{if(panDrag?.id===event.pointerId)panDrag=null;});
  new ResizeObserver(()=>draw()).observe(canvas);

  async function open(force=false) {
    const id=state.openCase?.id;
    if(!id)return;
    if(!force&&owner===id&&draft){selection();draw();return;}
    const token=++epoch;owner=id;panel.inert=true;status("Reading saved graphs…");
    try {
      const [response,library]=await Promise.all([
        api(`/api/cases/${id}/graph/diagrams`),api(`/api/cases/${id}/graph/components`)
      ]);
      if(epoch!==token||state.openCase?.id!==id)return;
      saved=response.graphs;components=library.components;
      clearComponentForm();refreshComponentOptions();
      use(saved.find(item=>item.id===draft?.id)||saved[0]);
    } catch(error) {
      if(epoch===token){status(error.message);say(error.message,true);}
    } finally {if(epoch===token)panel.inert=false;}
  }
  function reset() {
    epoch++;owner=null;saved=[];components=[];draft=drag=null;
    selected="";selectedIds.clear();clearMarquee();dirty=false;panel.inert=false;edgeIndex=-1;
    past=[];future=[];baseline="";updateHistory();
    clearComponentForm();$("diagram-component-search").value="";
    refreshComponentOptions();
    $("diagram-picker").replaceChildren(new Option("New diagram",""));
    for(const id of ["diagram-name","diagram-new-label","diagram-label","diagram-details"])$(id).value="";
    $("diagram-inspector").hidden=true;
    $("diagram-group-selection").hidden=true;
    $("diagram-selection-title").textContent="No selection";
    $("diagram-source-hint").textContent="";
    $("diagram-source").hidden=true;
    $("diagram-target").replaceChildren();
    configureEdge(null);connectionMode();clearPortDrag();
    $("diagram-nodes").replaceChildren();$("diagram-zones").replaceChildren();
    $("diagram-wires").querySelector("g").replaceChildren();
    $("diagram-links").querySelector("ul").replaceChildren();$("diagram-links").hidden=true;
    $("diagram-count").textContent="";
    $("diagram-overview-map").replaceChildren();$("diagram-overview").hidden=true;
    $("diagram-empty").hidden=false;status("");
    stage.style.width="";stage.style.height="";setZoom(1,false);canvas.scrollTo(0,0);
  }
  function switchTo(item) {
    if(dirty&&!window.confirm("Discard unsaved changes to this graph?")){refreshPicker();return;}
    use(item);$("diagram-name").focus();
  }
  $("diagram-picker").addEventListener("change",event=>switchTo(saved.find(item=>item.id===event.target.value)));
  $("diagram-new").addEventListener("click",()=>switchTo(null));
  $("diagram-name").addEventListener("focus",()=>{if(draft)$("diagram-name").dataset.before=draft.name;});
  $("diagram-name").addEventListener("input",event=>{if(draft){draft.name=event.target.value;changed();}});
  $("diagram-name").addEventListener("change",event=>{
    if(!draft)return;
    const value=draft.name;draft.name=event.target.dataset.before??value;remember();draft.name=value;changed();
  });
  $("diagram-save").addEventListener("click",async()=>{
    if(!draft)return;
    if(!draft.name.trim()){status("Give the graph a name.");$("diagram-name").focus();return;}
    const token=epoch;panel.inert=true;
    try {
      const item=await apiPost(`/api/cases/${owner}/graph/diagrams`,draft);
      if(token!==epoch)return;
      saved=[...saved.filter(graph=>graph.id!==item.id),item];draft=structuredClone(item);
      baseline=snapshot();dirty=false;$("diagram-name").value=draft.name;refreshPicker();render();status("Saved in this case");
    } catch(error) {
      if(token!==epoch)return;
      status(error.message);
      if(error.status===409&&window.confirm("Reload the saved graph and discard your unsaved changes?"))await open(true);
    } finally {if(token===epoch)panel.inert=false;}
  });
  $("diagram-add").addEventListener("submit",event=>{
    event.preventDefault();const label=$("diagram-new-label").value.trim();
    if(label){add("generic",label);$("diagram-new-label").value="";}
  });
  function editNode(values) {
    const node=point();if(!node)return;
    remember();Object.assign(node,values);
    if(kind(node)!=="zone"){delete node.width;delete node.height;}
    if(kind(node)!=="custom")delete node.component_id;
    changed();render();
  }
  $("diagram-edit").addEventListener("submit",event=>{
    event.preventDefault();const label=$("diagram-label").value.trim();if(label)editNode({label});
  });
  $("diagram-kind").addEventListener("change",event=>{
    const info=choiceInfo(event.target.value);
    if(info)editNode({kind:info.kind,accent:info.accent,component_id:info.component_id});
  });
  $("diagram-accent").addEventListener("change",event=>editNode({accent:event.target.value}));
  $("diagram-details").addEventListener("change",event=>editNode({details:event.target.value.trim()}));
  for(const [id,key,min,max] of [["diagram-zone-width","width",160,2200],["diagram-zone-height","height",100,1800]]) {
    $(id).addEventListener("change",event=>editNode({[key]:Math.min(max,Math.max(min,Math.round(Number(event.target.value)||min)))}));
  }
  $("diagram-duplicate").addEventListener("click",()=>{
    const node=point();if(!node||draft.nodes.length>=250)return;
    remember();const copy={...structuredClone(node),id:uuid(),x:position(node.x+36),y:position(node.y+36)};
    draft.nodes.push(copy);selected=copy.id;selectedIds=new Set([selected]);connectionMode();changed();render();
  });
  function removeSelection(){
    if(!draft||!selectedIds.size)return;
    remember();draft.nodes=draft.nodes.filter(item=>!selectedIds.has(item.id));
    draft.edges=draft.edges.filter(edge=>!selectedIds.has(edge.source)&&!selectedIds.has(edge.target));
    selected="";selectedIds.clear();edgeIndex=-1;connectionMode();changed();render();canvas.focus({preventScroll:true});
  }
  $("diagram-remove").addEventListener("click",removeSelection);
  $("diagram-remove-selection").addEventListener("click",removeSelection);
  function connect(source,target) {
    if(!source||!target||target===source)return;
    const editing=draft.edges[edgeIndex];
    const same=draft.edges.find(item=>item.source===source&&item.target===target);
    if(editing&&same&&editing!==same){status("This connection already exists.");return;}
    const edge=editing||same;
    if(!edge&&draft.edges.length>=500){status("This graph already has 500 connections.");return;}
    remember();
    const values={source,target,label:$("diagram-edge-label").value.trim(),route:$("diagram-route").value,
      direction:$("diagram-direction").value,accent:$("diagram-edge-accent").value,dashed:$("diagram-dashed").checked};
    if(edge)Object.assign(edge,values);else draft.edges.push(values);
    edgeIndex=-1;configureEdge(null);connectionMode();changed();render();
  }
  $("diagram-connect").addEventListener("submit",event=>{event.preventDefault();connect(selected,$("diagram-target").value);});
  $("diagram-connect-canvas").addEventListener("click",()=>connectionMode(linking?"":selected));
  function editEdge(index) {
    const edge=draft.edges[index];if(!edge)return;
    selected=edge.source;selectedIds=new Set([selected]);edgeIndex=index;connectionMode();selection();
    $("diagram-target").value=edge.target;configureEdge(edge);draw();
    $("diagram-connect").scrollIntoView({block:"nearest"});
  }
  $("diagram-wires").addEventListener("click",event=>{
    if(event.target.dataset.edge!==undefined)editEdge(Number(event.target.dataset.edge));
  });
  $("diagram-links").addEventListener("click",event=>{
    const edit=event.target.closest("[data-edit-edge]");
    if(edit){editEdge(Number(edit.dataset.editEdge));return;}
    const button=event.target.closest("[data-disconnect]");
    if(button){remember();draft.edges.splice(Number(button.dataset.disconnect),1);edgeIndex=-1;changed();render();}
  });
  function setSelection(ids,primary="") {
    selectedIds=new Set(ids);
    const next=selectedIds.has(primary)?primary:[...selectedIds].at(-1)||"";
    if(selected!==next||edgeIndex>=0)configureEdge(null);
    selected=next;edgeIndex=-1;selection();draw();
  }
  function select(button) {setSelection([button.dataset.point],button.dataset.point);}
  function modifySelection(button,event,base=selectedIds) {
    const id=button.dataset.point;
    const toggle=event.ctrlKey||event.metaKey, additive=toggle||event.shiftKey;
    const ids=additive?new Set(base):new Set();
    if(toggle&&ids.has(id))ids.delete(id);else ids.add(id);
    setSelection(ids,id);
  }
  function clearMarquee(){
    marquee=null;$("diagram-marquee").hidden=true;
  }
  function canvasPoint(event) {
    const box=stage.getBoundingClientRect();
    // Browser bounds are in physical CSS pixels; offsetWidth/Height exclude
    // both the interface's CSS zoom and the diagram's own CSS zoom.
    const sx=box.width/stage.offsetWidth||zoom, sy=box.height/stage.offsetHeight||zoom;
    return {x:(event.clientX-box.x)/sx,y:(event.clientY-box.y)/sy};
  }
  // Full containment avoids selecting a large zone merely because it overlaps the box.
  function updateMarquee(event){
    const end=canvasPoint(event),start=marquee.start;
    const x=Math.min(start.x,end.x),y=Math.min(start.y,end.y);
    const w=Math.abs(end.x-start.x),h=Math.abs(end.y-start.y);
    const physical=stage.getBoundingClientRect().width/stage.offsetWidth||zoom;
    if(Math.hypot(w,h)*physical<3&&!marquee.started)return;
    marquee.started=true;
    const box=$("diagram-marquee");
    box.hidden=false;Object.assign(box.style,{left:x+"px",top:y+"px",width:w+"px",height:h+"px"});
    const ids=new Set(marquee.base);
    for(const node of draft.nodes){
      const size=dimension(node);
      if(node.x<x||node.y<y||node.x+size.w>x+w||node.y+size.h>y+h)continue;
      if(marquee.toggle&&ids.has(node.id))ids.delete(node.id);else ids.add(node.id);
    }
    setSelection(ids);
  }
  canvas.addEventListener("pointerdown",event=>{
    if(!draft||pan||linking||event.button!==0||!event.isPrimary||event.target.closest(".diagram-node,.diagram-wire-hit"))return;
    const toggle=event.ctrlKey||event.metaKey;
    // Commit an inspector edit on blur before selecting a different node/group.
    canvas.focus({preventScroll:true});
    marquee={id:event.pointerId,start:canvasPoint(event),base:toggle||event.shiftKey?new Set(selectedIds):new Set(),toggle,started:false};
    canvas.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  canvas.addEventListener("pointermove",event=>{if(marquee?.id===event.pointerId)updateMarquee(event);});
  canvas.addEventListener("pointerup",event=>{
    if(marquee?.id!==event.pointerId)return;
    updateMarquee(event);
    if(!marquee.started)setSelection(marquee.base);
    clearMarquee();
  });
  canvas.addEventListener("lostpointercapture",event=>{if(marquee?.id===event.pointerId)clearMarquee();});
  function clearPortDrag() {
    portDrag=null;
    $("diagram-link-preview").setAttribute("hidden","");
    if(!linking)$("diagram-canvas-tip").textContent="";
  }
  function startPortDrag(button,event) {
    select(button);
    connectionMode();
    const node=point(),size=dimension(node);
    portDrag={id:event.pointerId,source:node.id,x:node.x+size.w,y:node.y+size.h/2};
    button.setPointerCapture(event.pointerId);
    $("diagram-link-preview").removeAttribute("hidden");
    $("diagram-canvas-tip").textContent="Drag to a destination component";
    drawPortDrag(event);
  }
  function drawPortDrag(event) {
    if(portDrag?.id!==event.pointerId)return;
    const {x,y}=canvasPoint(event);
    $("diagram-link-preview").setAttribute("d",`M${portDrag.x} ${portDrag.y} L${x} ${y}`);
  }
  function finishPortDrag(event) {
    if(portDrag?.id!==event.pointerId)return;
    const source=portDrag.source;
    const target=document.elementFromPoint(event.clientX,event.clientY)?.closest(".diagram-node")?.dataset.point;
    clearPortDrag();
    if(target&&source!==target)connect(source,target);
  }
  const layers=[$("diagram-nodes"),$("diagram-zones")];
  for(const layer of layers) {
    layer.addEventListener("click",event=>{
      const button=event.target.closest(".diagram-node");
      if(!button||event.target.closest(".node-port"))return;
      if(linking&&linking!==button.dataset.point){connect(linking,button.dataset.point);return;}
      if(event.detail===0)modifySelection(button,event);
    });
    layer.addEventListener("pointerdown",event=>{
      let button=event.target.closest(".diagram-node");
      if(!button||event.button!==0||!event.isPrimary||pan||linking)return;
      const id=button.dataset.point;
      if(panel.contains(document.activeElement)&&document.activeElement.matches("input,textarea,select")){
        document.activeElement.blur();
        button=layer.querySelector(`[data-point="${id}"]`);
        if(!button)return;
      }
      if(event.target.closest(".node-port")){
        event.preventDefault();
        startPortDrag(button,event);
        return;
      }
      const before=new Set(selectedIds);
      // Preserve a group on pointerdown to let the analyst drag any selected member.
      if(!before.has(id))modifySelection(button,event);
      else setSelection(before,id);
      button.focus({preventScroll:true});
      const node=point();
      drag={button,id:event.pointerId,x:node.x,y:node.y,px:event.clientX,py:event.clientY,scale:button.getBoundingClientRect().width/button.offsetWidth,started:false,members:movementGroup(),before};
      button.setPointerCapture(event.pointerId);
    });
    layer.addEventListener("pointermove",event=>{
      if(portDrag?.id===event.pointerId){drawPortDrag(event);return;}
      if(drag?.id!==event.pointerId)return;
      if(!drag.started&&Math.hypot(event.clientX-drag.px,event.clientY-drag.py)<3)return;
      if(!drag.started){remember();drag.started=true;}
      const snap=value=>position(snapped?Math.round(value/20)*20:value);
      move(drag.button,snap(drag.x+(event.clientX-drag.px)/drag.scale),snap(drag.y+(event.clientY-drag.py)/drag.scale),drag.members);
    });
    layer.addEventListener("pointerup",event=>{
      finishPortDrag(event);
      if(drag?.id===event.pointerId&&!drag.started)modifySelection(drag.button,event,drag.before);
    });
    layer.addEventListener("lostpointercapture",()=>{drag=null;clearPortDrag();});
    layer.addEventListener("keydown",event=>{
      const button=event.target.closest(".diagram-node");
      const direction={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[event.key];
      if(!button||!direction)return;
      event.preventDefault();
      if(selectedIds.has(button.dataset.point))setSelection(selectedIds,button.dataset.point);else select(button);
      remember();const step=event.shiftKey?40:10;
      move(button,position(point().x+direction[0]*step),position(point().y+direction[1]*step));
      button.scrollIntoView({block:"nearest",inline:"nearest"});
    });
  }
  function zoneMembers(node) {
    if(!node||kind(node)!=="zone")return [];
    const {w,h}=dimension(node);
    return draft.nodes.filter(other=>{
      if(other===node)return false;
      const size=dimension(other);
      return other.x>=node.x&&other.y>=node.y&&other.x+size.w<=node.x+w&&other.y+size.h<=node.y+h;
    });
  }
  function movementGroup(){
    const nodes=draft.nodes.filter(node=>selectedIds.has(node.id));
    return [...new Set(nodes.flatMap(node=>[node,...zoneMembers(node)]))];
  }
  function move(button,x,y,group=movementGroup()) {
    const node=point();if(!node||node.x===x&&node.y===y)return;
    const dx=Math.max(-Math.min(...group.map(n=>n.x)),Math.min(8000-Math.max(...group.map(n=>n.x)),x-node.x));
    const dy=Math.max(-Math.min(...group.map(n=>n.y)),Math.min(8000-Math.max(...group.map(n=>n.y)),y-node.y));
    for(const item of group){
      item.x+=dx;item.y+=dy;
      const element=item===node?button:panel.querySelector(`[data-point="${item.id}"]`);
      element.style.left=item.x+"px";element.style.top=item.y+"px";
    }
    changed();draw();
  }
  panel.addEventListener("keydown",event=>{
    if(event.target.matches("input,textarea,select"))return;
    if(event.key==="Escape"){
      if(linking||portDrag){connectionMode();clearPortDrag();}
      else{clearMarquee();setSelection([]);}
      return;
    }
    if(event.key==="Delete"&&selectedIds.size){
      event.preventDefault();event.stopPropagation();removeSelection();return;
    }
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==="z"){
      event.preventDefault();event.stopPropagation();event.shiftKey?history(future,past):history(past,future);
    }
  });
  $("diagram-attach").addEventListener("click",async()=>{
    const id=owner,node=point(),graph=draft,grid=capturedGrid(),selected=state.selected;
    if(!node||selected==null||state.selection.size!==1||grid.caseId!==id)return;
    try {
      const row=await readSourceProof(id,grid.index,selected,grid.recordedPath);
      if(owner!==id||draft!==graph||point()!==node||!grid.current()||state.selected!==selected)return;
      if(!row.reference){status("This row has no original source reference.");return;}
      remember();node.reference=row.reference;changed();render();
    } catch(error){if(owner===id)status(error.message);}
  });
  $("diagram-source").addEventListener("click",async()=>{
    const id=owner,node=point();
    if(!node?.reference||node.reference.unavailable)return;
    try {
      const row=await api(`/api/cases/${id}/tracking/source?${new URLSearchParams(node.reference)}`);
      if(state.openCase?.id!==id||panel.hidden||point()!==node)return;
      await openVerifiedSource(row,id,"My graphs");
    } catch(error){if(owner===id)status(error.message);}
  });
  const xmlText=value=>escapeHtml(String(value).replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]/g,""));
  function exportedSvg() {
    const area=extent();
    const legend=draft.nodes.filter(node=>node.label.length>(kind(node)==="zone"?70:23)||(node.details||"").length>(kind(node)==="zone"?80:23));
    const legendNumbers=new Map(legend.map((node,index)=>[node.id,index+1]));
    const w=Math.max(legend.length?720:360,area.w);
    const wrap=(value,max)=>{
      const lines=[];
      let remaining=String(value);
      while(remaining.length>max){
        const split=remaining.lastIndexOf(" ",max);
        const offset=split>max/2?split:max;
        lines.push(remaining.slice(0,offset));
        remaining=remaining.slice(offset).trimStart();
      }
      return [...lines,remaining];
    };
    const titleLines=wrap(draft.name||"Untitled diagram",Math.max(22,Math.floor((w-32)/12)));
    const headingHeight=28+titleLines.length*23;
    const diagramHeight=Math.max(240,area.h)+headingHeight+5;
    const heading=titleLines.map((line,index)=>`<text x="16" y="${29+index*23}" font-size="18" font-weight="700" fill="#263647">${xmlText(line)}</text>`).join("");
    let legendY=diagramHeight+30;
    const key=legend.length?`<text x="16" y="${legendY}" font-size="15" font-weight="700" fill="#263647">Component details</text>`:"";
    if(legend.length)legendY+=24;
    const entries=legend.map(node=>{
      const max=Math.max(30,Math.floor((w-80)/9));
      const title=wrap(`#${legendNumbers.get(node.id)} · ${node.label}`,max);
      const notes=node.details?wrap(node.details,max):[];
      const lines=[...title.map(text=>({text,weight:700})),...notes.map(text=>({text,weight:400}))];
      const markup=lines.map((line,index)=>`<text x="16" y="${legendY+index*16}" font-size="12" font-weight="${line.weight}" fill="#263647">${xmlText(line.text)}</text>`).join("");
      legendY+=lines.length*16+12;
      return markup;
    }).join("");
    const h=legend.length?legendY+12:diagramHeight;
    function drawNode(node) {
      const {w,h}=dimension(node),type=kind(node),colour=colours[accent(node)];
      const zone=type==="zone",number=legendNumbers.get(node.id);
      const shortened=node.label.length>(zone?70:23)?node.label.slice(0,zone?67:20)+"…":node.label;
      const label=xmlText((number?`#${number} `:"")+shortened);
      const detail=node.details||componentName(node);
      const details=xmlText(detail.length>(zone?80:23)?detail.slice(0,zone?77:20)+"…":detail);
      return `<g transform="translate(${node.x} ${node.y+headingHeight})"><title>${xmlText(node.label)}</title><desc>${xmlText(node.details||"")}</desc><rect width="${w}" height="${h}" rx="8" fill="${zone?colour:"#fff"}" fill-opacity="${zone?.08:1}" stroke="${colour}" ${zone?'stroke-dasharray="7 4"':""}/><g transform="translate(10 11)" color="${colour}">${type==="custom"&&componentImage(node.component_id)?`<image width="26" height="26" href="${escapeHtml(componentImage(node.component_id))}" preserveAspectRatio="xMidYMid meet"/>`:`<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${stencils[type][2]}</svg>`}</g><text x="44" y="24" font-size="12" font-weight="700" fill="#263647">${label}</text><text x="44" y="42" font-size="10" fill="#526577">${details}</text>${node.reference?'<text x="44" y="56" font-size="9" fill="#2589ce">Source linked</text>':""}</g>`;
    }
    const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" font-family="Arial,sans-serif"><defs>${markers("export-arrow")}</defs><rect width="100%" height="100%" fill="#ffffff"/><title>${xmlText(draft.name||"Untitled diagram")}</title>${heading}${draft.nodes.filter(n=>kind(n)==="zone").map(drawNode).join("")}<g transform="translate(0 ${headingHeight})">${wires("export-arrow",false)}</g>${draft.nodes.filter(n=>kind(n)!=="zone").map(drawNode).join("")}${key}${entries}</svg>`;
    return {svg,w,h};
  }
  function download(blob,extension,name=draft?.name||"diagram") {
    const url=URL.createObjectURL(blob),a=document.createElement("a");
    a.href=url;a.download=name.replace(/[^\p{L}\p{N} _-]+/gu,"_").slice(0,100)+"."+extension;
    a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  $("diagram-export").addEventListener("click",()=>{
    if(draft)download(new Blob([exportedSvg().svg],{type:"image/svg+xml;charset=utf-8"}),"svg");
  });
  $("diagram-export-png").addEventListener("click",()=>{
    if(!draft)return;
    const name=draft.name||"diagram";
    const {svg,w,h}=exportedSvg(),url=URL.createObjectURL(new Blob([svg],{type:"image/svg+xml;charset=utf-8"}));
    const img=new Image();
    img.onload=()=>{
      URL.revokeObjectURL(url);
      const surface=document.createElement("canvas"),scale=Math.min(2,4096/Math.max(w,h));
      surface.width=Math.ceil(w*scale);surface.height=Math.ceil(h*scale);
      surface.getContext("2d").drawImage(img,0,0,surface.width,surface.height);
      surface.toBlob(blob=>{if(blob)download(blob,"png",name);},"image/png");
    };
    img.onerror=()=>{URL.revokeObjectURL(url);status("Could not render the image.");};
    img.src=url;
  });
  const hasDraftFor=caseId=>Boolean(draft&&owner===caseId);
  function confirmLeave() {
    return !dirty||window.confirm("Discard unsaved changes to this graph?");
  }
  window.addEventListener("beforeunload",event=>{
    if(dirty){event.preventDefault();event.returnValue="";}
  });
  return {open,reset,hasDraftFor,confirmLeave};
})();
