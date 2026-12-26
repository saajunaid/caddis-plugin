/* The robot on the page. It stands on the edge of the first panel, only where nothing else is.
   What it shows is true: something waits = builder, amber eye, looks at the item; work runs = builder that fits parts; nothing at all = closed case. */
import { FX } from '../fx/fx.js';
import './caddis.js';

const { Caddis } = window;
const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
let box,cv,btn,tip,api=null,st={waiting:0,running:0},key='',busy=0,flier=null,shown=true,theme='dark',said='';
const T={wait:s=>s.waiting+(s.waiting===1?' waits':' wait')+' for you. Press to open the first one.',work:s=>'Nothing waits for you. '+s.running+' running.',rest:()=>'Nothing waits for you, and nothing runs.'};
function build(){if(box)return;box=document.createElement('div');box.id='pet';box.innerHTML='<button class="pb"><span class="cv"></span></button><button class="px" aria-label="Hide the robot" title="Hide the robot"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg></button><span class="tip" aria-hidden="true"></span>';
 document.body.append(box);cv=$('.cv',box);btn=$('.pb',box);tip=$('.tip',box);btn.onclick=()=>{api&&api.play('wave');PET.onpress&&PET.onpress()};$('.px',box).onclick=()=>{PET.onhide&&PET.onhide()}}
const calm=()=>!FX.on();
function live(){if(api||!shown)return;api=Caddis.mount(cv,{follow:true,mode:key==='rest'?'case':'builder',theme,calm:calm(),shadow:true,face:st.face||1,hue:key==='wait'?1:0,gaze:key==='wait'?.8:0,maxRatio:1.5})}
/* free places: text and buttons are walls; the largest free place on the panel edge wins */
const tight=e=>{const r=document.createRange();r.selectNodeContents(e);const a=r.getBoundingClientRect(),b=e.getBoundingClientRect();return e.matches('a,button')&&b.width<innerWidth*.6?b:a};
function place(){if(!box)return;const vis=e=>e&&e.getClientRects().length,sy=scrollY;
 const walls=$$('#top .logo,#top nav a,#top .r>*,.head>*,.phead h1,.phead p,.phead .sum>*,.crumb>*,.where>*').filter(vis).map(tight).filter(r=>r.width&&r.height).map(r=>[r.left-7,r.top+sy-2,r.right+7,r.bottom+sy+2]);
 const panel=['.stat','.owner','.plist','.nl','.read .sheet'].map(s=>$(s)).find(vis),h1=$('.head h1'),bases=[];if(panel)bases.push(panel.getBoundingClientRect().top+sy);if(h1)bases.push(tight(h1).bottom+sy+1);if(!$('#top')||!$('#main')){box.hidden=true;return}if(!bases.length)bases.push($('#top').getBoundingClientRect().bottom+sy);
 const m=$('#main').getBoundingClientRect(),pad=innerWidth<761?14:32,x0=m.left+pad,x1=m.right-pad,xt=matchMedia('(pointer:coarse)').matches?24:0,big=innerWidth<761?92:innerWidth>1700?176:158;let best=null;
 for(let w=big;w>=54&&!best;w-=4){const h=w*.84;for(const b of bases){const y=b-h+h*.055;if(y<0)continue;let run=[],top=[];for(let x=x0;x+w+xt<=x1;x+=5){if(walls.some(r=>x+w*.05<r[2]&&x+w*.95+xt>r[0]&&y+h*.04<r[3]&&y+h*.93>r[1])){if(run.length>top.length)top=run;run=[]}else run.push(x)}if(run.length>top.length)top=run;if(top.length){best={x:top[top.length>>1],y,w,h};break}}}
 box.hidden=!best||!shown;if(!best)return;Object.assign(box.style,{left:best.x+'px',top:best.y+'px',width:best.w+'px',height:best.h+'px'});
 const row=walls.filter(r=>r[1]<56&&r[3]>8),l=Math.max(0,...row.filter(r=>r[2]<=best.x+9).map(r=>r[2])),rr=Math.min(innerWidth,...row.filter(r=>r[0]>=best.x+best.w-9).map(r=>r[0])),fl=best.x-l,fr=rr-best.x-best.w,left=fl>=fr,fw=Math.min(210,Math.max(fl,fr)-4);
 tip.className='tip '+(left?'l':'r');tip.style.maxWidth=fw+'px';tip.style.top=Math.max(4,6-best.y)+'px';box.classList.toggle('notip',fw<118||best.y>40);
 const a=$('.ask h2')||$('.sheet h1');if(a){const r=a.getBoundingClientRect(),f=r.left+Math.min(r.width,300)/2<best.x+best.w/2?-1:1;if(f!==st.face){st.face=f;pose()}}}
function pose(){if(!api)return;if(key==='wait')api.look({face:st.face||-1,hue:1,gaze:.8});else api.look({face:1,hue:0,gaze:0})}
function say(t){if(t===said)return;said=t;btn.setAttribute('aria-label',t);tip.textContent=t;if(box.classList.contains('notip'))btn.title=t;else btn.removeAttribute('title')}
function settle(){if(!api)return;pose();api.idle(...{wait:[['look','blink','tilt','twitch','drop'],8000],work:[['fit','blink','look','fit','drop','tilt'],8000],rest:[['seams'],9000]}[key]);api.setMode(key==='rest'?'case':'builder',{rate:1.7})}
function update(s){Object.assign(st,s);const k=(st.waiting?'wait':st.running?'work':'rest'),ch=k!==key;key=k;if(!shown){if(box)box.hidden=true;return}build();box.hidden=false;live();place();if(!busy){say(T[key](st));if(ch)settle()}}
/* one flight: up from its place, out of the picture, and back. The PROD release also sends it down the lane. */
function fly(word,laneBox){if(!shown||!api||busy)return;busy=1;say(word);const end=()=>{busy=0;say(T[key](st));settle()};
 if(!FX.on()){settle();setTimeout(end,2500);return}
 api.look({hue:0,gaze:0});api.setMode('flight',{rate:4.6}).then(()=>api&&api.play('hover'));
 const up=-((parseFloat(box.style.top)||0)+(parseFloat(box.style.height)||0)+20);
 const a=cv.animate([{transform:'none',easing:'cubic-bezier(.6,0,.9,.5)'},{transform:'translateY(3px)',offset:.2,easing:'cubic-bezier(.6,0,.9,.5)'},{transform:'translateY('+up+'px) scale(.9)',offset:.42},{transform:'translateY('+up+'px) scale(.9)',offset:.74,easing:'cubic-bezier(.1,.6,.3,1)'},{transform:'none'}],{duration:1580});a.onfinish=()=>setTimeout(end,120);a.oncancel=end;
 if(laneBox)down(laneBox)}
/* the second picture of the robot, inside the depth of the pipeline: it is made when the owner is asked "to PROD now?" */
function arm(){disarm();if(!shown||!FX.on()||!$('.pipe .box')||$('.pipe').classList.contains('cam'))return;const e=document.createElement('div');e.className='flier';$('.pipe .box').append(e);flier={e,api:Caddis.mount(e,{mode:'flight',theme,idle:false,shadow:false,maxRatio:.85,half:true})}}
function disarm(){if(flier){flier.api.destroy();flier.e.remove();flier=null}}
function down(L){if(!flier||!flier.e.isConnected)return;const f=flier,{x,w,rem,h}=L,W=w*.98,H=W*.84;Object.assign(f.e.style,{width:W+'px',height:H+'px'});
 /* it stays in its own free lane, under the panel edge: from the depth to the front, a turn, and back into the depth */
 const s=Math.min(.95,(50*rem+10-h)/(50*rem-H)),far=-75*(1/Math.max(.55,s)-1),t=(y,z)=>'translate3d('+x+'px,'+y*rem+'px,'+z*rem+'px)';f.api.look({face:1});f.api.turn(20);f.api.play('hover');setTimeout(()=>f.api.look({face:-1}),760);
 const a=f.e.animate([{transform:t(0,far),opacity:0},{transform:t(0,far*.92),opacity:1,offset:.13,easing:'cubic-bezier(.4,0,.5,1)'},{transform:t(-2.6,-2),opacity:1,offset:.5,easing:'ease-in-out'},{transform:t(-2.9,-3),opacity:1,offset:.6,easing:'cubic-bezier(.5,0,.8,.6)'},{transform:t(0,far*.9),opacity:1,offset:.92},{transform:t(0,far),opacity:0}],{duration:1100,delay:440,fill:'both'});a.onfinish=a.oncancel=()=>{if(flier===f)disarm()}}
/* an answer is given: a small happy hop */
function happy(){if(shown&&api&&!busy&&key!=='rest')api.play('hop')}
export const PET={update,place,fly,happy,arm,disarm,onpress:null,onhide:null,get shown(){return shown},get busy(){return busy},get api(){return api},
 show(v){if(v&&shown&&api)return;shown=v;if(!v){if(api){api.destroy();api=null}busy=0;disarm();if(box)box.hidden=true}else{key='';update({})}},
 theme(t){theme=t;api&&api.setTheme(t);flier&&flier.api.setTheme(t)},calm(){api&&api.setCalm(calm());if(calm())disarm()}};
document.fonts&&document.fonts.ready.then(place);
