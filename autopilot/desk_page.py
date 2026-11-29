"""Страница окна настроек на компьютере (WebView2, settings_window.py). Данные — desk.py через remote.py.

Все разделы строятся один раз при загрузке (окно загружается спрятанным, сразу после запуска
программы), переключение разделов — только показ готового блока. Поэтому окно открывается сразу целиком.
"""
from __future__ import annotations

from .remote_page import COLORS


def page_html() -> str:
    css_vars = "".join(f"--{k}:{v};" for k, v in COLORS.items())
    return _PAGE.replace("/*VARS*/", css_vars)


_PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<title>Автопилот ETS2 — настройки</title>
<style>
:root{/*VARS*/--line:rgba(238,241,244,.08);--line2:rgba(238,241,244,.14);--sideW:232px;
  --ease:cubic-bezier(.2,.7,.2,1)}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--panel);color:var(--fg);overflow:hidden;
  font:14px/1.4 "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;-webkit-user-select:none;user-select:none}
button{font:inherit;color:inherit;border:0;background:none;padding:0;cursor:pointer}
button:focus-visible,input:focus-visible{outline:2px solid var(--green);outline-offset:2px}
::-webkit-scrollbar{width:12px}::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--track);border:4px solid var(--panel);border-radius:8px}
::-webkit-scrollbar-thumb:hover{background:#3a4450}
#app{display:flex;flex-direction:column;height:100%}
header,footer,#warn{flex:none}

/* шапка */
header{height:64px;display:flex;align-items:center;gap:12px;padding:0 24px;border-bottom:1px solid var(--line)}
.mark{width:4px;height:32px;border-radius:2px;background:var(--dim);transition:background-color .2s var(--ease)}
.brand .a{font-size:12px;color:var(--dim)}
.brand .b{font-size:18px;font-weight:500;line-height:1.2}
.chips{margin-left:auto;display:flex;gap:8px}
.chip{display:inline-flex;align-items:center;gap:8px;height:28px;padding:0 12px;border-radius:14px;
  border:1px solid var(--line);font-size:12px;color:var(--dim);white-space:nowrap}
.chip i{width:8px;height:8px;border-radius:4px;background:var(--faint)}
.chip b{font-weight:500;color:var(--fg)}
#warn{display:none;padding:8px 24px;background:var(--warnbg);color:var(--orange);font-size:13px;
  border-bottom:1px solid var(--line)}

/* разделы */
main{flex:1;display:grid;grid-template-columns:var(--sideW) minmax(0,1fr);min-height:0}
nav{background:var(--side);border-right:1px solid var(--line);padding:12px;display:flex;flex-direction:column;gap:4px}
nav button{display:block;width:100%;text-align:left;padding:8px 12px 8px 16px;border-radius:8px;position:relative;
  transition:background-color .15s var(--ease)}
nav button .t{font-size:14px;font-weight:500;color:var(--dim)}
nav button .s{font-size:12px;color:var(--faint)}
nav button:hover{background:#161b22}
nav button:focus-visible{outline:none;box-shadow:inset 0 0 0 1px var(--line2)}
nav button:hover .t{color:var(--fg)}
nav button.on{background:var(--card);box-shadow:inset 0 0 0 1px var(--line)}
nav button.on::before{content:"";position:absolute;left:6px;top:14px;bottom:14px;width:3px;border-radius:2px;
  background:var(--green)}
nav button.on .t{color:var(--fg)}nav button.on .s{color:var(--dim)}
nav .foot{margin-top:auto;padding:12px;font-size:12px;color:var(--faint)}
#content{overflow-y:auto;min-height:0}
.sec{display:none;padding:24px 32px 32px;max-width:880px}
.sec.on{display:block}
.head{display:flex;align-items:flex-start;gap:16px;margin-bottom:8px}
.head .tx{flex:1;min-width:0}
.head h1{margin:0;font-size:20px;font-weight:500;line-height:1.3}
.head p{margin:4px 0 0;font-size:13px;color:var(--dim);max-width:560px}
.ct{margin:24px 4px 8px;font-size:13px;font-weight:500;color:var(--dim)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:4px 20px}
.card.first{margin-top:16px}
.row{display:flex;align-items:center;gap:16px;min-height:56px;padding:12px 0}
.row+.row{border-top:1px solid var(--line)}
.row>.tx{flex:1;min-width:0}
.row .t{font-size:14px}
.row .h{font-size:12px;color:var(--dim);margin-top:2px;max-width:520px}
.row .w{font-size:12px;color:var(--orange);margin-top:4px}
.row .ctls{display:flex;align-items:center;gap:12px;flex:none}
.row.stack{flex-wrap:wrap}
.row.stack .ctls{width:100%;justify-content:flex-end}
.note{font-size:13px;color:var(--dim);padding:16px 0}
.info{font-size:13px;color:var(--dim);padding:12px 0}
.info.accent{color:var(--blue)}
.row+.info,.info+.row,.row+.note,.note+.row,.row+pre,pre+.row{border-top:1px solid var(--line)}
pre.out{margin:0 0 16px;white-space:pre-wrap;font:12px/1.5 Consolas,ui-monospace,monospace;color:var(--fg);
  background:var(--side);border:1px solid var(--line);border-radius:8px;padding:12px;min-height:112px;
  -webkit-user-select:text;user-select:text}

/* элементы */
.sw{width:40px;height:24px;border-radius:12px;background:var(--track);position:relative;flex:none;
  transition:background-color .15s var(--ease)}
.sw::after{content:"";position:absolute;top:4px;left:4px;width:16px;height:16px;border-radius:8px;background:var(--dim);
  transition:transform .15s var(--ease),background-color .15s var(--ease)}
.sw.on{background:var(--green)}.sw.on::after{transform:translateX(16px);background:var(--fg)}
.seg{display:inline-flex;gap:2px;padding:2px;border-radius:10px;background:var(--side);border:1px solid var(--line)}
.seg button{height:28px;min-width:40px;padding:0 12px;border-radius:8px;font-size:13px;color:var(--dim);
  transition:background-color .15s var(--ease),color .15s var(--ease)}
.seg button:hover{color:var(--fg)}
.seg button.on{background:var(--greendark);color:var(--fg);box-shadow:inset 0 0 0 1px var(--green)}
.sl{display:flex;align-items:center;gap:12px}
.sl input{width:200px;height:24px;margin:0;background:none;-webkit-appearance:none;appearance:none;cursor:pointer}
.sl input::-webkit-slider-runnable-track{height:4px;border-radius:2px;
  background:linear-gradient(90deg,var(--green) var(--p,0%),var(--track) var(--p,0%))}
.sl input::-webkit-slider-thumb{-webkit-appearance:none;width:16px;height:16px;border-radius:8px;background:var(--fg);
  margin-top:-6px;border:0}
.sl output{width:72px;font-size:13px;font-weight:500;font-variant-numeric:tabular-nums}
.btn{height:32px;padding:0 16px;border-radius:8px;background:var(--cardhi);box-shadow:inset 0 0 0 1px var(--line2);
  font-size:13px;font-weight:500;white-space:nowrap;transition:background-color .15s var(--ease)}
.btn:hover{background:#2c3542}
.btn:active{transform:scale(.98)}
.btn.accent{background:var(--greendark);box-shadow:inset 0 0 0 1px var(--green)}
.btn.accent:hover{background:#237a4b}
.btn.danger{background:transparent;color:var(--pillfg);box-shadow:inset 0 0 0 1px #5b2a2e}
.btn.danger:hover{background:var(--pillbg)}
.btn.ghost{background:transparent;color:var(--dim);box-shadow:inset 0 0 0 1px var(--line2)}
.btn.ghost:hover{color:var(--fg)}
.key{min-width:120px;height:32px;padding:0 12px;border-radius:8px;background:var(--cardhi);
  box-shadow:inset 0 0 0 1px var(--line2),inset 0 -2px 0 rgba(0,0,0,.35);font-size:13px;font-weight:500;
  font-variant-numeric:tabular-nums;transition:background-color .15s var(--ease)}
.key:hover{background:#2c3542}
.key.empty{background:var(--side);color:var(--faint);font-weight:400}
.key.busy{color:var(--orange);box-shadow:inset 0 0 0 1px #6b4a1f,inset 0 -2px 0 rgba(0,0,0,.35)}
.key.cap{background:var(--green);color:var(--panel);box-shadow:none}
.val{font-size:13px;color:var(--dim);font-variant-numeric:tabular-nums}
.corner{position:relative;width:168px;height:92px;border-radius:10px;background:var(--side);border:1px solid var(--line)}
.corner button{position:absolute;height:12px;border-radius:4px;background:var(--track)}
.corner button:hover{background:#3a4450}
.corner button.on{background:var(--green)}
.corner span{position:absolute;inset:0;display:grid;place-items:center;font-size:12px;color:var(--dim);pointer-events:none}

/* телефон */
.phone{display:grid;grid-template-columns:auto minmax(0,1fr);gap:20px;padding:16px 0;border-top:1px solid var(--line)}
.phone img{width:168px;height:168px;border-radius:8px;display:block;image-rendering:pixelated}
.phone ol{margin:4px 0 12px;padding-left:20px;font-size:13px;color:var(--dim)}
.phone ol li+li{margin-top:2px}
.phone .t{font-size:14px}
.link{display:block;width:100%;height:32px;padding:0 12px;border-radius:8px;background:var(--side);
  border:1px solid var(--line);color:var(--fg);font:12px Consolas,ui-monospace,monospace;-webkit-user-select:text;user-select:text}
.phone .btns{display:flex;gap:8px;margin-top:12px}
.st{font-size:13px;padding:12px 0 4px}
.st.ok{color:var(--green)}.st.warn{color:var(--orange)}.st.bad{color:var(--red)}.st.dim{color:var(--dim)}
.st.faint{color:var(--faint)}
.st+.st{padding-top:0;padding-bottom:12px}

/* подвал */
footer{height:40px;display:flex;align-items:center;gap:16px;padding:0 24px;border-top:1px solid var(--line);font-size:12px}
#note{color:var(--orange);flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
footer .k{color:var(--faint)}
#lost{display:none;position:fixed;left:50%;top:76px;transform:translateX(-50%);padding:8px 16px;border-radius:8px;
  background:var(--warnbg);color:var(--orange);font-size:13px;box-shadow:inset 0 0 0 1px #5a3d16}
</style>
</head>
<body>
<div id="app">
  <header>
    <span class="mark" id="mark"></span>
    <div class="brand"><div class="a">Автопилот ETS2</div><div class="b">Настройки</div></div>
    <div class="chips" id="chips"></div>
  </header>
  <div id="warn">Автопилот включён — пока открыто меню, игра его не слушает. Закрой меню.</div>
  <main>
    <nav id="nav"><div class="foot">Настройки применяются сразу и сохраняются сами.</div></nav>
    <div id="content"></div>
  </main>
  <footer><span id="note"></span><span class="k" id="keyhint">Insert или Esc — закрыть</span></footer>
</div>
<div id="lost">Нет связи с программой автопилота</div>
<script>
"use strict";
const $=s=>document.querySelector(s);
const el=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e};
let schema=null,S=null,fails=0,pend={},ctl={},painters=[],capLocal="",lastNote="",noteT=0;
const MODE_COL={full:"var(--green)",steer:"var(--blue)",off:"var(--dim)"};
const MODE_RU={full:"полный",steer:"только руль",off:"выкл"};

function note(t){if(t){lastNote=t;noteT=Date.now()}}
async function post(url,body){
  try{const r=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),
      cache:"no-store"});const j=await r.json();if(j.msg)note(j.msg);return j}
  catch(e){note("нет связи с программой");return {ok:false}}}
const act=(a,arg)=>post("api/do",{action:a,arg});
const set=(id,value)=>post("api/set",{id,value});
function hold(id,v){pend[id]={v,until:Date.now()+2500}}
function val(id){const p=pend[id],sv=S&&S.values?S.values[id]:undefined;
  if(p){if(Date.now()>p.until||sv===p.v)delete pend[id];else return p.v}return sv}
function fmt(c,v){if(v==null||isNaN(v))return "—";
  if(c.pct)return Math.round(v*100)+"%";
  return (c.pre||"")+Number(v).toFixed(c.dec||0).replace(".",",")+(c.suf||"")}

// ---- элементы
function mkSwitch(id,label){const w=el("button","sw");w.setAttribute("role","switch");w.setAttribute("aria-label",label);
  w.onclick=()=>{const v=!val(id);hold(id,v);paint();set(id,v)};
  painters.push(()=>{const on=!!val(id);w.classList.toggle("on",on);w.setAttribute("aria-checked",on)});return w}
function mkSeg(c,opts){const w=el("div","seg");
  const fill=list=>{w.textContent="";list.forEach(([v,lab])=>{const b=el("button","",lab);b._v=v;
    b.onclick=()=>{hold(c.id,v);paint();set(c.id,v)};w.append(b)})};
  fill(opts||c.options);w.refill=fill;
  painters.push(()=>{const cur=val(c.id);for(const b of w.children)b.classList.toggle("on",b._v===cur)});return w}
function mkSlider(c){const w=el("div","sl"),inp=el("input"),out=el("output");inp.type="range";
  inp.min=c.lo;inp.max=c.hi;inp.step=c.step;inp.setAttribute("aria-label",c.title);w.append(inp,out);
  const show=v=>{inp.style.setProperty("--p",((v-c.lo)/(c.hi-c.lo)*100)+"%");out.textContent=fmt(c,v)};
  inp.oninput=()=>{w.drag=true;show(+inp.value)};
  inp.onchange=()=>{w.drag=false;const v=+inp.value;hold(c.id,v);set(c.id,v)};
  painters.push(()=>{if(w.drag)return;const v=val(c.id);if(v==null)return;inp.value=v;show(+v)});return w}
function mkCorner(c){const w=el("div","corner"),W=168,H=92,bw=34,bh=12,m=8,cw=60;
  const spots={"лево-верх":[m,m,bw],"верх-центр":[(W-cw)/2,m,cw],"право-верх":[W-m-bw,m,bw],
    "лево-низ":[m,H-m-bh,bw],"право-низ":[W-m-bw,H-m-bh,bw]};
  const names=Object.fromEntries(c.options);const lab=el("span");
  for(const k in spots){const [x,y,ww]=spots[k];const b=el("button");b._v=k;b.title=names[k];
    Object.assign(b.style,{left:x+"px",top:y+"px",width:ww+"px"});b.onclick=()=>{hold(c.id,k);paint();set(c.id,k)};w.append(b)}
  w.append(lab);
  painters.push(()=>{const cur=val(c.id);for(const b of w.querySelectorAll("button"))b.classList.toggle("on",b._v===cur);
    lab.textContent=names[cur]||cur||""});return w}
function mkKey(key){const b=el("button","key");b.onclick=()=>{capLocal=key;paint();act("capture",key)};
  b.oncontextmenu=e=>{e.preventDefault();act("unbind",key)};
  b.onmouseenter=()=>{const k=S&&S.keys&&S.keys[key];if(k&&k.busy)note("в игре на "+k.label+" тоже есть действие: "+k.busy)};
  painters.push(()=>{const k=(S&&S.keys&&S.keys[key])||{};const cap=S&&(S.capture===key||capLocal===key);
    b.className="key"+(cap?" cap":!k.label?" empty":k.busy?" busy":"");
    b.textContent=cap?"нажми клавишу":!k.label?"назначить":k.busy?k.label+"  !":k.label});return b}

function rowFor(title,hint){const r=el("div","row"),tx=el("div","tx");tx.append(el("div","t",title));
  if(hint)tx.append(el("div","h",hint));const c=el("div","ctls");r.append(tx,c);return [r,c,tx]}

function item(it,card){
  if(it.t==="note"){card.append(el("div","note",it.text));return}
  if(it.t==="info"){const d=el("div","info"+(it.accent?" accent":""));d.dataset.show=it.show||"";card.append(d);
    painters.push(()=>{const t=(S&&S.info&&S.info[it.id])||"";if(d.textContent!==t)d.textContent=t;
      d.style.display=t?"":"none";if(it.show)vis(d,it.show)});return}
  if(it.t==="text"){const p=el("pre","out");card.append(p);
    painters.push(()=>{const t=(S&&S.check&&S.check.length)?S.check.join("\n"):"Проверка ещё не запускалась.";
      if(p.textContent!==t)p.textContent=t});return}
  if(it.t==="phone"){card.append(phoneBlock());return}
  if(it.t==="act"){const [r,c]=rowFor(it.title,it.hint);const b=el("button","btn"+(it.style!=="normal"?" "+it.style:""),it.label);
    b.onclick=()=>act(it.act);c.append(b);card.append(r);return}
  if(it.t==="func"){const [r,c,tx]=rowFor(it.title,it.hint);const w=el("div","w");tx.append(w);
    if(it.sw)c.append(mkSwitch(it.sw,it.title));
    if(it.val){const v=el("span","val");c.append(v);painters.push(()=>{v.textContent=(S&&S.info&&S.info[it.val])||""})}
    c.append(mkKey(it.key));
    painters.push(()=>{const k=(S&&S.keys&&S.keys[it.key])||{};const t=k.busy?"В игре на "+k.label+" тоже есть действие: "+k.busy:"";
      if(w.textContent!==t)w.textContent=t;w.style.display=t?"":"none"});
    card.append(r);return}
  // настройка
  const c=ctl[it.id];if(!c)return;
  const [r,box]=rowFor(it.title||c.title,it.hint!=null?it.hint:c.hint);
  let w;
  if(c.kind==="switch")w=mkSwitch(c.id,it.title||c.title);
  else if(c.kind==="slider")w=mkSlider(c);
  else if(c.kind==="choice"&&c.ui==="corner")w=mkCorner(c);
  else if(c.kind==="choice"){w=mkSeg(c);if(c.dyn){const d=c.dyn;let n=-1;
      painters.push(()=>{if(!S)return;const m=S.monitors||1,g=S.game_monitor||1,key=m*10+g;if(key===n)return;n=key;
        const o=[];for(let i=1;i<=m;i++)if(d!=="monitors2"||i!==g)o.push([i,String(i)]);w.refill(o)})}
    if((c.options||[]).length>4)r.classList.add("stack")}
  box.append(w);
  if(it.show){r.dataset.show=it.show;painters.push(()=>vis(r,it.show))}
  card.append(r)}

function vis(e,cond){if(!S)return;const n=S.monitors||1;
  const on=cond==="mon1"?n<2:cond==="mon2"?n>=2:cond==="mon3"?n>=3:true;e.style.display=on?"":"none"}

// ---- телефон: QR, ссылка, брандмауэр
function phoneBlock(){const wrap=el("div");
  const box=el("div","phone"),img=el("img"),tx=el("div");img.alt="QR-код ссылки для телефона";
  tx.append(el("div","t","Как открыть"));
  const ol=el("ol");["Телефон — в той же сети Wi-Fi, что и ноутбук.","Наведи камеру телефона на код и открой ссылку.",
    "Поверни телефон боком и нажми «На весь экран».","Ссылка только твоя: без неё страница не откроется."]
    .forEach(s=>ol.append(el("li","",s)));tx.append(ol);
  const link=el("input","link");link.readOnly=true;tx.append(link);
  const btns=el("div","btns"),copy=el("button","btn","Скопировать ссылку"),nk=el("button","btn ghost","Новая ссылка");
  btns.append(copy,nk);tx.append(btns);box.append(img,tx);
  const fw=el("div","st"),seen=el("div","st");const off=el("div","info");
  wrap.append(off,box,fw,seen);
  copy.onclick=async()=>{try{await navigator.clipboard.writeText(link.value)}catch(e){link.select();document.execCommand("copy")}
    note("ссылка скопирована")};
  let armed=0;nk.onclick=()=>{if(Date.now()>armed){armed=Date.now()+4000;nk.className="btn danger";
      nk.textContent="Старая перестанет работать — ещё раз";
      setTimeout(()=>{if(Date.now()>=armed){nk.className="btn ghost";nk.textContent="Новая ссылка"}},4100);return}
    armed=0;nk.className="btn ghost";nk.textContent="Новая ссылка";act("new_key")};
  let shownUrl="";
  painters.push(()=>{if(!S)return;const on=S.remote_on;box.style.display=fw.style.display=seen.style.display=on?"":"none";
    off.style.display=on?"none":"";off.textContent=on?"":(S.values&&S.values.remote?(S.remote_err||"Не запустилось."):"Выключено.");
    if(on&&S.url!==shownUrl){shownUrl=S.url;link.value=S.url;img.src="qr.png?u="+encodeURIComponent(S.url)}
    const [ft,fk]=S.fw||["",""];fw.textContent=ft;fw.className="st "+({ok:"ok",bad:"bad",dim:"dim"}[fk]||"warn");
    const [st,sk]=S.seen||["",""];seen.textContent=st;seen.className="st "+(sk||"dim")});
  return wrap}

// ---- сборка всех разделов сразу
function build(){
  for(const c of schema.controls)ctl[c.id]=c;
  const nav=$("#nav"),content=$("#content"),foot=nav.querySelector(".foot");
  schema.sections.forEach((s,i)=>{
    const b=el("button",i?"":"on");b.dataset.k=s.key;b.append(el("div","t",s.title),el("div","s",s.sub));
    nav.insertBefore(b,foot);
    const sec=el("section","sec"+(i?"":" on"));sec.dataset.k=s.key;
    const head=el("div","head"),tx=el("div","tx");tx.append(el("h1","",s.title),el("p","",s.desc));head.append(tx);
    if(s.reset){const r=el("button","btn ghost",s.reset);let armed=0;
      r.onclick=()=>{if(Date.now()>armed){armed=Date.now()+4000;r.className="btn danger";r.textContent="Точно? Нажми ещё раз";
          setTimeout(()=>{if(Date.now()>=armed){r.className="btn ghost";r.textContent=s.reset}},4100);return}
        armed=0;r.className="btn ghost";r.textContent=s.reset;act("reset",s.key)};head.append(r)}
    sec.append(head);
    s.cards.forEach((cd,j)=>{if(cd.title)sec.append(el("div","ct",cd.title));
      const card=el("div","card"+(!cd.title&&j===0?" first":""));cd.items.forEach(it=>item(it,card));sec.append(card)});
    content.append(sec)});
  nav.onclick=e=>{const b=e.target.closest("button");if(!b)return;
    for(const x of nav.querySelectorAll("button"))x.classList.toggle("on",x===b);
    for(const x of content.children)x.classList.toggle("on",x.dataset.k===b.dataset.k);content.scrollTop=0;
    try{localStorage.setItem("sec",b.dataset.k)}catch(e){}};
  let last=decodeURIComponent(location.hash.slice(1));try{last=last||localStorage.getItem("sec")||""}catch(e){}
  const b=last&&nav.querySelector('button[data-k="'+last+'"]');if(b)b.click();
  addEventListener("hashchange",()=>{const k=decodeURIComponent(location.hash.slice(1));
    const x=k&&nav.querySelector('button[data-k="'+k+'"]');if(x)x.click()});
}

function paint(){
  if(!S)return;
  $("#mark").style.background=MODE_COL[S.mode]||"var(--dim)";
  const chips=$("#chips");chips.textContent="";
  const chip=(cap,v,col)=>{const c=el("span","chip"),i=el("i");i.style.background=col;c.append(i,cap+" ",el("b","",v));chips.append(c)};
  chip("режим",MODE_RU[S.mode]||S.mode,MODE_COL[S.mode]);
  chip("игра",!S.game?"не запущена":S.device?"на связи":"устройство не активно",!S.game?"var(--faint)":S.device?"var(--green)":"var(--orange)");
  chip("машины",S.cars==="memory"?"из памяти игры":S.cars==="camera"?"по камере":"нет данных",
    S.cars==="memory"?"var(--green)":S.cars==="camera"?"var(--blue)":"var(--orange)");
  $("#warn").style.display=(S.mode!=="off"&&document.hasFocus())?"block":"none";
  if(capLocal&&S.capture!==capLocal&&Date.now()-noteT>800&&!S.capture)capLocal="";
  for(const p of painters){try{p()}catch(e){}}
  const mk=S.keys&&S.keys.menu&&S.keys.menu.label;$("#keyhint").textContent=(mk||"Insert")+" или Esc — закрыть";
  const n=S.note||((Date.now()-noteT<6000)?lastNote:"");const ne=$("#note");if(ne.textContent!==n)ne.textContent=n;
}

async function poll(){
  try{const r=await fetch("api/state?full=1",{cache:"no-store"});if(!r.ok)throw 0;S=await r.json();fails=0;
    $("#lost").style.display="none";paint()}
  catch(e){if(++fails>2)$("#lost").style.display="block"}
  setTimeout(poll,document.visibilityState==="hidden"?1500:400)}

addEventListener("keydown",e=>{if(e.key==="Escape"&&!(S&&S.capture)&&!capLocal){e.preventDefault();act("hide")}});
addEventListener("contextmenu",e=>{if(!e.target.closest(".key,.link,pre"))e.preventDefault()});
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")poll.now&&poll.now()});

fetch("api/schema?ui=desk",{cache:"no-store"}).then(r=>r.json()).then(j=>{schema=j;build();poll()})
  .catch(()=>{$("#lost").style.display="block";setTimeout(()=>location.reload(),2000)});
</script>
</body>
</html>
"""
