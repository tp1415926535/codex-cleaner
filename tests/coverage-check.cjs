// Browser-only fixtures. No live data or write endpoints are used.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
  const p=await browser.newPage(),errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  const home='coverage-fixture';
  const unknown=Array.from({length:101},(_,i)=>({path:'future/nested/file-'+i,bytes:1}));
  const base={files:1,issues:0,recommended:0,manual:0,protected:0,reasons:{},unknown_bytes:0,unknown:[]};
  const coverage=[{...base,name:'future',purpose:'unknown',bytes:101,unknown_bytes:101,files:101,unknown},
   {...base,name:'.',purpose:'root',bytes:1000,protected:1000,reasons:{database:1000}}];
  await p.route('**/api/state',r=>r.fulfill({json:{home,csrf:'test',rows:[],complete:true,generation:1,status:'OK',cli:{available:true,lock_verified:true},diagnostics:[],diagnostic_count:0}}));
  await p.route('**/api/*-progress',r=>r.fulfill({json:{running:false}}));
  await p.route('**/api/files-inspect?*',r=>r.fulfill({json:{home,days:7,entries:[],directories:[],coverage,bytes:1101}}));
  await p.route('**/api/database-inspect',r=>r.fulfill({json:{databases:[{name:'.codex-global-state.sqlite',exists:true,optional:true,bytes:1000,wal_bytes:0,free_bytes:200}]}}));
  await p.goto(process.env.CLEANER_URL||'http://127.0.0.1:8766');
  await p.evaluate(()=>I18N.ready);
  await p.locator('#filesTab').click();
  for(const lang of ['zh-CN','en']){
   await p.locator('#language').selectOption(lang);
   await p.locator('#filesCoverage').click();
   await p.locator('#coverageRows summary').first().click();
   assert.match(await p.locator('#coverageRows').innerText(),lang==='en'?/Database maintenance/:/数据库维护/);
   await p.locator('#coverageOnly').check();
   await p.locator('#coverageRows button').click();
   assert.match(await p.locator('#coverageRows').innerText(),/file-100/);
   await p.locator('#coverageSearch').fill('file-100');
   await p.waitForFunction(()=>document.querySelector('#coverageRows').innerText.includes('file-100'));
   assert.equal(await p.locator('#coverageRows details').count(),1);
   for(const width of [1360,390]){
    await p.setViewportSize({width,height:800});
    assert.ok(await p.evaluate(()=>['coverageDialog','coverageRows'].every(id=>{
     const node=document.getElementById(id);return node.scrollWidth<=node.clientWidth+1;
    })));
   }
   await p.locator('#coverageClose').click();
  }
  await p.locator('#openDatabases').click();
  await p.locator('#dbTable input').waitFor();
  assert.equal(await p.locator('#dbTable input').isChecked(),false);
  assert.match(await p.locator('#dbTable').innerText(),/Desktop preferences/);
  assert.deepEqual(errors,[]);
  console.log('PASS: directory coverage, unknown file pagination, small screens, optional databases and localization');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
