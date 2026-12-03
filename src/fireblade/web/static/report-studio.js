/* The report studio coordinates the existing editor, case preview and Writer handoff. */
const reportStudio = (() => {
  const legacyMetrics = [["analyses","Analyses"],["findings","Detection groups"],["actions","Actions"],["indicators","Indicators"]];
  const scopeMetrics = [["analyses","Analyses"],["confirmed","Cited observations"],["actions_included","Recorded actions"],["indicators_included","Confirmed indicators"]];
  let creationGeneration=0;
  let prepared=null;
  let reviewing=false;
  let studioStage=1;

  function drawMetrics(element,record) {
    const data=record?.scope||record;
    const fields=record?.scope?scopeMetrics:legacyMetrics;
    element.replaceChildren(...fields.map(([key,label])=>{
      const card=document.createElement("div");
      card.className="draft-metric";
      const value=document.createElement("strong");
      value.textContent=Number.isInteger(data?.[key])?data[key].toLocaleString():"—";
      const title=document.createElement("span");title.textContent=label;
      card.append(value,title);
      return card;
    }));
  }
  function drawScope(record) {
    const element=$("draft-create-scope");
    element.replaceChildren();
    const scope=record?.scope;
    if(!scope)return;
    const title=document.createElement("strong");title.textContent="What is included — and why";
    const source=document.createElement("div");source.className="draft-scope-summary";
    const count=key=>Number.isInteger(scope[key])?scope[key]:0;
    const items=[
      ["Cited observations",count("confirmed"),"included"],
      ["Unresolved / unsourced",count("open_excluded")+count("unsourced_excluded"),"excluded"],
      ["False positives",count("false_positive_excluded"),"excluded"],
      ["Detector-only records",count("detector_only_excluded"),"excluded"],
      ["Duplicate / excess observations",count("duplicate_excluded")+count("observations_omitted"),"excluded"],
      ["Other indicators",count("indicators_excluded"),"excluded"],
      ["Internal / other actions",count("actions_excluded"),"excluded"]
    ];
    if(scope.detector_summary_included&&Number.isInteger(scope.detector_groups)){
      items.push(["Detector rule groups",scope.detector_groups,"aggregate only"]);
    }
    for(const [label,value,kind] of items){
      const chip=document.createElement("span");chip.dataset.kind=kind;
      chip.textContent=label+": "+value.toLocaleString()+" · "+kind;
      source.append(chip);
    }
    const detail=document.createElement("details");
    const summary=document.createElement("summary");summary.textContent="Selection rules";
    const list=document.createElement("ul");
    for(const line of Object.values(scope.rationale||{})){
      if(typeof line!=="string")continue;
      const li=document.createElement("li");li.textContent=line;list.append(li);
    }
    detail.append(summary,list);element.append(title,source,detail);
  }
  function stage(step) {
    studioStage=step;
    for(const button of document.querySelectorAll("[data-report-stage]")){
      if(Number(button.dataset.reportStage)===studioStage)button.setAttribute("aria-current","step");
      else button.removeAttribute("aria-current");
    }
  }
  function sync(workspace=reportDraftWorkspace) {
    const open=Boolean(workspace?.current&&workspace.ready);
    const editable=open&&!workspace.switching;
    $("draft-studio-case").textContent=state.openCase?.name||"Case report";
    $("draft-studio-state").textContent=!open?"Choose a draft":workspace.conflict?"Revision conflict":workspace.dirty?"Unsaved changes":`Saved · Revision ${workspace.current.revision}`;
    $("draft-review-revision").textContent=open?`Revision ${workspace.current.revision} · ${workspace.current.language==="fr"?"Français":"English"}`:"No document selected";
    drawMetrics($("draft-review-metrics"),open?workspace.current:null);
    for(const id of ["draft-writer-export","draft-writer-import"])$(id).disabled=!editable||Boolean(workspace?.conflict);
    for(const button of document.querySelectorAll("[data-report-stage]")){
      const step=Number(button.dataset.reportStage);
      button.disabled=step===1?Boolean(workspace?.switching):!editable;
    }
    if(!open&&studioStage!==1)stage(1);
    else if(open&&studioStage===1&&!$("draft-create-modal").classList.contains("show"))stage(2);
    const checks=[
      ["Draft generated from the case",open],
      ["Document title present",open&&Boolean($("draft-title").value.trim())],
      ["Report sections available",open&&document.querySelectorAll("#draft-outline button").length>0],
      ["Current revision saved",open&&!workspace.dirty&&!workspace.conflict],
      ["Preview checked by analyst",open&&Boolean(workspace.confirmedPreview&&workspace.confirmedPreview===workspace.reviewed)]
    ];
    $("draft-review-checks").replaceChildren(...checks.map(([label,ready])=>{
      const item=document.createElement("li");
      item.dataset.ready=String(Boolean(ready));
      item.textContent=label;return item;
    }));
  }
  function reset(workspace) {
    clearCreationPreview();
    $("draft-create-modal").classList.remove("show");
    $("draft-writer-import-modal").classList.remove("show");
    $("draft-writer-form").reset();$("draft-writer-status").textContent="";
    $("draft-export-modal").classList.remove("show");
    $("draft-preview-frame").removeAttribute("srcdoc");$("draft-preview-frame").hidden=true;
    $("draft-preview-empty").hidden=false;$("draft-export-result").replaceChildren();
    $("draft-review-panel").classList.remove("expanded");
    $("draft-review-toggle").setAttribute("aria-expanded","false");
    stage(workspace?.current?2:1);sync(workspace);
  }
  function options() {
    return {
      title:$("draft-create-title").value.trim(),
      analyst:$("draft-create-analyst").value.trim(),
      description:$("draft-create-description").value,
      language:$("draft-create-language").value,
      findings:$("draft-create-findings").checked,
      coverage:$("draft-create-coverage").checked
    };
  }
  function showCreationStep(step) {
    $("draft-create-setup").hidden=step!==1;
    $("draft-create-review").hidden=step!==2;
    $("draft-create-next").hidden=step!==1;
    $("draft-create-back").hidden=step!==2;
    $("draft-create-submit").hidden=step!==2;
    $("draft-create-step-label").textContent=`Step ${step} of 2`;
    for(const n of [1,2]){
      const control=$("draft-create-stage-"+n);
      if(step===n)control.setAttribute("aria-current","step");
      else control.removeAttribute("aria-current");
    }
  }
  function clearCreationPreview() {
    prepared=null;reviewing=false;creationGeneration++;
    $("draft-create-preview").removeAttribute("srcdoc");
    $("draft-create-metrics").replaceChildren();
    drawScope(null);
    $("draft-create-preview-title").textContent="";
    $("draft-create-next").disabled=false;
    $("draft-create-submit").disabled=false;
    $("draft-create-status").textContent="";
    showCreationStep(1);
  }
  function beginCreation() {
    clearCreationPreview();
    $("draft-create-case").textContent=state.openCase?.name||"";
    stage(1);
  }
  function cancelCreation() {
    clearCreationPreview();
    $("draft-create-modal").classList.remove("show");
    stage(reportDraftWorkspace?.ready?2:1);
    sync();
  }
  async function reviewCaseData() {
    const workspace=reportDraftWorkspace;
    if(!workspace||workspace.switching||reviewing||!draftActive(workspace))return;
    const generation=++creationGeneration;
    const params=options(),fingerprint=JSON.stringify(params);
    reviewing=true;prepared=null;
    $("draft-create-next").disabled=true;
    $("draft-create-status").textContent="Preparing the case snapshot…";
    const active=()=>creationGeneration===generation&&draftActive(workspace)&&
      $("draft-create-modal").classList.contains("show");
    try{
      const result=await apiPost(`/api/cases/${workspace.caseId}/client-report`,{...params,preview:true});
      if(!active())return;
      if(JSON.stringify(options())!==fingerprint){
        $("draft-create-status").textContent="Settings changed. Review the updated case data.";
        return;
      }
      prepared={token:result.preview_token,fingerprint,caseId:workspace.caseId};
      drawMetrics($("draft-create-metrics"),result);
      drawScope(result);
      $("draft-create-preview").srcdoc=result.html;
      $("draft-create-preview-title").textContent=result.title;
      $("draft-create-status").textContent="Review this snapshot, then create the editable draft.";
      showCreationStep(2);
      $("draft-create-submit").focus();
    }catch(error){
      if(active())$("draft-create-status").textContent=error.message;
    }finally{
      if(active()){reviewing=false;$("draft-create-next").disabled=false;}
    }
  }
  function token(workspace) {
    return prepared?.caseId===workspace.caseId&&prepared.fingerprint===JSON.stringify(options())?prepared.token:null;
  }
  async function openWriterImport() {
    const workspace=reportDraftWorkspace;
    if(!workspace?.ready||workspace.switching||!await flushReportDraft(workspace)||!draftActive(workspace))return;
    $("draft-writer-form").reset();
    $("draft-writer-source").textContent=`Based on “${workspace.current.title}” · revision ${workspace.current.revision}`;
    $("draft-writer-status").textContent="";
    $("draft-writer-submit").disabled=false;
    $("draft-writer-import-modal").classList.add("show");
    $("draft-writer-file").focus();
  }
  function closeWriterImport() {
    if(reportDraftWorkspace?.switching)return;
    $("draft-writer-import-modal").classList.remove("show");
    $("draft-writer-form").reset();
    $("draft-writer-status").textContent="";
  }
  async function importWriter(event) {
    event.preventDefault();
    const workspace=reportDraftWorkspace;
    const file=$("draft-writer-file").files[0];
    if(!workspace?.ready||workspace.switching||!file)return;
    if(!file.name.toLowerCase().endsWith(".odt")){
      $("draft-writer-status").textContent="Choose an OpenDocument text file (.odt).";return;
    }
    if(!await flushReportDraft(workspace)||!draftActive(workspace))return;
    const source=workspace.current;
    const form=new FormData();
    form.append("file",file);
    form.append("revision",String(source.revision));
    const title=$("draft-writer-title").value.trim();
    if(title)form.append("title",title);
    workspace.switching=true;showDraftControls(workspace);
    $("draft-writer-submit").disabled=true;$("draft-writer-close").disabled=true;
    $("draft-writer-status").textContent="Reading the ODT document and creating a new draft…";
    try{
      const response=await fetch(url(draftPath(workspace,source.id)+"/writer-import"),{method:"POST",body:form});
      const result=await response.json().catch(()=>({}));
      if(!draftActive(workspace)||workspace.current?.id!==source.id)return;
      if(!response.ok)throw new Error(result.detail||response.statusText);
      $("draft-writer-import-modal").classList.remove("show");
      $("draft-writer-form").reset();
      mountReportDraft(workspace,result);
      stage(2);
      draftStatus("ODT revision imported as a new draft.");
    }catch(error){
      if(draftActive(workspace))$("draft-writer-status").textContent=error.message;
    }finally{
      workspace.switching=false;
      if(draftActive(workspace)){
        $("draft-writer-submit").disabled=false;$("draft-writer-close").disabled=false;
        showDraftControls(workspace);
      }
    }
  }
  function delivery(workspace) {
    $("draft-delivery-revision").textContent=`${workspace.current.title} · Revision ${workspace.current.revision}`;
  }
  function previewState(ready) {
    $("draft-preview-empty").hidden=Boolean(ready);
    sync();
  }
  function wire() {
    $("draft-first-create").addEventListener("click",openDraftCreation);
    $("draft-create-next").addEventListener("click",reviewCaseData);
    $("draft-create-back").addEventListener("click",clearCreationPreview);
    $("draft-create-close").addEventListener("click",cancelCreation);
    $("draft-review-toggle").addEventListener("click",()=>{
      const visible=$("draft-review-panel").classList.toggle("expanded");
      $("draft-review-toggle").setAttribute("aria-expanded",String(visible));
    });
    $("draft-writer-export").addEventListener("click",()=>openDraftExport(false));
    $("draft-writer-import").addEventListener("click",openWriterImport);
    $("draft-writer-close").addEventListener("click",closeWriterImport);
    $("draft-writer-form").addEventListener("submit",importWriter);
    for(const button of document.querySelectorAll("[data-report-stage]")){
      button.addEventListener("click",()=>{
        const step=Number(button.dataset.reportStage);
        if(step===1){openDraftCreation();return;}
        if(step===2){stage(2);draftFrame().focus();return;}
        openDraftExport(step===3);
      });
    }
  }
  return {stage,sync,reset,beginCreation,cancelCreation,reviewCaseData,token,closeWriterImport,delivery,previewState,wire};
})();
