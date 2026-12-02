import { useEffect, useState } from 'react';
import { api, projectPath, uid } from './types';
import type { ProjectTools } from './types';
import { Field, Section } from './ui';

type Props = Pick<ProjectTools, 'p' | 'busy' | 'run' | 'reload'>;
type SharedReference = {project_id:string; asset_id:string};
type Shared = {id:string; kind:'character'|'location'; name:string; description:string; references?:SharedReference[]};
type Series = {
  id:string; title:string; version:number; bible:string; entities:Shared[];
  episodes:{project_id:string; title:string; season:number; episode:number}[];
  continuity:{id:string; note:string; season:number; episode:number; episode_title:string; episode_version:number}[];
};
type Cut = {id:string; name:string; version:number};

export default function Longform({p,busy,run,reload}:Props) {
  const episodic = p.format === 'short' || p.format === 'series';
  const [series,setSeries] = useState<Series|null>(null);
  const [collections,setCollections] = useState<{id:string;title:string}[]>([]);
  const [cuts,setCuts] = useState<Cut[]>([]);
  const [choice,setChoice] = useState('new'), [title,setTitle] = useState('');
  const [season,setSeason] = useState(1), [episode,setEpisode] = useState(1);
  const [bible,setBible] = useState(''), [shared,setShared] = useState<Shared[]>([]);
  const [note,setNote] = useState(''), [cutName,setCutName] = useState('');
  const [error,setError] = useState(''), [loaded,setLoaded] = useState(false);

  function showSeries(s:Series|null) {
    setSeries(s); setBible(s?.bible || ''); setShared(s?.entities || []);
  }
  useEffect(()=>{
    let current=true;
    setLoaded(false); setError('');
    Promise.all([
      api<Cut[]>(projectPath(p,'/cuts')),
      episodic ? api<Series|null>(projectPath(p,'/series')) : Promise.resolve(null),
      episodic ? api<{id:string;title:string}[]>('/series') : Promise.resolve([])
    ]).then(([c,s,list])=>{
      if(current) {setCuts(c); showSeries(s); setCollections(list); setLoaded(true);}
    }).catch(e=>{if(current)setError(e.message)});
    return ()=>{current=false};
  },[p.id,p.version,episodic]);
  const join = ()=>run(async()=>{
    const placement={project_id:p.id,season,episode};
    const s=choice==='new'
      ? await api<Series>('/series','POST',{...placement,title:title.trim()})
      : await api<Series>('/series/'+choice+'/episodes','POST',placement);
    showSeries(s);
  },'Episode linked to series');
  const updateShared=(id:string,changes:Partial<Shared>)=>
    setShared(shared.map(s=>s.id===id?{...s,...changes}:s));
  if(error) return <p role="alert">{error}</p>;
  if(!loaded) return <p>Loading cuts and production details…</p>;
  return <>
    {episodic&&<Section title={series?'Series · '+series.title:'Series collection'}>
      {!series?<form onSubmit={e=>{e.preventDefault();void join()}}>
        <div className="pair"><Field label="Collection"><select value={choice} onChange={e=>setChoice(e.target.value)}>
          <option value="new">Create a series</option>{collections.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}
        </select></Field>{choice==='new'&&<Field label="Series title"><input required maxLength={180} value={title} onChange={e=>setTitle(e.target.value)}/></Field>}</div>
        <div className="pair"><Field label="Season"><input required type="number" min={1} max={10000} value={season} onChange={e=>setSeason(+e.target.value)}/></Field>
        <Field label="Episode"><input required type="number" min={1} max={100000} value={episode} onChange={e=>setEpisode(+e.target.value)}/></Field></div>
        <button disabled={busy||!episode||!season||(choice==='new'&&!title.trim())}>Link this episode</button></form>
      :<>
        <p>{series.episodes.map(e=>'S'+e.season+' E'+e.episode+' · '+e.title).join(' / ')}</p>
        <form onSubmit={e=>{e.preventDefault();void run(async()=>showSeries(await api<Series>('/series/'+series.id+'/canon','PUT',{version:series.version,bible,entities:shared})),'Shared series canon saved')}}>
          <Field label="Shared series bible"><textarea rows={4} value={bible} onChange={e=>setBible(e.target.value)}/></Field>
          {shared.map(s=><fieldset key={s.id}><legend>{s.name||'New shared reference'}</legend>
            <div className="pair"><Field label="Name"><input required maxLength={300} value={s.name} onChange={e=>updateShared(s.id,{name:e.target.value})}/></Field>
            <Field label="Type"><select value={s.kind} onChange={e=>updateShared(s.id,{kind:e.target.value as Shared['kind']})}><option value="character">Character</option><option value="location">Location</option></select></Field></div>
            <Field label="Shared description"><textarea value={s.description} onChange={e=>updateShared(s.id,{description:e.target.value})}/></Field>
            {!!p.assets.length&&<Field label="Reference media from this episode"><select multiple
              value={(s.references||[]).filter(r=>r.project_id===p.id).map(r=>r.asset_id)}
              onChange={e=>updateShared(s.id,{references:[...(s.references||[]).filter(r=>r.project_id!==p.id),
                ...[...e.target.selectedOptions].map(o=>({project_id:p.id,asset_id:o.value}))]})}>
              {p.assets.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></Field>}
            {!!s.references?.length&&<ul>{s.references.map((r,i)=><li key={r.project_id+r.asset_id}><a target="_blank" rel="noreferrer"
              href={'/api/projects/'+encodeURIComponent(r.project_id)+'/assets/'+encodeURIComponent(r.asset_id)}>
              {r.project_id===p.id ? p.assets.find(a=>a.id===r.asset_id)?.name||'Source media' :
                (series.episodes.find(e=>e.project_id===r.project_id)?.title||'Source episode')+' · reference '+(i+1)}</a></li>)}</ul>}
            <button type="button" onClick={()=>setShared(shared.filter(x=>x.id!==s.id))}>Remove reference</button>
          </fieldset>)}
          <div className="actions"><button type="button" onClick={()=>setShared([...shared,{id:uid(),kind:'character',name:'',description:''}])}>Add shared reference</button>
          <button disabled={busy}>Save canon</button></div>
        </form>
        <form onSubmit={e=>{e.preventDefault();void run(async()=>{
          const s=await api<Series>('/series/'+series.id+'/continuity','POST',{project_id:p.id,note});
          setSeries(s);setNote('');
        },'Continuity recorded')}}>
          <Field label="This episode’s continuity note"><textarea value={note} onChange={e=>setNote(e.target.value)} placeholder="What changed for later episodes?"/></Field>
          <button disabled={busy||!note.trim()}>Record continuity</button>
        </form>
        {!!series.continuity.length&&<ul>{series.continuity.map(n=><li key={n.id}><strong>S{n.season} E{n.episode} · {n.episode_title}</strong> {n.note}</li>)}</ul>}
      </>}
    </Section>}
    <Section title="Alternate cuts">
      <form onSubmit={e=>{e.preventDefault();void run(async()=>{
        await api(projectPath(p,'/cuts'),'POST',{name:cutName,version:p.version});
        setCuts(await api<Cut[]>(projectPath(p,'/cuts')));setCutName('');
      },'Named cut saved')}}>
        <Field label={'Save revision '+p.version+' as'}><input maxLength={160} required value={cutName} onChange={e=>setCutName(e.target.value)} placeholder="Director’s cut"/></Field>
        <button disabled={busy||!cutName.trim()}>Save cut</button>
      </form>
      {cuts.map(c=><div className="sectionhead" key={c.id}><div><strong>{c.name}</strong> · revision {c.version}</div>
        <div className="actions"><a href={'/api'+projectPath(p,'/bundle?cut_id='+encodeURIComponent(c.id))}>Download edit bundle</a>
        <button disabled={busy} onClick={()=>void run(async()=>{
          await api(projectPath(p,'/renders'),'POST',{mode:'preview',profile:'social',aspect:'16:9',language:p.languages[0],cut_id:c.id});
          await reload();
        },'Cut preview queued in Delivery')}>Render preview</button>
        <button disabled={busy||c.version===p.version} onClick={()=>void run(async()=>{
          await api(projectPath(p,'/cuts/'+c.id+'/reopen'),'POST',{version:p.version});await reload();
        },'Cut reopened as a new revision')}>Reopen for editing</button></div>
      </div>)}
    </Section>
  </>;
}
