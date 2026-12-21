'use strict';
const $ = s => document.querySelector(s);
const paths = {
  folder:'M3 6a2 2 0 012-2h5l2 3h7a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z',
  chat:'M5 4h14a2 2 0 012 2v10a2 2 0 01-2 2H9l-5 3V6a2 2 0 012-2M8 9h9m-9 4h6',
  memory:'M12 3l10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  review:'M8 5H5v16h14V5h-3M9 3h6v4H9zM8 13l3 3 5-5',
  branch:'M6 8v8m0 0c0-5 12-1 12-8M9 5a3 3 0 11-6 0 3 3 0 016 0m12 0a3 3 0 11-6 0 3 3 0 016 0M9 19a3 3 0 11-6 0 3 3 0 016 0',
  search:'M17 10a7 7 0 11-14 0 7 7 0 0114 0m-2 5 6 6',
  refresh:'M21 4v6h-6M3 20v-6h6M4 9a8.5 8.5 0 0116-1l1 2M3 14l1 2a8.5 8.5 0 0016-1',
  right:'M9 6l6 6-6 6', left:'M15 6l-6 6 6 6', menu:'M3 6h18M3 12h18M3 18h18',
  copy:'M9 9h12v12H9zM5 15H3V3h12v2',
  goal:'M21 12a9 9 0 11-9-9m5 9a5 5 0 11-5-5m0 5 9-9m-4 0v4h4',
  constraint:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5',
  decision:'M21 12a9 9 0 11-9-9 9 9 0 019 9M8 12l3 3 5-6',
  progress:'M3 17l6-6 4 4 8-9m-6 0h6v6', next:'M4 12h16m-6-6 6 6-6 6',
  open:'M21 12a9 9 0 11-9-9 9 9 0 019 9M9 9a3 3 0 116 0c0 3-3 2-3 5m0 3v.1',
  detail:'M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h4'
};
const kinds = {goal:'目标',constraint:'约束',decision:'决策',progress:'进展',open:'待核实',next:'下一步',detail:'细节'};
const states = {idle:'暂无提案',running:'生成中',failed:'生成失败',expired:'已超时',cancelled:'已取消',ready:'待审核',invalid:'未通过校验'};
const tabs = {memory:'全部记忆',chat:'原始对话',review:'提案审核',branch:'旁支关系'};
const roles = {user:'用户', assistant:'Codex'};
function icon(name, size=17) {
  const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg');
  for (const [k,v] of Object.entries({viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor',
    'stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'})) svg.setAttribute(k,v);
  const p=document.createElementNS(ns,'path');
  p.setAttribute('d',paths[name] || paths.detail);
  svg.append(p);
  return svg;
}
// All project strings, including quotes and task titles, are rendered as plain text.
function el(tag, cls='', ...parts) {
  const n=document.createElement(tag);
  n.className=cls;
  n.append(...parts.filter(v=>v!==undefined && v!==null));
  return n;
}
const box=(cls,...args)=>el('div',cls,...args);
const span=(cls,...args)=>el('span',cls,...args);
const small=(...args)=>el('small','',...args);
function btn(cls, fn, ...parts) {
  const button=el('button',cls,...parts);
  button.onclick=fn;
  return button;
}
function empty(title,hint='',symbol='memory') {
  return box('empty',icon(symbol,32),el('h2','',title),el('p','',hint));
}
function field(hint) {
  const input=el('input');
  input.type='search';
  input.maxLength=200;
  input.placeholder=hint;
  input.setAttribute('aria-label',hint);
  return el('label','field',icon('search'),input,el('kbd','','/'));
}
function select(label, options, value, fn) {
  const ctrl=el('select');
  ctrl.setAttribute('aria-label',label);
  for (const [v,t] of options) ctrl.add(new Option(t,v));
  ctrl.value=value;
  ctrl.onchange=()=>fn(ctrl.value);
  return ctrl;
}
let timer;
function toast(msg) {
  $('#toast').textContent=msg;
  clearTimeout(timer);
  timer=setTimeout(()=>$('#toast').textContent='',4000);
}
function copy(text) {
  const c=btn('icon',async()=>{
    try { await navigator.clipboard.writeText(text); toast('已复制'); }
    catch { toast('浏览器禁止复制，请手动选择文字'); }
  },icon('copy'));
  c.title='复制记忆';
  c.setAttribute('aria-label',c.title);
  return c;
}
function highlight(text, phrase) {
  const out=el('p','plain'), pos=phrase ? text.indexOf(phrase) : -1;
  if (pos<0) out.textContent=text;
  else out.append(text.slice(0,pos),el('mark','',phrase),text.slice(pos+phrase.length));
  return out;
}
function excerpt(part, quote) {
  const result=box('');
  if (part.selection) result.append(small('引用内容'),el('blockquote','',part.selection),small('用户回复'));
  result.append(highlight(part.text,quote));
  return result;
}
const [linkToken,initialTask]=location.hash.slice(1).split(':');
const token=linkToken || sessionStorage.getItem('relay');
if (location.hash) {
  sessionStorage.setItem('relay',token);
  history.replaceState(null,'','/');
}
let catalog,task,view,tab='memory',generation=0;
const content=$('#content');
async function api(action,params={}) {
  const res=await fetch('/api',{method:'POST',keepalive:action==='leave',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},
    body:JSON.stringify({task,action,...params})});
  if (!res.ok) throw Error(res.status===403 ? '请使用 relay ui 启动时提供的完整私密链接。' : '记录已变化或暂时不可用，请刷新后核对。');
  return res.json();
}
const failure=e=>empty('无法加载',e instanceof TypeError?'请确认 relay ui 正在运行，然后刷新。':e.message,'open');
const short=id=>id.length>18 ? id.slice(0,7)+'…'+id.slice(-6) : id;
const lookup=id=>catalog.tasks.find(t=>t.id===id);
const title=t=>t.title || short(t.id);
const badge=kind=>span('badge '+kind,icon(kind,14),kinds[kind]||kind);
const chatLabel=c=>short(c.id)+(c.active===true?' · 接管中':c.active===false?' · 已交接':'');
function drawTasks() {
  const items=$('#tasks'), q=$('#filter').value.trim().toLowerCase();
  items.replaceChildren();
  for (const t of catalog.tasks.filter(t=>(t.title+' '+t.id).toLowerCase().includes(q))) {
    const b=btn('task'+(t.id===task?' active':''),()=>load(t.id),icon(t.parent?'branch':'chat',16),
      box('',el('b','',title(t)),small(t.count+' 条记忆 · '+short(t.id))));
    b.title=t.id;
    if (t.id===task) b.setAttribute('aria-current','true');
    items.append(b);
  }
  if (!items.childElementCount) items.append(empty('暂无匹配任务'));
  if (catalog.skipped) items.append(box('notice warn',catalog.skipped+' 个任务暂时无法读取'));
}
async function load(id, target='memory', options={}) {
  document.body.classList.remove('show');
  const gen=++generation;
  content.replaceChildren(empty('正在读取本地记录…'));
  $('#tabs').replaceChildren();
  $('#head').replaceChildren();
  try {
    const data=await api('catalog');
    if (gen!==generation) return;
    catalog=data;
    $('#stop').disabled=false;
    task=lookup(id)?.id || data.selected;
    $('#version').textContent='v'+data.version;
    $('#project').replaceChildren(icon('folder'),span('truncate',data.project));
    $('#tasklabel').replaceChildren('工程任务',span('num',data.tasks.length));
    drawTasks();
    if (id && id!==task) toast('上次查看的任务已不可用，已返回工程默认任务');
    if (!task) {
      $('#crumb').textContent=data.project;
      content.replaceChildren(empty('工程中还没有任务','在此工程开始对话并完成采集后，点击刷新。'));
      return;
    }
    $('#crumb').replaceChildren(span('',lookup(task).parent?'旁支':'任务'),icon('right',13),el('b','truncate',title(lookup(task))));
    $('#crumb').title=task;
    const next=await api('overview');
    if (gen!==generation) return;
    view=next;
    render(target,options);
  } catch(e) { if (gen===generation) content.replaceChildren(failure(e)); }
}
function render(target,options={}) {
  generation++;
  tab=target;
  const count=view.memory.length, messages=view.chats.reduce((n,c)=>n+c.count,0);
  $('#head').replaceChildren(el('h1','','记忆库'),el('p','',
    view.chats.length+' 个聊天 · '+count+' 条已确认记忆 · '+view.pending+' 条消息待整理'));
  if (view.followups) $('#head p').append(' · ',btn('link',()=>render('chat',{followup:true}),
    view.followups+' 条交接后补充',icon('right',13)));
  const bar=$('#tabs');
  bar.replaceChildren();
  const counts={memory:count,chat:messages,review:view.state==='idle'?null:states[view.state]};
  for (const [id,name] of Object.entries(tabs)) {
    const b=btn(id===tab?'active':'',()=>render(id),icon(id),name,
      counts[id]!=null?span('num',counts[id]):null);
    b.setAttribute('aria-pressed',id===tab);
    bar.append(b);
  }
  content.replaceChildren();
  content.scrollTop=0;
  ({memory:memories,chat:chatPage,review:reviewPage,branch:branches})[tab](options);
}
function memories({key}={}) {
  const search=field('搜索记忆、标识或原文片段'), input=search.querySelector('input');
  const chips=box('chips'), list=box(''), pane=box('');
  list.id='cards';
  pane.id='detail';
  const split=box('split',box('collection',box('controls',search,chips),list),pane);
  content.append(split);
  let filter='', selected=key, request=0;
  function draw() {
    const words=input.value.toLowerCase().trim().split(/\s+/);
    const matches=view.memory.filter(m=>words.every(w=>[m.value,m.key,m.quote].join(' ').toLowerCase().includes(w)));
    chips.replaceChildren();
    for (const [k,v] of Object.entries({'':'全部',...kinds})) {
      const n=matches.filter(m=>!k||m.kind===k).length;
      if (!n && filter!==k && k) continue;
      const choice=btn(filter===k?'active':'',()=>{filter=k;draw();},v+(k?'':' '+n));
      choice.title=n+' 条记忆';
      choice.setAttribute('aria-pressed',filter===k);
      chips.append(choice);
    }
    const results=matches.filter(m=>!filter||m.kind===filter);
    list.replaceChildren();
    list.scrollTop=0;
    if (!results.length) {
      request++;
      list.append(empty(view.memory.length?'没有匹配的记忆':'暂无已确认记忆',
        view.memory.length?'试试其他分类或关键词。':'可在原始对话中查看已采集的消息。'));
      pane.replaceChildren();
      return;
    }
    for (const m of results) {
      const b=btn('card',()=>choose(m,true),box('meta',badge(m.kind),el('code','truncate',m.key),icon('right',16)),el('p','',m.value));
      b.dataset.key=m.key;
      list.append(b);
    }
    choose(results.find(m=>m.key===selected)||results[0],Boolean(key));
    key=null;
  }
  async function choose(m,open) {
    const seq=++request;
    selected=m.key;
    for (const item of list.children) {
      item.classList.toggle('active',item.dataset.key===m.key);
      item.setAttribute('aria-pressed',item.dataset.key===m.key);
    }
    if (open) {
      split.classList.add('opened');
      list.querySelector('.active').scrollIntoView({block:'nearest'});
    }
    const back=btn('link',()=>split.classList.remove('opened'),icon('left'),'返回记忆列表');
    back.id='back';
    const evidence=box('panel',small('正在定位原文…'));
    pane.replaceChildren(back,box('line',el('h2','','记忆详情'),copy(m.value)),
      box('panel',box('row wrap',badge(m.kind),el('code','',m.key)),el('p','value',m.value),
        m.kind==='progress'?small('对话中报告的进展，接手时请复核。'):null),
      box('row evidence',icon('chat'),el('h3','','原文证据')),evidence);
    pane.scrollTop=0;
    try {
      const info=await api('evidence',{key:m.key});
      if (seq!==request) return;
      if (info.source!==m.source || info.value!==m.value || info.quote!==m.quote) throw Error('请刷新后核对');
      const msg=info.message;
      evidence.replaceChildren(box('line',el('strong','',roles[msg.role]||msg.role),small('第 '+info.line+' 行')),
        el('code','',info.session),el('blockquote','',info.quote));
      if (info.quote_only) {
        evidence.append(small('这条记忆只继承了原文片段。'));
        if (lookup(view.parent)) evidence.append(btn('link',()=>load(view.parent,'chat',{query:info.quote}),'在上级任务中查找',icon('right',14)));
      } else {
        const details=el('details','',el('summary','','查看完整引用段落'),excerpt(msg,info.quote));
        evidence.append(details,box('divider'),btn('link',()=>render('chat',{session:info.session,
          focus:Number(info.source.split('.')[0]),quote:info.quote,backKey:m.key}),'查看对话上下文',icon('next',16)));
      }
    } catch { evidence.replaceChildren(small('无法核对原文，请刷新后重试。')); }
  }
  input.oninput=draw;
  draw();
}
function chatPage(opts) {
  const page=box('page'), list=box(''), search=field('搜索这份任务中的原文'), input=search.querySelector('input');
  const form={session:opts.session||'',query:opts.query||'',role:opts.role||'',pending:Boolean(opts.pending),followup:Boolean(opts.followup),focus:opts.focus};
  input.value=form.query;
  let seq=0, delay;
  const header=box('controls');
  const chats=select('聊天',[['','全部聊天'],...view.chats.map(c=>[c.id,chatLabel(c)])],form.session,v=>change('session',v));
  const role=select('发言者',[['','全部角色'],['user','用户'],['assistant','Codex']],form.role,v=>change('role',v));
  const pending=select('整理状态',[['','全部消息'],['yes','主线待整理'],['later','交接后补充']],
    form.pending?'yes':form.followup?'later':'',v=>{
      form.followup=v==='later';
      change('pending',v==='yes');
    });
  const context=box('line wrap');
  header.append(box('row wrap',search,chats,role,pending));
  const health=box('');
  page.append(header,context,health,list);
  const check=btn('link',()=>checkGaps(false),'检查采集缺口');
  async function checkGaps(repair) {
    if (repair && !window.confirm('补采本任务所有关联聊天中可验证的缺失原文？交接后补充仅供本地查阅。主线新增消息会进入待整理队列。')) return;
    check.disabled=true;
    const currentTask=task;
    health.replaceChildren(small('正在核对本地会话…'));
    try {
      const result=await api(repair?'repair':'gaps');
      if (!page.isConnected || currentTask!==task) return;
      const panel=box('notice '+(result.ok?'good':'warn'));
      let added=0;
      for (const c of result.chats) {
        added+=c.added||0;
        const status=c.state==='unavailable'?'无法核验，请检查源文件和工程归属':
          (c.missing?'缺少 '+c.missing+' 条，含 '+c.missing_user_messages+' 条用户消息':'完整消息已入库')+
          (c.partial_line?'，末行仍在写入':'');
        panel.append(el('p','',short(c.session)+(c.mode==='main'?' · 主线 · ':' · 已交接 · ')+status));
      }
      if (result.chats.some(c=>c.missing)) panel.append(btn('outline',()=>checkGaps(true),'补采缺失原文'));
      health.replaceChildren(panel);
      if (repair && added) {
        await load(task,'chat',{...form});
        toast('已补采 '+added+' 条原文'+(result.ok?'':'，仍有记录无法核验，请再次检查'));
      }
    } catch(e) { health.replaceChildren(failure(e)); }
    finally { check.disabled=false; }
  }
  content.append(page);
  function change(k,v) {
    form[k]=v;
    form.focus=null;
    seq++;
    clearTimeout(delay);
    delay=setTimeout(()=>fetchRows(),k==='query'?220:0);
  }
  input.oninput=()=>change('query',input.value);
  async function fetchRows(before) {
    if (!page.isConnected) return;
    const ticket=++seq;
    if (!before) list.replaceChildren();
    context.replaceChildren(small(form.focus?'引用所在聊天 · 前后各两条消息 · 时间倒序':'按采集顺序从新到旧排列'));
    context.append(check);
    if (form.followup) context.prepend(small('旧窗口交接后的补充仅作本地检索，不会自动写入主线记忆。'));
    if (opts.backKey) context.append(btn('link',()=>render('memory',{key:opts.backKey}),icon('left',14),'返回记忆'));
    if (form.focus) context.append(btn('link',()=>change('focus',null),'展开此聊天'));
    try {
      const data=await api('history',{...form,before});
      if (seq!==ticket) return;
      for (const m of data.messages) {
        const active=m.row===form.focus;
        const panel=box('panel',box('row wrap',el('strong','',m.unparsed?'未解析的批注':roles[m.role]||m.role),
          el('code','',short(m.session)),small('第 '+m.line+' 行'),active?span('badge','引用来源'):null,
          m.followup?span('badge detail','交接后补充 #'+m.followup_id):m.pending?span('badge warn','待整理'):null));
        panel.title=m.session;
        for (const part of m.parts) {
          const text=excerpt(part,active?opts.quote:form.query.trim().split(/\s+/)[0]);
          if (!active && !form.query && part.text.length>700) {
            panel.append(el('details','',el('summary','',part.text.slice(0,120)+'…'),text));
          } else panel.append(text);
        }
        list.append(panel);
        if (active) panel.scrollIntoView({block:'nearest'});
      }
      if (data.before) {
        const more=btn('outline',()=>{more.remove();fetchRows(data.before);},'加载更早的消息');
        list.append(more);
      }
      if (!list.childElementCount) list.append(empty('暂无匹配消息','调整聊天范围或搜索词再试。','chat'));
    } catch(e) { if (ticket===seq) list.append(failure(e)); }
  }
  fetchRows();
}
const issues={deletion:'删除记忆',kind_changed:'分类变化',shared_source:'多处共用证据',quoted_context:'包含引用',
  not_verbatim:'经过改写',redacted:'包含脱敏内容',check_report:'核实进展',question:'可能是提问',discussion:'可能在讨论',
  confirmation:'简短确认',withdrawal:'可能撤回',other:'需核实意图',unclear_assignment:'含义待确认',
  possible_conflict:'可能冲突',subject_changed:'主体变化',no_previous_key:'未找到旧记录'};
async function reviewPage() {
  const page=box('page');
  content.append(page);
  try {
    const info=await api('proposal');
    if (!page.isConnected) return;
    const ops=info.proposal?.operations;
    const ready=info.state==='ready', omitted=info.uncited_user_inputs||[];
    const bar=box('line wrap',el('h2','',states[info.state]),btn('link',()=>render('chat',{pending:true}),
      '查看待整理消息 ('+info.pending+')',icon('right',14)));
    page.append(bar);
    if (info.state==='idle'||info.state==='running') {
      page.append(empty(info.state==='running'?'正在生成，请稍后刷新':info.pending?'有新消息，尚未生成提案':'已整理完当前消息',
        '这里只审核已有提案，打开页面不会调用模型。','review'));
      return;
    }
    if (info.validation_error || info.error) page.append(box('notice bad',info.validation_error||info.error));
    if (!ready && ops) page.append(el('pre','plain',JSON.stringify(ops,null,2)));
    if (ready) {
      page.append(box('notice '+(omitted.length?'warn':'detail'),
        '本批将处理第 '+(info.reviewed+1)+' 至 '+info.through+' 条消息，共 '+ops.length+' 项修改。'+
        (omitted.length?'有 '+omitted.length+' 条用户输入未被引用，请逐条核对。':'请结合原文核对每项修改。')));
      for (const [i,op] of ops.entries()) {
        const c=info.review.changes[i], source=info.inputs.find(m=>m.id===op.source);
        const panel=box('panel',box('row wrap',el('strong','',({ADD:'新增',UPDATE:'修改',DELETE:'删除'})[op.action]),
          badge(op.kind),el('code','',op.key)));
        if (c.before) panel.append(box('diff bad','− '+c.before));
        if (c.after) panel.append(box('diff good','+ '+c.after));
        if (c.issues.length) panel.append(small(c.issues.map(x=>issues[x]||x).join(' · ')));
        panel.append(el('blockquote','',op.quote),el('details','',el('summary','',roles[source.role]+' · 原文 #'+source.id),excerpt(source,op.quote)));
        page.append(panel);
      }
    }
    if (info.inputs) {
      const all=el('details','panel',el('summary','','本批全部原文 ('+info.inputs.length+')'));
      for (const m of info.inputs) {
        const target=omitted.includes(m.id)?page:all;
        const item=box('notice '+(target===page?'warn':'detail'),el('strong','',roles[m.role]+' #'+m.id+
          (target===page?' · 未引用':'')),excerpt(m));
        if (target===page) all.append(item.cloneNode(true));
        target.append(item);
      }
      page.append(all);
    }
    const actions=box('actions',btn('danger',()=>confirmReview(false),'丢弃提案'));
    if (ready) actions.append(btn('primary',()=>confirmReview(true),'通过整批'));
    page.append(actions);
    function confirmReview(apply) {
      const dialog=$('#confirm'), ok=$('#ok');
      const label=apply?'通过整批':'丢弃提案';
      $('#confirm h2').textContent='确认'+label+'？';
      $('#confirm p').textContent='任务 '+short(task)+'。'+(apply?'将写入 '+ops.length+' 项修改，并把整批消息标为已整理。'+
        (omitted.length?'其中有 '+omitted.length+' 条用户输入未引用。':''):'保留当前记忆和待整理消息，丢弃后需重新生成提案。');
      ok.textContent='确认'+label;
      ok.className=apply?'primary':'danger';
      ok.onclick=async()=>{
        dialog.close();
        for (const b of actions.children) b.disabled=true;
        try {
          await api(apply?'apply':'discard',{ticket:info.ticket,revision:info.revision});
          if (page.isConnected) await load(task,apply?'memory':'review');
          toast(apply?'已通过本批提案':'提案已丢弃');
        } catch { toast('未能确认操作结果，请刷新后核对当前状态。'); }
      };
      dialog.showModal();
      $('#cancel').focus();
    }
  } catch(e) { page.replaceChildren(failure(e)); }
}
function branches() {
  const page=box('page');
  content.append(page);
  const children=new Set([...view.children,...catalog.tasks.filter(t=>t.parent===task).map(t=>t.id)]);
  function node(id,label) {
    const t=lookup(id);
    const b=btn('node'+(id===task?' active':''),()=>load(id,'branch'),icon('branch'),span('badge',label),
      box('',el('b','',t?title(t):'本机未找到此任务'),small(id+(t?' · '+t.count+' 条记忆':''))),id===task?null:icon('right'));
    b.disabled=!t;
    return b;
  }
  page.append(el('h2','','任务关系'),small('点击相邻任务逐级查看。各旁支独立维护记忆。'));
  const tree=box('panel');
  let root=tree;
  if (view.parent) {
    root.append(node(view.parent,'上级任务'));
    const nested=box('tree');
    root.append(nested);
    root=nested;
  }
  root.append(node(task,'当前任务'));
  if (children.size) {
    const nested=box('tree');
    for (const id of children) nested.append(node(id,'旁支'));
    root.append(nested);
  } else root.append(small('此任务尚未创建旁支。'));
  page.append(tree);
  if (view.inherited.length) {
    page.append(el('h3','','创建时继承的记忆标识'));
    for (const key of view.inherited) page.append(el('code','badge detail',key),' ');
  }
  page.append(box('divider'),el('h2','','任务内的聊天'));
  for (const c of view.chats) page.append(btn('node',()=>render('chat',{session:c.id}),icon('chat'),
    box('',el('b','',c.id),small(c.count+' 条消息'+(c.active===true?' · 当前接管':c.active===false?' · 已交接':''))),icon('right')));
}
$('#filter').oninput=()=>{if (catalog) drawTasks();};
$('#tasksearch').prepend(icon('search'));
$('#refresh').prepend(icon('refresh',15));
$('#refresh').onclick=()=>load(task,tab);
$('#menu').append(icon('menu'));
$('#menu').onclick=()=>document.body.classList.add('show');
$('#shade').onclick=()=>document.body.classList.remove('show');
$('#cancel').onclick=()=>$('#confirm').close();
document.addEventListener('keydown',e=>{
  if (e.key==='Escape') document.body.classList.remove('show');
  if (e.key==='/' && !['INPUT','SELECT'].includes(e.target.tagName) && !$('#confirm').open) {
    e.preventDefault();
    $('#content input')?.focus();
  }
});

// Each document gets a distinct lease, including duplicated tabs and reloads.
const tabId=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
let closed=false;
function disconnected(confirmed) {
  if (closed) return;
  closed=true;
  clearInterval(pulse);
  sessionStorage.removeItem('relay');
  document.body.classList.remove('show');
  document.body.replaceChildren(empty(confirmed?'记忆库服务已关闭':'与记忆库的连接已断开',
    '可以关闭此标签页。下次双击启动文件或运行 relay ui 即可重新打开。','decision'));
}
function heartbeat() {
  if (token && !closed) api('heartbeat',{tab:tabId}).catch(()=>disconnected(false));
}
const pulse=setInterval(heartbeat,30000);
window.addEventListener('pageshow',heartbeat);
window.addEventListener('pagehide',()=>{
  if (token && !closed) api('leave',{tab:tabId}).catch(()=>{});
});
document.addEventListener('visibilitychange',()=>{
  if (!document.hidden) heartbeat();
});
$('#stop').onclick=()=>{
  const dialog=$('#confirm'), ok=$('#ok');
  $('#confirm h2').textContent='关闭本工程的记忆库服务？';
  $('#confirm p').textContent='所有打开此工程记忆库的标签页都会断开。已保存的记忆和提案会保留，Codex 对话和采集不受影响。';
  ok.textContent='确认关闭';
  ok.className='danger';
  ok.onclick=async()=>{
    dialog.close();
    $('#stop').disabled=true;
    try {
      await api('stop');
      disconnected(true);
    } catch {
      $('#stop').disabled=false;
      toast('无法确认关闭结果，请在工程目录运行 relay ui --stop');
    }
  };
  dialog.showModal();
  $('#cancel').focus();
};
load(initialTask);
