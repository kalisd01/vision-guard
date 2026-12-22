'use strict';
const $=s=>document.querySelector(s);
// h('div.card',{onclick},child,…): text is always added as text, never as HTML.
function h(tag,a,...kids){const [t,...cls]=tag.split('.'),e=document.createElement(t);if(cls.length)e.className=cls.join(' ');
  if(a&&(typeof a!=='object'||a instanceof Node||Array.isArray(a))){kids.unshift(a);a=null}
  for(const k in a||{}){const v=a[k];if(v==null||v===false)continue;if(k.startsWith('on'))e[k]=v;else if(k in e&&k!=='list'&&k!=='form')e[k]=v;else e.setAttribute(k,v===true?'':v)}
  e.append(...kids.flat().filter(x=>x!=null&&x!==false));return e}
const SVG='http://www.w3.org/2000/svg';
async function get(u){const r=await fetch(u);if(!r.ok)throw Error((await r.json().catch(()=>({}))).error||'That did not work. Try again.');return r.json()}
async function post(u,b,method='POST'){const f=b instanceof FormData;
  const r=await fetch(u,{method,headers:{'X-Arivien-Action':'1',...(f?{}:{'Content-Type':'application/json'})},body:f?b:b?JSON.stringify(b):undefined});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'That did not work. Try again.');return j}
const cap=x=>x?x[0].toUpperCase()+x.slice(1):'';
const clock=t=>new Date(t*1000).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
const stamp=t=>{if(!t)return 'Not seen yet';const d=new Date(t*1000),today=d.toDateString()===new Date().toDateString();return today?'Today, '+clock(t):d.toLocaleDateString([], {day:'numeric',month:'short'})+', '+clock(t)};
const span=s=>{s=Math.round(s);return s<60?s+' s':s<3600?Math.floor(s/60)+' min':Math.floor(s/3600)+' h '+Math.floor(s%3600/60)+' min'};
const size=b=>b>=1e9?(b/1e9).toFixed(1)+' GB':Math.max(1,Math.round(b/1e6))+' MB';
function toast(t){const e=h('div.toast',t);$('#toasts').append(e);setTimeout(()=>e.remove(),6000)}
const oops=e=>toast(e.message);

let S={cameras:[],active:[],history:[],events:[],site:undefined},route='',shown=null,audio=null;
const cam=s=>S.cameras.find(c=>c.slot===s),camName=s=>cam(s)?.name||'Removed camera';

/* ---------------- dialogs */
function dialog(big,...kids){const d=$('#dlg');d.className=big?'big':'';d.onclose=null;d.replaceChildren(...kids.flat());if(!d.open)d.showModal();return d}
const shut=()=>$('#dlg').close();
function sure(title,text,yes){return new Promise(ok=>{const d=dialog(false,h('h2',title),h('p.dim',text),h('div.end',h('button',{onclick:shut},'Cancel'),h('button.risk',{onclick:()=>{ok(true);shut()}},yes)));d.onclose=()=>ok(false)})}
function play(c,list=[]){const v=h('video',{controls:true,autoplay:true,src:'/clips/'+c.id+'.mp4'}),p=h('small.first',c.camera+', '+stamp(c.start));let now=c;const dl=h('a.btn',{href:'/clips/'+c.id+'.mp4?download',download:''},'Download');
  // Non-stop recordings carry on with the next minute.
  v.onended=()=>{const n=list.filter(x=>x.kind==='always'&&x.slot===now.slot&&x.start>now.start).sort((a,b)=>a.start-b.start)[0];if(now.kind==='always'&&n&&n.start-now.end<5){now=n;v.src='/clips/'+n.id+'.mp4';dl.href=v.src+'?download';p.textContent=n.camera+', '+stamp(n.start)}};
  const d=dialog(true,v,h('div.end',p,dl,h('button.main',{onclick:shut},'Close')));d.onclose=()=>{v.pause();v.removeAttribute('src');v.load()}}
const zoom=(src,text)=>dialog(true,h('img.full',{src,alt:text||'Picture'}),h('div.end',h('small.first',text||''),h('button.main',{onclick:shut},'Close')));

/* ---------------- one camera picture, used on the wall and on its own */
class Feed{
  constructor(slot,big){this.slot=slot;this.big=big;this.draw=null;
    this.canvas=h('canvas');this.svg=document.createElementNS(SVG,'svg');this.svg.setAttribute('viewBox','0 0 100 100');this.svg.setAttribute('preserveAspectRatio','none');
    this.boxes=h('div');this.frame=h('div.frame',this.canvas,this.svg,this.boxes);this.gone=h('div.gone',h('b','No picture'),h('span'));
    this.tag=h('div.tag',h('i'),h('span'),h('em'),h('em.rec','Recording'));
    this.root=h(big?'div.cam':'button.cam',big?null:{onclick:()=>location.hash='camera/'+slot},this.frame,this.gone,this.tag);
    this.fit=new ResizeObserver(()=>this.layout());this.fit.observe(this.root);
    this.frame.onclick=e=>{if(!this.draw||this.draw.length>19)return;const r=this.frame.getBoundingClientRect();this.draw.push([(e.clientX-r.left)/r.width,(e.clientY-r.top)/r.height]);this.shapes();this.ondraw?.()};
    this.loop()}
  close(){this.dead=true;this.fit.disconnect()}
  layout(){const c=cam(this.slot),[w,k]=c?.size||[16,9],W=this.root.clientWidth,H=this.root.clientHeight,s=Math.min(W/w,H/k);this.frame.style.width=w*s+'px';this.frame.style.height=k*s+'px'}
  async loop(){ // the next picture is asked for only when the last has arrived
    while(!this.dead){const t=performance.now();
      if(!cam(this.slot)?.online||document.hidden){await new Promise(r=>setTimeout(r,300));continue}
      try{const r=await fetch('/api/cameras/'+this.slot+'/frame.jpg');if(!r.ok)throw 0;
        const objs=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(r.headers.get('X-Objects')),c=>c.charCodeAt(0)))),pic=await createImageBitmap(await r.blob());
        if(this.canvas.width!==pic.width||this.canvas.height!==pic.height){this.canvas.width=pic.width;this.canvas.height=pic.height;this.layout()}
        this.canvas.getContext('2d').drawImage(pic,0,0);pic.close();this.label(objs);this.onobjects?.(objs)}
      catch{await new Promise(r=>setTimeout(r,500))}
      await new Promise(r=>setTimeout(r,Math.max(15,90-(performance.now()-t))))}}
  label(objs){const things=this.big||S.cameras.length<3;
    this.boxes.replaceChildren(...objs.filter(o=>things||o.label==='person'||o.bad).sort((a,b)=>(a.who?1:0)-(b.who?1:0)).map(o=>{const [x0,y0,x1,y1]=o.box,person=o.label==='person';
      const text=person?(o.who==='checking'?'Checking…':o.who==='unknown'?'Unknown':o.name||'Person'):cap(o.name||o.label);
      return h('div.box'+(o.bad?'.bad':person?(o.who&&o.who!=='checking'?'.'+o.who:''):'.thing')+(y0<.07?'.in':''),{style:`left:${x0*100}%;top:${y0*100}%;width:${(x1-x0)*100}%;height:${(y1-y0)*100}%`},h('span',text))}))}
  shapes(){const c=cam(this.slot);if(!c)return;const out=[],add=(pts,cls)=>{const p=document.createElementNS(SVG,'polygon');p.setAttribute('class',cls);p.setAttribute('points',pts.map(q=>q[0]*100+','+q[1]*100).join(' '));out.push(p)};
    if(this.big)c.masks.forEach(m=>add(m,'ignored'));const whole=JSON.stringify(c.zone)==='[[0,0],[1,0],[1,1],[0,1]]';
    if(this.draw)add(this.draw,this.masking?'ignored':'zone');else if(c.armed&&!whole)add(c.zone,'zone'+(c.guarding?'':' idle'));
    for(const q of this.draw||[]){const d=document.createElementNS(SVG,'ellipse');d.setAttribute('cx',q[0]*100);d.setAttribute('cy',q[1]*100);d.setAttribute('rx',.6);d.setAttribute('ry',1);d.setAttribute('fill','#fff');out.push(d)}
    this.svg.replaceChildren(...out)}
  update(c){this.root.classList.toggle('off',!c.online);this.root.classList.toggle('alarm',S.active.some(a=>a.slot===c.slot));
    this.tag.children[1].textContent=c.name;this.tag.children[2].textContent=c.armed?(c.guarding?'Restricted':'Restricted from '+c.hours[0]):'';this.tag.children[3].hidden=!c.recording;
    this.gone.hidden=c.online;this.frame.hidden=!c.online;this.gone.children[1].textContent=c.error||'Reconnecting…';if(!this.big)this.root.setAttribute('aria-label','Open '+c.name);
    this.shapes()}
}

/* ---------------- pages. Each returns {el, tick?, close?} */
const pages={};
function feedItems(){
  const a=S.history.map(x=>({at:x.started,alert:x})),e=S.events.map(x=>({at:x.at,event:x}));
  return [...a,...e].sort((p,q)=>q.at-p.at).slice(0,40).map(({alert:x,event:y})=>x?
    h('div.item'+(x.ended?'':'.hot'),x.snapshot?h('button',{onclick:()=>x.clip?play({id:x.clip,camera:x.camera,start:x.started}):zoom('/snapshots/'+x.snapshot,x.camera+', '+stamp(x.started)),'aria-label':'Open: '+x.what},h('img',{src:'/snapshots/'+x.snapshot,alt:''})):h('div.ph'),
      h('div',h('b',x.what),h('small',x.camera+', '+stamp(x.started)))):
    h('div.item',h('img.face',{src:'/faces/'+y.person+'.jpg',alt:''}),h('div',h('b',y.kind==='arrived'?y.name+' arrived':y.kind==='phone'?y.name+' on the phone for '+y.more+' min':y.known?y.name+', first time seen':'Someone unknown: '+y.name),h('small',camName(y.slot)+', '+stamp(y.at)))))}
pages.live=()=>{const wall=h('div.wall'),feed=h('aside.feed',{'aria-label':'Latest'}),list=h('div'),feeds=new Map;feed.append(h('h2','Latest'),list);let key='';
  const none=h('div.gone',{style:'position:static;height:100%'},h('b','No cameras yet'),h('p',{style:'margin:6px 0 16px'},'Add a CCTV camera or the webcam on this computer.'),h('p',h('button.main',{onclick:addCamera},'Add camera')));
  return{wide:true,el:h('div.live',h('div.wallbox',h('div.head',h('h1','Cameras'),h('button',{onclick:addCamera},'Add camera')),wall),feed),
    tick(){for(const [s,f] of feeds)if(!cam(s)){f.close();f.root.remove();feeds.delete(s)}
      for(const c of S.cameras){let f=feeds.get(c.slot);if(!f){f=new Feed(c.slot);feeds.set(c.slot,f);wall.append(f.root)}f.update(c)}
      const n=S.cameras.length,cols=n<2?1:n<5?2:n<7?3:4;wall.style.gridTemplateColumns=`repeat(${cols},minmax(0,1fr))`;wall.style.gridTemplateRows=`repeat(${Math.max(1,Math.ceil(n/cols))},minmax(0,1fr))`;
      if(!n&&S.site!==undefined){if(!none.isConnected)wall.append(none)}else none.remove();
      const k=JSON.stringify([S.history.map(a=>[a.id,a.ended,a.snapshot,a.clip,a.what]),S.events]);if(k!==key){key=k;const i=feedItems();list.replaceChildren(...(i.length?i:[h('p.dim','Alerts and arrivals appear here.')]))}},
    close(){feeds.forEach(f=>f.close())}}};

pages.camera=slot=>{slot=+slot;const c=cam(slot);if(!c)return{el:h('p.empty','This camera is no longer here. ',h('a.btn',{href:'#live'},'All cameras'))};
  const f=new Feed(slot,true),set=b=>post('/api/cameras/'+slot,b).then(tick).catch(oops);
  const guard=h('input',{type:'checkbox',onchange:e=>set({armed:e.target.checked})}),pets=h('input',{type:'checkbox',onchange:e=>set({animals:e.target.checked})}),who=h('input',{type:'checkbox',onchange:e=>set({people:e.target.checked})});
  const area=h('button','Draw area'),ign=h('button','Ignore an area'),whole=h('button',{onclick:()=>set({zone:[[0,0],[1,0],[1,1],[0,1]]})},'Whole picture'),clear=h('button.plain',{onclick:()=>set({masks:[]})},'Clear ignored areas'),cancel=h('button.plain',{onclick:()=>stop()},'Cancel'),hint=h('small');
  const stop=()=>{f.draw=null;f.root.classList.remove('drawing');show();f.shapes()};
  const show=()=>{const n=f.draw?.length,on=!!f.draw;area.hidden=on&&f.masking;ign.hidden=on&&!f.masking;whole.hidden=on;cancel.hidden=!on;clear.hidden=on||!cam(slot)?.masks.length;
    const b=f.masking?ign:area;area.textContent='Draw area';ign.textContent='Ignore an area';area.className=ign.className='';area.disabled=ign.disabled=false;
    if(on){b.textContent='Save area';b.className='main';b.disabled=n<3}hint.textContent=on?(n<3?'Click the corners on the picture. '+(3-n)+' more needed.':'Add more corners, or save.'):''};
  const sketch=m=>async()=>{if(!f.draw){f.draw=[];f.masking=m;f.root.classList.add('drawing');show();f.shapes();return}const p=f.draw;await set(m?{masks:[...cam(slot).masks,p]}:{zone:p});stop()};
  area.onclick=sketch(false);ign.onclick=sketch(true);f.ondraw=show;
  const q=h('input',{placeholder:'What is happening here?','aria-label':'Question about this camera',maxLength:300}),ab=h('button','Ask'),ans=h('p',{role:'status',style:'margin-top:10px'});
  const ask=h('form.askbox',{onsubmit:async e=>{e.preventDefault();ab.disabled=true;ans.textContent='Looking…';try{ans.textContent=(await post('/api/cameras/'+slot+'/ask',{question:q.value})).answer}catch(x){ans.textContent=x.message}ab.disabled=false}},q,ab);
  const when=h('select',{onchange:hours},h('option',{value:''},'All day'),h('option',{value:'1'},'Only between these times')),from=h('input',{type:'time',value:c.hours?.[0]||'22:00',onchange:hours}),to=h('input',{type:'time',value:c.hours?.[1]||'06:00',onchange:hours}),times=h('div.pair',{style:'margin:-4px 0 14px'},h('label.field',{style:'margin:0'},h('span','From'),from),h('label.field',{style:'margin:0'},h('span','Until'),to));
  when.value=c.hours?'1':'';function hours(){times.hidden=!when.value;set({hours:when.value?[from.value,to.value]:null})}times.hidden=!c.hours;
  const dwell=h('select',{onchange:e=>set({dwell:+e.target.value})},[[0,'At once'],[5,'After 5 seconds'],[15,'After 15 seconds'],[30,'After 30 seconds'],[60,'After 1 minute'],[300,'After 5 minutes']].map(([v,t])=>h('option',{value:v},t)));dwell.value=c.dwell;
  const rec=h('select',{onchange:e=>set({record:e.target.value})},h('option',{value:'alerts'},'Alerts only'),h('option',{value:'always'},'Non-stop'),h('option',{value:'off'},'Nothing'));rec.value=c.record;
  const name=h('input',{value:c.name,maxLength:40,onchange:e=>e.target.value.trim()&&set({name:e.target.value})}),title=h('h1',c.name),warn=h('p.err',{hidden:true}),facts=h('small');
  const box=(i,t,s)=>h('label.check',i,h('span',t,s?h('small',s):null));
  const whoRow=box(who,'Recognise people','Shows names and gives strangers an ID'),panel=h('aside.panel',
    h('section',h('h2','Restricted area'),box(guard,'Alert when someone is in this area','People you allow here do not trigger it'),h('div.row',area,whole,ign,clear,cancel),hint,
      h('div',{style:'margin-top:16px'},h('label.field',h('span','Restricted hours'),when),times,h('label.field',h('span','Alert'),dwell),box(pets,'Alert for animals too'))),
    h('section',h('h2','Ask about this picture'),ask,ans,h('small','Answers are written by AI and can be wrong.')),
    h('section',h('h2','Camera'),whoRow,h('label.field',h('span','Record'),rec),h('label.field',h('span','Name'),name),facts,
      h('div.row',{style:'margin-top:12px'},h('button.risk',{onclick:async()=>{if(await sure('Remove '+cam(slot).name+'?','It stops being watched. Its recordings stay until they are deleted.','Remove camera')){await post('/api/cameras/'+slot,null,'DELETE').catch(oops);location.hash='live'}}},'Remove camera'))));
  show();
  return{wide:true,el:h('div.one',h('div.stage',h('div.head',{style:'margin:0'},title,h('a.btn',{href:'#live'},'All cameras')),warn,f.root),panel),
    tick(){const c=cam(slot);if(!c)return;f.update(c);title.textContent=c.name;guard.checked=c.armed;pets.checked=c.animals;who.checked=c.people;whoRow.hidden=!S.knows;warn.hidden=!c.warning;warn.textContent=c.warning;facts.textContent=c.source+(c.size?', '+c.size[0]+' × '+c.size[1]:'')+(c.online?', '+c.fps+' checks a second':'');if(!f.draw)show()},
    close(){f.close()}}};

pages.alerts=()=>{const body=h('tbody'),none=h('p.empty','No alerts yet. When someone enters a restricted area, it appears here with a picture and a video.');let key='';
  return{el:h('div',h('div.head',h('h1','Alerts'),h('a.btn',{href:'http://localhost:8080/api/alerts.csv'},'Download log')),none,h('div.scroll',h('table',body))),
    tick(){const k=JSON.stringify(S.history)+S.active.length;if(k===key)return;key=k;none.hidden=!!S.history.length;
      body.replaceChildren(...S.history.map(a=>h('tr',h('td',{style:'width:106px'},a.snapshot?h('button.shot',{onclick:()=>zoom('/snapshots/'+a.snapshot,a.what+', '+a.camera+', '+stamp(a.started)),'aria-label':'Open picture'},h('img',{src:'/snapshots/'+a.snapshot,alt:'',loading:'lazy'})):null),
        h('td',h('b',{style:a.ended?'':'color:#ff8d85'},a.what),h('div',h('small',a.camera+', '+stamp(a.started)+(a.ended?', lasted '+span(a.ended-a.started):', happening now'))),a.text?h('div',{style:'max-width:62ch',title:'Written by AI, can be wrong'},h('small','AI: '+a.text)):null),
        h('td.n',a.clip?h('button',{onclick:()=>play({id:a.clip,camera:a.camera,start:a.started})},'Watch'):null))))}}};

function places(chosen){ // where someone may be
  const all=h('input',{type:'checkbox',checked:chosen===null}),boxes=S.cameras.map(c=>[c.slot,h('input',{type:'checkbox',checked:chosen===null||chosen.includes(c.slot)}),c.name]);
  const list=h('div',{style:'margin-left:27px'},boxes.map(([,i,n])=>h('label.check',i,h('span',n))));list.hidden=all.checked;all.onchange=()=>list.hidden=all.checked;
  return{el:h('div',{style:'margin-bottom:14px'},h('p.dim',{style:'margin-bottom:8px;font-size:14px'},'Allowed in restricted areas'),h('label.check',all,h('span','Everywhere')),list),value:()=>all.checked?null:boxes.filter(([,i])=>i.checked).map(([s])=>s)}}
const AGREED='This person knows about this and agreed to be recognised';
function editPerson(p,done){const fresh=!p,naming=p&&!p.known,name=h('input',{value:p&&p.known?p.name:'',maxLength:60,required:true,autocomplete:'off'}),role=h('input',{value:p?.role||'',maxLength:60,placeholder:S.site==='home'?'Family, friend, cleaner':'Manager, packing, visitor',autocomplete:'off'}),pl=places(p&&p.known?p.places:null),pics=h('input',{type:'file',accept:'image/*',multiple:true}),ok=h('input',{type:'checkbox'}),err=h('p.err',{role:'alert'}),go=h('button.main',fresh?'Add person':'Save');
  dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();err.textContent='';go.disabled=true;try{let note='';
      if(fresh){const d=new FormData;d.append('name',name.value);d.append('role',role.value);d.append('agreed',ok.checked?'1':'');d.append('places',JSON.stringify(pl.value()));[...pics.files].forEach(f=>d.append('photos',f));const j=await post('/api/people',d);note=j.problems.join('\n')}
      else{const j=await post('/api/people/'+p.id,{name:name.value,role:role.value,places:pl.value(),agreed:ok.checked});if(pics.files.length){const d=new FormData;[...pics.files].forEach(f=>d.append('photos',f));note=(await post('/api/people/'+j.id+'/photos',d)).problems.join('\n')}}
      shut();toast(note||(fresh?name.value+' was added.':'Saved.'));done()}catch(x){err.textContent=x.message}go.disabled=false}},
    h('h2',fresh?'Add person':naming?'Who is '+p.name+'?':p.name),naming?h('div.row',{style:'margin-bottom:16px'},h('img',{src:'/faces/'+p.id+'.jpg',alt:'',style:'width:96px;border-radius:6px'})):null,
    h('label.field',h('span','Name'),name),h('label.field',h('span','Role'),role),pl.el,h('label.field',h('span',fresh?'3 to 5 clear pictures of their face':'Add more pictures (optional)'),pics),
    p?.known?null:h('label.check',ok,h('span',AGREED)),err,h('div.end',h('button',{type:'button',onclick:shut},'Cancel'),go)))}
pages.people=()=>{const known=h('div.people'),vis=h('div.people'),kh=h('h2','People you know'),vh=h('div.head',{style:'margin-bottom:10px'},h('h2',{style:'margin:0 auto 0 0'},'Visitors'),h('button.plain',{onclick:async()=>{if(await sure('Delete all visitors?','Their faces and history are deleted. If they come back they get a new ID.','Delete all')){await post('/api/people/forget-visitors').catch(oops);load()}}},'Delete all visitors'));
  const off=h('p.empty','People are not recognised in a public place. Change the type of place in Settings to use this.'),none=h('p.empty','Nobody yet. Add people with a few pictures of their face, or name a visitor after a camera has seen them.');
  const row=p=>h('div.person',h('img',{src:'/faces/'+p.id+'.jpg',alt:''}),h('div',h('b',p.name),h('div',h('small',p.known?[p.role,p.places===null?'Allowed everywhere':p.places.length?'Allowed: '+p.places.map(camName).join(', '):'Not allowed in restricted areas'].filter(Boolean).join(' · '):p.visits+(p.visits===1?' visit':' visits'))),h('div',h('small',stamp(p.last)+(p.last&&p.slot?', '+camName(p.slot):'')))),
    h('div.row',h('button',{onclick:()=>editPerson(p,load)},p.known?'Edit':'Name this person'),h('button.plain',{onclick:async()=>{if(await sure('Delete '+p.name+'?','Their face data, times and history are deleted for good.','Delete')){await post('/api/people/'+p.id,null,'DELETE').catch(oops);load()}}},'Delete')));
  async function load(){const all=await get('/api/people').catch(e=>(oops(e),[])),k=all.filter(p=>p.known),v=all.filter(p=>!p.known);known.replaceChildren(...k.map(row));vis.replaceChildren(...v.map(row));kh.hidden=!k.length;vh.hidden=!v.length;none.hidden=!!(k.length||v.length)}
  load();const t=setInterval(()=>{if(!$('#dlg').open)load()},5000);
  return{el:h('div',h('div.head',h('h1','People'),h('button.main',{onclick:()=>editPerson(null,load)},'Add person')),h('p.lead','Each person has one ID. Name someone once and every camera knows them. Visitors who do not come back are deleted after 30 days.'),off,none,kh,known,vh,vis),tick(){off.hidden=S.knows},close(){clearInterval(t)}}};

pages.report=()=>{const day=h('input',{type:'date','aria-label':'Day',value:new Date().toLocaleDateString('sv')}),body=h('tbody'),none=h('p.empty'),tab=h('div.scroll',h('table',h('thead',h('tr',h('th','Person'),h('th','First seen'),h('th','Last seen'),h('th.n','Time on camera'),h('th.n','Phone in view'),h('th','Where'))),body));let rows=[];
  async function load(){const j=await get('/api/report?day='+day.value).catch(e=>(oops(e),{rows:[]}));rows=j.rows;tab.hidden=!rows.length;none.hidden=!!rows.length;none.textContent=j.on?'Nobody you named was seen on this day.':'The time report is off. You can turn it on in Settings.';
    body.replaceChildren(...rows.map(r=>h('tr',h('td',h('b',r.name),r.role?h('div',h('small',r.role)):null),h('td',clock(r.first)),h('td',clock(r.last)),h('td.n',span(r.seconds)),h('td.n',span(r.phone)),h('td',h('small',Object.entries(r.places).map(([s,n])=>camName(+s)+' '+span(n)).join(', '))))))}
  const csv=()=>{const q=v=>'"'+String(v).replace(/"/g,'""').replace(/^([=+\-@])/,"'$1")+'"',t=[['Person','Role','First seen','Last seen','Minutes on camera','Minutes phone in view'],...rows.map(r=>[r.name,r.role,clock(r.first),clock(r.last),Math.round(r.seconds/60),Math.round(r.phone/60)])].map(r=>r.map(q).join(',')).join('\r\n');const a=h('a',{href:URL.createObjectURL(new Blob(['\ufeff'+t],{type:'text/csv'})),download:'arivien-'+day.value+'.csv'});a.click();URL.revokeObjectURL(a.href)};
  day.onchange=load;load();
  return{el:h('div',h('div.head',h('h1','Time report'),day,h('button',{onclick:csv},'Download')),h('p.lead','Time in front of a camera, for people you named. It cannot tell whether someone is working: away from the camera is not idle, and a phone can be for work. Talk to the person before drawing conclusions.'),none,tab)}};

pages.recordings=()=>{const c=h('select',{'aria-label':'Camera'},h('option',{value:''},'All cameras'),S.cameras.map(c=>h('option',{value:c.slot},c.name))),k=h('select',{'aria-label':'Type'},h('option',{value:''},'Everything'),h('option',{value:'alert'},'Alerts only'),h('option',{value:'always'},'Non-stop only')),d=h('input',{type:'date','aria-label':'Day'}),out=h('div.cards'),used=h('p.dim',{style:'margin:-6px 0 18px'});
  async function load(){const q=new URLSearchParams;if(c.value)q.set('slot',c.value);if(k.value)q.set('kind',k.value);if(d.value)q.set('day',d.value);const j=await get('/api/clips?'+q).catch(e=>(oops(e),null));if(!j)return;
    used.textContent=size(j.used)+' of '+size(j.limit)+' used. The oldest videos are deleted first; change the limit in Settings.';
    out.replaceChildren(...j.clips.map(v=>h('div.card',h('button.shot',{onclick:()=>play(v,j.clips),'aria-label':'Play '+v.camera+', '+stamp(v.start)},h('img',{src:'/clips/'+v.id+'.jpg',alt:'',loading:'lazy'})),h('div.in',h('b',v.camera),h('small',(v.kind==='alert'?'Alert, ':'')+stamp(v.start)+', '+span(v.end-v.start)),h('div.row',h('button',{'aria-pressed':!!v.keep,title:'Kept videos are never deleted automatically',onclick:()=>post('/api/clips/'+v.id,{keep:!v.keep}).then(load).catch(oops)},v.keep?'Kept':'Keep'),h('button.plain',{onclick:async()=>{if(await sure('Delete this video?','It cannot be brought back.','Delete'))post('/api/clips/'+v.id,null,'DELETE').then(load).catch(oops)}},'Delete'))))));
    if(!j.clips.length)out.append(h('p.empty','No recordings here. A video appears a few seconds after an alert ends.'));if(j.more)out.append(h('p.empty',j.more+' older videos. Choose a day to see them.'))}
  c.onchange=k.onchange=d.onchange=load;load();return{el:h('div',h('div.head',h('h1','Recordings'),c,k,d),used,out)}};

pages.search=()=>{const q=h('input',{placeholder:'Man in a blue shirt','aria-label':'What to look for',style:'flex:1 1 260px'}),t=h('select',{'aria-label':'Time'},[['0','Any time'],['1','Last hour'],['24','Last 24 hours'],['168','Last 7 days']].map(([v,x])=>h('option',{value:v},x))),out=h('div.cards');
  async function find(){const rows=await get('/api/search?q='+encodeURIComponent(q.value.trim())+'&hours='+t.value).catch(e=>(oops(e),[]));out.replaceChildren(...rows.map(x=>h('div.card.contain',h('button.shot',{onclick:()=>zoom('/sightings/'+x.id+'.jpg',x.camera+', '+stamp(x.at)),'aria-label':'Open picture'},h('img',{src:'/sightings/'+x.id+'.jpg',alt:x.name||x.label,loading:'lazy'})),h('div.in',h('b',cap(x.name||x.label)),h('small',x.camera+', '+stamp(x.at))))));if(!rows.length)out.append(h('p.empty','Nothing saved yet. One picture is kept per visit.'))}
  find();return{el:h('div',h('div.head',h('h1','Search'),h('button.plain',{onclick:async()=>{if(await sure('Delete every saved picture?','This clears the search history. It cannot be undone.','Delete all')){await post('/api/forget').catch(oops);find()}}},'Delete all pictures')),h('p.lead','Describe what you are looking for. The closest matches come first, so check the pictures: there is always a closest match, even if it was never there.'),h('form.row',{style:'margin-bottom:20px',onsubmit:e=>{e.preventDefault();find()}},q,t,h('button.main','Search')),out)}};

pages.objects=()=>{const res=h('div',{'aria-live':'polite'}),list=h('div.cards'),input=h('input.sr',{type:'file',accept:'image/*',multiple:true}),drop=h('label.drop',input,h('b','Choose photos or drop them here'),'They are checked on this computer and not kept');
  async function test(files){for(const f of files){const left=h('div','Checking '+f.name+'…'),right=h('div');res.prepend(h('div.result',left,right));const send=x=>{const d=new FormData;d.append('photo',f);if(x)d.append('question',x+' Answer briefly, using only what is visible.');return post('/api/test',d)};
    try{const j=await send();left.replaceChildren(h('img',{src:j.picture,alt:'Result for '+f.name}));const q=h('input',{placeholder:'Ask about this picture','aria-label':'Question about '+f.name}),a=h('p',{style:'margin-top:10px'});
      right.append(h('p',j.text||''),h('small','Written by AI, can be wrong'),h('ul',j.objects.length?j.objects.map(o=>h('li',h('b',cap(o.name||o.label)),' '+Math.round(o.score*100)+'%'+(o.taught?', taught by you':o.name?' ('+o.label+')':''))):h('li','Nothing recognised in this picture.')),h('form.askbox',{style:'margin-top:14px',onsubmit:async e=>{e.preventDefault();if(!q.value.trim())return;a.textContent='Looking…';try{a.textContent=(await send(q.value)).text||'No answer. Try again.'}catch(x){a.textContent=x.message}}},q,h('button','Ask')),a)}catch(x){left.textContent=x.message}}}
  input.onchange=()=>{test([...input.files]);input.value=''};drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};drop.ondragleave=()=>drop.classList.remove('over');drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');test([...e.dataTransfer.files])};
  async function load(){const rows=await get('/api/taught').catch(()=>[]);list.replaceChildren(...rows.map(x=>h('div.card.contain',h('img',{src:'/taught/'+x.id+'.jpg',alt:''}),h('div.in',h('b',x.name),h('small',x.count+(x.count===1?' picture':' pictures')),h('div.row',h('button.plain',{onclick:async()=>{if(await sure('Forget '+x.name+'?','Its pictures are deleted.','Forget'))post('/api/unteach',{name:x.name}).then(load).catch(oops)}},'Forget'))))))}
  function teach(){const n=h('input',{required:true,maxLength:40,placeholder:'Mittu'}),p=h('input',{type:'file',accept:'image/*',multiple:true,required:true}),err=h('p.err',{role:'alert'}),go=h('button.main','Teach');dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();go.disabled=true;err.textContent='Learning…';const d=new FormData;d.append('name',n.value);[...p.files].forEach(f=>d.append('photos',f));try{const j=await post('/api/teach',d);shut();toast('Learned '+n.value+' as: '+j.kinds.join(', ')+'.'+(j.kinds.length>1?' Those are different things, so check the pictures.':'')+(j.problems.length?'\n'+j.problems.join('\n'):''));load()}catch(x){err.textContent=x.message}go.disabled=false}},h('h2','Teach a pet, vehicle or object'),h('label.field',h('span','Name'),n),h('label.field',h('span','5 to 10 clear pictures from different angles'),p),err,h('div.end',h('button',{type:'button',onclick:shut},'Cancel'),go)))}
  load();return{el:h('div',h('div.head',h('h1','Pets and objects'),h('button.main',{onclick:teach},'Teach something new')),h('p.lead','Give your dog, parrot or van a name and the cameras will use it. To add people, use the People screen.'),list,h('h2',{style:'margin-top:28px'},'Try it on your own photos'),drop,res)}};

const SITES=[['home','Home','Knows your family and pets. Tells you when they arrive and when a stranger comes.'],['work','Workplace','Office, shop, factory or lab. Knows your staff and where each may go. Alerts for strangers and people in the wrong place.'],['public','Public place','Mall, street or reception. Nobody is recognised and no face data is kept. Alerts only for restricted areas.']];
const sites=now=>h('div.choice',SITES.map(([v,t,d])=>h('label',h('input',{type:'radio',name:'site',value:v,checked:v===now}),h('span',h('b',t),h('br'),h('small',d)))));
pages.settings=()=>{const el=h('div.form');(async()=>{const s=await get('/api/settings'),clips=await get('/api/clips'),set=b=>post('/api/settings',b).then(()=>{toast('Saved.');tick()}).catch(e=>{oops(e);go(true)});
    const pick=sites(s.site);pick.onchange=async e=>{const v=e.target.value;if(v==='public'&&!await sure('Change to a public place?','Recognition stops and all numbered visitors are deleted. People you named stay in the list.','Change'))return go(true);await set({site:v});go(true)};
    const gb=clips.limit/1e9,lim=h('select',{onchange:async e=>{const n=+e.target.value;if(n>=gb||await sure('Use at most '+n+' GB?','If more is used now, the oldest videos are deleted.','Change limit'))await post('/api/clips/limit',{gb:n}).then(()=>toast('Saved.')).catch(oops);go(true)}},[...new Set([1,3,5,10,25,50,100,250,500,1000,gb])].sort((a,b)=>a-b).map(n=>h('option',{value:n},n+' GB')));lim.value=gb;
    const box=(on,t,d,f)=>h('label.check',h('input',{type:'checkbox',checked:on,onchange:f}),h('span',t,h('small',d))),min=h('select',{onchange:e=>set({phone_minutes:+e.target.value})},[2,5,10,15,30].map(n=>h('option',{value:n},n+' minutes')));min.value=s.phone_minutes;
    const report=async e=>{if(!e.target.checked)return set({report:false}).then(()=>go(true));e.target.checked=false;const ok=await sure('Turn on the time report?','It records how long each named person is on camera and has a phone in view. In many places the law says staff must be told first, and some need their agreement or a stated reason. Only continue if your staff have been told.','My staff have been told');if(ok)await set({report:true,told:true});go(true)};
    el.append(h('section',h('h2','What kind of place is this?'),pick),
      s.site&&s.site!=='public'?h('section',h('h2','People'),s.faces?null:h('p.err','The face models are missing. Run install.bat again.'),box(s.visitors,'Give strangers an ID','A stranger seen twice keeps the same number. Deleted after 30 days without a visit.',e=>set({visitors:e.target.checked})),s.site==='work'?box(s.report,'Time report','Time on camera and phone use, for people you named.',report):null,s.site==='work'&&s.report?h('label.field',h('span','Mention it when a phone is in view for'),min):null):null,
      h('section',h('h2','Notifications on this computer'),h('div.row',h('button',{onclick:sound},audio?'Alarm sound is on':'Turn on alarm sound'),'Notification'in window?h('button',{disabled:Notification.permission==='granted',onclick:async()=>{await Notification.requestPermission();go(true)}},Notification.permission==='granted'?'Desktop messages are on':'Turn on desktop messages'):null)),
      h('section',h('h2','Storage'),h('label.field',h('span','Use at most this much for recordings ('+size(clips.free)+' free now)'),lim),box(s.sightings,'Keep pictures for Search','One picture per visit, newest 3,000.',e=>set({sightings:e.target.checked}))))})().catch(oops);
  return{el:h('div',h('div.head',h('h1','Settings')),el)}};
function sound(){if(audio){audio.close();audio=null}else audio=new AudioContext;go(true)}

/* ---------------- add camera, first start */
function addCamera(){const f={},inp=(k,l,a={})=>h('label.field',h('span',l),f[k]=h('input',{autocomplete:'off',...a})),brand=h('select',[['hikvision','Hikvision'],['dahua','Dahua or CP Plus'],['tapo','TP-Link Tapo'],['url','Other, I have the stream address'],['webcam','Webcam on this computer']].map(([v,t])=>h('option',{value:v},t))),sharp=h('select',h('option',{value:''},'Smooth: light, best for many cameras'),h('option',{value:'1'},'Sharp: sees further, needs more power'));
  const ip=h('div',inp('host','IP address',{placeholder:'192.168.1.64'}),h('div.pair',inp('user','User name'),inp('password','Password',{type:'password',autocomplete:'new-password'})),h('label.field',h('span','Picture'),sharp)),url=inp('url','Stream address',{placeholder:'rtsp://user:password@192.168.1.64:554/stream'}),idx=inp('index','Webcam number',{type:'number',min:0,max:9,value:0}),err=h('p.err',{role:'alert'}),name=inp('name','Name',{placeholder:'Back gate',maxLength:40});
  brand.onchange=()=>{const b=brand.value;ip.hidden=b==='url'||b==='webcam';url.hidden=b!=='url';idx.hidden=b!=='webcam'};brand.onchange();
  dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();const b=brand.value,d={name:f.name.value,brand:b};if(b==='webcam')Object.assign(d,{kind:'webcam',index:+f.index.value});else if(b==='url')d.url=f.url.value||'-';else Object.assign(d,{host:f.host.value,user:f.user.value,password:f.password.value,sharp:!!sharp.value});
    try{const j=await post('/api/cameras',d);shut();await tick();location.hash='camera/'+j.slot}catch(x){err.textContent=x.message}}},h('h2','Add camera'),name,h('label.field',h('span','Type'),brand),ip,url,idx,err,h('div.end',h('button',{type:'button',onclick:shut},'Cancel'),h('button.main','Add camera'))))}
let asked=false;
function welcome(){asked=true;const c=sites('home');dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();await post('/api/settings',{site:c.querySelector(':checked').value}).catch(oops);shut();tick()}},h('h2','Where will you use Arivien?'),h('p.dim','You can change this later in Settings.'),c,h('div.end',h('button.main','Continue')))).oncancel=e=>e.preventDefault()}

/* ---------------- running */
function go(force){const [p,...a]=(location.hash.slice(1)||'live').split('/'),key=location.hash;if(!force&&key===route&&shown)return;route=key;shown?.close?.();shown=(pages[p]||pages.live)(...a);const m=$('#page');m.classList.toggle('wide',!!shown.wide);m.replaceChildren(shown.el);m.scrollTop=0;
  document.querySelectorAll('#side a').forEach(x=>x.getAttribute('href')==='#'+(p==='camera'?'live':p)?x.setAttribute('aria-current','page'):x.removeAttribute('aria-current'));shown.tick?.()}
let busy=false,told=null,ringing=false;
async function tick(){if(busy)return;busy=true;try{S=await get('/api/state');news();
    const on=S.cameras.filter(c=>c.online).length,bad=!S.engine?'The alert engine is not running. There are no alerts.':!S.detecting?'Detection has stopped. Nothing is being watched.':'';
    $('#health').textContent=bad||on+' of '+S.cameras.length+(S.cameras.length===1?' camera':' cameras')+' live';$('#health').className=bad?'bad':'';
    $('#nav-people').hidden=S.site==='public';$('#nav-report').hidden=S.site!=='work';
    const open=S.active.filter(a=>!a.acked),b=$('#banner'),a=open.find(x=>x.severity==='critical')||open[0];b.hidden=!a;ringing=!!a;$('#n-alerts').hidden=!open.length;$('#n-alerts').textContent=open.length;
    if(a){b.children[0].textContent=a.what;b.children[1].textContent=a.camera+', '+clock(a.started)+(open.length>1?' and '+(open.length-1)+' more':'');$('#b-show').hidden=!a.slot;$('#b-show').onclick=()=>location.hash='camera/'+a.slot}
    document.title=a?'Alert: '+a.what:'Arivien';if(S.site===null&&!asked)welcome();shown?.tick?.()}
  catch(e){$('#health').textContent='Arivien has stopped. Start it again with start.bat.';$('#health').className='bad';S.cameras.forEach(c=>c.online=false);shown?.tick?.();if(!(e instanceof TypeError))console.error(e)}busy=false}
function news(){ // tell about things that are new since the page was opened
  const ids=new Set([...S.active.map(a=>'a'+a.id),...S.events.map(e=>'e'+e.id)]);if(told){for(const a of S.active)if(!told.has('a'+a.id))notify(a.what,a.camera);
    for(const e of S.events)if(!told.has('e'+e.id)){const t=e.kind==='arrived'?e.name+' arrived':e.kind==='phone'?e.name+' has had a phone in view for '+e.more+' minutes':'Someone unknown: '+e.name;toast(t+', '+camName(e.slot));if(e.kind!=='phone')notify(t,camName(e.slot))}for(const i of ids)told.add(i)}else told=ids}
function notify(t,b){if('Notification'in window&&Notification.permission==='granted'&&document.hidden)new Notification(t,{body:b})}
setInterval(()=>{if(!ringing||!audio)return;for(const [f,t] of [[880,0],[660,.18]]){const o=audio.createOscillator(),g=audio.createGain();o.frequency.value=f;g.gain.value=.15;o.connect(g).connect(audio.destination);o.start(audio.currentTime+t);o.stop(audio.currentTime+t+.15)}},900);
$('#b-ack').onclick=()=>post('/api/ack').then(tick).catch(oops);
window.onhashchange=()=>go();
tick().then(()=>{go();setInterval(tick,400)});
