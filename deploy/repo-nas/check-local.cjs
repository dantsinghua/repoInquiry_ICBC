// Write only to the disposable data of the explicitly marked loopback development deployment.
'use strict';
const fs=require('node:fs/promises'), path=require('node:path'), os=require('node:os');
const assert=require('node:assert/strict'), crypto=require('node:crypto');
const {execFileSync}=require('node:child_process');
const {chromium}=require(process.env.ICBC_QA_PLAYWRIGHT||'playwright');
const root='http://127.0.0.1:18768/repo/', source=path.resolve(__dirname,'../..');
const state=path.join(os.homedir(),'.local/state/icbc-repo-dev');
const digest=b=>crypto.createHash('sha256').update(b).digest('hex');
async function main(){
 const [sampleDir,out]=process.argv.slice(2);
 assert(sampleDir&&out,'Usage: node check-local.cjs INPUT-DIR NEW-OUTPUT-DIR');
 assert.equal((await fs.readFile(path.join(state,'LOCAL_ONLY'),'utf8')).trim(),'icbc-repo-dev');
 const info=JSON.parse(execFileSync('docker',['inspect','icbc-repo-dev']))[0];
 assert.equal(info.Config.Labels['icbc.environment'],'local-development');
 assert.deepEqual(info.HostConfig.PortBindings['18768/tcp'],[{HostIp:'127.0.0.1',HostPort:'18768'}]);
 assert.equal(info.Mounts.find(v=>v.Destination==='/data').Source,path.join(state,'data'));
 const pass=(await fs.readFile(path.join(state,'local-password.txt'),'utf8')).trim();
 const inDir=path.resolve(sampleDir), spec=JSON.parse(await fs.readFile(path.join(inDir,'expected.json'),'utf8'));
 assert.equal(spec.duplicate,'本机演练稳健3号');
 await fs.mkdir(out,{recursive:false,mode:0o700});
 const result={origin:root,image:info.Image,started:new Date().toISOString(),checks:[],screens:[],errors:[]};
 let browser;
 try{
  browser=await chromium.launch({headless:true,...(process.env.ICBC_QA_CHROMIUM?{executablePath:process.env.ICBC_QA_CHROMIUM}:{})});
  result.browser=browser.version();
  const ctx=await browser.newContext({viewport:{width:1536,height:940},locale:'zh-CN',acceptDownloads:true,serviceWorkers:'block'});
  const page=await ctx.newPage();page.setDefaultTimeout(15000);
  page.on('pageerror',e=>result.errors.push(String(e.message).replaceAll(pass,'[redacted]')));
  await ctx.route('**/*',rt=>{
   const u=new URL(rt.request().url());return u.origin==='http://127.0.0.1:18768'&&u.pathname.startsWith('/repo/')?rt.continue():rt.abort();
  });
  async function read(route){const r=await ctx.request.get(root+'api/'+route,{maxRedirects:0});assert.equal(r.status(),200);return r.json()}
  async function book(){const r=await ctx.request.get(root+'api/ledger.xls',{maxRedirects:0});assert.equal(r.status(),200);return r.body()}
  async function shot(name){const data=await page.screenshot({path:path.join(out,name+'.png'),animations:'disabled',mask:[page.locator('input[type=password]')]});result.screens.push({name:name+'.png',sha256:digest(data)})}
  async function openProduct(id){await page.locator('#repo-results tr[data-id="'+id+'"] button').last().click();await page.locator('#repo-review').waitFor()}
  const commitButton=async sel=>{
   const [r]=await Promise.all([page.waitForResponse(r=>r.url()===root+'api/reviews/commit'&&r.request().method()==='POST'),page.locator(sel).click()]);
   assert.equal(r.status(),200);return r.json();
  };
  await page.goto(root);
  assert.equal(new URL(page.url()).pathname,'/repo/login');
  await page.locator('#repo-username').fill('admin');await page.locator('#repo-password').fill(pass);
  await page.getByRole('button',{name:'登录',exact:true}).click();await page.locator('#repo-upload').waitFor();
  assert.equal(await page.title(),'逆回购交易对手入库管理');
  result.checks.push('实际本机服务登录、页面标题');
  const inputs=spec.files.map(n=>path.join(inDir,n));await page.locator('#repo-files').setInputFiles(inputs);
  const deadline=Date.now()+150000;let rows,docs;
  do{const all=await read('results');docs=all.documents.filter(d=>spec.files.includes(d.filename));rows=all.rows.filter(x=>docs.some(d=>d.id===x.document_id));if(docs.length===2&&rows.length===4)break;await page.waitForTimeout(700)}while(Date.now()<deadline);
  assert.equal(docs.length,2);assert.equal(rows.length,4);assert(rows.every(r=>r.status==='pending'));
  await page.locator('#view-products').click();await page.locator('#repo-refresh').click();
  const dup=rows.find(x=>x.values.product_name===spec.duplicate);assert(dup);
  await page.locator('#repo-query').fill(spec.marker);await shot('01-本机工作台');
  await openProduct(dup.id);await page.waitForFunction(()=>document.querySelector('#page-image')?.naturalWidth>0);
  assert.equal(await page.locator('#repo-field-institution').count(),0);
  await page.locator('#repo-field-scale_yi').fill('18.50');await page.locator('#repo-operator').fill('本机验收员');
  await shot('02-本机复核页');
  const before=await book();const beforeSource=await read('documents/'+dup.document_id);
  await page.locator('#repo-approve').click();await page.locator('#overwrite-dialog').waitFor();await shot('03-同名覆盖对照');
  await page.locator('#overwrite-no').click();await page.locator('#overwrite-dialog').waitFor({state:'hidden'});
  assert.equal(await page.locator('#repo-field-scale_yi').inputValue(),'18.50');
  assert.equal(await page.locator('#repo-operator').inputValue(),'本机验收员');
  assert.equal(digest(await book()),digest(before));assert.deepEqual(await read('documents/'+dup.document_id),beforeSource);
  result.checks.push('点否后表单原值保留，数据库工作记录与XLS摘要均未发生变化');
  await page.locator('#repo-approve').click();await page.locator('#overwrite-dialog').waitFor();
  await page.locator('[name=overwrite-target][value="3"]').check();
  const yes=await commitButton('#overwrite-yes');assert.equal(yes.count,1);assert.equal(yes.items[0].row,3);assert.equal(yes.items[0].operation,'overwrite');
  await page.locator('#review-notice').filter({hasText:'已复核'}).waitFor();await page.locator('#review-close').click();
  const newRows=rows.filter(x=>x.id!==dup.id);assert.equal(new Set(newRows.map(x=>x.document_id)).size,2);
  for(const row of newRows)await page.locator('[data-select-product="'+row.id+'"]').check();
  await page.locator('#batch-open').click();await page.locator('#batch-operator').fill('本机批量经办');
  await page.locator('#batch-preview').click();await page.locator('#batch-summary').filter({hasText:'新增 3'}).waitFor();await shot('04-跨文件批量确认');
  const batch=await commitButton('#batch-commit');assert.equal(batch.count,3);await page.locator('#batch-dialog').waitFor({state:'hidden'});
  const got=(await read('results')).rows.filter(x=>rows.some(o=>o.id===x.id));assert.equal(got.length,4);
  for(const row of got){assert.equal(row.status,'approved');assert(row.is_effective);assert(row.reviewed_at);assert.equal(row.operator,row.id===dup.id?'本机验收员':'本机批量经办')}
  const [dl]=await Promise.all([page.waitForEvent('download'),page.locator('#repo-export').click()]);
  assert.equal(dl.suggestedFilename(),'入库交易对手清单.xls');await dl.saveAs(path.join(out,'本机实际下载-入库交易对手清单.xls'));
  const actual=await fs.readFile(path.join(out,'本机实际下载-入库交易对手清单.xls'));assert(actual.equals(await book()));
  result.checks.push('是覆盖第3行并更新时间戳、经办','跨文件3条一次通过，核对有效状态','浏览器真实BIFF8下载与当前持久化文件字节相同');
  result.receipt={single:yes.items,batch:batch.items,approvedAt:batch.reviewed_at,bookSha256:digest(actual),beforeSha256:digest(before)};
  await page.setViewportSize({width:390,height:844});
  await page.locator('#repo-results tr[data-id="'+dup.id+'"]').waitFor();await shot('05-手机工作台');
  await openProduct(dup.id);assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await shot('06-手机复核页');
  await page.locator('#show-original').click();await page.locator('#page-image').waitFor();await shot('07-手机原件');
  await page.locator('#review-close').click();await page.locator('#repo-logout').click();await page.locator('#repo-username').waitFor();
  assert.equal((await ctx.request.get(root+'api/ledger.xls')).status(),401);
  assert.deepEqual(result.errors,[]);result.checks.push('390像素编辑/原件切换、退出后401、无页面脚本异常');
  result.status='PASS';await ctx.close();
 }catch(e){result.status='FAIL';result.error=String(e.stack||e).replaceAll(pass,'[redacted]').slice(0,1800);throw Error(result.error)}
 finally{if(browser)await browser.close();result.finished=new Date().toISOString();await fs.writeFile(path.join(out,'本机E2E.json'),JSON.stringify(result,null,2));console.log(result.status,path.join(out,'本机E2E.json'))}
}
main().catch(e=>{console.error(e.message);process.exitCode=1});
