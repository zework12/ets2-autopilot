"""Страница меню на телефоне (отдаёт remote.py). Под телефон боком, на весь экран; цвета — как в меню."""
from __future__ import annotations

import json

from . import menu as _m

COLORS = {"panel": _m.PANEL, "side": _m.SIDE, "card": _m.CARD, "cardhi": _m.CARD_HI, "edge": _m.EDGE,
          "track": _m.TRACK, "fg": _m.FG, "dim": _m.DIM, "faint": _m.FAINT, "green": _m.GREEN,
          "greendark": _m.GREEN_DARK, "blue": _m.BLUE, "orange": _m.ORANGE, "red": _m.RED, "warnbg": _m.WARN_BG,
          "pillbg": _m.PILL_BG, "pillfg": _m.PILL_FG}


def manifest() -> str:
    return json.dumps({
        "name": "Автопилот ETS2", "short_name": "Автопилот", "start_url": "./", "scope": "./",
        "display": "fullscreen", "orientation": "landscape", "lang": "ru",
        "background_color": _m.PANEL, "theme_color": _m.PANEL,
        "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"}],
    }, ensure_ascii=False)


def page_html() -> str:
    css_vars = "".join(f"--{k}:{v};" for k, v in COLORS.items())
    return _PAGE.replace("/*VARS*/", css_vars)


_PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,minimum-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#14181e">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Автопилот">
<meta name="referrer" content="no-referrer">
<link rel="manifest" href="manifest.json">
<link rel="icon" href="icon-192.png">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<title>Автопилот ETS2</title>
<style>
:root{/*VARS*/--vh:1vh;--r:14px;--sl:env(safe-area-inset-left,0px);--sr:env(safe-area-inset-right,0px);
  --st:env(safe-area-inset-top,0px);--sb:env(safe-area-inset-bottom,0px)}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:var(--panel);color:var(--fg);overflow:hidden;
  font-family:"Segoe UI",system-ui,-apple-system,Roboto,sans-serif;-webkit-user-select:none;user-select:none;
  touch-action:manipulation;-webkit-text-size-adjust:100%}
button{font:inherit;color:inherit;border:0;background:none;padding:0;cursor:pointer;touch-action:manipulation}
#app{position:fixed;inset:0;display:grid;grid-template-columns:clamp(260px,38%,400px) minmax(0,1fr);
  grid-template-rows:minmax(0,1fr);overflow:hidden;padding:0 var(--sr) 0 var(--sl);background:var(--panel)}
#full{display:none}
/* ---- левая колонка: пульт */
#pult{background:var(--side);border-right:1px solid var(--edge);display:flex;flex-direction:column;
  gap:clamp(6px,calc(var(--vh) * 1.8),12px);padding:calc(var(--st) + clamp(8px,calc(var(--vh) * 2.4),14px)) 14px calc(var(--sb) + 10px) 14px;
  min-height:0;overflow:hidden}
.top{display:flex;align-items:center;gap:10px;min-height:34px}
.bar{width:5px;align-self:stretch;border-radius:3px;background:var(--dim);transition:background .2s}
.cap{font-size:11px;font-weight:600;letter-spacing:.06em;color:var(--dim);text-transform:uppercase}
.ttl{font-size:17px;font-weight:600;line-height:1.15}
.top .grow{flex:1;min-width:0}
.icon{width:38px;height:38px;border-radius:10px;background:var(--card);border:1px solid var(--edge);
  display:grid;place-items:center;color:var(--dim);flex:none}
.icon svg{width:18px;height:18px}
.modes{display:grid;grid-template-columns:1fr 1.25fr 1fr;gap:6px;background:var(--panel);
  border:1px solid var(--edge);border-radius:13px;padding:4px}
.modes button{height:clamp(40px,calc(var(--vh) * 12),56px);border-radius:10px;font-weight:600;font-size:15px;color:var(--dim);
  border:1px solid transparent;transition:background .15s,color .15s}
.modes button.on[data-mode=full]{background:var(--greendark);border-color:var(--green);color:var(--fg)}
.modes button.on[data-mode=steer]{background:#16354d;border-color:var(--blue);color:var(--fg)}
.modes button.on[data-mode=off]{background:var(--cardhi);border-color:var(--dim);color:var(--fg)}
.modes button:active{transform:scale(.97)}
.speed{display:flex;align-items:center;gap:12px;min-height:0}
.num{font-size:clamp(44px,calc(var(--vh) * 20),92px);font-weight:600;line-height:.9;font-variant-numeric:tabular-nums;
  letter-spacing:-.02em}
.unit{color:var(--dim);font-size:13px;line-height:1.3}
.unit b{display:block;color:var(--fg);font-size:15px;font-weight:600}
.sign{margin-left:auto;width:clamp(42px,calc(var(--vh) * 13),58px);height:clamp(42px,calc(var(--vh) * 13),58px);border-radius:50%;
  background:#fff;border:clamp(4px,calc(var(--vh) * 1.3),6px) solid #e3262d;color:#111;display:grid;place-items:center;
  font-weight:700;font-size:clamp(15px,calc(var(--vh) * 5),21px);flex:none}
.sign.none{visibility:hidden}
.ceil{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:10px;background:var(--card);
  border:1px solid var(--edge);border-radius:var(--r);padding:6px}
.ceil button{width:58px;height:clamp(38px,calc(var(--vh) * 11),48px);border-radius:10px;background:var(--cardhi);
  border:1px solid var(--edge);font-size:18px;font-weight:600}
.ceil button:active{background:var(--greendark);border-color:var(--green)}
.ceil div{text-align:center}
.ceil b{display:block;font-size:17px;font-variant-numeric:tabular-nums}
.info{flex:1;min-height:0;display:flex;gap:10px}
.msg{flex:1;min-width:0;overflow:hidden;font-size:14px;line-height:1.35;color:var(--fg)}
.mini{position:relative;flex:none;width:44%;min-height:0;background:var(--panel);border:1px solid var(--edge);
  border-radius:12px;overflow:hidden}
.mini canvas{position:absolute;inset:0;width:100%;height:100%}
.msg .l2{color:var(--dim);font-size:13px;margin-top:3px}
.msg .warn{color:var(--orange)}
.chips{display:flex;gap:6px;flex-wrap:nowrap;margin-left:auto;align-self:center;overflow:hidden}
.chip{display:inline-flex;align-items:center;gap:7px;height:26px;padding:0 11px;border-radius:13px;
  background:var(--card);border:1px solid var(--edge);font-size:12px;color:var(--dim);white-space:nowrap}
.chip i{width:8px;height:8px;border-radius:50%;background:var(--faint)}
.chip b{color:var(--fg);font-weight:600}
/* ---- правая часть: настройки */
#set{display:flex;flex-direction:column;min-width:0;min-height:0}
.tabs{display:flex;gap:6px;padding:calc(var(--st) + 10px) 14px 10px 14px;border-bottom:1px solid var(--edge);min-width:0}
.tabs button{flex:none}
.modhint{color:var(--orange);font-weight:600;font-size:13px;line-height:1.4;padding:12px 0}
.tabs button{height:38px;padding:0 16px;border-radius:10px;color:var(--dim);font-weight:600;font-size:14px;
  border:1px solid transparent}
.tabs button.on{background:var(--card);border-color:var(--edge);color:var(--fg);box-shadow:inset 3px 0 0 var(--green)}
.pages{flex:1;overflow-y:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;
  padding:12px 14px calc(var(--sb) + 16px) 14px}
.page{display:none}.page.on{display:block}
.card{background:var(--card);border:1px solid var(--edge);border-radius:var(--r);padding:4px 14px;margin-bottom:12px}
.row{display:flex;align-items:center;gap:14px;padding:11px 0;min-height:56px}
.row+.row{border-top:1px solid var(--edge)}
.row .tx{flex:1;min-width:0}
.row .t{font-size:15px;line-height:1.25}
.row .h{font-size:12px;color:var(--dim);margin-top:2px;line-height:1.3}
.row.wide{flex-wrap:wrap}
.row.wide .ctl{margin-left:auto}
.sw{width:54px;height:32px;border-radius:16px;background:var(--track);position:relative;flex:none;transition:background .15s}
.sw::after{content:"";position:absolute;top:4px;left:4px;width:24px;height:24px;border-radius:50%;background:var(--dim);
  transition:transform .15s,background .15s}
.sw.on{background:var(--green)}.sw.on::after{transform:translateX(22px);background:var(--fg)}
.seg{display:inline-flex;background:var(--side);border:1px solid var(--edge);border-radius:11px;padding:3px;gap:2px;
  flex-wrap:wrap;justify-content:flex-end}
.seg button{height:34px;min-width:42px;padding:0 11px;border-radius:8px;font-size:13px;font-weight:600;color:var(--dim);
  border:1px solid transparent}
.seg button.on{background:var(--greendark);border-color:var(--green);color:var(--fg)}
.sl{display:flex;align-items:center;gap:8px;flex:none;width:min(50%,280px)}
.sl input{flex:1;min-width:0;height:34px;margin:0;background:none;-webkit-appearance:none;appearance:none}
.sl input::-webkit-slider-runnable-track{height:6px;border-radius:3px;
  background:linear-gradient(90deg,var(--green) var(--p,0%),var(--track) var(--p,0%))}
.sl input::-webkit-slider-thumb{-webkit-appearance:none;width:24px;height:24px;border-radius:50%;background:var(--fg);
  margin-top:-9px;border:0}
.sl input::-moz-range-track{height:6px;border-radius:3px;background:var(--track)}
.sl input::-moz-range-progress{height:6px;border-radius:3px;background:var(--green)}
.sl input::-moz-range-thumb{width:24px;height:24px;border-radius:50%;background:var(--fg);border:0}
.sl output{min-width:66px;text-align:right;font-weight:600;font-size:14px;font-variant-numeric:tabular-nums}
.btn{height:40px;padding:0 18px;border-radius:10px;background:var(--cardhi);border:1px solid var(--edge);
  font-weight:600;font-size:14px;flex:none}
.btn.accent{background:var(--greendark);border-color:var(--green)}
.btn:active{filter:brightness(1.25)}
pre.out{margin:0 0 12px;white-space:pre-wrap;font:12px/1.4 Consolas,ui-monospace,monospace;color:var(--fg);
  background:var(--side);border:1px solid var(--edge);border-radius:10px;padding:10px 12px}
.tip{font-size:13px;color:var(--dim);line-height:1.4;padding:12px 0}
.tip b{color:var(--fg)}
/* ---- полосы поверх */
#lost{position:fixed;left:50%;top:calc(var(--st) + 10px);transform:translateX(-50%);background:var(--warnbg);
  color:var(--orange);border:1px solid #5a3d16;border-radius:12px;padding:9px 16px;font-weight:600;font-size:14px;
  display:none;z-index:5;max-width:90vw;text-align:center}
#toast{position:fixed;left:50%;bottom:calc(var(--sb) + 14px);transform:translateX(-50%) translateY(20px);opacity:0;
  background:var(--cardhi);border:1px solid var(--edge);border-radius:12px;padding:10px 16px;font-size:14px;
  transition:opacity .2s,transform .2s;pointer-events:none;z-index:6;max-width:80vw;text-align:center}
#toast.on{opacity:1;transform:translateX(-50%)}
@media (orientation:portrait){
  html,body{overflow:auto;height:auto}
  #app{position:static;display:block;padding:0}
  #pult{border-right:0;border-bottom:1px solid var(--edge);padding-top:14px}
  .num{font-size:72px}
  .modes button{height:52px}.sign{width:58px;height:58px;font-size:21px;border-width:6px}
  .ceil button{height:46px}
  .mini{height:170px;width:46%}
  .info{flex:none}
  .pages{overflow:visible}
  .sl{width:100%}
  .row{flex-wrap:wrap}
  .row .ctl:not(.sw):not(.btn){margin-left:auto}
  .row .sl{flex:1 1 100%}
  .row .tx{flex:1 1 58%}
  #fs{visibility:hidden}
  #full{display:block;position:sticky;top:0;z-index:4;background:var(--warnbg);border-bottom:1px solid #5a3d16;
    padding:calc(var(--st) + 10px) 14px 10px}
  #full button{display:flex;width:100%;height:52px;align-items:center;justify-content:center;gap:10px;
    border-radius:12px;background:var(--greendark);border:1px solid var(--green);font-size:17px;font-weight:600}
  #full button svg{width:20px;height:20px}
  #full p{margin:8px 2px 0;color:var(--orange);font-size:13px;line-height:1.4;text-align:center}
  #full.ios button{display:none}
  #full.ios p{margin-top:0;font-size:14px}
}
@media (max-height:340px){.msg .l2{display:none}}
@media (max-width:960px){.chip+.chip{display:none}}
@media (max-width:700px){.chips{display:none}}
</style>
</head>
<body>
<div id="full"><button id="fsbig"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
  stroke-linecap="round"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>На весь экран</button>
  <p id="fullp">Экран повернётся боком. Если не повернулся — поверни телефон сам.</p></div>
<div id="app">
  <section id="pult">
    <div class="top">
      <span class="bar" id="bar"></span>
      <div class="grow"><div class="cap">Автопилот ETS2</div><div class="ttl" id="mtitle">Пульт</div></div>
      <button class="icon" id="fs" aria-label="На весь экран"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
        stroke-width="2.2" stroke-linecap="round"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg></button>
    </div>
    <div class="modes" id="modes">
      <button data-mode="full">Вкл</button><button data-mode="steer">Только руль</button><button data-mode="off">Выкл</button>
    </div>
    <div class="speed">
      <div class="num" id="spd">—</div>
      <div class="unit"><b id="tgt">&nbsp;</b>км/ч</div>
      <div class="sign none" id="sign"></div>
    </div>
    <div class="ceil">
      <button id="dn" aria-label="Потолок минус 5">−5</button>
      <div><span class="cap">потолок</span><b id="max">—</b></div>
      <button id="up" aria-label="Потолок плюс 5">+5</button>
    </div>
    <div class="info"><div class="msg" id="msg"></div><div class="mini"><canvas id="map"></canvas></div></div>
  </section>
  <section id="set">
    <nav class="tabs" id="tabs"><div class="chips" id="chips"></div></nav>
    <div class="pages" id="pages"></div>
  </section>
</div>
<div id="lost">Нет связи с ноутбуком — программа закрыта или телефон не в той сети Wi-Fi</div>
<div id="toast"></div>
<script>
"use strict";
const $=s=>document.querySelector(s);
const el=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e};
const buzz=()=>{try{navigator.vibrate&&navigator.vibrate(8)}catch(e){}};
let schema=null,S=null,fails=0,widgets={},pend={},busy=0;
const MODE_TXT={full:"Руль и скорость",steer:"Только руль",off:"Выключен"};
const MODE_COL={full:"var(--green)",steer:"var(--blue)",off:"var(--dim)"};

function toast(t){if(!t)return;const e=$("#toast");e.textContent=t;e.classList.add("on");
  clearTimeout(toast.h);toast.h=setTimeout(()=>e.classList.remove("on"),2600)}

async function post(url,body){
  try{const r=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),
      cache:"no-store"});const j=await r.json();if(j.msg)toast(j.msg);return j}
  catch(e){toast("нет связи с ноутбуком");return {ok:false}}}

function hold(id,v){pend[id]={v,until:Date.now()+2500}}
function val(id){const p=pend[id],sv=S&&S.values?S.values[id]:undefined;
  if(p){if(Date.now()>p.until||sv===p.v)delete pend[id];else return p.v}return sv}

function fmt(c,v){if(v==null||isNaN(v))return "—";return (c.pre||"")+Number(v).toFixed(c.dec||0).replace(".",",")+(c.suf||"")}

function build(){
  const tabs=$("#tabs"),pages=$("#pages");
  schema.sections.forEach(([key,title],i)=>{
    const b=el("button",i?"":"on",title);b.dataset.k=key;tabs.insertBefore(b,$("#chips"));
    const pg=el("div","page"+(i?"":" on"));pg.dataset.k=key;pages.append(pg);
    let card=el("div","card");pg.append(card);
    if(key==="service"){const h=el("div","modhint","Для полного функционала включи мод «Автопилот: деньги, мощность, руль» в менеджере модов игры (главное меню → «Моды»). Мод собирает сама программа под твои настройки — в мастерской Steam его нет.");card.append(h);card=el("div","card");pg.append(card)}
    schema.controls.filter(c=>c.sec===key).forEach(c=>{
      const row=el("div","row"),tx=el("div","tx");tx.append(el("div","t",c.title));
      if(c.hint)tx.append(el("div","h",c.hint));row.append(tx);
      let w;
      if(c.kind==="switch"){w=el("button","sw");w.setAttribute("role","switch");w.setAttribute("aria-label",c.title);
        w.onclick=()=>{buzz();const v=!val(c.id);hold(c.id,v);paint();post("api/set",{id:c.id,value:v})};
        w.paint=()=>{const on=!!val(c.id);w.classList.toggle("on",on);w.setAttribute("aria-checked",on)}}
      else if(c.kind==="choice"){w=el("div","seg");
        c.options.forEach(([v,lab])=>{const b=el("button","",lab);b.onclick=()=>{buzz();hold(c.id,v);paint();
          post("api/set",{id:c.id,value:v})};b._v=v;w.append(b)});
        w.paint=()=>{const cur=val(c.id);for(const b of w.children)b.classList.toggle("on",b._v===cur)};
        if(c.options.length>4)row.classList.add("wide")}
      else if(c.kind==="slider"){w=el("div","sl");const inp=el("input");inp.type="range";inp.min=c.lo;inp.max=c.hi;
        inp.step=c.step;inp.setAttribute("aria-label",c.title);const out=el("output");w.append(inp,out);
        const show=v=>{inp.style.setProperty("--p",((v-c.lo)/(c.hi-c.lo)*100)+"%");out.textContent=fmt(c,v)};
        inp.oninput=()=>{w.drag=true;show(+inp.value)};
        inp.onchange=()=>{w.drag=false;const v=+inp.value;hold(c.id,v);buzz();post("api/set",{id:c.id,value:v})};
        w.paint=()=>{if(w.drag)return;const v=val(c.id);if(v==null)return;inp.value=v;show(+v)}}
      else if(c.kind==="button"){w=el("button","btn"+(c.style?" "+c.style:""),c.label||c.title);
        w.onclick=()=>{buzz();post("api/set",{id:c.id,value:true})};w.paint=()=>{}}
      w.classList.add("ctl");row.append(w);card.append(row);widgets[c.id]=w;
      if(c.id==="check"){const pre=el("pre","out");pre.id="checkout";card.after(pre);card=el("div","card");pg.append(card)}
    });
    if(key==="service"){const t=el("div","card");t.innerHTML='<div class="tip" id="fstip"></div>';pg.append(t)}
    pg.querySelectorAll(".card").forEach(c=>{if(!c.children.length)c.remove()});
  });
  tabs.onclick=e=>{const b=e.target.closest("button");if(!b)return;buzz();
    for(const x of tabs.querySelectorAll("button"))x.classList.toggle("on",x===b);
    for(const p of pages.children)p.classList.toggle("on",p.dataset.k===b.dataset.k);pages.scrollTop=0};
  $("#fstip").innerHTML=ios?"<b>На весь экран:</b> «Поделиться» → «На экран „Домой“» — потом открывай с главного экрана."
    :"<b>На весь экран:</b> кнопка ⛶ слева сверху. Чтобы открывать одним касанием: меню браузера ⋮ → «Добавить на главный экран».";
}

function paint(){
  if(!S)return;
  const m=(pend.mode&&Date.now()<pend.mode.until&&S.mode!==pend.mode.v)?pend.mode.v:(delete pend.mode,S.mode);
  for(const b of $("#modes").children)b.classList.toggle("on",b.dataset.mode===m);
  $("#bar").style.background=MODE_COL[m];$("#mtitle").textContent=S.game?MODE_TXT[m]:"Игра не запущена";
  $("#spd").textContent=S.game?Math.round(Math.abs(S.speed)):"—";
  $("#tgt").textContent=S.game&&S.mode!=="off"&&S.target>0?"→ "+Math.round(S.target):" ";
  const sg=$("#sign");if(S.game&&S.limit>1){sg.textContent=Math.round(S.limit);sg.classList.remove("none")}else sg.classList.add("none");
  $("#max").textContent=Math.round(S.max)+" км/ч";
  const msg=$("#msg");msg.textContent="";
  const main=S.banner||S.message||S.why||"";const l1=el("div",S.banner&&S.banner_warn?"warn":"",main);msg.append(l1);
  const extra=[S.why!==main?S.why:"",S.lead,S.rest,S.route].filter(Boolean).join(" · ");
  if(extra)msg.append(el("div","l2",extra));
  if(S.warnings&&S.warnings.length)msg.append(el("div","l2 warn",S.warnings[S.warnings.length-1]));
  const chips=$("#chips");chips.textContent="";
  const chip=(cap,v,col)=>{const c=el("span","chip");const i=el("i");i.style.background=col;c.append(i,cap+" ",el("b","",v));chips.append(c)};
  chip("игра",!S.game?"не запущена":S.device?"на связи":"устройство не активно",!S.game?"var(--faint)":S.device?"var(--green)":"var(--orange)");
  chip("машины",S.cars==="memory"?"из памяти игры":S.cars==="camera"?"по камере":"нет данных",
    S.cars==="memory"?"var(--green)":S.cars==="camera"?"var(--blue)":"var(--orange)");
  for(const id in widgets)widgets[id].paint();
  try{drawMap()}catch(e){}
  const co=$("#checkout");if(co)co.textContent=(S.check&&S.check.length)?S.check.join("\n"):"Проверка ещё не запускалась.";
}

function drawMap(){
  const cv=$("#map"),box=cv.parentElement,dpr=window.devicePixelRatio||1;
  const W=box.clientWidth,H=box.clientHeight;if(!W||!H)return;
  if(cv.width!==Math.round(W*dpr)||cv.height!==Math.round(H*dpr)){cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr)}
  const c=cv.getContext("2d");c.setTransform(dpr,0,0,dpr,0,0);c.clearRect(0,0,W,H);
  const css=n=>getComputedStyle(document.documentElement).getPropertyValue("--"+n).trim();
  const M=S.map||{},span=M.span||90;
  c.font="11px system-ui,sans-serif";c.fillStyle=css("dim");c.textAlign="right";c.fillText(Math.round(span)+" м",W-7,15);
  // крен и уклон — внизу слева
  const roll=Math.abs(S.roll||0),rc=roll<3?css("green"):roll<6?css("orange"):css("red");
  c.textAlign="left";c.font="600 12px system-ui,sans-serif";c.fillStyle=rc;
  c.fillText("крен "+roll.toFixed(1).replace(".",",")+"°",7,15);
  if(!S.game||!M.path){c.fillStyle=css("dim");c.textAlign="center";c.font="12px system-ui,sans-serif";
    c.fillText(S.game?"нет дороги":"нет игры",W/2,H/2);return}
  const sc=(H-40)/span,ox=W/2,oy=H-22,cl=v=>Math.max(6,Math.min(W-6,v));
  const pts=M.path.map(([r,f])=>[cl(ox+r*sc),oy-f*sc]);
  if(pts.length>1){c.lineCap=c.lineJoin="round";
    c.strokeStyle="#2b333d";c.lineWidth=Math.max(6,3.6*sc*3);c.beginPath();pts.forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));c.stroke();
    c.strokeStyle=M.lc?css("blue"):(S.mode!=="off"?css("green"):css("dim"));c.lineWidth=3;c.stroke()}
  if(M.lead&&M.lead<span){let best=pts[0],bd=1e9;M.path.forEach(([r,f],i)=>{const d=Math.abs(f-M.lead);if(d<bd){bd=d;best=pts[i]}});
    c.fillStyle=css("orange");c.fillRect(best[0]-5,oy-M.lead*sc-8,10,12)}
  if(M.turn&&M.turn_d<span){c.fillStyle=css("fg");c.font="18px system-ui";c.textAlign="left";c.fillText(M.turn<0?"↰":"↱",6,oy-M.turn_d*sc+6)}
  c.fillStyle=css("fg");c.beginPath();c.moveTo(ox,oy-11);c.lineTo(ox-7,oy+6);c.lineTo(ox+7,oy+6);c.closePath();c.fill();
}

async function poll(){
  if(document.hidden){setTimeout(poll,1000);return}
  try{const r=await fetch("api/state",{cache:"no-store"});if(!r.ok)throw 0;S=await r.json();fails=0;
    $("#lost").style.display="none";paint();setTimeout(poll,450)}
  catch(e){fails++;if(fails>2)$("#lost").style.display="block";setTimeout(poll,1500)}
}

$("#modes").onclick=e=>{const b=e.target.closest("button");if(!b)return;buzz();
  pend.mode={v:b.dataset.mode,until:Date.now()+2500};paint();post("api/do",{action:"mode",arg:b.dataset.mode})};
$("#up").onclick=()=>{buzz();if(S){S.max=Math.min(130,S.max+5);paint()}post("api/do",{action:"speed",arg:1})};
$("#dn").onclick=()=>{buzz();if(S){S.max=Math.max(10,S.max-5);paint()}post("api/do",{action:"speed",arg:-1})};

// настоящая видимая высота (у мобильных браузеров calc(var(--vh) * 100) больше экрана из-за адресной строки)
function fit(){const h=(window.visualViewport&&visualViewport.height)||innerHeight;
  document.documentElement.style.setProperty("--vh",(h/100)+"px");
  if(matchMedia("(orientation:landscape)").matches)window.scrollTo(0,0);
  if(S)try{drawMap()}catch(e){}}
addEventListener("resize",fit);addEventListener("orientationchange",()=>setTimeout(fit,250));
if(window.visualViewport)visualViewport.addEventListener("resize",fit);
fit();

// на весь экран: кнопкой (сверху в вертикали, значок слева сверху боком); на iPhone такого нет — подсказка
const ios=/iPhone|iPad|iPod/.test(navigator.userAgent)||(navigator.platform==="MacIntel"&&navigator.maxTouchPoints>1);
const standalone=matchMedia("(display-mode: fullscreen),(display-mode: standalone)").matches||navigator.standalone;
const canFs=!!(document.documentElement.requestFullscreen||document.documentElement.webkitRequestFullscreen);
const isFull=()=>!!(document.fullscreenElement||document.webkitFullscreenElement);
function goFull(){const d=document.documentElement;
  const lock=()=>{try{screen.orientation.lock("landscape").catch(()=>{})}catch(e){}};
  if(isFull()){lock();return}
  const p=(d.requestFullscreen||d.webkitRequestFullscreen).call(d,{navigationUI:"hide"});
  Promise.resolve(p).then(()=>{lock();setTimeout(fit,300)}).catch(()=>toast("браузер не дал открыть на весь экран"))}
function fsUi(){const full=isFull()||standalone;
  $("#fs").style.display=(full||!canFs)?"none":"";
  const bar=$("#full");
  if(full){bar.style.display="none";return}
  bar.style.display="";
  if(!canFs){bar.classList.add("ios");
    $("#fullp").innerHTML=ios?"На весь экран: «Поделиться» → «На экран „Домой“», потом открывай с главного экрана. И поверни телефон боком."
      :"Поверни телефон боком — так удобнее."}}
$("#fs").onclick=e=>{e.stopPropagation();buzz();goFull()};
$("#fsbig").onclick=e=>{e.stopPropagation();buzz();goFull()};
document.addEventListener("fullscreenchange",()=>{fsUi();setTimeout(fit,200)});
document.addEventListener("webkitfullscreenchange",()=>{fsUi();setTimeout(fit,200)});
fsUi();

fetch("api/schema",{cache:"no-store"}).then(r=>r.json()).then(j=>{schema=j;build();poll()})
  .catch(()=>{$("#lost").style.display="block";setTimeout(()=>location.reload(),3000)});
</script>
</body>
</html>
"""
