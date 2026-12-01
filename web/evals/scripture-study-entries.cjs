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
 let fixture = await renderStudyDemo(dir);
 if (process.argv[2]) {
  const extra = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
  passages.push(extra);
  const marker = '<script id="study-passages" type="application/json">';
  const begin = fixture.indexOf(marker) + marker.length;
  fixture = fixture.slice(0, begin) + JSON.stringify(passages).replace(/</g, '\\u003c') +
   fixture.slice(fixture.indexOf('</script>', begin));
 }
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
     const spans = entry.segments || [[entry.at, entry.end]];
     const mediaSpans = spans.map(([start, end]) => {
      const clip = sermon.stretches.find(s => !s.left_out && s.start <= start && end <= s.end);
      assert.ok(clip);
      const offset = (clip.media_start ?? clip.start) - clip.start;
      return [start + offset, end + offset];
     });
     const [expected] = mediaSpans[0];
     await listen.waitForFunction(t=>{const a=document.querySelector('audio');return a?.readyState>=2 && Math.abs(a.currentTime-t)<0.6},expected,{timeout:45000});
     await listen.locator('audio').evaluate(a=>a.play());
     await listen.waitForFunction(t=>document.querySelector('audio').currentTime>t+0.3,expected);
     for (let i = 1; i < mediaSpans.length; i++) {
      await listen.locator('audio').evaluate((a,t)=>{a.currentTime=t},mediaSpans[i-1][1]-0.5);
      const next = mediaSpans[i][0];
      await listen.waitForFunction(t=>{
       const a = document.querySelector('audio');
       return !a.paused && a.currentTime >= t && a.currentTime < t+1.5;
      }, next);
      assert.equal(await listen.getByText(/講解到此/).count(), 0);
     }
     if (entry.id==='beatitudes-9' || entry.segments) {
      await listen.locator('audio').evaluate((a,t)=>{a.currentTime=t},mediaSpans.at(-1)[1]-0.6);
      await listen.getByRole('status').filter({hasText:'講解到此'}).waitFor();
      assert.equal(await listen.locator('audio').evaluate(a=>a.paused),false);
     }
     if (entry.segments) {
      const tampered = new URL(await link.getAttribute('href'));
      const changed = [[spans[0][0], spans[0][1]-1], ...spans.slice(1)];
      tampered.searchParams.set('segments', JSON.stringify(changed));
      await listen.goto(tampered.href);
      await listen.getByText('這個查經入口的原聲定位已失效，請返回經文頁。').waitFor();
     }
     console.log('playback OK',passage.unit,entry.id,spans.length,'segment(s)');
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
