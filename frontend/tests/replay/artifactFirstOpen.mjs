// Replay the same new page in a tab opened before deployment and a fresh tab.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
import { browser, openPage } from '../unit/support/chatHarness.mjs';

const [dir, previous] = process.argv.slice(2);
try {
  for (const name of ['current', 'old']) {
    const context = await browser.newContext({viewport:{width:800,height:320}, reducedMotion:'reduce'});
    const {page, consoleErrors} = await openPage(context);
    if (name === 'old') {
      const src = fs.readFileSync(previous + '/artifactIframe.ts', 'utf8');
      const js = ts.transpileModule(src, {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
      await page.addScriptTag({content:'window.exports={};(function(){' + js + '})();'});
      await page.route('**/artifact-globals.js*', route=>route.fulfill({
        path:previous + '/artifact-globals.js', headers:{'Access-Control-Allow-Origin':'*'}
      }));
    }
    const payload = JSON.parse(fs.readFileSync(dir + '/' + name + '.json','utf8'));
    await page.evaluate(({payload, name})=>{
      document.body.style.margin='0';
      const frame=document.createElement('iframe');
      frame.sandbox='allow-scripts';
      frame.style.cssText='border:0;width:100vw;height:100vh;display:block';
      const runtime=name==='old'?{version:11}:{version:11,ui_version:1};
      frame.srcdoc=exports.buildArtifactIframeHtml({code:payload.code, reactBuild:'development',
        data:{runtime,visualizations:[]},precompiled:{js:payload.compiled_js,key:payload.compiled_js_key}});
      document.body.replaceChildren(frame);
    },{payload,name});
    await page.waitForFunction(()=>window.__msgs.some(m=>/^ARTIFACT_(READY|ERROR)/.test(m)),null,{timeout:10000});
    const errors=await page.evaluate(()=>window.__msgs.filter(m=>m.startsWith('ARTIFACT_ERROR')));
    await page.screenshot({path:dir+'/'+name+'.png'});
    console.log(name, errors[0] || 'ready');
    assert.deepEqual(errors,[]);
    assert.ok((await page.frames()[1].locator('#root').innerText()).includes('$42,600'));
    assert.deepEqual(consoleErrors,[]);
    await context.close();
  }
} finally { await browser.close(); }
