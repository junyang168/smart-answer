/** Browser replay against the worktree listener and actual chapter audio index.
 * The private reader template is supplied as a fixture; site access remains unchanged.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.WANG_EVAL_URL || 'http://localhost:3822';
const dir = path.join(__dirname, '../private');
const passages = ['U02', 'U03'].map(id => JSON.parse(fs.readFileSync(path.join(dir, 'scripture-study', id+'.json'))));
(async () => {
 const { renderStudyDemo } = await import('../private/scripture-study/render.mjs');
 const fixture = await renderStudyDemo(dir);
 const browser = await chromium.launch({executablePath:process.env.CHROMIUM_EXECUTABLE, args:['--autoplay-policy=no-user-gesture-required']});
 try {
  const page = await browser.newPage({viewport:{width:Number(process.env.WANG_EVAL_WIDTH || 390),height:844}});
  assert.equal((await page.request.get(base+'/demos/scripture-study.html')).status(),404);
  await page.route('**/__study-fixture__', route => route.fulfill({contentType:'text/html',body:fixture}));
  await page.goto(base+'/__study-fixture__#books');
  await page.getByRole('button',{name:'第 5 章', exact:true}).click();
  const response = await page.request.get(base+'/api/public/original-audio/mat-5-1-48?source='+encodeURIComponent('紐約靈命進深會'));
  assert.ok(response.ok());
  const audioIndex = await response.json();
  for (const passage of passages) {
   await page.getByRole('button',{name:new RegExp('^5:'+passage.first_verse+'–')}).click();
   await page.locator('#sp-reading h1').filter({hasText:passage.title}).waitFor();
   assert.equal(await page.locator('#sp-reading details').count(),passage.entries.length);
   assert.equal(await page.locator('#sp-reading aside details').count(),passage.entries.filter(e=>e.extension_of).length);
   for (const entry of passage.entries) {
    const card = page.locator('#sp-reading details').filter({has:page.locator('summary').filter({hasText:entry.title})}).last();
    const summary = card.locator(':scope > summary');
    if (!(await card.evaluate(e=>e.open))) await summary.click();
    const link = card.locator(':scope > a');
    const [listen] = await Promise.all([page.waitForEvent('popup'),link.click()]);
    try {
     const section = audioIndex.sections.find(s=>s.passage===entry.section);
     const sermon = section.sermons.find(s=>s.source_id===entry.recording);
     const clip = sermon.stretches.find(s=>s.start<=entry.at && entry.end<=s.end);
     const offset = (clip.media_start ?? clip.start)-clip.start;
     const expected = entry.at+offset;
     await listen.waitForFunction(t=>{const a=document.querySelector('audio');return a?.readyState>=2 && Math.abs(a.currentTime-t)<0.6},expected,{timeout:45000});
     await listen.locator('audio').evaluate(a=>a.play());
     await listen.waitForFunction(t=>document.querySelector('audio').currentTime>t+0.3,expected);
     if (entry.id==='beatitudes-9') {
      await listen.locator('audio').evaluate((a,t)=>{a.currentTime=t},entry.end+offset-0.6);
      await listen.getByRole('status').filter({hasText:'講解到此'}).waitFor();
      assert.equal(await listen.locator('audio').evaluate(a=>a.paused),false);
     }
     console.log('playback OK',passage.unit,entry.id,entry.at);
    } finally {await listen.close()}
   }
   await page.getByRole('button',{name:'← 馬太福音 第 5 章'}).click();
  }
  const bad = new URL('/resources/wang-repository/books/mat/5/listen',base);
  const e=passages[0].entries[0];
  bad.search=new URLSearchParams({source:'紐約靈命進深會',section:e.section,recording:e.recording,at:e.at,end:e.end,indexVersion:'outdated'});
  await page.goto(bad.href);
  await page.getByText('這個查經入口的原聲定位已失效，請返回經文頁。').waitFor();
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
