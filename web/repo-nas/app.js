'use strict';
const $ = id => document.getElementById(id);
const base = '/repo/api/';
const states = {queued:'排队中',processing:'识别中',no_stamp:'无章已停止',unrecognized:'未识别出产品',failed:'处理失败',
  pending:'待复核',approved:'已入库',superseded:'已覆盖',rejected:'已驳回',partial:'部分已复核',completed:'已复核',reviewed:'已复核'};
const fields = [['product_name','产品全称'],['row_number','编号'],['scale_yi','最新产品规模（亿元）'],
  ['active_management','是否主动管理'],['actual_manager','非主动管理的实际管理人'],['advisor','投资顾问'],
  ['contact_name','联系人'],['contact_phone','联系电话']];
const modal = $('repo-review'), batchDialog = $('batch-dialog'), overwriteDialog = $('overwrite-dialog');
const state = {session:null,documents:[],rows:[],view:'products',busy:false,loading:false,poll:0,uploading:false,
  doc:null,product:null,page:1,dirty:false,editorSeq:0,selected:new Map(),batch:null,decision:null,retry:null};
function element(tag,text,cls) {
  const e = document.createElement(tag);
  if(text !== undefined && text !== null)e.textContent = String(text);
  if(cls)e.className = cls;
  return e;
}
function notice(id,text) {
  const p=$(id);p.classList.remove('ready');p.textContent=text||'';p.hidden=!text;
}
function status(value) { return states[value]||value||''; }
function tag(value,text) { return element('span',text||status(value),'tag '+value); }
function button(text,handler,cls='link') {
  const b=element('button',text,cls); b.type='button'; b.addEventListener('click',handler); return b;
}
function stack(value,detail,emphasis=false) {
  const block=element('div',null,'cell-stack');
  block.append(element(emphasis?'strong':'span',value||'—'));
  if(detail){const small=element('small',detail);small.title=detail;block.append(small);}
  return block;
}
function warnings(doc) {
  return (doc.warnings||[]).filter(item=>!item.startsWith('填报机构未能唯一识别'));
}
function dateText(value) { return value ? value.slice(0,19).replace('T',' ') : ''; }
async function request(route,body) {
  const opts={credentials:'same-origin',cache:'no-store',redirect:'error'};
  if(body!==undefined)Object.assign(opts,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':state.session?.csrf_token||''},body:JSON.stringify(body)});
  const reply=await fetch(base+route,opts);
  if(reply.status===401){location.replace('/repo/login');throw Error('登录已到期');}
  const data=await reply.json().catch(()=>null);
  if(!reply.ok||data===null){
    const err=Error(data?.error||('请求未完成（HTTP '+reply.status+'）'));
    err.status=reply.status;err.code=data?.code;err.uncertain=reply.ok&&data===null;throw err;
  }
  return data;
}
function table(target,headers,entries,empty) {
  const t=element('table'),head=t.createTHead().insertRow(),body=t.createTBody();
  headers.forEach(value=>{const th=element('th');th.scope='col';th.append(value);head.append(th);});
  if(!entries.length){const c=body.insertRow().insertCell();c.colSpan=headers.length;c.className='empty';c.textContent=empty;}
  for(const entry of entries){
    const tr=body.insertRow();tr.dataset.id=entry.id;
    entry.cells.forEach((v,i)=>{
      const td=tr.insertCell();
      if(typeof headers[i]==='string')td.dataset.label=headers[i];
      if(v instanceof Node)td.append(v);else td.textContent=v??'';
    });
  }
  target.replaceChildren(t);
}
function rebuildFilters() {
  const opts=state.view==='products'?['pending','approved','superseded','rejected']:['queued','processing','pending','no_stamp','unrecognized','failed','approved','partial','completed','rejected'];
  const all=element('option','全部状态');all.value='';$('repo-filter').replaceChildren(all);
  for(const k of opts){const o=element('option',status(k));o.value=k;$('repo-filter').append(o);}
}
function showTab(tab) {
  state.view=tab;$('repo-results').hidden=tab!=='products';$('repo-documents').hidden=tab!=='documents';
  for(const k of ['products','documents'])$('view-'+k).setAttribute('aria-pressed',String(k===tab));
  rebuildFilters();render();
}
function selection(row) {return {document_id:row.document_id,product_id:row.id,version:row.version};}
function canSelect(row,doc) {return row.status==='pending' && doc?.has_stamp===true;}
function rowStatus(row) {return row.status==='approved' && row.is_effective===false?'superseded':row.status;}
function render() {
  const activePick=document.activeElement?.dataset.selectProduct;
  const masterFocused=document.activeElement?.id==='batch-select-visible';
  const q=$('repo-query').value.trim().toLowerCase(),filter=$('repo-filter').value;
  const match=(st,words)=>(!filter||filter===st)&&(!q||words.join(' ').toLowerCase().includes(q));
  const docs=new Map(state.documents.map(d=>[d.id,d]));
  const pending=state.rows.filter(r=>r.status==='pending').length;
  const active=state.documents.filter(d=>['queued','processing'].includes(d.status)).length;
  $('repo-overview').textContent=state.documents.length+' 份文件 · '+state.rows.length+' 条产品 · '+pending+' 条待复核'+(active?' · '+active+' 份正在处理':'');
  $('batch-bar').hidden=!(state.view==='products' && state.selected.size);
  $('batch-count').textContent='已选 '+state.selected.size+' 个产品';
  if(state.view==='documents'){
    const entries=state.documents.filter(d=>match(d.status,[d.filename])).map(d=>({id:d.id,cells:[
      stack(d.filename,null,true),d.product_count??0,d.pages||'—',tag(d.status),d.error||warnings(d).join('；')||'—',button('查看',()=>openReview(d.id,null))
    ]}));
    table($('repo-documents'),['来源文件','产品数','页数','状态','处理说明','操作'],entries,'暂无符合条件的文件');return;
  }
  const visible=state.rows.filter(r=>match(rowStatus(r),[r.values.product_name,docs.get(r.document_id)?.filename||r.filename]));
  const offscreen=state.selected.size-visible.filter(r=>state.selected.has(r.id)).length;
  if(offscreen)$('batch-count').textContent+='（其中 '+offscreen+' 个在当前筛选之外）';
  const selectable=visible.filter(r=>canSelect(r,docs.get(r.document_id)));
  const all=element('input');all.type='checkbox';all.id='batch-select-visible';all.setAttribute('aria-label','选择当前可见的待复核产品');
  const n=selectable.filter(r=>state.selected.has(r.id)).length;
  all.disabled=!selectable.length;all.checked=!!n&&n===selectable.length;all.indeterminate=!!n&&n<selectable.length;
  all.onchange=()=>{
    for(const row of selectable){if(all.checked && !state.selected.has(row.id))state.selected.set(row.id,selection(row));else if(!all.checked)state.selected.delete(row.id);}
    render();
  };
  const entries=visible.map(row=>{
    const v=row.values,d=docs.get(row.document_id),pick=element('input');pick.type='checkbox';
    pick.dataset.selectProduct=row.id;pick.checked=state.selected.has(row.id);pick.disabled=!pick.checked&&!canSelect(row,d);
    pick.setAttribute('aria-label','选择 '+(v.product_name||'本产品'));pick.onchange=()=>{
      if(pick.checked)state.selected.set(row.id,selection(row));else state.selected.delete(row.id);
      render();
    };
    return {id:row.id,cells:[pick,stack(v.product_name,d?.filename||row.filename,true),v.scale_yi,stack(v.active_management,v.actual_manager),v.advisor,(v.holders||[]).filter(Boolean).join('、'),
      stack(v.contact_name,v.contact_phone),stack(row.operator,dateText(row.reviewed_at)),tag(rowStatus(row)),button(row.status==='pending'?'复核':'查看 / 修改',()=>openReview(row.document_id,row.id))]};
  });
  const pickLabel=element('label',null,'pick-label');pickLabel.append(all,element('span','选择当前可见待复核产品'));
  table($('repo-results'),[pickLabel,'产品全称 / 来源文件','规模（亿元）','主动管理 / 实际管理人','投资顾问','委托人及比例','联系人 / 电话','经办 / 尽调时间','状态','操作'],entries,q||filter?'没有符合筛选条件的产品':'暂无产品记录');
  if(masterFocused)all.focus({preventScroll:true});
  if(activePick)document.querySelector('[data-select-product="'+CSS.escape(activePick)+'"]')?.focus({preventScroll:true});
}
async function refresh() {
  if(!state.session||state.loading)return;
  state.loading=true;clearTimeout(state.poll);
  try{
    const data=await request('results');
    if(JSON.stringify([state.documents,state.rows])!==JSON.stringify([data.documents,data.rows])){
      state.documents=data.documents;state.rows=data.rows;render();
    }
  }catch(e){notice('repo-notice',e.message);}
  finally{state.loading=false;state.poll=setTimeout(refresh,document.hidden?30000:5000);}
}
async function filePayload(file) {
  if(file.size===0||file.size>16*1024*1024)throw Error('文件大小应在 1 字节至 16 MiB 之间');
  const data=await new Promise((ok,no)=>{const reader=new FileReader();reader.onload=()=>ok(reader.result.split(',')[1]);reader.onerror=()=>no(Error('文件读取失败'));reader.readAsDataURL(file);});
  return {filename:file.name,file_base64:data};
}
$('repo-upload').onclick=()=>$('repo-files').click();
$('repo-files').onchange=async()=>{
  const files=[...$('repo-files').files];$('repo-files').value='';if(!files.length||state.uploading)return;
  if(files.length>100){notice('repo-notice','每次最多选择100份文件');return;}
  state.uploading=true;$('repo-upload').disabled=true;const failed=[];let accepted=0;showTab('documents');
  try{for(const file of files){
    notice('repo-notice','正在上传 '+file.name+'（'+(accepted+failed.length+1)+'/'+files.length+'）');
    try{await request('documents',await filePayload(file));accepted++;}catch(e){failed.push(file.name+'：'+e.message);}
  }notice('repo-notice','已接收 '+accepted+' 份'+(failed.length?'，以下文件未接收：\n'+failed.join('\n'):'，处理结果可在文件记录中查看。'));}
  finally{state.uploading=false;$('repo-upload').disabled=false;await refresh();}
};
function changeFilter(){render();}
$('repo-query').oninput=changeFilter;$('repo-filter').onchange=changeFilter;$('repo-refresh').onclick=refresh;
$('view-products').onclick=()=>showTab('products');$('view-documents').onclick=()=>showTab('documents');
$('batch-clear').onclick=()=>{state.selected.clear();render();};

function dirty(value){state.dirty=value;$('unsaved').hidden=!value;}
function discard(){return !state.dirty || confirm('离开将放弃本产品尚未保存的修改，继续吗？');}
function mobilePane(pane){
  $('review-content').dataset.pane=pane;
  $('show-editor').setAttribute('aria-pressed',String(pane==='editor'));
  $('show-original').setAttribute('aria-pressed',String(pane==='original'));
}
$('show-original').onclick=()=>mobilePane('original');$('show-editor').onclick=()=>mobilePane('editor');
function originalPage(n){
  const doc=state.doc;if(!doc)return;
  state.page=Math.max(1,Math.min(n,doc.pages||0));const page=state.page;
  $('prev-page').disabled=page<=1;$('next-page').disabled=page>=(doc.pages||0);
  $('page-number').textContent=doc.pages?'第 '+page+' / '+doc.pages+' 页':'';
  const image=$('page-image');image.hidden=true;
  if(!doc.pages){image.removeAttribute('src');$('page-info').textContent='可下载原件查看。';return;}
  const url=base+'documents/'+doc.id+'/pages/'+page+'.png';
  $('page-info').textContent='正在读取原件…';
  image.onload=()=>{image.hidden=false;$('page-info').textContent='';};
  image.onerror=()=>{image.hidden=true;$('page-info').textContent='预览暂不可用，可下载原件核对。';};
  image.src=url;
}
$('prev-page').onclick=()=>originalPage(state.page-1);$('next-page').onclick=()=>originalPage(state.page+1);
function inputField(parent,key,label,value){
  const wrap=element('label',label),input=element('input');input.id='repo-field-'+key;input.value=value??'';
  if(key==='contact_phone')input.inputMode='tel';
  if(key==='scale_yi')input.inputMode='decimal';
  if(key==='product_name')wrap.className='span2';
  wrap.append(input);parent.append(wrap);return input;
}
function fieldGroup(title) {
  const group=element('fieldset',null,'field-group'),grid=element('div',null,'fields');
  group.append(element('legend',title),grid);$('repo-fields').append(group);return grid;
}
function editorValues(){
  const values={...state.product.values};
  for(const [k] of fields)values[k]=$('repo-field-'+k).value;
  values.holders=[...$('repo-fields').querySelectorAll('[data-holder]')].map(n=>n.value);
  return values;
}
function fillProduct(id,override,operator=''){
  const doc=state.doc,product=doc.products.find(r=>r.id===id)||null;state.product=product;
  const has=!!product;$('repo-fields').replaceChildren();$('product-form').hidden=!has;
  $('repo-operator').value=operator;$('operator-wrap').hidden=!has;
  for(const k of ['repo-save','repo-reject','repo-approve'])$(k).hidden=!has;
  $('product-select-label').hidden=!doc.products.length;
  $('repo-add').hidden=!doc.has_stamp||!doc.pages||!!state.batch?.editing;
  const eligible=doc.products.filter(r=>canSelect(r,doc)).length;
  $('batch-select-file').hidden=!eligible||!!state.batch?.editing;
  $('batch-select-file').textContent='本文件批量复核（'+eligible+'）';
  $('return-batch').hidden=!state.batch?.editing;
  if(state.batch?.editing)for(const k of ['repo-save','repo-reject','repo-approve'])$(k).hidden=true;
  $('product-select').disabled=!!state.batch?.editing;
  $('file-note').replaceChildren(tag(doc.status));
  for(const t of [doc.recognition?.signed_date&&('表内日期 '+doc.recognition.signed_date),...warnings(doc),doc.error].filter(Boolean))$('file-note').append(element('span',t));
  if(!product){$('review-file').textContent='文件记录 · '+doc.filename;dirty(false);originalPage(1);return;}
  $('review-file').textContent='产品复核 · 第 '+(doc.products.indexOf(product)+1)+' / '+doc.products.length+' 个产品 · '+doc.filename;
  $('product-select').value=product.id;
  const values=override||product.values;
  const basic=fieldGroup('产品信息');
  for(const [key,name] of fields.slice(0,3))inputField(basic,key,name,values[key]);
  const mgmt=fieldGroup('管理与投资顾问');
  for(const [key,name] of fields.slice(3,6))inputField(mgmt,key,name,values[key]);
  const contact=fieldGroup('业务联系');
  for(const [key,name] of fields.slice(6))inputField(contact,key,name,values[key]);
  const holders=fieldGroup('持有比例超过20%的委托人及持有比例');
  for(let i=0;i<5;i++){const label=element('label','委托人 '+(i+1)),input=element('input');input.dataset.holder=String(i);input.value=values.holders?.[i]||'';label.append(input);holders.append(label);}
  $('review-reload').hidden=true;dirty(!!override);originalPage(values.source_page||product.source_page||1);$('repo-fields').parentElement.parentElement.scrollTop=0;
}
function presentReview(doc,id,values,operator){
  state.doc=doc;
  $('repo-download').href=base+'documents/'+doc.id+'/download';notice('review-notice','');
  $('product-select').replaceChildren(...doc.products.map((p,i)=>{const option=element('option',p.values.product_name||('产品 '+(i+1)));option.value=p.id;return option;}));
  fillProduct(id||doc.products[0]?.id,values,operator);mobilePane('editor');
  if(!modal.open)modal.showModal();
}
async function openReview(docId,productId) {
  if(state.busy||!discard())return;
  const seq=++state.editorSeq;
  try {const doc=await request('documents/'+docId);if(seq===state.editorSeq)presentReview(doc,productId);}
  catch(e){notice(modal.open?'review-notice':'repo-notice',e.message);}
}
$('product-select').onchange=e=>{const id=e.target.value;if(discard())fillProduct(id);else e.target.value=state.product.id;};
$('product-form').oninput=() => dirty(true);$('repo-operator').oninput=()=>dirty(true);

function setBusy(value) {
  state.busy=value;
  // Preserve page-boundary, unavailable-state and individual button guards.
  for(const dialog of [modal,batchDialog,overwriteDialog]){
    if(!dialog.open)continue;
    dialog.inert=value;
    dialog.setAttribute('aria-busy',String(value));
  }
  for(const id of ['repo-approve','repo-save','repo-reject','review-close','batch-close','batch-preview','batch-commit','overwrite-yes','overwrite-no']){
    const control=$(id);
    if(value){control.dataset.preBusy=String(control.disabled);control.disabled=true;}
    else if('preBusy' in control.dataset){control.disabled=control.dataset.preBusy==='true';delete control.dataset.preBusy;}
  }
}
function commitId(){
  if(globalThis.crypto?.randomUUID)return globalThis.crypto.randomUUID();
  const b=crypto.getRandomValues(new Uint8Array(16));b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;
  const h=Array.from(b,v=>v.toString(16).padStart(2,'0')).join('');return [h.slice(0,8),h.slice(8,12),h.slice(12,16),h.slice(16,20),h.slice(20)].join('-');
}
async function preview(mode,operator,items){return (await request('reviews/preview',{mode,operator,items})).items;}
function freshCommit(mode,operator,items){return {mode,operator,items,request_id:commitId()};}
function commitItem(input,check,target){
  const item={...input,check_token:check.check_token};if(target!=null)item.target_row=target;return item;
}
function canLeaveUnknown(){
  if(!state.retry)return true;
  if(!confirm('本次提交结果尚未确认。关闭后请先刷新列表核对，确定关闭？'))return false;
  clearRetry();return true;
}
function clearRetry(){
  state.retry=null;$('repo-approve').textContent='复核通过并入库';
  for(const control of [...$('product-form').elements,$('repo-operator'),$('repo-save'),$('repo-reject'),$('product-select'),$('batch-select-file'),$('repo-add')])control.disabled=false;
}
function protectRetry(mode){
  if(mode==='single'){
    for(const control of [...$('product-form').elements,$('repo-operator'),$('repo-save'),$('repo-reject'),$('product-select'),$('batch-select-file'),$('repo-add')])control.disabled=true;
    $('repo-approve').disabled=false;$('repo-approve').textContent='重试本次提交';
  }else{
    $('batch-operator').disabled=true;$('batch-preview').disabled=true;$('batch-commit').disabled=false;
    $('batch-commit').textContent='重试本次提交';for(const b of $('batch-items').querySelectorAll('button'))b.disabled=true;
  }
}
async function commit(payload) {
  const mode=payload.mode;
  setBusy(true);
  let receipt;
  try{receipt=await request('reviews/commit',payload);}
  catch(e){
    setBusy(false);
    if(!e.status || e.status>=500 || e.uncertain){state.retry=payload;protectRetry(mode);}
    else{clearRetry();if(mode==='single' && e.status===409)$('review-reload').hidden=false;}
    if(mode==='batch'&&!state.retry){state.batch.checks=null;state.batch.targets.clear();renderBatch();}
    notice(mode==='batch'?'batch-notice':'review-notice',e.message+(state.retry?'。保留了本次提交内容，可重试核实结果。':'。请核对最新记录后重新预检。'));
    return;
  }
  setBusy(false);clearRetry();
  for(const item of payload.items)state.selected.delete(item.product_id);
  if(mode==='batch'){
    state.batch=null;batchDialog.close();notice('repo-notice','已复核并写入清单，共 '+receipt.count+' 个产品。');render();await refresh();
  }else{
    const prior=state.doc.id;const seq=++state.editorSeq,id=state.product.id;
    dirty(false);notice('review-notice','已复核并写入清单。');
    try{const updated=await request('documents/'+prior);
      if(modal.open&&seq===state.editorSeq){presentReview(updated,id);notice('review-notice','已复核并写入清单。');}
    }catch{if(modal.open&&seq===state.editorSeq)notice('review-notice','已入库，详情读取失败，请刷新列表后重新打开。');}
    await refresh();
  }
}
function compareValues(candidate,incoming){
  const container=$('overwrite-diff');container.replaceChildren();
  if(!candidate)return;
  const t=element('table'),head=t.createTHead().insertRow(),body=t.createTBody();
  for(const name of ['变动字段','原入库值','本次填写'])head.append(element('th',name));
  const allFields=[...fields,['holders','委托人及比例']];
  for(const [key,label] of allFields){
    const show=x=>Array.isArray(x)?x.filter(Boolean).join('、'):String(x??'');
    const from=show(candidate.values?.[key]),to=show(incoming[key]);
    if(from===to)continue;
    const tr=body.insertRow();tr.insertCell().textContent=label;tr.insertCell().textContent=from||'—';const td=tr.insertCell();td.className='new-value';td.textContent=to||'—';
  }
  if(body.rows.length)container.append(t);
  else container.append(element('p','产品字段与原行相同；确认覆盖仍会更新尽调时间和经办人。','muted'));
}
function chooseTarget(check,incoming,accept,decline){
  const candidates=check.candidates||[];let selected=candidates.length===1?candidates[0]:null;
  state.decision={decline};
  $('overwrite-title').textContent=check.status==='rename'?'更新原清单行？':'是否覆盖？';
  $('overwrite-caption').textContent=check.product_name+' · '+(check.status==='rename'?'产品名称已更正，确认后沿用原清单行。':'已查到同名有效记录，请核对原行。');
  const wrap=element('fieldset',null,'candidate-list');wrap.append(element('legend',candidates.length>1?'请选择需要覆盖的记录':'将更新的记录'));
  for(const candidate of candidates){
    const label=element('label',null,'candidate'),radio=element('input'),content=element('span');
    radio.type='radio';radio.name='overwrite-target';radio.value=String(candidate.row);radio.checked=candidate===selected;radio.disabled=check.own_row!=null && candidate.row!==check.own_row;
    content.append(element('strong','清单第 '+candidate.row+' 行 · '+candidate.product_name));
    const details=[candidate.source==='baseline'?'手工底表':candidate.filename||'系统入库记录','规模 '+(candidate.values?.scale_yi||'—')+' 亿元',
      '经办 '+(candidate.operator||'原清单未载明'),'尽调时间 '+(dateText(candidate.reviewed_at)||'原清单未载明')];
    if(radio.disabled)details.push('此来源只能更新原绑定行');
    content.append(element('small',details.join(' · ')));radio.onchange=()=>{selected=candidate;compareValues(selected,incoming);$('overwrite-yes').disabled=false;};
    label.append(radio,content);wrap.append(label);
  }
  $('overwrite-candidates').replaceChildren(wrap);compareValues(selected,incoming);
  $('overwrite-yes').disabled=!selected;
  $('overwrite-yes').onclick=()=>{if(!selected)return;state.decision=null;overwriteDialog.close();accept(selected.row);};
  overwriteDialog.showModal();$('overwrite-no').focus();
}
function declineOverwrite(){
  if(state.busy)return;const action=state.decision?.decline;state.decision=null;overwriteDialog.close();action?.();
}
$('overwrite-no').onclick=declineOverwrite;overwriteDialog.oncancel=e=>{e.preventDefault();declineOverwrite();};
async function submit(action){
  if(state.busy||!state.product||state.batch?.editing)return;
  if(action==='approve'&&state.retry){await commit(state.retry);return;}
  const product=state.product,operator=$('repo-operator').value.trim(),values=editorValues();
  if(action==='approve'&&!operator){notice('review-notice','复核通过前请填写经办人姓名。');$('repo-operator').focus();return;}
  setBusy(true);notice('review-notice','');
  try{
    if(action==='approve'){
      const input={...selection(product),values};
      const [check]=await preview('single',operator,[input]);setBusy(false);
      if(check.status==='invalid'){notice('review-notice',check.message||'请补全产品资料。');if(check.code==='VERSION_CONFLICT')$('review-reload').hidden=false;return;}
      const send=target=>commit(freshCommit('single',operator,[commitItem(input,check,target)]));
      if(check.status==='new'){await send(null);return;}
      chooseTarget(check,values,send,()=>$('repo-field-product_name').focus());return;
    }
    const updated=await request('documents/'+state.doc.id+'/products/'+product.id+'/review',{action,operator,values,version:product.version});
    setBusy(false);presentReview(updated,product.id);notice('review-notice',action==='save'?'修改已暂存。':'已驳回。');await refresh();
  }catch(e){setBusy(false);notice('review-notice',e.message);if(e.status===409)$('review-reload').hidden=false;}
}
$('review-reload').onclick=async()=>{
  if(state.busy||!state.product)return;
  const old=state.product,input=editorValues(),operator=$('repo-operator').value;
  const changed=Object.keys(input).filter(k=>JSON.stringify(input[k])!==JSON.stringify(old.values[k]));
  setBusy(true);
  try{
    const doc=await request('documents/'+state.doc.id),latest=doc.products.find(p=>p.id===old.id);
    if(!latest)throw Error('该来源产品已不存在，请关闭后刷新。');
    const merged={...latest.values};
    for(const k of changed)merged[k]=input[k];
    const conflicts=changed.filter(k=>JSON.stringify(old.values[k])!==JSON.stringify(latest.values[k]));
    setBusy(false);presentReview(doc,old.id,changed.length?merged:null,operator);
    const names=Object.fromEntries([...fields,['holders','委托人及比例']]);
    const details=conflicts.map(k=>(names[k]||k)+'（最新存储值：'+(Array.isArray(latest.values[k])?latest.values[k].filter(Boolean).join('、'):latest.values[k]||'—')+'）');
    notice('review-notice','已载入最新版本。'+(changed.length?'你的修改已保留，请核对后重新提交。':'请核对后重新提交。')+(details.length?'双方均修改的字段：'+details.join('；'):''));
  }catch(e){setBusy(false);notice('review-notice',e.message);}
};
$('product-form').onsubmit=e=>{e.preventDefault();submit('approve');};
$('repo-save').onclick=()=>submit('save');$('repo-reject').onclick=()=>submit('reject');
$('repo-add').onclick=async()=>{
  if(state.busy||!discard())return;const name=prompt('补录产品全称');if(!name?.trim())return;
  setBusy(true);
  try{const updated=await request('documents/'+state.doc.id+'/products',{values:{product_name:name.trim(),source_page:state.page}});
    setBusy(false);presentReview(updated,updated.products.at(-1)?.id);await refresh();}
  catch(e){setBusy(false);notice('review-notice',e.message);}
};

function startBatch(items,operator='',anchor=null) {
  const unique=new Map(items.map(i=>[i.product_id,{...i}]));
  if(!unique.size)return;
  dirty(false);state.editorSeq++;
  if(modal.open)modal.close();
  state.batch={items:unique,checks:null,targets:new Map(),editing:null,anchor};
  $('batch-operator').disabled=false;$('batch-preview').disabled=false;$('batch-operator').value=operator;
  notice('batch-notice','');renderBatch();batchDialog.showModal();$('batch-operator').focus();
}
$('batch-open').onclick=()=>startBatch([...state.selected.values()]);
$('batch-select-file').onclick=()=>{
  const items=state.doc.products.filter(r=>canSelect(r,state.doc)).map(r=>{
    const item=selection(r);
    if(r.id===state.product?.id && state.dirty)item.values=editorValues();
    return item;
  });
  if(state.dirty && state.product && !items.some(i=>i.product_id===state.product.id)){
    notice('review-notice','请先暂存当前修改，再复核本文件中的待复核产品。');return;
  }
  startBatch(items,$('repo-operator').value.trim(),{document_id:state.doc.id,product_id:state.product?.id});
};
function productFor(item){return state.rows.find(r=>r.id===item.product_id)||state.doc?.products.find(r=>r.id===item.product_id);}
function isConflict(check){return check && (check.status==='overwrite'||check.status==='rename');}
function batchReady(){
  const b=state.batch;
  return !!b?.checks && b.items.size>0 && [...b.items.keys()].every(id=>{
    const check=b.checks.get(id);return check?.status==='new'||(isConflict(check)&&b.targets.has(id));
  });
}
function renderBatch(message=''){
  const batch=state.batch;if(!batch)return;
  const container=$('batch-items');container.replaceChildren();
  let added=0,overwritten=0,undecided=0,invalid=0;
  for(const item of batch.items.values()){
    const p=productFor(item),check=batch.checks?.get(item.product_id),target=batch.targets.get(item.product_id);
    const row=element('article',null,'batch-row');row.dataset.batchId=item.product_id;
    const content=element('div',null,'batch-row-main'),current=check?.values||item.values||p?.values||{};
    content.append(element('strong',check?.product_name||current.product_name||'产品名称待补'));
    content.append(element('small',(p?.filename||state.documents.find(d=>d.id===item.document_id)?.filename||'原件')+' · 第 '+(current.source_page||1)+' 页'));
    if(check?.message && (check.status==='invalid'||check.status==='rename'||check.own_row))content.append(element('span',check.message));
    let label='待预检',color='queued';
    if(check?.status==='new'){label='可新增';color='new';added++;}
    else if(check?.status==='invalid'){label='待处理';color='invalid';invalid++;}
    else if(isConflict(check)){
      label=target?'已选第 '+target+' 行':check.status==='rename'?'改名待确认':'同名待选择';
      color=target?'resolved':'overwrite';if(target)overwritten++;else undecided++;
    }
    const controls=element('div',null,'actions');controls.append(tag(color,label));
    if(isConflict(check)){
      const choose=button(target?'重新选择':'选择目标',()=>{
        chooseTarget(check,current,number=>{batch.targets.set(item.product_id,number);renderBatch();},()=>editBatchItem(item));
      });choose.dataset.decideId=item.product_id;controls.append(choose);
    }
    const edit=button('查看 / 填写',()=>editBatchItem(item));edit.dataset.editBatchId=item.product_id;controls.append(edit);
    const remove=button('移出',()=>removeFromBatch(item));remove.dataset.removeId=item.product_id;controls.append(remove);
    row.append(content,controls);container.append(row);
  }
  $('batch-summary').textContent='已选 '+batch.items.size+' 个产品，来自 '+new Set([...batch.items.values()].map(i=>i.document_id)).size+' 份文件'+
    (batch.checks?' · 新增 '+added+' · 覆盖 '+overwritten+' · 待选择 '+undecided+' · 待处理 '+invalid:'');
  const ready=batchReady();
  $('batch-commit').textContent='确认通过并入库';$('batch-commit').disabled=!ready;
  if(!message && batch.checks){
    message=ready?'预检完成，请核对笔数后确认入库。':'请处理待选择或待补资料的产品，也可明确移出后再提交。';
  }
  notice('batch-notice',message);
  $('batch-notice').classList.toggle('ready',ready);
  $('batch-preview').disabled=!batch.items.size;
  if(!batch.items.size)container.append(element('p','所选产品已全部移出。','muted'));
}
function removeFromBatch(item){
  const b=state.batch;if(state.busy||state.retry||!b)return;
  const recheck=!!b.checks;
  b.items.delete(item.product_id);b.targets.delete(item.product_id);state.selected.delete(item.product_id);b.checks=null;renderBatch();render();
  if(recheck&&b.items.size)void previewBatch();else notice('batch-notice','');
}
async function editBatchItem(item){
  if(state.busy||state.retry)return;const b=state.batch;if(!b)return;
  setBusy(true);
  try{
    const doc=await request('documents/'+item.document_id),row=doc.products.find(p=>p.id===item.product_id);
    if(!row||!canSelect(row,doc))throw Error('该产品已经处理或不可复核，请移出后重新预检。');
    setBusy(false);b.editing=item.product_id;batchDialog.close();
    presentReview(doc,row.id,item.values,$('batch-operator').value.trim());
    if(row.version!==item.version)notice('review-notice','此产品已更新，请核对当前内容后返回批量复核。');
    $('repo-field-product_name').focus();
  }catch(e){setBusy(false);notice('batch-notice',e.message);}
}
function returnToBatch(keep){
  const b=state.batch;if(!b?.editing||state.busy)return;
  const id=b.editing;
  if(keep){
    const item={...selection(state.product),values:editorValues()};
    b.items.set(id,item);
    if(state.selected.has(id))state.selected.set(id,item);
    $('batch-operator').value=$('repo-operator').value.trim();
    b.targets.delete(id);b.checks=null;
  }
  b.editing=null;dirty(false);state.editorSeq++;modal.close();batchDialog.showModal();
  renderBatch(keep?'已保留本条填写，请重新预检。':'');
}
$('return-batch').onclick=()=>returnToBatch(true);
function closeReview(){
  if(state.busy||!canLeaveUnknown()||!discard())return;
  if(state.batch?.editing){returnToBatch(false);return;}
  state.editorSeq++;dirty(false);modal.close();state.doc=null;state.product=null;
}
modal.oncancel=e=>{e.preventDefault();closeReview();};$('review-close').onclick=closeReview;
function closeBatch(){
  if(state.busy||!canLeaveUnknown())return;
  const batch=state.batch;batchDialog.close();state.batch=null;
  if(batch?.anchor){
    const id=batch.anchor.product_id,item=batch.items.get(id);
    if(state.doc?.id===batch.anchor.document_id)presentReview(state.doc,id,item?.values,$('batch-operator').value.trim());
  }
  render();
}
batchDialog.oncancel=e=>{e.preventDefault();closeBatch();};$('batch-close').onclick=closeBatch;
async function previewBatch(){
  const b=state.batch;if(state.busy||state.retry||!b)return;
  const operator=$('batch-operator').value.trim();
  if(!operator){notice('batch-notice','请先填写本次经办人。');$('batch-operator').focus();return;}
  if(!b.items.size)return;
  const oldChecks=b.checks;
  setBusy(true);notice('batch-notice','');
  try{
    const checks=await preview('batch',operator,[...b.items.values()]);
    setBusy(false);
    b.checks=new Map(checks.map(c=>[c.product_id,c]));
    for(const [id,target] of b.targets){
      const check=b.checks.get(id);
      if(!isConflict(check)||oldChecks?.get(id)?.check_token!==check.check_token||!check.candidates.some(c=>c.row===target))b.targets.delete(id);
    }
    renderBatch();
  }catch(e){setBusy(false);b.checks=null;b.targets.clear();renderBatch();notice('batch-notice',e.message);}
}
$('batch-preview').onclick=previewBatch;
$('batch-operator').oninput=()=>{if(state.batch&&!state.retry){state.batch.checks=null;state.batch.targets.clear();notice('batch-notice','');renderBatch();}};
$('batch-commit').onclick=async()=>{
  const b=state.batch;if(state.busy||!b)return;
  if(state.retry){await commit(state.retry);return;}
  if(!batchReady())return;
  await commit(freshCommit('batch',$('batch-operator').value.trim(),[...b.items.values()].map(i=>commitItem(i,b.checks.get(i.product_id),b.targets.get(i.product_id)))));
};
$('repo-logout').onclick=async()=>{
  if(state.busy||state.retry||!discard())return;
  try{await request('logout',{});dirty(false);location.replace('/repo/login');}catch(e){notice('repo-notice',e.message);}
};
window.addEventListener('beforeunload',e=>{if(state.dirty||state.retry||state.uploading){e.preventDefault();e.returnValue='';}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
(async()=>{
  try{state.session=await request('session');if(!state.session.authenticated){location.replace('/repo/login');return;}
    $('session-user').textContent=state.session.username;showTab('products');await refresh();}
  catch(e){notice('repo-notice',e.message);}
})();
