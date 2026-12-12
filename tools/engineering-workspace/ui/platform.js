"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const nativeFetch = window.fetch.bind(window);
  const loginPage = location.pathname === "/login";
  const protectedPage = location.pathname !== "/" && !loginPage;
  if(location.pathname==="/"){
    const legacyLogin=()=>{
      if(location.hash==="#login-panel")location.replace("/login");
    };
    window.addEventListener("hashchange",legacyLogin);
    legacyLogin();
  }
  const SESSION_KEY = "workspace.origin-session.v2";
  const hosted = location.protocol === "https:";
  function sessionHeaders(){
    if(!pageSession)return {};
    return hosted ? {"X-Workspace-Session":pageSession.marker} :
      {Authorization:"Bearer "+pageSession.token};
  }
  function storedSession(){
    try{
      const value=JSON.parse(localStorage.getItem(SESSION_KEY));
      if(hosted)return typeof value?.id==="string" && typeof value.marker==="string" &&
        /^[a-f0-9]{64}$/.test(value.marker) ? {marker:value.marker,id:value.id} : null;
      return typeof value?.id==="string" && typeof value.token==="string" &&
        /^ws2_[A-Za-z0-9_-]{43}$/.test(value.token) ? value : null;
    }catch{return null;}
  }
  // Pin this page to its original exact-origin session, including across concurrent requests.
  let pageSession = storedSession();
  if(protectedPage)try{
    const accountId=pageSession?.id || "";
    if(sessionStorage.getItem("workspace.account.v1")!==accountId){
      cleanBrowserState();sessionStorage.setItem("workspace.account.v1",accountId);
    }
  }catch{}
  let account = null, current = null, requestBusy = false, refreshTimer = null, revisionParent = null;
  let selection = 0, invalidated = false;
  const el = (tag, value, cls) => {const n=document.createElement(tag);if(value!==undefined)n.textContent=String(value);if(cls)n.className=cls;return n;};
  const safeText = value => JSON.stringify(value,null,2);
  function sessionUnchanged(){
    const current=storedSession();
    return pageSession?.id===current?.id && (hosted ?
      pageSession?.marker===current?.marker : pageSession?.token===current?.token);
  }
  function forgetSession(){
    if(pageSession && sessionUnchanged())try{localStorage.removeItem(SESSION_KEY);}catch{}
  }
  async function session() {
    if(!sessionUnchanged()){invalidatePage();throw Error("This page belongs to an earlier session.");}
    const headers=sessionHeaders();
    const r=await nativeFetch("/api/session",{cache:"no-store",redirect:"error",headers});
    if(!r.ok)throw Error("Session unavailable.");
    const next=(await r.json()).account;
    if(!sessionUnchanged()){invalidatePage();throw Error("This page belongs to an earlier session.");}
    if(pageSession && next?.id!==pageSession.id){
      forgetSession();
      // The public shell must accept a fresh login after clearing its expired credential.
      // A protected shell stays pinned and is invalidated below.
      if(!protectedPage)pageSession=null;
    }
    if(protectedPage && (!next || next.id!==pageSession?.id ||
       location.pathname==="/admin" && next.role!=="admin")){
      invalidatePage();throw Error("This page requires an authorized session.");
    }
    account=next;return account;
  }
  // Attach the non-ambient bearer only to this application's API. Disallow redirects
  // so a future response cannot send a private request to another browser origin.
  async function protectedFetch(resource, options={}){
    if(invalidated)throw Error("Reload the application.");
    if(typeof resource!=="string" || !resource.startsWith("/api/") ){
      return nativeFetch(resource,options);
    }
    if(!sessionUnchanged()){invalidatePage();throw Error("This page belongs to an earlier session.");}
    const headers=new Headers(options.headers||{});
    for(const [k,v] of Object.entries(sessionHeaders()))headers.set(k,v);
    if(String(options.method||"GET").toUpperCase()==="POST" && resource!=="/api/login"){
      if(!account)await session();
      if(!account)throw Error("Sign in first.");
      headers.set("X-CSRF-Token",account.csrf);
    }
    const response=await nativeFetch(resource,{...options,redirect:"error",headers});
    if(!sessionUnchanged()||invalidated){invalidatePage();throw Error("Reload the application.");}
    if(response.status===401 && (protectedPage || account)){forgetSession();invalidatePage();throw Error("Sign in again.");}
    if(resource==="/api/run"&&response.ok)void ruleHistory();
    return response;
  }
  window.fetch=protectedFetch;
  async function api(path,data){
    const options={cache:"no-store"};
    if(data!==undefined){
      options.method="POST";options.headers={"Content-Type":"application/json"};
      options.body=JSON.stringify(data);
    }
    const r=await protectedFetch(path,options);let value;
    try{value=await r.json();}catch{throw Error("Unexpected local service response.");}
    if(!r.ok)throw Error(value.error||"Request refused.");
    return value;
  }
  function message(id,value,error=false){const n=$(id);if(n){n.textContent=value;n.classList.toggle("error",error);}}
  function cleanBrowserState(){for(const k of ["reviewer.activeTab.v1","reviewer.streamCases.v1","reviewer.sessionLinks.v1"])try{sessionStorage.removeItem(k);}catch{}}
  function hideProtected(){if(protectedPage){const main=document.querySelector("main");if(main)main.hidden=true;}}
  function invalidatePage(){if(invalidated)return;invalidated=true;hideProtected();current=null;account=null;selection++;cleanBrowserState();clearInterval(refreshTimer);location.replace("/");}
  window.addEventListener("storage",event=>{
    if((event.key===SESSION_KEY||event.key===null) && !sessionUnchanged()){
      if(protectedPage)invalidatePage();else location.reload();
    }
  });
  function link(label,path){const a=el("a",label);a.href=path;if(location.pathname===path)a.setAttribute("aria-current","page");return a;}
  function button(label,fn){const b=el("button",label);b.type="button";b.addEventListener("click",fn);return b;}
  function nav(){
    const n=$("platform-nav");if(!n)return;
    n.replaceChildren(link("URL Shortener","/"));
    if(account){
      const workshop=link("Engineering Access","/workspace");
      if(location.pathname==="/history")workshop.setAttribute("aria-current","page");
      const menu=el("details"),summary=el("summary","Account"),identity=el("div",undefined,"identity");
      identity.append(el("strong",account.username+" · "+account.role));
      if(account.role==="admin")identity.append(link("Administration","/admin"));
      if(location.pathname==="/admin")summary.setAttribute("aria-current","page");
      identity.append(button("Log out",async()=>{
        try{await api("/api/logout",{});}catch{}
        forgetSession();invalidatePage();
      }));
      menu.append(summary,identity);
      menu.addEventListener("keydown",e=>{if(e.key==="Escape"){menu.open=false;summary.focus();}});
      document.addEventListener("click",e=>{if(!menu.contains(e.target))menu.open=false;});
      n.append(link("Tests","/rules"),workshop,menu);
    }else n.append(link("Log In","/login"));
  }
  if(location.pathname==="/rules"){
    const css=el("link");css.rel="stylesheet";css.href="/platform.css";document.head.append(css);
    document.title="Tests | Agentic URL Shortener";
    const title=document.querySelector("main h1");
    if(title){
      title.textContent="Tests";
      title.after(el("p","Test the current shortener and experiment with rules. Run isolated candidate checks in the Workshop.","lede"));
    }
    const brand=document.querySelector("header strong");
    if(brand)brand.textContent="Agentic URL Shortener";
    const subtitle=document.querySelector("header span");
    if(subtitle)subtitle.textContent="Private engineering workspace";
    // The legacy suite binds its tab controls after platform.js.
    document.addEventListener("DOMContentLoaded",()=>$("rules-tab")?.click(),{once:true});
  }
  if($("login"))$("login").addEventListener("submit",async e=>{
    e.preventDefault();const password=$("password"), value=password.value;password.value="";
    try{
      const code=$("otp"), payload={username:$("username").value,password:value};
      if(code?.value)payload.otp=code.value;
      if(code)code.value="";
      const result=await api("/api/login",payload);
      const next=hosted?{marker:result.marker,id:result.id}:{token:result.token,id:result.id};
      localStorage.setItem(SESSION_KEY,JSON.stringify(next));
      cleanBrowserState();location.replace("/workspace");
    }catch(e){message("login-status",e.message,true);}
  });
  function destinationHost(){
    const text=$("destination").value;
    try{const u=new URL(text);return /^https:\/\//i.test(text)&&u.hostname&&!u.username&&!u.password&&(!u.port||u.port==="443")?u.hostname:"";}catch{return "";}
  }
  let enhanced=false, mineVersion=0;
  async function refreshMine(){
    const panel=$("my-links"),items=$("my-links-list"),version=++mineVersion;
    if(!panel)return;
    if(!enhanced||!account||invalidated){panel.hidden=true;items.replaceChildren();return;}
    try{
      const data=await api("/api/links/mine");
      if(version!==mineVersion||invalidated||!sessionUnchanged())return;
      items.replaceChildren();
      for(const item of data.links.slice(0,20)){
        if(!/^[A-Za-z0-9]{8}$/.test(item.code))continue;
        const row=el("li"),description=el("div");
        const spent=item.maxClicks>0&&item.clicks>=item.maxClicks;
        const count=item.maxClicks?item.clicks+" / "+item.maxClicks:item.clicks;
        description.append(el("strong","/s/"+item.code),el("span",count+" click"+(item.clicks===1&&!item.maxClicks?"":"s")+
          (spent?" · Limit reached":item.paused?" · Paused":""),"muted"));
        row.append(description);
        if(item.allowPause&&!spent){
          const action=item.paused?"resume":"pause", title=item.paused?"Resume":"Pause";
          const control=button(title,async()=>{
            control.disabled=true;
            try{
              const changed=await api("/api/links/manage",{action,code:item.code});
              if(changed.code!==item.code||changed.paused!==(action==="pause"))throw Error();
              message("my-links-status","/s/"+item.code+(changed.paused?" paused.":" resumed."));
            }catch{message("my-links-status","Could not confirm the change. Check your latest links.",true);}
            await refreshMine();
          });
          control.setAttribute("aria-label",title+" "+item.code);
          row.append(control);
        }
        items.append(row);
      }
      panel.hidden=!items.childElementCount;
    }catch{
      if(version===mineVersion&&!invalidated){
        panel.hidden=false;items.replaceChildren();
        message("my-links-status","Could not load your recent links. Refresh clicks to try again.",true);
      }
    }
  }
  if($("create")){
    let linkRequest=0,policyVersion=0;
    async function refreshPolicy(){
      const version=++policyVersion;
      try{
        const state=await api("/api/links/policy");
        if(version!==policyVersion||invalidated)return;
        enhanced=state.enhanced===true;
        const label=typeof state.field==="string"?state.field.trim():"";
        if($("link-field-label").textContent!==label)$("link-value").value="";
        $("link-field-label").textContent=label;
        $("link-field").hidden=$("link-value").disabled=!label;
        message("link-policy",policyText(state));
        void refreshMine();
      }catch{
        if(version!==policyVersion)return;
        $("link-field").hidden=$("link-value").disabled=true;
        enhanced=false;void refreshMine();
        message("link-policy","Could not confirm active settings.",true);
      }
    }
    window.addEventListener("pageshow",refreshPolicy);
    window.addEventListener("focus",refreshPolicy);
    if(location.hash==="#try"){
      $("destination").value="https://example.org/guide";
      $("destination").focus();
      message("host-preview","Host · example.org");
    }
    $("create").addEventListener("input",()=>{
      linkRequest++;
      const host=destinationHost();
      message("host-preview",host?"Host · "+host:"Enter a valid HTTPS destination.");
      message("product-status","");
      $("link-result").replaceChildren();
    });
    $("create").addEventListener("submit",async e=>{
      e.preventDefault();
      const ticket=++linkRequest,destination=$("destination").value,host=destinationHost();
      $("link-result").replaceChildren();
      if(!host){message("product-status","Enter an HTTPS URL with a DNS host.",true);return;}
      message("product-status","Creating the short link.");
      try{
        const body=new URLSearchParams({destination,approvedHost:host});
        if(!$("link-value").disabled)body.set("value",$("link-value").value);
        const r=await (account ? protectedFetch : nativeFetch)("/api/links",{method:"POST",body});
        if(ticket!==linkRequest)return;
        if(r.status!==201){const v=await r.json();throw Error(v.reason||v.error||"Link refused.");}
        const path=r.headers.get("Location");if(!/^\/s\/[A-Za-z0-9]{8}$/.test(path))throw Error("Invalid short-link result.");
        const a=link(location.origin+path,path);a.target="_blank";a.rel="noopener noreferrer";$("link-result").replaceChildren(a);
        const expiry=new Date(r.headers.get("Link-Expires-At"));
        message("product-status","Short link created. Expires "+expiry.toLocaleString()+".");
        const note=r.headers.get("Link-Message");
        if(note){
          try{$("link-result").append(el("p",decodeURIComponent(note)));}catch{/* A malformed note cannot invalidate a created link. */}
        }
        void refreshPolicy();
        if(account){
          const report=el("p");report.setAttribute("role","status");
          const check=button("Check redirect",async()=>{
            try{
              const res=await protectedFetch("/api/check-link",{method:"POST",body:new URLSearchParams({code:path.slice(3),destination,host:""})});
              if(!res.ok)throw Error();
              const info=await res.json();
              report.textContent=info.redirectMatches?"HTTP 302 · Correct destination · "+info.actualDestination:
                info.status===423?"HTTP 423 · Link paused.":info.status===410?"HTTP 410 · Expired or click limit reached.":
                "HTTP "+info.status+" · Destination unavailable or different.";
            }catch{report.textContent="Could not check this link.";}
          });
          $("link-result").append(el("p","Check where it goes without opening the destination."),check,report);
        }
      }catch(e){if(ticket===linkRequest)message("product-status",e.message,true);}
    });
  }
  function facts(container,rows){const dl=el("dl");for(const [k,v] of rows){dl.append(el("dt",k),el("dd",v));}container.append(dl);}
  function list(container,title,items){
    if(!items||!items.length)return;container.append(el("h3",title));const ul=el("ul");for(const i of items)ul.append(el("li",typeof i==="string"?i:safeText(i)));container.append(ul);
  }
  async function refreshStats(){
    const panel=$("link-stats");
    if(!panel||!account||invalidated)return;
    try{
      const data=await api("/api/links/stats");
      if(!sessionUnchanged()||invalidated)return;
      panel.replaceChildren(el("p","Your links · "+data.redirects+" successful redirect"+(data.redirects===1?"":"s")+" since server start."),
        button("Refresh clicks",()=>{void refreshStats();void refreshMine();}));
    }catch{panel.replaceChildren();}
  }
  function expandable(title,child){
    const d=el("details");d.append(el("summary",title),child);return d;
  }
  async function ruleHistory(){
    const panel=$("rule-history");
    if(!panel||invalidated)return;
    try{
      const reports=await api("/api/rules/history");
      if(!sessionUnchanged()||invalidated)return;
      panel.replaceChildren(el("h3","Compare recent rule runs"),
        el("p","Your six most recent fixed-suite runs on this server. Candidate tests appear separately in Workshop."));
      if(!reports.length)panel.append(el("p","Run the checks above to start a comparison."));
      for(const [index,r] of reports.entries()){
        const body=el("div"),previous=reports[index+1];
        const failed=r.suites.flatMap(t=>t.checks.filter(c=>!c.passed));
        facts(body,[["Cutoff",r.rules.cutoff],["Boundary",r.rules.boundary],["Host",r.rules.host||"Any"],
          ["Executed / reused",r.executedChecks+" / "+r.reusedChecks],
          ["Changed inputs",r.changed.join(", ")||"No change"]]);
        if(previous){
          const old=previous.suites.flatMap(t=>t.checks),checks=r.suites.flatMap(t=>t.checks);
          const changes=checks.filter((c,j)=>c.actual!==old[j]?.actual||c.passed!==old[j]?.passed);
          body.append(el("p",changes.length+" results changed since run "+previous.run+"."));
          list(body,"Changed results",changes.map(x=>x.name+" · expected "+x.expected+" · actual "+x.actual));
        }
        list(body,"Failures",failed.map(x=>x.name+" · expected "+x.expected+" · actual "+x.actual));
        panel.append(expandable("Run "+r.run+" · "+(r.passed?"passed":"failed")+" · "+r.totalChecks+" checks",body));
      }
    }catch{panel.textContent="Rule history unavailable. Refresh after signing in.";}
  }
  async function exploreRevision(){
    const n=$("scope-demo");
    try{
      const r=await api("/api/evidence/replan");
      if(invalidated)return;
      const stage=i=>{
        n.replaceChildren(el("p","Recorded run "+r.run_uuid),el("strong","Make our short links safer."));
        if(i===0){
          n.append(el("p","Should the change cover destination policy alone, or also expiration?"),
            button("Review destination policy only",()=>stage(1)));return;
        }
        facts(n,[["Plan revision",i],["Scope",i===1?"Destination policy":"Destination policy and expiration"],
          ["Acceptance criteria",r.criteria[i-1]],["Contract checks passed",r.contract_checks[i-1]],
          ["Module tests",r.module_tests[i-1]]]);
        if(i===1){
          n.append(el("p","After a simulated review of this version, the request changed to include expiration."),
            button("Add expiration in the same run",()=>stage(2)));return;
        }
        facts(n,[["Retained",r.retained.join(", ")],["Rerun",r.rerun.join(", ")],["Added",r.added.join(", ")]]);
        if(r.stale_approval_refused)n.append(el("p","The engine refused the first approval because its revision and evidence belonged to the policy-only change. Fresh simulated decisions authorized the revised candidate for an isolated target."));
        n.append(button("Restart example",()=>stage(0)));
      };
      stage(0);
    }catch{n.textContent="The verified scope change record is unavailable.";}
  }
  async function loadExamples(){
    const n=$("shared-runs");
    try{
      const data=await api("/api/evidence");
      if(invalidated)return;
      n.replaceChildren();
      if(data.runs.length===4)n.append(el("p","Four historical runs · 4 passed smoke checks · 0 retries · 0 rollbacks · 0 provider calls. Clarification resumed the same task. In a separate recovery exercise, one injected smoke failure took 36.397 seconds from promotion to recorded rollback."));
      for(const x of data.runs){
        const body=el("div"),trace=x.trace;
        runSummary(body,trace);
        const times=trace.events.map(e=>e.at).concat(trace.attempts.map(a=>a.finished_at)).filter(Number.isFinite);
        if(times.length)facts(body,[["Elapsed time",((Math.max(...times)-Math.min(...times))/1000).toFixed(1)+" s"],
          ["Verified contract passes",x.checks],["Module tests",x.moduleTests]]);
        list(body,"Tasks and dependencies",trace.tasks.map(t=>t.key+" · "+t.status+" · needs "+((t.dependsOn||[]).join(", ")||"no earlier task")));
        if(x.impact){
          const detail=el("div");
          const observed=trace.tasks.find(t=>t.key==="impact-check")?.details;
          detail.append(el("p","Existing files matched the pre-edit prediction. New file paths differed. Inspect both lists below."));
          facts(detail,[["Existing files matched",observed?.existingFilesMatch],["New files matched",observed?.newFilesMatch],
            ["Before",x.impact.dataFlowBefore],["Predicted flow",x.impact.dataFlowAfter]]);
          list(detail,"Predicted modules",x.impact.impactedModules.map(m=>m.module+" · "+m.change));
          list(detail,"Predicted API changes",x.impact.impactedApis.map(a=>a.api+" · "+a.change));
          list(detail,"Predicted files",[...x.impact.predictedFilesModified,...x.impact.predictedNewFiles]);
          list(detail,"Paths in the verified change",x.impact.verifiedPaths);
          body.append(expandable("Compare predicted and actual impact",detail));
        }
        for(const part of x.fixtures)body.append(expandable("Replay input "+part.task+" · handwritten diff",el("pre",part.diff)));
        body.append(expandable("Inspect recorded trace",el("pre",safeText(trace))));
        n.append(expandable(x.label+" · "+x.source,body));
      }
      if(!data.runs.length)n.append(el("p","No verified traces are installed."));
    }catch{n.textContent="Recorded examples unavailable.";}
  }
  function runSummary(container,trace){
    const tasks=trace.tasks||[],attempts=trace.attempts||[],events=trace.events||[];
    const approvals=trace.approvals||[],revision=trace.planRevision;
    const validation=tasks.find(t=>t.key==="test"),checks=validation?.details;
    const decision=a=>a.role+" · "+a.decision+" (r"+a.plan_revision+")";
    const summary=el("div",undefined,"note");
    summary.append(el("strong","Run summary"));
    const rows=[
      ["Tasks completed",tasks.filter(t=>t.status==="SUCCEEDED").length+" of "+tasks.length],
      ["Candidate verification",validation?.status||"No result"],
      ["Smoke check",tasks.find(t=>t.key==="smoke")?.status||"No result"],
      ["Current decisions",approvals.filter(a=>a.plan_revision===revision).map(decision).join(", ")||"None recorded"]
    ];
    if(Number.isInteger(checks?.caseCount)&&Number.isInteger(checks.passedCount)){
      rows.push(["Contract checks passed",checks.passedCount+" of "+checks.caseCount]);
    }
    if(attempts.length)rows.push(["Attempt records",attempts.length]);
    if(trace.rollbacks?.length)rows.push(["Rollback records",trace.rollbacks.length]);
    if(trace.binding?.patchSha256)rows.push(["Patch SHA-256",trace.binding.patchSha256]);
    facts(summary,rows);
    if(revision>1){
      const unique=values=>[...new Set(values.filter(Boolean))].join(", ")||"None recorded";
      const observed=kind=>unique(events.filter(e=>e.kind===kind).map(e=>e.detail?.task));
      const prior=new Set(attempts.filter(a=>a.plan_revision<revision).map(a=>a.key));
      const latest=attempts.filter(a=>a.plan_revision===revision).map(a=>a.key);
      summary.append(el("h3","Scope changes within this run"),
        el("p","Decisions bind to a specific revision and its evidence. An earlier approval cannot authorize the updated candidate."));
      facts(summary,[
        ["Reuse events across revisions",observed("TASK_REUSED")],
        ["Invalidated across revisions",observed("TASK_INVALIDATED")],
        ["Rerun from earlier revisions",unique(latest.filter(key=>prior.has(key)))],
        ["First attempted this revision",unique(latest.filter(key=>!prior.has(key)))],
        ["Earlier decisions",approvals.filter(a=>a.plan_revision<revision).map(decision).join(", ")||"None recorded"]
      ]);
    }
    container.append(summary);
  }
  function showTrace(trace){
    const graph=$("graph"),events=$("events"),state=$("run-state");graph.replaceChildren();events.replaceChildren();state.replaceChildren();
    if(!trace){state.append(el("p","No persisted engine trace available."));return;}
    const rows=[["Run",trace.run],["Actual state",trace.state],["Plan revision",trace.planRevision],["Mode",trace.demoMode?"Recorded replay / simulated approvals":trace.approvalMode||"Unspecified"]];
    if(trace.binding?.baseCommit)rows.push(["Persisted Git base commit",trace.binding.baseCommit]);
    facts(state,rows);
    runSummary(state,trace);
    for(const t of trace.tasks||[]){
      const card=el("article",undefined,"task");card.append(el("strong",t.key),el("small",t.stage+" · "+(t.kind||t.handler||"")));
      const s=el("span",t.status,"status");s.dataset.state=t.status;card.append(s);
      card.append(el("small","Depends on: "+((t.dependsOn||[]).join(", ")||"none")));
      if(t.details&&Object.keys(t.details).length){const d=el("details");d.append(el("summary","Engineering decision / evidence"),el("pre",safeText(t.details)));card.append(d);}
      if(t.outputSha256)card.append(el("small","Output SHA-256: "+t.outputSha256));
      graph.append(card);
    }
    for(const [title,value] of [["Attempts",trace.attempts],["Events",trace.events],["Approvals",trace.approvals],["Promotion",trace.promotion],["Rollbacks",trace.rollbacks]]){
      const d=el("details");d.append(el("summary",title),el("pre",safeText(value||[])));events.append(d);
    }
  }
  let pendingSelection = false, refreshVersion = 0;
  function beginSelection(){
    pendingSelection=true;
    $("patch").hidden=true;
    return ++selection;
  }
  async function action(command,values={}){
    if(!current||requestBusy||pendingSelection||restoring)return;
    requestBusy=true;
    const id=current.id,ticket=selection;
    try{
      const result=await api("/api/workspace/"+id+"/action",{command,values});
      if(ticket!==selection||invalidated)return;
      const status=result.accepted===true?"Action submitted; actual state shown below.":
        result.accepted===false?"Engine refused this action.":"Engine decision unconfirmed. Check actual state before retrying.";
      const auditWarning=result.journalRecorded===false||result.accountAuditRecorded===false?" The workspace audit record is incomplete.":"";
      message("workspace-status",status+auditWarning,result.accepted!==true||Boolean(auditWarning));
      await refresh();
    }catch(e){if(ticket===selection&&!invalidated)message("workspace-status",e.message,true);}
    finally{requestBusy=false;}
  }
  function show(record){
    current=record;revisionParent=null;$("submit-intake").textContent="Start engineering run";$("revise-intake").hidden=Boolean(record.run);
    const a=record.intake,t=record.trace,n=$("analysis"),g=$("governance");
    n.replaceChildren();g.replaceChildren();$("patch").hidden=true;
    facts(n,[["Detected context",a.detected.context],["Detected clarity",a.detected.clarity],["Selected context",a.selected.context],["Selected clarity",a.selected.clarity],["Intake source",a.source],["Inventory profile",a.inventoryProfile??"Unavailable"],["Inventory scope",a.inventoryScope==="reference-only"?"Reference only":a.inventoryScope==="recorded-replay-baseline"?"Recorded replay fixture":"Unavailable"],["Inventory entries",a.inventoryCount??"Unavailable"],["Inventory SHA-256",a.inventorySha256??"Unavailable"],["Execution disposition",record.disposition],["Intake revision",record.revision||1],["Previous intake",record.previousSubmission||"None"]]);
    list(n,"Rationale",a.rationale);list(n,"Clarifications",a.questions);list(n,"Risks",a.risks);list(n,"Execution blockers",a.blockers);
    if(a.admitted===false)n.append(el("p","Intake was refused. The inventory describes the fixture inspected during analysis."));
    if(a.evidence?.length){
      const details=el("details");details.append(el("summary","Matched files (subset of inventory)"),el("pre",safeText(a.evidence)));n.append(details);
    }
    n.append(el("p","The inventory hashes fixture paths and contents. A persisted run’s Git base and approval binding appear separately."),el("p",a.workflow));
    $("refresh-run").disabled=false;$("inspect-patch").disabled=!(t&&t.binding&&t.binding.patchSha256);
    $("export-run").hidden=false;
    showTrace(t);
    if(record.stateReadUnavailable)g.append(el("p","State read unavailable. No success inferred."));
    if(record.journalIncomplete)g.append(el("p","A workspace command journal entry has no recorded completion."));
    if(record.commandActive){
      g.append(el("p","A worker command is active."),button("Request safe stop",()=>action("stop")));
      return;
    }
    if(!t&&a.profile==="ambiguous-safer-links"&&!record.engineAvailable){
      g.append(el("p","This submission is saved. The trusted worker is offline here."),
        link("Explore a recorded scope change","/history#replan-demo"));
    }
    if(!t||record.stateReadUnavailable)return;
    g.append(el("p","Your decision applies to the displayed revision and simulates the required review steps. Promotion to an isolated target is separate."));
    if(t.state==="AWAITING_CLARIFICATION" || a.profile==="ambiguous-safer-links"&&["AWAITING_TECHNICAL_REVIEW","AWAITING_OWNER_APPROVAL","APPROVED"].includes(t.state)){
      g.append(el("h3","Clarify / revise scope"),button("Destination policy only",()=>action("clarify",{answer:"policy-only"})),button("Policy and expiration",()=>action("clarify",{answer:"policy-and-expiry"})));
    }
    if(t.demoMode&&["AWAITING_TECHNICAL_REVIEW","AWAITING_OWNER_APPROVAL"].includes(t.state)&&t.binding){
      const seen=JSON.parse(JSON.stringify(t.binding));
      g.append(el("h3","Replay decision"),el("pre",safeText(seen)));
      for(const decision of ["approve","reject"]){
        const label=decision==="approve"?"Approve replay":"Reject replay";
        g.append(button(label,()=>{
          if(confirm(label+" revision "+seen.planRevision+"? This records a simulated decision only.")){
            action("decide",{decision,binding:seen});
          }
        }));
      }
      g.append(button("Request re-plan",()=>action("replan")));
    }
    if(t.state==="APPROVED"&&t.binding){
      const seen={...t.binding};
      g.append(el("h3","Revision-bound demo promotion"),el("pre",safeText(seen)),
        button("Promote isolated demo candidate",()=>action("promote",{binding:seen})));
    }
    if(t.state==="STOPPED")g.append(el("p","Resume on the original worker account before revising the scope. This renews the execution budget."),button("Resume safe-stopped run",()=>action("resume")));
    if(["RECEIVED","EXECUTING"].includes(t.state))g.append(button("Resume engine driver",()=>action("run")),button("Request safe stop",()=>action("stop")));
  }
  async function refresh(){
    if(!current||pendingSelection)return;
    const id=current.id,ticket=selection,version=++refreshVersion;
    try{
      const record=await api("/api/workspace/"+id);
      if(!invalidated&&ticket===selection&&version===refreshVersion&&current?.id===id)show(record);
    }catch(e){
      if(!invalidated&&ticket===selection&&version===refreshVersion)message("workspace-status",e.message,true);
    }
  }
  async function history(){
    const data=await api("/api/workspace");message("engine-status",data.engineAvailable?"Trusted worker available · PostgreSQL-backed replay enabled":"Analysis-only mode · configure the trusted worker and PostgreSQL to execute");
    const n=$("run-list");n.replaceChildren();
    if(!data.submissions.length)n.append(el("p","No submissions yet."));
    for(const item of data.submissions){const p=el("div",undefined,"item");p.append(el("span",(item.profile||"Unmatched requirement")+" · "+item.disposition+" · "+item.createdAt),button("Inspect",async()=>{
      const ticket=beginSelection();
      try{const record=await api("/api/workspace/"+item.id);if(!invalidated&&ticket===selection)show(record);}
      catch(e){if(!invalidated&&ticket===selection)message("workspace-status",e.message,true);}
      finally{if(ticket===selection)pendingSelection=false;}
    }));n.append(p);}
  }
  if($("intake")){
    $("safer-example").addEventListener("click",()=>{
      if(requestBusy||pendingSelection)return;
      revisionParent=null;
      $("submit-intake").textContent="Start engineering run";
      $("examples").value="";
      $("requirement").value="Make our short links safer.";
      $("criteria").value="";
      $("context").value="auto";$("clarity").value="auto";$("mode").value="replay";
      $("requirement").focus();
    });
    $("intake").addEventListener("submit",async e=>{
      e.preventDefault();if(requestBusy||restoring)return;requestBusy=true;
      const ticket=beginSelection();
      try{const endpoint=revisionParent?"/api/workspace/"+revisionParent+"/revise":"/api/workspace";const record=await api(endpoint,{request:$("requirement").value,criteria:$("criteria").value,context:$("context").value,clarity:$("clarity").value,mode:$("mode").value});
        if(!invalidated&&ticket===selection){show(record);message("workspace-status","Submission recorded. Inspect admission and actual engine state.");}
        await history();
      }catch(e){if(!invalidated&&ticket===selection)message("workspace-status",e.message,true);}
      finally{if(ticket===selection)pendingSelection=false;requestBusy=false;}
    });
    $("revise-intake").addEventListener("click",()=>{if(!current||current.run||pendingSelection)return;revisionParent=current.id;$("requirement").value=current.intake.request;$("criteria").value=current.intake.criteria;$("context").value=current.intake.override.context;$("clarity").value=current.intake.override.clarity;$("mode").value="replay";$("submit-intake").textContent="Submit revised intake";$("requirement").focus();});
    $("refresh-run").addEventListener("click",refresh);
    $("inspect-patch").addEventListener("click",async()=>{
      const seen=current?.trace?.binding, id=current?.id, ticket=selection;
      if(pendingSelection||!seen||!id||!/^([a-f0-9]{64})$/.test(seen.patchSha256))return;
      const stillCurrent=()=>!invalidated&&ticket===selection&&current?.id===id&&current.trace?.binding?.patchSha256===seen.patchSha256&&current.trace?.binding?.planRevision===seen.planRevision;
      try{
        const r=await protectedFetch("/api/workspace/"+id+"/patch",{cache:"no-store"});
        if(!stillCurrent())return;
        if(!r.ok)throw Error("No current verified patch available.");
        const bytes=await r.arrayBuffer();
        if(bytes.byteLength>524288)throw Error("Patch exceeds its limit.");
        const actual=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),x=>x.toString(16).padStart(2,"0")).join("");
        if(!stillCurrent())return;
        if(actual!==seen.patchSha256)throw Error("Patch bytes differ from the displayed verification binding.");
        $("patch").textContent=new TextDecoder("utf-8",{fatal:true}).decode(bytes);$("patch").hidden=false;
      }catch(e){if(stillCurrent())message("workspace-status",e.message,true);}
    });
    $("export-run").addEventListener("click",async e=>{
      e.preventDefault();const id=current?.id,ticket=selection;if(!id||pendingSelection)return;
      try{const r=await protectedFetch("/api/workspace/"+id+"/export",{cache:"no-store"});if(!r.ok)throw Error("Evidence unavailable.");const blob=await r.blob();if(invalidated||ticket!==selection)return;const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="engineering-evidence.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(e){if(ticket===selection&&!invalidated)message("workspace-status",e.message,true);}
    });
    $("shared-evidence").addEventListener("click",loadExamples);
    $("view-replan").addEventListener("click",exploreRevision);
    refreshTimer=setInterval(()=>{if(!requestBusy&&current?.commandActive)refresh();},8000);
    window.addEventListener("pagehide",()=>clearInterval(refreshTimer));
  }
  let editing = null, proposalVersion = 0, deciding = false, restoring = false, providerConfigured = false;
  let reviewerAI=false,canDraftAI=false,methodInitialized=false,aiStopped=false,stopRequested=false;
  let billingConfirmed=false;
  const money=value=>"USD "+(value/1e6).toFixed(6);
  $("restore-launch-state")?.addEventListener("click",async event=>{
    if(restoring)return;
    if(requestBusy||deciding||pendingSelection){
      message("restore-status","Wait for the current Workshop action to finish.",true);
      return;
    }
    const control=event.currentTarget;
    restoring=true;
    control.disabled=true;
    message("restore-status","Checking your current Workshop…");
    try{
      const {proposals,runs,token,baseline}=await api("/api/launch-state");
      if(invalidated||!sessionUnchanged())return;
      if(![proposals,runs].every(n=>Number.isSafeInteger(n)&&n>=0)||typeof token!=="string"||!token){
        throw Error("Could not confirm the current Workshop. Refresh and try again.");
      }
      const prompt="Restore launch state for "+account.username+"?"+(account.role==="admin"?
        " New links will use 60 minutes and 1,024 slots. This removes custom rules, resumes paused links and clears click limits for all users.":"")+"\n\n"+
        "This archives all personal proposals ("+proposals+") and replay submissions ("+runs+") for this account. "+
        "They will leave your active lists. Unsaved edits will be lost.\n\n"+
        "Existing links keep their deadlines. Accounts and evidence stay unchanged.";
      if(!confirm(prompt)){
        message("restore-status","Restore canceled. Your Workshop is unchanged.");
        return;
      }
      message("restore-status","Archiving your Workshop records…");
      const result=await api("/api/launch-state",{token});
      if(result.restored!==true||result.proposals!==proposals||result.runs!==runs||result.baseline!==baseline){
        throw Error("Restore could not be confirmed.");
      }
      if(!invalidated&&sessionUnchanged())location.replace("/workspace");
    }catch(error){
      message("restore-status",error.message+" Refresh to check your Workshop before trying again.",true);
    }finally{
      control.disabled=false;
      restoring=false;
    }
  });
  function proposalMethod(){
    const mode=$("proposal-mode"), separate=providerConfigured&&account.role==="reviewer";
    const ai=mode.value==="reviewer-ai";
    $("proposal-method").hidden=!canDraftAI&&!separate&&!ai;
    mode.disabled=Boolean(editing)||(!canDraftAI&&!separate);
    for(const option of mode.options){
      option.hidden=option.value==="reviewer-ai"?!canDraftAI:option.value!=="personal"&&!separate;
      if(option.value==="reviewer-ai")option.textContent=billingConfirmed&&!aiStopped?"Anthropic · custom rules":"Anthropic · drafts only";
    }
    $("provider-disclosure").hidden=!separate||mode.value!=="anthropic";
    $("ai-examples").hidden=!ai;
    $("rule-examples").hidden=mode.value!=="personal";
    $("local-examples").hidden=ai;
    $("proposal-text").placeholder=ai?"What should happen when someone creates or opens a link?":"Set link lifetime to 15 minutes.";
    message("method-hint",ai?
      "Describe what you want in your own words. Generate & test asks Claude once. Review the assumptions and examples before applying.":
      mode.value==="personal"?
      "The offline planner uses templates. Try one rule below, adjust a click limit (1–100,000), or set lifetime (1–1,440 minutes) and storage (1–2,048 links).":
      "Choose a lifetime of 1–1,440 minutes, a limit of 1–2,048 links, or both.");
    if(ai&&(!billingConfirmed||aiStopped))message("method-hint",
      (aiStopped?"Anthropic requests are stopped.":reviewerAI?"Anthropic spending permission is unconfirmed.":"Anthropic is disconnected.")+
      " Save a draft here or choose the local planner to run a supported example offline.");
  }
  function proposalMode(row){return row.reviewerAI?"reviewer-ai":row.mode;}
  function editProposal(row){
    editing=row;
    if(row){
      $("proposal-detail").replaceChildren(el("p","Submit your edits to review the new settings."));
      $("results").hidden=true;
    }
    $("proposal-text").value=row?.requirement||"";
    if(row)$("proposal-mode").value=proposalMode(row);
    proposalMethod();
    $("proposal-submit").textContent=row?"Submit revision":"Submit requirement";
    $("cancel-revision").hidden=!row;
    $("proposal-text").focus();
  }
  const lifetime = n => n+" min";
  const capacity = n => n.toLocaleString("en-US")+" link"+(n===1?"":"s");
  function policyText(p){
    const base=lifetime(p.minutes)+" lifetime · "+capacity(p.capacity)+" maximum";
    return p.enhanced?"Custom rules active · Defaults "+base:base;
  }
  function comparePolicy(node,before,after){
    const grid=el("div",undefined,"impact");
    for(const [title,key,format] of [["Lifetime","minutes",lifetime],["Storage limit","capacity",capacity]]){
      const part=el("div"), changed=before&&after[key]!==before[key];
      part.append(el("small",title));
      if(changed)part.append(el("span",format(before[key])+" → "));
      part.append(el("strong",format(after[key])));
      grid.append(part);
    }
    node.append(grid);
  }
  function compareRules(node,before,after){
    if(!before||!after)return;
    const labels={field:"input field",allow:"link eligibility",minutes:"link lifetime",capacity:"storage limit",
      message:"creator message",maxClicks:"click limit",allowPause:"pause and resume",code:"custom code"};
    const old={field:before.field,...before.rules},next={field:after.field,...after.rules};
    const removed=[],updated=[],added=[];
    for(const [key,name] of Object.entries(labels)){
      if(old[key]===next[key])continue;
      (next[key]?old[key]?updated:added:removed).push(name);
    }
    const summary=[];
    for(const [title,items] of [["Removes",removed],["Changes",updated],["Adds",added]]){
      if(items.length)summary.push(title+" "+items.join(", ")+".");
    }
    if(!summary.length)return;
    node.append(el("h3","Changes from the previous rules"),el("p",summary.join(" ")),
      expandable("Compare rule expressions",el("pre",safeText({previous:old,proposed:next}))));
  }
  function showChecks(row){
    const output=$("test-output"),e=row.evidence,plan=e.proposal,v=e.verification;
    if(!v)return;
    $("results").hidden=false;
    output.replaceChildren();
    const ok=e.verified&&v.status==="verified", built=v.passed.includes("compile");
    const status=el("p",ok?"Build and behavior checks passed.":v.status==="unavailable"?
      "Isolated verification was unavailable. No changes applied.":"Verification failed. No changes applied.",ok?"success":"error");
    const checks=el("ul",undefined,"checks");
    function check(title,detail,passed){
      const li=el("li");li.append(el("strong",title),el("span",detail),el("b",passed?"Passed":"Unconfirmed",passed?"success":"muted"));checks.append(li);
    }
    check("Build",built?"Java compiled in isolation.":"No successful build recorded.",built);
    if(ok){
      const p=plan.policy;
      check("Expiration","Links expire exactly at "+lifetime(p.minutes)+".",true);
      check("Capacity","Accepted "+capacity(p.capacity)+". Refused the next link without evicting a valid one.",true);
      check("Redirects","Valid links returned 302. Unknown codes returned 404.",true);
      check("Safety","Blocked HTTP input and unsafe stored destinations.",true);
    }else check("Link behavior",built?"The full contract did not pass. Individual results are unavailable.":"Skipped because the build did not finish.",false);
    const technical=el("div");
    technical.append(el("p",plan.architecture));
    list(technical,"Execution order",plan.plan.map(t=>t.id+(t.dependsOn.length?" after "+t.dependsOn.join(" + "):"")));
    list(technical,"Acceptance criteria",plan.criteria);
    technical.append(el("pre",plan.patch||"Reused the launch source."),expandable("Verification record",el("pre",safeText(e))));
    output.append(status,checks,expandable("Plan, Java changes and evidence",technical));
  }
  function personalReview(row,state){
    const node=$("proposal-detail"),e=row.evidence,p=row.preview||e?.preview,q=row.quote;
    const active=Boolean(state.active&&state.active.digest===row.evidenceDigest);
    const target={id:row.id,revision:row.revision};
    const program=p?.program||e?.proposal?.program;
    const rules=p?.status==="rules"||Boolean(program);
    node.replaceChildren(el("p","Local planner · Offline · Revision "+row.revision,"muted"),el("p",row.requirement,"requirement"));
    if(row.criteria?.length===2)node.append(el("p","Clarified · "+row.criteria[1]));
    if(rules){
      const summary=p?.summary||e?.analysis?.summary;
      if(summary)node.append(el("p",summary));
      list(node,"Acceptance criteria",p?.criteria||e?.proposal?.criteria);
      compareRules(node,p?.activeRules||e?.proposal?.activeProgram,program);
      if(program)node.append(expandable("Review link rules",el("pre",safeText(program))));
      if(e?.verification)ruleChecks(e);
    }else{
      if(p?.policy)comparePolicy(node,p.currentPolicy,p.policy);
      if(e?.verification)showChecks(row);
    }
    const controls=el("div",undefined,"actions");
    const edit=button("Edit requirement",()=>editProposal(row));
    if(!row.valid||row.rejectedAt){
      node.append(el("p","This revision is closed. Submit a new requirement to continue."));
    }else if(active){
      node.append(el("p","Active on the URL shortener","success"));
      const tryIt=link("Test on URL Shortener →","/#try");tryIt.className="primary";
      controls.append(tryIt,link("See test results","#results"));
    }else if(e?.verification?.status==="unchanged"){
      node.append(el("p","The examples showed no change from the active rules. Nothing was applied."));
      controls.append(edit);
    }else if(e?.verification){
      node.append(el("p",e.verified?"Previous verification · See current settings above.":"Tests did not pass. The settings stayed the same."));
      if(e.verification.replanAvailable)controls.append(button("Prepare revised plan",()=>saveProposal({...target,action:"replan",digest:row.evidenceDigest})));
      controls.append(edit);
    }else if(p?.status==="clarification"&&q){
      node.append(el("p","The offline planner needs a complete request. Use a rule example or specify a lifetime or storage limit.","muted"));
      const label=el("label","What should the revised requirement say?"),answer=el("input");
      answer.maxLength=400;answer.placeholder="Set link lifetime to 30 minutes.";label.append(answer);node.append(label);
      controls.append(button("Update requirement",()=>{
        if(!answer.value.trim()){answer.focus();return;}
        saveProposal({...target,action:"clarify",digest:q.digest,answer:answer.value.trim()});
      }),edit);
    }else if(p?.status==="conflict"){
      node.append(el("p","An active custom rule uses lifetime or storage. Update the rule through Anthropic or restore launch state before changing these defaults.","error"));
      controls.append(edit);
    }else if(p?.status==="unchanged"){
      node.append(el("p",rules?"These rules are already active. Nothing to apply.":"These settings are already active."));controls.append(edit);
    }else if(q&&["proposed","rules"].includes(p?.status)&&account.role==="admin"){
      const info=el("p",rules?
        "If checks pass, this rule replaces any active custom rules for everyone’s new links. Existing links stay unchanged. No AI request or charge.":
        "We’ll compile the Java change and test expiration, capacity, redirects and safety. Existing links keep their deadlines.",rules?"approval-info":"muted");
      info.id="approval-info";node.append(info);
      const approve=button("Approve & run",()=>saveProposal({...target,action:"run",digest:q.digest}));
      approve.setAttribute("aria-describedby",info.id);
      approve.id="approve-run";approve.disabled=Boolean($("proposal-text").value.trim());
      approve.className="primary";controls.append(approve,edit);
    }else{
      node.append(el("p",account.role!=="admin"?"Only an administrator can change this shortener.":"This revision cannot run. Edit and resubmit to review the latest settings."));
      controls.append(edit);
    }
    node.append(controls);
  }
  function ruleChecks(evidence){
    const output=$("test-output"),plan=evidence.proposal,verification=evidence.verification;
    $("results").hidden=false;
    output.replaceChildren();
    const passed=verification.status==="verified"&&evidence.verified===true;
    const unchanged=verification.status==="unchanged";
    output.append(el("p",passed?"Build and rule checks passed.":unchanged?
      "No difference observed on the tested links. Nothing was applied.":verification.status==="unavailable"?
      "Verification was unavailable. No change was activated.":"Verification failed. No change was activated.",
      passed?"success":unchanged?"muted":"error"));
    if(verification.steps?.length)output.append(el("p","Completed steps · "+verification.steps.join(" → ")));
    function group(title,rows,reason){
      if(!rows?.length&&!reason)return;
      output.append(el("h3",title));
      if(reason)output.append(el("p",reason));
      const checks=el("ul",undefined,"rule-checks");
      for(const check of rows||[]){
        const item=el("li"),details=el("details"),summary=el("summary");
        summary.append(el("span",check.name),el("strong",check.passed?"Passed":"Failed",check.passed?"success":"error"));
        details.append(summary,el("h3","Expected"),el("pre",safeText(check.expected)),
          el("h3","Actual"),el("pre",safeText(check.actual)));
        item.append(details);checks.append(item);
      }
      output.append(checks);
    }
    group("Independent shortener checks",evidence.independent?.checks,evidence.independent?.reason);
    group("Proposed rule examples and safety checks",verification.checks);
    const record=el("div");
    if(plan.architecture)record.append(el("p",plan.architecture));
    list(record,"Execution plan",plan.plan?.map(task=>task.id));
    if(plan.patch)record.append(el("h3","Rule changes"),el("pre",plan.patch));
    record.append(expandable("Verification record",el("pre",safeText(evidence))));
    output.append(expandable("Plan, rule changes and evidence",record));
  }
  function firstMismatch(e){
    const check=e.independent?.checks?.find(c=>!c.passed)||e.verification?.checks?.find(c=>!c.passed);
    if(!check)return e.independent?.reason||"Verification did not finish successfully.";
    const field=Object.keys(check.expected).find(k=>safeText(check.expected[k])!==safeText(check.actual[k]));
    if(!field||field==="ok")return check.name+" failed.";
    const index=check.name.match(/^Generated case (\d+)$/)?.[1];
    const path=index&&e.proposal.program?.tests?.[index-1]?.url?.replace(/^https:\/\/[^/]+/i,"").slice(0,80);
    const label=field==="minutes"?"":field+" ";
    const format=v=>v===undefined?"no result":field==="minutes"?lifetime(v):JSON.stringify(v);
    return (path||check.name)+" · Expected "+label+format(check.expected[field])+", got "+format(check.actual[field])+".";
  }
  function aiReview(row,state){
    const node=$("proposal-detail"),q=row.quote,e=row.evidence,plan=e?.proposal;
    const target={id:row.id,revision:row.revision};
    const active=Boolean(state.active&&state.active.digest===row.evidenceDigest);
    const controls=el("div",undefined,"actions");
    const edit=button("Edit requirement",()=>editProposal(row));
    const decide=action=>{
      if($("proposal-text").value.trim()||$("proposal-mode").value!=="reviewer-ai")return;
      saveProposal({...target,action,digest:row.evidenceDigest});
    };
    node.replaceChildren(el("p","Anthropic · Revision "+row.revision,"muted"),el("p",row.requirement,"requirement"));
    list(node,"Your answers",row.criteria?.slice(1));
    const interpretation=row.interpretation||e?.interpretation;
    if(interpretation)node.append(el("h3","What we understood"),el("p",interpretation));
    else if(e?.analysis?.summary)node.append(el("p",e.analysis.summary));
    list(node,"Assumptions",e?.analysis?.assumptions);
    if(e?.repair){
      node.append(el("h3","Local fix · No new charge"),el("p",e.repair.reason),
        expandable("Original rules · Revision "+e.repair.sourceRevision,el("pre",safeText(e.repair.originalRules))));
    }
    if(e?.usage){
      const u=e.usage,usage=el("div");
      facts(usage,[["Model",u.model],["Reserved",money(u.reserved)],["Tokens",u.inputTokens+" input · "+u.outputTokens+" output"]]);
      node.append(expandable(e.repair?"Original Anthropic usage":"Anthropic usage",usage));
    }
    if(plan){
      list(node,"Acceptance criteria",plan.criteria);
      compareRules(node,plan.activeProgram,plan.program);
      if(plan.program)node.append(expandable(e.repair?"Corrected rules":"Generated rules",el("pre",safeText(plan.program))));
      if(e.verification)ruleChecks(e);
    }
    const repairable=row.repairReason&&row.evidenceDigest&&e?.verified===false&&!row.rejectedAt&&!active;
    if(row.rejectedAt||(!row.valid&&!repairable)){
      node.append(el("p","This revision is closed. Submit a new requirement to continue."));
    }else if(plan?.status==="unchanged"||e?.verification?.status==="unchanged"){
      node.append(el("p",plan.status==="unchanged"?
        "The generated rules matched the active rules. Nothing was applied.":
        "The examples showed no change from the active rules. Nothing was applied."));
      if(e.verification)controls.append(link("See test results","#results"));
      controls.append(edit);
    }else if(repairable||(e?.verification&&e.verified===false)){
      node.append(el("p","Apply is unavailable. The shortener is unchanged.","error"));
      if(e.verification)node.append(el("p",firstMismatch(e)));
      if(repairable){
        node.append(el("h3","Proposed fix"),el("p",row.repairReason),
          el("p","Retest a new revision at no charge. Review it before applying."));
        const repair=button("Fix & retest",()=>decide("repair-live"));
        repair.id="repair-live";repair.className="primary";controls.append(repair);
      }
      if(e.verification)controls.append(link("See test results","#results"));
      controls.append(edit);
    }else if(active){
      node.append(el("p","Active on the URL shortener","success"));
      const tryIt=link("Test on URL Shortener →","/#try");tryIt.className="primary";
      controls.append(tryIt,link("See test results","#results"));
    }else if(row.releaseReady){
      const probe=e.independent;
      node.append(el("h3","Review before applying"),
        el("p",probe.status==="confirmation"?
          "The tests cover only part of your request. Check the assumptions and observed behavior before applying.":"Independent examples passed. The current rules are still active."));
      const examples=[];
      for(const check of probe.checks){
        if(!check.name.includes("https://"))continue;
        const a=check.actual;
        const path=check.name.replace(/https:\/\/example\.(com|org)/,"");
        const values=a.status===201?[a.minutes+" min",a.capacity+" slots",a.maxClicks?a.maxClicks+" clicks":"no click limit",
          a.allowPause?"pause enabled":"",a.message].filter(Boolean).join(" · "):"HTTP "+a.status;
        examples.push(path+" → "+values);
      }
      list(node,"Observed on disposable links",examples);
      node.append(el("p","Applies to everyone’s new links. Existing links stay unchanged. No further model charge.","muted"));
      const apply=button("Apply to shortener",()=>decide("apply-live"));
      apply.className="primary";apply.id="apply-live";
      const refuse=button("Reject",()=>decide("reject-live"));refuse.id="reject-live";
      controls.append(apply,refuse,link("See test results","#results"),edit);
    }else if(row.releaseReady===false){
      node.append(el("p","The shortener changed after testing. Review a new revision before applying."));
      controls.append(edit);
    }else if(plan?.status==="clarification" && row.criteria.length>1){
      node.append(el("p","Claude could not resolve this request after your answer. Nothing changed. Edit the goal to try a different approach."));
      controls.append(edit);
    }else if(plan?.status==="clarification"){
      list(node,"One decision needed",plan.questions.slice(0,1));
      const label=el("label","Your answer"),answer=el("textarea");
      answer.maxLength=400;answer.rows=2;label.append(answer);node.append(label);
      node.append(el("p","Answer once. Claude will choose the remaining details. You can review the cost before sending the revision.","muted"));
      controls.append(button("Update requirement",()=>{
        if(!answer.value.trim()){answer.focus();return;}
        saveProposal({...target,action:"clarify",digest:row.evidenceDigest,answer:answer.value.trim()});
      }),edit);
    }else if(e){
      node.append(el("p",plan?.status==="unsupported"?"This request falls outside the supported link rules. Nothing changed.":
        e.verified?"Verified earlier. This revision is not active.":"This revision did not pass verification. Nothing changed."));
      controls.append(edit);
    }else if(row.requestDigest){
      node.append(el("p","This request has already been approved. No result is confirmed. Check billing before submitting a new request.","error"));
    }else{
      const validQuote=q&&typeof q.model==="string"&&q.model.trim()&&/^[a-f0-9]{64}$/.test(q.digest)&&
        Number.isSafeInteger(q.ceiling)&&q.ceiling>0&&q.ceiling<=20000000;
      const blocked=aiStopped?"New Anthropic requests are stopped.":!reviewerAI?
        "Anthropic is disconnected. Your draft is saved. Start a new requirement in the local planner to try a supported example.":
        !billingConfirmed?"Spending permission could not be verified. Refresh history to check again.":
        !validQuote?"No current price or spending approval is available. Refresh history after the service is ready.":"";
      const info=el("div",undefined,"approval-info");info.id="approval-info";
      if(blocked)info.append(el("p",blocked));
      else{
        info.append(el("strong","One request · "+q.model),
          el("p","Reserve up to "+money(q.ceiling)+" against the shared USD 20 monthly limit."),
          el("p","Anthropic receives your request, answers and current rules. Review the tested result before applying it to new links."));
      }
      node.append(info);
      const approve=button("Generate & test",()=>{
        if(blocked||aiStopped||!billingConfirmed||!reviewerAI||$("proposal-mode").value!=="reviewer-ai"||$("proposal-text").value.trim())return;
        saveProposal({...target,action:"run-live",model:q.model,ceiling:q.ceiling,digest:q.digest});
      });
      approve.id="approve-run";approve.className="primary";approve.dataset.live="true";
      approve.setAttribute("aria-describedby","approval-info");
      if(blocked)approve.dataset.blocked="true";
      approve.disabled=Boolean(blocked||$("proposal-text").value.trim());
      controls.append(approve,edit);
    }
    node.append(controls);
  }
  function displayProposal(row,state){
    if(row.reviewerAI)return aiReview(row,state);
    if(row.mode==="personal")return personalReview(row,state);
    const n=$("proposal-detail"), q=row.quote, e=row.evidence, plan=e?.proposal;
    const author=account.id===row.actor;
    const canReview=row.isTechnical, canVerify=row.isOwner;
    n.replaceChildren(el("h3","Revision "+row.revision+" · "+row.mode));
    const info=[["Requirement",row.requirement],["Record",row.id]];
    info.push(["Technical reviewer",row.technicalReviewer||"Awaiting assignment"]);
    info.push(["Request digest",row.requestDigest||q?.digest||"Unavailable"]);
    facts(n,info);
    list(n,"Revision context",row.criteria);
    if(q?.model)facts(n,[["Model",q.model],["Maximum reservation","USD "+(q.ceiling/1e6).toFixed(6)]]);
    if(e){
      n.append(el("p",e.analysis.summary));
      facts(n,[["Context",e.analysis.engineering_context],["Clarity",e.analysis.requirement_clarity],
        ["Proposal",plan.status],["Verification",e.verification?.status||"No result"],
        ["Evidence digest",row.evidenceDigest]]);
      list(n,"Clarification needed",plan.questions?.length?plan.questions:e.analysis.questions);
      list(n,"Suggested criteria",e.analysis.proposed_criteria);
      if(plan.patch){
        n.append(el("p",plan.architecture));
        list(n,"Independent verification contract",plan.criteria);
        list(n,"Task order",plan.plan.map(t=>t.id+" · depends on "+(t.dependsOn.join(", ")||"nothing")));
        n.append(el("pre",plan.patch));
      }
      const d=el("details");
      d.append(el("summary","Inspect evidence and usage"),el("pre",safeText(e)));n.append(d);
    }
    const controls=el("div",undefined,"actions");
    n.append(controls);
    const add=(label,action,extra={})=>controls.append(button(label,()=>{
      if(action==="analyze"&&q.model&&!confirm("Send this requirement to "+q.model+
          " once and reserve up to USD "+(q.ceiling/1e6).toFixed(6)+"?"))return;
      saveProposal({id:row.id,revision:row.revision,action,...extra});
    }));
    if(author&&(row.mode!=="anthropic"||providerConfigured))controls.append(button("Clarify or revise",()=>editProposal(row)));
    if(row.rejectedAt){
      n.append(el("p",
        "Rejected at "+row.rejectedAt+" review. The author can revise and request a new review."));
      return;
    }
    if(!row.valid){n.append(el("p","Authorization or source files changed. This evidence is historical. Start a new revision."));return;}
    if(author && plan?.status==="clarification" && (row.mode!=="anthropic"||providerConfigured)){
      const field=el("label","Your clarification"), answer=el("textarea");
      answer.rows=3;answer.maxLength=400;field.append(answer);
      controls.append(field,button("Save answer for new review",()=>{
        if(!answer.value.trim()){answer.focus();return;}
        saveProposal({action:"clarify",id:row.id,revision:row.revision,
          digest:row.evidenceDigest,answer:answer.value.trim()});
      }));
    }
    if(author && e?.verification?.replanAvailable===true){
      add("Replan locally for new review","replan",{digest:row.evidenceDigest});
    }
    if(!row.technicalReviewer&&row.isOwner){
      const label=el("label","Independent reviewer's username"), user=el("input");
      user.maxLength=32;label.append(user);controls.append(label,button("Assign reviewer",()=>
        saveProposal({id:row.id,revision:row.revision,action:"assign",username:user.value})));
    }else if(!row.providerOwner){
      if(!q)n.append(el("p","Request unavailable or changed. Check the runtime or revise the request."));
      else if(!row.requestReviewed&&row.isTechnical)add("Confirm reviewed request","review",{digest:q.digest});
      else if(row.requestReviewed&&row.isOwner)add(q.model?"Authorize one Anthropic request":"Generate local proposal",
        "analyze",{digest:q.digest,ceiling:q.ceiling,mode:row.mode});
      else n.append(el("p",row.requestReviewed?"Awaiting authorization.":"Awaiting independent request review."));
    }else if(!e)n.append(el("p","Authorization consumed without a confirmed result. Reconcile any outstanding charge. No automatic retry."));
    else if(plan.status==="proposed"){
      const binding={digest:row.evidenceDigest};
      const stage=!row.accepted&&canReview?"plan":
        e.verified&&!row.technicalApproved&&canReview?"technical":
        row.technicalApproved&&!row.ownerApproved&&row.isOwner?"owner":null;
      if(stage==="plan")add("Accept displayed criteria and plan","accept",binding);
      else if(row.accepted&&!e.verification&&canVerify)add("Verify in isolation","verify",binding);
      else if(stage==="technical")add("Approve verified candidate","technical",binding);
      else if(stage==="owner")add(providerConfigured?"Record final owner approval":"Record final approval","owner",binding);
      if(stage)controls.append(button("Reject this revision",()=>{
        if(confirm("Reject this revision? This ends review of the displayed evidence.")){
          saveProposal({action:"reject",id:row.id,revision:row.revision,stage,...binding});
        }
      }));
      n.append(el("p",row.ownerApproved?"Approved for inspection. No publication or deployment.":
        !row.accepted?"Awaiting independent contract review.":
        !e.verification?"Ready for isolated verification.":
        !e.verified?"Verification did not pass. Approval is blocked.":
        row.technicalApproved?"Awaiting final decision.":"Awaiting technical decision."));
    }
  }
  async function loadProposals(id){
    const version=++proposalVersion;
    $("proposal-detail").replaceChildren();
    try{
      const data=await api("/api/proposals");
      const state=data.policy;
      const live=data.reviewerAI===true&&account.role==="admin";
      const billing=live?await api("/api/admin/provider").catch(()=>null):null;
      const selected=id||data.proposals[0]?.id;
      const row=selected?await api("/api/proposals/"+selected):null;
      if(invalidated||version!==proposalVersion)return;
      message("active-policy",policyText(state));
      $("results").hidden=true;
      providerConfigured=data.providerConfigured===true;
      reviewerAI=live;
      canDraftAI=reviewerAI||(account.role==="admin"&&data.singleAccount===true);
      $("live-controls").hidden=!canDraftAI&&!stopRequested;
      $("stop-reviewer-ai").hidden=!reviewerAI&&!stopRequested;
      billingConfirmed=live&&billing?.configured===true&&billing.budget?.enabled===true&&!stopRequested;
      if(!stopRequested){
        aiStopped=live&&billing?.budget?.enabled===false;
        $("stop-reviewer-ai").disabled=aiStopped;
        message("live-status",!reviewerAI?"Anthropic is disconnected. Save custom rules as drafts or run the local planner offline.":
          aiStopped?"New Anthropic requests stopped. Existing reservations remain.":
          billing?.budget?.keyReady===false?"Waiting for the site operator to connect Anthropic. You can save drafts.":
          billingConfirmed?"Anthropic configured · Shared limit USD 20 per month. Each request needs approval.":
          "Spending permission is unconfirmed. You can save drafts or use the local planner.");
      }
      if(!editing&&!methodInitialized){
        $("proposal-mode").value=billingConfirmed||row?.repairReason||row?.releaseReady?"reviewer-ai":"personal";
        methodInitialized=true;
      }
      if(id&&row&&!editing&&!$("proposal-text").value.trim()&&row.mode==="personal"){
        $("proposal-mode").value=proposalMode(row);
      }
      proposalMethod();
      const listNode=$("proposal-list");listNode.replaceChildren();
      for(const item of data.proposals){
        const p=el("div",undefined,"item");
        p.append(button("Open revision "+item.revision,()=>{if(!deciding){editProposal(null);loadProposals(item.id);$("review-card").focus();}}),
          el("span",item.requirement.slice(0,100)));listNode.append(p);
      }
      if(!data.proposals.length)listNode.append(el("p","No requirements yet."));
      message("proposal-status","");
      if(row){displayProposal(row,state);markDraft();}
      else $("proposal-detail").append(el("p","Submit a requirement to compare current and proposed settings. You decide whether to run it.","muted"));
    }catch(error){if(version===proposalVersion)message("proposal-status",error.message,true);}
  }
  async function saveProposal(data){
    if(deciding||restoring)return;
    deciding=true;proposalVersion++;$("proposal-detail").replaceChildren();
    $("results").hidden=true;
    $("proposal-submit").disabled=true;
    $("review-card").setAttribute("aria-busy","true");
    message("proposal-status",data.action==="run-live"?"Requesting one Anthropic response and testing the proposed rules. Nothing is active until you apply it…":
      data.action==="repair-live"?"Retesting the saved rules in isolation. No new Anthropic charge…":
      data.action==="run"?"Building and testing the change in isolation…":"Checking the requirement…");
    try{
      const result=await api("/api/proposals",data);
      if(invalidated)return;
      if(["create","revise","clarify","replan"].includes(data.action))editProposal(null);
      message("proposal-status","");
      await loadProposals(result.id);
      if(!invalidated)$("review-card").focus({preventScroll:window.innerWidth>750});
    }catch(error){message("proposal-status",data.action==="run-live"?
      "The result is unconfirmed. Refresh history and reconcile any reserved charge before submitting another request.":
      error.message+" Reload the page to check the current settings before retrying.",true);}
    finally{deciding=false;$("proposal-submit").disabled=false;$("review-card").removeAttribute("aria-busy");}
  }
  function markDraft(){
    const decisions=[$("apply-live"),$("reject-live"),$("repair-live")].filter(Boolean);
    if(decisions.length){
      const changed=Boolean($("proposal-text").value.trim())||$("proposal-mode").value!=="reviewer-ai";
      for(const control of decisions)control.disabled=changed;
      message("proposal-status",changed?"Clear the draft and select Anthropic to decide on this revision.":"");
      return;
    }
    const approve=$("approve-run");
    if(!approve||approve.dataset.blocked)return;
    const different=$("proposal-mode").value!==(approve.dataset.live?"reviewer-ai":"personal");
    approve.disabled=different||Boolean($("proposal-text").value.trim());
    const needed=approve.dataset.live?"Anthropic":"Local planner";
    message("proposal-status",different?"Select "+needed+" to approve this saved draft, or submit a new requirement.":
      approve.disabled?"Submit the new draft or clear it to approve the displayed request.":"");
  }
  if($("proposal-form")){
    $("stop-reviewer-ai").onclick=async event=>{
      const control=event.currentTarget;
      control.disabled=true;stopRequested=true;billingConfirmed=false;
      const approve=$("approve-run");
      if(approve?.dataset.live){
        approve.disabled=true;approve.dataset.blocked="true";
        message("approval-info","New requests are blocked here while the stop is checked.");
      }
      message("live-status","Stopping new requests. Already claimed requests cannot be recalled.");
      try{
        const report=await api("/api/admin/provider",{action:"stop"});
        if(report.budget?.enabled!==false)throw Error();
        aiStopped=true;
        message("live-status","New Anthropic requests stopped. Existing reservations remain.");
        if(approve?.dataset.live)message("approval-info","New Anthropic requests are stopped.");
        proposalMethod();
      }catch{
        proposalMethod();
        message("live-status","Stop unconfirmed. Check the provider service immediately.",true);
        control.disabled=false;
      }
    };
    $("proposal-text").addEventListener("input",markDraft);
    for(const hint of document.querySelectorAll("[data-example]")){
      hint.onclick=()=>{$("proposal-text").value=hint.dataset.example;markDraft();$("proposal-text").focus();};
    }
    if(location.pathname==="/history"||location.hash==="#scenarios"){
      $("recordings").open=true;$("replays").open=true;
    }
    $("proposal-mode").addEventListener("change",()=>{proposalMethod();markDraft();});
    $("proposal-form").addEventListener("submit",event=>{
      event.preventDefault();
      const target=editing?{action:"revise",id:editing.id,revision:editing.revision}:{action:"create"};
      const mode=editing?proposalMode(editing):$("proposal-mode").value;
      saveProposal({...target,mode,requirement:$("proposal-text").value});
    });
    $("cancel-revision").onclick=()=>{const id=editing?.id;editProposal(null);loadProposals(id);};
    $("reload-proposals").onclick=()=>{if(!deciding)loadProposals();};
  }
  async function adminView(data){
    if(!data)data=await api("/api/admin");
    if(invalidated)return;
    $("account-creation").hidden=data.singleAccount===true;
    $("account-panels").classList.toggle("columns",!data.singleAccount);
    if(data.singleAccount){
      $("provider-panel").hidden=true;
      $("admin-intro").textContent="This Workshop uses one administrator account. Revoking sessions signs you out on all devices.";
    }
    const n=$("accounts"),audit=$("security-audit");n.replaceChildren();audit.replaceChildren();
    for(const a of data.accounts){const p=el("div",undefined,"item");p.append(el("strong",a.username+" · "+a.role+" · "+(a.active?"active":"inactive")));
      const commands=data.singleAccount?["revoke"]:[a.active?"deactivate":"activate","revoke"];
      for(const command of commands)p.append(button(command==="revoke"?"Revoke sessions":command,async()=>{
        try{
          const result=await api("/api/admin",{target:a.id,action:command});
          if(invalidated)return;
          if(command==="revoke"&&a.id===account.id){forgetSession();invalidatePage();return;}
          await adminView(result);
          message("admin-status","Account decision recorded.");
        }catch(e){message("admin-status",e.message,true);}
      }));
      n.append(p);
    }
    for(const a of data.audit)audit.append(el("div",new Date(a.at*1000).toISOString()+" · "+a.event+" · "+(a.actor||"anonymous"),"item"));
    return data;
  }
  async function providerStatus(stop=false){
    const n=$("provider-status");
    n.replaceChildren();
    try{
      const data=await api("/api/admin/provider",stop?{action:"stop"}:undefined);
      if(invalidated)return;
      $("provider-panel").hidden=!data.configured;
      if(!data.configured)return;
      const b=data.budget;
      facts(n,[["Permission",b.enabled?"Enabled":"Stopped"],[b.localAllocation?"Local credit allowance":"Usage snapshot",b.fresh?"Current":"Unavailable"],
        ["Unresolved holds",money(b.held)],["Monthly headroom before credit checks",money(b.remaining)]]);
      if(b.enabled)n.append(button("Stop new requests",()=>providerStatus(true)));
      n.append(button("Refresh spending",()=>providerStatus()));
    }catch{n.append(el("p","Spending controls unavailable. Confirm ledger state with the owner."));}
  }
  if($("create-account"))$("create-account").addEventListener("submit",async e=>{e.preventDefault();const p=$("new-password"),value=p.value;p.value="";try{await adminView(await api("/api/admin",{username:$("new-username").value,password:value,role:$("new-role").value}));message("admin-status","Account created.");}catch(e){message("admin-status",e.message,true);}});
  // Do not expose a cached administrator page to a later reviewer session.
  window.addEventListener("pagehide",hideProtected);
  window.addEventListener("pageshow",event=>{if(event.persisted){hideProtected();location.reload();}});
  document.addEventListener("visibilitychange",()=>{if(!protectedPage)return;if(document.hidden){hideProtected();return;}session().then(()=>{if(!invalidated)document.querySelector("main").hidden=false;}).catch(invalidatePage);});
  session().then(async()=>{
    if(invalidated)return;
    if(loginPage && account){location.replace("/workspace");return;}
    nav();
    if(loginPage){
      $("login").closest("section").hidden=false;
      $("username").focus();
      return;
    }
    if(account&&$("link-stats")){
      void refreshStats();void refreshMine();
      window.addEventListener("focus",refreshStats);
    }
    if($("rules-panel")){
      const panel=el("section");panel.id="rule-history";
      $("draft").after(panel);void ruleHistory();
    }
    if(protectedPage)document.querySelector("main").hidden=false;
    if($("intake")){
      loadProposals();
      const data=await api("/api/examples"),s=$("examples");for(const example of data.examples){const option=el("option",example.profile);option.value=example.requirement;s.append(option);}s.addEventListener("change",()=>{$("requirement").value=s.value;$("context").value="auto";$("clarity").value="auto";$("mode").value="replay";});await history();
      if(location.pathname==="/history"){
        if(location.hash==="#replan-demo")await exploreRevision();
        ((location.hash==="#replan-demo"&&$("replan-demo"))||$("history")).scrollIntoView();
      }
    }
    if($("create-account")){
      const settings=await adminView();
      if(settings&&(!settings.singleAccount||(await api("/api/proposals")).reviewerAI)){
        if(settings.singleAccount)$("provider-panel").querySelector("p").textContent=
          "Stop new requests here. A stop cannot recall a request already claimed. Outstanding charges remain reserved.";
        await providerStatus();
      }
    }
  }).catch(e=>{message("login-status",e.message,true);message("workspace-status",e.message,true);message("admin-status",e.message,true);});
})();
