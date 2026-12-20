const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;};
let user=null, monitors=[], authMode="login", config={}, editing=null, busy=false, refreshing=false, viewGeneration=0;
const percent=v=>v==null?"—":v.toFixed(1)+"%";
const duration=v=>v==null?"—":v+" ms";
const date=v=>new Date(v*1000).toLocaleString();
const feedback=t=>$("feedback").textContent=t;
async function api(path,options={}){
  const res=await fetch("/api"+path,{...options,headers:{"Content-Type":"application/json","X-PulseWatch-Request":"1"}});
  const data=await res.json();
  if(!res.ok){const err=new Error(typeof data.detail==="string"?data.detail:"Request failed ("+res.status+")");err.status=res.status;throw err;}
  return data;
}
function button(text,cls,onClick){const b=el("button",text,cls);b.onclick=onClick;return b;}
function authScreen(){
  viewGeneration++; user=null;monitors=[];$("authView").hidden=false;$("dashboard").hidden=true;$("accountButton").hidden=true;$("logout").hidden=true;
  document.querySelectorAll("dialog[open]").forEach(d=>d.close());
}
function setMode(mode){
  authMode=mode;const reg=mode==="register";
  $("authTitle").textContent=reg?"Create your account":"Welcome back";
  $("authCaption").textContent=reg?"Start monitoring your first endpoint.":"Sign in to your monitoring dashboard.";
  $("authSubmit").textContent=reg?"Create account":"Sign in";
  $("authSwitchRow").firstChild.textContent=reg?"Already registered? ":"New here? ";
  $("authSwitch").textContent=reg?"Sign in":"Create account";
  $("inviteLabel").hidden=!(reg&&config.invite_required);
  $("authForm").elements.registration_key.required=reg&&config.invite_required;
  $("authForm").elements.password.autocomplete=reg?"new-password":"current-password";
  $("authError").textContent="";
}
function dashboard(account){
  user=account;viewGeneration++;$("authView").hidden=true;$("dashboard").hidden=false;
  $("accountButton").hidden=false;$("logout").hidden=false;updateAccount();refresh();
}
function updateAccount(){
  $("verifyBanner").hidden=user.verified&&user.smtp_configured;
  $("verifyMessage").textContent=!user.smtp_configured?"SMTP is not configured on this server.": "Verify your email address before receiving alerts.";
  $("accountEmail").textContent=user.email;
  $("emailStatus").textContent=!user.smtp_configured?"SMTP is not configured. Set the server's SMTP environment variables and restart.":user.verified?"Verified · ready to receive alerts.":"Verify your address to receive outage and recovery alerts.";
  $("verificationControls").hidden=user.verified||!user.smtp_configured;
}
function render(items,events){
  monitors=items;$("total").textContent=items.length;$("up").textContent=items.filter(x=>x.latest?.ok).length;$("down").textContent=items.filter(x=>x.latest&&!x.latest.ok).length;
  const observed=items.filter(x=>x.uptime!=null);$("uptime").textContent=percent(observed.length?observed.reduce((s,x)=>s+x.uptime,0)/observed.length:null);
  const list=$("monitors");list.replaceChildren();
  if(!items.length){
    const empty=el("div",undefined,"empty");empty.append(el("h3","No endpoints yet"),el("p","Add your first public API to begin monitoring.","muted"),button("+ Add monitor","wide",()=>openMonitor()));list.append(empty);
  }
  for(const m of items){
    const row=el("article",undefined,"monitor"),info=el("div");
    info.append(el("div",m.name,"name"),el("p",m.url,"url"),el("p","Every "+m.interval_seconds+"s · Alerts "+(m.alerts_enabled?"on":"off"),"url"));
    const status=el("div"),last=m.latest;
    status.append(el("span",last?(last.ok?"Operational":"Offline"):"Pending","pill "+(last?(last.ok?"up":"down"):"")),el("div",last?(last.status_code?"HTTP "+last.status_code:last.error||"Failed"):"Awaiting first check","small muted"));
    const hist=el("div");hist.append(el("div",percent(m.uptime)+" uptime","small"),el("div",duration(m.avg_latency)+" avg. latency","small muted"));
    const timeline=el("div",undefined,"timeline");
    for(let i=0;i<48;i++){
      const c=m.history[i-(48-m.history.length)],t=el("span",undefined,"tick "+(c?(c.ok?"up":"down"):""));
      t.title=c?date(c.checked_at)+" · "+(c.ok?"OK":c.error)+" · "+duration(c.latency_ms):"No check";timeline.append(t);
    }
    hist.append(timeline,el("div",m.check_count+" checks","small muted"));
    const actions=el("div",undefined,"actions");
    actions.append(button("Graph","secondary",()=>openChart(m.id)),button("Check","secondary",()=>act(async()=>{feedback("Checking "+m.name+"…");await api("/monitors/"+m.id+"/check",{method:"POST"});feedback("Check completed.");})),button("Edit","secondary",()=>openMonitor(m)),button("Delete","danger",()=>{if(confirm("Delete "+m.name+" and its history?"))act(async()=>{await api("/monitors/"+m.id,{method:"DELETE"});feedback("Monitor deleted.");});}));
    row.append(info,status,hist,actions);list.append(row);
  }
  const alerts=$("alerts");alerts.replaceChildren();
  if(!events.length){const empty=el("div",undefined,"empty");empty.append(el("h3","No alert events"),el("p","Outages and recoveries appear here.","small muted"));alerts.append(empty);}
  for(const a of events.slice(0,20)){
    const event=el("article",undefined,"event"),head=el("div",undefined,"event-head");
    head.append(el("h3",a.kind==="outage"?"Outage":"Recovery",a.kind==="outage"?"red":"green"),el("span",a.status,"pill "+(a.status==="sent"?"up":a.status==="failed"?"down":"")));
    event.append(head,el("p",a.message,"small"),el("p",date(a.created_at),"small muted"));
    if(a.detail)event.append(el("p",a.detail,"small muted"));alerts.append(event);
  }
}
async function refresh(){
  if(!user||refreshing)return;refreshing=true;const generation=viewGeneration;
  try{const [items,events]=await Promise.all([api("/monitors"),api("/alerts")]);if(generation===viewGeneration&&user){render(items,events);$("refresh").textContent="Updated "+new Date().toLocaleTimeString();}}
  catch(e){if(generation!==viewGeneration)return;if(e.status===401)authScreen();else{$("refresh").textContent="Unable to refresh";feedback(e.message);}}
  finally{refreshing=false;}
}
async function act(fn){if(busy)return;busy=true;try{await fn();await refresh();}catch(e){if(e.status===401)authScreen();feedback(e.message);}finally{busy=false;}}
async function openMonitor(m=null){
  editing=m?.id??null;const f=$("monitorForm");f.reset();$("monitorError").textContent="";
  $("monitorTitle").textContent=m?"Edit monitor":"Add monitor";$("monitorSubmit").textContent=m?"Save changes":"Create monitor";
  if(m){f.elements.name.value=m.name;f.elements.url.value=m.url;f.elements.interval_seconds.value=m.interval_seconds;f.elements.alerts_enabled.checked=!!m.alerts_enabled;}
  $("allowedHosts").textContent="Loading approved hosts…";$("monitorDialog").showModal();
  try{$("allowedHosts").textContent="Approved hosts: "+(await api("/allowed-hosts")).hosts.join(", ");}catch(e){$("allowedHosts").textContent=e.message;}
}
const svgNS="http://www.w3.org/2000/svg";
function svgNode(tag,attrs={},text){const n=document.createElementNS(svgNS,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(text!==undefined)n.textContent=text;return n;}
function openChart(mid){
  const m=monitors.find(x=>x.id===mid);if(!m)return;
  $("chartTitle").textContent=m.name+" · Response time";$("chartSubtitle").textContent=m.url;
  const c=$("chart"),stats=$("chartStats");c.replaceChildren();stats.replaceChildren();
  const history=m.history,success=history.filter(x=>x.ok),values=success.map(x=>x.latency_ms);
  for(const [label,value] of [["Avg. successful latency",duration(m.avg_latency)],["Latest latency",duration(m.latest?.latency_ms)],["Uptime",percent(m.uptime)]]){
    const item=el("div",undefined,"stat");item.append(el("p",label),el("strong",value));stats.append(item);
  }
  if(!history.length)c.append(el("div","No checks yet. Check the endpoint to generate a graph.","chart-empty"));
  else{
    const w=660,h=248,left=58,right=18,top=16,bottom=40,plotW=w-left-right,plotH=h-top-bottom;
    const ceiling=Math.max(100,Math.ceil(Math.max(...history.map(x=>x.latency_ms))/100)*100);
    const x=i=>history.length===1?left+plotW/2:left+i*plotW/(history.length-1),y=v=>top+plotH-v/ceiling*plotH;
    const chart=svgNode("svg",{viewBox:"0 0 "+w+" "+h,role:"img","aria-label":"Response time in milliseconds for "+history.length+" recent checks"});
    for(let i=0;i<=4;i++){const value=Math.round(ceiling*i/4),yy=y(value);chart.append(svgNode("line",{x1:left,y1:yy,x2:w-right,y2:yy,stroke:"#28394d","stroke-dasharray":"4 4"}),svgNode("text",{x:left-8,y:yy+4,fill:"#96a6ba","font-size":11,"text-anchor":"end"},value+" ms"));}
    chart.append(svgNode("polyline",{points:history.map((v,i)=>x(i)+","+y(v.latency_ms)).join(" "),fill:"none",stroke:"#80e1bd","stroke-width":2.5,"stroke-linejoin":"round"}));
    history.forEach((v,i)=>{const point=svgNode("circle",{cx:x(i),cy:y(v.latency_ms),r:history.length>20?3:5,fill:v.ok?"#80e1bd":"#ff9295",stroke:"#131e2c","stroke-width":1});point.append(svgNode("title",{},date(v.checked_at)+" · "+duration(v.latency_ms)+" · "+(v.ok?"Success":"Failed")));chart.append(point);});
    chart.append(svgNode("text",{x:left,y:h-12,fill:"#96a6ba","font-size":11},new Date(history[0].checked_at*1000).toLocaleTimeString()),svgNode("text",{x:w-right,y:h-12,fill:"#96a6ba","font-size":11,"text-anchor":"end"},new Date(history[history.length-1].checked_at*1000).toLocaleTimeString()));
    c.append(chart);
  }
  $("chartDialog").showModal();
}
$("authSwitch").onclick=()=>setMode(authMode==="login"?"register":"login");
$("authForm").onsubmit=async e=>{
  e.preventDefault();if(busy)return;busy=true;$("authError").textContent="";$("authSubmit").disabled=true;
  try{const data=Object.fromEntries(new FormData(e.currentTarget));const account=await api("/auth/"+authMode,{method:"POST",body:JSON.stringify(data)});e.target.reset();dashboard(account);}
  catch(err){$("authError").textContent=err.message;}finally{busy=false;$("authSubmit").disabled=false;}
};
$("logout").onclick=()=>act(async()=>{await api("/auth/logout",{method:"POST"});authScreen();feedback("");});
$("addButton").onclick=()=>openMonitor();
$("accountButton").onclick=$("verifyButton").onclick=()=>{updateAccount();$("accountFeedback").textContent="";$("accountDialog").showModal();};
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>$(b.dataset.close).close());
$("monitorForm").onsubmit=async e=>{
  e.preventDefault();if(busy)return;busy=true;$("monitorError").textContent="";$("monitorSubmit").disabled=true;
  const f=e.currentTarget,data=Object.fromEntries(new FormData(f));data.interval_seconds=Number(data.interval_seconds);data.alerts_enabled=f.elements.alerts_enabled.checked;
  if(editing!=null&&data.url!==monitors.find(x=>x.id===editing)?.url&&!confirm("Changing the URL clears this monitor's old history. Continue?")){busy=false;$("monitorSubmit").disabled=false;return;}
  try{await api("/monitors"+(editing==null?"":"/"+editing),{method:editing==null?"POST":"PUT",body:JSON.stringify(data)});$("monitorDialog").close();feedback(editing==null?"Monitor created.":"Monitor updated.");await refresh();}
  catch(err){$("monitorError").textContent=err.message;}finally{busy=false;$("monitorSubmit").disabled=false;}
};
$("sendCode").onclick=async()=>{const b=$("sendCode");b.disabled=true;$("accountFeedback").textContent="Sending…";try{await api("/auth/send-verification",{method:"POST"});$("accountFeedback").textContent="Check your inbox for a verification code.";}catch(e){$("accountFeedback").textContent=e.message;}finally{b.disabled=false;}};
$("verifyForm").onsubmit=async e=>{e.preventDefault();try{await api("/auth/verify",{method:"POST",body:JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)))});user=await api("/auth/me");updateAccount();$("accountFeedback").textContent="Email verified. Future status changes can trigger email alerts.";}catch(err){$("accountFeedback").textContent=err.message;}};
(async()=>{try{config=await api("/config");$("authSwitchRow").hidden=!config.registration_open;setMode("login");dashboard(await api("/auth/me"));}catch(e){if(e.status!==401)feedback(e.message);authScreen();}})();
setInterval(()=>{if(!busy)refresh();},5000);
