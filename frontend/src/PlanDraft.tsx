import {useEffect, useState} from "react";
import {api, projectPath} from "./types";
import type {ProjectTools, Provider, Shot} from "./types";
import {Field, Section} from "./ui";

type Draft = {id:string; version:number; status:string; concept:string;continuity_notes?:string[]; script:string; characters:string[]; shots:Shot[]; shot_id:string|null};
type Quote = {max_cost_usd:number; model:string; paid:boolean};

export default function PlanDraft({p, busy, run, reload}:ProjectTools) {
  const [provider,setProvider]=useState("ollama");
  const [routes,setRoutes]=useState<Provider[]>([]);
  const [scope,setScope]=useState("");
  const [direction,setDirection]=useState("");
  const [quote,setQuote]=useState<Quote|null>(null);
  const [drafts,setDrafts]=useState<Draft[]>([]);
  const [loadError,setLoadError]=useState("");
  const url=projectPath(p,"/plans");
  useEffect(()=>{
    let live=true;
    setQuote(null); setLoadError("");
    Promise.all([api<Provider[]>("/providers"),api<Draft[]>(url)]).then(([available,items])=>{
      if(live){setRoutes(available.filter(r=>r.id!=="offline"));setDrafts(items);}
    }).catch(e=>{if(live)setLoadError(e.message);});
    return ()=>{live=false;};
  },[url,p.version]);
  const body={provider,direction,shot_id:scope||null};
  return <Section title="Production plan">
    <details className="plan-draft"><summary>Draft a screenplay or expand a story beat</summary>
      <Field label="Plan scope"><select value={scope} onChange={e=>{setScope(e.target.value);setQuote(null);}}>
        <option value="">Full screenplay and shot list</option>{p.shots.map(s=><option key={s.id} value={s.id}>Coverage for {s.title}</option>)}
      </select></Field>
      <Field label="Writing model"><select value={provider} onChange={e=>{setProvider(e.target.value);setQuote(null);}}>
        {routes.map(r=><option key={r.id} value={r.id} disabled={!r.configured}>{r.label} · {String(r.model)}</option>)}
      </select></Field>
      <Field label="Direction"><textarea value={direction} maxLength={1500} onChange={e=>{setDirection(e.target.value);setQuote(null);}} placeholder="For example, open on a product detail and hold the reveal until the final shot."/></Field>
      {quote?.paid && <p>Up to USD {quote.max_cost_usd.toFixed(6)} with {quote.model}. The provider receives the brief, script excerpt and direction.</p>}
      <button type="button" disabled={busy||!p.brief.trim()} onClick={()=>void run(async()=>{
        const cost=quote || await api<Quote>(url+"/estimate","POST",body);
        if(cost.paid&&!quote){setQuote(cost);return;}
        const draft=await api<Draft>(url,"POST",{...body,authorized_cost_usd:cost.paid?cost.max_cost_usd:null});
        setDrafts(old=>[draft,...old]);setQuote(null);
      })}>{quote?.paid?"Authorize and draft":"Generate proposal"}</button>
    </details>
    {loadError&&<p role="alert">{loadError}</p>}
    {drafts.filter(d=>d.status==="pending").map(d=><details key={d.id} open className="plan-draft"><summary>{d.concept}</summary>
      {!d.shot_id&&<><p style={{whiteSpace:"pre-wrap"}}>{d.script}</p>{d.characters.length>0&&<p>{d.characters.join(" · ")}</p>}</>}
      {d.continuity_notes?.map(note=><p key={note}>{note}</p>)}
      <ol>{d.shots.map(s=><li key={s.id}><strong>{s.title} · {s.duration.toFixed(1)}s</strong><br/>{s.description}</li>)}</ol>
      <p>{d.shot_id?"Accepting replaces the selected beat with these shots.":"Accepting replaces the script, shot list, grouping and timeline. The earlier revision stays in history."}</p>
      {(["accept","reject"] as const).map(action=><button key={action} disabled={busy||(action==="accept"&&d.version!==p.version)} onClick={()=>void run(async()=>{
        await api(url+"/"+d.id+"/"+action,"POST");setDrafts(previous=>previous.filter(x=>x.id!==d.id));await reload();
      })}>{action==="accept"?"Accept plan":"Dismiss"}</button>)}
    </details>)}
  </Section>;
}
