import {useState,useRef} from 'react'
import {useMutation,useQuery,useQueryClient} from '@tanstack/react-query'
import {api,allPages,get,paged,command,submission,type Schema,type Session,type Submission} from './api'
import {PageHead,ErrorBox,Loading,Pill} from './ui'

export function Integrations({session}:{session:Session}){
 const q=useQuery({queryKey:['installations'],queryFn:()=>allPages<Schema<'Installation'>>(c=>get('/v1/installations',{},paged(c))),enabled:session.role==='admin'})
 const last=useRef<Submission<Schema<'Connect'>>|null>(null)
 const m=useMutation({mutationFn:(s:Submission<Schema<'Connect'>>)=>command<Schema<'InstallLink'>,Schema<'Connect'>>('/v1/integrations/github/connect','POST',s),onSuccess:d=>{
   const url=new URL(d.install_url,location.origin)
   if((url.origin===location.origin&&url.pathname==='/dev/github/install')||(url.origin==='https://github.com'&&/^\/apps\/[A-Za-z0-9_-]+\/installations\/new$/.test(url.pathname)))location.assign(url.href)
   else throw new Error('Unapproved installation destination')
 }})
 if(session.role!=='admin')return <ErrorBox error={new Error('Integration administration requires an administrator.')}/>
 const status=new URLSearchParams(location.search).get('status')
 return <><PageHead eyebrow="SETTINGS / PROVIDERS" title="GitHub integrations" sub="Connect approved organization installations. Source access still requires a repository grant."><button className="primary" disabled={m.isPending} onClick={()=>{last.current??=submission({return_path:'/settings/integrations'});m.mutate(last.current)}}>Connect GitHub App</button></PageHead>
 {status==='pending'&&<div role="status" className="panel formpanel">Installation requested. Waiting for organization approval; no repository access has been granted.</div>}
 {status==='connected'&&<div role="status" className="panel formpanel">Installation verified. Assign repository grants under Access settings.</div>}
 {m.error&&<ErrorBox error={m.error}/>}
 {q.isPending?<Loading/>:q.error?<ErrorBox error={q.error} retry={()=>q.refetch()}/>:<section className="panel"><div className="sectionhead"><h2>Tenant installations</h2><button onClick={()=>q.refetch()}>Refresh</button></div>{q.data?.length===0?<div className="empty">No installations.</div>:q.data?.map(i=><article className="targetcard" key={i.installation_id}><div className="targettitle"><div><h3>Installation {i.installation_id}</h3><small>Organization account {i.account_id}</small></div><Pill value={i.enabled?'active':'disabled'}/></div></article>)}</section>}</>
}
export function Access({session}:{session:Session}){
 const qc=useQueryClient();const [repo,setRepo]=useState(0);const [member,setMember]=useState('');const [level,setLevel]=useState<Schema<'GrantUpdate'>['level']>('read');const [reason,setReason]=useState('');const [manual,setManual]=useState('')
 const admin=session.role==='admin'
 const members=useQuery({queryKey:['members'],queryFn:()=>allPages<Schema<'Member'>>(c=>get('/v1/members',{},paged(c))),enabled:admin})
 const repos=useQuery({queryKey:['repos'],queryFn:api.repositories,enabled:admin})
 const selected=repo||Number(manual)
 const grants=useQuery({queryKey:['grants',selected],queryFn:()=>allPages<Schema<'RepoGrant'>>(c=>get('/v1/repositories/{repo}/grants',{repo:selected},paged(c))),enabled:admin&&Number.isSafeInteger(selected)&&selected>0})
 const last=useRef<{repo:number,s:Submission<Schema<'GrantUpdate'>>}|null>(null)
 const m=useMutation({mutationFn:({repo,s}:{repo:number,s:Submission<Schema<'GrantUpdate'>>})=>command<Schema<'GrantResult'>,Schema<'GrantUpdate'>>('/v1/repositories/'+repo+'/grants','PUT',s),onSuccess:()=>{last.current=null;qc.invalidateQueries({queryKey:['grants']});qc.invalidateQueries({queryKey:['repos']});qc.invalidateQueries({queryKey:['campaigns']});qc.invalidateQueries({queryKey:['targets']});setReason('')}})
 if(!admin)return <ErrorBox error={new Error('Access administration requires an administrator.')}/>
 if(members.isPending||repos.isPending)return <Loading/>
 if(members.error||repos.error)return <ErrorBox error={members.error??repos.error}/>
 return <><PageHead eyebrow="SETTINGS / ACCESS" title="Repository access" sub="Manage explicit repository grants for current organization members."/><section className="panel formpanel"><h2>Members</h2>{members.data?.map(x=><div className="gaprow" key={x.issuer+x.subject}><strong>{x.subject}</strong><Pill value={x.role}/><small>{x.issuer}</small></div>)}</section><section className="panel formpanel"><h2>Repository grants</h2><div className="fields"><label>Repository<select value={repo} onChange={e=>{setRepo(+e.target.value);setManual('')}}><option value={0}>Enter repository ID</option>{repos.data?.map(r=><option key={r.repo_id} value={r.repo_id}>{r.full_name}</option>)}</select></label>{!repo&&<label>Verified repository ID<input type="number" min={1} value={manual} onChange={e=>setManual(e.target.value)}/></label>}</div>{grants.error&&<ErrorBox error={grants.error} retry={()=>grants.refetch()}/>} {grants.data?.map(g=><div className="gaprow" key={g.issuer+g.subject}>{g.subject}<Pill value={g.level}/></div>)}
 <form onSubmit={e=>{e.preventDefault();if(m.isPending)return;const user=members.data?.[Number(member)-1];if(!user||!selected)return;const body={issuer:user.issuer,subject:user.subject,level,reason};if(!last.current||last.current.repo!==selected||JSON.stringify(last.current.s.body)!==JSON.stringify(body))last.current={repo:selected,s:submission(body)};m.mutate(last.current)}}>
 <fieldset disabled={m.isPending}><div className="fields"><label>Member<select required value={member} onChange={e=>setMember(e.target.value)}><option value="">Select member</option>{members.data?.map((x,i)=><option key={x.issuer+x.subject} value={i+1}>{x.subject}</option>)}</select></label><label>Access level<select value={level} onChange={e=>setLevel(e.target.value as typeof level)}>{['read','review','manage','revoke'].map(l=><option key={l}>{l}</option>)}</select></label><label>Reason<input required value={reason} onChange={e=>setReason(e.target.value)}/></label></div><button className="primary" disabled={!selected}>Save grant</button></fieldset></form>{m.error&&<ErrorBox error={m.error}/>}</section></>
}

export function Settings({session}:{session:Session}){
 const q=useQuery({queryKey:['settings'],queryFn:()=>get('/v1/settings'),enabled:session.role==='admin'||session.role==='campaign_owner'})
 if(session.role!=='admin'&&session.role!=='campaign_owner')return <ErrorBox error={new Error('Policy settings are unavailable for this identity.')}/>
 if(q.isPending)return <Loading/>
 if(q.error)return <ErrorBox error={q.error} retry={()=>q.refetch()}/>
 return <><PageHead eyebrow="SETTINGS / POLICY" title="Organization policy" sub="Review the current policy and revision. Changes apply to new draft inputs."/><PolicyForm key={q.data.revision} data={q.data} admin={session.role==='admin'} done={()=>q.refetch()}/></>
}
function PolicyForm({data,admin,done}:{data:Schema<'Settings'>,admin:boolean,done:()=>void}){
 const [capacity,setCapacity]=useState(data.max_concurrent_builds);const [source,setSource]=useState(data.source_retention_days);const [evidence,setEvidence]=useState(data.evidence_retention_days);const [reason,setReason]=useState('')
 const last=useRef<Submission<Schema<'UpdateSettings'>>|null>(null)
 const m=useMutation({mutationFn:(s:Submission<Schema<'UpdateSettings'>>)=>command<Schema<'Settings'>,Schema<'UpdateSettings'>>('/v1/settings','PATCH',s),onSuccess:done})
 return <form className="panel formpanel" onSubmit={e=>{e.preventDefault();if(m.isPending)return;const body={expected_revision:data.revision,reason,max_concurrent_builds:capacity,source_retention_days:source,evidence_retention_days:evidence};if(!last.current||JSON.stringify(last.current.body)!==JSON.stringify(body))last.current=submission(body);m.mutate(last.current)}}><h2>Policy revision {data.revision}</h2><small>{data.policy_digest}</small><fieldset disabled={!admin||m.isPending}><div className="fields"><label>Concurrent builds<input type="number" min={1} value={capacity} onChange={e=>setCapacity(+e.target.value)}/></label><label>Source retention days<input type="number" min={1} value={source} onChange={e=>setSource(+e.target.value)}/></label><label>Evidence retention days<input type="number" min={1} value={evidence} onChange={e=>setEvidence(+e.target.value)}/></label></div>{admin&&<><label>Reason<input required value={reason} onChange={e=>setReason(e.target.value)}/></label><button className="primary">Save policy</button></>}</fieldset><p>Training consent: {data.training_consent?'Enabled':'Disabled'} · Partial publication: {data.partial_publication_enabled?'Enabled':'Disabled'}</p>{m.error&&<ErrorBox error={m.error}/>}</form>
}
