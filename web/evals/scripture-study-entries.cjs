/** Browser replay against the worktree listener and actual chapter audio index.
 * The public reader and legacy bookmarks are exercised without a login.
 */
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.WANG_EVAL_URL || 'http://localhost:3822';
const dir = path.join(__dirname, '../private');

(async () => {
 const { loadStudyPassages } = await import('../private/scripture-study/render.mjs');
 const passages = await loadStudyPassages(dir);
 const chapter = Number(process.argv[2] || 5);
 const chapterPassages = passages.filter(p=>p.chapter===chapter);
 const verseCount = {5:48, 6:34, 7:29, 8:34}[chapter];
 assert.deepEqual(chapterPassages.flatMap(p=>Object.keys(p.text).map(Number)),
  Array.from({length:verseCount},(_,i)=>i+1));
 const browser = await chromium.launch({executablePath:process.env.CHROMIUM_EXECUTABLE, args:['--autoplay-policy=no-user-gesture-required']});
 try {
  const page = await browser.newPage({viewport:{width:Number(process.env.WANG_EVAL_WIDTH || 390),height:844}});
  const resources = await page.request.get(base+'/resources');
  assert.ok(resources.ok());
  assert.match(await resources.text(), /href="\/resources\/scripture-study"/);
  const legacy = await page.request.get(base+'/demos/scripture-study.html');
  assert.ok(legacy.ok());
  const reader = await page.goto(base+'/resources/scripture-study#books');
  assert.ok(reader.ok());
  const published = JSON.parse(await page.locator('#study-passages').textContent());
  for (const entry of published.flatMap(p=>p.entries)) {
   for (const field of ['nodes','positions','sentence_ids','body_sha256','unit_revision','slide_refs']) {
    assert.ok(!Object.hasOwn(entry,field), 'Public response includes '+field);
   }
  }
  await page.getByRole('button',{name:`第 ${chapter} 章`, exact:true}).click();
  const reading = page.locator('#sp-reading');
  await reading.getByRole('heading', {level:1, name:`馬太福音 第 ${chapter} 章`}).waitFor();
  const entries = chapterPassages.flatMap(p=>p.entries);
  assert.equal(await reading.locator('details').count(),entries.length);
  assert.equal(await reading.locator('.verse sup').count(),verseCount);
  assert.equal(await page.locator('.study-row, #sp-chapter-listen').count(),0);
  for (const entry of entries) {
   const card = page.locator('#entry-'+entry.id);
   const verse = await card.evaluate(node=>{
    node = node.closest('#sp-reading > details');
    while (node && !node.matches('.verse')) node = node.previousElementSibling;
    return node?.id;
   });
   assert.equal(verse,'verse-'+entry.verses[0]);
  }
  for (const ref of chapterPassages.flatMap(p=>p.related)) {
   await reading.getByRole('link',{name:ref.title,exact:true}).first().click();
   const card = page.locator('#entry-'+ref.id);
   await card.waitFor({state:'attached'});
   await page.waitForFunction(id=>document.getElementById('entry-'+id)?.open,ref.id);
   await page.goBack();
   await reading.getByRole('heading', {level:1, name:`馬太福音 第 ${chapter} 章`}).waitFor();
  }
  const legacyPart = chapterPassages.at(-1);
  await page.goto(base+`/demos/scripture-study.html#${legacyPart.slug}/matthew/${chapter}/verse-${legacyPart.first_verse}`);
  await reading.getByRole('heading', {level:1, name:`馬太福音 第 ${chapter} 章`}).waitFor();
  assert.equal(await reading.locator('.verse sup').count(),verseCount);
  const indexes = new Map();
  for (const passage of chapterPassages) {
   for (const entry of passage.entries) {
    if (!indexes.has(entry.audio_passage)) {
     const response = await page.request.get(base+'/api/public/original-audio/'+entry.audio_passage+
      '?source='+encodeURIComponent('紐約靈命進深會'));
     assert.ok(response.ok());
     indexes.set(entry.audio_passage,await response.json());
    }
    const index = indexes.get(entry.audio_passage);
    const playlist = index.sections.flatMap(section=>section.sermons.filter(s=>s.media_url)
     .flatMap(sermon=>sermon.stretches.filter(c=>!c.left_out).map(clip=>({section,sermon,clip}))));
    const last = playlist.at(-1);
    const card = page.locator('#entry-'+entry.id);
    console.log('checking', entry.id);
    const summary = card.locator(':scope > summary');
    if (!(await card.evaluate(e=>e.open))) await summary.click();
    const link = card.locator(':scope > .entry-body > a.listen');
    const [listen] = await Promise.all([page.waitForEvent('popup'),link.click()]);
    try {
     const section = index.sections.find(s=>s.passage===entry.section);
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
       return !a.paused && !a.muted && !a.seeking && a.currentTime >= t+0.35 && a.currentTime < t+2;
      }, next, {polling:75});
      assert.equal(await listen.getByText(/講解到此/).count(), 0);
     }
     {
      await listen.locator('audio').evaluate((a,t)=>{a.currentTime=t},mediaSpans.at(-1)[1]-0.6);
      await listen.getByRole('status').filter({hasText:'講解到此'}).waitFor();
      const chapterEndsHere = section === last.section && sermon === last.sermon && entry.end === last.clip.end;
      await listen.waitForFunction(paused=>document.querySelector('audio').paused===paused,chapterEndsHere);
     }
     if (entry.segments) {
      const tampered = new URL(await link.getAttribute('href'));
      const changed = [[spans[0][0], spans[0][1]-1], ...spans.slice(1)];
      tampered.searchParams.set('segments', JSON.stringify(changed));
      const invalid = await browser.newPage({viewport:page.viewportSize()});
      try {
       await invalid.goto(tampered.href);
       await invalid.getByText('這個查經入口的原聲定位已失效，請返回經文頁。').waitFor();
      } finally { await invalid.close(); }
     }
     console.log('playback OK',passage.slug,entry.id,spans.length,'segment(s)');
    } finally {await listen.close()}
   }
  }
  for (const [audioPassage, index] of indexes) {
   const linked = passages.flatMap(p=>p.entries)
    .filter(entry=>entry.audio_passage===audioPassage).map(entry=>entry.section);
   assert.deepEqual(new Set(linked),new Set(index.sections.map(section=>section.passage)));
  }
  const e=chapterPassages.flatMap(p=>p.entries)[0];
  const bad = new URL('/resources/wang-repository/books/mat/'+e.audio_chapter+'/listen',base);
  bad.search=new URLSearchParams({source:'紐約靈命進深會',section:e.section,recording:e.recording,at:e.at,end:e.end,indexVersion:'outdated'});
  await page.goto(bad.href);
  await page.getByText('這個查經入口的原聲定位已失效，請返回經文頁。').waitFor();
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
