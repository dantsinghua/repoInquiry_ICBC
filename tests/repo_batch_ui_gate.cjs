'use strict';
// Starts only a newly created loopback service. No production URL or real credentials are accepted.
const assert=require('node:assert/strict'), fs=require('node:fs/promises'), path=require('node:path');
const {spawn,spawnSync}=require('node:child_process'),{createInterface}=require('node:readline'),{createHash}=require('node:crypto');
const {chromium}=require(process.env.ICBC_QA_PLAYWRIGHT||'playwright');
const project=path.resolve(__dirname,'..');
const python=process.env.ICBC_QA_PYTHON || 'python3';
const digest=b=>createHash('sha256').update(b).digest('hex');
async function main(){
 const out=path.resolve(process.argv[2]); await fs.mkdir(out,{recursive:false,mode:0o700});
 const service=spawn(python,['-B','-X','utf8','-m','tests.repo_batch_browser_fixture'],{cwd:project,stdio:['pipe','pipe','inherit']});
 const closed=new Promise(resolve=>service.on('close',resolve)), lines=createInterface({input:service.stdout});
 const readyPromise=new Promise((resolve,reject)=>{lines.once('line',line=>{try{resolve(JSON.parse(line))}catch{reject(Error('invalid fixture handshake'))}});service.once('exit',n=>reject(Error('fixture ended '+n)));});
 const report={scope:'隔离回环真实服务＋真实浏览器，识别完成结果预置',started:new Date().toISOString(),checks:[],screenshots:[],downloads:[],errors:[]};
 let browser;
 try{
  const ready=await readyPromise,base=ready.url,u=new URL(base);
  assert.equal(u.hostname,'127.0.0.1'); assert.equal(u.pathname,'/repo/');assert.equal(u.protocol,'http:');
  const docs=ready.docs, A=docs[0],B=docs[1],C=docs[2], dup='独立验收同名3号';
  browser=await chromium.launch({headless:true,...(process.env.ICBC_QA_CHROMIUM?{executablePath:process.env.ICBC_QA_CHROMIUM}:{})});
  report.browser=browser.version();
  const ctx=await browser.newContext({viewport:{width:1536,height:980},locale:'zh-CN',acceptDownloads:true});
  const page=await ctx.newPage();page.setDefaultTimeout(10000);
  const writes=[];
  page.on('pageerror',e=>report.errors.push(e.message));
  page.on('request',r=>{if(r.method()==='POST')writes.push(new URL(r.url()).pathname)});
  await ctx.route('**/*',r=>new URL(r.request().url()).origin===u.origin?r.continue():r.abort());
  async function shot(name){const file=name+'.png';
   for(const input of await page.locator('input[type=password]:visible').all())assert.equal(await input.inputValue(),'','Refusing to capture a nonempty password field');
   const screen=await page.screenshot({path:path.join(out,file),animations:'disabled'});
   report.screenshots.push({file,bytes:screen.length,sha256:digest(screen),viewport:page.viewportSize()});}
  function pass(text){report.checks.push(text);console.log('PASS',text)}
  async function query(route){const res=await ctx.request.get(base+'api/'+route);assert.equal(res.status(),200);return res.json()}
  async function blob(){const res=await ctx.request.get(base+'api/ledger.xls');assert.equal(res.status(),200);return res.body()}
  function readFile(file){
   const res=spawnSync(python,['-B','-X','utf8','-c',
    "from pathlib import Path;import sys,json;from tests.repo_nas_support import read_ledger;print(json.dumps(read_ledger(Path(sys.argv[1]).read_bytes())))",file],{cwd:project,encoding:'utf8'});
   assert.equal(res.status,0,res.stderr);return JSON.parse(res.stdout)}
  async function download(name){const wait=page.waitForEvent('download');await page.locator('#repo-export').click();const item=await wait;
   assert.equal(item.suggestedFilename(),'入库交易对手清单.xls');const file=path.join(out,name+'.xls');await item.saveAs(file);
   report.downloads.push({file:path.basename(file),sha256:digest(await fs.readFile(file))});return readFile(file);}
  async function login(){await page.goto(base);await page.locator('#repo-username').fill('admin');await page.locator('#repo-password').fill(ready.key);
   await page.getByRole('button',{name:'登录',exact:true}).click();await page.locator('#repo-results input[data-select-product]').first().waitFor();}
  async function open(id){await page.locator('#repo-results [data-id="'+id+'"]').getByRole('button').last().click();await page.locator('#repo-review').waitFor();await page.locator('#repo-field-product_name').waitFor();}
  async function close(){await page.locator('#review-close').click();await page.locator('#repo-review').waitFor({state:'hidden'});}
  const row=id=>page.locator('[data-batch-id="'+id+'"]');
  const preview=async()=>{const w=page.waitForResponse(x=>x.url()===base+'api/reviews/preview');await page.locator('#batch-preview').click();assert.equal((await w).status(),200)};
  async function safeBatchCommit(){const w=page.waitForResponse(x=>x.url()===base+'api/reviews/commit');await page.locator('#batch-commit').click();const rr=await w;assert.equal(rr.status(),200);await page.locator('#batch-dialog').waitFor({state:'hidden'});return rr.json()}
  async function choose(slot){const m=page.locator('#overwrite-dialog');await m.waitFor();await m.locator('[name=overwrite-target][value="'+slot+'"]').check();await m.locator('#overwrite-yes').click();await m.waitFor({state:'hidden'});}
  await page.goto(base);assert.equal(await page.title(),'逆回购交易对手入库管理');
  await shot('01-登录页');await login();assert.equal(await page.title(),'逆回购交易对手入库管理');
  assert.equal(await page.locator('h1').innerText(),'逆回购交易对手入库管理');
  assert.doesNotMatch(await page.locator('#repo-results thead').innerText(),/填报机构/);
  await shot('02-产品工作台');await page.locator('#view-documents').click();
  assert.doesNotMatch(await page.locator('#repo-documents').innerText(),/填报机构/);await page.locator('#view-products').click();
  pass('页面标题、产品和文件列表、历史机构提示清理');
  const rawBefore=digest(await blob()),initial=await download('初始清单');
  const pid=A.products[dup];await open(pid);
  assert.equal(await page.locator('#review-title').innerText(),'逆回购交易对手入库管理');
  assert.equal(await page.locator('#repo-field-institution').count(),0);assert.doesNotMatch(await page.locator('#file-note').innerText(),/填报机构/);
  assert.match(await page.locator('#file-note').innerText(),/请核对来源页/);
  await page.locator('#next-page').click();await page.waitForFunction(()=>{const i=document.querySelector('#page-image');return i.complete&&i.naturalWidth>0&&i.src.endsWith('/2.png')});
  await page.locator('#prev-page').click();await page.waitForFunction(()=>{const i=document.querySelector('#page-image');return i.complete&&i.naturalWidth>0&&i.src.endsWith('/1.png')});
  const rawOriginal=await (await ctx.request.get(base+'api/documents/'+A.id+'/download')).body();
  const waitOriginal=page.waitForEvent('download');await page.locator('#repo-download').click();const orig=await waitOriginal;
  assert.equal(digest(await fs.readFile(await orig.path())),digest(rawOriginal));await shot('03-双栏复核');
  pass('两页原件导航、真实原件文件下载哈希一致');
  const originalDoc=await query('documents/'+A.id);
  await page.locator('#repo-field-scale_yi').fill('18');await page.locator('#repo-approve').click();
  await page.locator('#review-notice').filter({hasText:'经办'}).waitFor();
  await page.locator('#repo-operator').fill('截图测试甲');await page.locator('#repo-approve').click();const decision=page.locator('#overwrite-dialog');
  await decision.waitFor();assert.equal(await decision.locator('[name=overwrite-target]').count(),2);assert.equal(await page.locator('#overwrite-yes').isDisabled(),true);
  await decision.locator('[name=overwrite-target][value="4"]').check();assert.match(await page.locator('#overwrite-diff').innerText(),/47/);assert.match(await page.locator('#overwrite-diff').innerText(),/18/);
  await shot('04-同名覆盖差异');await page.locator('#overwrite-no').click();await decision.waitFor({state:'hidden'});
  assert.equal(await page.locator('#repo-field-scale_yi').inputValue(),'18');assert.equal(await page.locator('#repo-operator').inputValue(),'截图测试甲');
  assert.equal(writes.filter(p=>p.endsWith('/reviews/commit')).length,0);assert.equal(digest(await blob()),rawBefore);
  assert.deepEqual(await query('documents/'+A.id),originalDoc);await shot('05-选否继续填写');
  // Esc is a second genuine dismissal path, preserving the same editable state.
  await page.locator('#repo-approve').click();await decision.waitFor();await page.keyboard.press('Escape');await decision.waitFor({state:'hidden'});
  assert.equal(await page.locator('#repo-field-scale_yi').inputValue(),'18');assert.equal(digest(await blob()),rawBefore);
  await page.locator('#repo-approve').click();const approved=page.waitForResponse(r=>r.url()===base+'api/reviews/commit');await choose(4);assert.equal((await approved).status(),200);await close();
  const first=await download('单笔覆盖');assert.equal(first.length,initial.length);
  assert.deepEqual(first[0],initial[0]);assert.deepEqual(first[2],initial[2]);assert.equal(first[1][2],'18');assert.equal(first[1][14],'截图测试甲');assert.notEqual(first[1][13],initial[1][13]);
  pass('同名多目标不能默认覆盖；否/Esc零写、输入保留，是只更新选定行及时间经办');
  await open(B.products[dup]);await page.locator('#repo-field-scale_yi').fill('25');await page.locator('#repo-operator').fill('并发现场甲');
  await page.locator('#repo-approve').click();await decision.waitFor();
  const peer=await browser.newContext();const peerPage=await peer.newPage();await peerPage.goto(base);
  await peerPage.locator('#repo-username').fill('admin');await peerPage.locator('#repo-password').fill(ready.key);await peerPage.getByRole('button',{name:'登录',exact:true}).click();
  await peerPage.locator('#repo-results tbody tr').first().waitFor();
  const session=await (await peer.request.get(base+'api/session')).json();
  const source=await (await peer.request.get(base+'api/documents/'+B.id)).json();
  const bver=source.products.find(p=>p.id===B.products[dup]).version;
  const peerHeaders={'Origin':u.origin,'X-CSRF-Token':session.csrf_token};
  const peerSave=await peer.request.post(base+'api/documents/'+B.id+'/products/'+B.products[dup]+'/review',
    {headers:peerHeaders,data:{action:'save',version:bver,values:{scale_yi:'24',contact_name:'并发测试丙'}}});
  assert.equal(peerSave.status(),200);
  const conflict=page.waitForResponse(r=>r.url()===base+'api/reviews/commit');await choose(4);assert.equal((await conflict).status(),409);
  const preReload=digest(await blob());await page.locator('#review-reload').click();
  await page.locator('#review-notice').filter({hasText:'24'}).waitFor();
  assert.equal(await page.locator('#repo-field-scale_yi').inputValue(),'25');assert.equal(await page.locator('#repo-field-contact_name').inputValue(),'并发测试丙');
  assert.equal(await page.locator('#repo-operator').inputValue(),'并发现场甲');
  await page.locator('#repo-approve').click();await decision.waitFor();await page.locator('#overwrite-no').click();
  assert.equal(digest(await blob()),preReload);
  page.once('dialog',dialog=>dialog.accept());await close();
  await peer.request.post(base+'api/logout',{headers:peerHeaders,data:{}});await peer.close();
  pass('两会话源版本冲突409，原编辑值保留，显式重读显示双方改动、并保留另一会话的新联系人');
  // Real automatic refresh must preserve an explicit choice across DOM reconstruction.
  await page.locator('[data-select-product="'+A.products['跨文件新增甲']+'"]').check();
  await page.waitForResponse(x=>x.url()===base+'api/results',{timeout:12000});
  assert(await page.locator('[data-select-product="'+A.products['跨文件新增甲']+'"]').isChecked());
  await page.locator('#repo-query').fill('跨文件新增乙');
  await page.locator('#batch-count').filter({hasText:/1 个在当前筛选之外/}).waitFor();
  await page.locator('#repo-query').fill('');
  assert(await page.locator('[data-select-product="'+A.products['跨文件新增甲']+'"]').isChecked());
  pass('5秒真实列表轮询保留勾选，切换筛选显式标识隐藏选择');
  for(const id of [A.products['待补联系电话'],B.products[dup],B.products['跨文件新增乙']])await page.locator('[data-select-product="'+id+'"]').check();
  await page.locator('#batch-open').click();await page.locator('#batch-dialog').waitFor();
  await page.locator('#batch-preview').click();await page.locator('#batch-notice').filter({hasText:'经办'}).waitFor();
  await page.locator('#batch-operator').fill('截图测试乙');await preview();
  await row(A.products['待补联系电话']).getByText('待处理',{exact:true}).waitFor();
  assert(await page.locator('#batch-commit').isDisabled());
  await shot('06-跨文件批量预检');await page.locator('[data-decide-id="'+B.products[dup]+'"]').click();
  await page.locator('#overwrite-no').click();await page.locator('#repo-review').waitFor();
  assert.equal(await page.locator('#repo-field-product_name').inputValue(),dup);
  await page.locator('#repo-field-scale_yi').fill('21');await page.locator('#return-batch').click();await preview();assert.equal(digest(await blob()),digest(await fs.readFile(path.join(out,'单笔覆盖.xls'))));
  const remove=page.waitForResponse(x=>x.url()===base+'api/reviews/preview');
  await page.locator('[data-remove-id="'+A.products['待补联系电话']+'"]').click();assert.equal((await remove).status(),200);
  await page.locator('[data-decide-id="'+B.products[dup]+'"]').click();await choose(3);
  await page.locator('#batch-summary').filter({hasText:'新增 2'}).waitFor();
  assert.equal(await page.locator('#batch-commit').isEnabled(),true);
  assert.match(await page.locator('#batch-notice').innerText(),/预检完成.*核对笔数/);
  assert.match(await page.locator('#batch-summary').innerText(),/待选择 0.*待处理 0/);
  await shot('07-批量最终确认');
  const receipt=await safeBatchCommit();assert.equal(receipt.count,3);
  const batch=await download('批量入库');assert.equal(batch.length,5);assert.equal(batch[0][2],'21');assert.equal(batch[0][14],'截图测试乙');assert.deepEqual(batch[1],first[1]);assert.deepEqual(batch[2],first[2]);
  assert.deepEqual(batch.slice(3).map(r=>r[1]).sort(),['跨文件新增乙','跨文件新增甲'].sort());
  assert.equal(batch.filter(r=>r[14]==='截图测试乙'&&r[13]===receipt.reviewed_at.slice(0,19).replace('T',' ')).length,3);
  const updated=await query('documents/'+A.id);assert.equal(updated.products.find(p=>p.id===A.products['待补联系电话']).status,'pending');
  assert.equal((await query('documents/'+B.id)).products.find(p=>p.id===B.products['保留待审']).status,'pending');
  pass('跨文件选择、批内否/继续编辑、待补移出、批量只写3项且实际BIFF8各行审核一致');
  await open(C.products['单文件批量甲']);await page.locator('#batch-select-file').click();await page.locator('#batch-dialog').waitFor();
  assert.match(await page.locator('#batch-summary').innerText(),/1 份文件/);await page.locator('#batch-operator').fill('掉线验收');await preview();
  // Let the real server complete the first POST and only discard its response.
  const commitUrl=base+'api/reviews/commit';let saved,once=false;
  await page.route(commitUrl,async route=>{if(once)return route.continue();once=true;const response=await route.fetch();assert.equal(response.status(),200);saved=await response.json();await route.abort('failed');});
  await page.locator('#batch-commit').click();await page.getByRole('button',{name:'重试本次提交'}).waitFor();await page.unroute(commitUrl);
  const afterLost=digest(await blob());
  const second=await safeBatchCommit();assert.deepEqual(second,saved);assert.equal(afterLost,digest(await blob()));assert.equal((await download('重试后清单')).length,7);
  assert((await query('documents/'+C.id)).products.every(p=>p.history.length===1));
  pass('选择本文件、真实写入后丢回包、重试复用同一结果且没有重复追加');
  await page.reload();await page.locator('#repo-results tbody tr').first().waitFor();const doneCheck=page.locator('[data-select-product="'+C.products['单文件批量甲']+'"]');assert(!await doneCheck.count()||await doneCheck.isDisabled());
  await page.setViewportSize({width:390,height:844});await shot('08-手机产品列表');await open(A.products['待补联系电话']);await page.locator('#show-original').click();await page.locator('#page-image').waitFor();await shot('09-手机原件');
  await page.locator('#show-editor').click();await page.locator('#repo-field-product_name').waitFor();
  const metrics=await page.evaluate(()=>({w:innerWidth,scroll:document.documentElement.scrollWidth,
   left:document.querySelector('#repo-approve').getBoundingClientRect().left,right:document.querySelector('#repo-approve').getBoundingClientRect().right,
   y:document.querySelector('#repo-approve').getBoundingClientRect().bottom,h:innerHeight}));
  assert(metrics.scroll<=metrics.w+1&&metrics.left>=0&&metrics.right<=metrics.w&&metrics.y<=metrics.h,JSON.stringify(metrics));
  await shot('10-手机填写与固定操作栏');await page.keyboard.press('Escape');await page.locator('#repo-review').waitFor({state:'hidden'});
  pass('390px无整页横溢、原件/编辑切换、确认操作栏可达、Esc返回');
  await page.locator('#repo-logout').click();await page.locator('#repo-username').waitFor();assert.equal((await ctx.request.get(base+'api/ledger.xls')).status(),401);
  assert.deepEqual(report.errors,[]);pass('注销后下载被拒、浏览器无未处理异常');
  report.status='PASS';await ctx.close();
 }catch(error){report.status='FAIL';report.failure=String(error.stack||error).slice(0,1600);throw error}
 finally{if(browser)await browser.close();service.stdin.end('\n');await closed;report.finished=new Date().toISOString();await fs.writeFile(path.join(out,'结果.json'),JSON.stringify(report,null,2));}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
