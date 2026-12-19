const $ = s => document.querySelector(s);
const el = (tag, text, cls) => {const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
let selected=null, offset=0, query='', request=0;
async function api(url){const r=await fetch(url);const d=await r.json();if(!r.ok)throw Error(d.error||'读取失败');return d;}
function error(e){$('#list-status').textContent='读取失败：'+e.message;}
async function refresh(updateDetail=true){
  const s=await api('/api/summary');$('#stats').replaceChildren();
  for(const [key,label] of [['notes','笔记'],['comments','评论及回复'],['resolved_replies','明确回复关系'],['unknown_relations','关系待确认'],['observations','历史观察']]){
    const box=el('div');box.append(el('strong',s[key]),el('span',label));$('#stats').append(box);
  }
  offset=0;$('#notes').replaceChildren();await list();if(selected&&updateDetail)await show(selected);
}
// 后台落库自动更新列表与统计，保留正在阅读的评论与筛选条件。
setInterval(()=>{if(!document.hidden)refresh(false).catch(error);},15000);
async function list(){
  const data=await api('/api/notes?q='+encodeURIComponent(query)+'&offset='+offset+'&limit=100');
  for(const n of data){const b=el('button',undefined,'note-card');b.dataset.noteId=n.id;
    b.classList.toggle('active',n.id===selected);b.append(el('strong',n.title||n.content.slice(0,35)||'无标题笔记'),
      el('small',(n.author||'未知作者')+' · '+n.loaded_comments+' 条已收录 · '+(n.media_type==='image'?'图文':n.media_type==='video'?'历史视频样本':'历史类型未知')));
    b.onclick=()=>show(n.id).catch(error);$('#notes').append(b);
  }
  offset+=data.length;$('#more').hidden=data.length<100;$('#list-status').textContent=offset?'已列出 '+offset+' 篇笔记':'没有匹配的笔记';
}
async function show(id){
  selected=id;const token=++request;const n=await api('/api/notes/'+encodeURIComponent(id));if(token!==request)return;
  for(const b of document.querySelectorAll('.note-card'))b.classList.toggle('active',b.dataset.noteId===id);
  const root=$('#detail');root.replaceChildren();root.append(el('p',n.author||'未知作者','eyebrow'),el('h2',n.title||'无标题笔记'));
  if(n.url){try{const u=new URL(n.url);if(u.protocol==='https:'&&u.hostname==='www.xiaohongshu.com'){
    const a=el('a','在小红书查看原笔记');a.href=u.href;a.target='_blank';a.rel='noreferrer noopener';root.append(a);}}catch{}}
  root.append(el('p','首次收录 '+n.first_seen+' · 最近观察 '+n.last_seen,'muted'),el('div',n.content||'仅收录搜索卡片，尚未读取笔记正文。','body-text'));
  for(const d of (n.relevance||[]).slice(0,2))root.append(el('p',(d.stage==='title'?'标题判断':'正文判断')+' · '+({keep:'保留',skip:'跳过',uncertain:'待确认'}[d.decision])+'：'+d.reason,'notice'));
  const unknown=n.comments.filter(c=>['legacy_unknown','unresolved'].includes(c.relation_source)).length;
  if(unknown)root.append(el('p',unknown+' 条评论的具体关系未确认，单独展示，不推断上下文。','notice'));
  root.append(el('h3','评论与回复关系'));
  const tools=el('div',undefined,'tools'),input=el('input');input.placeholder='筛选评论文字或作者';input.setAttribute('aria-label','筛选评论');
  const label=el('label'),check=el('input');check.type='checkbox';label.append(check,document.createTextNode(' 仅显示关系未确认'));
  const mode=el('select');mode.setAttribute('aria-label','评论排列方式');
  for(const [value,text] of [['page','按页面楼层排列'],['chain','按直接回复链排列']]){const option=el('option',text);option.value=value;mode.append(option);}
  tools.append(input,label,mode);root.append(tools);
  const discussion=el('section');root.append(discussion);
  const byId=new Map(n.comments.map(c=>[c.id,c]));
  function render(){
    discussion.replaceChildren();const term=input.value.trim().toLowerCase();const wanted=new Set();
    for(const c of n.comments){if((!term||(c.author+' '+c.content).toLowerCase().includes(term))&&(!check.checked||['legacy_unknown','unresolved'].includes(c.relation_source)))wanted.add(c.id);}
    // 筛选时补上已有祖先，避免把回复单独展示成脱离上下文的推荐。
    for(const id of [...wanted]){let p=byId.get(id)?.parent_id;const seen=new Set();while(p&&byId.has(p)&&!seen.has(p)){seen.add(p);wanted.add(p);p=byId.get(p).parent_id;}}
    const children=new Map(),tops=[],unknownRows=[];
    for(const c of n.comments){if(!wanted.has(c.id))continue;
      if(['legacy_unknown','unresolved'].includes(c.relation_source)){unknownRows.push(c);continue;}
      if(c.parent_id&&byId.has(c.parent_id)&&wanted.has(c.parent_id)){
        if(!children.has(c.parent_id))children.set(c.parent_id,[]);children.get(c.parent_id).push(c);
      }else tops.push(c);
    }
    const rendered=new Set();
    function node(c,depth=0){
      if(rendered.has(c.id))return null;rendered.add(c.id);
      const block=el('div',undefined,'comment');block.id='c-'+c.id;
      const who=el('div',undefined,'who');who.append(el('strong',c.author||'未知作者'),el('span',c.is_reply?'回复':'主评论','badge'),el('small','点赞显示 '+c.likes+' · '+c.date_label));block.append(who);
      if(c.parent_id){const parent=byId.get(c.parent_id),to=el('div','回复 '+(c.reply_to_author||parent?.author||'未知作者'),'reply-target');
        if(parent){const b=el('button','定位被回复评论');b.onclick=()=>{const t=document.getElementById('c-'+parent.id);t?.scrollIntoView({block:'center',behavior:'smooth'});t?.classList.add('selected');};to.append(b);block.append(to,el('div',parent.content,'quote'));}
        else {to.append(document.createTextNode(' · 目标原文未加载（'+c.parent_id+'）'));block.append(to);}
      } else if(c.is_reply||['legacy_unknown','unresolved'].includes(c.relation_source))block.append(el('div','具体被回复对象未确认','muted'));
      block.append(el('p',c.content),el('small','ID '+c.id+' · 主评论 '+(c.root_id||'未知')+' · 来源 '+c.relation_source));
      if(mode.value==='chain'&&depth<40){const sub=el('div',undefined,'children');for(const child of children.get(c.id)||[]){const v=node(child,depth+1);if(v)sub.append(v);}block.append(sub);}
      return block;
    }
    if(mode.value==='page'){
      const floors=new Map();
      for(const c of n.comments){if(!wanted.has(c.id))continue;
        const floor=c.dom_root_id||c.root_id;
        if(!floor)continue;
        if(!floors.has(floor))floors.set(floor,[]);floors.get(floor).push(c);
      }
      for(const [floor,rows] of floors){const section=el('section',undefined,'floor');
        const main=byId.get(floor);section.append(el('h3','讨论楼层 · '+(main?.author||'主评论未加载')));
        for(const c of rows){const block=node(c);if(!block)continue;
          if((c.dom_depth??(c.is_reply?1:0))>0){const wrap=el('div',undefined,'children');wrap.append(block);section.append(wrap);}else section.append(block);
        }discussion.append(section);
      }
    }else{for(const c of tops){const v=node(c);if(v)discussion.append(v);}}
    // 缺失关系及异常循环也保留，不能让数据在树形渲染中消失。
    const remaining=n.comments.filter(c=>wanted.has(c.id)&&!rendered.has(c.id));
    if(remaining.length){const sec=el('section',undefined,'unresolved');sec.append(el('h3','关系未确认 / 未接入讨论树'));for(const c of remaining){const v=node(c);if(v)sec.append(v);}discussion.append(sec);}
    if(!wanted.size)discussion.append(el('p','没有匹配的已收录评论。','muted'));
  }
  input.oninput=render;check.onchange=render;mode.onchange=render;render();
  const hist=el('details');hist.append(el('summary','采集历史与展开操作（'+n.runs.length+' 轮，'+n.events.length+' 条最近操作）'));
  for(const r of n.runs){hist.append(el('p',(r.keyword||'单篇笔记')+' · '+r.status+' · '+r.started_at,'muted'));let limits=[];try{limits=JSON.parse(r.limitations_json);}catch{}for(const msg of limits)hist.append(el('p',msg,'muted'));}
  for(const e of n.events){const pre=el('pre');try{pre.textContent=JSON.stringify(JSON.parse(e.payload_json),null,2);}catch{pre.textContent=e.kind;}hist.append(pre);}root.append(hist);
  const revisions=el('details');revisions.append(el('summary','最近 '+n.observations.length+' 条历史观察（含内容与关系原始值）'));
  for(const o of n.observations){const item=el('details');item.append(el('summary',o.comment_id+' · '+o.observed_at));
    const pre=el('pre');try{pre.textContent=JSON.stringify(JSON.parse(o.payload_json),null,2);}catch{pre.textContent='观察记录无法解析';}item.append(pre);revisions.append(item);}root.append(revisions);
}
$('#search').onsubmit=e=>{e.preventDefault();query=$('#query').value.trim();offset=0;$('#notes').replaceChildren();list().catch(error);};
$('#more').onclick=()=>list().catch(error);$('#refresh').onclick=()=>refresh().catch(error);refresh().catch(error);
