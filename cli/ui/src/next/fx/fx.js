/* Effects: things split into plates, slide and lock. They lie on top of the page.
   The page underneath is always in its end state, so an effect never delays a click or a key: FX.finish() removes it at once. */
const root=document.documentElement,mq=matchMedia('(prefers-reduced-motion:reduce)');
let mode='full',L=null,live=[],flush=null;
const NS='http://www.w3.org/2000/svg';
/* five plates with bent seams, the same bend as in the armour of the robot. Percent of width and height. */
const PLATES=[[[0,0],[56,0],[46,38],[0,38]],[[56,0],[100,0],[100,46],[54,46],[46,38]],[[0,38],[46,38],[54,46],[100,46],[100,64],[46,64],[38,72],[0,72]],[[0,72],[38,72],[30,100],[0,100]],[[38,72],[46,64],[100,64],[100,100],[30,100]]];
const SEAMS=[[[0,38],[46,38],[54,46],[100,46]],[[56,0],[46,38]],[[100,64],[46,64],[38,72],[0,72]],[[38,72],[30,100]]];
const OUT=[[-1,-.8,-2.4],[1,-.9,2.6],[.25,.1,-.6],[-.9,1,-2],[.9,1,2.2]];
const poly=P=>'polygon('+P.map(p=>p[0]+'% '+p[1]+'%').join(',')+')';
const on=()=>mode==='full'&&!mq.matches;
function layer(){if(!L||!L.isConnected){L=document.createElement('div');L.id='fx';L.setAttribute('aria-hidden','true');document.body.append(L)}return L}
function div(c,s,p){const e=document.createElement('div');e.className=c;Object.assign(e.style,s);(p||layer()).append(e);return e}
/* one effect: its nodes, its animations, what to do at the end */
function job(ms,end){const j={nodes:[],anims:[],done:false,stop(){if(j.done)return;j.done=true;clearTimeout(j.t);j.anims.forEach(a=>a.cancel());j.nodes.forEach(n=>n.remove());live=live.filter(x=>x!==j);end&&end()}};j.t=setTimeout(j.stop,ms);live.push(j);return j}
const run=(j,e,k,o)=>{const a=e.animate(k,Object.assign({fill:'both',easing:'linear'},o));j.anims.push(a);return a};
function finish(){live.slice().forEach(j=>j.stop());if(flush){const f=flush;flush=null;f()}}
const R=r=>({x:r.left+scrollX,y:r.top+scrollY,w:r.width,h:r.height});
/* light along the seams, drawn when the plates lock */
function seams(j,to,color,at,ms){const s=document.createElementNS(NS,'svg');s.setAttribute('viewBox','0 0 '+to.w+' '+to.h);s.setAttribute('class','fx-seam');Object.assign(s.style,{left:to.x+'px',top:to.y+'px',width:to.w+'px',height:to.h+'px',color});
 SEAMS.forEach((d,i)=>{for(const c of ['a','b']){const p=document.createElementNS(NS,'path');p.setAttribute('d','M'+d.map(q=>(q[0]*to.w/100).toFixed(1)+' '+(q[1]*to.h/100).toFixed(1)).join('L'));p.setAttribute('pathLength','1');p.setAttribute('class',c);s.append(p);run(j,p,[{strokeDashoffset:1,opacity:0},{strokeDashoffset:.9,opacity:1,offset:.04},{strokeDashoffset:0,opacity:1,offset:.5},{strokeDashoffset:0,opacity:0}],{duration:ms,delay:at+i*14,easing:'ease-out'})}});layer().append(s);j.nodes.push(s)}
function sparks(j,pts,color,at,ms=260,n=4){pts.forEach((p,k)=>{for(let i=0;i<n;i++){const a=(k*1.7+i*2.4+.5)%6.28,d=16+((i*37+k*19)%22),x=Math.cos(a)*d,y=Math.sin(a)*d*.8,e=div('fx-spark',{left:p[0]+'px',top:p[1]+'px',background:i%3?color:'#fff'});j.nodes.push(e);
  run(j,e,[{transform:'rotate('+a+'rad) scaleX(.4)',opacity:0},{transform:'translate('+x*.35+'px,'+y*.35+'px) rotate('+a+'rad) scaleX(1.2)',opacity:1,offset:.25},{transform:'translate('+x+'px,'+(y+7)+'px) rotate('+(a+.2)+'rad) scaleX(.2)',opacity:0}],{duration:ms,delay:at+(i%2)*20,easing:'cubic-bezier(.2,.7,.4,1)'})}})}
/* el goes from one rectangle to another as five plates. The real element waits, already in place, and shows at the end. */
function morph(o){if(!on())return null;const{from,to,node,color}=o,ms=o.ms||520,st=o.stagger===undefined?22:o.stagger,b=o.burst||14,nw=o.nw||to.w,nh=o.nh||to.h,len=ms-st*4,hide=o.hide,dl=o.delay||0;
 if(hide)hide.classList.add('fx-wait');const j=job(dl+ms+(o.tail===undefined?60:o.tail),()=>{if(hide){hide.classList.remove('fx-wait');hide.offsetWidth}o.end&&o.end()});
 const m=(r,x=0,y=0,a=0)=>'translate('+(r.x+x)+'px,'+(r.y+y)+'px) scale('+r.w/nw+','+r.h/nh+') rotate('+a+'deg)';const order=o.order||[2,0,1,3,4];
 PLATES.forEach((P,i)=>{const w=div('fx-plate',{width:nw+'px',height:nh+'px',clipPath:poly(P)});const c=node(i);if(c)w.append(c);j.nodes.push(w);const k=order.indexOf(i),[x,y,r]=OUT[i],f=1;
  run(j,w,o.grow?[{transform:m(from),opacity:.4,easing:'cubic-bezier(.3,.3,.15,1)'},{transform:m(to,x*b,y*b,r*.4),opacity:1,offset:.66,easing:'cubic-bezier(.4,0,.3,1)'},{transform:m(to,-x*1.5,-y*1.5),offset:.88},{transform:m(to)}]:[{transform:m(from),easing:'cubic-bezier(.3,0,.6,1)'},{transform:m(from,x*b*f,y*b*f,r*f),offset:.2,easing:'cubic-bezier(.45,0,.2,1)'},{transform:m(to,x*b*.75,y*b*.75,r*.8),offset:.72,easing:'cubic-bezier(.4,0,.3,1)'},{transform:m(to,-x*1.5,-y*1.5),offset:.9},{transform:m(to)}],{duration:len,delay:dl+k*st})});
 seams(j,to,color,dl+ms*.72,ms*.4);if(o.sparks!==0)sparks(j,[[to.x+to.w*.5,to.y+to.h*.42],[to.x+to.w*.42,to.y+to.h*.68]].concat(o.big?[[to.x+to.w,to.y+to.h*.46],[to.x,to.y+to.h*.72]]:[]),color,dl+ms*.78,ms*.42,o.sparks||4);return j}
/* a page part unfolds from the thing that was pressed */
function unfold(from,el,color){if(!on()||!el||!from||from.width<4)return;const r=el.getBoundingClientRect(),top=Math.max(r.top,0),bot=Math.min(r.bottom,innerHeight),h=bot-top;if(h<80)return;
 const to={x:r.left+scrollX,y:top+scrollY,w:r.width,h},heavy=el.querySelectorAll('*').length>700,dy=r.top-top,cs=getComputedStyle(el);
 morph({from:R(from),to,color,ms:480,stagger:20,burst:16,grow:true,hide:el,big:true,sparks:3,tail:40,node:i=>{if(heavy){const d=document.createElement('div');d.style.cssText='position:absolute;inset:0;background:'+cs.backgroundColor;return d}
  const c=el.cloneNode(true);strip(c);c.style.cssText+=';position:absolute;left:0;top:'+dy+'px;width:'+r.width+'px;height:'+r.height+'px;margin:0;animation:none;box-shadow:none;right:auto;bottom:auto;min-height:0';return c}})}
function strip(c){c.removeAttribute('id');c.removeAttribute('role');c.classList.remove('fx-wait');c.setAttribute('inert','');c.querySelectorAll('[id]').forEach(e=>e.removeAttribute('id'));c.querySelectorAll('video,canvas,textarea').forEach(e=>e.replaceWith(document.createElement('i')));return c}
/* a card of the pipeline moves to another stage */
function card(e,from,to,color,ms,delay=0,end){const w=parseFloat(e.style.width),h=e.offsetHeight;return morph({from:R(from),to:{x:to.x,y:to.y,w:to.w,h:to.h},nw:w,nh:h,color,ms,delay,end,stagger:ms>450?22:14,burst:ms>450?15:10,hide:e,node:()=>{const c=strip(e.cloneNode(true));c.style.cssText+=';position:absolute;left:0;top:0;bottom:auto;transform:none;transition:none;opacity:1;visibility:visible;height:'+h+'px';c.tabIndex=-1;return c}})}
/* the light that runs down a lane, then a short shake of the lane only */
function lane(i,ms=440){if(!on()||!i)return;const j=job(ms+260);const u=document.createElement('u');i.append(u);j.nodes.push(u);run(j,u,[{transform:'translateY(-34rem)',opacity:.5},{transform:'translateY(0)',opacity:1,offset:.85},{transform:'translateY(4rem)',opacity:0}],{duration:ms,easing:'cubic-bezier(.5,0,.8,.6)'});
 run(j,i,[0,-5,4,-3,2,0].map(x=>({transform:'translateX('+x+'px)'})),{duration:220,delay:ms*.85,fill:'none'})}
function flash(e,color){if(!on()||!e)return;const j=job(420);run(j,e,[{backgroundColor:'transparent'},{backgroundColor:color,offset:.2},{backgroundColor:'transparent'}],{duration:400,fill:'none'})}
/* the pipeline comes together, once for each visit */
function assemble(pipe){if(!on())return;const j=job(940);[...pipe.querySelectorAll('.floor i')].forEach((f,k)=>{run(j,f,[{transform:'translateY(-30rem)',opacity:0},{transform:'translateY(0)',opacity:1}],{duration:360,delay:k*45,easing:'cubic-bezier(.2,.7,.2,1)',fill:'backwards'})});
 [...pipe.querySelectorAll('.stages button')].forEach((b,k)=>{const u=document.createElement('u');b.append(u);j.nodes.push(u);run(j,u,[{transform:'scaleX(0)',opacity:1},{transform:'scaleX(1)',opacity:1,offset:.5},{transform:'scaleX(1)',opacity:0}],{duration:420,delay:260+k*45})});
 const p=pipe.getBoundingClientRect(),s=pipe.querySelector('.stages').getBoundingClientRect(),n=pipe.querySelectorAll('.stages button').length;if(!pipe.classList.contains('cam'))for(let k=0;k<n;k++)sparks(j,[[p.left+scrollX+(k+.06)*p.width/n,s.top+scrollY-4]],'#fff',330+k*45,260,3)}
document.addEventListener('pointerdown',finish,true);document.addEventListener('keydown',e=>{if(!/^(Shift|Control|Alt|Meta|Tab)$/.test(e.key))finish()},true);
addEventListener('wheel',()=>live.length&&finish(),{passive:true,capture:true});
export const FX={on,finish,morph,unfold,card,lane,flash,assemble,sparks,get busy(){return live.length},later(f,ms){flush=f;setTimeout(()=>{if(flush===f){flush=null;f()}},ms)},
 get mode(){return mode},set(m){const shown=mq.matches&&m==='full'?'calm':m;if(m===mode&&root.dataset.fx===shown)return;mode=m;finish();root.dataset.fx=shown},reduced:()=>mq.matches};
mq.addEventListener&&mq.addEventListener('change',()=>FX.set(mode));
