import React, { useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  BrowserRouter,
  Navigate,
  NavLink,
  Route,
  Routes,
  useNavigate,
} from 'react-router-dom'
import {
  QueryClient,
  QueryClientProvider,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import {
  ApiError,
  readSession,
  retryable,
  signIn,
  tenantChoices,selectTenant,logout,
  type Fixture,
  type Session,
} from './api'
import { Campaigns, Detail, Edit, Wizard } from './campaigns'
import { ErrorBox, Loading } from './ui'
import { Workloads } from './workloads'
import { Integrations,Access,Settings } from './settings'
import {BundleCatalog} from './workflow'
import './style.css'

const showDev = import.meta.env.DEV && import.meta.env.VITE_GRAFT_DEV_LOGIN!=='false'

const client = new QueryClient({
  defaultOptions: {
    queries: { retry: (n, e) => n < 1 && retryable(e), staleTime: 5000 },
    mutations: { retry: (n, e) => n < 1 && retryable(e) },
  },
})

function Login({ onLogin }: { onLogin: (s: Session) => void }) {
  const [role, setRole] = useState<Fixture>('owner')
  const m = useMutation({ mutationFn: signIn, onSuccess: onLogin })
  return (
    <div className="login">
      <div className="loginbox">
        <div className="brand">
          <i>G</i> Graft
        </div>
        <h1>Sign in to your workspace</h1>
        <p>
          {showDev ? "Recorded provider and local development identities." : "Use your organization’s approved enterprise identity provider."}
        </p>
        <a className="primary" href="/v1/auth/login">Sign in with enterprise identity</a>
        {showDev&&<><label>
          Development identity
          <select
            value={role}
            onChange={(e) => setRole(e.target.value as Fixture)}
          >
            {['owner', 'admin', 'maintainer', 'viewer', 'other-owner','other-admin','shared-admin'].map(
              (r) => (
                <option key={r}>{r}</option>
              ),
            )}
          </select>
        </label>
        <button
          className="primary"
          onClick={() => m.mutate(role)}
          disabled={m.isPending}
        >
          {m.isPending ? 'Signing in…' : 'Sign in'}
        </button>
        {m.error && <ErrorBox error={m.error} />}</>}
      </div>
    </div>
  )
}
function TenantPicker({done,cancel}:{done:(s:Session)=>void,cancel?:()=>void}){
 const q=useQuery({queryKey:['tenant-choices'],queryFn:tenantChoices,retry:false,staleTime:0})
 const m=useMutation({mutationFn:selectTenant,onSuccess:done,retry:false})
 const out=useMutation({mutationFn:logout,onSuccess:()=>location.assign('/')})
 return <div className="login"><div className="loginbox"><h1>Select organization</h1><p>Choose an authorized Graft tenant.</p>{q.isPending?<Loading/>:q.error?<ErrorBox error={q.error} retry={()=>q.refetch()}/>:q.data.tenants.map(t=><button key={t.tenant_id} disabled={m.isPending} onClick={()=>m.mutate(t.tenant_id)}>{t.name}</button>)}{m.error&&<ErrorBox error={m.error} retry={()=>location.reload()}/>}<button onClick={()=>out.mutate()}>Sign out</button>{out.error&&<ErrorBox error={out.error}/>} {cancel&&<button onClick={cancel}>Cancel</button>}</div></div>
}
function Shell() {
  const qc = useQueryClient()
  const q = useQuery({
    queryKey: ['session'],
    queryFn: readSession,
    retry: false,
  })
  const [switching, setSwitching] = useState(false)
  const [choosing,setChoosing]=useState(false)
  const out=useMutation({mutationFn:logout,onSuccess:()=>{qc.clear();location.assign('/')},retry:false})
  const nav = useNavigate()
  const signed = (s: Session) => {
    qc.clear()
    qc.setQueryData(['session'], s)
    setSwitching(false)
    setChoosing(false)
    nav('/campaigns')
  }
  if (q.isPending && !switching) return <Loading />
  if (switching || (q.error instanceof ApiError && q.error.status === 401))
    return <Login onLogin={signed} />
  if (choosing||(q.error instanceof ApiError&&q.error.code==='tenant_required')) return <TenantPicker done={signed} cancel={q.data?()=>setChoosing(false):undefined}/>
  if (q.error) return <ErrorBox error={q.error} retry={() => q.refetch()} />
  if (!q.data) return <Login onLogin={signed} />
  const s = q.data
  return (
    <div className="shell">
      <aside>
        <div className="brand">
          <i>G</i> Graft<span> / console</span>
        </div>
        <div className="navlabel">WORKSPACE</div>
        <NavLink to="/campaigns">▤ &nbsp; Campaigns</NavLink>
        <NavLink to="/workloads">▦ &nbsp; Workloads</NavLink>
        {(s.role==='admin'||s.role==='campaign_owner')&&<><div className="navlabel">SETTINGS</div><NavLink to="/settings">Policy</NavLink><NavLink to="/settings/bundles">Engine bundles</NavLink></>}
        {s.role==='admin'&&<><NavLink to="/settings/integrations">Integrations</NavLink><NavLink to="/settings/access">Repository access</NavLink></>}
        <div className="navlabel">ENVIRONMENT</div>
        <div className="local">● &nbsp; Organization session</div>
        <button onClick={()=>setChoosing(true)}>Change organization</button>
        <button onClick={()=>out.mutate()} disabled={out.isPending}>Sign out</button>
        {out.error&&<ErrorBox error={out.error}/>}
        <div className="sidebarfoot">
          <div className="avatar">{s.role[0].toUpperCase()}</div>
          <div>
            <strong>{s.subject}</strong>
            <small>{s.role.replaceAll('_', ' ')}</small>
          </div>
          {showDev&&<button className="small" onClick={() => setSwitching(true)}>
            Switch
          </button>}
        </div>
      </aside>
      <main>
        <div className="topbar">
          Workspace <span>/</span> Migration management{' '}
          <span className="ml-auto">Graft console</span>
        </div>
        <div className="content">
          <Routes>
            <Route path="/campaigns" element={<Campaigns session={s} />} />
            <Route path="/campaigns/new" element={<Wizard session={s} />} />
            <Route path="/campaigns/:id" element={<Detail session={s} />} />
            <Route path="/campaigns/:id/edit" element={<Edit session={s} />} />
            <Route path="/workloads" element={<Workloads session={s} />} />
            <Route path="/settings" element={<Settings session={s}/>}/><Route path="/settings/bundles" element={<BundleCatalog/>}/>
            <Route path="/settings/integrations" element={<Integrations session={s}/>}/>
            <Route path="/settings/access" element={<Access session={s}/>}/>
            <Route path="*" element={<Navigate to="/campaigns" replace />} />
          </Routes>
        </div>
      </main>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <Shell />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
)
