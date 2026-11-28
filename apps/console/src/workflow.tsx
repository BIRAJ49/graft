import {useRef,useState} from 'react'
import {useQuery,useMutation,useQueryClient} from '@tanstack/react-query'
import {allPages,paged,get,command,submission,sameOriginDownload,retryable,type Schema,type Session,type Submission} from './api'
import {ErrorBox,Loading,Pill,short,PageHead} from './ui'
import {ReviewPanel} from './review'

export function CampaignActions({campaign,session,manage}:{campaign:Schema<'CampaignRead'>,session:Session,manage:boolean}){
 const qc=useQueryClient();const [reason,setReason]=useState('');const [act,setAct]=useState<'activate'|'pause'|'resume'|'cancel'|'close'|null>(null)
 const last=useRef<Submission<Schema<'Actions'>>|null>(null);const busy=useRef(false)
 const m=useMutation({mutationFn:(s:Submission<Schema<'Actions'>>)=>command<Schema<'Campaign'>,Schema<'Actions'>>('/v1/campaigns/'+campaign.id+'/actions','POST',s),onSuccess:()=>{setAct(null);setReason('');last.current=null;qc.invalidateQueries({queryKey:['campaign',campaign.id]});qc.invalidateQueries({queryKey:['campaigns']});qc.invalidateQueries({queryKey:['targets',campaign.id]});qc.invalidateQueries({queryKey:['attempts',campaign.id]});qc.invalidateQueries({queryKey:['snapshots',campaign.id]})},onSettled:()=>{busy.current=false}})
 if(campaign.view!=='seed'||!manage||!['admin','campaign_owner'].includes(session.role))return null
 const actions:('activate'|'pause'|'resume'|'cancel'|'close')[]=campaign.state==='draft'?(campaign.preview_digest&&campaign.preview_ready?['activate','cancel']:['cancel']):campaign.state==='active'?['pause','cancel','close']:campaign.state==='paused'?['resume','cancel']:[]
 if(!actions.length)return null
 function send(){
  if(!act||!reason.trim()||busy.current)return
  const body:Schema<'Actions'>=act==='activate'?{action:act,expected_revision:campaign.revision,preview_digest:campaign.view==='seed'?campaign.preview_digest!:'',reason}:{action:act,expected_revision:campaign.revision,reason}
  if(!last.current||JSON.stringify(last.current.body)!==JSON.stringify(body))last.current=submission(body)
  busy.current=true;m.mutate(last.current)
 }
 return <section className="panel formpanel"><h2>Campaign workflow</h2><p>Activation seals the current preview. Verified attempts are eligible for draft publication; neither verification nor publication establishes deployment coverage.</p><div className="artifactbuttons">{actions.map(a=><button key={a} className={a==='activate'?'primary':undefined} disabled={m.isPending} onClick={()=>{setAct(a);last.current=null}}>{a[0].toUpperCase()+a.slice(1)} campaign</button>)}</div>{act&&<form onSubmit={e=>{e.preventDefault();send()}}><fieldset disabled={m.isPending}><label>Reason<input required maxLength={512} value={reason} onChange={e=>setReason(e.target.value)}/></label><p>{act==='activate'?'Seal this preview and queue eligible attempts.':act==='cancel'?'Cancel pending work; recorded evidence is preserved.':act==='close'?'Capture qualifying rollout evidence and close the campaign.':'Change dispatch state without changing the sealed scope.'}</p><button className="primary">Confirm {act}</button> <button type="button" onClick={()=>setAct(null)}>Back</button></fieldset></form>}{m.error&&<ErrorBox error={m.error} retry={retryable(m.error)?send:undefined}/>}</section>
}

type Kind='diff'|'validation'|'plan'|'seed_index'|'target_index'|'base_comparison'|'failure_report'
export function AttemptHistory({id,repo,session,active,manage,review,artifactAccess}:{id:string,repo:number,session:Session,active:boolean,manage:boolean,review:boolean,artifactAccess:boolean}){
 const qc=useQueryClient()
 const q=useQuery({queryKey:['attempts',id,repo],queryFn:()=>allPages<Schema<'Attempt'>>(c=>get('/v1/campaigns/{id}/targets/{repo}/attempts',{id,repo},paged(c))),refetchInterval:3000})
 const [selected,setSelected]=useState<number|null>(null);const [kind,setKind]=useState<Kind|null>(null)
 const [reason,setReason]=useState('');const [retrying,setRetrying]=useState(false);const last=useRef<Submission<Schema<'Reason'>>|null>(null)
 const a=useQuery({queryKey:['attempt',id,repo,selected],queryFn:()=>get('/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}',{id,repo,attempt:selected!}),enabled:selected!==null,refetchInterval:3000})
 const link=useQuery({queryKey:['attempt-artifact',id,repo,selected,kind],queryFn:()=>get('/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/artifacts/{kind}',{id,repo,attempt:selected!,kind:kind!}),enabled:artifactAccess&&selected!==null&&kind!==null,staleTime:0})
 const m=useMutation({mutationFn:(s:Submission<Schema<'Reason'>>)=>command<Schema<'OutcomeReceipt'>,Schema<'Reason'>>('/v1/campaigns/'+id+'/targets/'+repo+'/attempts/'+selected+'/retry','POST',s),onSuccess:()=>{qc.invalidateQueries({queryKey:['attempts',id,repo]});qc.invalidateQueries({queryKey:['targets',id]});setSelected(null);setRetrying(false);last.current=null;setReason('')}})
 if(q.isPending)return <Loading/>
 if(q.error)return <ErrorBox error={q.error} retry={()=>q.refetch()}/>
 const attempts=q.data??[]
 if(!attempts.length)return <small>No patch attempt was needed for this target.</small>
 const d=a.data;const download=link.data?sameOriginDownload(link.data.download_url,location.origin):undefined
 return <div className="scopeform"><h3>Verification attempts</h3>{attempts.map(x=><div className="gaprow" key={x.attempt}><button onClick={()=>{setSelected(x.attempt);setKind(null);setRetrying(false);last.current=null}}>Attempt {x.attempt}</button><Pill value={x.state}/>{x.reason&&<small>{x.reason.replaceAll('_',' ')}</small>}</div>)}{selected!==null&&(a.isPending?<Loading/>:a.error?<ErrorBox error={a.error}/>:d&&<><h3>Attempt {d.attempt} · {d.state}</h3><div className="meta"><span>Base <code title={d.base_sha}>{short(d.base_sha)}</code></span><span>Engine <code title={d.engine_bundle}>{short(d.engine_bundle)}</code></span><span>Tool <code>{short(d.tool_digest)}</code></span><span>Scope {d.scope_complete===undefined?'Pending':d.scope_complete?'Complete':'Incomplete'}</span></div>{d.reason&&<p>{d.reason.replaceAll('_',' ')}</p>}{artifactAccess&&<div className="artifactbuttons">{(['seed_index','target_index',...(d.edit_plan?['plan','diff']:[]),...(d.validation_manifest?['validation','base_comparison']:[]),...(['failed','needs_review','superseded'].includes(d.state)?['failure_report']:[])] as Kind[]).map(k=><button key={k} onClick={()=>{if(kind===k)link.refetch();else setKind(k)}}>{k.replaceAll('_',' ')}</button>)}{download&&<a href={download} download>Download {kind?.replaceAll('_',' ')} JSON</a>}</div>}{link.error&&<ErrorBox error={link.error}/>}
 <ReviewPanel key={d.attempt} id={id} repo={repo} attempt={d} review={review} current={d.attempt===attempts[0].attempt}/>
 {active&&manage&&['admin','campaign_owner'].includes(session.role)&&d.attempt===attempts[0].attempt&&['failed','needs_review','deferred','declined'].includes(d.state)&&!['open','publishing','merged'].includes(d.pull_request?.state??'')&&d.reason!=='base_changed_reverification_required'&&<button onClick={()=>setRetrying(true)}>Retry attempt</button>}
 {retrying&&<form onSubmit={e=>{e.preventDefault();if(m.isPending)return;const body={reason};if(!last.current||last.current.body.reason!==reason)last.current=submission(body);m.mutate(last.current)}}><label>Retry reason<input required maxLength={512} value={reason} onChange={e=>setReason(e.target.value)}/></label><button className="primary" disabled={m.isPending}>Queue replacement</button></form>}{m.error&&<ErrorBox error={m.error}/>}</>)}</div>
}

export function BundleCatalog(){
 const q=useQuery({queryKey:['bundles'],queryFn:()=>allPages<Schema<'BundleApproval'>>(c=>get('/v1/engine-bundles',{},paged(c)))})
 return <><PageHead eyebrow="SETTINGS / RELEASE TRUST" title="Engine and evaluator bundles" sub="Approved immutable bundles. Approval and withdrawal require the separate release operator identity."/><section className="panel formpanel">{q.isPending?<Loading/>:q.error?<ErrorBox error={q.error} retry={()=>q.refetch()}/>:q.data.map(b=><article className="targetcard" key={b.purpose+b.bundle_digest}><div className="targettitle"><h3>{b.purpose.replaceAll('_',' ')}</h3><Pill value={b.withdrawn_at?'withdrawn':'approved'}/></div><code className="path">{b.bundle_digest}</code><p>{b.operation_families.join(' · ')}</p><small>Approved {new Date(b.approved_at).toLocaleString()}{b.withdrawn_at?' · Withdrawn '+new Date(b.withdrawn_at).toLocaleString():''}</small></article>)}</section></>
}
