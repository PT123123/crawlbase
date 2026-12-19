// 各步骤耗时窗口统计：轮询 /api/timings，展示每个接口最近 N 条请求的耗时分布。
const p$=s=>document.querySelector(s);
function msText(v){if(v==null||v===undefined)return '—';return v>=100?v.toFixed(0):v>=10?v.toFixed(1):v.toFixed(2);}
function sizeText(n){if(!n)return '—';if(n<1024)return n+' B';if(n<1048576)return (n/1024).toFixed(1)+' KB';return (n/1048576).toFixed(2)+' MB';}
function ageText(ts){const d=Math.max(0,Date.now()/1000-ts);return d>=90?Math.round(d/60)+' 分钟前':d>=1?Math.round(d)+' 秒前':'刚刚';}
function row(values,cls){const tr=document.createElement('tr');if(cls)tr.className=cls;for(const v of values){const td=document.createElement('td');td.textContent=v;tr.append(td);}return tr;}
async function pollPerf(force){
  if(!force&&document.hidden)return;
  try{const r=await fetch('/api/timings',{cache:'no-store'});if(!r.ok)return;const d=await r.json();
    const list=Object.entries(d.endpoints||{});
    if(!list.length){p$('#perf-meta').textContent='暂无样本，页面每次轮询都会计入';p$('#perf-table tbody').replaceChildren();return;}
    list.sort((a,b)=>(b[1].p95_ms||0)-(a[1].p95_ms||0));
    const slow=list[0][1];
    p$('#perf-meta').textContent='每接口保留最近 '+d.window+' 条样本 · 最慢 p95 '+msText(slow.p95_ms)+'ms（'+list[0][0]+'）· 最近样本 '+ageText(slow.last_at);
    const tbody=p$('#perf-table tbody');tbody.replaceChildren();
    for(const [label,s] of list){
      tbody.append(row([label,s.count,msText(s.last_ms),msText(s.avg_ms),msText(s.p50_ms),msText(s.p95_ms),msText(s.max_ms),sizeText(s.bytes_avg),s.errors||'0']));
      const steps=Object.entries(s.steps||{}).sort((a,b)=>(b[1].p95_ms||0)-(a[1].p95_ms||0));
      for(const [name,st] of steps)
        tbody.append(row(['└ '+name,st.count,msText(st.last_ms),msText(st.avg_ms),msText(st.p50_ms),msText(st.p95_ms),msText(st.max_ms),'',''],'step'));
    }
  }catch{p$('#perf-meta').textContent='统计读取失败，将在下轮重试';}
}
pollPerf(true);setInterval(pollPerf,5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)pollPerf(true);});
