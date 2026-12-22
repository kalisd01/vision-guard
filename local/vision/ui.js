'use strict';
const $=s=>document.querySelector(s);
// h('div.card',{onclick},child,…): text is always added as text, never as HTML.
function h(tag,a,...kids){const [t,...cls]=tag.split('.'),e=document.createElement(t);if(cls.length)e.className=cls.join(' ');
  if(a&&(typeof a!=='object'||a instanceof Node||Array.isArray(a))){kids.unshift(a);a=null}
  for(const k in a||{}){const v=a[k];if(v==null||v===false)continue;if(k.startsWith('on'))e[k]=v;else if(k in e&&k!=='list'&&k!=='form')e[k]=v;else e.setAttribute(k,v===true?'':v)}
  e.append(...kids.flat().filter(x=>x!=null&&x!==false));return e}
const SVG='http://www.w3.org/2000/svg';
function ico(n){const s=document.createElementNS(SVG,'svg'),u=document.createElementNS(SVG,'use');u.setAttribute('href','#i-'+n);s.setAttribute('aria-hidden','true');s.append(u);return s}
async function get(u){const r=await fetch(u);if(!r.ok)throw Error((await r.json().catch(()=>({}))).error||'That did not work. Try again.');return r.json()}
async function post(u,b,method='POST'){const f=b instanceof FormData;
  const r=await fetch(u,{method,headers:{'X-Arivien-Action':'1',...(f?{}:{'Content-Type':'application/json'})},body:f?b:b?JSON.stringify(b):undefined});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw Error((j.error||'That did not work. Try again.')+(j.code?' (Handbook '+j.code+')':''));return j}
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
function dialog(big,...kids){const d=$('#dlg');d.className=big?'big':'';d.onclose=d.oncancel=null;d.replaceChildren(...kids.flat());if(!d.open)d.showModal();return d}
const shut=()=>$('#dlg').close();
function sure(title,text,yes,good){return new Promise(ok=>{const d=dialog(false,h('h2',title),h('p.dim',text),h('div.end',h('button',{onclick:shut},'Cancel'),h(good?'button.main':'button.risk',{onclick:()=>{ok(true);shut()}},yes)));d.onclose=()=>ok(false)})}
function play(c,list=[]){const v=h('video',{controls:true,autoplay:true,src:'/clips/'+c.id+'.mp4'}),p=h('small.first',c.camera+', '+stamp(c.start));let now=c;const dl=h('a.btn',{href:'/clips/'+c.id+'.mp4?download',download:''},'Download');
  // Non-stop recordings carry on with the next minute.
  v.onended=()=>{const n=list.filter(x=>x.kind==='always'&&x.slot===now.slot&&x.start>now.start).sort((a,b)=>a.start-b.start)[0];if(now.kind==='always'&&n&&n.start-now.end<5){now=n;v.src='/clips/'+n.id+'.mp4';dl.href=v.src+'?download';p.textContent=n.camera+', '+stamp(n.start)}};
  const d=dialog(true,v,h('div.end',p,dl,h('button.main',{onclick:shut},'Close')));d.onclose=()=>{v.pause();v.removeAttribute('src');v.load()}}
const zoom=(src,text)=>dialog(true,h('img.full',{src,alt:text||'Picture'}),h('div.end',h('small.first',text||''),h('button.main',{onclick:shut},'Close')));

/* ---------------- one camera picture, used on the wall and on its own */
class Feed{
  constructor(slot,big){this.slot=slot;this.big=big;this.draw=null;
    this.canvas=h('canvas');this.svg=document.createElementNS(SVG,'svg');this.svg.setAttribute('viewBox','0 0 100 100');this.svg.setAttribute('preserveAspectRatio','none');this.marks=new Map;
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
      const n=S.cameras.length;if(!cam(this.slot)?.online||document.hidden){await new Promise(r=>setTimeout(r,300));continue}
      try{const r=await fetch('/api/cameras/'+this.slot+'/frame.jpg?w='+(n<3||this.big?1280:n<7?800:560));if(!r.ok)throw 0;
        const objs=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(r.headers.get('X-Objects')),c=>c.charCodeAt(0)))),pic=await createImageBitmap(await r.blob());
        if(this.canvas.width!==pic.width||this.canvas.height!==pic.height){this.canvas.width=pic.width;this.canvas.height=pic.height;this.layout()}
        this.canvas.getContext('2d').drawImage(pic,0,0);pic.close();this.label(objs);this.onobjects?.(objs)}
      catch{await new Promise(r=>setTimeout(r,500))}
      await new Promise(r=>setTimeout(r,Math.max(8,(this.big||n<3?40:n<7?90:180)-(performance.now()-t))))}}
  label(objs){const things=this.big||S.cameras.length<3;
    const seen=new Set;for(const o of objs)if(things||o.label==='person'||o.bad){seen.add(o.id);const [x0,y0,x1,y1]=o.box,person=o.label==='person';
      const text=person?(o.who==='checking'?'Checking…':o.who==='unknown'?'Unknown':o.name||'Person'):cap(o.name||o.label);
      let b=this.marks.get(o.id);if(!b){b=h('div',h('span'));this.marks.set(o.id,b);this.boxes.append(b)} // the same element moves along with a person
      const cls='box'+(o.bad?' bad':person?(o.who&&o.who!=='checking'?' '+o.who:''):' thing')+(y0<.07?' in':'');if(b.className!==cls)b.className=cls;b.style.cssText=`left:${x0*100}%;top:${y0*100}%;width:${(x1-x0)*100}%;height:${(y1-y0)*100}%;z-index:${person?2:1}`;if(b.firstChild.textContent!==text)b.firstChild.textContent=text}
    for(const [i,b] of this.marks)if(!seen.has(i)){b.remove();this.marks.delete(i)}}
  shapes(){const c=cam(this.slot);if(!c)return;const out=[],add=(pts,cls)=>{const p=document.createElementNS(SVG,'polygon');p.setAttribute('class',cls);p.setAttribute('points',pts.map(q=>q[0]*100+','+q[1]*100).join(' '));out.push(p)};
    if(this.big)c.masks.forEach(m=>add(m,'ignored'));const whole=JSON.stringify(c.zone)==='[[0,0],[1,0],[1,1],[0,1]]';
    if(this.draw)add(this.draw,this.masking?'ignored':'zone');else if(c.armed&&!whole)add(c.zone,'zone'+(c.guarding?'':' idle'));
    for(const q of this.draw||[]){const d=document.createElementNS(SVG,'ellipse');d.setAttribute('cx',q[0]*100);d.setAttribute('cy',q[1]*100);d.setAttribute('rx',.6);d.setAttribute('ry',1);d.setAttribute('fill','#fff');out.push(d)}
    this.svg.replaceChildren(...out)}
  update(c){this.root.classList.toggle('off',!c.online);this.root.classList.toggle('alarm',S.active.some(a=>a.slot===c.slot));
    this.tag.children[1].textContent=c.name;this.tag.children[2].textContent=c.armed?(c.guarding?'Restricted':'Restricted from '+c.hours[0]):'';this.tag.children[3].hidden=!c.recording;
    this.gone.hidden=c.online;this.frame.hidden=!c.online;this.gone.children[1].textContent=(c.error||'Reconnecting…')+(c.code?' Handbook '+c.code+'.':'');if(!this.big)this.root.setAttribute('aria-label','Open '+c.name);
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
pages.live=()=>{const wall=h('div.wall'),here=h('div.now'),hh=h('h2','On camera now'),feed=h('aside.feed',{'aria-label':'Latest'}),list=h('div'),sum=h('small'),feeds=new Map;feed.append(hh,here,h('h2','Latest'),list);let key='',hkey='';
  const none=h('div.gone',{style:'position:static;height:100%'},h('b','No cameras yet'),h('p',{style:'margin:6px 0 16px'},'Add a CCTV camera or the webcam on this computer.'),h('p',h('button.main',{onclick:addCamera},'Add camera')));
  return{wide:true,el:h('div.live',h('div.wallbox',h('div.head',h('h1','Live',sum),h('button',{onclick:addCamera},ico('plus'),'Add camera')),wall),feed),
    tick(){for(const [s,f] of feeds)if(!cam(s)){f.close();f.root.remove();feeds.delete(s)}
      for(const c of S.cameras){let f=feeds.get(c.slot);if(!f){f=new Feed(c.slot);feeds.set(c.slot,f);wall.append(f.root)}f.update(c)}
      const n=S.cameras.length,cols=n<2?1:n<5?2:n<7?3:4;wall.style.gridTemplateColumns=`repeat(${cols},minmax(0,1fr))`;wall.style.gridTemplateRows=`repeat(${Math.max(1,Math.ceil(n/cols))},minmax(0,1fr))`;
      sum.textContent=S.today?(S.today===1?'1 alert today':S.today+' alerts today'):'No alerts today';
      const folk=new Map;for(const c of S.cameras)for(const o of c.objects)if(o.label==='person')folk.set(o.pid||c.slot+'.'+o.id,{o,c});const hk=JSON.stringify([...folk].map(([k,{o,c}])=>[k,o.name,o.who,c.name]));
      if(hk!==hkey){hkey=hk;hh.hidden=here.hidden=!folk.size;here.replaceChildren(...[...folk.values()].map(({o,c})=>h('div',{title:c.name},o.pid?h('img',{src:'/faces/'+o.pid+'.jpg',alt:''}):h('i','?'),o.pid?o.name:o.who==='checking'?'Checking…':o.who?'Unknown':'Person')))}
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
  const q=h('input',{placeholder:'What is happening here?','aria-label':'Question about this camera',maxLength:300}),why=h('p.why',{role:'status'}),ab=h('button','Ask'),ans=h('p',{role:'status',style:'margin-top:10px'});
  const ask=h('form.askbox',{onsubmit:async e=>{e.preventDefault();ab.disabled=true;ans.textContent='Looking…';try{ans.textContent=(await post('/api/cameras/'+slot+'/ask',{question:q.value})).answer}catch(x){ans.textContent=x.message}ab.disabled=false}},q,ab);
  const when=h('select',{onchange:hours},h('option',{value:''},'All day'),h('option',{value:'1'},'Only between these times')),from=h('input',{type:'time',value:c.hours?.[0]||'22:00',onchange:hours}),to=h('input',{type:'time',value:c.hours?.[1]||'06:00',onchange:hours}),times=h('div.pair',{style:'margin:-4px 0 14px'},h('label.field',{style:'margin:0'},h('span','From'),from),h('label.field',{style:'margin:0'},h('span','Until'),to));
  when.value=c.hours?'1':'';function hours(){times.hidden=!when.value;set({hours:when.value?[from.value,to.value]:null})}times.hidden=!c.hours;
  const dwell=h('select',{onchange:e=>set({dwell:+e.target.value})},[[0,'At once'],[5,'After 5 seconds'],[15,'After 15 seconds'],[30,'After 30 seconds'],[60,'After 1 minute'],[300,'After 5 minutes']].map(([v,t])=>h('option',{value:v},t)));dwell.value=c.dwell;
  const rec=h('select',{onchange:e=>set({record:e.target.value})},h('option',{value:'alerts'},'Alerts only'),h('option',{value:'always'},'Non-stop'),h('option',{value:'off'},'Nothing'));rec.value=c.record;
  const name=h('input',{value:c.name,maxLength:40,onchange:e=>e.target.value.trim()&&set({name:e.target.value})}),title=h('h1',c.name),warn=h('p.err',{hidden:true}),facts=h('small');
  const box=(i,t,s)=>h('label.check',i,h('span',t,s?h('small',s):null));
  const whoRow=box(who,'Recognise people','Shows names and gives strangers an ID'),panel=h('aside.panel',
    h('section',h('h2','Restricted area'),box(guard,'Alert when someone is in this area','People you allow here do not trigger it'),why,h('div.row',area,whole,ign,clear,cancel),hint,
      h('div',{style:'margin-top:16px'},h('label.field',h('span','Restricted hours'),when),times,h('label.field',h('span','Alert'),dwell),box(pets,'Alert for animals too'))),
    h('section',h('h2','Ask about this picture'),ask,ans,h('small','Answers are written by AI and can be wrong.')),
    h('section',h('h2','Camera'),whoRow,h('label.field',h('span','Record'),rec),h('label.field',h('span','Name'),name),facts,
      h('div.row',{style:'margin-top:12px'},h('button.risk',{onclick:async()=>{if(await sure('Remove '+cam(slot).name+'?','It stops being watched. Its recordings stay until they are deleted.','Remove camera')){await post('/api/cameras/'+slot,null,'DELETE').catch(oops);location.hash='live'}}},'Remove camera'))));
  show();
  return{wide:true,el:h('div.one',h('div.stage',h('div.head',{style:'margin:0'},title,h('a.btn',{href:'#live'},ico('back'),'All cameras')),warn,f.root),panel),
    tick(){const c=cam(slot);if(!c)return;f.update(c);title.textContent=c.name;const [wt,hot]=reason(c);why.textContent=wt;why.className='why'+(hot?' hot':'');guard.checked=c.armed;pets.checked=c.animals;who.checked=c.people;whoRow.hidden=!S.knows;warn.hidden=!c.warning;warn.textContent=c.warning;facts.textContent=c.source+(c.size?', '+c.size[0]+' × '+c.size[1]:'')+(c.online?', '+c.fps+' checks a second':'');if(!f.draw)show()},
    close(){f.close()}}};

// Says in plain words why there is or is not an alert at this moment.
function reason(c){if(!c.online)return['No picture, so nothing is checked.',true];if(!c.armed)return['Alerts are off for this camera.'];const p=c.objects.filter(o=>o.label==='person'&&o.why);if(!p.length)return[c.guarding?'Nobody in view. Watching.':'Outside the restricted hours. No alerts now.'];
  const rank={alert:0,wait:1,checking:2,hours:3,allowed:4,outside:5},o=p.sort((a,b)=>rank[a.why.split(' ')[0]]-rank[b.why.split(' ')[0]])[0],n=o.pid?o.name:'Someone',[w,s]=o.why.split(' ');
  return{alert:[n+' is in the area. Alert.',true],wait:[n+' is in the area. Alert in '+s+' s if they stay.'],checking:['Checking who this is…'],hours:['Outside the restricted hours, so no alert.'],allowed:[n+' is allowed here, so no alert.'],outside:[n+' is outside the area, so no alert.']}[w]}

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
    const place=h('input',{value:s.place,maxLength:60,placeholder:'Sharma Residence',onchange:()=>set({place:place.value})});
    el.append(h('section',h('h2','This place'),h('label.field',h('span','Name, shown at the top'),place),pick),await phoneBox(()=>go(true)),
      s.site&&s.site!=='public'?h('section',h('h2','People'),s.faces?null:h('p.err','The face models are missing. Run install.bat again.'),box(s.visitors,'Give strangers an ID','A stranger seen twice keeps the same number. Deleted after 30 days without a visit.',e=>set({visitors:e.target.checked})),s.site==='work'?box(s.report,'Time report','Time on camera and phone use, for people you named.',report):null,s.site==='work'&&s.report?h('label.field',h('span','Mention it when a phone is in view for'),min):null):null,
      h('section',h('h2','This computer'),box(s.autostart,'Start with Windows','Arivien opens by itself after you sign in, for example after a power cut.',e=>set({autostart:e.target.checked})),'Notification'in window?h('div.row',h('button',{disabled:Notification.permission==='granted',onclick:async()=>{await Notification.requestPermission();go(true)}},Notification.permission==='granted'?'Desktop messages are on':'Turn on desktop messages')):null),
      h('section',h('h2','Storage'),h('label.field',h('span','Use at most this much for recordings ('+size(clips.free)+' free now)'),lim),box(s.sightings,'Keep pictures for Search','One picture per visit, newest 3,000.',e=>set({sightings:e.target.checked}))))})().catch(oops);
  return{el:h('div',h('div.head',h('h1','Settings')),el)}};
function sound(){if(audio){audio.close();audio=null}else{audio=new AudioContext;beep()}showSound()}
function showSound(){const b=$('#t-sound');b.setAttribute('aria-pressed',!!audio);b.title=audio?'Alarm sound is on':'Alarm sound is off';b.setAttribute('aria-label',b.title);b.replaceChildren(ico(audio?'sound':'mute'))}
function beep(){for(const [f,t] of [[880,0],[660,.18]]){const o=audio.createOscillator(),g=audio.createGain();o.frequency.value=f;g.gain.value=.15;o.connect(g).connect(audio.destination);o.start(audio.currentTime+t);o.stop(audio.currentTime+t+.15)}}

/* ---------------- doors */
const DOORHELP={ha:'Works with most smart locks: Yale, August, Nuki, Schlage, Tuya, Zigbee, Z-Wave and Matter locks that your Home Assistant already controls.',shelly:'A small relay wired to an electric strike, magnetic lock or gate motor. An electrician must connect it.',hikvision:'Opens the door relay of a Hikvision door station or face terminal.',dahua:'Opens the door relay of a Dahua or CP Plus door station.',http:'For any lock or access system that opens when a web address is called.'};
pages.doors=()=>{const list=h('div.doors'),log=h('tbody'),none=h('p.empty','No door yet. Connect a smart lock, an electric strike or a door station. When someone you chose stands at the camera, Arivien asks you, here and on your phone, whether to unlock.'),lh=h('h2','What happened');
  async function load(){const j=await get('/api/doors').catch(e=>(oops(e),null));if(!j)return;none.hidden=!!j.doors.length;lh.hidden=!j.log.length;
    list.replaceChildren(...j.doors.map(d=>{const b=h('button.main.unlock',{onclick:async()=>{if(!await sure('Unlock '+d.name+'?','The door opens now. This is written in the log.','Unlock',true))return;b.disabled=true;await openDoor(d.id,d.name);b.disabled=false;load()}},'Unlock');
      return h('div.door'+(d.state.ok===false?'.bad':''),h('header',ico('doors'),h('div',h('b',d.name),h('small',d.state.text+(d.state.code?' ('+d.state.code+')':'')))),h('small',d.label+(d.slot?', camera: '+camName(d.slot):', no camera linked')),b,
        h('div.row',h('button',{onclick:()=>editDoor(d,j.kinds,load)},'Edit'),h('button.plain',{onclick:async()=>{if(await sure('Remove '+d.name+'?','Arivien forgets this lock. The lock itself is not changed.','Remove')){await post('/api/doors/'+d.id,null,'DELETE').catch(oops);load()}}},'Remove')))}));
    log.replaceChildren(...j.log.map(x=>h('tr',h('td',stamp(x.at)),h('td',h('b',x.door)),h('td',x.person||''),h('td',x.how==='phone'?'From the phone':'From this screen'),h('td',{style:x.result==='Unlocked'?'':'color:#ffaca4'},x.result))))}
  load();const t=setInterval(()=>{if(!$('#dlg').open)load()},4000);let kinds;
  return{el:h('div',h('div.head',h('h1','Doors'),h('button.main',{onclick:async()=>{kinds??=(await get('/api/doors')).kinds;editDoor(null,kinds,load)}},ico('plus'),'Add door')),h('p.lead','A person always confirms. A camera can be fooled by a photo, so a face alone never opens a door. Every door must also open from inside by hand, without power.'),none,list,lh,h('div.scroll',h('table',log))),close(){clearInterval(t)}}};
async function openDoor(id,name){try{await post('/api/doors/'+id+'/open');toast(name+' is unlocked.');return true}catch(e){oops(e);return false}}
function field(f,k,l,a={},hint){return h('label.field',h('span',l),f[k]=h(a.rows?'textarea':'input',{autocomplete:'off',...a}),hint?h('small',hint):null)}
async function editDoor(d,kinds,done){const c=d?.config||{},f={},kept=d?{placeholder:'Leave empty to keep it'}:{},people=S.site==='public'?[]:(await get('/api/people').catch(()=>[])).filter(p=>p.known);
  const name=h('input',{value:d?.name||'',maxLength:40,required:true,placeholder:'Front door'}),kind=h('select',Object.entries(kinds).map(([v,t])=>h('option',{value:v},t))),help=h('small'),body=h('div'),err=h('p.err',{role:'alert'}),go=h('button.main','Save door');kind.value=d?.kind||'ha';
  const slot=h('select',h('option',{value:''},'No camera'),S.cameras.map(x=>h('option',{value:x.slot},x.name)));slot.value=d?.slot||(S.cameras[0]?.slot??'');
  const who=people.map(p=>[p.id,h('input',{type:'checkbox',checked:!!d?.people.includes(p.id)}),p.name]);
  const secs=()=>field(f,'seconds','Stay open for (seconds)',{type:'number',min:1,max:60,value:c.seconds||5});
  const forms={ha:()=>{const pick=h('select',h('option',{value:c.entity||''},c.entity||'Press Load locks first')),load=h('button',{type:'button',onclick:async()=>{load.disabled=true;err.textContent='';try{const j=await post('/api/find/ha',{url:f.url.value,token:f.token.value});pick.replaceChildren(...j.locks.map(x=>h('option',{value:x.id},x.name+' ('+x.id.split('.')[0]+')')));if(!j.locks.length)err.textContent='Home Assistant has no lock, switch or gate.'}catch(e){err.textContent=e.message}load.disabled=false}},'Load locks');f.entity=pick;
      return[field(f,'url','Home Assistant address',{value:c.url||'http://homeassistant.local:8123'}),field(f,'token','Long-lived access token',{type:'password',...kept},'In Home Assistant: your profile, Security, Long-lived access tokens.'),h('div.pair',{style:'grid-template-columns:1fr auto;align-items:end'},h('label.field',h('span','Lock'),pick),h('div',{style:'margin-bottom:14px'},load)),h('div.pair',field(f,'code','Lock code, if it needs one',{type:'password',autocomplete:'new-password'}),secs())]},
    shelly:()=>[field(f,'host','Address of the relay',{value:c.host||'',placeholder:'192.168.1.80'}),field(f,'password','Password, if set',{type:'password',autocomplete:'new-password',...kept}),h('div.pair',field(f,'output','Output',{type:'number',min:0,max:7,value:c.output||0}),secs())],
    hikvision:()=>[field(f,'host','Address of the door station',{value:c.host||'',placeholder:'192.168.1.70'}),h('div.pair',field(f,'user','User name',{value:c.user||'admin'}),field(f,'password','Password',{type:'password',autocomplete:'new-password',...kept})),field(f,'door','Door number',{type:'number',min:1,max:16,value:c.door||1})],
    http:()=>[field(f,'url_open','Address that unlocks',{placeholder:d?'Leave empty to keep it':'http://192.168.1.80/open'}),h('label.field',h('span','Method'),f.method=h('select',['POST','GET','PUT'].map(x=>h('option',x)))),field(f,'headers','Headers, one per line',{rows:2,placeholder:d?'Leave empty to keep them':'Authorization: Bearer …'}),field(f,'body','Content to send',{rows:2,placeholder:d?'Leave empty to keep it':'{"state":"unlock"}'})]};forms.dahua=forms.hikvision;
  kind.onchange=()=>{for(const k in f)delete f[k];help.textContent=DOORHELP[kind.value];body.replaceChildren(...forms[kind.value]());if(kind.value==='http'&&c.method)f.method.value=c.method};kind.onchange();
  dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();go.disabled=true;err.textContent='Checking the lock…';try{const b={name:name.value,kind:kind.value,slot:slot.value||null,people:who.filter(([,i])=>i.checked).map(([i])=>i)};for(const k in f)b[k]=f[k].value;await post('/api/doors'+(d?'/'+d.id:''),b);shut();toast('Saved. The lock answered.');done()}catch(x){err.textContent=x.message}go.disabled=false}},
    h('h2',d?d.name:'Add door'),h('label.field',h('span','Name'),name),h('label.field',h('span','Lock type'),kind,help),body,h('label.field',h('span','Camera that sees this door'),slot),
    people.length?h('div',{style:'margin-bottom:14px'},h('p.dim',{style:'margin-bottom:8px;font-size:14px'},'Ask me when one of these people is at the door'),who.map(([,i,n])=>h('label.check',i,h('span',n)))):h('p.dim',{style:'margin-bottom:14px'},'Name people on the People screen first. Then Arivien can ask you when they are at the door.'),
    err,h('div.end',h('button',{type:'button',onclick:shut},'Cancel'),go)))}

/* ---------------- health */
const fix=x=>h('details.fix',h('summary',h('span.code',x.code),h('span',x.title)),h('div',h('p.dim',x.see),h('ol',x.do.map(s=>h('li',s))),x.prevent?h('p',h('b','To prevent it: '),x.prevent):null));
pages.health=()=>{const top=h('div'),list=h('div.checks'),q=h('input',{type:'search',placeholder:'What is wrong? Try: no sound, password, dark, lock','aria-label':'Search the handbook',style:'width:100%;margin-bottom:14px'}),out=h('div');let book=null,key='';
  async function load(){const j=await get('/api/health').catch(()=>null);if(!j||!j.at)return;const k=JSON.stringify(j.checks);if(k===key)return;key=k;const n=l=>j.checks.filter(c=>c.level===l).length,bad=n('bad'),warn=n('warn');
    top.replaceChildren(h('div.verdict'+(bad?'.bad':warn?'.warn':''),ico('health'),h('div',h('b',bad?(bad===1?'One thing needs fixing now':bad+' things need fixing now'):warn?'Working, with '+(warn===1?'one thing':warn+' things')+' to improve':'Everything works'),h('span',bad||warn?'Follow the steps below from the top.':'Checked every few seconds.'))));
    list.replaceChildren(...j.checks.map(c=>h('div.chk.'+c.level,h('b',c.name),h('span',c.text),c.code?h('span.code',c.code):h('span'),c.steps.length&&c.level!=='note'?h('ol',c.steps.map(s=>h('li',s))):null)))}
  async function find(){book??=await get('/api/problems').catch(e=>(oops(e),null));if(!book)return;const w=q.value.toLowerCase().split(/\s+/).filter(Boolean);
    out.replaceChildren(...book.sections.flatMap(([k,name,about])=>{const rows=book.problems.filter(p=>p.code[0]===k&&w.every(x=>JSON.stringify(p).toLowerCase().includes(x)));return rows.length?[h('h2',{style:'margin-top:22px'},name),...rows.map(fix)]:[]}));if(!out.children.length)out.append(h('p.empty','Nothing found. Try one simple word, or save the support file for your technician.'))}
  q.oninput=find;load();find();const t=setInterval(load,3000);
  return{el:h('div',{style:'max-width:1000px'},h('div.head',h('h1','Health'),h('a.btn',{href:'/handbook.pdf',target:'_blank'},ico('book'),'Handbook (PDF)'),h('a.btn',{href:'/support.zip',download:'',title:'For your technician. Contains no pictures, names or passwords.'},'Save support file')),top,list,h('h1',{style:'font-size:22px;margin:34px 0 12px'},'Troubleshooting'),q,out),close(){clearInterval(t)}}};

/* ---------------- phone */
async function phoneBox(redo){const p=await get('/api/phone'),set=b=>post('/api/phone',b).then(()=>{tick();redo()}).catch(e=>{oops(e);redo()});
  const box=(k,t,d,v=p[k])=>h('label.check',h('input',{type:'checkbox',checked:v,onchange:e=>set({[k]:e.target.checked})}),h('span',t,h('small',d)));
  if(!p.way)return h('section',{id:'phone'},h('h2','Phone notifications'),h('p.dim',{style:'margin-bottom:14px'},'Get alerts on your phone anywhere, also when this page is closed.'),h('div.row',h('button.main',{onclick:connectPhone},ico('phone'),'Connect a phone')));
  const test=h('button.main',{onclick:async()=>{test.disabled=true;test.textContent='Sending…';try{await post('/api/phone/test');toast('Sent. Look at your phone.')}catch(e){oops(e)}redo()}},'Send a test');
  const kinds={alerts:'Restricted area alerts',people:'Someone arrives, or someone unknown is seen',doors:'Someone is at a door',problems:'Something stopped working'},day=h('input',{type:'time',value:p.daily||'09:00',onchange:()=>set({daily:day.value}),style:'width:130px','aria-label':'Time of the daily message'});
  return h('section',{id:'phone'},h('h2','Phone notifications'),h('p',{style:'margin-bottom:14px'},p.on?(p.error?p.error+' ('+p.code+')':'Connected through '+(p.way==='ntfy'?'the ntfy app':'Telegram')+(p.last?'. Last message: '+stamp(p.last):'.')):'Not finished: send the pairing text to your bot.'),
    h('div.row',{style:'margin-bottom:18px'},p.on?test:null,h('button',{onclick:()=>p.way==='ntfy'?showNtfy(p):p.pairing?pairTelegram(p):connectPhone()},p.way==='ntfy'?'Show the code':p.pairing?'Continue':'Change'),h('button.plain',{onclick:async()=>{if(await sure('Disconnect all phones?','No phone gets messages any more, and old codes stop working.','Disconnect'))set({connect:'off'})}},'Disconnect')),
    Object.entries(kinds).map(([k,t])=>h('label.check',h('input',{type:'checkbox',checked:p.kinds[k],onchange:e=>set({kinds:{[k]:e.target.checked}})}),h('span',t))),h('div',{style:'height:8px'}),
    box('names','Include names','Otherwise it says: Someone you know arrived.'),box('pictures','Include a picture',p.way==='ntfy'?'Pictures pass through '+p.server.split('://')[1]+' and are deleted there after some hours.':'Pictures are stored in your Telegram chat.'),
    h('label.check',h('input',{type:'checkbox',checked:p.unlock,onchange:async e=>{if(!e.target.checked)return set({unlock:false});e.target.checked=false;if(await sure('Allow unlocking from the phone?','Messages about a door get an Unlock button that works once, for two minutes. Anyone who holds an unlocked phone with these messages can press it.','Allow',true))set({unlock:true});}}),h('span','Unlock from the phone',h('small','Adds an Unlock button when someone you chose is at a door.'))),
    h('label.check',h('input',{type:'checkbox',checked:!!p.daily,onchange:e=>set({daily:e.target.checked?day.value:''})}),h('span','Daily “everything works” message',h('small','If it does not arrive, the computer or internet is off.'))),p.daily?h('div',{style:'margin-left:29px'},day):null)}
function connectPhone(){const err=h('p.err',{role:'alert'}),token=h('input',{type:'password',autocomplete:'off',placeholder:'123456789:AA…'}),server=h('input',{value:'https://ntfy.sh',autocomplete:'off'});
  const ntfy=h('button.main',{onclick:async()=>{ntfy.disabled=true;try{showNtfy(await post('/api/phone',{connect:'ntfy',server:server.value}))}catch(e){err.textContent=e.message}ntfy.disabled=false}},'Use ntfy'),tg=h('button',{onclick:async()=>{tg.disabled=true;err.textContent='';try{pairTelegram(await post('/api/phone',{connect:'telegram',token:token.value}))}catch(e){err.textContent=e.message}tg.disabled=false}},'Use Telegram');
  dialog(false,h('h2','Connect a phone'),h('p',{style:'margin-bottom:12px'},'The easiest way is the free app ntfy, for Android and iPhone. No account is needed.'),ntfy,h('p.dim',{style:'margin:12px 0 20px;font-size:14px'},'Messages travel through ntfy.sh, a public service, on a secret channel only you know. Pictures are off until you turn them on.'),
    h('details',{style:'margin-bottom:12px'},h('summary','Use Telegram instead'),h('ol',{style:'padding-left:20px'},h('li','In Telegram, open @BotFather and send /newbot.'),h('li','Copy the token it gives you and paste it here.')),h('div.askbox',token,tg)),h('details',h('summary','Use my own ntfy server'),h('p',{style:'margin-top:10px'},server)),err,h('div.end',h('button',{onclick:shutPhone},'Close')))}
const shutPhone=()=>{shut();if(location.hash==='#settings')go(true);tick()};
function showNtfy(p){const test=h('button.main',{onclick:async()=>{test.disabled=true;msg.textContent='Sending…';try{await post('/api/phone/test');msg.textContent='Sent. Did it arrive? If not, open the handbook at N5.'}catch(e){msg.textContent=e.message}test.disabled=false}},'Send a test'),msg=h('small.first',{role:'status'});
  dialog(false,h('h2','Scan with your phone'),h('div.qr',h('img',{src:'/phone.svg?'+Date.now(),alt:'Code that opens your channel in the ntfy app'}),h('ol',h('li','Install the app ',h('b','ntfy'),' from the Play Store or App Store and allow notifications.'),h('li',h('b','Android: '),'scan this code with the camera.'),h('li',h('b','iPhone: '),'in the app press +, then type this channel name:',h('br'),h('span.mono',p.topic)),p.server!=='https://ntfy.sh'?h('li','Server: ',h('span.mono',p.server)):null)),h('p.dim',{style:'font-size:14px'},'Everyone who should get alerts scans the same code. Keep it secret: whoever has it can read the messages.'),h('div.end',msg,test,h('button',{onclick:shutPhone},'Done')))}
function pairTelegram(p){const d=dialog(false,h('h2','Send this to your bot'),h('p','Open ',h('b','@'+p.pairing.bot),' in Telegram, press Start, then send exactly:'),h('p',{style:'margin:14px 0;font-size:20px'},h('span.mono',p.pairing.text)),h('p.dim.wait','Waiting for your message…'),h('div.end',h('button',{onclick:shutPhone},'Close')));
  const t=setInterval(async()=>{const n=await get('/api/phone').catch(()=>null);if(n?.on){clearInterval(t);toast('Your phone is connected.');shutPhone()}},1500);d.onclose=()=>clearInterval(t)}

/* ---------------- add camera */
function addCamera(){const body=h('div'),err=h('p.err',{role:'alert'}),end=h('div.end'),tabs=h('div.tabs',{role:'tablist'});let timer=null,brands=[];
  const T={find:'Find cameras',ip:'Enter an address',webcam:'Webcam',ha:'Home Assistant'},open=(k,...a)=>{clearInterval(timer);err.textContent='';for(const b of tabs.children)b.setAttribute('aria-selected',b.dataset.k===k);views[k](...a)};
  tabs.append(...Object.entries(T).map(([k,t])=>h('button',{type:'button',role:'tab',onclick:()=>open(k)},t)));[...tabs.children].forEach((b,i)=>b.dataset.k=Object.keys(T)[i]);
  const cancel=()=>h('button',{type:'button',onclick:shut},'Cancel'),finish=async slot=>{shut();await tick();location.hash=slot?'camera/'+slot:'live'};
  const form=(kids,label,run)=>{const b=h('button.main',label);body.replaceChildren(h('form',{onsubmit:async e=>{e.preventDefault();b.disabled=true;err.textContent='';try{await run(b)}catch(x){err.textContent=x.message}b.disabled=false}},...kids,err,h('div.end',cancel(),b)))};
  const named=(f,v='')=>field(f,'name','Name',{placeholder:'Back gate',maxLength:40,value:v});
  // One camera is added at once; a recorder shows its cameras to choose from.
  const choose=async(streams,name)=>{if(!streams.length)throw Error('Nothing was found there.');if(streams.length===1)return finish((await post('/api/cameras',{offer:streams[0].offer,name})).slot);
    const rows=streams.map((s,i)=>[s,h('input',{type:'checkbox',checked:i<16-S.cameras.length}),h('input',{value:s.name||(name||'Camera')+' '+(i+1),maxLength:40,'aria-label':'Name',style:'width:100%'})]);
    form([h('p',{style:'margin-bottom:12px'},streams.length+' cameras found. Choose which to add.'),h('div.found',rows.map(([s,c,n])=>h('div',c,h('span',n),s.size?h('small',s.size[0]+' × '+s.size[1]):null)))],'Add cameras',async()=>{for(const [s,c,n] of rows)if(c.checked){await post('/api/cameras',{offer:s.offer,name:n.value});c.checked=false}finish()})};
  const views={
    async find(){const list=h('div.found'),say=h('p.dim.wait',{style:'margin-bottom:14px'},'Looking for cameras on this network…');body.replaceChildren(say,list,err,h('div.end',cancel()));
      try{await post('/api/find')}catch(e){err.textContent=e.message;return}
      timer=setInterval(async()=>{if(!body.isConnected)return clearInterval(timer);const j=await get('/api/find').catch(()=>null);if(!j||j.running)return;clearInterval(timer);brands=j.brands;say.className='dim';
        say.textContent=j.rows.length?(j.rows.length===1?'One device':j.rows.length+' devices')+' found.':'No camera answered. Check that it is on the same network, or enter its address yourself. Handbook C9 has more help.';
        list.replaceChildren(...j.rows.map(r=>h('div',h('span',h('b',r.name||'Camera or recorder'),h('small',r.host)),r.added?h('small','Already added'):h('button',{onclick:()=>open('ip',r)},'Connect'))))},600)},
    async ip(r={}){if(!brands.length)brands=(await get('/api/find').catch(()=>({brands:[]}))).brands;const f={},make=h('select',h('option',{value:''},'Not sure, find out'),brands.map(([v,t])=>h('option',{value:v},t))),sharp=h('select',h('option',{value:''},'Smooth: light, best for many cameras'),h('option',{value:'1'},'Sharp: sees further, needs more power'));make.value=r.onvif?'':r.brand||'';
      const url=field(f,'url','Video address, if you know it',{placeholder:'rtsp://user:password@192.168.1.64:554/stream'});
      form([field(f,'host','Address',{value:r.host?r.host+(r.port?':'+r.port:''):'',placeholder:'192.168.1.64'}),h('div.pair',field(f,'user','User name',{placeholder:'admin'}),field(f,'password','Password',{type:'password',autocomplete:'new-password'})),h('small',{style:'display:block;margin:-4px 0 14px'},'The camera\'s own login. Tried only once, so the camera is not locked.'),
        h('div.pair',h('label.field',h('span','Make'),make),field(f,'channel','Channel on a recorder',{type:'number',min:1,max:64,value:1})),h('label.field',h('span','Picture'),sharp),named(f,r.name||''),h('details',{style:'margin-bottom:12px'},h('summary','I have the video address (RTSP or HTTP)'),h('div',{style:'margin-top:10px'},url))],'Connect',async b=>{
        if(f.url.value.trim())return finish((await post('/api/cameras',{url:f.url.value,name:f.name.value})).slot);if(!f.host.value.trim())throw Error('Enter the address of the camera.');b.textContent='Connecting…';
        try{await choose((await post('/api/find/connect',{host:f.host.value,user:f.user.value,password:f.password.value,brand:make.value,channel:+f.channel.value,sharp:!!sharp.value})).streams,f.name.value)}finally{b.textContent='Connect'}})},
    webcam(){const f={};form([named(f),field(f,'index','Webcam number',{type:'number',min:0,max:9,value:0},'0 is the built-in one. Try 1 or 2 for a USB camera.')],'Add webcam',async()=>finish((await post('/api/cameras',{kind:'webcam',index:+f.index.value,name:f.name.value})).slot))},
    ha(){const f={};form([h('p.dim',{style:'margin-bottom:14px'},'For cameras without a video address, such as Ring, Nest or Arlo. Add them to Home Assistant first.'),field(f,'url','Home Assistant address',{value:'http://homeassistant.local:8123'}),field(f,'token','Long-lived access token',{type:'password'},'In Home Assistant: your profile, Security, Long-lived access tokens.')],'Show cameras',async()=>choose((await post('/api/find/ha',{url:f.url.value,token:f.token.value,what:'camera'})).streams))}};
  dialog(false,h('h2','Add camera'),tabs,body).addEventListener('close',()=>clearInterval(timer),{once:true});open('find')}
let asked=false;
function welcome(){asked=true;const c=sites('home'),n=h('input',{maxLength:60,placeholder:'Sharma Residence, Main Street Shop'});dialog(false,h('form',{onsubmit:async e=>{e.preventDefault();await post('/api/settings',{site:c.querySelector(':checked').value,place:n.value}).catch(oops);await tick();if(S.phone?.on)shut();else connectPhone()}},h('h2','Welcome to Arivien Vision'),h('p.dim','Where will you use it? You can change this later in Settings.'),c,h('label.field',h('span','Name of this place'),n),h('div.end',h('button.main','Continue')))).oncancel=e=>e.preventDefault()}

/* ---------------- running */
function go(force){const [p,...a]=(location.hash.slice(1)||'live').split('/'),key=location.hash;if(!force&&key===route&&shown)return;route=key;shown?.close?.();shown=(pages[p]||pages.live)(...a);const m=$('#page');m.classList.toggle('wide',!!shown.wide);m.replaceChildren(shown.el);m.scrollTop=0;
  document.querySelectorAll('#side a').forEach(x=>x.getAttribute('href')==='#'+(p==='camera'?'live':p)?x.setAttribute('aria-current','page'):x.removeAttribute('aria-current'));shown.tick?.()}
let busy=false,told=null,ringing=false,akey='';
function headline(t,c){const e=$('#status');if(e.textContent!==t)e.textContent=t;e.className=c}
function asks(){const k=JSON.stringify(S.asks.map(a=>[a.door,a.at,a.others]));if(k===akey)return;const more=S.asks.length&&akey!=='';akey=k;
  $('#asks').replaceChildren(...S.asks.map(a=>{const b=h('button.go',{onclick:async()=>{b.disabled=true;await openDoor(a.door,a.title);tick()}},'Unlock');return h('div.ask',ico('doors'),h('div',h('b',a.name+' is at '+a.title),h('span',a.others?'Not alone: '+a.others+' more. Look at the camera first.':'Unlock only if you expect them.')),b,h('button',{onclick:()=>post('/api/doors/'+a.door+'/dismiss').then(tick)},'Not now'))}));if(more&&audio)beep()}
const time=()=>$('#clock').textContent=new Date().toLocaleString([], {weekday:'long',day:'numeric',month:'long',hour:'numeric',minute:'2-digit'});time();setInterval(time,5000);
async function tick(){if(busy)return;busy=true;try{S=await get('/api/state');news();
    const on=S.cameras.filter(c=>c.online).length,bad=!S.engine?'Alert engine is not running':!S.detecting?'Detection has stopped':on<S.cameras.length?(S.cameras.length-on)+(S.cameras.length-on===1?' camera':' cameras')+' without a picture':'',H=S.health;
    headline(bad||on+' of '+S.cameras.length+(S.cameras.length===1?' camera':' cameras')+' live',bad?'bad':H.bad||H.warn?'warn':'');
    const nh=$('#n-health');nh.hidden=!(H.bad+H.warn);nh.textContent=H.bad+H.warn;nh.className='count'+(H.bad?'':' warn');
    $('#place').textContent=S.place||'Arivien Vision';const tp=$('#t-phone');tp.hidden=false;tp.className=S.phone.on?S.phone.ok?'':'bad':'none';tp.lastElementChild.textContent=S.phone.on?S.phone.ok?'Phone connected':'Phone not reached':'Connect a phone';
    $('#nav-people').hidden=S.site==='public';$('#nav-report').hidden=S.site!=='work';asks();
    const open=S.active.filter(a=>!a.acked),b=$('#banner'),a=open.find(x=>x.severity==='critical')||open[0];b.hidden=!a;ringing=!!a;$('#n-alerts').hidden=!open.length;$('#n-alerts').textContent=open.length;
    if(a){b.children[1].children[0].textContent=a.what;b.children[1].children[1].textContent=a.camera+', '+clock(a.started)+(open.length>1?' and '+(open.length-1)+' more':'');$('#b-show').hidden=!a.slot;const pic=b.children[0];pic.hidden=!a.snapshot;if(a.snapshot&&!pic.src.endsWith(a.snapshot))pic.src='/snapshots/'+a.snapshot;$('#b-show').onclick=()=>location.hash='camera/'+a.slot}
    document.title=a?'Alert: '+a.what:'Arivien Vision';if(S.site===null&&!asked)welcome();shown?.tick?.()}
  catch(e){headline('Arivien has stopped. Start it with start.bat','bad');S.cameras.forEach(c=>c.online=false);shown?.tick?.();if(!(e instanceof TypeError))console.error(e)}busy=false}
function news(){ // tell about things that are new since the page was opened
  const ids=new Set([...S.active.map(a=>'a'+a.id),...S.events.map(e=>'e'+e.id)]);if(told){for(const a of S.active)if(!told.has('a'+a.id))notify(a.what,a.camera);
    for(const e of S.events)if(!told.has('e'+e.id)){const t=e.kind==='arrived'?e.name+' arrived':e.kind==='phone'?e.name+' has had a phone in view for '+e.more+' minutes':'Someone unknown: '+e.name;toast(t+', '+camName(e.slot));if(e.kind!=='phone')notify(t,camName(e.slot))}for(const i of ids)told.add(i)}else told=ids}
function notify(t,b){if('Notification'in window&&Notification.permission==='granted'&&document.hidden)new Notification(t,{body:b})}
setInterval(()=>{if(ringing&&audio)beep()},900);
$('#t-sound').onclick=sound;showSound();
$('#b-ack').onclick=()=>post('/api/ack').then(tick).catch(oops);
window.onhashchange=()=>go();
tick().then(()=>{go();setInterval(tick,400)});
