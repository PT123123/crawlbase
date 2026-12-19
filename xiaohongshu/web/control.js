const controlStates={idle:'空闲',queued:'正在启动',running:'正在采集',pausing:'正在暂停',paused:'已暂停',stopping:'正在停止',
  completed:'已完成',stopped:'已停止',failed:'失败',blocked:'采集受限',needs_login:'需要登录',interrupted:'进程已退出'};
const activeStates=new Set(['queued','running','pausing','paused','stopping']);
let currentJob=null, latestGate=null, sending=false, pollBusy=false, controlOnline=false, lastSeenJobId=null;
const c$=s=>document.querySelector(s);
function timeText(t){return t?new Date(t*1000).toLocaleString('zh-CN',{hour12:false}):'—';}
function message(text,bad=false){const e=c$('#control-message');e.textContent=text;e.classList.toggle('error',bad);}
async function postControl(action,body){
  const s=await fetch('/api/control-session',{cache:'no-store'});if(!s.ok)throw Error('控制台连接失败');const {token}=await s.json();
  const response=await fetch('/api/jobs/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':token},body:JSON.stringify(body)});
  const data=await response.json();if(!response.ok)throw Error(data.error||'操作失败');return data;
}
function buttons(){
  const state=currentJob?.status||'idle',busy=activeStates.has(state);
  c$('#start').disabled=!controlOnline||sending||busy||!latestGate?.allowed;
  c$('#pause').disabled=!controlOnline||sending||!['queued','running'].includes(state);
  c$('#resume').disabled=!controlOnline||sending||!['paused','pausing'].includes(state)||currentJob?.desired==='run';
  c$('#stop').disabled=!controlOnline||sending||!busy||state==='stopping';
  c$('#check-login').disabled=!controlOnline||sending||busy;c$('#open-login').disabled=!controlOnline||sending||busy;
}
async function pollStatus(){
  if(pollBusy)return;pollBusy=true;
  try{
    const response=await fetch('/api/jobs/status',{cache:'no-store'});if(!response.ok)throw Error('读取状态失败');
    const data=await response.json();currentJob=data.job;latestGate=data.gate;controlOnline=true;
    if((currentJob?.id||null)!==lastSeenJobId){message('');lastSeenJobId=currentJob?.id||null;}
    const state=currentJob?.status||'idle',p=currentJob?.progress||{};
    c$('#job-status').textContent=state==='paused'&&currentJob.desired==='run'?'正在恢复':state==='running'&&p.continuous?(p.waiting?'持续采集 · 等待下一批':'持续采集中'):controlStates[state]||state;
    c$('#job-status').dataset.state=state;c$('#job-phase').textContent=currentJob?.phase||'尚未启动采集任务';
    const progress=c$('#job-progress');
    if(p.notes_total){progress.value=Math.min(100,Math.round((p.notes_completed||0)/p.notes_total*100));}
    else if(activeStates.has(state)){progress.removeAttribute('value');}
    else progress.value=state==='completed'?100:0;
    c$('#job-counts').replaceChildren();
    if(p.continuous){const e=document.createElement('span');e.textContent='第 '+p.batch_number+' 批 · 已完成批次累计 '+(p.total_notes||0)+' 篇 / '+(p.total_comments||0)+' 条评论';c$('#job-counts').append(e);}
    if(p.pacing==='adaptive'){const e=document.createElement('span');e.textContent='按加载状态等待 · 最近 '+(p.last_load_wait_ms/1000).toFixed(1)+' 秒';c$('#job-counts').append(e);}
    if(p.relevance_skipped!==undefined){const e=document.createElement('span');e.textContent='本批无关跳过 '+p.relevance_skipped+' 篇 · 已保留 '+(p.notes_kept||0)+' 篇';c$('#job-counts').append(e);}
    for(const text of ['笔记 '+(p.notes_completed||0)+' / '+(p.notes_total??'—'),'评论 '+(p.comments_collected||0),
      '展开成功 '+(p.expansions||0)+' 次','已跳过 '+(p.skipped||0)+' 篇']){const e=document.createElement('span');e.textContent=text;c$('#job-counts').append(e);}
    c$('#job-note').textContent=typeof p.logged_in==='boolean'?'登录状态：'+(p.logged_in?'已登录，可复用保存的会话':'未登录，请打开登录页扫码'):
      p.waiting?'下一批预计：'+timeText(p.next_batch_at)+' · 关键词：'+(p.keyword||''):
      p.current_note?'当前笔记：'+p.current_note:(p.keyword||currentJob?.params?.query?'本轮：'+(p.keyword||currentJob.params.query):'');
    const queue=activeStates.has(state)?currentJob?.params?.queries||null:null;
    c$('#queue-box').hidden=!queue;
    if(queue)renderQueue(queue);
    const gate=latestGate;
    c$('#gate').textContent=activeStates.has(state)?'本轮任务尚未结束，继续或停止后可开始其他任务':
      gate.allowed?'交互式采集：随时手动开始 · 今日已执行 '+gate.runs_today+' 轮':
      '暂不能开始：'+gate.reason.replace(/^[a-z_]+:\s*/,'')+(gate.next_eligible_at?' · 间隔参考时间 '+timeText(gate.next_eligible_at):'');
    c$('#gate').classList.toggle('limited',!gate.allowed);
    c$('#heartbeat').textContent=currentJob?' · 最近心跳 '+timeText(currentJob.updated_at):'';
    c$('#job-logs').replaceChildren();
    for(const line of data.logs){const li=document.createElement('li');li.textContent=timeText(line.at)+'  '+line.message;c$('#job-logs').append(li);}
    if(!data.logs.length){const li=document.createElement('li');li.textContent='本轮尚无操作日志';c$('#job-logs').append(li);}
    if(currentJob?.error)message(currentJob.error,true);
    if(p.relevance_engine==='unavailable')message('语义判断暂不可用，当前保留不确定项；详见判断记录',true);
    buttons();
  }catch(e){controlOnline=false;c$('#job-status').textContent='连接中断';buttons();message(e.message,true);}
  finally{pollBusy=false;}
}
async function send(action,body){
  if(sending)return;sending=true;buttons();
  try{await postControl(action,body);message(({start:'任务已受理',pause:'已请求暂停，等待当前操作结束',resume:'已请求继续',stop:'已请求停止，等待保存数据',queries:'关键词队列已更新，从下一批搜索生效'})[action]);}
  catch(e){message(e.message,true);}
  finally{sending=false;await pollStatus();buttons();}
}
function renderQueue(queries){
  const root=c$('#queue-chips');root.replaceChildren();
  for(const q of queries){
    const chip=document.createElement('span');chip.className='queue-chip';
    const text=document.createElement('span');text.textContent=q;chip.append(text);
    const del=document.createElement('button');del.type='button';del.className='queue-del';del.textContent='✕';
    del.title='删除关键词：'+q;del.setAttribute('aria-label','删除关键词 '+q);
    del.onclick=()=>{if(queries.length<=1){message('至少保留一个关键词',true);return;}sendQueries(queries.filter(x=>x!==q));};
    chip.append(del);root.append(chip);
  }
}
async function sendQueries(queries){
  if(!currentJob||!activeStates.has(currentJob.status))return;
  try{await postControl('queries',{job_id:currentJob.id,queries});message('关键词队列已更新，从下一批搜索生效');}
  catch(e){message(e.message,true);return;}
  await pollStatus();
}
c$('#queue-add').onsubmit=e=>{e.preventDefault();
  if(!currentJob||!activeStates.has(currentJob.status))return;
  const value=c$('#queue-new').value.trim();if(!value)return;
  const queries=currentJob.params?.queries||[];
  if(queries.includes(value)){message('该关键词已在队列中',true);return;}
  if(queries.length>=20){message('关键词队列最多 20 个',true);return;}
  c$('#queue-new').value='';sendQueries([...queries,value]);
};
const queueArea=c$('#collect-queries'),queryInput=c$('#collect-query');
let queueTouched=false;
queueArea.addEventListener('input',()=>queueTouched=true);
queryInput.addEventListener('input',()=>{if(!queueTouched)queueArea.value=queryInput.value;});
function queueLines(){return queueArea.value.split('\n').map(s=>s.trim()).filter(Boolean);}
function syncQueueEditor(){c$('#queue-editor').hidden=!(c$('#continuous').checked&&c$('#collect-action').value==='research');}
c$('#continuous').onchange=syncQueueEditor;c$('#collect-action').onchange=syncQueueEditor;syncQueueEditor();
c$('#collect-form').onsubmit=e=>{e.preventDefault();if(!c$('#collect-form').reportValidity())return;
  const continuous=c$('#continuous').checked&&c$('#collect-action').value==='research';
  const lines=queueLines();
  if(continuous&&(lines.length>20||lines.some(l=>l.length>200))){message('关键词队列需要 1..20 行，每行不超过 200 字',true);return;}
  const params={query:queryInput.value,goal:c$('#research-goal').value,notes:Number(c$('#limit-notes').value),
    comments:Number(c$('#limit-comments').value),scrolls:Number(c$('#limit-scrolls').value),expand_replies:Number(c$('#limit-expand').value),continuous};
  if(continuous&&lines.length)params.queries=lines;
  send('start',{action:c$('#collect-action').value,params});
};
for(const action of ['pause','resume','stop'])c$('#'+action).onclick=()=>currentJob&&send(action,{job_id:currentJob.id});
c$('#check-login').onclick=()=>send('start',{action:'check',params:{}});
c$('#open-login').onclick=()=>send('start',{action:'login',params:{}});
pollStatus();setInterval(pollStatus,2000);
async function pollRelevance(){
  try{const r=await fetch('/api/relevance',{cache:'no-store'});if(!r.ok)return;const rows=await r.json();
    const root=c$('#relevance-log');root.replaceChildren();
    for(const d of rows){const li=document.createElement('li');li.textContent=(d.stage==='title'?'标题':'正文')+' · '+({keep:'保留',skip:'跳过',uncertain:'待确认'}[d.decision]||d.decision)+' · '+d.title+'：'+d.reason+'（'+(d.engine==='unavailable'?'模型不可用':d.score+' 分')+'）';root.append(li);}
    if(!rows.length){const li=document.createElement('li');li.textContent='等待首次判断';root.append(li);}
  }catch{}}
pollRelevance();setInterval(pollRelevance,5000);
