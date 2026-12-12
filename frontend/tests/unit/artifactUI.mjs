// Real srcdoc, vendored libraries and opaque-origin sandbox. No backend or network.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {browser, openPage} from './support/chatHarness.mjs';

const [folder, phase, out] = process.argv.slice(2);
const recording = process.env.BOW_UI_VIDEO;
const context = await browser.newContext({
  ...(recording ? {recordVideo:{dir:recording,size:{width:960,height:760}}} : {}), viewport: {width:960, height:760}, reducedMotion:'reduce' });
const {page, consoleErrors} = await openPage(context);
const load = (file) => JSON.parse(fs.readFileSync(folder + '/' + file, 'utf8'));

async function mount(code, runtime, visualizations = [], width = 960) {
  consoleErrors.length = 0;
  await page.setViewportSize({width, height:760});
  await page.evaluate(({code, runtime, visualizations}) => {
    document.body.style.margin = '0';
    const f = document.createElement('iframe');
    f.sandbox = 'allow-scripts';
    f.style.cssText = 'display:block;border:0;width:100vw;height:760px';
    f.srcdoc = exports.buildArtifactIframeHtml({code, data: {runtime, visualizations}, fixtureMode:true});
    document.body.replaceChildren(f);
  }, {code, runtime, visualizations});
  const frame = page.frames()[1];
  await frame.waitForFunction(() => !!window.useArtifactData, null, {timeout:10000});
  return frame;
}

async function capture(frame, name) {
  await frame.waitForFunction(() => document.querySelector('#root').innerText.trim().length > 16, null, {timeout:6000});
  await frame.evaluate(() => document.fonts.ready);
  // Allow chart entrance animations to finish before the evidence snapshot.
  await frame.evaluate(() => {
    for (const node of document.querySelectorAll('[_echarts_instance_]')) {
      const chart = window.echarts?.getInstanceByDom(node);
      if (!chart) continue;
      for (const shape of chart.getZr().storage.getDisplayList()) shape.stopAnimation(null, true);
      chart.getZr().refreshImmediately();
    }
  });
  await page.waitForTimeout(1200);
  if (out) await page.screenshot({path:out + '/' + name + '.png'});
  console.log(name, await frame.evaluate(() => [document.body.scrollWidth, document.body.scrollHeight, document.querySelectorAll('canvas').length, document.body.innerText.slice(0,85)]), consoleErrors.slice(0,2));
}

try {
  if (folder) {
    const files = fs.readdirSync(folder).filter(f => f.endsWith('-' + phase + '.json') && f.includes(process.env.BOW_UI_CASE || ''));
    assert.ok(files.length, 'No captured outputs to replay');
    for (const file of files) {
      const [,scenario] = file.split('-');
      const runtime = phase.startsWith('before') ? {version:11} : {version:11, ui_version:1};
      const frame = await mount(load(file).code, runtime, load(scenario + '.json'));
      const report = {file, status:'render', widths:[]};
      try {
        await capture(frame, file.slice(0,-5));
        if (process.env.BOW_UI_REPORT) {
          Object.assign(report,await frame.evaluate(()=>({
            text:document.querySelector('#root').innerText, theme:window.bowTheme?.name,
            height:document.body.scrollHeight, width:document.documentElement.scrollWidth
          })));
          assert.equal(report.width,960);
          report.widths.push(960);
        }
        if (runtime.ui_version) {
          const notes = await frame.evaluate(()=>window.UI.layoutNotes());
          report.advisories = notes;
          if (notes.length) console.log('Layout advisory',file,notes);
        }
        assert.equal(await frame.locator('[data-bow-chart-warning]').count(),0);
        assert.deepEqual(consoleErrors,[]);
        if (phase.endsWith('edit')) assert.match(await frame.locator('#root').innerText(), /Annual review/);
        if (phase === 'after' && scenario === 'products') {
          report.status = 'interaction';
          // A custom FilterSearch and an inline detail pane are valid too.
          const search = frame.locator('input:visible:not([type=checkbox]):not([type=radio])').first();
          if (recording) await page.waitForTimeout(500);
          await search.fill('oak',{timeout:3000});
          if (recording) await page.waitForTimeout(800);
          await frame.getByText('Ash chair').first().waitFor({state:'hidden',timeout:3000});
          await frame.getByText('Oak desk').first().click({timeout:3000});
          const clear = frame.getByRole('button',{name:/clear selection/i});
          const dialog = frame.getByRole('dialog');
          await dialog.or(clear).first().waitFor({timeout:3000});
          const detail = await dialog.isVisible() ? dialog : frame.locator('.bui-panel').filter({has:clear});
          assert.match(await detail.innerText(),/749/);
          if (recording) await page.waitForTimeout(1600);
          if (await dialog.isVisible()) await page.keyboard.press('Escape');
          else await clear.click();
          if (recording) await page.waitForTimeout(600);
          await detail.or(clear).first().waitFor({state:'hidden',timeout:3000});
          assert.equal(await search.inputValue(),'oak');
        }
        if (phase === 'after') {
          report.status = 'resize';
          for (const width of [400,768,1440]) {
            await page.setViewportSize({width,height:760});
            // Charts resize through ResizeObserver after the CSS grid reflows.
            await frame.waitForFunction(w=>innerWidth === w && document.documentElement.scrollWidth === w, width, {timeout:3000});
            assert.equal(await frame.evaluate(()=>document.documentElement.scrollWidth),width);
            report.widths.push(width);
            if (out && scenario === 'revenue' && width === 400) await capture(frame,file.slice(0,-5)+'-mobile');
          }
        }
        report.status = 'passed';
      } catch (e) {
        console.error(file, e.message, consoleErrors, await page.evaluate(()=>window.__msgs.slice(-2)));
        process.exitCode = 1;
      } finally {
        if (process.env.BOW_UI_REPORT) fs.appendFileSync(process.env.BOW_UI_REPORT, JSON.stringify(report)+'\n');
      }
    }
  } else {
    for (const runtime of [undefined, {version:10}, {version:11}]) {
      const frame = await mount('<script>window.UI = window.UI || {custom:true}</script>', runtime);
      assert.equal(await frame.evaluate(() => window.UI.custom), true);
      assert.equal(await frame.evaluate(() => !!document.querySelector('script[src*="artifact-ui-"]')), false);
    }
    const frame = await mount(`<script type="text/babel">
      setTheme('ledger');
      function App() {
        return <UI.Dashboard title="Review" components={{Panel:{variant:'plain'}}}>
          <UI.MetricGroup><UI.Metric label="Sales" value="$123,456,789.00" classNames={{value:'my-value'}}/>
            <UI.Metric label="Orders" value={0}/></UI.MetricGroup>
          <UI.Grid cols="2:1"><UI.Panel title="Volume"><button>Explore</button></UI.Panel>
            <UI.Panel title="Markets" variant="card">Second panel</UI.Panel></UI.Grid>
        </UI.Dashboard>
      }
      ReactDOM.createRoot(document.getElementById('root')).render(<App/>);
    </script>`, {version:11, ui_version:1});
    assert.equal(await frame.evaluate(() => typeof window.UI?.Dashboard), 'function', 'versioned dashboard kit unavailable');
    await frame.locator('button').waitFor({timeout:4000});
    assert.equal(await frame.locator('.my-value').innerText(), '$123,456,789.00');
    assert.match(await frame.locator('#root').innerText(), /\b0\b/);
    for (const width of [960,400,1440]) {
      await page.setViewportSize({width,height:760});
      await frame.waitForFunction(w => innerWidth === w, width);
      const [a,b] = await frame.locator('section').evaluateAll(nodes => nodes.map(n=>n.getBoundingClientRect().toJSON()));
      if(width === 400) assert.ok(b.top >= a.bottom);
      else assert.ok(a.top === b.top && a.width > b.width);
      assert.equal(await frame.evaluate(()=>document.documentElement.scrollWidth),width);
    }
    assert.ok(await frame.locator('h1').evaluate(n=>parseFloat(getComputedStyle(n).fontSize) > 24));
    assert.deepEqual(consoleErrors, []);
    const compositions = await mount(`<script type="text/babel">
      setTheme("ledger")
      function App(){
        const [chosen,setChosen]=React.useState("")
        const rows=[{k:"A",n:30},{k:"B",n:70}]
        const plot=(data,presentation,opts={})=><RankChart rows={data} label="k" value="n" unit="count"
          presentation={presentation} onClick={d=>setChosen(d.label)} {...opts}/>
        return <div style={{display:"flex",flexDirection:"column"}}>
          <UI.Dashboard edition title="Annual review" artwork={<svg/>}>
            <UI.Feature label="Revenue" value="$1,086,000" styles={{value:{color:"red"}}}
              stats={<UI.MetricGroup><UI.Metric label="Orders" value="8,328"/></UI.MetricGroup>}>
              <TrendChart rows={[{x:"2025-01",n:12},{x:"2025-02",n:null},{x:"2025-03",n:8}]} x="x" y="n" kind="area"/>
            </UI.Feature>
            <output>{chosen}</output>
            {plot(rows,"mix")}{plot(rows,"ring")}{plot(rows,"list")}
            {plot(rows,"mix",{top:1})}
            {plot([...rows,{k:"C",n:null}],"ring")}
            {plot([{k:"A",n:-1}],"mix")}
            {plot([{k:"A",n:0}],"ring")}
          </UI.Dashboard>
          <UI.Dashboard edition="display" title="Office TV">
            <UI.Feature label="Sales" value="$1.1M" stats={<div className="flex gap-4">
              <UI.Metric label="Latest month" value="$151,000"/>
              <UI.Metric label="Average" value="$90,500"/>
            </div>}/>
          </UI.Dashboard>
        </div>
      }
      ReactDOM.createRoot(document.getElementById("root")).render(<App/>)
    </script>`,{version:11,ui_version:1});
    await compositions.locator('.bui-ring').waitFor({timeout:5000});
    assert.ok(await compositions.locator('[data-edition=display] .bui-support .bui-value')
      .evaluateAll(nodes=>nodes.length===2 && nodes.every(n=>n.clientWidth>100 && n.clientHeight<60)));
    assert.deepEqual(await compositions.evaluate(()=>{
      const rows = Object.freeze([{m:"2026-01-01",n:"120"},{m:"2025-12",n:100}]);
      const compare = data=>UI.monthChange(data,"m","n");
      return [compare(rows),compare([rows[0],{m:"2025-11",n:100}]).delta,
        compare([...rows,rows[1]]).delta,compare([...rows,{m:"2026-02",n:null}]).delta,
        UI.change(0,10),...[null,0,-1," ",Infinity,false].map(n=>UI.change(20,n))];
    }),[{month:"2026-01",previousMonth:"2025-12",current:120,previous:100,delta:0.2},
        null,null,null,-1,null,null,null,null,null,null]);
    assert.equal(await compositions.locator('.bui-band').count(),1);
    assert.equal(await compositions.locator('.bui-ring').count(),1);
    assert.equal(await compositions.locator('.bui-item').count(),2);
    await compositions.waitForFunction(()=>document.querySelectorAll("[data-bow-chart=rank] canvas").length===4,null,{timeout:6000});
    assert.equal(await compositions.locator('[data-bow-chart=rank] canvas').count(),4);
    assert.ok(await compositions.locator('main').first().evaluate(e=>e.clientWidth>900));
    assert.equal(await compositions.locator('.bui-value').first().evaluate(e=>e.style.color),'red');
    assert.match(await compositions.locator('.bui-entry').first().innerText(),/70%/);
    await compositions.locator('.bui-entry').first().press('Enter');
    assert.equal(await compositions.locator('output').innerText(),'B');
    assert.deepEqual(consoleErrors,[]);
    console.log('PASS full-width flex layout, distributions, keyboard selection and bar fallbacks');
    const references = await mount(`<script type="text/babel">
      const series = [{x:"Jan",n:980},{x:"Feb",n:1020}];
      ReactDOM.createRoot(document.getElementById("root")).render(<div>
        {["line","area","bar"].map(kind=><TrendChart key={kind} rows={series}
          x="x" y="n" kind={kind} reference={1000}/>)}
      </div>)
    </script>`, {version:11,ui_version:1});
    await references.waitForFunction(()=>document.querySelectorAll("[_echarts_instance_]").length===3);
    assert.deepEqual(await references.evaluate(()=>Array.from(document.querySelectorAll("[_echarts_instance_]"),node=>{
      const axis = window.echarts.getInstanceByDom(node).getOption().yAxis[0];
      return [axis.min({min:980}),axis.max({max:1020}),axis.min({min:1010}),axis.max({max:990})];
    })), [[980,1020,1000,1000],[980,1020,1000,1000],[0,1020,0,1000]]);
    const revisions = await references.evaluate(()=>Array.from(document.scripts)
      .filter(s=>/artifact-(globals|ui-v1)\.js/.test(s.src)).map(s=>new URL(s.src).searchParams.get('revision')));
    assert.ok(revisions.length===2 && revisions[0] && revisions[0]===revisions[1]);
    console.log('PASS reference line bounds and paired asset revisions');
    const patterns = await mount(`<script type="text/babel">
      setTheme('signal')
      const rows=[{stage:'First',w1:0,w2:null},{stage:'Second',w1:.82,w2:.55}]
      ReactDOM.createRoot(document.getElementById('root')).render(
        <UI.Dashboard edition title="Outcomes" layout="split" ratio="3:2">
          <UI.Stack>
            <UI.Matrix label="stage" rows={rows} fields={['w1','w2']} format={n=>Math.round(n*100)+'%'}/>
            <UI.Steps label="stage" value="w1" rows={rows}/>
            <UI.Progress label="Above plan" value={120} target={100}/>
            <UI.Progress label="Zero plan" value={3} target={0}/>
          </UI.Stack>
          <UI.Stack>
            <UI.Progress label="Invalid" value="120%"/>
            <UI.Panel style={{height:500}}><span>Short</span></UI.Panel>
            <UI.Metric label="Low contrast" style={{background:'white'}} styles={{label:{color:'#ddd'}}} value={42}/>
          </UI.Stack>
        </UI.Dashboard>
      )
    </script>`,{version:11,ui_version:1});
    await patterns.locator('.bui-matrix').waitFor({timeout:4000});
    assert.deepEqual(await patterns.locator('.bui-matrix td').allTextContents(),['0%','','82%','55%']);
    assert.deepEqual(await patterns.locator('.bui-step span').allTextContents(),['First','Second']);
    assert.deepEqual(await patterns.locator('.bui-goal-track b').allTextContents(),['120%']);
    assert.equal(await patterns.locator('.bui-goal-track i').evaluate(e=>e.style.width),'100%');
    assert.deepEqual(await patterns.evaluate(()=>window.UI.layoutNotes().sort()),['contrast','goal','space']);
    assert.deepEqual(consoleErrors,[]);
    console.log('PASS null vs zero, ordered stages, over-target and zero goals, advisory layout checks');
    const records = [{id:'items',title:'Inventory',columns:[{field:'name',headerName:'Name'},{field:'stock',headerName:'Stock'}],
      rows:[{name:'Oak desk',stock:30},{name:'Ash chair',stock:9}]}];
    const explorer = await mount(`<script type="text/babel">
      setTheme("meadow")
      function App(){
        useArtifactData()
        return <UI.Dashboard title="Product explorer">
          <UI.Explorer viz={vizById("items")} rowKey="name" title="Products"/>
        </UI.Dashboard>
      }
      ReactDOM.createRoot(document.getElementById("root")).render(<App/>)
    </script>`, {version:11,ui_version:1}, records, 400);
    const input = explorer.locator('[data-testid="bow-dt-search"]');
    await input.fill('ash',{timeout:5000});
    await explorer.getByText('Oak desk').waitFor({state:'hidden',timeout:3000});
    await explorer.locator('tr[tabindex]').first().press('Enter');
    await explorer.getByRole('dialog').waitFor({timeout:3000});
    assert.match(await explorer.getByRole('dialog').innerText(),/Ash chair/);
    await page.keyboard.press('Escape');
    await explorer.getByRole('dialog').waitFor({state:'hidden',timeout:3000});
    assert.equal(await input.inputValue(),'ash');
    assert.equal(await explorer.evaluate(()=>document.documentElement.scrollWidth),400);
    assert.deepEqual(consoleErrors, []);
    const rtl = await mount(`<script type="text/babel">
      setTheme("nocturne")
      ReactDOM.createRoot(document.getElementById('root')).render(
        <UI.Dashboard dir="rtl" lang="he" title="סקירת מכירות">
          <UI.MetricGroup>
            <UI.Metric label="הכנסות" value="$123,456" spark={[2,3,1,5]}/>
            <UI.Metric label="הזמנות" value={801}/>
          </UI.MetricGroup>
          <UI.Panel title="מכירות חודשיות"><TrendChart dir="rtl" viz={null} x="date" y="orders"
            rows={[{date:"2025-01",orders:90},{date:"2025-02",orders:100},{date:"2025-03",orders:84},{date:"2025-04",orders:115}]}/></UI.Panel>
        </UI.Dashboard>)
    </script>`,{version:11,ui_version:1});
    await rtl.locator('canvas').first().waitFor({timeout:5000});
    assert.equal(await rtl.locator('main').evaluate(e=>getComputedStyle(e).direction),'rtl');
    assert.deepEqual(consoleErrors, []);
    if (out) await capture(rtl,'rtl-dark');
    console.log('PASS narrow search, keyboard detail and return, Hebrew dark mode');
    console.log('PASS legacy isolation, custom overrides, responsive layout');
  }
} finally { await context.close(); await browser.close(); }
