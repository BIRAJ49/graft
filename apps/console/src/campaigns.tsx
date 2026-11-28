import { useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  api,
  get,
  retryable,
  sameOriginDownload,
  submission,
  type Schema,
  type Session,
  type Submission,
} from './api'
import { ErrorBox, Loading, PageHead, Pill, fmt, short } from './ui'
import { CampaignActions,AttemptHistory } from './workflow'
import { SignedEvidence, WorkloadEvidence } from './evidence'

function previewLabel(c: Schema<'CampaignSummary'> | Schema<'Campaign'>) {
  return c.preview_ready
    ? 'Ready'
    : c.preview_state === 'failed'
      ? 'Failed'
      : c.preview_state === 'running'
        ? 'Running'
        : 'Queued'
}

const canDraft = (s: Session) =>
  s.role === 'admin' || s.role === 'campaign_owner'
export function Campaigns({ session }: { session: Session }) {
  const q = useQuery({ queryKey: ['campaigns'], queryFn: api.campaigns })
  const rows = q.data ?? []
  return (
    <>
      <PageHead
        eyebrow="MIGRATION CONTROL"
        title="Campaigns"
        sub="Track reviewed dependency upgrades from source to verified deployment."
      >
        {canDraft(session) && (
          <Link className="primary" to="/campaigns/new">
            + New campaign
          </Link>
        )}
      </PageHead>
      {q.isPending ? (
        <Loading />
      ) : q.error ? (
        <ErrorBox error={q.error} retry={() => q.refetch()} />
      ) : (
        <>
          <div className="stats">
            <div>
              <small>Visible campaigns</small>
              <strong>{rows.length}</strong>
            </div>
            <div>
              <small>Preview ready</small>
              <strong>{rows.filter((x) => x.preview_ready).length}</strong>
            </div>
            <div>
              <small>Drafts</small>
              <strong>{rows.filter((x) => x.state === 'draft').length}</strong>
            </div>
          </div>
          <section className="panel">
            <div className="sectionhead">
              <h2>Campaign inventory</h2>
              <button onClick={() => q.refetch()}>Refresh</button>
            </div>
            {rows.length === 0 ? (
              <div className="empty">
                No campaigns visible to this identity.
              </div>
            ) : (
              <div className="tablewrap">
                <table>
                  <thead>
                    <tr>
                      <th>Campaign</th>
                      <th>State</th>
                      <th>Preview</th>
                      <th>Repositories</th>
                      <th>Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((c) => (
                      <tr key={c.id}>
                        <td>
                          <Link to={'/campaigns/' + c.id}>
                            {c.id.slice(0, 8)}
                          </Link>
                          <small>Revision {c.revision}</small>
                        </td>
                        <td>
                          <Pill value={c.state} />
                        </td>
                        <td>
                          {c.preview_ready ? (
                            <span className="green">Ready</span>
                          ) : (
                            previewLabel(c)
                          )}
                        </td>
                        <td>{c.preview_summary?.repositories ?? '—'}</td>
                        <td>{fmt(c.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </>
  )
}
type Scope = Schema<'TargetScope'>
type Draft = Schema<'CreateCampaign'>
export function Wizard({
  session,
  initial,
  revision,
  id,
}: {
  session: Session
  initial?: Draft
  revision?: number
  id?: string
}) {
  const qc = useQueryClient()
  const nav = useNavigate()
  const repos = useQuery({ queryKey: ['repos'], queryFn: api.repositories })
  const workloads = useQuery({
    queryKey: ['workloads', 'all'],
    queryFn: () => api.workloads(),
  })
  const settings = useQuery({
    queryKey: ['settings'],
    queryFn: () => get('/v1/settings'),
    enabled: canDraft(session),
  })
  const [seed, setSeed] = useState(initial?.seed_repo_id ?? 0)
  const [pr, setPr] = useState(initial?.seed_pr_number ?? 7)
  const [paths, setPaths] = useState<string[]>(initial?.selected_paths ?? [])
  const [hunks, setHunks] = useState<string[]>(initial?.selected_hunks ?? [])
  const [coordinate, setCoordinate] = useState(
    initial?.library_coordinate ?? 'example:client',
  )
  const [version, setVersion] = useState(initial?.target_version ?? '4.2.1')
  const [scope, setScope] = useState<Scope[]>(initial?.scope ?? [])
  const [validation, setValidation] = useState('')
  const [retryItem, setRetryItem] = useState<Submission<Draft> | null>(null)
  const busy = useRef(false)
  const candidate = useQuery({
    queryKey: ['seed', seed, pr],
    queryFn: () =>
      get('/v1/repositories/{repo}/pull-requests/{pr}/seed', {
        repo: seed,
        pr,
      }),
    enabled: seed > 0 && pr > 0,
    retry: false,
  })
  const m = useMutation({
    mutationFn: (s: Submission<Draft>) =>
      id
        ? api.update(id, {
            ...s,
            body: { ...s.body, expected_revision: revision! },
          })
        : api.create(s),
    onSuccess: async (c) => {
      qc.invalidateQueries({ queryKey: ['campaigns'] })
      qc.invalidateQueries({ queryKey: ['campaign', c.id] })
      qc.invalidateQueries({ queryKey: ['targets', c.id] })
      nav('/campaigns/' + c.id)
    },
    onSettled: () => {
      busy.current = false
    },
  })
  function send(item: Submission<Draft>) {
    if (busy.current) return
    busy.current = true
    setRetryItem(item)
    m.mutate(item)
  }
  function changeRepo(r: Schema<'Repository'>) {
    setScope((s) =>
      s.some((t) => t.repo_id === r.repo_id)
        ? s.filter((t) => t.repo_id !== r.repo_id)
        : [
            ...s,
            {
              repo_id: r.repo_id,
              branch: r.default_branch,
              build_profile: r.default_build_profile ?? '',
              required_checks: [],
              workload_ids: [],
              expected_workloads: [],
            },
          ],
    )
  }
  function patchScope(repo: number, fn: (x: Scope) => Scope) {
    setScope((s) => s.map((t) => (t.repo_id === repo ? fn(t) : t)))
  }
  function submit(e: FormEvent) {
    e.preventDefault()
    if (busy.current) return
    setValidation('')
    if (
      !candidate.data?.complete ||
      !paths.length ||
      !scope.length ||
      scope.some((s) => !s.build_profile || !s.branch) ||
      !/^[\w.-]+:[\w.-]+$/.test(coordinate) ||
      !version.trim() ||
      !settings.data
    ) {
      setValidation(
        'Select a complete reviewed seed, changed paths, Maven coordinate, version, and at least one target with a registered profile.',
      )
      return
    }
    const body: Draft = {
      ...initial,
      seed_repo_id: seed,
      seed_pr_number: pr,
      selected_paths: paths,
      library_coordinate: coordinate,
      target_version: version,
      scope,
      policy_digest: settings.data.policy_digest,
      ...(hunks.length ? { selected_hunks: hunks } : {}),
    }
    if (!hunks.length) delete body.selected_hunks
    if (
      retryItem &&
      m.error &&
      JSON.stringify(retryItem.body) === JSON.stringify(body)
    ) {
      send(retryItem)
      return
    }
    send(submission(body))
  }
  if (!canDraft(session))
    return (
      <ErrorBox
        error={
          new Error('Campaign creation requires an owner or administrator.')
        }
      />
    )
  if (repos.isPending || workloads.isPending || settings.isPending)
    return <Loading />
  if (repos.error || workloads.error || settings.error)
    return (
      <ErrorBox
        error={repos.error ?? workloads.error ?? settings.error}
        retry={() => {
          repos.refetch()
          workloads.refetch()
          settings.refetch()
        }}
      />
    )
  const eligible = (repos.data ?? []).filter((r) => r.enabled)
  return (
    <>
      <PageHead
        eyebrow="CAMPAIGNS / DRAFT"
        title={id ? 'Edit draft' : 'New campaign'}
        sub="Choose the reviewed migration and define the repositories to evaluate."
      />
      <form onSubmit={submit} className="formstack">
        <fieldset disabled={m.isPending}>
          <section className="panel formpanel">
            <h2>
              <b>01</b> Reviewed seed
            </h2>
            <div className="fields">
              <label>
                Seed repository
                <select
                  value={seed}
                  onChange={(e) => {
                    setSeed(+e.target.value)
                    setPaths([])
                    setHunks([])
                  }}
                >
                  <option value={0}>Choose repository</option>
                  {eligible.map((r) => (
                    <option key={r.repo_id} value={r.repo_id}>
                      {r.full_name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Merged pull request
                <input
                  type="number"
                  min="1"
                  value={pr}
                  onChange={(e) => {
                    setPr(+e.target.value)
                    setPaths([])
                    setHunks([])
                  }}
                />
              </label>
            </div>
            {candidate.isFetching && <Loading />}
            {candidate.error && (
              <ErrorBox
                error={candidate.error}
                retry={() => candidate.refetch()}
              />
            )}{' '}
            {candidate.data && (
              <>
                <p className="muted">
                  Recorded seed · {short(candidate.data.seed_before)} →{' '}
                  {short(candidate.data.seed_after)}
                </p>
                <div className="checklist">
                  {candidate.data.files.map((f) => (
                    <div key={f.path}>
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={paths.includes(f.path)}
                          onChange={(e) => {
                            setPaths((p) =>
                              e.target.checked
                                ? [...p, f.path]
                                : p.filter((x) => x !== f.path),
                            )
                            if (!e.target.checked)
                              setHunks((h) =>
                                h.filter((x) => !f.hunk_digests.includes(x)),
                              )
                          }}
                        />
                        {f.path}
                      </label>
                      {f.hunk_digests.map((h) => (
                        <div className="hunk" key={h}>
                          <code title={h}>{short(h)}</code> · reviewed hunk
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
                <small>
                  Whole selected files are submitted; explicit hunk narrowing is
                  not supported by the Week 2 fixture worker.
                  {hunks.length
                    ? ' Existing narrowed selection is preserved.'
                    : ''}
                </small>
              </>
            )}
          </section>
          <section className="panel formpanel">
            <h2>
              <b>02</b> Dependency
            </h2>
            <div className="fields">
              <label>
                Library coordinate
                <input
                  value={coordinate}
                  onChange={(e) => setCoordinate(e.target.value)}
                  placeholder="group:artifact"
                />
              </label>
              <label>
                Target version
                <input
                  value={version}
                  onChange={(e) => setVersion(e.target.value)}
                />
              </label>
            </div>
          </section>
          <section className="panel formpanel">
            <h2>
              <b>03</b> Repository scope
            </h2>
            <p>
              Choose targets with manage access, then configure the expected
              services and build profiles.
            </p>
            {eligible
              .filter((r) => r.access === 'manage')
              .map((r) => (
                <div key={r.repo_id} className="targetoption">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={scope.some((t) => t.repo_id === r.repo_id)}
                      onChange={() => changeRepo(r)}
                    />
                    <strong>{r.full_name}</strong>
                    <span className="muted">{r.owner_team}</span>
                  </label>
                  {scope
                    .filter((t) => t.repo_id === r.repo_id)
                    .map((t) => (
                      <ScopeForm
                        key={r.repo_id}
                        t={t}
                        workloads={(workloads.data ?? []).filter(
                          (w) => w.repo_id === r.repo_id,
                        )}
                        patch={(fn) => patchScope(r.repo_id, fn)}
                      />
                    ))}
                </div>
              ))}
          </section>
        </fieldset>
        {validation && <ErrorBox error={new Error(validation)} />}{' '}
        {m.error && (
          <ErrorBox
            error={m.error}
            retry={
              retryItem && retryable(m.error)
                ? () => send(retryItem)
                : undefined
            }
          />
        )}
        <div className="formactions">
          <Link to={id ? '/campaigns/' + id : '/campaigns'}>Cancel</Link>
          <button className="primary" type="submit" disabled={m.isPending}>
            {m.isPending ? 'Saving…' : id ? 'Save draft' : 'Create draft'}
          </button>
        </div>
      </form>
    </>
  )
}
function ScopeForm({
  t,
  workloads,
  patch,
}: {
  t: Scope
  workloads: Schema<'Workload'>[]
  patch: (fn: (t: Scope) => Scope) => void
}) {
  const q = useQuery({
    queryKey: ['profiles', t.repo_id],
    queryFn: () => api.profiles(t.repo_id),
  })
  const [service, setService] = useState('')
  const [env, setEnv] = useState('production')
  const [checks, setChecks] = useState(
    JSON.stringify(t.required_checks, null, 2),
  )
  const [checkError, setCheckError] = useState('')
  return (
    <div className="scopeform">
      <div className="fields">
        <label>
          Branch
          <input
            value={t.branch}
            onChange={(e) => patch((x) => ({ ...x, branch: e.target.value }))}
          />
        </label>
        <label>
          Build profile
          <select
            value={t.build_profile}
            onChange={(e) =>
              patch((x) => ({ ...x, build_profile: e.target.value }))
            }
          >
            <option value="">Select profile</option>
            {(q.data ?? []).map((p) => (
              <option key={p.digest} value={p.digest}>
                {short(p.digest)} · {p.manifest.modules.join(', ')}
              </option>
            ))}
          </select>
        </label>
      </div>
      {q.error && <ErrorBox error={q.error} retry={() => q.refetch()} />}
      <div className="eyebrow">EXPECTED WORKLOADS</div>
      {workloads
        .filter((w) => w.state === 'active' || t.workload_ids.includes(w.id))
        .map((w) => (
          <label className="check" key={w.id}>
            <input
              type="checkbox"
              checked={t.workload_ids.includes(w.id)}
              onChange={(e) =>
                patch((x) => {
                  const expected = x.expected_workloads.filter(
                    (y) =>
                      y.workload_id !== w.id &&
                      !(
                        y.inventory_key === w.service &&
                        y.environment === w.environment
                      ),
                  )
                  return {
                    ...x,
                    workload_ids: e.target.checked
                      ? [...x.workload_ids, w.id]
                      : x.workload_ids.filter((i) => i !== w.id),
                    expected_workloads: e.target.checked
                      ? [
                          ...expected,
                          {
                            inventory_key: w.service,
                            environment: w.environment,
                            workload_id: w.id,
                          },
                        ]
                      : expected,
                  }
                })
              }
            />
            {w.service} · {w.environment}{' '}
            {w.state === 'retired' ? '(retired)' : ''}
          </label>
        ))}
      {t.expected_workloads
        .filter((w) => !w.workload_id)
        .map((w) => (
          <div className="gaprow" key={w.inventory_key + w.environment}>
            {w.inventory_key} · {w.environment} <Pill value="unknown" />
            <button
              type="button"
              onClick={() =>
                patch((x) => ({
                  ...x,
                  expected_workloads: x.expected_workloads.filter(
                    (y) => y !== w,
                  ),
                }))
              }
            >
              Remove
            </button>
          </div>
        ))}
      <div className="fields">
        <label>
          Unmapped service
          <input
            value={service}
            onChange={(e) => setService(e.target.value)}
            placeholder="service-name"
          />
        </label>
        <label>
          Environment
          <input value={env} onChange={(e) => setEnv(e.target.value)} />
        </label>
        <button
          type="button"
          onClick={() => {
            if (
              service.trim() &&
              env.trim() &&
              !t.expected_workloads.some(
                (w) => w.inventory_key === service && w.environment === env,
              )
            ) {
              patch((x) => ({
                ...x,
                expected_workloads: [
                  ...x.expected_workloads,
                  { inventory_key: service, environment: env },
                ],
              }))
              setService('')
            }
          }}
        >
          Add gap
        </button>
      </div>
      <details>
        <summary>Required CI checks ({t.required_checks.length})</summary>
        <label>
          Required check definitions (JSON)
          <textarea
            value={checks}
            onChange={(e) => {
              setChecks(e.target.value)
              try {
                const parsed = JSON.parse(e.target.value)
                if (!Array.isArray(parsed)) throw Error()
                patch((x) => ({ ...x, required_checks: parsed }))
                e.target.setCustomValidity('')
                setCheckError('')
              } catch {
                const message = 'Enter a valid JSON array of check definitions.'
                e.target.setCustomValidity(message)
                setCheckError(message)
              }
            }}
          />
        </label>
        {checkError && <span role="alert">{checkError}</span>}
      </details>
    </div>
  )
}
export function Edit({ session }: { session: Session }) {
  const id = useParams().id!
  const c = useQuery({
    queryKey: ['campaign', id],
    queryFn: () => get('/v1/campaigns/{id}', { id }),
  })
  const ts = useQuery({
    queryKey: ['targets', id],
    queryFn: () => api.targets(id),
  })
  const ws = useQuery({
    queryKey: ['workloads', 'all'],
    queryFn: () => api.workloads(),
  })
  if (c.isPending || ts.isPending || ws.isPending) return <Loading />
  if (c.error || ts.error || ws.error)
    return <ErrorBox error={c.error ?? ts.error ?? ws.error} />
  const d = c.data
  if (
    d.view !== 'seed' ||
    d.state !== 'draft' ||
    d.can_edit === false ||
    !canDraft(session)
  )
    return (
      <ErrorBox
        error={new Error('Draft editing is unavailable for this identity.')}
      />
    )
  const workloads = new Map(ws.data.map((w) => [w.id, w]))
  if (ts.data.some((t) => t.workload_ids.some((id) => !workloads.has(id))))
    return (
      <ErrorBox
        error={
          new Error(
            'A workload binding is unavailable. Refresh the draft before editing.',
          )
        }
        retry={() => {
          ts.refetch()
          ws.refetch()
        }}
      />
    )
  const scope = ts.data.map((t) => ({
    ...{
      repo_id: t.repo_id,
      branch: t.branch,
      build_profile: t.build_profile,
      required_checks: t.required_checks,
      workload_ids: t.workload_ids,
    },
    expected_workloads: [
      ...t.unmapped_workloads,
      ...t.workload_ids.map((id) => {
        const w = workloads.get(id)!
        return {
          inventory_key: w.service,
          environment: w.environment,
          workload_id: id,
        }
      }),
    ],
  }))
  return (
    <Wizard
      key={d.id + d.revision}
      session={session}
      id={id}
      revision={d.revision}
      initial={{
        seed_repo_id: d.seed_repo_id,
        seed_pr_number: d.seed_pr_number,
        selected_paths: d.selected_paths,
        selected_hunks: d.selected_hunks,
        library_coordinate: d.library_coordinate,
        target_version: d.target_version,
        policy_digest: d.policy_digest,
        predecessor_id: d.predecessor_id,
        fix_criteria: d.requested_fix_criteria,
        scope,
      }}
    />
  )
}
export function Detail({ session }: { session: Session }) {
  const id = useParams().id!
  const c = useQuery({
    queryKey: ['campaign', id],
    queryFn: () => get('/v1/campaigns/{id}', { id }),
    refetchInterval: (q) =>
      q.state.data?.state !== 'closed' && (q.state.data?.preview_ready || q.state.data?.preview_state === 'failed')
        ? false
        : 3000,
  })
  const targets = useQuery({
    queryKey: ['targets', id],
    queryFn: () => api.targets(id),
    refetchInterval: 3000,
  })
  const d = c.data
  const access = useQuery({queryKey:['repos'],queryFn:api.repositories})
  const managed = !!access.data && !!targets.data && targets.data.every(t=>access.data.some(r=>r.repo_id===t.repo_id&&r.access==='manage')) && d?.view==='seed' && !!d.preview_digest
  const criteria = useQuery({
    queryKey: [
      'criteria',
      id,
      d?.view === 'seed' ? d.preview_digest : undefined,
    ],
    queryFn: () => get('/v1/campaigns/{id}/preview/fix-criteria', { id }),
    enabled: d?.view === 'seed' && !!d.preview_digest,
  })
  if (c.isPending || targets.isPending) return <Loading />
  if (c.error || targets.error)
    return (
      <ErrorBox
        error={c.error ?? targets.error}
        retry={() => {
          c.refetch()
          targets.refetch()
        }}
      />
    )
  if (!d) return null
  return (
    <>
      <Link to="/campaigns" className="back">
        ← Campaigns
      </Link>
      <PageHead
        eyebrow="CAMPAIGN DETAIL"
        title={
          d.view === 'seed'
            ? d.library_coordinate + ' → ' + d.target_version
            : 'Campaign ' + id.slice(0, 8)
        }
        sub={
          'Revision ' +
          d.revision +
          ' · Preview ' +
          (d.preview_ready ? 'resolved' : previewLabel(d).toLowerCase())
        }
      >
        {canDraft(session) &&
          d.view === 'seed' &&
          d.state === 'draft' &&
          d.can_edit !== false && (
            <Link className="primary" to={'/campaigns/' + id + '/edit'}>
              Edit draft
            </Link>
          )}
      </PageHead>
      <CampaignActions campaign={d} session={session} manage={managed || (d.view==='seed' && d.can_edit===true)}/>
      {d.view === 'seed' && d.scope_digest && (
        <SignedEvidence campaign={id} revision={d.revision} captureAllowed={managed && canDraft(session)} />
      )}
      {d.preview_state === 'failed' && (
        <ErrorBox
          error={
            new Error(
              'Preview failed. Check the selected seed, build profiles and worker output before editing or rerunning.',
            )
          }
        />
      )}
      <div className="stats">
        <div>
          <small>Visible repositories</small>
          <strong>{targets.data.length}</strong>
        </div>
        <div>
          <small>Applicable</small>
          <strong>
            {targets.data.filter((t) => t.decision === 'applicable').length}
          </strong>
        </div>
        <div>
          <small>Needs review</small>
          <strong>
            {targets.data.filter((t) => t.decision === 'needs_review').length}
          </strong>
        </div>
      </div>
      {d.view === 'seed' && (
        <section className="panel formpanel">
          <h2>Reviewed seed</h2>
          <p>
            Repository {d.seed_repo_id} · PR #{d.seed_pr_number}
          </p>
          <div className="meta">
            <span>
              Source{' '}
              <code>
                {short(d.seed_before)} → {short(d.seed_after)}
              </code>
            </span>
            <span>
              Preview{' '}
              <code title={d.preview_digest}>{short(d.preview_digest)}</code>
            </span>
            <Pill value={d.state} />
          </div>
          {d.selected_paths.map((p) => (
            <code className="path" key={p}>
              {p}
            </code>
          ))}
          {criteria.data && (
            <details>
              <summary>Approved fix criteria</summary>
              <pre>{JSON.stringify(criteria.data.fix_criteria, null, 2)}</pre>
            </details>
          )}
          {criteria.error && (
            <ErrorBox error={criteria.error} retry={() => criteria.refetch()} />
          )}
        </section>
      )}
      <section className="panel">
        <div className="sectionhead">
          <h2>Target decisions</h2>
          <button
            onClick={() => {
              c.refetch()
              targets.refetch()
            }}
          >
            Refresh preview
          </button>
        </div>
        {targets.data.map((t) => (
          <TargetCard
            key={t.repo_id}
            id={id}
            t={t}
            digest={d.view === 'seed' ? d.preview_digest : undefined}
            session={session} active={d.state==='active'} manage={!!access.data?.some(r=>r.repo_id===t.repo_id&&r.access==='manage')} review={session.role!=='viewer'&&!!access.data?.some(r=>r.repo_id===t.repo_id&&['review','manage'].includes(r.access))}
          />
        ))}
      </section>
      <p className="footnote">
        Source decisions, verification and draft publication are not deployment coverage.
      </p>
    </>
  )
}
function TargetCard({
  t,
  id,
  digest,session,active,manage,review,
}: {
  session:Session;active:boolean;manage:boolean;review:boolean
  t: Schema<'Target'>
  id: string
  digest?: string
}) {
  const [kind, setKind] = useState<'index' | 'failure_report' | null>(null)
  const a = useQuery({
    queryKey: ['artifact', id, t.repo_id, digest, kind],
    queryFn: () =>
      get(
        '/v1/campaigns/{id}/targets/{repo}/preview-artifacts/{kind}',
        { id, repo: t.repo_id, kind: kind! },
        { preview_digest: digest! },
      ),
    enabled: !!digest && !!kind,
    staleTime: 0,
  })
  const download = a.data
    ? sameOriginDownload(a.data.download_url, window.location.origin)
    : undefined
  function load(next: 'index' | 'failure_report') {
    if (kind === next) {
      void a.refetch()
    } else {
      setKind(next)
    }
  }
  return (
    <article className="targetcard">
      <div className="targettitle">
        <div>
          <h3>{t.full_name}</h3>
          <small>
            {t.branch} · {t.owner_team} · profile {short(t.build_profile)}
          </small>
        </div>
        <Pill value={t.decision} />
      </div>
      <p>{t.decision_evidence.summary}</p>
      {t.decision_evidence.sites.map((s, i) => (
        <div className="reason" key={i}>
          <strong>{s.reason.replaceAll('_', ' ')}</strong> · {s.module}
          <small>
            {s.path} {s.symbol}
          </small>
        </div>
      ))}
      {t.mapping_gap && (
        <div className="gaprow">
          Reporter mapping gap{' '}
          {t.unmapped_workloads.map((w) => (
            <span key={w.inventory_key + w.environment}>
              {w.inventory_key} · {w.environment}
            </span>
          ))}
        </div>
      )}
      {t.workloads.map((w) => (
        <WorkloadEvidence key={w.workload_id} campaign={id} repo={t.repo_id} workload={w}
          assessments={!!digest && t.current_attempt !== undefined} />
      ))}
      <div className="artifactbuttons">
        {digest && t.decision_evidence.artifacts.index && (
          <button onClick={() => load('index')}>Typed index</button>
        )}
        {digest && t.decision_evidence.artifacts.failure_report && (
          <button onClick={() => load('failure_report')}>
            Failure evidence
          </button>
        )}
        {a.isFetching && kind && <span role="status">Resolving…</span>}
        {download && (
          <a href={download} download referrerPolicy="no-referrer">
            Download {kind?.replaceAll('_', ' ')} JSON ↗
          </a>
        )}
      </div>
      {a.error && <ErrorBox error={a.error} retry={() => a.refetch()} />}
      {(digest||review) && t.current_attempt && <AttemptHistory id={id} repo={t.repo_id} session={session} active={active} manage={manage} review={review} artifactAccess={!!digest}/>}
    </article>
  )
}
