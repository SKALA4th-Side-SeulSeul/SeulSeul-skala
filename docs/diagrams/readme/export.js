// README 그림 원본(design.html)을 docs/assets/readme/의 PNG로 내보낸다.
// 준비: Pretendard 글꼴과 Chrome 설치, 저장소 밖에서 npm i puppeteer-core@23
// 실행: NODE_PATH=<설치한 node_modules> node docs/diagrams/readme/export.js
// 글자 겹침, 상자 넘침, 글꼴 미적용을 찾으면 내용을 출력하고 종료 코드 1로 끝낸다.
const p=require('puppeteer-core'),path=require('path'),fs=require('fs');setTimeout(()=>{console.log('시한 초과');process.exit(1)},55000);
(async()=>{const out=path.resolve(process.argv[2]||path.join(__dirname,'../../assets/readme'));const b=await p.launch({channel:'chrome',headless:true,args:['--allow-file-access-from-files']});let bad=0;
for(const t of ['light','dark']){const g=await b.newPage();await g.setViewport({width:960,height:4200,deviceScaleFactor:2});await g.goto('file:///'+path.join(__dirname,'design.html').replace(/\\/g,'/'));
await g.evaluate(async t=>{document.body.className=t;await Promise.all([500,600,700,800].map(w=>document.fonts.load(w+' 16px P','가')));await document.fonts.ready;draw()},t);
const r=await g.evaluate(()=>{const e=[];const fonts=[...document.fonts].filter(f=>f.status!=='loaded').length;if(fonts)e.push('글꼴 미적용 '+fonts);
document.querySelectorAll('.art').forEach(A=>{const o=A.getBoundingClientRect(),T=[],w=document.createTreeWalker(A,4);while(w.nextNode()){const n=w.currentNode;if(!n.textContent.trim())continue;const q=document.createRange();q.selectNodeContents(n);for(const c of q.getClientRects()){if(c.width<2)continue;const k=(c.height-parseFloat(getComputedStyle(n.parentElement).fontSize))/2;T.push({s:n.textContent.trim().slice(0,18),x:c.left,r:c.right,y:c.top+Math.max(k,0)+1,b:c.bottom-Math.max(k,0)-1,n})}}
T.forEach((a,i)=>{if(a.x<o.left+20||a.r>o.right-20||a.b>o.bottom-14)e.push(A.id+' 가장자리: '+a.s);T.slice(i+1).forEach(c=>{if(a.x<c.r-1&&c.x<a.r-1&&a.y<c.b&&c.y<a.b)e.push(`${A.id} 겹침: ${a.s} / ${c.s}`)});
if(a.n.parentElement.closest('.lab'))A.querySelectorAll('.vm,.card,.tb').forEach(v=>{const q=v.getBoundingClientRect(),hit=a.x<q.right+3&&a.r>q.left-3&&a.y<q.bottom+3&&a.b>q.top-3,inn=a.x>q.left+3&&a.r<q.right-3&&a.y>q.top+3&&a.b<q.bottom-3;if(hit&&!inn)e.push(A.id+' 라벨이 테두리에 걸침: '+a.s)});const box=a.n.parentElement.closest('.mini,.card,.tb,.bt');if(box){const q=box.getBoundingClientRect();if(a.r>q.right-5||a.x<q.left+5||a.b>q.bottom-4)e.push(A.id+' 상자 넘침: '+a.s)}});
A.querySelectorAll('path.wire').forEach(P=>{for(let i=0,n=P.getTotalLength();i<=n;i+=3){const q=P.getPointAtLength(i),x=q.x+o.left,y=q.y+o.top,h=T.find(a=>{const m=a.n.parentElement.closest('.lab')?7:3;return x>a.x-m&&x<a.r+m&&y>a.y-m&&y<a.b+m});if(h){e.push(A.id+' 선과 겹침: '+h.s);break}}})});return e});
bad+=r.length;r.forEach(x=>console.log(t,x));
for(const h of await g.$$('.art')){const id=await h.evaluate(e=>e.id);const one=id.startsWith('hero');if(one&&t==='dark')continue;await h.screenshot({path:`${out}/${one?id:id+'-'+t}.png`,omitBackground:true})}}
console.log('문제 '+bad+'건');await Promise.race([b.close(),new Promise(r=>setTimeout(r,2000))]);process.exit(bad?1:0)})()
