"use strict";
const byId = id => document.getElementById(id);
const display = (id, value) => { byId(id).textContent = value; };
const create = (tag, css, value) => {
  const node = document.createElement(tag);
  node.className = css;
  if (value != null) node.textContent = value;
  return node;
};
function money(micro, signed = false) {
  if (micro === null) return "Unresolved";
  const magnitude = Math.abs(micro);
  const dollars = Math.floor(magnitude / 1e6).toLocaleString("en-US");
  const decimals = String(magnitude % 1e6).padStart(6, "0").replace(/0+$/, "").padEnd(2,"0");
  return (micro < 0 ? "−" : signed && micro > 0 ? "+" : "") + "$" + dollars + "." + decimals;
}
const label = s => ({aws:"AWS", azure:"Azure", gcp:"Google Cloud", ec2:"EC2",
  "nat-gateway":"NAT gateway", "data-transfer":"Data transfer", bigquery:"BigQuery",
  aks:"AKS", ml:"ML"}[s] || s.charAt(0).toUpperCase() + s.slice(1));
const descriptions = {
  late_charge:"Late charge", late_credit:"Credit", amount_updated:"Price correction",
  team_reassignment:"Team transfer", excluded_conflict:"Disputed charge",
  reinstated_from_conflict:"Reinstated", metadata_updated:"Metadata change"
};
let frame = ledger.frames[1];
let mode = "line";
let active = "";
function changedLines() {
  return frame.delta.changes.map(change => {
    const id = change.compound_id;
    const before = ledger.start.lines[id];
    const after = frame.snapshot.lines[id];
    const record = after || before;
    const isOpen = Boolean(frame.snapshot.quarantined[id]);
    const resolved = frame.day === 12 && id.endsWith("|nat-050");
    return {id, before, after, isOpen, resolved, record,
      name: isOpen ? "Disputed charge" : resolved ? "Dispute resolved" : descriptions[change.reason] || change.reason,
      sub: label(record.provider) + " · " + label(record.service),
      delta: isOpen ? null : change.delta_micro_usd};
  }).sort((a,b) => Number(b.isOpen || b.resolved) - Number(a.isOpen || a.resolved)
    || Math.abs(b.delta) - Math.abs(a.delta) || a.id.localeCompare(b.id));
}
function teamRows() {
  const teams = new Set([...Object.keys(ledger.start.by_team_micro_usd),
    ...Object.keys(frame.snapshot.by_team_micro_usd)]);
  return Array.from(teams).sort().map(team => {
    const before = ledger.start.by_team_micro_usd[team] || 0;
    const after = frame.snapshot.by_team_micro_usd[team] || 0;
    const isOpen = Object.values(frame.snapshot.quarantined).some(q=>q.variants.some(v=>v.team === team));
    return {id:team, name: label(team), sub: isOpen ? "Disputed" : "Team total",
      before, after, delta: isOpen ? null : after-before, isOpen};
  });
}
function describe(row) {
  const detail = byId("details");
  detail.replaceChildren();
  const callout = msg => detail.append(create("p", "callout" + (row.isOpen ? " caution" : ""), msg));
  if (mode === "team") {
    display("kind","Team breakdown");
    display("selected",row.name);
    for (const [key,value] of [["At close",row.before],["Dec " + frame.day,row.isOpen ? null : row.after],["Net change",row.delta]]) {
      const line = create("div","teamLine");
      line.append(create("span","",key), create("b","",money(value,key==="Net change")));
      detail.append(line);
    }
    const items = changedLines().filter(x=>[x.before?.team,x.after?.team].includes(row.id));
    if (row.isOpen) return callout("Two versions of this charge disagree. The team total is pending review.");
    for (const item of items) {
      const impact = (item.after?.team === row.id ? item.after.amount_micro_usd : 0)
        - (item.before?.team === row.id ? item.before.amount_micro_usd : 0);
      const line = create("div","teamLine");
      line.append(create("span","",item.name),create("b","",money(impact,true)));
      detail.append(line);
    }
    if (!items.length) callout("No change for this team at this cutoff.");
    return;
  }
  display("kind","Revision history");
  display("selected",row.sub);
  detail.append(create("div","identifier",row.record.account+" / "+row.record.line_id));
  const entries = ledger.observations.filter(o=>[o.provider,o.account,o.line_id].join("|")===row.id
    && o.observed_at <= frame.snapshot.as_of).sort((a,b)=>a.observed_at.localeCompare(b.observed_at));
  const timeline = create("div","history");
  const seen = new Set();
  for(const obs of entries) {
    const signature = JSON.stringify(obs);
    if (seen.has(signature)) continue;
    seen.add(signature);
    const line = create("div","");
    const left = create("span","");
    left.append(create("b","", "Rev "+obs.revision+" · "+label(obs.team)),
      create("small","", "Dec "+Number(obs.observed_at.slice(8,10))+" · "+obs.observed_at.slice(11,16)+" UTC"));
    line.append(left,create("b","",money(Math.round(Number(obs.amount)*1e6))));
    timeline.append(line);
  }
  detail.append(timeline);
  if (row.isOpen) callout("Revision 2 lists both $230 and $245. The $210 from close is excluded from the known subtotal. It is not a saving.");
  else if (row.resolved) callout("Revision 3 supersedes both disputed values. The change is measured against the original $210.");
  else if (row.before?.team && row.before.team !== row.after?.team) callout(money(row.after.amount_micro_usd)+" moved from "+label(row.before.team)+" to "+label(row.after.team)+". The overall bill stayed the same.");
  else if (!row.before) callout("This "+(row.delta<0?"credit":"charge")+" arrived after close and changed the bill by "+money(row.delta,true)+".");
  else callout("The later revision replaces the first amount. The bill changed by "+money(row.delta,true)+".");
}

function render() {
  const {day,snapshot,delta} = frame;
  const open = snapshot.has_unresolved_conflicts;
  const section = document.querySelector(".summary");
  section.classList.toggle("open",open);
  display("status", open ? "REVIEW REQUIRED" : "NET CHANGE · RECONCILED");
  display("net", open ? "Pending review" : money(delta.net_delta_micro_usd,true));
  display("explanation", ({
    5:"A late AWS data transfer charge arrived two days after close.",
    8:"A late charge and a price correction outweighed a credit. A $400 team transfer had no effect on the bill.",
    10:"The same Azure revision arrived with two amounts. The subtotal leaves that line out until the figures agree.",
    12:"A new Azure revision resolved the dispute. Every change now ties back to a source record."
  })[day]);
  display("close",money(ledger.start.total_micro_usd));
  display("afterLabel",(open ? "Known subtotal" : "Updated bill")+" · Dec "+day);
  display("after",money(snapshot.total_micro_usd));
  display("disputed",snapshot.quarantined_line_count);
  for (const btn of byId("dates").children) btn.setAttribute("aria-pressed",String(Number(btn.dataset.day)===day));
  for (const m of ["line","team"]) byId(m+"Mode").setAttribute("aria-pressed",String(m===mode));
  display("chartTitle",mode==="line" ? "Changes by line" : "Changes by team");
  display("hint",mode==="line" ? "Select a row to see its history." : "Select a team to see its allocation.");
  const data = mode==="line" ? changedLines() : teamRows();
  const max=Math.max(1,...data.map(r=>Math.abs(r.delta || 0)));
  const parent = byId("rows");
  parent.replaceChildren();
  function select(r) {
    active=r.id;
    for(const btn of parent.children) btn.setAttribute("aria-pressed",String(btn.dataset.key===active));
    describe(r);
  }
  for (const row of data) {
    const item = create("button","item");
    item.dataset.key=row.id;
    const text = create("span","");
    text.append(create("span","title",row.name),create("span","sub",row.sub));
    const track = create("span","track");
    track.setAttribute("aria-hidden","true");
    const color = row.isOpen ? "warn" : row.delta>0 ? "up" : row.delta<0 ? "down" : "";
    if (row.delta) {
      const bar = create("span","bar "+color);
      bar.style.width = (Math.abs(row.delta)*50/max)+"%";
      bar.style[row.delta<0 ? "right" : "left"]="50%";
      track.append(bar);
    }
    item.append(text,track,create("span","amount "+color,row.isOpen?"On hold":money(row.delta,true)));
    item.addEventListener("click",()=>select(row));
    parent.append(item);
  }
  select(data.find(r=>r.id===active) || data.find(r=>r.isOpen) || data[0]);
  display("note",open ? "A disputed amount has no net value yet. It is excluded from the comparison." :
    "Bars show decreases to the left and increases to the right. The largest change sets the scale.");
}
for (const f of ledger.frames) {
  const button = create("button","","Dec "+f.day);
  button.dataset.day=f.day;
  button.addEventListener("click",()=>{frame=f;active="";render()});
  byId("dates").append(button);
}
for(const m of ["line","team"]) byId(m+"Mode").addEventListener("click",()=>{mode=m;active="";render()});
render();
