use std::collections::HashSet;

use cotouch_core::timeline::list_requirements;
use cotouch_core::{run_brief, LedgerSnapshot, Result, Store};
use serde_json::{json, Value};

const LANES: [&str; 4] = [
    "Frontend & Pages/Stores",
    "Contracts & Gateways (HTTP / Tauri / Actions / Proto)",
    "Backend Services & Jobs",
    "Data & Channels (Tables / XML / Cache / MQ / Auth)",
];

pub(crate) fn render_offline_dashboard_html(
    store: &Store,
    focus: Option<&str>,
    checklist: Option<&LedgerSnapshot>,
) -> Result<String> {
    let focus_clean = focus.map(str::trim).filter(|s| !s.is_empty());
    let focus_lower = focus_clean.map(str::to_ascii_lowercase);
    let focus_ids: Option<HashSet<String>> = match focus_clean {
        Some(q) => {
            let b = run_brief(store, q, None)?;
            let mut ids: HashSet<String> = b.seeds.into_iter().collect();
            ids.extend(b.coupled_hits.into_iter().map(|h| h.node_id));
            Some(ids)
        }
        None => None,
    };

    let mut nstmt = store.conn().prepare(
        "SELECT node_id, file, kind, role, name, start_line, end_line, confidence
         FROM nodes ORDER BY file ASC, start_line ASC, node_id ASC",
    )?;
    let (mut kept_ids, mut kept_files, mut nodes_json) = (HashSet::new(), HashSet::new(), vec![]);
    let raw_nodes = nstmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
            r.get::<_, i64>(5)?.max(0) as usize,
            r.get::<_, i64>(6)?.max(0) as usize,
            r.get::<_, String>(7)?,
        ))
    })?;
    for row in raw_nodes {
        let (id, file, kind, role, name, sl, el, conf) = row?;
        if focus_ids.as_ref().is_some_and(|set| !set.contains(&id)) {
            continue;
        }
        if !file.is_empty() {
            kept_files.insert(file.clone());
        }
        kept_ids.insert(id.clone());
        let lane = classify_lane(&kind, &role);
        nodes_json.push(json!({"id":id,"file":file,"kind":kind,"role":role,"name":name,"sl":sl,"el":el,"conf":conf,"lane":lane}));
    }

    let mut estmt = store.conn().prepare(
        "SELECT src_id, dst_id, relation, confidence, evidence FROM edges ORDER BY relation, src_id, dst_id",
    )?;
    let mut edges_json = Vec::new();
    let raw_edges = estmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
        ))
    })?;
    for row in raw_edges {
        let (s, d, rel, conf, ev) = row?;
        if focus_ids.is_none() || (kept_ids.contains(&s) && kept_ids.contains(&d)) {
            edges_json.push(json!({"src":s,"dst":d,"rel":rel,"conf":conf,"ev":ev}));
        }
    }

    let (chk_loaded, touched_count, raw_chk) = load_checklist_rows(store, checklist)?;
    let chk_json: Vec<Value> = raw_chk
        .into_iter()
        .filter(|(k, _, f, _, _, _, note)| {
            focus_lower.as_deref().is_none_or(|ql| {
                kept_files.contains(f)
                    || f.to_ascii_lowercase().contains(ql)
                    || k.to_ascii_lowercase().contains(ql)
                    || note.to_ascii_lowercase().contains(ql)
            })
        })
        .map(|(_, kind, file, span, sev, st, note)| {
            json!({"sev":sev,"st":st,"kind":kind,"file":file,"span":span,"note":note})
        })
        .collect();
    let high_count = chk_json
        .iter()
        .filter(|v| v["kind"] == "COUPLED_BREAK" && v["st"] == "BROKEN")
        .count();
    let med_count = chk_json
        .iter()
        .filter(|v| v["kind"] == "COUPLED_REMINDER")
        .count();

    let tl_json: Vec<Value> = list_requirements(store, None)?
        .into_iter()
        .filter(|e| {
            focus_lower.as_deref().is_none_or(|ql| {
                e.anchors
                    .iter()
                    .any(|a| kept_files.contains(&a.file) || kept_ids.contains(&a.target_id))
                    || e.req_id.to_ascii_lowercase().contains(ql)
                    || e.title.to_ascii_lowercase().contains(ql)
                    || e.rule_summary.to_ascii_lowercase().contains(ql)
            })
        })
        .map(|e| {
            let anchors: Vec<Value> = e
                .anchors
                .into_iter()
                .map(|a| {
                    let span = a
                        .start_line
                        .zip(a.end_line)
                        .map_or_else(String::new, |(s, e)| format!("L{s}-L{e}"));
                    json!({"file":a.file,"tid":a.target_id,"st":a.bind_state.to_string(),"span":span})
                })
                .collect();
            json!({"id":e.req_id,"ver":e.version,"st":e.status.to_string(),"sup":e.superseded_by,"title":e.title,"sum":e.rule_summary,"anchors":anchors})
        })
        .collect();

    let focus_lbl = focus_clean.unwrap_or("all");
    let payload = json!({
        "focus":focus_lbl,"lanes":LANES,"nodes":nodes_json,"edges":edges_json,
        "chkLoaded":chk_loaded,"touched":touched_count,"high":high_count,"med":med_count,"chk":chk_json,"tl":tl_json
    });
    let stats_html = [
        ("Nodes", nodes_json.len().to_string(), ""),
        ("Edges", edges_json.len().to_string(), ""),
        ("HIGH", high_count.to_string(), "t-hi"),
        ("MEDIUM", med_count.to_string(), "t-med"),
        ("Requirements", tl_json.len().to_string(), ""),
        ("Focus", esc_html(focus_lbl), ""),
    ]
    .into_iter()
    .map(|(k, v, c)| {
        format!("<div class=\"stat\"><span class=\"k\">{k}</span><strong class=\"{c}\">{v}</strong></div>")
    })
    .collect::<String>();
    let lanes_ssr: String = LANES
        .iter()
        .enumerate()
        .map(|(i, t)| format!("<section class=\"swimlane\" data-lane=\"{i}\"><div class=\"lane-head\"><h3 class=\"lane-title\">{}</h3><span class=\"pill-badge pill-muted\" id=\"lc-{i}\">0</span></div><div class=\"lane-cards\" id=\"lcards-{i}\"></div></section>", esc_html(t)))
        .collect();

    let data_json = esc_json_for_script(&serde_json::to_string(&payload)?);
    Ok(render_template_once(
        HTML_TEMPLATE,
        &[
            ("__STATS_HTML__", &stats_html),
            ("__LANES_SSR__", &lanes_ssr),
            ("__DATA_JSON__", &data_json),
        ],
    ))
}

fn render_template_once(tpl: &str, pairs: &[(&str, &str)]) -> String {
    let cap = tpl.len() + pairs.iter().map(|(_, v)| v.len()).sum::<usize>();
    let (mut out, mut rest) = (String::with_capacity(cap), tpl);
    while let Some((pos, key, val)) = pairs
        .iter()
        .filter_map(|(k, v)| rest.find(k).map(|p| (p, *k, *v)))
        .min_by_key(|(p, _, _)| *p)
    {
        out.push_str(&rest[..pos]);
        out.push_str(val);
        rest = &rest[pos + key.len()..];
    }
    out.push_str(rest);
    out
}

fn classify_lane(kind: &str, role: &str) -> usize {
    if matches!(
        kind,
        "table" | "mapper_xml" | "cache_key" | "lock_key" | "event_topic" | "perm_code"
    ) || matches!(role, "db_table" | "mapper_xml" | "entity" | "channel_key")
    {
        3
    } else if matches!(kind, "fe_call" | "component" | "store")
        || matches!(role, "fe_page" | "fe_component" | "fe_api" | "fe_store")
    {
        0
    } else if matches!(
        kind,
        "endpoint"
            | "tauri_cmd"
            | "server_action"
            | "type_contract"
            | "enum_type"
            | "gateway_config"
    ) || matches!(
        role,
        "controller" | "dto" | "enum_def" | "gateway" | "rpc_proto"
    ) {
        1
    } else {
        2
    }
}

type ChkTuple = (String, String, String, String, String, String, String);

fn load_checklist_rows(
    store: &Store,
    checklist: Option<&LedgerSnapshot>,
) -> Result<(bool, usize, Vec<ChkTuple>)> {
    if let Some(snap) = checklist {
        let items = snap
            .items
            .iter()
            .map(|r| {
                (
                    r.item_key.clone(),
                    r.item_kind.to_string(),
                    r.target_file.clone(),
                    r.display_span.clone(),
                    r.severity.to_string(),
                    r.status.to_string(),
                    r.context_note.clone(),
                )
            })
            .collect();
        return Ok((true, snap.touched_files.len(), items));
    }
    let mut stmt = store.conn().prepare(
        "SELECT item_key, item_kind, target_file, display_span, severity, status, context_note
         FROM task_checklist ORDER BY severity ASC, status ASC, updated_at DESC",
    )?;
    let items: Vec<ChkTuple> = stmt
        .query_map([], |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let touched = items.iter().filter(|r| r.1 == "TOUCHED_SOURCE").count();
    Ok((!items.is_empty(), touched, items))
}

pub(crate) fn esc_html(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            _ => out.push(ch),
        }
    }
    out
}

pub(crate) fn esc_json_for_script(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for ch in raw.chars() {
        match ch {
            '<' => out.push_str("\\u003c"),
            '>' => out.push_str("\\u003e"),
            '&' => out.push_str("\\u0026"),
            '\u{2028}' => out.push_str("\\u2028"),
            '\u{2029}' => out.push_str("\\u2029"),
            _ => out.push(ch),
        }
    }
    out
}

const HTML_TEMPLATE: &str = r##"<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cotouch v5 Offline Multi-Lane Graph &amp; Ledger Dashboard</title>
<style>
:root{color-scheme:dark;--bg:#0b1120;--panel:rgba(15,23,42,.82);--card:#1e293b;--line:#334155;--fg:#f8fafc;--muted:#94a3b8;--accent:#38bdf8;--hi:#ef4444;--med:#f59e0b;--ok:#22c55e;--req:#a78bfa;}
*,*::before,*::after{box-sizing:border-box;}
body{margin:0;padding:16px 20px 28px;font:13px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg);}
h1{margin:0;font-size:20px;} h2{margin:0;font-size:14px;} h3{margin:0;}
.topbar{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;margin-bottom:14px;}
.sub,.muted{color:var(--muted);font-size:12px;overflow-wrap:anywhere;word-break:break-word;}
.stats,.controls,.pill-row{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start;}
.stat{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:7px 11px;min-width:86px;display:flex;flex-direction:column;}
.stat .k{font-size:10px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);}
.t-hi{color:var(--hi);} .t-med{color:var(--med);} .controls{align-items:center;margin-bottom:14px;}
input[type=search]{flex:1 1 320px;max-width:520px;padding:8px 12px;border-radius:8px;border:1px solid var(--line);background:#0f172a;color:var(--fg);font-size:13px;}
.btn{padding:7px 12px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer;font-size:12px;}
.btn:hover{border-color:var(--accent);}
.audit-grid,.inspector-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;}
.audit-grid{margin-bottom:16px;}
.panel,.swimlane{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px;min-width:0;}
.panel-head,.lane-head{display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:8px;}
.audit-list,.lane-cards{display:flex;flex-direction:column;gap:10px;min-width:0;}
.audit-list{max-height:240px;overflow-y:auto;}
.audit-item,.node-card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:9px 11px;display:flex;flex-direction:column;gap:6px;min-width:0;overflow-wrap:anywhere;word-break:break-word;}
.pill-row{gap:6px;}
.pill-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;font-size:11px;line-height:1.35;font-weight:600;max-width:100%;overflow-wrap:anywhere;word-break:break-word;border:1px solid transparent;flex:0 1 auto;}
.pill-HIGH,.pill-BROKEN{background:rgba(239,68,68,.16);color:#fca5a5;border-color:rgba(239,68,68,.45);}
.pill-MEDIUM,.pill-REMINDED,.pill-INFERRED,.pill-SUPERSEDED{background:rgba(245,158,11,.16);color:#fcd34d;border-color:rgba(245,158,11,.45);}
.pill-OK,.pill-SYNCED,.pill-EXACT,.pill-BOUND,.pill-ACTIVE{background:rgba(34,197,94,.16);color:#86efac;border-color:rgba(34,197,94,.45);}
.pill-req{background:rgba(167,139,250,.16);color:#ddd6fe;border-color:rgba(167,139,250,.45);}
.pill-accent{background:rgba(56,189,248,.16);color:#7dd3fc;border-color:rgba(56,189,248,.45);}
.pill-muted{background:rgba(148,163,184,.14);color:#cbd5e1;border-color:rgba(148,163,184,.32);}
#graph-board{position:relative;margin-bottom:16px;}
#edge-layer{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:3;overflow:hidden;}
.edge-wire{fill:none;stroke-width:1.5;opacity:.42;pointer-events:stroke;transition:opacity .12s,stroke-width .12s;}
.edge-wire.is-active{stroke-width:2.8;opacity:.95;} .edge-wire.is-dim{opacity:.08;}
.lanes-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));column-gap:40px;row-gap:16px;position:relative;z-index:2;align-items:stretch;}
.swimlane{display:flex;flex-direction:column;gap:8px;}
.lane-head{padding-bottom:6px;border-bottom:1px solid var(--line);margin-bottom:2px;}
.lane-title{min-width:0;flex:1;font-size:12.5px;font-weight:700;overflow-wrap:anywhere;word-break:break-word;}
.node-card{width:100%;cursor:pointer;transition:border-color .12s,opacity .12s;}
.node-card:hover,.node-card.is-selected{border-color:var(--accent);}
.node-card.is-neighbor{border-color:#7dd3fc;} .node-card.is-dim{opacity:.38;}
.node-name{font-weight:600;font-size:12.5px;overflow-wrap:anywhere;word-break:break-word;}
.node-meta{font-size:11px;color:var(--muted);overflow-wrap:anywhere;word-break:break-word;}
@media (max-width:1100px){.lanes-grid{grid-template-columns:repeat(2,minmax(0,1fr));}.audit-grid,.inspector-grid{grid-template-columns:1fr;}}
@media (max-width:680px){.lanes-grid{grid-template-columns:1fr;}}
</style>
</head>
<body>
<header class="topbar">
  <div><h1>cotouch v5 Offline Cross-Layer Graph &amp; Ledger</h1><div class="sub">Zero-CDN single-file architectural swimlanes, SVG relation wires &amp; live audit cards</div></div>
  <div class="stats">__STATS_HTML__</div>
</header>
<div class="controls">
  <input type="search" id="search" aria-label="Filter nodes, files, roles or edges" placeholder="Filter nodes, files, roles, kinds or edges offline...">
  <button type="button" class="btn" id="clear-btn">Clear selection</button>
  <span class="pill-badge pill-accent" id="match-status"></span>
</div>
<section class="audit-grid">
  <div class="panel"><div class="panel-head"><h2>Live Task Checklist</h2><span class="pill-badge pill-muted" id="chk-sum"></span></div><div class="audit-list" id="chk-list"></div></div>
  <div class="panel"><div class="panel-head"><h2>Requirement Evolution Timeline</h2><span class="pill-badge pill-req" id="tl-sum"></span></div><div class="audit-list" id="tl-list"></div></div>
</section>
<main id="graph-board"><svg id="edge-layer" aria-hidden="true"></svg><div class="lanes-grid">__LANES_SSR__</div></main>
<section class="panel"><div class="panel-head"><h2>Selection &amp; Edge Inspector</h2><span class="pill-badge pill-muted" id="ins-node">Hover or click any node card</span></div><div class="inspector-grid" id="ins-body"></div></section>
<script id="cotouch-data" type="application/json">__DATA_JSON__</script>
<script>
(function(){
  "use strict";
  const D=JSON.parse(document.getElementById("cotouch-data").textContent);
  const el=(t,c,x)=>{const n=document.createElement(t);if(c)n.className=c;if(x!=null)n.textContent=String(x);return n;};
  const pill=(x,c)=>el("span","pill-badge "+(c||"pill-muted"),x);
  const board=document.getElementById("graph-board"),svg=document.getElementById("edge-layer"),ns=svg.namespaceURI;
  const searchEl=document.getElementById("search"),matchEl=document.getElementById("match-status");
  const insNode=document.getElementById("ins-node"),insBody=document.getElementById("ins-body");
  const cardMap=new Map();
  let selId=null,hovId=null,visIds=new Set(),wires=[];
  const edgeCol=r=>["CALLS_HTTP","TAURI_INVOKE","CALLS_SERVER_ACTION","CALLS_GRPC","REWRITES_ROUTE"].includes(r)?"#38bdf8":
    /TABLE|CACHE|EVENT|STORE|LOCKS_KEY/.test(r)?"#34d399":/TYPE|XML|AUTH|AOP/.test(r)?"#fbbf24":"#94a3b8";

  const chkList=document.getElementById("chk-list");
  document.getElementById("chk-sum").textContent=`touched: ${D.touched} | HIGH: ${D.high} | MEDIUM: ${D.med}`;
  if(!D.chk.length){
    const b=el("div","audit-item"),r=el("div","pill-row");
    r.appendChild(pill(D.chkLoaded?"SYNCED":"NOT RUN",D.chkLoaded?"pill-OK":"pill-muted"));
    b.appendChild(r);b.appendChild(el("div","muted",D.chkLoaded?"Clean worktree (0 uncommitted breaks)":"Pass --checklist to refresh live diff audit rows."));
    chkList.appendChild(b);
  } else D.chk.forEach(i=>{
    const b=el("div","audit-item"),r=el("div","pill-row");
    r.appendChild(pill(i.sev,"pill-"+i.sev));r.appendChild(pill(i.st,"pill-"+i.st));r.appendChild(pill(i.kind));
    b.appendChild(r);b.appendChild(el("div","node-name",i.file+(i.span?" "+i.span:"")));
    if(i.note)b.appendChild(el("div","muted",i.note));chkList.appendChild(b);
  });

  const tlList=document.getElementById("tl-list");
  document.getElementById("tl-sum").textContent=`${D.tl.length} events`;
  if(!D.tl.length){const b=el("div","audit-item");b.appendChild(el("div","muted","No requirement timeline entries recorded for this scope."));tlList.appendChild(b);}
  else D.tl.forEach(i=>{
    const b=el("div","audit-item"),r=el("div","pill-row");
    r.appendChild(pill(`${i.id}@v${i.ver}`,"pill-req"));r.appendChild(pill(i.st,"pill-"+i.st));
    if(i.sup)r.appendChild(pill("-> "+i.sup));
    b.appendChild(r);b.appendChild(el("div","node-name",i.title));b.appendChild(el("div","muted",i.sum));
    if(i.anchors.length){const ar=el("div","pill-row");i.anchors.forEach(a=>ar.appendChild(pill(`${a.file}${a.span?" "+a.span:""} (${a.st})`)));b.appendChild(ar);}
    tlList.appendChild(b);
  });

  D.nodes.forEach(n=>{
    const c=el("article","node-card"),r=el("div","pill-row");
    c.dataset.id=n.id;r.appendChild(pill(n.kind,"pill-accent"));r.appendChild(pill(n.role));r.appendChild(pill(n.conf,"pill-"+n.conf));
    c.appendChild(r);c.appendChild(el("div","node-name",n.name));
    c.appendChild(el("div","node-meta",n.file?`${n.file}:L${n.sl}-L${n.el}`:"unresolved placeholder"));
    c.addEventListener("mouseenter",()=>{hovId=n.id;highlight();});
    c.addEventListener("mouseleave",()=>{hovId=null;highlight();});
    c.addEventListener("click",()=>{selId=selId===n.id?null:n.id;highlight();});
    document.getElementById("lcards-"+n.lane).appendChild(c);cardMap.set(n.id,c);
  });

  function highlight(){
    const act=hovId||selId,nb=new Set();
    while(insBody.firstChild)insBody.removeChild(insBody.firstChild);
    if(act&&visIds.has(act)){
      nb.add(act);
      wires.forEach(p=>{const hit=p.dataset.src===act||p.dataset.dst===act;p.classList.toggle("is-active",hit);p.classList.toggle("is-dim",!hit);if(hit){nb.add(p.dataset.src);nb.add(p.dataset.dst);}});
      cardMap.forEach((c,id)=>{c.classList.toggle("is-selected",id===act);c.classList.toggle("is-neighbor",id!==act&&nb.has(id));c.classList.toggle("is-dim",!nb.has(id));});
      insNode.textContent=act;
      const box=(t,list)=>{const b=el("div","audit-item");b.appendChild(el("div","node-name",`${t} (${list.length})`));if(!list.length)b.appendChild(el("div","muted","None"));list.forEach(x=>b.appendChild(el("div","muted",x)));insBody.appendChild(b);};
      box("Outgoing",D.edges.filter(e=>e.src===act&&visIds.has(e.dst)).map(e=>`${e.rel} -> ${e.dst}${e.ev?" ["+e.ev+"]":""}`));
      box("Incoming",D.edges.filter(e=>e.dst===act&&visIds.has(e.src)).map(e=>`${e.src} -> ${e.rel}${e.ev?" ["+e.ev+"]":""}`));
    } else {
      wires.forEach(p=>p.classList.remove("is-active","is-dim"));
      cardMap.forEach(c=>c.classList.remove("is-selected","is-neighbor","is-dim"));
      insNode.textContent="Hover or click any node card";
    }
  }

  function drawEdges(){
    while(svg.firstChild)svg.removeChild(svg.firstChild);
    wires=[];const br=board.getBoundingClientRect(),bw=Math.max(1,Math.ceil(br.width)),bh=Math.max(1,Math.ceil(br.height));
    const clX=v=>Math.max(2,Math.min(bw-2,v)).toFixed(1),clY=v=>Math.max(2,Math.min(bh-2,v)).toFixed(1);
    svg.setAttribute("width",bw);svg.setAttribute("height",bh);svg.setAttribute("viewBox",`0 0 ${bw} ${bh}`);
    D.edges.forEach(e=>{
      if(!visIds.has(e.src)||!visIds.has(e.dst))return;
      const sc=cardMap.get(e.src),dc=cardMap.get(e.dst);if(!sc||!dc)return;
      const sr=sc.getBoundingClientRect(),dr=dc.getBoundingClientRect();
      const y1=clY(sr.top-br.top+sr.height/2),y2=clY(dr.top-br.top+dr.height/2);
      let x1,x2,cx;
      if(Math.abs(sr.left-dr.left)<8){
        const rEdge=Math.max(sr.right,dr.right)-br.left;
        if(bw-rEdge>=16){x1=sr.right-br.left;x2=dr.right-br.left;cx=Math.max(x1,x2)+12;}
        else{x1=sr.left-br.left;x2=dr.left-br.left;cx=Math.min(x1,x2)-12;}
      } else if(sr.left<dr.left){x1=sr.right-br.left;x2=dr.left-br.left;cx=(x1+x2)/2;}
      else{x1=sr.left-br.left;x2=dr.right-br.left;cx=(x1+x2)/2;}
      const p=document.createElementNS(ns,"path");
      p.setAttribute("d",`M ${clX(x1)} ${y1} C ${clX(cx)} ${y1}, ${clX(cx)} ${y2}, ${clX(x2)} ${y2}`);
      p.setAttribute("class","edge-wire");p.setAttribute("stroke",edgeCol(e.rel));p.dataset.src=e.src;p.dataset.dst=e.dst;
      const tip=document.createElementNS(ns,"title");tip.textContent=`${e.src} --${e.rel}--> ${e.dst}`;p.appendChild(tip);
      svg.appendChild(p);wires.push(p);
    });
    highlight();
  }

  function applyFilter(){
    const q=searchEl.value.trim().toLowerCase(),cnt=[0,0,0,0];visIds=new Set();
    D.nodes.forEach(n=>{
      const ok=!q||`${n.id} ${n.name} ${n.file} ${n.kind} ${n.role} ${n.conf}`.toLowerCase().includes(q);
      cardMap.get(n.id).style.display=ok?"":"none";if(ok){visIds.add(n.id);cnt[n.lane]++;}
    });
    cnt.forEach((c,i)=>{document.getElementById("lc-"+i).textContent=String(c);});
    if(selId&&!visIds.has(selId))selId=null;
    drawEdges();matchEl.textContent=`${visIds.size} / ${D.nodes.length} nodes | ${wires.length} wires`;
  }

  applyFilter();
  searchEl.addEventListener("input",applyFilter);
  document.getElementById("clear-btn").addEventListener("click",()=>{selId=null;hovId=null;searchEl.value="";applyFilter();});
  window.addEventListener("resize",()=>requestAnimationFrame(drawEdges));
  requestAnimationFrame(drawEdges);
})();
</script>
</body>
</html>
"##;
