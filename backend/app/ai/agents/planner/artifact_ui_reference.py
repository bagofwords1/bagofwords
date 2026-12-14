"""Stable v1 contract and one optional example selected locally per request."""

import re

from app.services.artifact_ui import new_pages_use_ui

UI_REFERENCE = """
For new pages prefer UI v1. Preserve design, code and version on edits.
Never use UI.* on an unversioned page unless explicitly upgrading on rebuild.
FilterSelect takes selected as an array. Use single for scalar queries and submit the first value or null.
For list queries submit every selected value, or null when cleared. Test edits with a saved selection.
Keep JSX concise. Use direct literal UUIDs in vizById. Every chart needs viz. One setTheme(name, overrides?) before App.
<script type="text/babel">
setTheme("<chosen theme>")
function App(){
  const data=useArtifactData(), v=vizById("<actual uuid>")
  if(!data || !v) return <LoadingSpinner/>
  return <UI.Dashboard edition title="Overview">{/* views */}</UI.Dashboard>
}
ReactDOM.createRoot(document.getElementById('root')).render(<App/>)
</script>
UI.Dashboard(title,eyebrow,actions,artwork,variant="editorial|compact|default")
adapts to theme. Optional layout="split" ratio="5:3" for two children.
UI.Grid(cols={2} or cols="2:1",gap), UI.Stack(gap), UI.Panel(title,viz,variant="plain|card").
A Panel draws only its title and children: viz tags the card and draws nothing, so put the chart
inside: <UI.Panel title="Top artists" viz={v}><RankChart viz={v} label="artist" value="revenue"/></UI.Panel>.
UI.Feature(label,value,viz,calc,stats) wraps TrendChart. Supporting metrics go
in stats={<>...</>}. Avoid duplicate KPI strips. UI.MetricGroup wraps UI.Metric
(label,value,viz,calc,spark,delta,deltaLabel). Compare like periods only.
RankChart presentation="list" for comparisons, "mix" or "ring" only for complete
additive shares. Use fmt(n,{compact:false}) for totals and decimals:2 for prices.
Use UI.Explorer for search, UI.Matrix for heatmaps, UI.Steps for funnels,
UI.Progress for goals. UI.change(current,previous) returns fractional growth or null.
UI.monthChange(rows,dateField,measure) compares the latest calendar month with its
immediate predecessor, including year rollover. Never skip gaps or turn nulls into zeros. All allow custom JSX, style, className, styles and
classNames by part. Dashboard components={{Panel:{variant:"plain"}}} sets defaults.
""".strip()

# Only the selected fragment goes to the model. Never interpolate user data.
_EXAMPLES = {
    "brief": """Lead with the closing period and a short factual takeaway. Show the annual total and final quarter if complete. One Feature with TrendChart. Avoid forecasts and filler. Keep it to one page.""",
    "display": """For a distant screen, use <UI.Dashboard edition="display" layout="split" title="..."> with plain Feature and Panel. One large total, compact TrendChart height={240}, RankChart presentation="list". Limit detail. No scrolling, controls or duplicate stats.""",
    "cohort": """Compare cohorts at equal age (e.g. latest observed W4 vs earliest W4, in percentage points). Full width. Keep future values null.
<UI.Dashboard edition title="Retention" actions={<strong>Latest W1 {fmt(latest.W1,{ratio:true})}</strong>}>
 <UI.Panel title="Weekly cohorts" viz={v}><UI.Matrix viz={v} label="cohort"
 fields={Object.keys(v.rows[0]).filter(k=>k!=="cohort")} format={n=>fmt(n,{ratio:true,decimals:0})}/></UI.Panel>
</UI.Dashboard>""",
    "funnel": '''<UI.Panel title="Conversion" viz={v}><UI.Steps viz={v} label="stage" value="visitors" /></UI.Panel>
Preserve journey order. Name the largest adjacent loss, count and rate in plain language. No extra chart.''',
    "goals": """Use this complete layout. Progress computes and displays percentages. Always pass numeric value AND target. No additional table, cards or charts.
const usd=n=>fmt(n,{currency:true,compact:false})
return <UI.Dashboard edition title="Bookings">
 <UI.Progress label="Overall" viz={v} value={totalActual} target={totalTarget} format={usd}/>
 <UI.Grid min={245}>{v.rows.map(r=><UI.Progress key={r.region} label={r.region}
 viz={v} value={r.actual} target={r.target} format={usd}/>)}</UI.Grid>
</UI.Dashboard>""",
    "target": '''<UI.Feature label="Spend" value={fmt(total,{currency:true,compact:false})} viz={v}>
 <TrendChart viz={v} x="month" y="spend" unit="USD" kind="area" reference={budget} referenceLabel="Budget"/>
</UI.Feature>
List ALL months above the supplied threshold. TrendChart draws the line for you. No raw EChart. For a breakdown use layout="split" with sibling
<UI.Panel title="Channels" viz={b}><RankChart viz={b} label="channel" value="spend" unit="USD" presentation="ring"/></UI.Panel>''',
    "inventory": '''Use ONLY MetricGroup followed by Explorer in Dashboard. No extra grid, ranking or Feature.
<UI.Explorer viz={v} rowKey="name" barField="stock" lowBelow={10}
 columns={[{field:"name"},{field:"stock"},{field:"price"}]}
 renderCell={(x,r,c)=>c.field==="price"?fmt(x,{currency:true}):null}/>
Explorer owns search, selection and drawer. No other state, Drawer or onRowClick. UI.Drawer does not exist. Choose a unique key. Only use a threshold if requested.''',
    "illustrated": '''<UI.Dashboard edition artwork="peaks" title={<><svg width="36" height="26" style={{display:"inline"}}><polygon points="0,26 13,3 21,15 26,9 36,26" fill="currentColor"/></svg> Sales</>}>
 <UI.Feature label="Sales" value={usd(total)} viz={v}><TrendChart viz={v} x="month" y="sales" unit="USD" kind="area"/></UI.Feature>
</UI.Dashboard>
Keep artwork="peaks" for mountains. Define usd using compact:false. Artwork also accepts custom SVG.''',
    "sparse": """Use this calculation exactly, adapting fields. Do not filter or sort away missing months.
const c=UI.monthChange(v.rows,"month","revenue")
<UI.Feature viz={v} label={c.month} value={fmt(c.current,{currency:true,compact:false})}
 delta={c.delta} deltaLabel={c.previousMonth}
 subtitle={c.delta==null ? "No comparable previous month" : undefined}>
 <TrendChart viz={v} x="month" y="revenue" unit="USD" kind="line"/>
</UI.Feature>
If delta is null, state why. Never substitute an earlier month.""",
    "operations": '''For triage lead with the highest escalation count, name the team and distinguish backlog. Label the full-period total accurately.
<UI.Dashboard edition layout="split" title="Operations">
 <UI.Feature label="Volume" viz={v} value={fmt(total,{compact:false})} stats={<><UI.Metric label="Open" value={open} viz={b}/><UI.Metric label="Escalations" value={escalations} viz={b}/></>}>
  <TrendChart viz={v} x="month" y="tickets" unit="count" kind="bar"/>
 </UI.Feature>
 <UI.Panel title="Escalations" viz={b}><RankChart viz={b} label="team" value="escalated" unit="count" presentation="list"/></UI.Panel>
</UI.Dashboard>''',
    "dark": '''<UI.Dashboard edition layout="split" title="Revenue">
<UI.Feature label="Revenue" viz={v} value={fmt(total,{currency:true,compact:false})} variant="plain">
 <TrendChart viz={v} x="month" y="sales" kind="area" unit="USD"/>
</UI.Feature>
<UI.Panel title="Markets" viz={b} variant="plain"><RankChart viz={b} label="market" value="sales" unit="USD" presentation="ring"/></UI.Panel>
</UI.Dashboard>''',
    "analysis": '''Use this structure, no Stack or MetricGroup. Omit split and Panel for a single trend.
<UI.Dashboard edition layout="split" title="Sales review">
<UI.Feature label="Sales" value={fmt(total,{currency:true,compact:false})} viz={v}
 stats={<><UI.Metric label="Orders" value={fmt(orders,{compact:false})} viz={v}/><UI.Metric label="Average order" value={fmt(aov,{currency:true,decimals:2})} viz={v}/></>}>
 <TrendChart viz={v} x="month" y="sales" kind="area" unit="USD" height={280}/>
</UI.Feature>
<UI.Panel title="Market share" viz={b}><RankChart viz={b} label="market" value="sales" unit="USD" presentation="mix"/></UI.Panel>
</UI.Dashboard>''',
}
# Intent takes precedence over a broad sector label. The second pass sees
# only schema keys and types, including whether a temporal dimension exists.
_RULES = (
    ("display", r"wallboard|office tv|across the room|big screen|kiosk|pantalla grande|מסך גדול"),
    ("illustrated", r"mountains?|montaña|הרים"),
    ("inventory", r"inventor(?:y|io)|catalog(?:ue)?|stock levels?|stock on hand|מלאי"),
    ("cohort", r"cohorts?|retention|sticking around|heat ?map|cohortes?|מפת חום"),
    ("funnel", r"funnels?|checkout|losing .*shoppers|drop[- ]?off|embudo|משפך"),
    ("sparse", r"(?:data|monthly|time series) gaps?|missing (?:data|months|values)|sparse|month[- ]over[- ]month|(?:grow|growth|change|compare|vs) (?:to |from )?last month|(?:crecimiento|cambio) del mes pasado"),
    ("target", r"budget|(?:target|reference|goal) line|marketing money|presupuesto|תקציב"),
    ("goals", r"targets?|goals?|attainment|bookings|on track|objetivos?|יעדים"),
    ("operations", r"operations|tickets?|queues?|support|standup|soporte|תפעול"),
    ("brief", r"investors?|one[- ]pager|year[- ]end|annual report|inversores|משקיעים"),
    ("target", r"spend(?:ing)?"),
    ("analysis", r"revenue|sales|finance|ventas|ingresos|מכירות|הכנסות"),
)
# Theme and layout are independent. A named customer theme overrides the
# palette without changing the task, chart choice or data grain.
_DIRECTIONS = {
    "analysis": ("ledger", "journal"), "brief": ("ledger", "journal"),
    "display": ("nocturne", "display"), "cohort": ("nocturne", "matrix"),
    "inventory": ("meadow", "catalog"), "target": ("atelier", "journal"),
    "operations": ("signal", "monitor"), "goals": ("slate", "scorecard"),
    "sparse": ("graphite", "focus"), "funnel": ("sunset", "journey"),
    "illustrated": ("atelier", "journal"), "dark": ("graphite", "focus"),
}


def page_example(request: str, profiles=()) -> str:
    """Select local design guidance without a model call or row inspection."""
    ask = request or ""
    columns = [c for profile in profiles for c in (profile.get("columns") or []) if isinstance(c, dict)]
    fields = {str(c.get("field") or "").lower() for c in columns}
    text = " ".join(sorted(fields)).replace("_", " ")
    def match(pattern, value):
        return re.search(rf"\b(?:{pattern})\b", value, re.I)
    key = next((name for name, pattern in _RULES if match(pattern, ask)), None)
    if not key:
        if "stage" in fields and len(fields) > 1:
            key = "funnel"
        else:
            key = next((name for name, pattern in _RULES if match(pattern, text)), None)
    dark = match("dark|oscuro|כהה", ask)
    if dark and key in (None, "analysis"):
        key = "dark"
    if not key:
        return ""
    theme, edition = _DIRECTIONS[key]
    chosen = match("ledger|nocturne|meadow|atelier|signal|slate|graphite|sunset", ask)
    if chosen:
        theme = chosen.group().lower()
    mode = ',{mode:"dark"}' if dark or (not chosen and key in ("display", "cohort") and not match("light|white", ask)) else ""
    example = _EXAMPLES[key]
    if key == "analysis" and columns and not (
        match("date|month|year|day|week|time|quarter|period", text) or
        any(re.search("date|time", str(c.get("dtype")), re.I) for c in columns)
    ):
        example = "Use a ranked comparison for categories. No time dimension is declared."
    elif key == "analysis" and len(profiles) == 1:
        example = "Use a single full-width Feature with a TrendChart. Avoid an extra ranking."
    example = example.replace("<UI.Dashboard edition ", f'<UI.Dashboard edition="{edition}" ')
    return (
        f'\nNew page defaults: setTheme("{theme}"{mode}) and <UI.Dashboard edition="{edition}">. '
        "User styling and instructions take priority. Adapt fields and titles, omit unrequested views, define variables.\n"
        + example
    )


def planner_example(planner_input) -> str:
    active = getattr(planner_input, "active_artifact", None)
    if active:
        return UI_REFERENCE if active.get("ui_version") == 1 else ""
    if not new_pages_use_ui():
        return ""
    ask = planner_input.user_message or ""
    if not re.search(r"\b(?:dashboard|report|artifact|explorer|tablero|informe|דשבורד|דוח|one[- ]pager|wallboard|office tv|standup)\b", ask, re.I):
        return ""
    return UI_REFERENCE + "\n" + page_example(ask)
