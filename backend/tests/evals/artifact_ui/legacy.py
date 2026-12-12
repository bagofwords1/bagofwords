"""Synthetic saved dashboards. No production records, customer text or model calls."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    source: str
    find: str
    replace: str
    rows: list[dict]
    goal: int
    runtime: dict


# Use different chart and interaction structures, including an intentionally
# incomplete series and a long table. No user-generated JavaScript is loaded.
VIEWS = (
    '<EChart option={{...base,series:[{type:"line",data:values}]}} height={240}/>',
    '<EChart option={{...base,series:[{type:"bar",data:values}]}} height={240}/>',
    '<EChart option={{animation:false,series:[{type:"pie",radius:["40%","68%"],data:points}]}} height={240}/>',
    '<EChart option={{...base,series:[{type:"line",data:values,areaStyle:{}}]}} height={240}/>',
    '<EChart option={{...base,series:[{type:"bar",data:values},{type:"line",data:values.map(()=>goal)}]}} height={240}/>',
    '<EChart option={{...base,series:[{type:"bar",data:values,markLine:{data:[{yAxis:goal}]}}]}} height={240}/>',
    '<svg viewBox="0 0 360 120">{values.map((n,i)=><rect key={i} x={30*i} y={120-n} height={n||0} width="20" fill="currentColor"/>)}</svg>',
    "<DataTable rows={filtered} columns={v.columns} viz={v}/>",
    '<table><tbody>{shown.map(r=><tr key={r.period}><td>{r.period}</td><td>{r.amount??"—"}</td></tr>)}</tbody></table>',
)

EDITS = (
    ("#236474", "#944e34"),
    ("<aside/>", '<aside>Gap <b id="gap">{total-goal}</b></aside>'),
    ('flexDirection:"column"', 'flexDirection:"column-reverse"'),
    ("<nav/>", '<nav><button id="positive" onClick={()=>setOnly(!only)}>Positive only</button></nav>'),
    ("const result=total;", "const result=total/count;"),
)


def fixture(index: int, ids: list[str]) -> Page:
    view, variant = divmod(index, len(EDITS))
    rows = [
        {
            "period": f"P{i + 1:04}",
            "amount": None if i == 3 and variant in (1, 4) else (0 if i == 0 else (i * 7 + index) % 97),
        }
        for i in range(1250 if view == 7 and variant == 3 else 12 + variant)
    ]
    goal = 41 + index
    runtime = {"runtime_version": 11} if index % 9 == 8 else {}
    code = """<script type="text/babel">
function App(){
  const data=useArtifactData();
  const viz=data.visualizations;
  const v=PRIMARY;
  const goal=SECONDARY.rows[0].goal;
  const [short,setShort]=React.useState(false);
  const [only,setOnly]=React.useState(false);
  const [detail,setDetail]=React.useState(false);
  const filtered=v.rows.filter((r,i)=>(!short||i<6)&&(!only||r.amount>0));
  const shown=filtered.slice(0,12);
  const total=filtered.reduce((s,r)=>s+(r.amount??0),0);
  const count=filtered.filter(r=>r.amount!=null).length;
  const result=total;
  const values=shown.map(r=>r.amount);
  const points=shown.map(r=>({name:r.period,value:r.amount}));
  const base={animation:false,xAxis:{type:"category",data:shown.map(r=>r.period)},yAxis:{type:"value"}};
  return <main style={{padding:18,color:"#236474",width:"100%",boxSizing:"border-box"}}>
    <style>{"main button{padding:6px 10px;border:1px solid currentColor} main section{min-width:0}"}</style>
    <h1>PERIOD REVIEW</h1>
    <button id="period" onClick={()=>setShort(!short)}>First six</button>
    <button id="details" onClick={()=>setDetail(!detail)}>Details</button>
    <nav/>
    <div id="layout" style={{display:"flex",flexDirection:"column",gap:12}}>
      <header><strong id="result">{result}</strong> / <span id="goal">{goal}</span>
      <span id="count">{filtered.length} periods</span><aside/></header>
      <section>VIEW</section>
    </div>
    {detail&&<output id="detail">{filtered[0].period}</output>}
  </main>
}
ReactDOM.createRoot(document.getElementById("root")).render(<App/>);
</script>"""
    code = code.replace("VIEW</section>", VIEWS[view] + "</section>")
    for i, marker in enumerate(("PRIMARY", "SECONDARY")):
        binding = (f'vizById("{ids[i]}")', f"viz[{i}]", f"data.visualizations[{i}]")[index % 3]
        code = code.replace(marker, binding)
    find, replace = EDITS[variant]
    return Page(code, find, replace, rows, goal, runtime)
