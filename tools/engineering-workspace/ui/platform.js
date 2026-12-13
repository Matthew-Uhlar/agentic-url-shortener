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
      const intro=el("p","Check sample rules and URLs here. For a proposed change, use ","lede");
      intro.append(link("Engineering Access","/workspace"),".");title.after(intro);
      $("session-title").textContent="Links you added to Tests";
    }
    const brand=document.querySelector("header strong");
    if(brand)brand.textContent="Agentic URL Shortener";
    const subtitle=document.querySelector("header span");
    if(subtitle)subtitle.textContent="Private engineering workspace";
    // Select the Tests panel whenever this page is loaded.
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
        const copy=button("Copy link",async()=>{
          try{await navigator.clipboard.writeText(a.href);copy.textContent="Copied";}
          catch{message("product-status","Select the link and copy its address from the browser menu.");}
        });
        $("link-result").append(copy);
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
          const add=button("Add to Tests",()=>{
            if(ticket!==linkRequest || !sessionUnchanged() || invalidated)return;
            try{
              if(sessionStorage.getItem("workspace.account.v1")!==pageSession.id){
                cleanBrowserState();sessionStorage.setItem("workspace.account.v1",pageSession.id);
              }
              const key="reviewer.sessionLinks.v1",items=JSON.parse(sessionStorage.getItem(key)||"[]");
              const record={code:path.slice(3),destination};
              if(!Array.isArray(items)||!destination.startsWith("https://"))throw Error();
              sessionStorage.setItem(key,JSON.stringify([...items.filter(i=>i?.code!==record.code),record]));
              location.assign("/rules#stream-title");
            }catch{report.textContent="Could not save this link in this tab. Copy it into Test your URLs instead.";}
          });
          const tools=el("div",undefined,"actions");tools.append(check,add);
          $("link-result").append(el("p","Check the redirect without visiting the destination. Add to Tests saves this example in this tab."),tools,report);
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
      panel.replaceChildren(el("h2","Run history"),
        el("p","Compare your last six rule checks. Open a run to see what changed."));
      if(!reports.length)panel.append(el("p","Open Rule checks and run the first set of tests to start a comparison."));
      for(const [index,r] of reports.entries()){
        const body=el("div"),previous=reports[index+1];
        const failed=r.suites.flatMap(t=>t.checks.filter(c=>!c.passed));
        facts(body,[["Expiration time",r.rules.cutoff+" UTC"],["At that time",r.rules.boundary==="at"?"Expire the link":"Keep redirecting"],["Allowed domain",r.rules.host||"Any"],
          ["Checks",r.executedChecks+" ran this time · "+r.reusedChecks+" reused"],
          ["Changed inputs",r.changed.map(k=>({host:"Allowed domain",cutoff:"Expiration time",boundary:"At expiration"})[k]||k).join(", ")||"No change"]]);
        if(previous){
          const old=previous.suites.flatMap(t=>t.checks),checks=r.suites.flatMap(t=>t.checks);
          const changes=checks.filter((c,j)=>c.actual!==old[j]?.actual||c.passed!==old[j]?.passed);
          body.append(el("p",changes.length+" results changed since run "+previous.run+"."));
          list(body,"Changed results",changes.map(x=>x.name+" · expected "+(window.reviewerStatusLabel(x.expected)||"no destination")+" · actual "+(window.reviewerStatusLabel(x.actual)||"no destination")));
        }
        list(body,"Failures",failed.map(x=>x.name+" · expected "+(window.reviewerStatusLabel(x.expected)||"no destination")+" · actual "+(window.reviewerStatusLabel(x.actual)||"no destination")));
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
    }else if(Number.isInteger(checks?.caseCount)&&checks.verdict==="verified"){
      rows.push(["Contract checks verified",checks.caseCount]);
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
    const rows=[["Run",trace.run],["Actual state",trace.state],["Plan revision",trace.planRevision],["Mode",trace.demoMode?(current?.intake?.mode==="source"?current.intake.source+" · isolated run · simulated decisions":"Recorded replay / simulated approvals"):trace.approvalMode||"Unspecified"]];
    if(trace.binding?.baseCommit)rows.push(["Persisted Git base commit",trace.binding.baseCommit]);
    facts(state,rows);
    runSummary(state,trace);
    for(const t of trace.tasks||[]){
      const kind=t.kind==="live-proposal"&&current?.intake.mode==="source"?current.intake.source:t.kind||t.handler||"";
      const card=el("article",undefined,"task");card.append(el("strong",t.key),el("small",t.stage+" · "+kind));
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
    current=record;revisionParent=null;$("submit-intake").textContent="Start engineering run";$("revise-intake").hidden=Boolean(record.run)||record.intake.mode==="source";
    const a=record.intake,t=record.trace,n=$("analysis"),g=$("governance");
    n.replaceChildren();g.replaceChildren();$("patch").hidden=true;
    facts(n,[["Detected context",a.detected.context],["Detected clarity",a.detected.clarity],["Selected context",a.selected.context],["Selected clarity",a.selected.clarity],["Intake source",a.source],["Inventory profile",a.inventoryProfile??"Unavailable"],["Inventory scope",a.inventoryScope==="reference-only"?"Reference only":a.inventoryScope==="recorded-replay-baseline"?"Recorded replay fixture":a.inventoryScope==="source-baseline"?"Stage 1 Java source":"Unavailable"],["Inventory entries",a.inventoryCount??"Unavailable"],["Inventory SHA-256",a.inventorySha256??"Unavailable"],["Execution disposition",record.disposition],["Intake revision",record.revision||1],["Previous intake",record.previousSubmission||"None"]]);
    list(n,"Rationale",a.rationale);list(n,"Clarifications",a.questions);list(n,"Risks",a.risks);list(n,"Execution blockers",a.blockers);
    if(a.mode==="source"){
      n.append(button("Open source brief",()=>sourceRequest({action:"read",id:record.id})));
      if(!a.admitted)n.append(el("p","Waiting for scope and confirmation. No implementation started."));
    }else if(a.admitted===false)n.append(el("p","Intake was refused. The inventory describes the fixture inspected during analysis."));
    if(a.evidence?.length){
      const details=el("details");details.append(el("summary","Matched files (subset of inventory)"),el("pre",safeText(a.evidence)));n.append(details);
    }
    n.append(el("p","The inventory hashes fixture paths and contents. A persisted run’s Git base and approval binding appear separately."),el("p",a.workflow));
    $("refresh-run").disabled=false;$("inspect-patch").disabled=!(t&&t.binding&&t.binding.patchSha256);
    $("export-run").hidden=false;
    showTrace(t);
    if(record.superseded){
      g.append(el("p","This revision is closed. Previous decisions cannot authorize the replacement."),
        button("Open replacement brief",()=>sourceRequest({action:"read",id:record.superseded})));
      return;
    }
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
    if(t.demoMode&&a.mode==="source"&&["AWAITING_TECHNICAL_REVIEW","AWAITING_OWNER_APPROVAL"].includes(t.state)&&t.binding){
      const seen={...t.binding},role=t.state==="AWAITING_TECHNICAL_REVIEW"?"technical":"owner";
      g.append(el("h3",role==="technical"?"Technical review":"Owner review"),
        el("p","Compare the brief, patch and tests. These decisions are simulated. The general contract checks compatibility only."),
        el("pre",safeText(seen)));
      for(const decision of ["approve","reject"]){
        const label=(decision==="approve"?"Approve":"Reject")+" as "+role;
        g.append(button(label,()=>{
          if(confirm(label+" for this isolated candidate?"))action("approve",{role,decision,binding:seen});
        }));
      }
    }else if(t.demoMode&&["AWAITING_TECHNICAL_REVIEW","AWAITING_OWNER_APPROVAL"].includes(t.state)&&t.binding){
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
      try{const record=await api("/api/workspace/"+item.id);if(!invalidated&&ticket===selection){
        show(record);
        if(record.intake.mode==="source"&&!record.superseded)await sourceRequest({action:"read",id:item.id});
      }}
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
        " New links will use 60 minutes and 1,024 slots. This removes custom rules, including any trial rule. This resumes paused links and clears click limits and pause controls for all users. Previously blocked links may work again.":"")+"\n\n"+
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
      if(!invalidated&&sessionUnchanged()){
        try{sessionStorage.setItem("workspace.restored",pageSession.id);}catch{}
        location.replace("/workspace");
      }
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
      "Describe what you want in your own words. Generate & test asks Claude once. Answer open questions before implementation.":
      mode.value==="personal"?
      "Choose an example or type a rule. The offline planner supports 1–100,000 clicks, 1–1,440 minutes and 1–2,048 links.":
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
      check("Redirects","Valid links redirected (302). Unknown links were not found (404).",true);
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
      if(sourceCaps)node.append(button("Explore this as a code change",()=>sourceRequest({
        action:"interpret",request:row.requirement,mode:sourceCaps.modelAvailable?"local":"guidance"
      })));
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
      const impact=rules?"This replaces any active custom rules for everyone’s new links.":
        "This sets the shared defaults for everyone’s new links to "+lifetime(p.policy.minutes)+" and "+capacity(p.policy.capacity)+".";
      const info=el("p","Passing checks apply the change immediately. "+impact+
        " Existing links stay unchanged. No model request or charge.","approval-info");
      info.id="approval-info";node.append(info);
      const approve=button("Approve & run",()=>{
        if(!confirm("Run revision "+row.revision+" and apply it if checks pass?\n\n"+impact+" Existing links stay unchanged.")){
          message("proposal-status","Canceled. No checks ran and no change was applied.");
          return;
        }
        saveProposal({...target,action:"run",digest:q.digest});
      });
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
      output.append(el("h3",title+(rows?.length?" · "+rows.filter(c=>c.passed).length+" of "+rows.length+" passed":"")));
      if(reason)output.append(el("p",reason));
      const checks=el("ul",undefined,"rule-checks");
      for(const check of [...(rows||[])].sort((a,b)=>Number(a.passed)-Number(b.passed))){
        const item=el("li"),details=el("details"),summary=el("summary");
        details.open=!check.passed;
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
      const impact="This replaces any active custom rules for everyone’s new links. Existing links stay unchanged. No further model charge.";
      node.append(el("p",impact,"approval-info"));
      const apply=button("Apply to shortener",()=>{
        const warning=probe.status==="confirmation"?"Tests covered only part of the request. ":"";
        if(!confirm("Apply tested revision "+row.revision+" to the shared shortener?\n\n"+warning+impact)){
          message("proposal-status","Canceled. This revision is still available for review.");
          return;
        }
        decide("apply-live");
      });
      apply.className="primary";apply.id="apply-live";
      const refuse=button("Reject",()=>decide("reject-live"));refuse.id="reject-live";
      controls.append(apply,refuse,link("See test results","#results"),edit);
    }else if(row.releaseReady===false){
      node.append(el("p","The shortener changed after testing. Review a new revision before applying."));
      controls.append(edit);
    }else if(plan?.status==="clarification"){
      node.append(el("h3","Clarify before implementation"));
      if(row.revision>=5 || row.criteria.length+plan.questions.length>9 || plan.questions.length>4 || plan.questions.some(q=>q.length>396)){
        node.append(el("p","There are still open decisions. Edit the request with the answers before continuing. Nothing has changed."));
        controls.append(edit);
      }else{
        const fields=plan.questions.map(question=>{
          const label=el("label",question),answer=el("textarea");
          answer.maxLength=Math.max(1,397-question.length);answer.rows=2;
          label.append(answer);node.append(label);return answer;
        });
        node.append(el("p","Answer every question. Saving creates a new revision. Only you can authorize another request.","muted"));
        controls.append(button("Update requirement",()=>{
          const missing=fields.find(a=>!a.value.trim());
          if(missing){missing.focus();return;}
          saveProposal({...target,action:"clarify",digest:row.evidenceDigest,answer:fields.map(a=>a.value.trim())});
        }),edit);
      }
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
      else $("proposal-detail").append(el("p","Start with a rule or a code change. Any questions will appear here before you decide whether to continue.","muted"));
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
  // source_review.py hashes sorted, compact UTF-8 JSON followed by a single LF.
  // Only the confirmed brief and task plan use this encoding. Patch bytes are exact.
  const deskBytes = value => new TextEncoder().encode(value);
  const deskHex = bytes => Array.from(new Uint8Array(bytes), n=>n.toString(16).padStart(2,"0")).join("");
  async function deskHash(value){
    return deskHex(await crypto.subtle.digest("SHA-256",deskBytes(value)));
  }
  function deskJSON(value){
    if(Array.isArray(value))return "["+value.map(deskJSON).join(",")+"]";
    if(value && typeof value==="object"){
      return "{"+Object.keys(value).sort().map(k=>JSON.stringify(k)+":"+deskJSON(value[k])).join(",")+"}";
    }
    return JSON.stringify(value);
  }
  function requireDesk(valid){
    if(!valid)throw Error("This evidence does not match the confirmed request, tested patch or review signatures.");
  }
  function deskMessage(trace,role,decision){
    const b=trace.binding;
    const digests=[b.briefSha256,b.planSha256,b.requirementSha256,b.patchSha256,b.candidateSha256,b.evidenceSha256];
    requireDesk(trace.demoMode===true && /^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(trace.run) &&
      ["source-change","labeled-links","protected-links"].includes(trace.scenario) &&
      Number.isSafeInteger(trace.planRevision) && trace.planRevision===b.planRevision &&
      digests.every(x=>typeof x==="string" && /^[a-f0-9]{64}$/.test(x)) && /^[a-f0-9]{40}$/.test(b.candidateCommit));
    return deskBytes(["shortener-isolated-review-v1",trace.run,trace.scenario,role.toUpperCase(),
      role==="technical"?"codex":"owner",decision.toUpperCase(),trace.planRevision,...digests,b.candidateCommit,""].join("\n"));
  }
  async function verifyDesk(d,pin){
    const r=d.record,t=r.trace,b=t.binding,brief=r.brief,plan=r.plan;
    const rejected=d.state==="rejected";
    const signed=d.state==="approved"||d.state==="promoted"||(rejected&&t.approvals.length===2);
    requireDesk(deskJSON(brief.supersedes??null)===deskJSON(pin.prior??null));
    const states={"owner-review":"AWAITING_OWNER_APPROVAL",approved:"APPROVED",promoted:"PROMOTED",rejected:"REJECTED"};
    requireDesk(t.state===states[d.state] && t.scenario===pin.profile && pin.request===r.request &&
      r.reviewKeys.owner===pin.ownerKey && r.reviewKeys.technical===pin.technicalKey && pin.ownerKey!==pin.technicalKey &&
      pin.digest===d.digest && pin.digest===b.briefSha256 && plan.briefSha256===pin.digest &&
      deskJSON(brief)===deskJSON(d.brief) && deskJSON(plan)===deskJSON(d.plan) &&
      brief.mode==="operator" && !brief.questions.length &&
      brief.request===r.request && brief.summary===r.scope && brief.model===r.model &&
      deskJSON(r.criteria)===deskJSON(brief.criteria) &&
      deskJSON(r.answers)===deskJSON(brief.decisions.map(x=>[x.question,x.answer])) &&
      plan.responseSha256===r.responseSha256 && r.calls.at(-1).phase==="generate" &&
      r.calls.at(-1).responseSha256===r.responseSha256);
    requireDesk(typeof d.patch==="string" && d.patch.length &&
      await deskHash(d.patch)===b.patchSha256 &&
      await deskHash(deskJSON(brief)+"\n")===b.briefSha256 &&
      await deskHash(deskJSON(plan)+"\n")===b.planSha256 &&
      await deskHash(brief.contract)===b.requirementSha256);
    const tasks=new Map(t.tasks.map(x=>[x.key,x]));
    const tests=tasks.get("test")?.details;
    requireDesk(tasks.size===t.tasks.length &&
      ["requirements","plan","integrate","test","release","promote","smoke"].every(k=>tasks.has(k)) &&
      tests?.verdict==="verified" && tests.caseCount>0 && tests.caseCount===r.checks.total &&
      r.checks.total===r.checks.passed && t.tasks.every(x=>x.status===(
        d.state!=="promoted" && ["promote","smoke"].includes(x.key)?"PENDING":"SUCCEEDED")));
    if(d.state==="promoted")requireDesk(t.promotion?.candidate_commit===b.candidateCommit &&
      !t.promotion.rolled_back_at && tasks.get("smoke").details?.smokeSha256);
    else requireDesk(!Object.keys(t.promotion||{}).length);
    const roles=signed?["technical","owner"]:["technical"];
    requireDesk(t.approvals.length===roles.length);
    for(const [index,role] of roles.entries()){
      const row=t.approvals[index];
      const decision=rejected && index===roles.length-1?"reject":"approve";
      requireDesk(row.role===role.toUpperCase() && row.approver===(role==="technical"?"codex":"owner") &&
        row.decision===decision.toUpperCase() && /^signed-demo-v1:[A-Za-z0-9+/]{86}==$/.test(row.provenance) &&
        row.plan_revision===b.planRevision && row.requirement_sha256===b.requirementSha256 &&
        row.patch_sha256===b.patchSha256 && row.candidate_sha256===b.candidateSha256 &&
        row.evidence_sha256===b.evidenceSha256 && row.candidate_commit===b.candidateCommit);
      const raw=Uint8Array.from(r.reviewKeys[role].match(/../g),pair=>parseInt(pair,16));
      const key=await crypto.subtle.importKey("raw",raw,"Ed25519",false,["verify"]);
      const proof=Uint8Array.from(atob(row.provenance.split(":")[1]),c=>c.charCodeAt(0));
      requireDesk(await crypto.subtle.verify("Ed25519",key,proof,deskMessage(t,role,decision)));
    }
    if(signed)requireDesk(pin.approval===t.approvals[1].provenance && pin.evidence===b.evidenceSha256);
  }

  function setupDesk(){
    const panel=$("desk-review"),box=$("desk-detail"),field=$("proposal-text");
    const sample="Let creators attach a short label to a link.";
    const terminal=["promoted","stopped","failed","rejected","needs-contract"];
    const stages=["Clarify","Confirm","Build & test","Technical review","Owner review","Promote"];
    const labels={
      offline:[-1,"No operator connected. You can still explore the recorded runs below."],
      occupied:[-1,"The operator is handling another request. This page will check again."],
      ready:[-1,"Operator connected. Review how this run works before sending anything."],
      superseding:[0,"Ending the previous run before reviewing the revised request…"],
      interpreting:[0,"The operator is interpreting the requirement. Implementation has not started."],
      clarifying:[0,"Answer the open questions before code is generated."],
      "awaiting-confirmation":[1,"Check the scope and acceptance criteria before continuing."],
      generating:[2,"The confirmed brief is with the operator. Preparing the implementation plan."],
      verifying:[2,"The isolated worker is building and testing the candidate."],
      "technical-review":[3,"Waiting for the technical reviewer to inspect and sign the tested patch."],
      "owner-review":[4,"Your decision is required. Inspect the exact patch and checks."],
      deciding:[4,"The worker is checking your signed decision."],
      approved:[5,"Both decisions received. Promotion requires a separate action."],
      promoting:[5,"Applying the tested revision to a disposable Git target and running the smoke test."],
      promoted:[6,"Isolated promotion complete. The live shortener is unchanged."],
      rejected:[-1,"Review declined. This change will not be promoted."],
      stopped:[-1,"Further handoffs stopped. Work already dispatched can finish."],
      failed:[-1,"The connected run failed. Inspect the latest result with the operator."],
      "needs-contract":[-1,"Paused. The selected acceptance checks do not cover this request. Ask the operator for a matching contract."]
    };
    let shown=null,pin=null,timer=null,serial=0,busy=false;
    const live=()=>!invalidated && !panel.hidden && sessionUnchanged() && account?.role==="admin";
    const problem=reason=>message("desk-error",reason,true);
    function control(id,text,click,primary=false){
      const b=button(text,click);
      b.id="desk-"+id;
      if(primary)b.className="primary";
      return b;
    }
    function actions(...buttons){
      const row=el("div",undefined,"actions");
      row.append(...buttons);return row;
    }
    function watch(){
      clearTimeout(timer);
      if(live() && !terminal.includes(shown?.state))timer=setTimeout(refresh,3000);
    }
    async function refresh(){
      if(!live()||busy)return;
      if(document.hidden){watch();return;}
      const ticket=++serial;
      try{
        const d=await api("/api/desk",{action:"status"});
        if(ticket===serial && live()){
          if($("desk-error").textContent.startsWith("Cannot refresh the connection."))problem("");
          render(d);
        }
      }catch(e){
        if(ticket===serial && live())problem("Cannot refresh the connection. "+e.message);
      }finally{if(ticket===serial)watch();}
    }
    async function send(d,action,prepare=()=>({})){
      if(!live() || busy || d!==shown)return;
      const ticket=++serial;
      clearTimeout(timer);
      busy=true;box.inert=true;box.setAttribute("aria-busy","true");problem("");
      try{
        const extra=await prepare();
        if(ticket!==serial || !live())return;
        const data=await api("/api/desk",{id:d.id,revision:d.revision,action,...extra});
        if(ticket===serial && live()){
          render(data);
          if(panel.getBoundingClientRect().top<0)panel.scrollIntoView({block:"start"});
        }
      }catch(e){
        if(ticket===serial && live())problem(e.message+" Check the current state before trying again.");
      }finally{
        busy=false;box.inert=false;box.removeAttribute("aria-busy");watch();
      }
    }
    function ready(d){
      const recorded=d.method==="recorded";
      const profile=el("select");profile.id="desk-profile";
      profile.append(new Option("General change · compatibility checks","source-change"),
        new Option("Public labels · compatibility and label checks","labeled-links"));
      const pick=el("label","Acceptance checks");pick.append(profile);
      const preview=el("p",field.value.trim()||"Enter a requirement in the field above.","request");
      const example=control("example","Use the link label example",()=>{
        field.value=sample;profile.value="labeled-links";
        field.dispatchEvent(new Event("input",{bubbles:true}));
      });
      const start=control("start",recorded?"Start recorded rehearsal":"Send requirement to operator",()=>{
        const request=field.value.trim();
        if(!request || request.length>2000){
          problem("Enter a request of up to 2,000 characters in the requirement field.");field.focus();return;
        }
        if(recorded && request!==sample){problem("Select the link label example for this rehearsal.");return;}
        const choice=profile.value;
        send(d,"start",async()=>{
          if(!window.isSecureContext||!window.crypto?.subtle)throw Error("This workflow requires a secure browser context.");
          if(!/^[a-f0-9]{64}$/.test(d.technicalKey))throw Error("Missing technical review key.");
          let pair;
          try{pair=await crypto.subtle.generateKey("Ed25519",false,["sign","verify"]);}
          catch{throw Error("Use a browser with Ed25519 signing support.");}
          const ownerKey=deskHex(await crypto.subtle.exportKey("raw",pair.publicKey));
          pin={id:d.id,request,ownerKey,technicalKey:d.technicalKey,method:d.method,profile:/\b(?:passwords?|passphrases?|passcodes?)\b/i.test(request)?"protected-links":choice,
            key:pair.privateKey,answers:[]};
          return {request,profile:choice,ownerKey,technicalKey:d.technicalKey};
        });
      },true);
      if(recorded){profile.value="labeled-links";profile.disabled=true;}
      box.append(el("h3",recorded?"Recorded proposal · fresh verification":
        d.method==="synthetic"?"Synthetic test · no model call":"Fresh generation with Codex"),
        el("p",recorded?"Use the exact label example. Answers and code come from a saved run. The worker repeats the checks and both reviews. No model call is made.":
          d.method==="synthetic"?"This connection supplies test responses. No live inference is performed.":
          "With separate operator consent, Codex receives your request and answers, then the confirmed brief and sample project. Each call uses the operator’s signed-in allowance. Enter synthetic data only."),
        el("p","Keep this tab open and signed in. Your private signing key stays in this tab and is lost on reload or exit. Code runs in a separate test environment. Promotion updates a temporary Git copy only."),
        el("h3","Requirement from the form above"),preview,actions(example,control("edit","Edit requirement",()=>field.focus())),
        pick,el("p","Password protection uses dedicated checks. General checks cover compatibility. Other behavior needs independent acceptance tests.","muted"),
        actions(start));
      field.oninput=()=>{preview.textContent=field.value.trim()||"Enter a requirement in the field above.";};
    }
    function reviseControls(d,parent){
      if(d.method!=="operator" || !d.canRevise || !["owner-review","approved"].includes(d.state))return;
      const form=el("form"), label=el("label","Updated requirement");
      const input=el("textarea");input.id="desk-revision";input.rows=4;input.required=true;
      input.maxLength=2000;input.value=d.request;label.append(input);
      const choice=el("select");choice.id="desk-revision-profile";
      choice.append(new Option("General change · compatibility checks","source-change"),
        new Option("Public labels · compatibility and label checks","labeled-links"));
      choice.value=d.profile==="labeled-links"?d.profile:"source-change";
      const checks=el("label","Which checks should run?");checks.append(choice);
      const submit=el("button","Replace this request");submit.id="desk-revise";submit.type="submit";
      form.append(el("p","Describe the complete new request. This ends the current run. Its approvals cannot be reused. You can make one revision here."),label,checks,submit);
      form.onsubmit=event=>{
        event.preventDefault();
        const request=input.value.trim(),profile=choice.value;
        if(!request || request===d.request){problem("Update the request before starting a new review.");input.focus();return;}
        if(!confirm("End this run and start a new review? Both reviews must pass again before promotion."))return;
        send(d,"revise",async()=>{
          await verifyDesk(d,pin);
          requireDesk(live() && shown===d && pin.key);
          const t=d.record.trace,evidence=t.binding.evidenceSha256;
          // Keep the existing pin until the server confirms the old run was retired.
          pin.next={request,profile:/\b(?:passwords?|passphrases?|passcodes?)\b/i.test(request)?"protected-links":profile,
            prior:{run:t.run,evidenceSha256:evidence,recordSha256:await deskHash(deskJSON(d.record)+"\n"),
              request:d.request,profile:d.profile,criteria:d.brief.criteria,approvals:t.approvals.map(a=>a.role),
              paths:d.plan.tasks.flatMap(task=>task.targetPaths).sort(),answers:d.brief.decisions.length,turns:d.record.calls.length}};
          return {request,profile,evidence};
        });
      };
      parent.append(expandable("Change the requirement before promotion",form));
    }
    function revisionHistory(d){
      const prior=d.history?.[0];
      if(!prior)return;
      const history=el("div");
      history.append(el("p",prior.request,"request"));
      list(history,"Previous acceptance criteria",prior.criteria);
      facts(history,[["Previous run",prior.run],["Previous evidence",prior.evidenceSha256],
        ["Reviews to repeat",prior.approvals.join(", ")]]);
      box.append(el("p","Revision 2 · The previous run stopped. Its approvals no longer apply.","note"),
        expandable("See the original request and review",history));
      if(d.scopeDelta){
        const changes=el("div"),delta=d.scopeDelta;
        for(const [title,items] of [["New criteria",delta.addedCriteria],["Removed criteria",delta.removedCriteria],
          ["New files in scope",delta.addedPaths],["Files no longer in scope",delta.removedPaths],["Files still in scope",delta.retainedPaths]]){
          if(items?.length)list(changes,title,items);
        }
        if(changes.childElementCount)box.append(expandable("What changed in this revision",changes));
      }
    }
    function questions(d){
      const form=el("form");
      const inputs=d.brief.questions.map((q,index)=>{
        const label=el("label",q.question);
        const input=el(q.choices?.length?"select":"textarea");
        input.id="desk-question-"+index;
        if(q.choices?.length){
          input.append(new Option("Choose an answer",""));
          for(const option of q.choices)input.append(new Option(option,option));
        }else{input.rows=2;input.maxLength=400;}
        input.required=true;label.append(input);form.append(label);return input;
      });
      if(d.method==="recorded" && d.suggested?.length===inputs.length){
        form.append(control("fill","Fill recorded answers",()=>{
          inputs.forEach((input,i)=>{input.value=d.suggested[i];});
          inputs[0]?.focus();
        }));
      }
      const next=el("button","Submit answers");
      next.type="submit";next.id="desk-answer";form.append(actions(next));
      form.onsubmit=event=>{
        event.preventDefault();
        const answers=inputs.map(x=>x.value.trim());
        if(answers.some(x=>!x)){problem("Complete every answer.");return;}
        send(d,"answer",()=>{
          pin.answers=[...d.brief.decisions,...answers.map((answer,i)=>({question:d.brief.questions[i].question,answer}))];
          return {answers};
        });
      };
      box.append(form);
    }
    function showBrief(d,mine){
      const b=d.brief;
      if(!b)return;
      if(b.summary)box.append(el("h3","What the system understood"),el("p",b.summary));
      if(b.decisions?.length)facts(box,b.decisions.map(a=>[a.question,a.answer]));
      if(d.state==="clarifying" && mine)questions(d);
      if(b.questions?.length)return;
      list(box,"Acceptance criteria",b.criteria);
      if(b.contract)box.append(expandable("Independent checks",el("pre",b.contract)));
      if(d.state==="awaiting-confirmation" && mine){
        box.append(el("p",d.method==="recorded"?"Confirm to verify the saved proposal on the isolated worker.":
          "Confirm to generate the change and submit it to the isolated worker for independent checks."),
          actions(control("confirm",d.method==="recorded"?"Confirm and verify recorded code":"Confirm and generate",()=>{
            send(d,"confirm",async()=>{
              requireDesk(b.request===pin.request && b.mode==="operator" &&
                deskJSON(b.supersedes??null)===deskJSON(pin.prior??null) &&
                deskJSON(b.decisions)===deskJSON(pin.answers) && !b.questions.length &&
                await deskHash(deskJSON(b)+"\n")===d.digest);
              pin.digest=d.digest;
              return {digest:d.digest};
            });
          },true)));
      }
    }
    function saveFile(name,type,text){
      const url=URL.createObjectURL(new Blob([text],{type}));
      const a=el("a");a.href=url;a.download=name;a.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    }
    function showWork(d){
      if(d.plan){
        const tasks=el("ol");
        for(const task of d.plan.tasks){
          const row=el("li");
          row.append(el("strong",task.title),el("p",task.id+" · "+
            (task.dependsOn.length?"after "+task.dependsOn.join(", "):"can start independently")),
            expandable("Files",el("pre",task.targetPaths.join("\n"))));
          tasks.append(row);
        }
        box.append(expandable("Implementation plan · "+d.plan.tasks.length+" tasks",tasks));
        list(box,"Impact",d.plan.impact);
      }
      if(!d.record)return;
      const r=d.record,t=r.trace,b=t.binding;
      box.append(el("h3","Test results for this version"));
      facts(box,[["Checks",r.checks.passed+" of "+r.checks.total+" passed"],
        ["Tested commit",b.candidateCommit],["Evidence SHA-256",b.evidenceSha256]]);
      const detail=el("div");
      facts(detail,t.tasks.map(x=>[x.key,x.status]));
      if(r.refusals?.length)list(detail,"Refused attempts",r.refusals);
      if(t.approvals.length)facts(detail,t.approvals.map(x=>[x.role,x.decision]));
      detail.append(el("pre",safeText(b)));
      box.append(expandable("Tasks, reviews and revision details",detail));
      const patch=el("pre",d.patch);patch.id="desk-patch";patch.tabIndex=0;
      const diff=expandable("Exact tested patch",patch);
      diff.open=d.state==="owner-review";
      box.append(diff,actions(
        control("evidence","Download evidence",()=>saveFile("record.json","application/json",safeText(r)+"\n")),
        control("download","Download patch",()=>saveFile("candidate.patch","text/plain",d.patch))),
        el("p","Downloads include your request, answers and code. Check them before sharing.","muted"));
    }
    async function review(d,parent){
      const status=el("p","Checking the patch and signed evidence…");parent.append(status);
      try{
        await verifyDesk(d,pin);
        if(!live()||shown!==d)return;
        status.className="success";
        reviseControls(d,parent);
        if(d.state==="rejected"){
          status.textContent="Signed rejection verified. Nothing was promoted.";
          pin.key=null;
          return;
        }
        if(d.state==="promoted"){
          status.textContent="Both signatures, the tested revision and the isolated smoke result match.";
          pin.key=null;
          return;
        }
        if(d.state==="approved"){
          status.textContent="Both review signatures match the tested revision.";
          parent.append(el("p","Only the disposable Git target will change. The worker will run a smoke test after promotion."),
            actions(control("promote","Promote isolated change",()=>{
              if(confirm("Promote this exact revision to the disposable target and run the smoke test?")){
                send(d,"promote",async()=>{
                  await verifyDesk(d,pin);
                  return {evidence:pin.evidence};
                });
              }
            },true)));
          return;
        }
        status.textContent="The technical signature, confirmed scope, plan and tested patch match.";
        const label=el("label",undefined,"intent"),check=el("input");
        check.type="checkbox";check.id="desk-review-check";
        label.append(check,el("span","I reviewed the exact patch and test results for this revision."));
        function decide(decision){
          if(!check.checked)return;
          send(d,"decide",async()=>{
            await verifyDesk(d,pin);
            requireDesk(check.checked && shown===d && live() && pin.key && $("desk-patch").textContent===d.patch);
            const trace=d.record.trace;
            const bytes=await crypto.subtle.sign("Ed25519",pin.key,deskMessage(trace,"owner",decision));
            const signature=btoa(String.fromCharCode(...new Uint8Array(bytes)));
            pin.approval="signed-demo-v1:"+signature;
            pin.evidence=trace.binding.evidenceSha256;
            return {decision,signature,evidence:pin.evidence};
          });
        }
        const approve=control("approve","Sign owner approval",()=>decide("approve"),true);
        const reject=control("reject","Sign rejection",()=>decide("reject"));
        approve.disabled=reject.disabled=true;
        check.onchange=()=>{approve.disabled=reject.disabled=!check.checked;};
        parent.append(el("p","Approve to allow a separate promotion step, or reject to end the run. Your tab signs only this revision."),
          label,actions(approve,reject));
      }catch{
        status.className="error";
        status.textContent="Evidence verification failed. No decision or promotion can be sent from this tab.";
      }
    }
    function render(d){
      if(shown && shown.id===d.id && shown.state===d.state && shown.revision===d.revision)return;
      const [step,description]=labels[d.state];
      shown=d;box.replaceChildren();problem("");field.oninput=null;
      const steps=$("desk-steps");steps.hidden=step<0;
      steps.replaceChildren(...stages.map((text,i)=>{
        const node=el("li",(i+1)+" · "+text);
        if(i<step)node.className="complete";
        if(i===step)node.setAttribute("aria-current","step");
        return node;
      }));
      const active=d.request && d.state!=="ready";
      const method=d.method==="recorded"?"Recorded rehearsal":d.method==="operator"?"Operator session":"Synthetic test";
      message("desk-status",(active?method+" · ":"")+description,d.state==="failed");
      if(d.state==="ready"){ready(d);return;}
      if(!active)return;
      if(!terminal.includes(d.state) && d.state!=="promoting"){
        box.append(actions(control("stop","Stop workflow",()=>{
          if(confirm("Stop further handoffs? An already dispatched model call, build or check can finish."))send(d,"stop");
        })));
      }
      if(d.state==="superseding")return;
      if(pin?.next && d.iteration===2 && pin.id===d.id && d.request===pin.next.request &&
          d.profile===pin.next.profile && deskJSON(d.history)===deskJSON([pin.next.prior])){
        const {id,ownerKey,technicalKey,method,key}=pin;
        pin={id,ownerKey,technicalKey,method,key,...pin.next,answers:[]};
      }
      const mine=pin && pin.id===d.id && pin.ownerKey===d.ownerKey && pin.technicalKey===d.technicalKey &&
        pin.method===d.method && pin.request===d.request && pin.profile===d.profile;
      if(!mine)box.append(el("p","This tab does not hold the matching signing key. Continue in the original tab. If it closed, stop this run and ask the operator for a new connection.","error"));
      revisionHistory(d);
      box.append(el("h3",d.iteration===2?"Updated request":"Original request"),el("p",d.request,"request"));
      showBrief(d,mine);showWork(d);
      if(mine && ["owner-review","approved","promoted","rejected"].includes(d.state)){
        const gate=el("div",undefined,"note");box.append(gate);void review(d,gate);
      }
      if(terminal.includes(d.state) && pin)pin.key=null;
    }
    window.addEventListener("beforeunload",event=>{
      if(live() && pin?.key && shown?.id===pin.id && !terminal.includes(shown.state)){
        event.preventDefault();event.returnValue=true;
      }
    });
    $("desk-open").hidden=false;
    $("desk-open").onclick=()=>{
      panel.hidden=false;panel.focus();
      if(!busy)void refresh();
    };
    window.addEventListener("pagehide",()=>{
      clearTimeout(timer);serial++;pin=null;shown=null;panel.hidden=true;box.replaceChildren();
    });
  }

  let sourceCaps=null, sourceBusy=false;
  async function setupSource(){
    try{
      sourceCaps=await api("/api/source",{action:"capabilities"});
      if(invalidated)return;
      $("source-entry").hidden=false;
      if(sourceCaps.desk===true)setupDesk();
      $("source-help").textContent=(sourceCaps.modelAvailable?
        "Code changes use a local model. It receives the request, answers and sample project. ":
        "Code changes start with guided questions. Local AI is offline. ")+
        "The password example uses recorded code. "+(sourceCaps.engineAvailable?
        "The worker verifies confirmed changes in isolation.":"You can inspect the plan here. The execution worker is offline.");
      if(sourceCaps.desk===true)$("source-help").textContent=
        "For a code change, plan here or connect to an operator. The password example uses saved code.";
    }catch{message("proposal-status","Source planning is unavailable in this session.",true);}
  }
  function startSource(sample){
    if(!sourceCaps||sourceBusy)return;
    const field=$("proposal-text");
    if(!sample&&!field.value.trim()){field.focus();field.reportValidity();return;}
    const request=sample?sourceCaps.example:field.value.trim();
    if(request.length>2000){message("proposal-status","Keep a source request within 2,000 characters.",true);return;}
    sourceRequest({action:"interpret",request,mode:sample?"example":sourceCaps.modelAvailable?"local":"guidance"});
  }
  async function openSourceRun(id){
    const ticket=beginSelection();
    try{
      const record=await api("/api/workspace/"+id);
      if(invalidated||ticket!==selection)return;
      $("recordings").open=true;$("replays").open=true;
      show(record);$("execution").scrollIntoView();
    }catch(e){message("source-status",e.message,true);}
    finally{if(ticket===selection)pendingSelection=false;}
  }
  async function sourceRequest(data){
    if(sourceBusy||invalidated||restoring)return;
    sourceBusy=true;
    const panel=$("source-review"),detail=$("source-detail");
    panel.hidden=false;detail.inert=true;panel.setAttribute("aria-busy","true");
    message("source-status",data.action==="confirm"?"Preparing the confirmed plan…":"Checking the request…");
    panel.focus();
    try{
      const draft=await api("/api/source",data);
      if(invalidated)return;
      detail.replaceChildren();renderSource(draft);
      if(data.action==="revise"&&current?.id===data.id)await refresh();
      if(data.action!=="read")await history();
    }catch(e){message("source-status",e.message,true);}
    finally{sourceBusy=false;detail.inert=false;panel.removeAttribute("aria-busy");}
  }
  function renderSource(draft){
    const box=$("source-detail"),b=draft.brief;
    const token={id:draft.id,revision:draft.revision,digest:draft.digest};
    const saved=b.mode==="example",local=b.mode==="local";
    const method=saved?"Recorded example · no AI request":local?"Local AI · "+b.model:"Guided questions · no AI request";
    message("source-status",method+" · revision "+draft.revision);
    $("source-heading").textContent=draft.state==="clarifying"?"Clarify before implementation":
      draft.plan?"Source plan and verification":"Review the interpreted request";
    box.append(el("h3",b.request));
    if(b.summary!==b.request)box.append(el("p",b.summary));
    if(b.decisions.length)facts(box,b.decisions.map(d=>[d.question,d.answer]));
    if(draft.state==="superseded"){
      box.append(el("p","This scope has been replaced. Its decisions cannot authorize another change."));return;
    }
    if(draft.state==="clarifying"){
      const form=el("form");
      form.append(el("p","Answer each open question. Describe policies only. Never enter a password or private information."));
      const fields=b.questions.map(q=>{
        const label=el("label",q.question),input=el(q.choices.length?"select":"textarea");
        if(q.choices.length){
          input.append(new Option("Choose an answer",""));
          for(const choice of q.choices)input.append(new Option(choice,choice));
        }else{input.maxLength=400;input.rows=2;}
        input.required=true;label.append(input);form.append(label);return input;
      });
      const next=el("button",local?"Send answers to local AI":"Review answers");next.type="submit";
      form.append(next);
      form.onsubmit=event=>{
        event.preventDefault();
        if(fields.some(f=>!f.value.trim())){message("source-status","Complete every answer before continuing.",true);return;}
        sourceRequest({...token,action:"answer",answers:fields.map(f=>f.value.trim())});
      };
      box.append(form);
    }else if(draft.state==="needs-contract"){
      box.append(el("p","Those decisions require different acceptance tests. Implementation is paused. The recorded password example covers optional protection, hidden destinations, one redirect and five attempts per minute."));
    }else if(draft.state==="needs-model"){
      box.append(el("p","The answers are saved. A local model must interpret this request before implementation. You can explore the recorded example separately."),
        button("Start the recorded password example",()=>startSource(true)));
    }else if(draft.state==="submission-pending"){
      box.append(el("p","The worker did not confirm submission. Check the run history before retrying."));
    }else{
      list(box,"Requested outcomes",b.criteria);
      if(b.contract)box.append(el("h3","Acceptance checks"),el("pre",b.contract));
      if(draft.state==="awaiting-confirmation"){
        box.append(el("p","Confirm only if these decisions describe what you want. "+(draft.engineAvailable?
          "The worker will run tests and stop for separate simulated reviews.":"Only a plan will be available on this host.")),
          button(saved?"Confirm and load recorded plan":"Confirm and generate with local AI",()=>sourceRequest({...token,action:"confirm"})));
      }
    }
    if(draft.plan){
      list(box,"Impact",draft.plan.impact);
      const tasks=el("ol");
      for(const t of draft.plan.tasks){
        const item=el("li");
        item.append(el("strong",t.title),el("p",t.id+" · "+(t.dependsOn.length?"after "+t.dependsOn.join(", "):"can start independently")),
          expandable("Files",el("pre",t.targetPaths.join("\n"))));
        tasks.append(item);
      }
      box.append(el("h3","Implementation tasks"),tasks);
      if(draft.run)box.append(button("Inspect execution and review gates",()=>openSourceRun(draft.id)));
      else box.append(el("p","Plan only. No verification, approval or promotion has run."));
    }
    const edit=el("textarea");edit.rows=3;edit.maxLength=2000;edit.value=b.request;
    const changes=el("div"),label=el("label","Revised request");
    label.append(edit);changes.append(label,el("p","Revising retires this submission and its decisions. You will be asked to confirm the new scope."),
      button("Revise request or answers",()=>{
        if(!edit.value.trim())return;
        const request=edit.value.trim();
        if(saved&&request!==b.request){
          message("source-status","The recorded example has fixed wording. Use Plan a code change for a different request.",true);return;
        }
        sourceRequest({...token,action:"revise",mode:b.mode,request});
      }));
    box.append(expandable("Change this scope",changes));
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
    $("tour-source").onclick=async()=>{
      const panel=$("tour-source-results");
      panel.textContent="Reading recorded checks…";
      try{
        const records=await api("/api/evidence/source");
        panel.replaceChildren(el("p","The first run used fresh model output. The two earlier runs used recorded or simulated proposals and simulated decisions. Viewing results never calls a model or changes a link."));
        for(const record of records){
          const area=el("div");
          area.append(el("h3",record.request),el("p",record.method));
          if(record.criteria){
            const list=el("ol");
            for(const criterion of record.criteria)list.append(el("li",criterion));
            area.append(el("p",record.scope),expandable("Acceptance criteria",list));
            area.append(el("p","Outcome · "+record.trace.state.replaceAll("_"," ").toLowerCase()));
            for(const note of record.limitations)area.append(el("p",note));
          }
          facts(area,record.answers);
          runSummary(area,record.trace);
          const steps=el("ol");
          for(const t of record.trace.tasks){
            const row=el("li");
            row.append(el("strong",t.key),document.createTextNode(" · "+t.status+(t.dependsOn.length?" · after "+t.dependsOn.join(", "):"")));
            steps.append(row);
          }
          area.append(expandable("Task dependencies",steps),expandable("Evidence and decision bindings",el("pre",safeText(record.trace.binding))));
          panel.append(area);
        }
      }catch{panel.textContent="Recorded source checks unavailable on this build.";}
    };
    $("tour-revision").onclick=async()=>{
      $("recordings").open=true;$("replays").open=true;
      await exploreRevision();$("replan-demo").scrollIntoView();
    };
    $("tour-runs").onclick=()=>{
      $("recordings").open=true;$("shared-evidence").click();$("shared-runs").scrollIntoView();
    };
    $("source-start").onclick=()=>startSource(false);
    $("source-example").onclick=()=>startSource(true);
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
      if(!editing&&account?.role==="admin"&&/\b(?:passwords?|passphrases?|passcodes?)\b/i.test($("proposal-text").value)){
        if(!sourceCaps){message("proposal-status","Source planning is unavailable. Try again when the workspace is ready.",true);return;}
        startSource(false);return;
      }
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
      $("view-history").hidden=false;$("test-history").append(panel);void ruleHistory();
    }
    if(protectedPage)document.querySelector("main").hidden=false;
    if($("intake")){
      try{
        if(sessionStorage.getItem("workspace.restored")===pageSession.id)
          message("restore-status","Launch state restored. Your previous proposals and runs were archived.");
        sessionStorage.removeItem("workspace.restored");
      }catch{}
      loadProposals();
      if(account?.role==="admin")void setupSource();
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
