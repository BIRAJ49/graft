import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  api,
  command,
  submission,
  type Schema,
  type Session,
  type Submission,
} from './api'
import { ErrorBox, Loading, PageHead, Pill, short } from './ui'

export function Workloads({ session }: { session: Session }) {
  const qc = useQueryClient()
  const q = useQuery({
    queryKey: ['workloads', 'all'],
    queryFn: () => api.workloads(),
  })
  const r = useQuery({ queryKey: ['repos'], queryFn: api.repositories })
  const [open, setOpen] = useState(false)
  return (
    <>
      <PageHead
        eyebrow="INVENTORY"
        title="Workloads"
        sub="Reporter bindings, freshness and service lifecycle."
      >
        {session.role === 'admin' && (
          <button className="primary" onClick={() => setOpen(!open)}>
            + Register workload
          </button>
        )}
      </PageHead>
      {open && r.data && (
        <Register
          repos={r.data.filter((x) => x.access === 'manage' && x.enabled)}
          done={() => {
            setOpen(false)
            qc.invalidateQueries({ queryKey: ['workloads'] })
          }}
        />
      )}
      {q.isPending || r.isPending ? (
        <Loading />
      ) : q.error || r.error ? (
        <ErrorBox
          error={q.error ?? r.error}
          retry={() => {
            q.refetch()
            r.refetch()
          }}
        />
      ) : (
        <section className="panel">
          <div className="sectionhead">
            <h2>Registered services</h2>
            <button onClick={() => q.refetch()}>Refresh</button>
          </div>
          {!q.data.length && (
            <div className="empty">No registered workload bindings.</div>
          )}
          {q.data.map((w) => (
            <WorkloadRow
              key={w.id + w.config_revision}
              w={w}
              repo={
                r.data?.find((x) => x.repo_id === w.repo_id)?.full_name ??
                String(w.repo_id)
              }
              admin={
                session.role === 'admin' &&
                r.data?.some(
                  (x) => x.repo_id === w.repo_id && x.access === 'manage',
                ) === true
              }
            />
          ))}
        </section>
      )}
      <p className="footnote">
        Unmapped expected services appear on each campaign's target detail.
        Retirement preserves the historical workload binding and denominator.
      </p>
    </>
  )
}
function Register({
  repos,
  done,
}: {
  repos: Schema<'Repository'>[]
  done: () => void
}) {
  const [repo, setRepo] = useState(0)
  const [profile, setProfile] = useState('')
  const [module, setModule] = useState('')
  const q = useQuery({
    queryKey: ['profiles', repo],
    queryFn: () => api.profiles(repo),
    enabled: repo > 0,
  })
  const [service, setService] = useState('')
  const [environment, setEnvironment] = useState('production')
  const [identity, setIdentity] = useState('')
  const [issuer, setIssuer] = useState('https://reporter.graft.example.invalid')
  const [age, setAge] = useState(300)
  const item = useRef<Submission<Schema<'WorkloadRegistration'>> | null>(null)
  const busy = useRef(false)
  const m = useMutation({
    mutationFn: (s: Submission<Schema<'WorkloadRegistration'>>) =>
      command<Schema<'Workload'>, Schema<'WorkloadRegistration'>>(
        '/v1/workloads',
        'POST',
        s,
      ),
    onSuccess: done,
    onSettled: () => {
      busy.current = false
    },
  })
  return (
    <form
      className="panel formpanel"
      onSubmit={(e) => {
        e.preventDefault()
        if (busy.current) return
        busy.current = true
        const body = {
          repo_id: repo,
          service,
          environment,
          reporter_identity: identity,
          reporter_issuer: issuer,
          max_age_seconds: age,
          build_module: module,
          build_profile_digest: profile,
        }
        if (
          !item.current ||
          JSON.stringify(body) !== JSON.stringify(item.current.body)
        )
          item.current = submission(body)
        m.mutate(item.current)
      }}
    >
      <h2>Register service binding</h2>
      <fieldset disabled={m.isPending}>
        <div className="fields">
          <label>
            Repository
            <select
              required
              value={repo || ''}
              onChange={(e) => {
                setRepo(+e.target.value)
                setProfile('')
                setModule('')
              }}
            >
              <option value="">Select repository</option>
              {repos.map((r) => (
                <option value={r.repo_id} key={r.repo_id}>
                  {r.full_name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Profile
            <select
              required
              value={profile}
              onChange={(e) => {
                setProfile(e.target.value)
                setModule('')
              }}
            >
              <option value="">Select profile</option>
              {q.data?.map((p) => (
                <option key={p.digest} value={p.digest}>
                  {short(p.digest)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Module
            <select
              required
              value={module}
              onChange={(e) => setModule(e.target.value)}
            >
              <option value="">Select module</option>
              {q.data
                ?.find((p) => p.digest === profile)
                ?.manifest.modules.map((m) => (
                  <option key={m}>{m}</option>
                ))}
            </select>
          </label>
          <label>
            Service
            <input
              required
              value={service}
              onChange={(e) => setService(e.target.value)}
            />
          </label>
          <label>
            Environment
            <input
              required
              value={environment}
              onChange={(e) => setEnvironment(e.target.value)}
            />
          </label>
          <label>
            Reporter subject
            <input
              required
              value={identity}
              onChange={(e) => setIdentity(e.target.value)}
            />
          </label>
          <label>
            Reporter issuer
            <input
              required
              type="url"
              value={issuer}
              onChange={(e) => setIssuer(e.target.value)}
            />
          </label>
          <label>
            Freshness (seconds)
            <input
              required
              type="number"
              min={60}
              max={2592000}
              value={age}
              onChange={(e) => setAge(+e.target.value)}
            />
          </label>
        </div>
        <button type="submit" className="primary">
          Register
        </button>
      </fieldset>
      {m.error && <ErrorBox error={m.error} />}
    </form>
  )
}
function WorkloadRow({
  w,
  repo,
  admin,
}: {
  w: Schema<'Workload'>
  repo: string
  admin: boolean
}) {
  const qc = useQueryClient()
  const [age, setAge] = useState(w.max_age_seconds)
  const [reason, setReason] = useState('')
  const [mode, setMode] = useState<'update' | 'retire' | null>(null)
  const last = useRef<{
    mode: string
    item: Submission<Schema<'UpdateWorkload'> | Schema<'RetireWorkload'>>
  } | null>(null)
  const busy = useRef(false)
  const m = useMutation({
    mutationFn: ({
      mode,
      item,
    }: {
      mode: string
      item: Submission<Schema<'UpdateWorkload'> | Schema<'RetireWorkload'>>
    }) =>
      command<Schema<'Workload'>, typeof item.body>(
        '/v1/workloads/' + w.id + (mode === 'retire' ? '/retirement' : ''),
        mode === 'retire' ? 'POST' : 'PATCH',
        item,
      ),
    onSuccess: () => {
      setMode(null)
      qc.invalidateQueries({ queryKey: ['workloads'] })
      qc.invalidateQueries({ queryKey: ['targets'] })
    },
    onSettled: () => {
      busy.current = false
    },
  })
  return (
    <article className="targetcard">
      <div className="targettitle">
        <div>
          <h3>
            {w.service} · {w.environment}
          </h3>
          <small>
            {repo} · module {w.build_module} · profile{' '}
            {short(w.build_profile_digest)}
          </small>
        </div>
        <Pill value={w.state} />
      </div>
      <p>
        Freshness: {w.max_age_seconds}s · Reporter generation {w.generation} ·
        Configuration revision {w.config_revision}
      </p>
      <small>
        {w.reporter_identity} · {w.reporter_issuer}
      </small>
      {w.retirement_reason && <p>Retired: {w.retirement_reason}</p>}
      {admin && w.state === 'active' && (
        <div className="artifactbuttons">
          <button onClick={() => setMode('update')}>Update freshness</button>
          <button onClick={() => setMode('retire')}>Retire workload</button>
        </div>
      )}
      {mode && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (busy.current) return
            busy.current = true
            const body = {
              expected_revision: w.config_revision,
              reason,
              ...(mode === 'update' ? { max_age_seconds: age } : {}),
            }
            if (
              !last.current ||
              last.current.mode !== mode ||
              JSON.stringify(last.current.item.body) !== JSON.stringify(body)
            )
              last.current = { mode, item: submission(body) }
            m.mutate(last.current)
          }}
        >
          <fieldset disabled={m.isPending}>
            <div className="fields">
              {mode === 'update' && (
                <label>
                  Freshness seconds
                  <input
                    type="number"
                    min={60}
                    max={2592000}
                    value={age}
                    onChange={(e) => setAge(+e.target.value)}
                  />
                </label>
              )}
              <label>
                Reason
                <input
                  required
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
            </div>
            {mode === 'retire' && (
              <p className="reason">
                Retirement is permanent and revokes the reporter. Existing
                campaign mappings remain.
              </p>
            )}
            <button className="primary">
              {mode === 'retire' ? 'Confirm retirement' : 'Save freshness'}
            </button>{' '}
            <button type="button" onClick={() => setMode(null)}>
              Cancel
            </button>
          </fieldset>
        </form>
      )}
      {m.error && <ErrorBox error={m.error} />}
    </article>
  )
}
