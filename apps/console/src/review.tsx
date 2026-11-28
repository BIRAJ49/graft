import {useState,useRef} from 'react'
import {useMutation,useQuery,useQueryClient} from '@tanstack/react-query'
import {allPages,command,get,paged,submission,type Schema,type Submission} from './api'
import {ErrorBox,Loading,Pill,short} from './ui'

export function ReviewPanel({id,repo,attempt,review,current}:{id:string,repo:number,attempt:Schema<'Attempt'>,review:boolean,current:boolean}){
  const qc=useQueryClient()
  const pr=attempt.pull_request
  const q=useQuery({queryKey:['pr-verifications',id,repo,attempt.attempt],
    queryFn:()=>allPages<Schema<'HeadVerification'>>(c=>get('/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/pr-verifications',{id,repo,attempt:attempt.attempt},paged(c))),
    enabled:!!pr,refetchInterval:3000})
  const [outcome,setOutcome]=useState<Schema<'Decision'>['outcome']>('defer')
  const [reason,setReason]=useState('')
  const [evidence,setEvidence]=useState('')
  const [receipt,setReceipt]=useState<string>()
  const last=useRef<Submission<Schema<'Decision'>>|null>(null)
  const busy=useRef(false)
  const mutation=useMutation({mutationFn:(s:Submission<Schema<'Decision'>>)=>command<Schema<'DecisionReceipt'>,Schema<'Decision'>>('/v1/campaigns/'+id+'/targets/'+repo+'/decisions','POST',s),
    onSuccess:r=>{setReceipt(r.decision_id);setReason('');setEvidence('');last.current=null;qc.invalidateQueries({queryKey:['attempt',id,repo]});qc.invalidateQueries({queryKey:['attempts',id,repo]})},onSettled:()=>{busy.current=false}})
  const currentChecks=attempt.current_pr_verifications?.filter(v=>v.head_sha===pr?.current_head_sha&&v.check_context!=='merge_result')??[]
  const headCheck=currentChecks.find(v=>v.check_context==='head')
  const verified=pr?.state==='open'&&headCheck?.result==='passed'&&currentChecks.every(v=>v.result==='passed')
  const canReview=review&&current&&(pr?.state==='open'||(!pr&&['ready','failed','needs_review','deferred'].includes(attempt.state)))
  function send(){
    if(busy.current||!reason.trim()||!evidence.trim()||(outcome==='accept'&&!verified))return
    const body:Schema<'Decision'>={attempt:attempt.attempt,outcome,reason,evidence_ref:evidence}
    if(pr?.state==='open'&&pr.current_head_sha){
      body.pr_id=pr.pr_id;body.expected_head_sha=pr.current_head_sha
      if(outcome==='accept'&&headCheck)body.verification={checked_sha:headCheck.checked_sha,check_context:headCheck.check_context,validation_manifest:headCheck.validation_manifest}
    }
    if(!last.current||JSON.stringify(last.current.body)!==JSON.stringify(body))last.current=submission(body)
    busy.current=true;mutation.mutate(last.current)
  }
  return <section className="scopeform">
    <h3>Draft publication &amp; review</h3>
    {pr?<><div className="meta"><Pill value={pr.state}/><span>{pr.pr_number?'Recorded PR #'+pr.pr_number:'Reserved publication intent'}</span><code title={pr.publication_branch}>{pr.publication_branch}</code></div>
      <div className="meta"><span>Published <code title={pr.published_sha}>{short(pr.published_sha)}</code></span>{pr.current_head_sha&&<span>Current head <code title={pr.current_head_sha}>{short(pr.current_head_sha)}</code></span>}{pr.merge_sha&&<span>Merge source <code title={pr.merge_sha}>{short(pr.merge_sha)}</code></span>}</div>
      {pr.current_head_sha&&pr.current_head_sha!==pr.published_sha&&<p>Maintainer-edited head. Original patch and verification are preserved.</p>}
      {attempt.publication_blocked_reason&&<p role="status">Publication blocked: {attempt.publication_blocked_reason.replaceAll('_',' ')}</p>}
      <h4>Head and merge verification history</h4>
      {q.isPending?<Loading/>:q.error?<ErrorBox error={q.error} retry={()=>q.refetch()}/>:q.data?.length?<div className="tablewrap"><table><thead><tr><th>Context</th><th>PR head</th><th>Checked SHA</th><th>Result</th><th>Recorded</th></tr></thead><tbody>{q.data.map(v=><tr key={v.validation_manifest}><td>{v.check_context.replaceAll('_',' ')}</td><td><code title={v.head_sha}>{short(v.head_sha)}</code></td><td><code title={v.checked_sha}>{short(v.checked_sha)}</code></td><td><Pill value={v.result}/></td><td>{new Date(v.recorded_at).toLocaleString()}</td></tr>)}</tbody></table></div>:<p>No provider verification yet.</p>}
    </>:<p>No draft published. Review-only attempts can be rejected, edited or deferred.</p>}
    {attempt.review_history?.length? <><h4>Recent review decisions</h4>{attempt.review_history.map(d=><div className="gaprow" key={d.decision_id}><Pill value={d.outcome}/><span>{d.reason}</span><small>{new Date(d.recorded_at).toLocaleString()}{d.expected_head_sha?' · '+short(d.expected_head_sha):''}</small></div>)}</>:null}
    {canReview&&<form onSubmit={e=>{e.preventDefault();send()}}><fieldset disabled={mutation.isPending}>
      <label>Review outcome<select value={outcome} onChange={e=>setOutcome(e.target.value as Schema<'Decision'>['outcome'])}><option value="defer">Defer</option><option value="edit">Request edit</option><option value="reject">Reject</option><option value="accept" disabled={!verified||pr?.state!=='open'}>Accept verified head</option></select></label>
      <label>Review reason<input required maxLength={512} value={reason} onChange={e=>setReason(e.target.value)}/></label>
      <label>Review evidence reference<input required maxLength={512} value={evidence} onChange={e=>setEvidence(e.target.value)}/></label>
      <button className="primary" disabled={outcome==='accept'&&!verified}>Record review decision</button>
      <p>Recording a decision does not approve, close or merge a GitHub pull request. GitHub protection and review remain authoritative.</p>
    </fieldset></form>}
    {receipt&&<p role="status">Review recorded: {receipt}</p>}
    {mutation.error&&<ErrorBox error={mutation.error}/>}
  </section>
}
