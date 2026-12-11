'use strict';
// node tests/repo_nas_browser.cjs <owned-ready.json> <private-dataset> <NEW-evidence-dir>
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const crypto = require('node:crypto');
const {chromium} = require(process.env.ICBC_QA_PLAYWRIGHT || 'playwright');

async function main() {
  const [readyFile, dataset, out] = process.argv.slice(2);
  const ready = JSON.parse(await fs.readFile(readyFile));
  const base = new URL(ready.url);
  assert.equal(base.protocol, 'http:');
  assert.equal(base.hostname, '127.0.0.1');
  assert.equal(base.pathname, '/repo/');
  assert.ok(base.port);
  await fs.mkdir(out, {mode:0o700});
  const oracle = JSON.parse(await fs.readFile(path.join(dataset,'oracle.json')));
  const browser = await chromium.launch({headless:true, executablePath:process.env.ICBC_QA_CHROMIUM});
  const checks=[], errors=[], posts=[];
  const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
  const record = label => {checks.push(label); console.log('PASS',label);};
  try {
    const context = await browser.newContext({acceptDownloads:true});
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', exc => errors.push(exc.stack || exc.message));
    page.on('request', req => {if (req.method()==='POST') posts.push(new URL(req.url()).pathname);});
    const get = p => context.request.get(new URL(p,base).href);
    const identity = await get('qa-fixture');
    assert.equal((await identity.json()).nonce,ready.nonce);
    assert.equal((await get('api/results')).status(),401);
    await page.goto(base.href);
    await page.locator('#repo-username').fill('admin');
    await page.locator('#repo-password').fill(ready.password);
    await page.locator('button[type="submit"]').click();
    await page.locator('#repo-export').waitFor();
    record('isolated origin and real login');

    async function download(label,operator,at) {
      const event = page.waitForEvent('download');
      await page.locator('#repo-export').click();
      const file = await event, target=path.join(out,label+'.xls');
      assert.equal(file.suggestedFilename(),'入库交易对手清单.xls');
      await file.saveAs(target);
      const cmd = ['-B','-m','tests.repo_nas_support',target,path.join(dataset,'oracle.json')];
      if(operator) cmd.push('--operator',operator,'--reviewed-at',at);
      const result=spawnSync(process.env.ICBC_QA_PYTHON || 'python3',cmd,
        {cwd:path.resolve(__dirname,'..'),encoding:'utf8',env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});
      assert.equal(result.status,0,result.stderr);
    }
    await download('before');
    const input=page.locator('#repo-files');
    assert.equal(await input.getAttribute('multiple') !== null,true);
    await input.setInputFiles(['unsealed.png','feedback.pdf'].map(n=>path.join(dataset,n)));
    const documents=page.locator('#repo-documents');
    await documents.getByRole('row').filter({hasText:'unsealed.png'}).getByText('无章已停止',{exact:true})
      .waitFor({timeout:240000});
    await documents.getByRole('row').filter({hasText:'feedback.pdf'}).getByText('待复核',{exact:true})
      .waitFor({timeout:240000});
    assert.equal(posts.filter(p=>p==='/repo/api/documents').length,2);
    await page.locator('#view-products').click();
    assert.doesNotMatch((await page.locator('#repo-results th').allTextContents()).join(' '), /SPV/i);
    const rows=page.locator('#repo-results tbody tr');
    assert.equal(await rows.count(),2);
    for (const expected of oracle.real) {
      const row=rows.filter({hasText:expected[1]});
      for (const idx of [1,2,3,5,6,11,12]) await row.getByText(expected[idx],{exact:true}).waitFor();
    }
    await download('pending');
    record('mixed multi-file upload, sealed two-row result, unsealed stop, unchanged ledger');

    const first=rows.filter({hasText:oracle.real[0][1]});
    await first.getByText('复核',{exact:true}).click();
    const modal=page.locator('#repo-review');
    await modal.waitFor();
    const originalCells=oracle.real[0];
    for (const [key,index] of Object.entries({row_number:0,product_name:1,scale_yi:2,active_management:3,
      actual_manager:4,advisor:5,contact_name:11,contact_phone:12})) {
      assert.equal(await modal.locator('#repo-field-'+key).inputValue(),originalCells[index],key);
    }
    assert.deepEqual(await modal.locator('[data-holder]').evaluateAll(inputs=>inputs.map(input=>input.value)),
      originalCells.slice(6,11));
    assert.doesNotMatch(await modal.locator('#repo-fields').innerText(), /SPV/i);
    for (const n of [1,2]) {
      if (n===2) await modal.locator('#next-page').click();
      await page.waitForFunction(pageNumber=>{
        const img=document.querySelector('#page-image');
        return img && !img.hidden && img.complete && img.naturalWidth>0 && img.src.endsWith('/pages/'+pageNumber+'.png');
      },n);
    }
    const originalEvent=page.waitForEvent('download');
    await page.locator('#repo-download').click();
    const original=await originalEvent;
    assert.equal(original.suggestedFilename(),'feedback.pdf');
    assert.equal(sha(await fs.readFile(await original.path())),sha(await fs.readFile(path.join(dataset,'feedback.pdf'))));
    await page.locator('#repo-operator').fill('  ');
    await page.locator('#repo-approve').click();
    await page.locator('#review-notice').filter({hasText:'经办人'}).waitFor();
    assert.equal(posts.filter(p=>p.endsWith('/review')||p.endsWith('/reviews/commit')).length,0);
    record('both original pages decode, original digest, blank operator blocked');
    const operator='独立验收经办';
    await page.locator('#repo-operator').fill(operator);
    const preflight=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/reviews/preview'));
    await page.locator('#repo-approve').click();
    const preview=await preflight;
    assert.equal(preview.status(),200);
    const [check]=(await preview.json()).items;
    assert.equal(check.status,'overwrite');
    assert.equal(check.product_name,originalCells[1]);
    assert.deepEqual(check.candidates.map(c=>[c.row,c.source]),[[3,'baseline']]);
    const decision=page.locator('#overwrite-dialog');
    await decision.waitFor();
    assert.equal(await decision.locator('#overwrite-title').innerText(),'是否覆盖？');
    await decision.locator('[name="overwrite-target"][value="3"]').check();
    assert.equal(posts.filter(p=>p.endsWith('/review')||p.endsWith('/reviews/commit')).length,0);
    // Hold only delivery of the *real* refreshed result until the modal is closed.
    // This reproduces close-after-approval without sleeps or replacing business data.
    let signal, release;
    const captured = new Promise(resolve => {signal=resolve;});
    const resume = new Promise(resolve => {release=resolve;});
    let held=false;
    const resultPath=new URL('api/results',base).href;
    await page.route(resultPath,async route=>{
      if(held) return route.continue();
      const live=await route.fetch();
      const view=await live.json();
      if(view.rows.some(r=>r.operator===operator && r.status==='approved') && !held) {
        held=true;signal();await resume;
      }
      return route.fulfill({response:live});
    });
    const ack=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/reviews/commit'));
    await decision.locator('#overwrite-yes').click();
    const acknowledged=await ack;
    assert.equal(acknowledged.status(),200);
    const submitted=acknowledged.request().postDataJSON(),receipt=await acknowledged.json();
    assert.equal(submitted.operator,operator);
    assert.equal(submitted.items[0].check_token,check.check_token);
    assert.equal(submitted.items[0].target_row,3);
    assert.equal(receipt.count,1);
    assert.deepEqual(receipt.items.map(i=>[i.row,i.operation]),[[3,'overwrite']]);
    const close=page.locator('#review-close');
    try {
      await page.locator('#review-notice').filter({hasText:/入库|已复核/}).waitFor();
      await Promise.race([captured,page.waitForTimeout(20000).then(()=>{throw Error('No live post-approval results refresh');})]);
      if (await close.isEnabled()) await close.click();
    } finally { release(); }
    if (await modal.isVisible()) await close.click();
    await first.getByText('已入库',{exact:true}).waitFor();
    await page.unroute(resultPath);
    assert.deepEqual(errors,[]);
    record('modal closes during actual post-approval refresh without a page exception');
    await page.reload();
    await page.locator('#repo-results tbody tr').filter({hasText:oracle.real[0][1]}).getByText('已入库',{exact:true}).waitFor();
    const data=await (await get('api/results')).json();
    const product=data.rows.find(p=>p.values.product_name===oracle.real[0][1]);
    assert.equal(product.operator,operator);
    assert.equal(data.rows.find(p=>p.values.product_name===oracle.real[1][1]).status,'pending');
    await download('approved',operator,product.reviewed_at);
    record('explicit source-row approval, persisted UI, fifteen exported columns');
    await page.locator('#repo-logout').click();
    await page.locator('#repo-username').waitFor();
    assert.equal((await get('api/ledger.xls')).status(),401);
    assert.deepEqual(errors,[]);
    record('logout revokes ledger access and no browser exceptions');
  } finally {
    await fs.writeFile(path.join(out,'checks.json'),JSON.stringify({checks,errors},null,2));
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
