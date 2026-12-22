'use strict';
// An already-running Python process can serve newer files after an in-place upgrade.
const uiVersion='1.0.0rc9';
const $ = s => document.querySelector(s);
const paths = {
  folder:'M3 6a2 2 0 012-2h5l2 3h7a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z',
  chat:'M5 4h14a2 2 0 012 2v10a2 2 0 01-2 2H9l-5 3V6a2 2 0 012-2M8 9h9m-9 4h6',
  memory:'M12 3l10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  review:'M8 5H5v16h14V5h-3M9 3h6v4H9zM8 13l3 3 5-5',
  branch:'M6 8v8m0 0c0-5 12-1 12-8M9 5a3 3 0 11-6 0 3 3 0 016 0m12 0a3 3 0 11-6 0 3 3 0 016 0M9 19a3 3 0 11-6 0 3 3 0 016 0',
  settings:'M4 6h5m4 0h7M4 12h10m4 0h2M4 18h3m4 0h9M13 6a2 2 0 11-4 0 2 2 0 014 0m5 6a2 2 0 11-4 0 2 2 0 014 0m-7 6a2 2 0 11-4 0 2 2 0 014 0',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 018 0v3M12 14v3',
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
const tabs = {memory:'全部记忆',chat:'原始对话',review:'提案审核',branch:'旁支关系',settings:'自动化'};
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
    $('#stop').disabled=false;
    $('#version').textContent='v'+data.version;
    $('#project').replaceChildren(icon('folder'),span('truncate',data.project));
    if (data.version!==uiVersion) {
      catalog=null;
      $('#tasks').replaceChildren();
      $('#tasklabel').replaceChildren();
      $('#crumb').textContent=data.project;
      content.replaceChildren(empty('请重启记忆库服务',
        '页面版本 '+uiVersion+'，运行中的服务版本 '+data.version+'。请先保存其他标签页里的编辑，再点击右上角「关闭服务」，然后双击启动文件或运行 relay ui 重新打开。'));
      return;
    }
    catalog=data;
    task=lookup(id)?.id || data.selected;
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
  ({memory:memories,chat:chatPage,review:reviewPage,branch:branches,settings:settingsPage})[tab](options);
}
function ask(title, description, label, fn, danger=false) {
  const dialog=$('#confirm'), ok=$('#ok');
  $('#confirm h2').textContent=title;
  $('#confirm p').textContent=description;
  ok.textContent=label;
  ok.className=danger?'danger':'primary';
  ok.onclick=()=>{dialog.close();fn();};
  dialog.showModal();
  $('#cancel').focus();
}
function toggleMemory(m,button) {
  const label=m.locked?'解锁':'锁定';
  ask(label+'这条记忆？',m.locked?'解锁后，提案和旁支合并可以再次修改此条记忆。':
    '锁定后，任何提案与旁支合并都无法修改或删除这条记忆，直到你解锁。', '确认'+label,async()=>{
      button.disabled=true;
      try {
        await api('lock',{key:m.key,locked:!m.locked,revision:m.revision});
        if (button.isConnected) await load(task,'memory',{key:m.key});
        toast('记忆已'+label);
      } catch {toast('记忆可能已变化，请刷新后核对。');button.disabled=false;}
    },m.locked);
}
function checkbox(text,checked) {
  const input=el('input');
  input.type='checkbox';
  input.checked=checked;
  return {input,label:el('label','checkline',input,text)};
}
function numeric(label,value,min,max) {
  const input=el('input');
  Object.assign(input,{type:'number',min,max,required:true,value});
  input.setAttribute('aria-label',label);
  return {input,label:el('label','numeric',span('small',label),input)};
}
async function settingsPage() {
  const page=box('page settings');
  content.append(page);
  try {
    const s=await api('settings');
    if (!page.isConnected) return;
    const {owner,extract,apply,embed}=s;
    const ownerName=owner?short(owner):'尚未同步主线聊天';
    const chatReady=s.ready&&s.capture&&owner;
    const disabled=!chatReady;
    const status=(enabled)=>span('badge '+(enabled?'good':'detail'),enabled?'已开启':'已关闭');
    const section=(name,scope,enabled,description)=>{
      const card=box('panel',box('line wrap',box('row',el('h2','',name),status(enabled)),small(scope)),
        el('p','intro',description));
      page.append(card);
      return card;
    };
    const commit=(feature,enabled,params,title,body)=>{
      ask(title,body,feature==='default_model'?'保存默认模型':enabled?'确认开启或保存':'确认关闭',async()=>{
        const controls=[...page.querySelectorAll('button,select,input')];
        const states=controls.map(c=>c.disabled);
        controls.forEach(c=>c.disabled=true);
        try {
          await api('configure',{feature,enabled,owner,confirm:true,revision:s.revision,...params});
          if (page.isConnected) await load(task,'settings');
          toast('设置已更新');
        } catch {
          controls.forEach((c,i)=>c.disabled=states[i]);
          page.querySelector('.problem')?.remove();
          const msg=box('notice warn problem','保存失败。请刷新核对设置。启用聊天功能前，先在主线聊天执行 relay sync，确认本地记录完整。');
          page.prepend(msg);
          msg.scrollIntoView({block:'nearest'});
        }
      },!enabled);
    };
    page.append(box('line wrap',el('h2','','自动化设置'),small('主线聊天 · '+ownerName)),
      el('p','intro','当前工程 · '+catalog.project+'　/　自动采集'+(s.capture?'已开启':'已关闭')+
        '　/　待整理 '+s.turns+' 条用户消息，含助手回复共 '+s.chars.toLocaleString()+' 字符'));
    if (!s.capture) page.append(box('notice warn','工程采集尚未开启。请先在目标工程中检查 relay status。'));
    else if (!chatReady) page.append(box('notice warn','主线聊天尚未同步，请在该聊天执行 relay sync 后刷新。'));
    const draftCard=section('自动提取','整个工程',extract.enabled,
      '使用独立 Codex 进程整理主线消息，生成待审核提案。满足任一已选条件即可触发。');
    const chars=numeric('待整理字符数',extract.min_chars,1,10000000);
    const turns=numeric('用户消息数 · 0 表示关闭',extract.every_turns,0,10000);
    const change=checkbox('发现更正、决策或确认时提前提取',extract.on_change);
    const compact=checkbox('压缩前尝试提取',extract.before_compact);
    const save=btn('primary',()=>{
      if (!chars.input.reportValidity()||!turns.input.reportValidity()) return;
      commit('extract',true,{min_chars:chars.input.valueAsNumber,every_turns:turns.input.valueAsNumber,
        on_change:change.input.checked,before_compact:compact.input.checked},'保存工程的提取设置？',
        '整个工程的各任务都生效。触发时会把未整理的主线消息、部分前文及当前记忆发送给 Codex，消耗模型额度。不会自动开启写入或向量化。');
    },extract.enabled?'保存提取规则':'开启自动提取');
    save.disabled=!s.capture;
    const stop=btn('outline',()=>commit('extract',false,{},'关闭本工程自动提取？',
      '同时使工程内各聊天的自动写入授权失效。已经发出的请求可能仍会完成。'),'关闭提取');
    draftCard.append(box('row wrap triggers',chars.label,turns.label),
      box('row wrap options',change.label,compact.label),box('actions',extract.enabled?stop:null,save));

    const writeCard=section('自动写入','主线聊天 · '+ownerName,apply.enabled,
      '只处理开启后新产生的低风险提案。批注、删除、指代不明、遗漏输入或修改已锁定记忆都需要审核。');
    const write=btn(apply.enabled?'outline':'primary',()=>commit('apply',!apply.enabled,{},
      apply.enabled?'关闭自动写入？':'允许自动修改正式记忆？',
      '主线聊天 '+ownerName+'。'+(apply.enabled?'保留已写入的记忆，后续提案需要审核。':
        '通过本地规则的后续自动提案将直接修改正式记忆并推进审核进度。规则可能误判。')),(apply.enabled?'关闭':'开启')+'自动写入');
    write.disabled=!apply.enabled&&(disabled||!extract.enabled);
    writeCard.append(box('actions',!extract.enabled?small('请先开启工程自动提取'):null,write));

    const prefs=box('panel',box('line wrap',el('h2','','嵌入模型'),small('整个工程 · 硅基流动 · 1024 维')));
    page.append(prefs);
    if (s.default_model) {
      const choose=select('工程默认嵌入模型',s.models.map(x=>[x,x]),s.default_model,()=>{
        saveModel.disabled=!s.initialized||choose.value===s.default_model;
      });
      const saveModel=btn('outline',()=>commit('default_model',true,{model:choose.value},
        '保存工程默认嵌入模型？',choose.value+' 将用于建索引、混合搜索和以后开启的自动向量化。已有向量和已开启的聊天设置保持不变。保存不会发送数据。'),'保存默认模型');
      saveModel.disabled=true;
      prefs.append(el('p','intro','不同模型的索引分开保存。更换默认模型不会转换已有向量，也不会开启上传。'),
        box('row wrap',choose,saveModel));
    } else {
      prefs.append(box('notice bad','无法读取 .codex-relay/embedding.json，请在工程目录运行 relay embedding status 检查。'));
    }
    prefs.append(el('p','intro',s.key_present?'记忆库进程已检测到密钥，尚未验证。':
      '记忆库进程未检测到密钥。可离线预览，发送前请在已设置 SILICONFLOW_API_KEY 的终端重启 relay ui。'),
      small('本工程最近一次采集 Hook · '+(s.last_hook_key_present==null?'暂无密钥状态':
        s.last_hook_key_present?'检测到密钥，尚未验证':'未检测到密钥')+'。此记录可能来自其他聊天。'));
    const embedCard=section('自动向量化','主线聊天 · '+ownerName,embed.enabled,
      '将开启后指定角色的新增文本片段发送给硅基流动。历史缺口不会自动补齐。只读查看覆盖率不发送内容。');
    if (!s.default_model && !embed.enabled) return;
    const rolesList=[['user','仅用户消息'],['assistant','仅助手消息'],['all','用户和助手']];
    const role=select('向量化范围',rolesList,embed.role||'user',updateMeter);
    const model=select('向量模型',s.models.map(x=>[x,x]),embed.model||s.default_model,updateMeter);
    model.disabled=role.disabled=embed.enabled;
    const meter=box('meter'), progress=el('progress');
    let serial=0;
    const preview=box('vector-preview');
    async function previewMissing(offset=0) {
      const seq=++serial, scope={model:model.value,role:role.value,offset};
      preview.replaceChildren(small('正在检查本地片段…'));
      try {
        const result=await api('vector_preview',scope);
        if (!page.isConnected||seq!==serial) return;
        const count=result.available, end=offset+result.items.length;
        const close=btn('link',()=>preview.replaceChildren(),'收起预览');
        preview.replaceChildren(box('line',el('h3','','手动补齐历史向量'),close),
          box('notice warn','仅列出通过本地过滤的未索引片段。可能包含私人信息和引用，请逐条核对。仅发送勾选的正文给硅基流动，不会开启自动向量化。'));
        if (!result.items.length) {
          preview.append(small('当前范围没有可补齐的片段。含常见敏感内容的消息会跳过。'));
          return;
        }
        const checks=[], send=btn('primary',()=>{
          const selected=checks.filter(c=>c.input.checked).map(c=>c.id);
          ask('向硅基流动发送这 '+selected.length+' 个片段？',
            '任务 '+short(task)+' · '+scope.model+'。此次仅发送本页选中的历史正文，服务可能计费。','确认发送',async()=>{
              const buttons=embedCard.querySelectorAll('button,input');
              buttons.forEach(b=>b.disabled=true);
              role.disabled=model.disabled=true;
              try {
                const out=await api('fill_vectors',{...scope,revision:result.revision,selected,send:true});
                if (!page.isConnected) return;
                if (out.error) {
                  preview.prepend(box('notice bad',out.error==='missing_key'?
                    '当前记忆库进程没有密钥。请在设置了 SILICONFLOW_API_KEY 的终端重新启动 relay ui。':
                    '请求未完成，请检查网络、密钥或额度，再刷新覆盖率。'));
                } else {
                  await updateMeter();
                  toast('本次补齐 '+out.added+' 个片段');
                }
              } catch {
                if (page.isConnected) {
                  await updateMeter();
                  toast('未能确认补齐结果，请重新检查缺失片段。');
                }
              } finally {
                buttons.forEach(b=>b.disabled=false);
                embedButton.disabled=!embed.enabled&&disabled;
                role.disabled=model.disabled=embed.enabled;
              }
            },true);
        },'发送已选片段');
        send.disabled=true;
        for (const item of result.items) {
          const choice=checkbox(roles[item.role]+' · '+short(item.session)+' · 第 '+item.line+' 行',false);
          checks.push({input:choice.input,id:item.digest});
          choice.input.onchange=()=>{
            const n=checks.filter(c=>c.input.checked).length;
            send.disabled=!n;
            send.textContent=n?'发送已选片段 ('+n+')':'发送已选片段';
          };
          preview.append(box('passage',choice.label,el('p','plain',item.text)));
        }
        const prev=btn('outline',()=>previewMissing(offset-result.limit),'上一页');
        const next=btn('outline',()=>previewMissing(end),'下一页');
        const summary=small((offset+1)+'–'+end+' / '+count+' 个可选片段');
        preview.append(box('actions',summary,offset?prev:null,end<count?next:null,send));
        preview.scrollIntoView({block:'start'});
      } catch { if(seq===serial) preview.replaceChildren(small('无法预览，请刷新后重试。')); }
    }
    async function updateMeter() {
      preview.replaceChildren();
      const seq=++serial;
      meter.replaceChildren(small('正在计算本地向量覆盖率…'));
      try {
        const result=await api('vectors',{role:role.value,model:model.value});
        if (!page.isConnected||serial!==seq) return;
        const n=result.total-result.missing;
        progress.max=result.total||1;
        progress.value=n;
        progress.setAttribute('aria-label','向量覆盖率');
        meter.replaceChildren(box('line wrap',el('strong','',result.total?(n*100/result.total).toFixed(1)+'%':'暂无数据'),
          small('已覆盖 '+n+' / '+result.total+' 个去重片段 · 还差 '+result.missing+' 个')),progress);
        if (result.missing) meter.append(btn('link',()=>previewMissing(),'预览缺失片段',icon('right',14)));
      } catch {if (seq===serial) meter.replaceChildren(small('暂时无法统计，请刷新。'));}
    }
    const embedButton=btn(embed.enabled?'outline':'primary',()=>{
      const params=embed.enabled?{}:{role:role.value,model:model.value,send:true};
      commit('embed',!embed.enabled,params,embed.enabled?'关闭自动向量化？':'允许持续向硅基流动发送新增文本？',
        embed.enabled?'已有向量会保留，已发出的请求可能继续。':
        '主线聊天 '+ownerName+' · '+role.selectedOptions[0].text+' · '+model.value+'。消息可能包含引用和隐私内容。过滤无法识别全部敏感信息，服务可能计费。');
    },(embed.enabled?'关闭':'开启')+'自动向量化');
    embedButton.disabled=!embed.enabled&&disabled;
    embedCard.append(box('row wrap',role,model),meter,preview);
    if (embed.enabled) embedCard.append(small('新增 '+embed.added+' 个向量 · 待检查 '+embed.pending_messages+
        ' 条 · 跳过 '+embed.skipped_messages+' 条'));
    if (embed.state==='failed'||embed.state==='expired') embedCard.append(box('notice warn','后台任务已暂停。请检查密钥和网络，在主线聊天运行 relay auto-embed retry。'));
    embedCard.append(box('actions',small('密钥从 Hook 环境读取'),embedButton));
    updateMeter();
  } catch(e) {page.replaceChildren(failure(e));}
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
      const b=btn('card',()=>choose(m,true),box('meta',badge(m.kind),m.locked?icon('lock',14):null,el('code','truncate',m.key),icon('right',16)),el('p','',m.value));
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
    const lock=btn('link',()=>toggleMemory(m,lock),icon('lock',15),m.locked?'解锁':'锁定');
    pane.replaceChildren(back,box('line',el('h2','','记忆详情'),box('row',lock,copy(m.value))),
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
    const ops=info.proposal?.operations, decisionsUI=[];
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
        const locked=info.locked.includes(op.key);
        const accept=checkbox(locked?'已锁定，不能写入':'接受此项',!locked);
        accept.input.disabled=locked;
        const editor=c.after?el('textarea','change-input'):null;
        if (editor) {
          editor.value=c.after;
          editor.maxLength=160;
          editor.rows=Math.min(6,Math.max(1,Math.ceil(c.after.length/36)));
          editor.setAttribute('aria-label','编辑提案 '+op.key);
          editor.disabled=locked;
          editor.oninput=()=>{
            editor.value=editor.value.replace(/[\r\n]+/g,' ');
            updateSelection();
          };
          panel.append(el('label','diff good row',span('','+'),editor,small('可编辑')));
        }
        decisionsUI.push({key:op.key,input:accept.input,editor,initial:c.after});
        accept.input.onchange=()=>{
          if (editor) editor.disabled=!accept.input.checked;
          panel.classList.toggle('rejected',!accept.input.checked);
          updateSelection();
        };
        panel.append(accept.label);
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
    const submit=btn('primary',()=>confirmReview(true),'通过整批');
    if (ready) {
      actions.append(submit);
      updateSelection();
    }
    page.append(actions);
    function decisions() {
      return decisionsUI.map(({key,input,editor,initial})=>{
        const decision={key,accept:input.checked};
        if (editor&&input.checked&&editor.value!==initial) decision.value=editor.value.trim();
        return decision;
      });
    }
    function updateSelection() {
      const choices=decisions(), n=choices.filter(c=>c.accept).length;
      submit.textContent=n===ops.length&&!choices.some(c=>c.value!==undefined)?'通过整批':
        n?'提交审核 ('+n+'/'+ops.length+')':'全部拒绝并完成审核';
      submit.disabled=choices.some(c=>c.value!==undefined&&(!c.value||c.value.length>160||/[\r\n]/.test(c.value)));
    }
    function confirmReview(apply) {
      const choices=apply?decisions():null;
      const n=apply?choices.filter(c=>c.accept).length:0;
      const edited=apply?choices.filter(c=>c.value!==undefined).length:0;
      const label=apply?(submit.textContent==='通过整批'?'通过整批':'提交审核'):'丢弃提案';
      const description=apply?'写入 '+n+' 项，其中已编辑 '+edited+' 项，拒绝 '+(ops.length-n)+
        ' 项。整批消息都会标为已整理，拒绝项不会留在队列。'+(omitted.length?'其中有 '+omitted.length+' 条用户输入未引用。':''):
        '保留当前记忆和待整理消息，丢弃后需重新生成提案。';
      ask('确认'+label+'？','任务 '+short(task)+'。'+description,'确认'+label,async()=>{
        for (const b of actions.children) b.disabled=true;
        try {
          await api(apply?'apply':'discard',{ticket:info.ticket,revision:info.revision,choices});
          if (page.isConnected) await load(task,apply?'memory':'review');
          toast(apply?'审核已完成，写入 '+n+' 项':'提案已丢弃');
        } catch { toast('未能确认操作结果，请刷新后核对当前状态。'); }
      },!apply||!n);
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
  if (e.key==='/' && !['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName) && !$('#confirm').open) {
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
