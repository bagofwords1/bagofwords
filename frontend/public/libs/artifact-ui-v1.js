// Versioned components for new pages. Loaded after artifact-globals in a fresh iframe.
// CSS stays inside the kit. Shared charts, controls and provenance retain their own APIs.
(function () {
  'use strict';
  const h = React.createElement;
  const Defaults = React.createContext({});
  const Edition = React.createContext(null);
  const Design = React.createContext('default');
  const gap = n => ({xs:4,sm:8,md:16,lg:24,xl:32}[n] ?? (n > 0 && n <= 6 ? n*4 : n));
  const sheet = document.createElement('style');
  sheet.textContent = `
    :where(.bui-dashboard) {
      --ui-gap: 20px;
      --ui-pad: 22px;
      --ui-radius: var(--bow-radius-lg);
      --ui-rule: 1px solid var(--bow-line);
      container: dashboard / inline-size;
      max-width: 1440px;
      margin-inline: auto;
      padding: clamp(16px, 3vw, 44px);
      color: var(--bow-ink);
      font: 400 14px/1.5 var(--bow-font-body);
      overflow-wrap: anywhere;
      font-variant-numeric: tabular-nums;
    }
    :where(.bui-dashboard[data-design=compact]) { --ui-gap:14px; --ui-pad:16px; }
    :where(.bui-body) { container: panel / inline-size; }
    :where(.bui-stack,.bui-content) { display:flex; flex-direction:column; gap:var(--ui-gap); }
    :where(.bui-header) { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; }
    :where(.bui-header > *) { min-width:0; max-width:100%; }
    :where(.bui-eyebrow) {
      font:600 11px/1.5 var(--bow-font-body); text-transform:uppercase;
      letter-spacing:.13em; color:var(--bow-accent); margin-block-end:5px;
    }
    h1:where(.bui-title) { font:600 clamp(26px,3.4cqi,42px)/1.16 var(--bow-font-display); letter-spacing:-.035em; text-wrap:balance; }
    :where(.bui-subtitle) { margin-block-start:5px; color:var(--bow-ink-2); font-size:14px; }
    :where(.bui-grid) { display:grid; gap:var(--ui-gap) var(--ui-gutter,var(--ui-gap)); grid-template-columns:var(--ui-cols); }
    :where(.bui-grid > *,.bui-stack > *) { min-width:0; }
    :where(.bui-panel,.bui-metrics) {
      position:relative; background:var(--bow-surface); border:var(--ui-rule);
      border-radius:var(--ui-radius); padding:var(--ui-pad); box-shadow:var(--bow-shadow-card);
    }
    :where(.bui-panel) { display:flex; flex-direction:column; gap:16px; }
    h2:where(.bui-panel-title) { font:600 16px/1.35 var(--bow-font-body); letter-spacing:-.02em; }
    :where(.bui-panel .bui-subtitle) { font-size:12px; margin-block-start:3px; }
    :where(.bui-body) { min-width:0; margin-block:auto; }
    :where(.bui-metrics) {
      display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,var(--ui-min,180px)),1fr));
      padding:0; row-gap:1px; overflow:visible;
    }
    :where(.bui-metric) { position:relative; padding:var(--ui-pad); min-width:0; container:metric / inline-size; }
    :where(.bui-metric + .bui-metric)::before {
      content:''; position:absolute; inset-block:var(--ui-pad); inset-inline-start:0; border-inline-start:var(--ui-rule);
    }
    :where(.bui-label) { color:var(--bow-ink-2); font-size:13px; font-weight:500; }
    :where(.bui-value) {
      font:600 clamp(24px,13cqi,38px)/1.18 var(--bow-font-numeric);
      font-variant-numeric:tabular-nums; letter-spacing:-.04em;
      margin-block-start:6px; unicode-bidi:isolate; max-width:100%;
    }
    :where(.bui-number) { display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between; }
    :where(.bui-spark) { width:30%; min-width:54px; color:var(--bow-accent); }
    :where(.bui-note) { display:flex; align-items:center; gap:8px; margin-block-start:6px; font-size:12px; color:var(--bow-ink-2); }
    :where(.bui-info) { display:flex; align-items:center; gap:6px; }
    :where(.bui-dashboard[data-design=editorial]) h1:where(.bui-title) { font-size:clamp(30px,4.4cqi,54px); font-weight:500; }
    :where(.bui-dashboard[data-design=editorial]) h2:where(.bui-panel-title) { font:500 21px/1.3 var(--bow-font-display); }
    :where(.bui-dashboard[data-design=editorial] .bui-metrics) {
      border-radius:0; border-inline:0; border-block-start:2px solid var(--bow-ink);
      background:transparent; box-shadow:none;
    }
    :where(.bui-dashboard[data-design=editorial] .bui-metric:first-child .bui-value) { color:var(--bow-accent); }
    :where(.bui-dashboard[data-design=editorial] .bui-grid) { column-gap:var(--ui-gutter,36px); }
    :where(.bui-panel:has(.bui-body > [data-bow-chart])) { gap:22px; }
    :where(.bui-dashboard[data-design=compact] .bui-label) {
      font:500 12px/1.4 var(--bow-font-mono); text-transform:uppercase; letter-spacing:.05em;
    }
    :where(.bui-dashboard[data-design=compact] .bui-metrics) { background:none; border:none; box-shadow:none; gap:var(--ui-gap); }
    :where(.bui-dashboard[data-design=compact] .bui-metric) {
      border:var(--ui-rule); background:var(--bow-surface); border-radius:var(--ui-radius);
    }
    :where(.bui-dashboard[data-design=compact] .bui-metric)::before { display:none; }
    :where(.bui-metrics[data-variant=plain],.bui-metrics[data-variant=plain] > .bui-metric) {
      border:none; border-radius:0; background:none; box-shadow:none;
    }
    :where(.bui-panel[data-variant=plain],.bui-panel[data-variant=rule]) {
      padding:0; background:none; border:0; box-shadow:none; border-radius:0;
    }
    :where(.bui-panel[data-variant=rule]) { padding-block-start:16px; border-block-start:var(--ui-rule); }
    @container panel (width < 480px) {
      :where(.bui-grid) { grid-template-columns:minmax(0,1fr); }
    }
    @container dashboard (width < 680px) {
      :where(.bui-grid) { grid-template-columns: minmax(0,1fr); }
      :where(.bui-metrics) { grid-template-columns:1fr; }
      :where(.bui-metric,.bui-panel[data-variant=card]) { padding:16px; }
      :where(.bui-metric + .bui-metric)::before {
        inset-block:0 auto; inset-inline:16px; border-inline:0; border-block-start:var(--ui-rule);
      }
      :where(.bui-value) { font-size:26px; }
    }
    @container metric (width < 180px) { :where(.bui-spark) { width:100%; } }
    :where(.bui-edition) { width:100%; box-sizing:border-box; --ui-gap:26px; --ui-pad:24px; }
    :where(.bui-edition .bui-content > .bui-header) {
      padding-block:8px 20px; border-block-end:var(--ui-rule);
    }
    :where(.bui-edition .bui-content > .bui-header .bui-info) { font:500 12px var(--bow-font-mono); color:var(--bow-ink-2); }
    :where(.bui-edition .bui-title):is(h1) { font-size:clamp(32px,4.8cqi,64px); }
    :where(.bui-edition[data-design=editorial] .bui-content > .bui-header) {
      border-block:4px solid currentColor; border-block-end:3px double currentColor; padding-block:18px;
    }
    @container dashboard (width >= 680px) {
      :where(.bui-edition[data-design=editorial] .bui-grid > .bui-panel + .bui-panel[data-variant=plain]) {
        border-inline-start:var(--ui-rule); padding-inline-start:var(--ui-gap);
      }
    }
    :where(.bui-edition[data-design=compact] .bui-eyebrow) { color:var(--bow-ink-2); display:flex;align-items:center;gap:8px; }
    :where(.bui-edition[data-design=compact] .bui-eyebrow)::before { content:""; width:20px;height:10px;transform:skew(-22deg);background:repeating-linear-gradient(90deg,var(--bow-accent) 0 4px,transparent 4px 7px); }
    :where(.bui-edition .bui-header:has(.bui-art)) {
      position:relative; isolation:isolate; padding:32px 4% 62px; border:none; border-radius:var(--ui-radius);
    }
    :where(.bui-edition .bui-header:has(.bui-peaks)) {
      --bow-ink:#30233e; --bow-ink-2:#433650; --bow-accent:#603b72; color:var(--bow-ink);
      padding-block:30px 86px;
    }
    :where(.bui-peaks) { background:linear-gradient(var(--ui-sky,#ece2fa),var(--ui-horizon,#ffc898)); }
    :where(.bui-peaks)::after {content:"";position:absolute;inset:0;background:linear-gradient(90deg,#eee3fa99,transparent 70%);}
    @container dashboard (width < 580px) {
      :where(.bui-peaks)::after {background:linear-gradient(#eee3fa 5%,#eee3faba 50%,transparent 90%);}
    }
    :where(.bui-art,.bui-art > svg) { position:absolute;inset:0;width:100%;height:100%;z-index:-1;pointer-events:none;overflow:hidden;border-radius:inherit; }
    :where(.bui-support > .bui-metrics) { background:none;box-shadow:none;border:none;gap:18px;grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr)); }
    :where(.bui-support .bui-metrics > .bui-metric) { background:none;box-shadow:none;border:none;padding:0; }
    :where(.bui-feature .bui-support .bui-value) {color:var(--bow-ink);}
    :where(.bui-track) { display:block;background:var(--bow-surface-2);height:7px;border-radius:5px;overflow:hidden; }
    :where(.bui-track > i) {display:block;height:100%;background:var(--bow-accent);border-radius:inherit;}
    :where(.bui-cell) { display:inline-grid;align-items:center;grid-template-columns:auto clamp(28px,11cqi,120px);gap:12px; }
    :where(.bui-item) { display:grid;grid-template-columns:1fr auto;gap:9px 16px;align-items:center;text-align:start;padding-block:11px;width:100%; }
    :where(.bui-item .bui-track) {grid-column:1/-1;height:9px;}
    :where(.bui-item > b) {font:600 15px var(--bow-font-numeric);}
    :where(.bui-feature) { display:flex;flex-direction:column;gap:20px; }
    :where(.bui-feature > .bui-metric,.bui-support > .bui-metric) { padding:0; background:none;border:0; }
    :where(.bui-feature > .bui-metric .bui-value) { font-size:clamp(28px,10cqi,72px);letter-spacing:-.055em;line-height:1.1; }
    :where([data-design=editorial] .bui-feature > .bui-metric .bui-value) { font-family:var(--bow-font-display);font-weight:500; }
    :where(.bui-support) { display:flex;gap:24px;flex-wrap:wrap;border-block-start:var(--ui-rule);padding-block-start:18px; }
    :where(.bui-support > *) { flex:1 1 120px; }
    :where(.bui-support .bui-metric)::before { display:none; }
    :where(.bui-support .bui-value) { font-size:clamp(20px,11cqi,30px); }
    :where(.bui-mark) { display:inline-flex; align-items:center; color:var(--bow-accent); margin-inline-end:.15em; }
    :where(.bui-edition .bui-content > .bui-goal:has(+ .bui-grid)) {
      --bow-ink-2:var(--bow-bg); --bow-surface-2:color-mix(in srgb,var(--bow-bg) 22%,transparent);
      --ui-meter:var(--bow-bg); background:var(--bow-ink); color:var(--bow-bg);
    }
    :where(.bui-edition .bui-content > .bui-goal:has(+ .bui-grid) .bui-value) { font-size:clamp(30px,5vw,50px); }
    :where(.bui-goal) { container:goal / inline-size; gap:14px; }
    :where(.bui-goal-values) { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 8px; }
    :where(.bui-goal-values .bui-value) { margin:0; font-size:clamp(20px,10cqi,32px); }
    :where(.bui-goal-track) { display:grid; grid-template-columns:1fr auto; align-items:center; gap:14px; font:500 14px var(--bow-font-numeric); }
    :where(.bui-goal .bui-track) { height:10px; }
    :where(.bui-steps) { display:grid; gap:12px; list-style:none; padding:0; margin:0; container:steps / inline-size; }
    :where(.bui-step) { display:grid; grid-template-columns:24% 1fr auto; align-items:center; gap:16px; }
    :where(.bui-step strong) { min-width:7ch; text-align:end; font:600 15px var(--bow-font-numeric); }
    :where(.bui-step-bar) { background:var(--bow-surface-2); height:40px; border-radius:6px; overflow:hidden; }
    :where(.bui-step-bar i) { display:block; height:100%; border-radius:inherit; }
    @container steps (width < 420px) {
      :where(.bui-step) { grid-template-columns:1fr auto; gap:6px; }
      :where(.bui-step-bar) { grid-row:2;grid-column:1/-1;height:14px; }
    }
    :where(.bui-matrix) { max-width:100%; overflow:auto; }
    table:where(.bui-matrix table) { width:100%; border-collapse:separate; border-spacing:4px; font-variant-numeric:tabular-nums; }
    :where(.bui-matrix th,.bui-matrix td) { padding:10px 12px; text-align:center; white-space:nowrap; border-radius:5px; }
    :where(.bui-matrix th) { font-weight:500; color:var(--bow-ink-2); }
    :where(.bui-matrix th:first-child) { position:sticky; inset-inline-start:0; background:var(--bow-surface); text-align:start; }
    :where(.bui-edition[data-design=editorial] .bui-step-bar) { border-radius:0; }
    :where(.bui-edition[data-design=compact] .bui-matrix td) { padding:6px 10px; border-radius:2px; }
    /* Named compositions are opt-in. Boolean edition pages keep the original kit. */
    :where(.bui-dashboard[data-edition=journal]) { --ui-gap:28px; --ui-radius:0px; }
    :where([data-edition=journal] .bui-content > .bui-header) { border-block-start:5px solid var(--bow-accent); }
    :where([data-edition=journal] .bui-entry > span) { font-size:15px; }
    :where([data-edition=journal] .bui-band) { height:12px; border-radius:0; }
    :where([data-edition=journal] .bui-support) { border-block-start:3px double var(--bow-line-2); }
    :where([data-edition=journal] .bui-feature > .bui-metric .bui-value) { font-size:clamp(34px,11cqi,74px); }
    :where([data-edition=matrix] .bui-content > .bui-header .bui-info) { font-size:16px;color:var(--bow-accent); }
    :where([data-edition=matrix] .bui-matrix td) { padding-block:13px; font:500 14px var(--bow-font-numeric); }
    :where([data-edition=matrix] .bui-matrix th) { font-size:13px; }
    :where([data-edition=matrix] .bui-matrix) { --ui-heat:var(--bow-chart-1); }
    :where([data-edition=catalog] .bui-content > .bui-header) { border-block-end:2px solid var(--bow-accent); }
    :where([data-edition=catalog] .bui-metrics) { background:var(--bow-surface-2); border:none; box-shadow:none; }
    :where([data-edition=catalog] .bui-cell .bui-track) { height:8px; }
    :where([data-edition=scorecard] .bui-goal) { --ui-radius:16px; }
    :where([data-edition=scorecard] .bui-goal .bui-info) { font-size:15px; font-weight:600; }
    :where([data-edition=scorecard] .bui-content > .bui-goal) { --ui-meter:var(--bow-chart-2); }
    :where([data-edition=scorecard] .bui-goal .bui-track) { height:12px; }
    :where([data-edition=journey] .bui-step-bar) { height:34px;border-radius:3px; }
    :where([data-edition=journey] .bui-step) { font-weight:500; }
    :where([data-edition=journey] .bui-content > .bui-metrics) {
      box-shadow:none; border:0; background:var(--bow-surface-2); border-radius:16px;
    }
    :where([data-edition=journey] .bui-metrics .bui-metric:first-child .bui-value) { color:var(--bow-accent); }
    :where([data-edition=monitor]) { --ui-gap:16px; --ui-radius:10px; }
    :where([data-edition] .bui-grid > .bui-panel[data-variant=plain]) { align-self:start; }
    :where([data-edition=monitor] .bui-content > .bui-header .bui-eyebrow) {
      background:var(--bow-surface-2); padding:8px 12px; border-inline-start:3px solid var(--bow-accent);
      text-transform:none; font-size:14px; letter-spacing:normal; color:var(--bow-ink);
    }
    :where([data-edition=monitor] .bui-eyebrow)::before { display:none; }
    :where([data-edition=monitor] .bui-item:first-child) { font-weight:700; }
    :where([data-edition=focus] .bui-feature > .bui-metric .bui-note) { font-size:15px;max-width:62ch; }
    :where([data-edition=display]) { max-width:none; padding:clamp(16px,2.4vw,64px); --ui-gap:2vw; }
    :where([data-edition=display] .bui-item) { font-size:clamp(17px,2cqi,32px); padding-block:9px; }
    :where([data-edition=display] .bui-item > b) { font-size:inherit; }
    :where([data-edition=display] .bui-entry) { font-size:clamp(16px,1.7vw,28px); }
    :where([data-edition=display] .bui-label) { font-size:clamp(15px,1.6vw,28px); }
    :where([data-edition] .bui-support > .flex) { flex-wrap:wrap; }
    :where([data-edition] .bui-support > .flex > .bui-metric) { flex:1 1 140px; padding:0; }
    :where([data-edition=display] .bui-feature > .bui-metric .bui-value) { font-size:clamp(32px,11cqi,120px); color:var(--bow-accent); }
    :where([data-edition=display] .bui-support) { gap:12px;padding-block-start:12px; }
    @container steps (width < 420px) {
      :where([data-edition=journey] .bui-step-bar) { height:14px; }
    }
    :where(.bui-mix) { display:grid;gap:14px; }
    :where(.bui-band) { display:flex;gap:2px;height:22px;border-radius:4px;overflow:hidden; }
    :where(.bui-ring) { width:min(144px,100%);aspect-ratio:1;border-radius:50%;margin:auto;mask:radial-gradient(closest-side,transparent 70%,black 71%); }
    :where(.bui-entry) { display:grid;grid-template-columns:10px minmax(4em,1fr) auto 5ch;align-items:center;gap:10px;text-align:start; font-size:14px; padding-block:13px;border-block-end:var(--ui-rule); }
    @container panel (width < 230px) {
      :where(.bui-entry) { grid-template-columns:9px 1fr auto;gap:3px 8px; }
      :where(.bui-entry > span) { grid-column:2 / -1; }
      :where(.bui-entry > b) { grid-column:2; }
    }
    :where(.bui-entry > i) { width:9px;height:9px;border-radius:2px; }
    :where(.bui-entry > b) { font:600 14px var(--bow-font-numeric); }
    :where(.bui-entry > small) { color:var(--bow-ink-2);font-size:12px;text-align:end; }

  `;
  document.head.appendChild(sheet);

  function useProps(name, props) {
    const base = React.useContext(Defaults)[name] || {};
    return {...base, ...props, style:{...base.style,...props.style},
      classNames:{...base.classNames,...props.classNames}, styles:{...base.styles,...props.styles}};
  }
  function part(p, key, cls, style) {
    return {
      className: [cls, p.classNames?.[key], key === 'root' && p.className].filter(Boolean).join(' '),
      style: {...style, ...p.styles?.[key], ...(key === 'root' && p.style)}
    };
  }
  function info(p) {
    return p.viz && h(window.InfoPopover, {viz:p.viz, rows:p.rows, calc:p.calc});
  }
  function Peaks() {
    return h('svg',{viewBox:'0 0 900 230',preserveAspectRatio:'xMidYMid slice'},
      h('circle',{cx:695,cy:92,r:52,fill:'var(--ui-sun,#fff4ce)'}),
      h('path',{fill:'var(--ui-ridge-1,#c79aae)',d:'M0 155L180 200 368 145 420 158 515 95 578 132 640 107 760 160 900 74V230H0Z'}),
      h('path',{fill:'var(--ui-ridge-2,#916e9e)',d:'M0 135L245 210 490 147 557 164 645 121 690 140 803 78 900 155V230H0Z'}),
      h('path',{fill:'var(--ui-ridge-3,#614878)',d:'M0 165L142 196 270 182 490 213 551 178 605 166 770 196 900 120V230H0Z'}),
      h('path',{fill:'var(--ui-ridge-4,#392d53)',d:'M0 181L110 192 310 230 545 214 632 191 724 182 900 137V230H0Z'}));
  }
  function heading(p, page) {
    if (!(p.title || p.eyebrow || p.subtitle || p.actions || p.viz)) return null;
    // A small, explicitly sized SVG is an inline mark. Background art
    // (viewBox or responsive sizing) can still fill the entire masthead.
    const svg = page && p.artwork?.type === 'svg' && p.artwork.props;
    const mark = svg && !svg.viewBox && +svg.width > 0 && +svg.width <= 80 && +svg.height > 0 && +svg.height <= 80;
    return h('header', part(p,'header','bui-header'),
      page && !mark && p.artwork && h('div',{...part(p,'artwork',p.artwork === 'peaks' ? 'bui-art bui-peaks' : 'bui-art'),'aria-hidden':true},
        p.artwork === 'peaks' ? h(Peaks) : p.artwork),
      h('div',null,
        p.eyebrow && h('div',part(p,'eyebrow','bui-eyebrow'),p.eyebrow),
        p.title && h(page ? 'h1' : 'h2',part(p,'title',page ? 'bui-title' : 'bui-panel-title'),mark && h('span',{...part(p,'mark','bui-mark'),'aria-hidden':true},p.artwork),p.title),
        p.subtitle && h('div',part(p,'subtitle','bui-subtitle'),p.subtitle)),
      // The organization's logo, on a page that carries its branding and
      // whose author placed none (window.__bowAutoLogo, artifact-globals.js).
      h('div',part(p,'actions','bui-info'),page && window.__bowAutoLogo && window.__bowAutoLogo(),p.actions ?? (page && p.edition && p.period),info(p)));
  }
  function Dashboard(p) {
    const theme = window.useTheme();
    const variant = p.variant || ({ledger:'editorial',atelier:'editorial',signal:'compact',graphite:'compact'}[theme.name] || 'default');
    // An unwrapped trend and ranking are the default two-column report.
    // An explicit Grid, Stack or custom wrapper always controls its own layout.
    const children = p.edition ? React.Children.toArray(p.children) : [];
    const paired = !p.layout && children.length === 2 && children[0]?.type === Feature &&
      children[1]?.type === Panel && children[1].props.children?.type === window.RankChart;
    return h(Edition.Provider,{value:p.edition},h(Design.Provider,{value:variant},h(Defaults.Provider,{value:p.components || {}},
      h('main',{...part(p,'root',p.edition ? 'bui-dashboard bui-edition' : 'bui-dashboard'),'data-design':variant,
        'data-edition':typeof p.edition === 'string' ? p.edition : undefined,dir:p.dir,lang:p.lang},
        h('div',part(p,'body','bui-content'),heading(p,true),paired || p.layout === 'split' ? h(Split,{ratio:p.ratio},p.children) : p.children)))));
  }
  function Grid(props) {
    const p = useProps('Grid',props);
    const cols = String(p.cols ?? 2);
    // A ratio is shorthand for fractional tracks. Other CSS track lists pass through.
    const tracks = /^\d+(:\d+)+$/.test(cols) ? cols.split(':').map(n => 'minmax(0,'+n+'fr)').join(' ')
      : /^\d+$/.test(cols) ? 'repeat('+cols+',minmax(0,1fr))' : cols;
    const auto = 'repeat(auto-fit,minmax(min(100%,'+length(p.min)+'),1fr))';
    return h('div',part(p,'root','bui-grid',{'--ui-cols':p.min ? auto : tracks,
      '--ui-gutter':p.gap != null ? length(gap(p.gap)) : undefined, rowGap:gap(p.gap)}),p.children);
  }
  function length(n) { return typeof n === 'number' ? n+'px' : n; }
  function Stack(props) {
    const p = useProps('Stack',props);
    return h('div',part(p,'root','bui-stack',{gap:gap(p.gap)}),p.children);
  }
  function Panel(props) {
    const p = useProps('Panel',props);
    const design = React.useContext(Design);
    const variant = p.variant || (design === 'editorial' ? 'plain' : 'card');
    // Given data and no children at all, the card draws the data itself. A
    // child that renders nothing ({cond && <Chart/>}) keeps the card empty.
    const empty = p.children === undefined;
    const body = empty && p.viz && window.__bowAutoChart ? window.__bowAutoChart(p.viz) : p.children;
    return h('section',{...part(p,'root','bui-panel'),'data-variant':variant,'data-bow-viz-host':p.viz?.id},
      heading(p,false),h('div',part(p,'body','bui-body'),body));
  }
  function MetricGroup(props) {
    const p = useProps('MetricGroup',props);
    const defaults = React.useContext(Defaults);
    const flat = defaults.Panel?.variant === 'plain' && !p.variant;
    return h('div',{...part(p,'root','bui-metrics',{'--ui-min':length(p.min)}),
      'data-variant':flat ? 'plain' : p.variant},p.children);
  }
  function Metric(props) {
    const p = useProps('Metric',props);
    const spark = Array.isArray(p.spark) ? p.spark.filter(v => v != null && Number.isFinite(+v)) : [];
    return h('div',{...part(p,'root','bui-metric'),'data-bow-kpi':'1','data-bow-viz-host':p.viz?.id},
      h('div',part(p,'label','bui-label bui-info'),p.label ?? p.title,info(p)),
      h('div',part(p,'body','bui-number'),
        h('div',{...part(p,'value','bui-value',{color:['positive','warning','negative','accent'].includes(p.tone) ? 'var(--bow-'+p.tone+')' : undefined}),'data-bow-num':''},p.value ?? '—'),
        spark.length > 1 && h('div',part(p,'spark','bui-spark'),h(window.Sparkline,{data:spark,height:30}))),
      (p.delta != null || p.subtitle || p.children) && h('div',part(p,'note','bui-note'),
        p.delta != null && h(window.Delta,{value:p.delta,pct:true,label:p.deltaLabel,invert:p.invertDelta}),
        p.subtitle,p.children));
  }
  function track(value,max,color) {
    return h('span',{className:'bui-track','aria-hidden':true},
      h('i',{style:{width:(max ? 100*value/max : 0)+'%',background:color}}));
  }
  // Keep selection by key across sorting and data refresh. Closing the drawer
  // preserves the table query and page.
  function Explorer(props) {
    const p = useProps('Explorer',props);
    const [id,select] = React.useState(null);
    const rows = p.rows ?? p.viz?.rows ?? [];
    const key = p.rowKey || 'id';
    const record = id == null ? null : rows.find(row => row[key] === id);
    React.useEffect(() => { if (!record && id != null) select(null); }, [record,id]);
    const cols = p.columns ?? p.viz?.columns ?? [];
    const max = p.barField && rows.reduce((n,r)=>Math.max(n,Number(r[p.barField]) || 0),0);
    const cell = !p.barField ? p.renderCell : (value,row,col)=>{
      const content = p.renderCell?.(value,row,col);
      if (col.field !== p.barField || value == null || !Number.isFinite(+value) || value < 0) return content;
      const color = p.lowBelow != null && value < p.lowBelow ? 'var(--bow-negative)' : 'var(--bow-accent)';
      return h('span',{...part(p,'cell','bui-cell',{color})},content ?? value,track(value,max,color));
    };
    const detail = record && (p.detail ? p.detail(record) :
      h('dl',part(p,'detail','bui-stack'),...cols.map(col => h('div',{key:col.field},
        h('dt',{className:'bui-label'},col.headerName || col.field),
        h('dd',null,cell?.(record[col.field],record,col) ?? String(record[col.field] ?? '—'))))));
    return h(Panel,p,
      h(window.DataTable,{searchable:true,...p.tableProps,viz:p.viz,rows,columns:cols,
        rowKey:key,renderCell:cell,onRowClick:row => { select(row[key]); p.onRowClick?.(row); }}),
      h(window.Drawer,{...p.drawerProps,open:!!record,onClose:()=>select(null),
        title:record ? String(record[p.titleField || key]) : ''},detail));
  }
  function Feature(props) {
    const p = useProps('Feature',props);
    return h(Panel,{...(p.variant && {variant:p.variant}), ...part(p,'root',null)},
      h('div',{...part(p,'body','bui-feature'),'data-bow-viz-host':p.viz?.id},
        h(Metric,{...p,className:null,style:null,children:null}),
        React.Children.map(p.children,child => child?.type === window.TrendChart
          ? React.cloneElement(child,{presentation:child.props.presentation || 'feature'}) : child),
        p.stats && h('div',part(p,'stats','bui-support'),p.stats)));
  }

  // Render only complete, nonnegative distributions. The chart builder owns
  // grouping, sorting, unit formatting, missing data and click payloads.
  function Mix({built,props,lang}) {
    const theme = window.useTheme();
    const option = built.option;
    const entries = option.series[0].data;
    if (props.presentation === 'list') {
      const max = Math.max(...entries.map(d=>d.value));
      return h('div',null,entries.map((d,i)=>h(props.onClick?'button':'div',{
        key:i,className:'bui-item',
        ...(props.onClick && {type:'button',onClick:()=>props.onClick(built.click({dataIndex:i}))})},
        h('span',null,option.yAxis.data[i]),h('b',null,option.tooltip.valueFormatter(d.value)),
        track(d.value,max,d.itemStyle.color))));
    }
    const total = entries.reduce((sum,d)=>sum+d.value,0);
    const percent = new Intl.NumberFormat(lang,{style:'percent',maximumFractionDigits:1});
    let offset = 0;
    const rows = entries.map((d,i)=>{
      const name = option.yAxis.data[i];
      const color = props.colors?.[name] || theme.colors.chart?.[i % theme.colors.chart.length] || theme.colors.accent;
      const share = d.value/total;
      const from = offset;
      offset += share*100;
      return {color,name,share,stop:color+' '+from+'% '+offset+'%',value:option.tooltip.valueFormatter(d.value)};
    });
    const ring = props.presentation === 'ring';
    return h('div',{className:'bui-mix'},
      ring ? h('div',{className:'bui-ring','aria-hidden':true,style:{background:'conic-gradient('+rows.map(r=>r.stop).join(',')+')'}})
        : h('div',{className:'bui-band','aria-hidden':true},rows.map((r,i)=>r.share>0 && h('div',{key:i,style:{flex:r.share*100,background:r.color}}))),
      h('div',null,rows.map((r,i)=>h(props.onClick?'button':'div',{
        key:i,className:'bui-entry',style:{width:'100%'},
        ...(props.onClick && {type:'button',onClick:()=>props.onClick(built.click({dataIndex:i}))})},
        h('i',{style:{background:r.color}}),h('span',null,r.name),h('b',null,r.value),h('small',null,percent.format(r.share))))));
  }

  function Split(props) {
    const p = useProps('Split',props);
    return h(Grid,{...p,cols:p.ratio ?? p.cols ?? '5:3'});
  }

  const finite = n => (typeof n === 'number' || (typeof n === 'string' && n.trim() !== '')) && Number.isFinite(+n);
  function Progress(props) {
    const p = useProps('Progress',props);
    const ratio = finite(p.value) && finite(p.target) && +p.target > 0 ? p.value/p.target : null;
    const format = p.format || (n=>window.fmt(n,{compact:false}));
    const color = p.color || (ratio >= 1 ? 'var(--ui-meter,var(--bow-positive))' : 'var(--ui-meter,var(--bow-accent))');
    return h('section',{...part(p,'root','bui-panel bui-goal'),'data-invalid':(!finite(p.value)||!finite(p.target)) ? '' : undefined,'data-bow-viz-host':p.viz?.id},
      h('div',part(p,'label','bui-info'),p.label,info(p)),
      h('div',part(p,'body','bui-goal-values'),
        h('strong',part(p,'value','bui-value'),finite(p.value) ? format(+p.value) : '—'),
        h('span',part(p,'target','bui-label'),'/ ',finite(p.target) ? format(+p.target) : '—')),
      ratio != null && h('div',part(p,'meter','bui-goal-track'),
        track(Math.min(1,Math.max(0,ratio)),1,color),
        h('b',part(p,'ratio',null,{color}),new Intl.NumberFormat(p.lang,{style:'percent',maximumFractionDigits:1}).format(ratio))),
      p.children);
  }

  function Steps(props) {
    const p = useProps('Steps',props);
    const rows = p.rows ?? p.viz?.rows ?? [];
    const scope = React.useContext(Edition);
    const max = rows.reduce((n,r)=>Math.max(n,finite(r[p.value]) ? +r[p.value] : 0),0);
    const format = p.format || (n=>window.fmt(n,{compact:false}));
    return h('ol',part(p,'root','bui-steps'),rows.map((r,i)=>{
      const v = r[p.value];
      const color = p.colors?.[i] || p.color || (scope === 'journey'
        ? 'color-mix(in srgb,var(--bow-accent),var(--bow-ink) '+Math.round(50*i/Math.max(1,rows.length-1))+'%)'
        : 'var(--bow-accent)');
      return h('li',{key:i,...part(p,'row','bui-step')},
        h('span',part(p,'label',null),r[p.label]),
        h('div',part(p,'bar','bui-step-bar'),finite(v) && v >= 0 &&
          h('i',{style:{width:(max ? 100*v/max : 0)+'%',background:color}})),
        h('strong',part(p,'value',null),finite(v) ? format(+v) : '—'));
    }));
  }

  // A wide matrix keeps its row headers in view when scrolled. Color is
  // redundant with text. Missing observations stay blank and zero is visible.
  function Matrix(props) {
    const p = useProps('Matrix',props);
    const rows = p.rows ?? p.viz?.rows ?? [];
    const fields = p.fields ?? Object.keys(rows[0] || {}).filter(f=>f!==p.label);
    const lo = p.min ?? 0, hi = p.max ?? 1;
    const format = p.format || String;
    return h('div',part(p,'root','bui-matrix'),
      h('table',part(p,'table',null),
        h('thead',null,h('tr',null,[p.label,...fields].map(f=>
          h('th',{key:f,scope:'col',...part(p,'header',null)},p.labels?.[f] ?? f)))),
        h('tbody',null,rows.map((r,i)=>h('tr',{key:i},
          h('th',{scope:'row',...part(p,'label',null)},r[p.label]),
          fields.map(f=>{
            const n = r[f];
            const t = hi>lo ? Math.min(1,Math.max(0,(+n-lo)/(hi-lo))) : 0;
            const background = finite(n) ? 'color-mix(in srgb, '+(p.color || 'var(--ui-heat,var(--bow-accent))')+' '+(6+38*t)+'%, var(--bow-surface))' : undefined;
            return h('td',{key:f,...part(p,'cell',null,{background})},finite(n) ? format(+n,r,f) : (p.empty ?? ''));
          }))))));
  }

  // Called only by preview. Keep these advisory and skip contrast judgments
  // when a gradient, overlay, transparency or image makes the ground uncertain.
  function layoutNotes(root=document) {
    const notes = new Set();
    const luminosity = rgb => rgb.map(x=>x/255).map(x=>x<=.04045 ? x/12.92 : ((x+.055)/1.055)**2.4)
      .reduce((sum,x,i)=>sum+x*[.2126,.7152,.0722][i],0);
    const rgb = color => /^rgb\(\d+, \d+, \d+\)$/.test(color) ? color.match(/\d+/g).map(Number) : null;
    for (const el of root.querySelectorAll('.bui-edition :is(.bui-panel,.bui-matrix,.bui-label,.bui-title,.bui-value,.bui-metrics)')) {
      if (!el.getClientRects().length) continue;
      if (el.matches('.bui-matrix') && el.scrollWidth>el.clientWidth+20 && el.clientWidth<innerWidth*.72 && innerWidth>=760)
        notes.add('matrix');
      if (el.matches('.bui-goal[data-invalid]')) notes.add('goal');
      if (el.matches('.bui-panel')) {
        const body = el.querySelector(':scope > .bui-body');
        if (body && el.clientHeight>350 && body.clientHeight<el.clientHeight*.32) notes.add('space');
      }
      if (el.matches('.bui-metrics') && el.children.length>=6 &&
          new Set(Array.from(el.querySelectorAll('.bui-value'),v=>getComputedStyle(v).fontSize)).size===1) notes.add('hierarchy');
      if (!el.matches('.bui-value,.bui-title,.bui-label') || !el.textContent.trim() || el.closest('.bui-header:has(.bui-art)')) continue;
      const style = getComputedStyle(el), ink = rgb(style.color);
      if (!ink) continue;
      for (let parent=el; parent; parent=parent.parentElement) {
        const s = getComputedStyle(parent);
        if (s.backgroundImage!=='none' || s.opacity!=='1') break;
        if (s.backgroundColor==='rgba(0, 0, 0, 0)') continue;
        const bg = rgb(s.backgroundColor);
        if (bg) {
          const a = luminosity(ink)+.05, b = luminosity(bg)+.05;
          if (Math.max(a/b,b/a)<3) notes.add('contrast');
        }
        break;
      }
    }
    return [...notes];
  }
  // Calendar comparisons operate on one observation per month. Do not
  // assume that adjacent records are consecutive, sorted or unique.
  function change(current, previous) {
    if (!finite(current) || !finite(previous) || +previous <= 0) return null;
    const ratio = (+current - +previous) / +previous;
    return Number.isFinite(ratio) ? ratio : null;
  }

  function monthChange(rows, dateField='month', measure='value') {
    const amounts = new Map();
    let month = null;
    for (const row of rows || []) {
      const match = /^(\d{4})-(0[1-9]|1[0-2])(?:-\d{2}(?:T.*)?)?$/.exec(String(row?.[dateField]));
      if (!match) continue;
      const key = match[1]+'-'+match[2];
      if (month === null || key > month) month = key;
      const n = row[measure];
      amounts.set(key, !amounts.has(key) && finite(n) ? +n : null);
    }
    let previousMonth = null;
    if (month) {
      const [year,m] = month.split('-').map(Number);
      previousMonth = String(m===1 ? year-1 : year).padStart(4,'0')+'-'+String(m===1 ? 12 : m-1).padStart(2,'0');
    }
    const current = amounts.get(month) ?? null;
    const previous = amounts.get(previousMonth) ?? null;
    return {month, previousMonth, current, previous, delta:change(current,previous)};
  }

  window.UI = Object.freeze({change, monthChange, layoutNotes, Split, Progress, Matrix, Steps, Feature, Mix, Dashboard, Grid, Stack, Panel, MetricGroup, Metric, Explorer});
})();
