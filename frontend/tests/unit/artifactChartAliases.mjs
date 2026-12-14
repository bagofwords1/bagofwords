// Real Chromium: chart names from other libraries draw, and charts read the
// fields they were not given from their data. A model on a small context
// profile wrote <BarChart viz={sales}/> ("BarChart is not defined") and
// <UI.Panel viz={v}/> with nothing inside (an empty card). Now:
//   BarChart over years -> TrendChart (bars), BarChart over names -> RankChart,
//   LineChart/AreaChart -> TrendChart, PieChart -> RankChart (ring),
//   TrendChart/RankChart without fields -> first date/label column vs first number,
//   UI.Panel given only viz -> that chart, or its table when it has no number.
// A chart named with a field the data lacks still shows its error.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
import {chromium} from 'playwright';
import {CHROME_PATH} from './support/chromium.mjs';
const root=new URL('../../',import.meta.url);
const compile=f=>ts.transpileModule(fs.readFileSync(new URL(f,root),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
const iframeJs=compile('utils/artifactIframe.ts');
const YEARS='1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d', COUNTRIES='2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e', NAMES='3c4d5e6f-7a8b-4c9d-8e0f-2a3b4c5d6e7f';
const years=[{year:2021,total_sales:449.46},{year:2022,total_sales:481.45},{year:2023,total_sales:469.58},{year:2024,total_sales:477.53}];
const countries=[{BillingCountry:'USA',TotalRevenue:523.06},{BillingCountry:'Canada',TotalRevenue:303.96},{BillingCountry:'France',TotalRevenue:195.1}];
const names=[{name:'Ada',team:'North'},{name:'Lin',team:'South'}];
const app=`<script type="text/babel">
function App() {
  const y = vizById("${YEARS}"), c = vizById("${COUNTRIES}"), n = vizById("${NAMES}");
  return (
    <UI.Dashboard title="Aliases">
      <div id="bar-years"><BarChart viz={y} /></div>
      <div id="bar-countries"><BarChart viz={c} /></div>
      <div id="line"><LineChart viz={y} /></div>
      <div id="pie"><PieChart viz={c} /></div>
      <div id="rank-bare"><RankChart viz={c} /></div>
      <div id="trend-bare"><TrendChart viz={y} /></div>
      <div id="bar-xy"><BarChart viz={c} x="BillingCountry" y="TotalRevenue" /></div>
      <div id="wrong"><RankChart viz={c} label="region" value="TotalRevenue" /></div>
      <div id="panel-chart"><UI.Panel title="By country" viz={c} /></div>
      <div id="panel-table"><UI.Panel title="People" viz={n}></UI.Panel></div>
      <div id="panel-cond"><UI.Panel title="Hidden" viz={c}>{false && <RankChart viz={c} />}</UI.Panel></div>
    </UI.Dashboard>
  );
}
ReactDOM.createRoot(document.getElementById('root')).render(<App />);
</script>`;
const viz=(id,title,rows)=>({id,title,rows,columns:Object.keys(rows[0]).map(field=>({field}))});
const browser=await chromium.launch({headless:true, executablePath:CHROME_PATH});
try{
 const page=await browser.newPage({viewport:{width:900,height:2400}});
 const pageErrors=[];
 await page.route('**/*',async route=>{
  const u=new URL(route.request().url());
  if(u.pathname.startsWith('/libs/')){const file=new URL('public'+u.pathname,root);if(fs.existsSync(file))return route.fulfill({path:file.pathname})}
  return route.fulfill({status:200,body:'<html><body></body></html>',contentType:'text/html'});
 });
 await page.goto('http://artifact-review.test/');
 await page.addScriptTag({content:'window.exports={};'+iframeJs});
 await page.evaluate(({code,vizs})=>{
  const html=exports.buildArtifactIframeHtml({code,data:{runtime:{version:11,ui_version:1},visualizations:vizs}});
  const f=document.createElement('iframe');f.style.width='900px';f.style.height='2380px';f.style.border='0';f.srcdoc=html;document.body.appendChild(f);
 },{code:app,vizs:[viz(YEARS,'Sales per year',years),viz(COUNTRIES,'Revenue by country',countries),viz(NAMES,'People',names)]});
 const frame=page.frames().find(f=>f.parentFrame());
 frame.page().on('pageerror',e=>pageErrors.push(String(e)));
 await frame.waitForFunction(()=>document.querySelectorAll('[data-bow-chart]').length>=9,null,{timeout:30000});
 await frame.waitForTimeout(800);
 const dom=await frame.evaluate(()=>{
  const at=id=>document.getElementById(id);
  const kind=id=>at(id)?.querySelector('[data-bow-chart]')?.getAttribute('data-bow-chart')||null;
  const warn=id=>at(id)?.querySelector('[data-bow-chart-warning],[role=alert]')?.textContent||null;
  const ids=['bar-years','bar-countries','line','pie','rank-bare','trend-bare','bar-xy','wrong','panel-chart','panel-table','panel-cond'];
  return Object.fromEntries(ids.map(id=>[id,{kind:kind(id),warn:warn(id),canvas:!!at(id)?.querySelector('canvas,svg'),
    text:(at(id)?.innerText||'').slice(0,200)}]));
 });
 assert.deepEqual(pageErrors,[],'no page errors');
 assert.equal(dom['bar-years'].kind,'trend','BarChart over years draws as TrendChart');
 assert.equal(dom['bar-countries'].kind,'rank','BarChart over names draws as RankChart');
 assert.equal(dom['line'].kind,'trend'); assert.equal(dom['pie'].kind,'rank');
 for(const id of ['bar-years','bar-countries','line','pie','rank-bare','trend-bare','bar-xy','panel-chart'])
  assert.equal(dom[id].warn,null,`${id} draws without an error: ${dom[id].warn}`);
 for(const id of ['bar-years','line','trend-bare'])
  assert.ok(dom[id].canvas,`${id} draws a chart`);
 for(const id of ['bar-countries','rank-bare','panel-chart'])
  assert.ok(dom[id].canvas || /USA/.test(dom[id].text),`${id} draws the countries`);
 assert.equal(dom['panel-chart'].kind,'rank','a Panel given only viz draws its chart');
 assert.equal(dom['panel-table'].kind,null,'data without a number is not charted');
 assert.match(dom['panel-table'].text,/Ada/,'a Panel given only viz of text data shows its table');
 assert.equal(dom['panel-cond'].kind,null,'a child that renders nothing keeps the card empty');
 assert.ok(!/USA/.test(dom['panel-cond'].text),'no chart drawn for a hidden child: '+dom['panel-cond'].text);
 assert.match(dom['wrong'].warn||'',/no field named region/,'a wrong field still errors');
 console.log('PASS: chart aliases draw, charts read missing fields, an empty Panel draws its data');
}finally{await browser.close()}
