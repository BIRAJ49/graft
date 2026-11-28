import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { command, get, sameOriginDownload, submission, type Schema, type Submission } from './api'
import { ErrorBox, Loading, Pill, short } from './ui'

export function WorkloadEvidence({ campaign, repo, workload, assessments }: {
  campaign: string
  repo: number
  workload: Schema<'Rollout'>
  assessments: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const [selected, setSelected] = useState<string>()
  const params = { id: campaign, repo, workload: workload.workload_id }
  const checks = useQuery({
    queryKey: ['assessments', campaign, repo, workload.workload_id],
    queryFn: () => get('/v1/campaigns/{id}/targets/{repo}/workloads/{workload}/assessments', params),
    enabled: expanded && assessments,
  })
  const report = useQuery({
    queryKey: ['assessment-download', campaign, repo, workload.workload_id, selected],
    queryFn: () => get('/v1/campaigns/{id}/targets/{repo}/workloads/{workload}/assessments/{assessment}/artifact', {
      ...params, assessment: selected!,
    }),
    enabled: expanded && assessments && !!selected,
  })
  const download = report.data && sameOriginDownload(report.data.download_url, window.location.origin)
  return (
    <details className="gaprow" onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>
        Workload {short(workload.workload_id)} · {workload.environment} · {workload.workload_state}
        {' '}<Pill value={workload.status} />
        {workload.disposition === 'excluded' && <> <Pill value="excluded" /></>}
      </summary>
      {workload.last_observed_at && <p>Serving evidence observed {new Date(workload.last_observed_at).toLocaleString()}</p>}
      {workload.exemption_expires_at && <p>Exclusion expires {new Date(workload.exemption_expires_at).toLocaleString()}</p>}
      {!!workload.active_artifact_digests?.length && (
        <ul>{workload.active_artifact_digests.map((digest) => <li key={digest}><code>{digest}</code></li>)}</ul>
      )}
      {expanded && assessments && (
        <>
          <h4>Artifact assessments</h4>
          {checks.isPending ? <Loading /> : checks.error ? <ErrorBox error={checks.error} /> :
            checks.data.items.map((check) => (
              <div key={check.assessment_id}>
                <code title={check.artifact_digest}>{short(check.artifact_digest)}</code>
                {' '}<Pill value={check.result} />
                {' '}<button onClick={() => setSelected(check.assessment_id)}>Resolve evidence link</button>
              </div>
            ))}
          {checks.data?.items.length === 0 && <p>No assessed artifacts for this workload.</p>}
          {report.error && <ErrorBox error={report.error} retry={() => report.refetch()} />}
          {download && <a href={download} download referrerPolicy="no-referrer">Download assessment JSON</a>}
        </>
      )}
    </details>
  )
}

export function SignedEvidence({ campaign, revision, captureAllowed }: {
  campaign: string
  revision: number
  captureAllowed: boolean
}) {
  const query = useQueryClient()
  const [reason, setReason] = useState('')
  const [selected, setSelected] = useState<string>()
  const previous = useRef<Submission<Schema<'SnapshotRequest'>> | null>(null)
  const snapshots = useQuery({
    queryKey: ['snapshots', campaign],
    queryFn: () => get('/v1/campaigns/{id}/snapshots', { id: campaign }),
    refetchInterval: (current) => current.state.data?.items.some((row) => row.status === 'signing') ? 3000 : false,
  })
  const selectedSnapshot = useQuery({
    queryKey: ['snapshot-export', campaign, selected],
    queryFn: () => get('/v1/campaigns/{id}/evidence', { id: campaign }, { snapshot_id: selected! }),
    enabled: !!selected,
  })
  const capture = useMutation({
    mutationFn: (attempt: Submission<Schema<'SnapshotRequest'>>) => command<Schema<'Snapshot'>, Schema<'SnapshotRequest'>>(
      '/v1/campaigns/' + campaign + '/snapshots', 'POST', attempt,
    ),
    onSuccess: () => {
      previous.current = null
      setReason('')
      void query.invalidateQueries({ queryKey: ['snapshots', campaign] })
    },
  })
  const url = selectedSnapshot.data?.download_url
  const download = url && sameOriginDownload(url, window.location.origin)

  return (
    <section className="panel formpanel">
      <h2>Signed rollout evidence</h2>
      {captureAllowed && (
        <form onSubmit={(event) => {
          event.preventDefault()
          if (capture.isPending || !reason.trim()) return
          const body = { expected_revision: revision, reason }
          if (previous.current?.body.reason !== reason || previous.current?.body.expected_revision !== revision) {
            previous.current = submission(body)
          }
          capture.mutate(previous.current)
        }}>
          <label>Capture reason<input value={reason} onChange={(event) => setReason(event.target.value)} required maxLength={512} /></label>
          <button disabled={capture.isPending}>Capture evidence</button>
        </form>
      )}
      {capture.error && <ErrorBox error={capture.error} />}
      {snapshots.isPending ? <Loading /> : snapshots.error ? <ErrorBox error={snapshots.error} /> :
        snapshots.data.items.map((snapshot) => (
          <div className="gaprow" key={snapshot.snapshot_id}>
            {new Date(snapshot.captured_at).toLocaleString()} · revision {snapshot.revision}
            <Pill value={snapshot.status} />
            {snapshot.status === 'ready' && <button onClick={() => {
              if (selected === snapshot.snapshot_id) void selectedSnapshot.refetch()
              else setSelected(snapshot.snapshot_id)
            }}>Resolve signed export link</button>}
          </div>
        ))}
      {snapshots.data?.items.length === 0 && <p>No signed evidence captures yet.</p>}
      {selectedSnapshot.error && <ErrorBox error={selectedSnapshot.error} />}
      {download && <a href={download} download referrerPolicy="no-referrer">Download signed evidence</a>}
    </section>
  )
}
