// A saved dashboard can pass a scalar directly even after the query becomes a list.
import assert from 'node:assert/strict';
import {browser, openPage} from './support/chatHarness.mjs';

const code = `<script type="text/babel">
function App() {
  const p = useParams()
  const selected = p.values.region
  return <main style={{padding:32}}>
    <h1 style={{fontSize:24,marginBottom:16}}>Regional sales</h1>
    <FilterSelect label="Region" options={['East','West','North']} selected={selected}
      onChange={values => p.setParam('region', values)}/>
  </main>
}
ReactDOM.createRoot(document.getElementById('root')).render(<App/>)
</script>`;
try {
  const recording = process.env.BOW_FILTER_VIDEO;
  const context = await browser.newContext({viewport:{width:520,height:360},
    ...(recording ? {recordVideo:{dir:recording,size:{width:520,height:360}}} : {})});
  const {page} = await openPage(context);
  await page.evaluate(async code => {
    window.changes = [];
    window.addEventListener('message', e => {
      if (e.data?.type === 'ARTIFACT_SET_PARAMS') window.changes.push(e.data.changes.region);
    });
    const frame = document.createElement('iframe');
    frame.sandbox = 'allow-scripts';
    frame.style.cssText = 'width:100%;height:340px;border:none';
    const opts = {code, data:{
      runtime:{version:11,ui_version:1}, visualizations:[],
      params:{declarations:[{name:'region',type:'list'}],values:{region:'East'}},
    }};
    const inlineLibs = {};
    await Promise.all(exports.inlineableArtifactLibs(opts).map(async url => {
      inlineLibs[url] = await (await fetch(url)).text();
    }));
    frame.srcdoc = exports.buildArtifactIframeHtml({...opts, inlineLibs});
    document.body.appendChild(frame);
  },code);
  await page.waitForFunction(()=>window.__msgs.some(m=>/^ARTIFACT_(READY|ERROR)/.test(m)),null,{timeout:10000});
  const errors = await page.evaluate(()=>window.__msgs.filter(m=>m.startsWith('ARTIFACT_ERROR')));
  const capture = process.env.BOW_FILTER_CAPTURE;
  if (capture) await page.screenshot({path:capture+'.png'});
  assert.deepEqual(errors,[]);
  const frame = page.frames()[1];
  if (recording) await page.waitForTimeout(450);
  await frame.getByRole('button',{name:'Region: East'}).click({timeout:3000});
  assert.ok(await frame.getByRole('checkbox',{name:'East'}).isChecked());
  if (recording) await page.waitForTimeout(450);
  await frame.getByRole('checkbox',{name:'West'}).click();
  await page.waitForFunction(()=>window.changes.length===1,null,{timeout:3000});
  if (capture) await page.screenshot({path:capture+'-multi.png'});
  if (recording) await page.waitForTimeout(450);
  await frame.getByText('Clear all',{exact:true}).click();
  await page.waitForFunction(()=>window.changes.length===2,null,{timeout:3000});
  assert.deepEqual(await page.evaluate(()=>window.changes),[['East','West'],[]]);
  assert.deepEqual(await page.evaluate(()=>window.__msgs.filter(m=>m.startsWith('ARTIFACT_ERROR'))),[]);
  if (recording) await page.waitForTimeout(450);
  await context.close();
} finally { await browser.close(); }
