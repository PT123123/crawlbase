// 耗时图表页：从 /api/timings?series=1 拉窗口内原始样本，手绘 SVG 折线图与步骤条形图。
const q=s=>document.querySelector(s);
const SVGNS='http://www.w3.org/2000/svg';
const PALETTE=['#9bd5b0','#e7cc86','#f1a69f','#8fc1e3','#c9a3e0','#9fd0d5','#d5c6a3','#a3d59b'];
let data=null,hiddenSet=new Set(),knownLabels=new Set(),paused=false,lastSig='';
const dataSig=d=>Object.entries(d.endpoints).map(([l,e])=>l+':'+e.samples.length+':'+(e.samples.length?e.samples[e.samples.length-1][0]:0)).join('|');
const fmt=v=>v>=100?v.toFixed(0):v>=10?v.toFixed(1):v.toFixed(2);
function svgEl(tag,attrs){const e=document.createElementNS(SVGNS,tag);for(const k in attrs)e.setAttribute(k,attrs[k]);return e;}
function niceMax(v){if(!(v>0))return 1;const p=Math.pow(10,Math.floor(Math.log10(v)));const n=v/p;return (n<=1?1:n<=2?2:n<=5?5:10)*p;}
function p95(vals){if(!vals.length)return 0;const s=[...vals].sort((a,b)=>a-b);return s[Math.min(s.length-1,Math.round(0.95*(s.length-1)))];}
function avg(vals){return vals.length?vals.reduce((a,b)=>a+b,0)/vals.length:0;}
function peak(e){return e.samples.length?Math.max(...e.samples.map(s=>s[1])):0;}
function clock(t){return new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false});}
function frameChart(fig,W,H){fig.replaceChildren();const svg=svgEl('svg',{viewBox:`0 0 ${W} ${H}`,role:'img'});fig.append(svg);return svg;}
function emptyChart(fig,msg){fig.replaceChildren();const p=document.createElement('p');p.className='muted';p.textContent=msg;fig.append(p);}

function drawTotal(){
  const fig=q('#chart-total');
  for(const [l,e] of Object.entries(data.endpoints).filter(([,e])=>e.samples.length))
    if(!knownLabels.has(l)){knownLabels.add(l);if(!l.startsWith('/api/'))hiddenSet.add(l);}
  const visible=Object.entries(data.endpoints).filter(([l,e])=>e.samples.length&&!hiddenSet.has(l));
  if(!visible.length){emptyChart(fig,'暂无样本；控制台页面的轮询会持续产生数据。');return;}
  const W=940,H=300,L=64,R=14,T=16,B=36;
  const tmin=Math.min(...visible.map(([,e])=>e.samples[0][0]));
  const tmax=Math.max(...visible.map(([,e])=>e.samples[e.samples.length-1][0]));
  const ymax=niceMax(Math.max(...visible.map(([,e])=>peak(e))));
  const x=t=>L+(tmax>tmin?(t-tmin)/(tmax-tmin):0)*(W-L-R);
  const y=v=>T+(1-v/ymax)*(H-T-B);
  const svg=frameChart(fig,W,H);
  for(let i=0;i<=4;i++){const gy=y(ymax*i/4);
    svg.append(svgEl('line',{x1:L,x2:W-R,y1:gy,y2:gy,stroke:'#303e35','stroke-width':1}));
    const lab=svgEl('text',{x:L-8,y:gy+4,'text-anchor':'end','class':'axis'});lab.textContent=fmt(ymax*i/4);svg.append(lab);}
  const span=tmax-tmin||1;
  for(let i=0;i<=4;i++){const t=tmin+span*i/4;
    const lab=svgEl('text',{x:x(t),y:H-10,'text-anchor':i?'middle':'start','class':'axis'});lab.textContent=clock(t);svg.append(lab);}
  visible.forEach(([label,e],idx)=>{
    const color=PALETTE[idx%PALETTE.length];
    const pts=e.samples.map(([t,ms])=>x(t).toFixed(1)+','+y(ms).toFixed(1)).join(' ');
    svg.append(svgEl('polyline',{points:pts,fill:'none',stroke:color,'stroke-width':1.6,'stroke-linejoin':'round'}));
    if(e.samples.length<=30)for(const [t,ms] of e.samples)svg.append(svgEl('circle',{cx:x(t),cy:y(ms),r:2.4,fill:color}));
  });
}

function drawSteps(){
  const fig=q('#chart-steps'),sel=q('#endpoint-pick');
  const withSteps=Object.keys(data.endpoints).filter(l=>Object.keys(data.endpoints[l].steps||{}).length);
  if(!withSteps.length){sel.replaceChildren();emptyChart(fig,'暂无步骤数据；打开一篇笔记或等待状态轮询后出现。');return;}
  const sig=withSteps.join('\u0000');
  if(sel.dataset.sig!==sig){
    const prev=sel.value;
    sel.replaceChildren();
    for(const l of withSteps){const o=document.createElement('option');o.value=l;o.textContent=l;sel.append(o);}
    sel.value=withSteps.includes(prev)?prev:(withSteps.find(l=>l.startsWith('/api/'))||withSteps[0]);
    sel.dataset.sig=sig;
  }
  if(!withSteps.includes(sel.value))sel.value=withSteps.find(l=>l.startsWith('/api/'))||withSteps[0];
  const ep=data.endpoints[sel.value];
  const rows=[['总计 · 整个请求',ep.samples],...Object.entries(ep.steps||{})];
  const stats=rows.map(([name,samples])=>({name,n:samples.length,vals:samples.map(s=>s[1])}));
  const W=940,rowH=30,L=170,R=170,T=24;
  const H=T+stats.length*rowH+16;
  const maxv=niceMax(Math.max(...stats.map(s=>Math.max(...s.vals,0))));
  const svg=frameChart(fig,W,H);
  const bw=W-L-R;
  for(let i=1;i<=4;i++){const gx=L+bw*i/4;
    svg.append(svgEl('line',{x1:gx,x2:gx,y1:T-6,y2:H-8,stroke:'#303e35','stroke-width':1}));
    const lab=svgEl('text',{x:gx+4,y:T-10,'class':'axis'});lab.textContent=fmt(maxv*i/4);svg.append(lab);}
  stats.forEach((s,i)=>{
    const cy=T+i*rowH+rowH/2;
    svg.append(svgEl('line',{x1:L,x2:W-R,y1:cy,y2:cy,stroke:'#2a362e','stroke-width':1}));
    const nameLab=svgEl('text',{x:L-10,y:cy+4,'text-anchor':'end','class':'axis'});nameLab.textContent=s.name;svg.append(nameLab);
    const p=p95(s.vals),a=avg(s.vals);
    svg.append(svgEl('rect',{x:L,y:cy-7,width:Math.max(1.5,p/maxv*bw),height:14,rx:3,fill:'#4b6956'}));
    svg.append(svgEl('rect',{x:L,y:cy-2.5,width:Math.max(1,a/maxv*bw),height:5,rx:2,fill:'#9bd5b0'}));
    const valLab=svgEl('text',{x:L+Math.max(1.5,p/maxv*bw)+8,y:cy+4,'class':'axis'});
    valLab.textContent=`p95 ${fmt(p)} · 均 ${fmt(a)} · ${s.n}条`;svg.append(valLab);
  });
}

function drawLegend(){
  const box=q('#legend');box.replaceChildren();
  const labels=Object.keys(data.endpoints).sort((a,b)=>peak(data.endpoints[b])-peak(data.endpoints[a]));
  labels.forEach((l,idx)=>{
    const b=document.createElement('button');b.type='button';b.textContent=l;
    b.classList.toggle('off',hiddenSet.has(l));b.style.borderColor=PALETTE[idx%PALETTE.length];
    b.onclick=()=>{hiddenSet.has(l)?hiddenSet.delete(l):hiddenSet.add(l);drawLegend();drawTotal();};
    box.append(b);
  });
}

function render(){
  if(!data)return;
  q('#win-n').textContent=data.window;
  const eps=Object.values(data.endpoints).filter(e=>e.samples.length);
  let ageText='暂无样本';
  if(eps.length){const latest=Math.max(...eps.map(e=>e.samples[e.samples.length-1][0]));
    const age=Math.max(0,Date.now()/1000-latest);
    ageText='最近样本 '+(age<90?Math.round(age)+' 秒前':Math.round(age/60)+' 分钟前');}
  q('#perf-meta').textContent=`每接口保留最近 ${data.window} 条 · ${ageText} · ${paused?'刷新已暂停':'每 5 秒刷新'}`;
  drawTotal();drawLegend();drawSteps();
}

async function pull(force){
  if(!force&&(paused||document.hidden))return;
  try{const r=await fetch('/api/timings?series=1',{cache:'no-store'});if(!r.ok)return;
    const d=await r.json();
    const sig=dataSig(d);
    if(!force&&sig===lastSig)return;  // 窗口没滑动就不重绘，避免闪烁
    lastSig=sig;data=d;render();}
  catch{q('#perf-meta').textContent='统计读取失败，将在下轮重试';}
}
q('#pause-refresh').onclick=()=>{paused=!paused;q('#pause-refresh').textContent=paused?'继续刷新':'暂停刷新';if(!paused)pull(true);};
q('#endpoint-pick').onchange=()=>{if(data)drawSteps();};
pull(true);setInterval(pull,5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)pull(true);});
