import { useEffect, useRef, useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { Activity as ActivityIcon, AlertCircle, ArrowDownToLine, Bell, BookOpen, BriefcaseBusiness, ChartNoAxesCombined, CheckCircle2, ChevronRight, ClipboardList, Eye, FileText, GraduationCap, LayoutDashboard, Lock, LogOut, Menu, Pencil, Plus, RefreshCw, Search, Settings, ShieldCheck, Trash2, UserRound, X } from 'lucide-react'
import api from './api'

const categories = [
  ['PUBLICATION','Research publication'],['BOOK','Book / Chapter'],['SEMINAR','Seminar / Conference'],['FDP','FDP / Workshop'],['PROJECT','Research / Academic project'],['TEACHING','Teaching activity'],['PATENT','Patent'],['AWARD','Award / Recognition'],['SERVICE','Institutional / Community service'],['OTHER','Other achievement']
]
const roleLabel = { FACULTY:'Faculty member', HOD:'HOD / Reviewer', ADMIN:'University administrator' }
const fmtDate = (v) => v ? new Date(v).toLocaleDateString('en-IN') : '—'
const fmtDateTime = (v) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleString('en-IN', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })
}
const extractNotificationList = (payload) => Array.isArray(payload) ? payload : (Array.isArray(payload?.results) ? payload.results : [])
const notificationTypeBadge = (n) => {
  const code = n?.notification_type || 'GENERAL'
  const toneMap = {
    ACTIVITY_VERIFICATION: 'good',
    APPRAISAL_SUBMITTED: 'info',
    REVIEW_PENDING: 'warn',
    APPRAISAL_REVIEW: 'orange',
    GENERAL: 'neutral',
  }
  const fallbackLabelMap = {
    ACTIVITY_VERIFICATION: 'Activity verification',
    APPRAISAL_SUBMITTED: 'Appraisal submission',
    REVIEW_PENDING: 'Review request',
    APPRAISAL_REVIEW: 'Appraisal decision',
    GENERAL: 'General update',
  }
  return {
    label: n?.type_label || fallbackLabelMap[code] || 'General update',
    cls: toneMap[code] || 'neutral',
  }
}
const moneyOrScore = (v) => Number(v || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })
const evidenceUploadMaxMb = Number(import.meta.env.VITE_EVIDENCE_UPLOAD_MAX_MB || 10)
const allowedEvidenceMimeByExt = {
  pdf: ['application/pdf', 'application/x-pdf'],
  png: ['image/png', 'image/x-png'],
  jpg: ['image/jpeg', 'image/jpg', 'image/pjpeg'],
  jpeg: ['image/jpeg', 'image/jpg', 'image/pjpeg'],
}
const evidenceTypeLabel = (itemOrName) => {
  if (itemOrName && typeof itemOrName === 'object' && itemOrName.file_type) return itemOrName.file_type
  const name = typeof itemOrName === 'string' ? itemOrName : (itemOrName?.original_name || itemOrName?.name || '')
  const ext = name.includes('.') ? name.split('.').pop().toLowerCase() : ''
  if (ext === 'jpg' || ext === 'jpeg') return 'JPEG'
  if (ext === 'pdf' || ext === 'png') return ext.toUpperCase()
  return ext ? ext.toUpperCase() : 'FILE'
}
const isEvidencePreviewable = (ev) => {
  if (typeof ev?.previewable === 'boolean') return ev.previewable
  const label = evidenceTypeLabel(ev)
  return ['PDF', 'PNG', 'JPEG'].includes(label)
}
const validateEvidenceFile = (file) => {
  const name = file?.name || 'file'
  const ext = name.includes('.') ? name.split('.').pop().toLowerCase() : ''
  if (!allowedEvidenceMimeByExt[ext]) {
    return `"${name}": Only PDF, PNG, JPG, and JPEG files are supported.`
  }
  const declared = (file.type || '').split(';')[0].trim().toLowerCase()
  if (declared && declared !== 'application/octet-stream' && !allowedEvidenceMimeByExt[ext].includes(declared)) {
    return `"${name}": File content type (${declared}) does not match .${ext}.`
  }
  if (!file.size || file.size <= 0) {
    return `"${name}": Uploaded file cannot be empty.`
  }
  if (file.size > evidenceUploadMaxMb * 1024 * 1024) {
    return `"${name}": File must be ${evidenceUploadMaxMb} MB or smaller.`
  }
  return null
}
const isCrossOriginApiBase = (rawBaseUrl) => {
  const baseUrl = String(rawBaseUrl || '').trim()
  if (!/^https?:\/\//i.test(baseUrl) || typeof window === 'undefined' || !window.location?.origin) {
    return false
  }
  try {
    return new URL(baseUrl).origin !== window.location.origin
  } catch {
    return false
  }
}

const registrationMetaFields = new Set([
  'detail',
  'code',
  'retry_after',
  'remaining_seconds',
  'remaining_attempts',
  'failed_attempts',
  'max_attempts',
  'cooldown_active',
  'cooldown_seconds',
])

const formatValidationEntries = (data, labelMap = null) => {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return ''
  const messages = Object.entries(data)
    .filter(([field]) => !registrationMetaFields.has(field))
    .flatMap(([field, value]) => {
      const items = (Array.isArray(value) ? value : [value])
        .filter((message) => message !== null && message !== undefined && message !== '')
        .map((message) => (typeof message === 'string' ? message.trim() : JSON.stringify(message)))
        .filter(Boolean)
      if (!items.length) return []
      if (!labelMap) {
        return items.map((message) => `${field}: ${message}`)
      }
      if (field === 'username' && items.some((msg) => /already exists|already taken/i.test(msg))) {
        return [`Username unavailable: ${items.join(' ')}`]
      }
      if (field === 'email') {
        const prefix = items.some((msg) => /already exists/i.test(msg)) ? 'Email already registered' : 'Invalid email'
        return [`${prefix}: ${items.join(' ')}`]
      }
      if (field === 'password') {
        return [`Invalid password: ${items.join(' ')}`]
      }
      if (field === 'non_field_errors') {
        return items
      }
      const label = labelMap[field] || field.replace(/_/g, ' ')
      return [`${label}: ${items.join(' ')}`]
    })
  return messages.join(' ')
}

const extractRetryAfterSeconds = (response) => {
  if (!response) return 0
  const headers = response.headers
  const rawHeader = typeof headers?.get === 'function'
    ? headers.get('retry-after')
    : (headers?.['retry-after'] ?? headers?.['Retry-After'])
  if (rawHeader !== undefined && rawHeader !== null && String(rawHeader).trim() !== '') {
    const trimmed = String(rawHeader).trim()
    if (/^\d+(\.\d+)?$/.test(trimmed)) {
      const parsedNum = Math.ceil(Number(trimmed))
      if (parsedNum > 0) return parsedNum
    } else {
      const parsedDate = Date.parse(trimmed)
      if (!Number.isNaN(parsedDate)) {
        const diffSeconds = Math.ceil((parsedDate - Date.now()) / 1000)
        if (diffSeconds > 0) return diffSeconds
      }
    }
  }
  const data = response.data
  const bodySeconds = Number(data?.retry_after ?? data?.remaining_seconds)
  if (Number.isFinite(bodySeconds) && bodySeconds > 0) {
    return Math.ceil(bodySeconds)
  }
  return 0
}

const formatRegistrationCooldown = (seconds) => {
  const safeSeconds = Math.max(1, Math.ceil(Number(seconds) || 0))
  return `Too many registration attempts. Please try again in ${safeSeconds} ${safeSeconds === 1 ? 'second' : 'seconds'}.`
}

const apiErrorMessage = (error, fallback) => {
  const response = error?.response
  if (!response) return fallback
  const data = response.data
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    if (typeof data.detail === 'string' && data.detail.trim()) return data.detail
    const formatted = formatValidationEntries(data)
    if (formatted) return formatted
  }
  if (response.status >= 500) {
    return 'A server error occurred while processing the request. Please try again later.'
  }
  return fallback
}

const registrationFieldLabels = {
  first_name: 'First name',
  last_name: 'Last name',
  username: 'Username',
  email: 'Official email',
  employee_code: 'Employee code',
  department: 'Department',
  designation: 'Designation',
  phone: 'Phone',
  orcid_id: 'ORCID iD',
}

const registrationErrorMessage = (error) => {
  const response = error?.response
  if (!response) {
    if (error?.code === 'ECONNABORTED') {
      return 'Registration request timed out. Verify that the backend server is running and check your network connection.'
    }
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      return 'Network connection failure. Check your internet or local network connection and try again.'
    }
    if (isCrossOriginApiBase(api.defaults?.baseURL)) {
      return 'Browser could not reach the registration API (connection refused or blocked by CORS). Verify the backend is running and allows this frontend origin.'
    }
    return 'Could not connect to the registration service. Check your network connection and verify the server is running.'
  }

  const { status, data } = response
  const detail = data && typeof data === 'object' && !Array.isArray(data) && typeof data.detail === 'string'
    ? data.detail.trim()
    : ''

  if (status === 502 || status === 503 || status === 504) {
    if (data && typeof data === 'object' && data.code === 'backend_unavailable' && detail) {
      return detail
    }
    if (detail) return detail
    return 'Registration service is temporarily unavailable. Check that the FacultyAdvance backend server is running and try again.'
  }
  if (status === 404 || status === 405) {
    return 'Registration API endpoint (/api/auth/register/) was not found. Verify VITE_API_URL or the local backend port points to the FacultyAdvance Django server.'
  }
  if (status === 403) {
    return detail || "Public registration is disabled. Contact your institution's administrator."
  }
  if (status === 429) {
    const wait = extractRetryAfterSeconds(response)
    if (wait > 0) return formatRegistrationCooldown(wait)
    return detail || 'Too many registration attempts. Please wait before trying again.'
  }
  if (status === 400) {
    const formatted = formatValidationEntries(data, registrationFieldLabels)
    const remainingText = typeof data?.remaining_attempts === 'number' && data.remaining_attempts > 0
      ? ` (${data.remaining_attempts} ${data.remaining_attempts === 1 ? 'attempt' : 'attempts'} remaining.)`
      : ''
    if (formatted) return `${formatted}${remainingText}`
    if (detail) return `${detail}${remainingText}`
    return `Invalid registration details. Check all required fields and try again.${remainingText}`
  }
  if (status >= 500) {
    return detail || 'A server error occurred while creating your account. Please try again later or contact your administrator.'
  }
  if (detail) return detail
  const formatted = formatValidationEntries(data, registrationFieldLabels)
  return formatted || 'Unable to complete registration. Please check your details and try again.'
}

function Protected({ user, children }) { return user ? children : <Navigate to="/login" replace /> }
function App() {
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)
  const [recentNotifications, setRecentNotifications] = useState([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [notifBusy, setNotifBusy] = useState('')
  const [notifVersion, setNotifVersion] = useState(0)
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const location = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    setMobileNavOpen(false)
  }, [location.pathname])
  useEffect(() => {
    if (localStorage.getItem('access_token')) api.get('auth/me/').then(r => setUser(r.data)).catch(() => setUser(null)).finally(() => setLoading(false))
    else setLoading(false)
  }, [])
  const refreshNotifications = async () => {
    if (!localStorage.getItem('access_token')) return null
    try {
      const res = await api.get('notifications/')
      const payload = res?.data
      const list = extractNotificationList(payload)
      const unread = typeof payload?.unread_count === 'number'
        ? payload.unread_count
        : list.filter(item => !item.is_read).length
      setRecentNotifications(list)
      setUnreadCount(unread)
      return { list, unread, payload }
    } catch {
      return null
    }
  }
  useEffect(() => {
    if (user) {
      refreshNotifications()
    } else {
      setRecentNotifications([])
      setUnreadCount(0)
    }
  }, [user?.id, location.pathname])
  const markNotificationRead = async (id) => {
    setNotifBusy(String(id))
    try {
      const res = await api.post(`notifications/${id}/mark_read/`)
      setRecentNotifications(current => current.map(item => item.id === id ? { ...item, ...(res?.data || {}), is_read: true } : item))
      if (typeof res?.data?.unread_count === 'number') {
        setUnreadCount(res.data.unread_count)
      } else {
        setUnreadCount(current => Math.max(0, current - 1))
      }
      setNotifVersion(v => v + 1)
      return true
    } finally {
      setNotifBusy('')
    }
  }
  const markAllNotificationsRead = async () => {
    setNotifBusy('all')
    try {
      await api.post('notifications/mark_all_read/')
      setRecentNotifications(current => current.map(item => ({ ...item, is_read: true })))
      setUnreadCount(0)
      setNotifVersion(v => v + 1)
      return true
    } finally {
      setNotifBusy('')
    }
  }
  const notifyWorkflowUpdated = () => {
    refreshNotifications()
    setNotifVersion(v => v + 1)
  }
  const login = async (username, password) => {
    const { data } = await api.post('auth/token/', { username, password })
    localStorage.setItem('access_token', data.access); localStorage.setItem('refresh_token', data.refresh)
    const me = await api.get('auth/me/'); setUser(me.data); navigate('/')
  }
  const logout = () => {
    const refresh = localStorage.getItem('refresh_token')
    if (refresh && localStorage.getItem('access_token')) {
      api.post('auth/logout/', { refresh }).catch(() => {})
    }
    localStorage.clear()
    setUser(null)
    setRecentNotifications([])
    setUnreadCount(0)
    navigate('/login')
  }
  if (loading) return <div className="loading-screen">Loading FacultyAdvance…</div>
  if (!user) return <Routes><Route path="/register" element={<Register />} /><Route path="/reset-password" element={<PasswordRecovery />} /><Route path="/verify-email" element={<VerifyEmailPage />} /><Route path="/resend-verification" element={<ResendVerificationPage />} /><Route path="/sso/callback" element={<GoogleSSOCallback onLogin={setUser} />} /><Route path="*" element={<Login onLogin={login} />} /></Routes>
  const isReviewer = user.role !== 'FACULTY'
  const isAdminUser = user.role === 'ADMIN' || Boolean(user.is_superuser)
  const navSections = user.role === 'FACULTY' ? [
    {
      title: 'FACULTY WORKSPACE',
      items: [
        { to: '/', label: 'Overview', icon: LayoutDashboard },
        { to: '/activities', label: 'My activities', icon: BookOpen },
        { to: '/research', label: 'Publication finder', icon: Search },
        { to: '/appraisal', label: 'My appraisal', icon: ClipboardList },
        { to: '/notifications', label: 'Notifications', icon: Bell },
      ],
    },
    {
      title: 'ACCOUNT',
      items: [{ to: '/profile', label: 'My profile', icon: UserRound }],
    },
  ] : isAdminUser ? [
    {
      title: 'OVERSIGHT',
      items: [
        { to: '/', label: 'Overview', icon: LayoutDashboard },
        { to: '/activities', label: 'Department activities', icon: BookOpen },
        { to: '/reviews', label: 'Appraisal reviews', icon: ShieldCheck },
        { to: '/reports', label: 'Reports & analytics', icon: ChartNoAxesCombined },
        { to: '/notifications', label: 'Notifications', icon: Bell },
      ],
    },
    {
      title: 'ADMINISTRATION',
      items: [
        { to: '/administration', label: 'Administration', icon: Settings },
        { to: '/criteria', label: 'Criteria', icon: FileText },
      ],
    },
    {
      title: 'ACCOUNT',
      items: [{ to: '/profile', label: 'My profile', icon: UserRound }],
    },
  ] : [
    {
      title: 'REVIEW WORKSPACE',
      items: [
        { to: '/', label: 'Overview', icon: LayoutDashboard },
        { to: '/activities', label: 'Department activities', icon: BookOpen },
        { to: '/reviews', label: 'Appraisal reviews', icon: ShieldCheck },
        { to: '/reports', label: 'Reports & analytics', icon: ChartNoAxesCombined },
        { to: '/notifications', label: 'Notifications', icon: Bell },
      ],
    },
    {
      title: 'ACCOUNT',
      items: [{ to: '/profile', label: 'My profile', icon: UserRound }],
    },
  ]
  const currentSection = navSections.find(sec => sec.items.some(item => item.to === location.pathname)) || navSections[0]
  const currentLink = currentSection?.items.find(item => item.to === location.pathname)
  const pageTitle = currentLink?.label || 'FacultyAdvance'
  const sectionTitle = currentSection?.title || 'WORKSPACE'
  return <div className="app-shell">
    {mobileNavOpen && <div className="sidebar-backdrop" aria-hidden="true" onClick={() => setMobileNavOpen(false)} />}
    <aside className={`sidebar ${mobileNavOpen ? 'open' : ''}`}>
      <div className="brand"><div className="brand-mark"><GraduationCap size={20}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div>
      <nav aria-label="Primary navigation">
        {navSections.map(section => (
          <div className="nav-section-group" key={section.title}>
            <div className="sidebar-section-label">{section.title}</div>
            {section.items.map(item => (
              <Link key={item.to} to={item.to} onClick={() => setMobileNavOpen(false)} className={`nav-link ${location.pathname === item.to ? 'active' : ''}`}>
                <item.icon size={17}/>
                <span>{item.label}</span>
                {item.to === '/notifications' && unreadCount > 0 && <span className="sidebar-badge" aria-hidden="true">{unreadCount > 99 ? '99+' : unreadCount}</span>}
              </Link>
            ))}
          </div>
        ))}
      </nav>
      <div className="sidebar-bottom"><div className="mini-profile"><div className="avatar">{(user.first_name || user.username).slice(0,1).toUpperCase()}</div><div className="profile-text"><b>{user.first_name} {user.last_name}</b><span>{roleLabel[user.role]}</span></div><button className="icon-button" onClick={logout} title="Sign out" aria-label="Sign out"><LogOut size={17}/></button></div></div>
    </aside>
    <main className="main-area"><header className="topbar"><div className="topbar-left"><button type="button" className="icon-button mobile-menu-btn" onClick={() => setMobileNavOpen(v => !v)} aria-label="Toggle navigation menu" aria-expanded={mobileNavOpen}>{mobileNavOpen ? <X size={19}/> : <Menu size={19}/>}</button><div><Breadcrumbs section={sectionTitle} current={pageTitle}/><h1>{pageTitle}</h1></div></div><div className="topbar-right"><NotificationCenterMenu items={recentNotifications} unreadCount={unreadCount} busy={notifBusy} onRefresh={refreshNotifications} onMarkRead={markNotificationRead} onMarkAllRead={markAllNotificationsRead}/><span className="role-pill">{roleLabel[user.role]}</span><div className="avatar small">{(user.first_name || user.username).slice(0,1).toUpperCase()}</div></div></header>
      <div className="page-content"><Routes>
        <Route path="/" element={<Dashboard user={user} notifications={recentNotifications} unreadCount={unreadCount} notifBusy={notifBusy} onMarkRead={markNotificationRead} onMarkAllRead={markAllNotificationsRead}/>} />
        <Route path="/activities" element={<Activities user={user} onNotificationsChanged={notifyWorkflowUpdated}/>} />
        <Route path="/research" element={<Research user={user}/>} />
        <Route path="/appraisal" element={<Appraisal user={user} onNotificationsChanged={notifyWorkflowUpdated}/>} />
        <Route path="/reviews" element={isReviewer ? <Reviews user={user} onNotificationsChanged={notifyWorkflowUpdated}/> : <Navigate to="/" replace />} />
        <Route path="/reports" element={isReviewer ? <ReportsAnalytics user={user}/> : <Navigate to="/" replace />} />
        <Route path="/notifications" element={<NotificationsPage syncVersion={notifVersion} unreadTotal={unreadCount} onSyncParent={refreshNotifications} />} />
        <Route path="/profile" element={<Profile user={user} onUpdated={setUser} />} />
        <Route path="/administration" element={user.role === 'ADMIN' || user.is_superuser ? <AdminDashboard currentUser={user} /> : <Navigate to="/" replace />} />
        <Route path="/criteria" element={user.role === 'ADMIN' ? <CriteriaManagement /> : <Navigate to="/" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes></div>
    </main>
  </div>
}

function Login({ onLogin }) {
  const [username,setUsername]=useState(''); const [password,setPassword]=useState(''); const [error,setError]=useState(''); const [busy,setBusy]=useState(false)
  const submit=async e=>{e.preventDefault();setError('');setBusy(true);try{await onLogin(username,password)}catch(error){const st=error?.response?.status;setError(st===404||st===405?'Login API endpoint (/api/auth/token/) was not found. Verify the FacultyAdvance Django backend is running on the configured port.':(error.response?.data?.detail||'Unable to sign in. Check your username and password.'))}finally{setBusy(false)}}
  return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">A SMARTER WAY TO GROW</span><h1>Every achievement.<br/>One academic profile.</h1><p>Bring teaching, research and institutional contributions together in one transparent appraisal workspace.</p><div className="showcase-stats"><div><b>01</b><span>Unified record</span></div><div><b>02</b><span>Evidence-led review</span></div><div><b>03</b><span>Career progression</span></div></div></div><div className="showcase-footer">Faculty appraisal · Research discovery · Digital reporting</div></div><div className="auth-form-wrap"><form className="auth-card" onSubmit={submit}><span className="eyebrow">WELCOME BACK</span><h2>Sign in to your account</h2><p className="muted">Use your university faculty portal credentials.</p>{error&&<div className="alert error" role="alert">{error}</div>}<label>Username<input value={username} onChange={e=>setUsername(e.target.value)} autoComplete="username" required placeholder="Enter username"/></label><label>Password<input type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete="current-password" required placeholder="Enter password"/></label><button className="primary-btn full" disabled={busy}>{busy?'Signing in…':'Sign in'}<ChevronRight size={17}/></button><a className="secondary-btn full" href={`${api.defaults.baseURL}auth/google/start/`}>Continue with Google Workspace</a><p className="hint">Available to existing accounts in your configured Workspace domain.</p><p className="auth-switch"><Link to="/reset-password">Forgot password?</Link></p><p className="auth-switch">Need an account? <Link to="/register">Faculty registration</Link></p><p className="auth-switch"><Link to="/resend-verification">Resend email verification</Link></p></form></div></div>
}

function GoogleSSOCallback({onLogin}) {
 const navigate=useNavigate();const [error,setError]=useState('');const [busy,setBusy]=useState(true);const started=useRef(false)
 useEffect(()=>{if(started.current)return;started.current=true;const ticket=new URLSearchParams(window.location.search).get('ticket');window.history.replaceState({},document.title,window.location.pathname);if(!ticket){setError('Google sign-in ticket is missing. Start again.');setBusy(false);return}api.post('auth/google/complete/',{ticket}).then(({data})=>{localStorage.setItem('access_token',data.access);localStorage.setItem('refresh_token',data.refresh);onLogin(data.user);navigate('/',{replace:true})}).catch(e=>setError(e.response?.data?.detail||'Google sign-in failed. Start again.')).finally(()=>setBusy(false))},[navigate,onLogin])
 return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">GOOGLE WORKSPACE SIGN-IN</span><h1>Completing<br/>your sign-in.</h1></div></div><div className="auth-form-wrap"><div className="auth-card"><h2>{busy?'Please wait?':'Sign-in status'}</h2>{error&&<div className="alert error" role="alert">{error}</div>}{error&&<p className="auth-switch"><Link to="/login">Return to sign in</Link></p>}</div></div></div>
}

function Register(){
 const [form,setForm]=useState({username:'',email:'',first_name:'',last_name:'',employee_code:'',department:'',designation:'',password:''});const [msg,setMsg]=useState('');const [err,setErr]=useState('');const [busy,setBusy]=useState(false);const [cooldownSeconds,setCooldownSeconds]=useState(0);const submittingRef=useRef(false)
 const change=e=>setForm({...form,[e.target.name]:e.target.value})
 useEffect(()=>{
  let active=true
  Promise.resolve(api.get('auth/register/')).then((res)=>{
   if(!active||!res)return
   const data=res.data
   if(data?.cooldown_active){
    const wait=extractRetryAfterSeconds(res)
    if(wait>0){
     setCooldownSeconds(wait)
     setErr('')
    }
   }
  }).catch(()=>{})
  return ()=>{active=false}
 },[])
 useEffect(()=>{
  if(cooldownSeconds<=0)return undefined
  const timer=setInterval(()=>{
   setCooldownSeconds((prev)=>Math.max(0,prev-1))
  },1000)
  return ()=>clearInterval(timer)
 },[cooldownSeconds>0])
 const submit=async e=>{
  e.preventDefault()
  if(busy||submittingRef.current||cooldownSeconds>0)return
  submittingRef.current=true
  setMsg('')
  setErr('')
  setBusy(true)
  try{
   const {data}=await api.post('auth/register/',form)
   setCooldownSeconds(0)
   setMsg(data.detail||'Account created. Check your email to verify the address before signing in.')
  }catch(error){
   const response=error?.response
   const status=response?.status
   const data=response?.data
   const wait=extractRetryAfterSeconds(response)
   if(wait>0&&(status===429||data?.cooldown_active)){
    setCooldownSeconds(wait)
    setErr(status===400?formatValidationEntries(data,registrationFieldLabels):'')
   }else{
    setErr(registrationErrorMessage(error))
   }
  }finally{
   submittingRef.current=false
   setBusy(false)
  }
 }
 const alertText=cooldownSeconds>0
  ?(err?`${formatRegistrationCooldown(cooldownSeconds)} ${err}`:formatRegistrationCooldown(cooldownSeconds))
  :err
 return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">JOIN YOUR UNIVERSITY WORKSPACE</span><h1>Your academic journey,<br/>beautifully organized.</h1><p>Create your faculty account to maintain your academic contributions and appraisal history.</p></div><div className="showcase-footer">Faculty appraisal · Research discovery · Digital reporting</div></div><div className="auth-form-wrap"><form className="auth-card" onSubmit={submit}><span className="eyebrow">FACULTY REGISTRATION</span><h2>Create your account</h2><p className="muted">New registrations are assigned the Faculty role and must verify email before signing in.</p>{msg&&<div className="alert success" role="status">{msg}</div>}{alertText&&<div className="alert error" role="alert">{alertText}</div>}<div className="form-grid"><label>First name<input name="first_name" value={form.first_name} onChange={change} required/></label><label>Last name<input name="last_name" value={form.last_name} onChange={change} required/></label></div><label>Username<input name="username" value={form.username} onChange={change} required/></label><label>Official email<input name="email" type="email" value={form.email} onChange={change} required/></label><div className="form-grid"><label>Employee code<input name="employee_code" value={form.employee_code} onChange={change} required/></label><label>Department<input name="department" value={form.department} onChange={change} required/></label></div><label>Designation<input name="designation" value={form.designation} onChange={change}/></label><label>Password (12+ characters, three character types)<input name="password" type="password" value={form.password} onChange={change} minLength="12" autoComplete="new-password" required/></label><button className="primary-btn full" disabled={busy||cooldownSeconds>0}>{busy?'Creating account…':cooldownSeconds>0?`Try again in ${cooldownSeconds}s`:'Create account'} <ChevronRight size={17}/></button><p className="auth-switch">Already registered? <Link to="/login">Sign in</Link></p></form></div></div>
}

function PasswordRecovery(){
 const location=useLocation();const params=new URLSearchParams(location.search);const uid=params.get('uid');const token=params.get('token');const [email,setEmail]=useState('');const [password,setPassword]=useState('');const [message,setMessage]=useState('');const [error,setError]=useState('');const [busy,setBusy]=useState(false)
 const submit=async e=>{e.preventDefault();setBusy(true);setError('');setMessage('');try{if(uid&&token){const {data}=await api.post('auth/password-reset/confirm/',{uid,token,new_password:password});setMessage(data.detail)}else{const {data}=await api.post('auth/password-reset/',{email});setMessage(data.detail)}}catch(e){setError(e.response?.data?.detail||'Unable to process this request.')}finally{setBusy(false)}}
 return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">ACCOUNT RECOVERY</span><h1>Secure access<br/>to your profile.</h1><p>Reset your password using a time-limited link sent to your verified email address.</p></div></div><div className="auth-form-wrap"><form className="auth-card" onSubmit={submit}><span className="eyebrow">PASSWORD RESET</span><h2>{uid&&token?'Choose a new password':'Request reset link'}</h2><p className="muted">Reset links are time limited and can only be used once.</p>{message&&<div className="alert success" role="status">{message}</div>}{error&&<div className="alert error" role="alert">{error}</div>}{uid&&token?<label>New password (12+ characters)<input type="password" value={password} onChange={e=>setPassword(e.target.value)} minLength="12" autoComplete="new-password" required/></label>:<label>Verified account email<input type="email" value={email} onChange={e=>setEmail(e.target.value)} autoComplete="email" required/></label>}<button className="primary-btn full" disabled={busy}>{busy?'Please wait…':uid&&token?'Update password':'Send reset link'}</button><p className="auth-switch"><Link to="/login">Back to sign in</Link></p></form></div></div>
}

function VerifyEmailPage(){
 const location=useLocation();const token=new URLSearchParams(location.search).get('token');const [message,setMessage]=useState('Verifying your email…');const [error,setError]=useState('')
 useEffect(()=>{if(!token){setMessage('');setError('Verification link is missing. Request a new email verification link.');return}api.post('auth/verify-email/',{token}).then(r=>setMessage(r.data.detail)).catch(e=>{setMessage('');setError(e.response?.data?.detail||'Verification link is invalid or expired.')})},[token])
 return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">EMAIL VERIFICATION</span><h1>Confirm your<br/>email address.</h1></div></div><div className="auth-form-wrap"><div className="auth-card"><h2>Email verification</h2>{message&&<div className="alert success" role="status">{message}</div>}{error&&<div className="alert error" role="alert">{error}</div>}<p className="auth-switch"><Link to="/login">Continue to sign in</Link> · <Link to="/resend-verification">Request a new link</Link></p></div></div></div>
}

function ResendVerificationPage(){
 const [email,setEmail]=useState('');const [message,setMessage]=useState('');const [error,setError]=useState('');const [busy,setBusy]=useState(false)
 const submit=async e=>{e.preventDefault();setBusy(true);setError('');setMessage('');try{const {data}=await api.post('auth/resend-verification/',{email});setMessage(data.detail)}catch(e){setError(e.response?.data?.detail||'Unable to send a verification link.')}finally{setBusy(false)}}
 return <div className="auth-layout"><div className="auth-showcase"><div className="brand light"><div className="brand-mark"><GraduationCap size={22}/></div><div><b>FacultyAdvance</b><span>Academic Excellence. Simplified.</span></div></div><div className="showcase-copy"><span className="eyebrow light-text">EMAIL VERIFICATION</span><h1>Verify your<br/>account email.</h1></div></div><div className="auth-form-wrap"><form className="auth-card" onSubmit={submit}><h2>Resend verification</h2><p className="muted">If your account needs verification, we'll send a new time-limited link.</p>{message&&<div className="alert success" role="status">{message}</div>}{error&&<div className="alert error" role="alert">{error}</div>}<label>Account email<input type="email" value={email} onChange={e=>setEmail(e.target.value)} autoComplete="email" required/></label><button className="primary-btn full" disabled={busy}>{busy?'Sending…':'Send verification email'}</button><p className="auth-switch"><Link to="/login">Back to sign in</Link></p></form></div></div>
}

function Breadcrumbs({section,current}){return <nav className="breadcrumbs" aria-label="Breadcrumb"><span>FacultyAdvance</span><span className="breadcrumb-sep" aria-hidden="true">/</span><span>{section}</span><span className="breadcrumb-sep" aria-hidden="true">/</span><b>{current}</b></nav>}
function PageIntro({title,description,action}){return <div className="page-intro"><div><h2>{title}</h2><p>{description}</p></div>{action}</div>}
function StatCard({label,value,caption,icon:Icon,tone='blue'}){return <div className="stat-card"><div className={`stat-icon ${tone}`}><Icon size={19}/></div><div><span>{label}</span><strong>{value ?? '—'}</strong><small>{caption}</small></div></div>}
function NotificationCard({item,busy,onMarkRead,onNavigate,compact=false}){
 const typeMeta=notificationTypeBadge(item)
 const isUnread=!item.is_read
 return <div className={`notification-item ${isUnread?'unread':'read'} ${compact?'compact':''}`}>
  <div className="notification-main">
   <div className="notification-meta">
    <span className={`status-badge ${typeMeta.cls}`}>{typeMeta.label}</span>
    <span className={`notif-state-pill ${isUnread?'unread':'read'}`}>{isUnread?'Unread':'Read'}</span>
    <time className="notification-time" dateTime={item.created_at||''}>{fmtDateTime(item.created_at)}</time>
   </div>
   <p className="notification-message">{item.message}</p>
   {item.target_path&&<Link className="text-link notification-link" to={item.target_path} onClick={onNavigate}>{item.target_label||'Open related record'} <ChevronRight size={14}/></Link>}
  </div>
  {isUnread&&onMarkRead&&<div className="notification-actions">
   <button type="button" className={compact?'tiny-btn':'secondary-btn'} onClick={()=>onMarkRead(item.id)} disabled={Boolean(busy)}>{busy===String(item.id)?'Updating…':'Mark as read'}</button>
  </div>}
 </div>
}

function NotificationCenterMenu({items,unreadCount,busy,onRefresh,onMarkRead,onMarkAllRead}){
 const [open,setOpen]=useState(false)
 const [actionError,setActionError]=useState('')
 const wrapRef=useRef(null)

 useEffect(()=>{
  if(!open)return
  const onPointerDown=e=>{if(wrapRef.current&&!wrapRef.current.contains(e.target))setOpen(false)}
  const onKeyDown=e=>{if(e.key==='Escape')setOpen(false)}
  document.addEventListener('mousedown',onPointerDown)
  document.addEventListener('keydown',onKeyDown)
  return ()=>{
   document.removeEventListener('mousedown',onPointerDown)
   document.removeEventListener('keydown',onKeyDown)
  }
 },[open])

 const toggle=()=>{
  const next=!open
  setOpen(next)
  setActionError('')
  if(next&&onRefresh)onRefresh()
 }

 const handleMarkRead=async id=>{
  setActionError('')
  try{await onMarkRead(id)}catch{setActionError('Could not update notification.')}
 }

 const handleMarkAll=async()=>{
  setActionError('')
  try{await onMarkAllRead()}catch{setActionError('Could not mark notifications as read.')}
 }

 return <div className="notif-menu-wrap" ref={wrapRef}>
  <button type="button" className="icon-button notif-bell-btn" onClick={toggle} aria-label={unreadCount>0?`Notification center (${unreadCount} unread)`:'Notification center'} aria-expanded={open}>
   <Bell size={18}/>
   {unreadCount>0&&<span className="notif-badge">{unreadCount>99?'99+':unreadCount}</span>}
  </button>
  {open&&<div className="notif-popover" role="dialog" aria-label="Notification center">
   <div className="notif-popover-head">
    <div>
     <b>Notification center</b>
     <span>{unreadCount>0?`${unreadCount} unread`:'All caught up'}</span>
    </div>
    <div className="inline-actions">
     <button type="button" className="icon-button" onClick={()=>onRefresh&&onRefresh()} title="Refresh notifications" aria-label="Refresh notifications"><RefreshCw size={14}/></button>
     {unreadCount>0&&<button type="button" className="tiny-btn" onClick={handleMarkAll} disabled={Boolean(busy)}>{busy==='all'?'Updating…':'Mark all read'}</button>}
    </div>
   </div>
   {actionError&&<div className="alert error" role="alert" style={{margin:'8px 12px 0'}}>{actionError}</div>}
   <div className="notif-popover-body">
    {items.length===0?<p className="notif-empty">No notifications right now.</p>:items.slice(0,6).map(n=><NotificationCard key={n.id} item={n} busy={busy} onMarkRead={handleMarkRead} onNavigate={()=>setOpen(false)} compact/>)}
   </div>
   <div className="notif-popover-foot">
    <Link to="/notifications" className="text-link" onClick={()=>setOpen(false)}>Open all notifications <ChevronRight size={14}/></Link>
   </div>
  </div>}
 </div>
}

function Dashboard({user,notifications=[],unreadCount=0,notifBusy='',onMarkRead,onMarkAllRead}){
 const [data,setData]=useState(null);const [error,setError]=useState('');const [notifError,setNotifError]=useState('')
 useEffect(()=>{
   api.get('dashboard/')
     .then((dashboardRes) => {
       setData(dashboardRes.data)
     }).catch(()=>setError('Could not load dashboard data.'))
 },[])
 const faculty=user.role==='FACULTY'
 const isAdmin=user.role==='ADMIN'||Boolean(user.is_superuser)
 const activePeriodName=data?.active_period?.name||data?.score?.policy?.name||null
 const effectivePolicyVer=data?.effective_policy?.version??data?.score?.policy?.version??null
 const missingActivePolicy=Boolean(data?.active_period&&data?.active_period.has_effective_policy===false)
 const pendingActivitiesCount=data?Math.max(0,(data.activity_count||0)-(data.verified_activities||0)):0
 const profileSummary=[user.designation,user.department,user.employee_code].filter(Boolean).join(' · ')
 const handleMarkRead=async id=>{setNotifError('');try{await onMarkRead?.(id)}catch{setNotifError('Could not update this notification.')}}
 const handleMarkAll=async()=>{setNotifError('');try{await onMarkAllRead?.()}catch{setNotifError('Could not mark notifications as read.')}}
 return <><div className="welcome-banner"><div><span className="eyebrow light-text">{faculty?(profileSummary||'FACULTY WORKSPACE'):(isAdmin?'UNIVERSITY ADMINISTRATION':'DEPARTMENT REVIEW WORKSPACE')}</span><h2>Good to see you, {user.first_name || user.username}.</h2><p>{faculty?'Keep your academic contributions current and your appraisal ready.':'Review faculty contributions and keep the appraisal process moving.'}</p></div><div className="banner-art"><GraduationCap size={44}/></div></div><div className="quick-actions-strip" role="region" aria-label="Quick actions">{faculty?<><Link to="/activities" className="secondary-btn">Log activity <ChevronRight size={14}/></Link><Link to="/research" className="secondary-btn">Import Crossref / ORCID <ChevronRight size={14}/></Link><Link to="/appraisal" className="primary-btn">Review appraisal & submit <ChevronRight size={14}/></Link></>:<><Link to="/reviews" className="primary-btn">Review submissions <ChevronRight size={14}/></Link><Link to="/activities" className="secondary-btn">Verify activities <ChevronRight size={14}/></Link><Link to="/reports" className="secondary-btn">Analytics & exports <ChevronRight size={14}/></Link>{isAdmin&&<Link to="/criteria" className="secondary-btn">Scoring policies <ChevronRight size={14}/></Link>}</>}</div>{error&&<div className="alert error">{error}</div>}{faculty&&missingActivePolicy&&<div className="alert warn" role="status">{data.active_period.policy_warning||`No approved appraisal policy is configured for ${data.active_period.name}.`}</div>}{!data?<div className="loading-card">Loading dashboard…</div>:<><div className="stats-grid">{faculty?<><StatCard label="Activities recorded" value={data.activity_count} caption={`${data.verified_activities} verified · ${pendingActivitiesCount} pending`} icon={ActivityIcon}/><StatCard label="Publications" value={data.publication_count} caption="Research records" icon={BookOpen} tone="purple"/><StatCard label="Projects" value={data.project_count} caption="Academic projects" icon={BriefcaseBusiness} tone="orange"/><StatCard label="Indicative score" value={moneyOrScore(data.score?.total_score)} caption="Verified contributions only" icon={ChartNoAxesCombined} tone="green"/></>:<><StatCard label="Faculty members" value={data.faculty_count} caption="In your access scope" icon={GraduationCap}/><StatCard label="Submissions" value={data.submission_count} caption="Total appraisal records" icon={ClipboardList} tone="purple"/><StatCard label="Pending review" value={data.pending_count} caption="Awaiting a final decision" icon={ActivityIcon} tone="orange"/><StatCard label="Unread notifications" value={unreadCount} caption="Action items" icon={Bell} tone="green"/></>}</div><div className="content-grid"><section className="panel"><div className="panel-heading"><div><h3>{faculty?'Appraisal snapshot':'Review workflow'}</h3><p>{faculty?'A quick look at your current appraisal status.':'Submission status across your department or university.'}</p></div><ClipboardList size={20}/></div>{faculty?<><div className="status-row"><span>Active appraisal period</span><b>{activePeriodName||'None active'}</b></div><div className="status-row"><span>Effective policy</span><b>{effectivePolicyVer?`Version ${effectivePolicyVer}`:(data.score?.policy?.configured?'University criteria':'None active')}</b></div><div className="status-row"><span>Latest submission</span><StatusBadge status={data.latest_submission?.status}/></div><div className="status-row"><span>Appraisal score</span><b>{moneyOrScore(data.score?.total_score)} points</b></div><div className="status-row"><span>Activities awaiting verification</span><b>{Math.max(0, data.activity_count-data.verified_activities)}</b></div>{data.latest_submission?.reviews?.length>0&&<div className="dashboard-feedback-box"><div className="dashboard-feedback-meta"><b>Latest decision: {data.latest_submission.reviews[0].reviewer_name||'Reviewer'}</b><span>{fmtDateTime(data.latest_submission.reviews[0].created_at)}</span></div><p>{data.latest_submission.reviews[0].comments||'No written comment recorded.'}</p></div>}<Link className="text-link" to="/appraisal">Open my appraisal & review history <ChevronRight size={15}/></Link></>:<><div className="status-row"><span>All submissions</span><b>{data.submission_count}</b></div><div className="status-row"><span>Pending / in progress</span><b>{data.pending_count}</b></div><div className="status-row"><span>Revision requested</span><b>{data.revision_count ?? 0}</b></div><div className="status-row"><span>Approved / Rejected</span><b>{data.approved_count} / {data.rejected_count ?? 0}</b></div><div className="inline-actions" style={{gap:'14px'}}><Link className="text-link" to="/reviews">Open appraisal reviews <ChevronRight size={15}/></Link><Link className="text-link" to="/reports">Open reports & analytics <ChevronRight size={15}/></Link></div></>}</section><section className="panel info-panel"><div className="info-icon"><ShieldCheck size={22}/></div><h3>{faculty?'Keep your evidence up to date':'Evidence-led evaluation'}</h3><p>{faculty?'Attach a certificate, DOI or supporting document to each activity. Reviewers can only include verified activities in your appraisal score.':'Verify the evidence attached to faculty activity records before finalizing an appraisal decision.'}</p><Link to={faculty?'/activities':'/reviews'} className="secondary-btn">{faculty?'Manage activities':'Review submissions'} <ChevronRight size={16}/></Link></section></div><section className="panel dashboard-notifications"><div className="panel-heading"><div><h3>Recent notifications {unreadCount>0&&<span className="status-badge info" style={{marginLeft:'8px'}}>{unreadCount} unread</span>}</h3><p>Latest appraisal updates, verification decisions and review alerts for your account.</p></div><div className="inline-actions">{unreadCount>0&&<button type="button" className="secondary-btn" onClick={handleMarkAll} disabled={Boolean(notifBusy)}>{notifBusy==='all'?'Updating…':'Mark all read'}</button>}<Link to="/notifications" className="secondary-btn">Notification center <ChevronRight size={15}/></Link></div></div>{notifError&&<div className="alert error" role="alert">{notifError}</div>}{notifications.length===0?<p className="muted">No notifications yet. Workflow updates will appear here automatically.</p>:<div className="notifications-list">{notifications.slice(0,3).map(n=><NotificationCard key={n.id} item={n} busy={notifBusy} onMarkRead={handleMarkRead} compact/>)}</div>}</section></>}</>
}

function NotificationsPage({syncVersion=0,unreadTotal=0,onSyncParent}){
  const [items,setItems]=useState([])
  const [filterMode,setFilterMode]=useState('all')
  const [page,setPage]=useState(1)
  const [pageInfo,setPageInfo]=useState({count:0,next:null,previous:null})
  const [unreadCount,setUnreadCount]=useState(unreadTotal)
  const [loading,setLoading]=useState(true)
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')

  const load=async(targetPage=page,targetFilter=filterMode)=>{
    setLoading(true);setError('')
    try{
      const params={page:targetPage}
      if(targetFilter==='unread')params.is_read='false'
      else if(targetFilter==='read')params.is_read='true'
      const res=await api.get('notifications/',{params})
      const payload=res?.data
      const list=extractNotificationList(payload)
      setItems(list)
      setPageInfo({
        count:typeof payload?.count==='number'?payload.count:list.length,
        next:payload?.next||null,
        previous:payload?.previous||null,
      })
      const unread=typeof payload?.unread_count==='number'?payload.unread_count:list.filter(item=>!item.is_read).length
      setUnreadCount(unread)
    }catch{
      setError('Unable to load notifications. Please try again.')
    }finally{
      setLoading(false)
    }
  }

  useEffect(()=>{load(page,filterMode)},[page,filterMode,syncVersion])

  const changeFilter=mode=>{
    if(mode===filterMode)return
    setFilterMode(mode)
    setPage(1)
  }

  const refreshAll=async()=>{
    await load(page,filterMode)
    onSyncParent?.()
  }

  const markRead=async id=>{
    setBusy(String(id));setError('')
    try{
      const res=await api.post(`notifications/${id}/mark_read/`)
      if(filterMode==='unread'){
        await load(page,filterMode)
      }else{
        setItems(current=>current.map(item=>item.id===id?{...item,...(res?.data||{}),is_read:true}:item))
      }
      if(typeof res?.data?.unread_count==='number')setUnreadCount(res.data.unread_count)
      else setUnreadCount(current=>Math.max(0,current-1))
      onSyncParent?.()
    }catch{
      setError('Could not update this notification. Please try again.')
    }finally{
      setBusy('')
    }
  }

  const markAllRead=async()=>{
    setBusy('all');setError('')
    try{
      await api.post('notifications/mark_all_read/')
      if(filterMode==='unread'){
        setItems([])
        setPageInfo({count:0,next:null,previous:null})
      }else{
        setItems(current=>current.map(item=>({...item,is_read:true})))
      }
      setUnreadCount(0)
      onSyncParent?.()
    }catch{
      setError('Could not mark notifications as read. Please try again.')
    }finally{
      setBusy('')
    }
  }

  return <>
    <PageIntro
      title="Notification center"
      description="Keep track of appraisal updates, verification decisions and review actions for your account."
      action={<div className="inline-actions"><span className="status-badge info">{unreadCount} unread</span><button type="button" className="secondary-btn" onClick={refreshAll} disabled={loading||Boolean(busy)}><RefreshCw size={14}/> Refresh</button>{unreadCount>0&&<button type="button" className="primary-btn" onClick={markAllRead} disabled={loading||Boolean(busy)}><CheckCircle2 size={15}/> {busy==='all'?'Updating…':`Mark all read (${unreadCount})`}</button>}</div>}
    />
    <div className="notif-filter-bar" role="tablist" aria-label="Filter notifications">
      <button type="button" role="tab" aria-selected={filterMode==='all'} className={`notif-filter-btn ${filterMode==='all'?'active':''}`} onClick={()=>changeFilter('all')}>All</button>
      <button type="button" role="tab" aria-selected={filterMode==='unread'} className={`notif-filter-btn ${filterMode==='unread'?'active':''}`} onClick={()=>changeFilter('unread')}>Unread ({unreadCount})</button>
      <button type="button" role="tab" aria-selected={filterMode==='read'} className={`notif-filter-btn ${filterMode==='read'?'active':''}`} onClick={()=>changeFilter('read')}>Read</button>
    </div>
    {error&&<div className="alert error" role="alert">{error}</div>}
    {loading?<div className="loading-card">Loading notifications…</div>:<div className="panel">
      {items.length===0?<EmptyState title={filterMode==='unread'?'No unread notifications':'No notifications'} description={filterMode==='unread'?'You have read all current notifications.':'You are all caught up for now.'}/>:<div className="notifications-list">
        {items.map(n=><NotificationCard key={n.id} item={n} busy={busy} onMarkRead={markRead}/>)}
      </div>}
      {(pageInfo.previous||pageInfo.next)&&<div className="table-toolbar" style={{padding:'14px 0 0',marginTop:'12px',borderTop:'1px solid #eef2f5'}}>
        <span className="hint">{pageInfo.count} notification(s) · page {page}</span>
        <div className="inline-actions">
          <button type="button" className="secondary-btn" disabled={!pageInfo.previous||loading} onClick={()=>setPage(p=>Math.max(1,p-1))}>Previous</button>
          <button type="button" className="secondary-btn" disabled={!pageInfo.next||loading} onClick={()=>setPage(p=>p+1)}>Next</button>
        </div>
      </div>}
    </div>}
  </>
}

function Profile({user,onUpdated}){
  const buildForm=u=>({
    first_name:u?.first_name||'',
    last_name:u?.last_name||'',
    email:u?.email||'',
    phone:u?.phone||'',
    orcid_id:u?.orcid_id||'',
    google_scholar_url:u?.google_scholar_url||'',
  })
  const [profile,setProfile]=useState(user)
  const [form,setForm]=useState(()=>buildForm(user))
  const [fieldErrors,setFieldErrors]=useState({})
  const [busy,setBusy]=useState(false)
  const [reloading,setReloading]=useState(false)
  const [error,setError]=useState('')
  const [success,setSuccess]=useState('')

  const reloadProfile=async(showNotice=false)=>{
    setReloading(true)
    if(showNotice){setError('');setSuccess('');setFieldErrors({})}
    try{
      const {data}=await api.get('auth/me/')
      setProfile(data)
      setForm(buildForm(data))
      onUpdated(data)
      if(showNotice)setSuccess('Persisted profile information reloaded.')
    }catch(e){
      if(showNotice)setError(apiErrorMessage(e,'Unable to reload profile information.'))
    }finally{
      setReloading(false)
    }
  }

  useEffect(()=>{reloadProfile(false)},[])

  const change=e=>{
    const {name,value}=e.target
    setForm(current=>({...current,[name]:value}))
    if(fieldErrors[name])setFieldErrors(current=>({...current,[name]:''}))
  }

  const resetChanges=()=>{
    setForm(buildForm(profile))
    setFieldErrors({})
    setError('')
    setSuccess('')
  }

  const isDirty=['first_name','last_name','email','phone','orcid_id','google_scholar_url'].some(
    key=>(form[key]||'')!==(buildForm(profile)[key]||'')
  )

  const extractFieldErrors=err=>{
    const data=err.response?.data
    if(!data||typeof data!=='object')return {}
    const next={}
    for(const [field,val] of Object.entries(data)){
      if(field==='detail')continue
      const list=Array.isArray(val)?val:[val]
      next[field]=list.map(item=>typeof item==='string'?item:JSON.stringify(item)).join(' ')
    }
    return next
  }

  const submit=async e=>{
    e.preventDefault()
    setBusy(true);setError('');setSuccess('');setFieldErrors({})
    const previousEmail=(profile.email||'').trim().toLowerCase()
    const payload={
      first_name:form.first_name.trim(),
      last_name:form.last_name.trim(),
      email:form.email.trim(),
      phone:form.phone.trim(),
      orcid_id:form.orcid_id.trim()||null,
      google_scholar_url:form.google_scholar_url.trim(),
    }
    try{
      const patchRes=await api.patch('auth/me/',payload)
      let persisted=patchRes.data
      try{
        const freshRes=await api.get('auth/me/')
        persisted=freshRes.data
      }catch{}
      setProfile(persisted)
      setForm(buildForm(persisted))
      onUpdated(persisted)
      const emailChanged=previousEmail&&persisted.email?.toLowerCase()!==previousEmail
      setSuccess(
        emailChanged
          ?'Profile details saved. Check your inbox to verify your updated email address.'
          :'Profile details saved.'
      )
    }catch(e){
      setFieldErrors(extractFieldErrors(e))
      setError(apiErrorMessage(e,'Unable to save profile details.'))
    }finally{
      setBusy(false)
    }
  }

  const exportData=async()=>{
    setError('')
    try{
      const {data}=await api.get('auth/me/export/')
      const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}))
      const link=document.createElement('a')
      link.href=url
      link.download='facultyadvance-personal-data.json'
      link.click()
      URL.revokeObjectURL(url)
    }catch{
      setError('Unable to export your data right now.')
    }
  }

  return <>
    <PageIntro
      title="My profile"
      description="Manage your contact details and researcher identifiers, and review your institution-managed faculty record."
      action={<div className="inline-actions"><button type="button" className="secondary-btn" onClick={()=>reloadProfile(true)} disabled={busy||reloading}><RefreshCw size={15}/> {reloading?'Reloading…':'Reload profile'}</button><button type="button" className="secondary-btn" onClick={exportData} disabled={busy}>Export my data</button></div>}
    />
    {error&&<div className="alert error" role="alert">{error}</div>}
    {success&&<div className="alert success" role="status">{success}</div>}
    <form className="panel activity-form" onSubmit={submit} noValidate>
      <div className="panel-heading">
        <div>
          <h3>Personal & contact details</h3>
          <p>Your name and contact details are used in appraisal reports and workflow notifications.</p>
        </div>
        <UserRound size={20}/>
      </div>
      <div className="form-grid">
        <label>First name
          <input name="first_name" value={form.first_name} onChange={change} required maxLength="150" aria-invalid={Boolean(fieldErrors.first_name)}/>
          {fieldErrors.first_name&&<small className="field-error">{fieldErrors.first_name}</small>}
        </label>
        <label>Last name
          <input name="last_name" value={form.last_name} onChange={change} required maxLength="150" aria-invalid={Boolean(fieldErrors.last_name)}/>
          {fieldErrors.last_name&&<small className="field-error">{fieldErrors.last_name}</small>}
        </label>
      </div>
      <div className="form-grid">
        <label>Official email
          <input name="email" type="email" value={form.email} onChange={change} required maxLength="254" aria-invalid={Boolean(fieldErrors.email)}/>
          {fieldErrors.email?<small className="field-error">{fieldErrors.email}</small>:<small className="hint">{profile.email_verified===false?'Email verification pending.':'Verified account email. Updating it requires re-verification.'}</small>}
        </label>
        <label>Phone (optional)
          <input name="phone" type="tel" value={form.phone} onChange={change} maxLength="20" placeholder="+91 98765 43210" aria-invalid={Boolean(fieldErrors.phone)}/>
          {fieldErrors.phone&&<small className="field-error">{fieldErrors.phone}</small>}
        </label>
      </div>
      <div className="panel-heading" style={{marginTop:'18px'}}>
        <div>
          <h3>Scholarly & professional identifiers</h3>
          <p>Optional public identifiers linked to your academic profile for publication discovery and reference.</p>
        </div>
        <BookOpen size={19}/>
      </div>
      <div className="form-grid">
        <label>ORCID iD (optional)
          <input name="orcid_id" value={form.orcid_id} onChange={change} maxLength="19" placeholder="0000-0002-1825-0097" aria-invalid={Boolean(fieldErrors.orcid_id)}/>
          {fieldErrors.orcid_id?<small className="field-error">{fieldErrors.orcid_id}</small>:<small className="hint">16-digit identifier (for example, 0000-0002-1825-0097). Clear to unlink.</small>}
        </label>
        <label>Google Scholar profile URL (optional)
          <input name="google_scholar_url" type="url" value={form.google_scholar_url} onChange={change} placeholder="https://scholar.google.com/citations?user=YOUR_ID" aria-invalid={Boolean(fieldErrors.google_scholar_url)}/>
          {fieldErrors.google_scholar_url?<small className="field-error">{fieldErrors.google_scholar_url}</small>:<small className="hint">Saved as a manual reconciliation reference; FacultyAdvance does not scrape this page.</small>}
        </label>
      </div>
      <div className="form-actions">
        <button type="button" className="secondary-btn" onClick={resetChanges} disabled={busy||reloading||!isDirty}>Reset changes</button>
        <button type="submit" className="primary-btn" disabled={busy||reloading}>{busy?'Saving…':'Save profile'}</button>
      </div>
    </form>
    <section className="panel activity-form" aria-label="Institution-managed details">
      <div className="panel-heading">
        <div>
          <h3>Institution-managed details</h3>
          <p>Controlled by university administration. Role, department, employee code and designation cannot be modified by faculty.</p>
        </div>
        <ShieldCheck size={20}/>
      </div>
      <div className="form-grid">
        <label>Username<input className="readonly-input" value={profile.username||'—'} readOnly/></label>
        <label>Account role<input className="readonly-input" value={roleLabel[profile.role]||profile.role||'—'} readOnly/></label>
      </div>
      <div className="form-grid">
        <label>Employee code<input className="readonly-input" value={profile.employee_code||'Not assigned'} readOnly/></label>
        <label>Department<input className="readonly-input" value={profile.department||'Not assigned'} readOnly/></label>
      </div>
      <label>Designation<input className="readonly-input" value={profile.designation||'Not assigned'} readOnly/></label>
    </section>
  </>
}

const categoryCodePattern = /^[A-Z][A-Z0-9_]{1,29}$/
const predefinedCategoryLabels = Object.fromEntries(categories)

const parseAndValidatePolicyRules = (rawText) => {
  let rules
  try {
    rules = JSON.parse(rawText)
  } catch {
    return { error: 'Policy rules must be valid JSON.' }
  }
  if (!rules || typeof rules !== 'object' || Array.isArray(rules)) {
    return { error: 'Policy rules must be a JSON object keyed by activity category.' }
  }
  const seen = {}
  const supported = new Set(['points_per_item', 'max_points', 'is_enabled', 'label'])
  for (const [cat, rule] of Object.entries(rules)) {
    const ci = cat.trim().toUpperCase()
    if (seen[ci]) {
      return { error: `Duplicate category identifier "${cat}" conflicts with "${seen[ci]}".` }
    }
    seen[ci] = cat
    if (!categoryCodePattern.test(cat)) {
      return { error: `${cat || '(empty)'}: Category identifier must be 2–30 uppercase letters, digits, or underscores starting with a letter.` }
    }
    if (!rule || typeof rule !== 'object' || Array.isArray(rule)) {
      return { error: `${cat}: Rule definition must be a JSON object.` }
    }
    for (const key of Object.keys(rule)) {
      if (!supported.has(key)) {
        return { error: `${cat}: Unsupported rule field "${key}".` }
      }
    }
    if (rule.label !== undefined && rule.label !== null && (typeof rule.label !== 'string' || rule.label.trim().length > 120)) {
      return { error: `${cat}: Category label must be text up to 120 characters.` }
    }
    if (rule.is_enabled !== undefined && typeof rule.is_enabled !== 'boolean') {
      return { error: `${cat}: is_enabled must be true or false.` }
    }
    const pts = rule.points_per_item
    if (typeof pts !== 'number' || !Number.isFinite(pts) || pts < 0) {
      return { error: `${cat}: Points per item must be zero or greater.` }
    }
    const cap = rule.max_points
    if (cap !== null && cap !== undefined && (typeof cap !== 'number' || !Number.isFinite(cap) || cap < 0)) {
      return { error: `${cat}: Maximum category score must be zero or greater, or blank for no limit.` }
    }
    if (rule.is_enabled !== false && cap !== null && cap !== undefined && pts > 0 && cap < pts) {
      return { error: `${cat}: Maximum category score cannot be less than points per item.` }
    }
  }
  return { rules }
}

function CriteriaManagement(){
  const location=useLocation()
  const requestedPeriodParam=Number(new URLSearchParams(location.search).get('period')||0)
  const [policies,setPolicies]=useState([]);const [periods,setPeriods]=useState([]);const [selectedPeriodId,setSelectedPeriodId]=useState('');const [selected,setSelected]=useState(null);const [editorReadOnly,setEditorReadOnly]=useState(false);const [rulesText,setRulesText]=useState('{}');const [busy,setBusy]=useState(false);const [message,setMessage]=useState('');const [error,setError]=useState('');const [customCode,setCustomCode]=useState('');const [customLabel,setCustomLabel]=useState('');const [confirmApproveRules,setConfirmApproveRules]=useState(null);const [confirmDeletePolicy,setConfirmDeletePolicy]=useState(null);const [replacementPolicyId,setReplacementPolicyId]=useState('');const [confirmNoEffective,setConfirmNoEffective]=useState(false)
  const createInFlightRef=useRef(false)
  const load=async()=>{
    setError('')
    try{
      const [policyResponse,periodResponse]=await Promise.all([api.get('policies/'),api.get('periods/')])
      const policyItems=policyResponse.data.results||policyResponse.data||[]
      const periodItems=periodResponse.data.results||periodResponse.data||[]
      setPolicies(policyItems)
      setPeriods(periodItems)
      setSelectedPeriodId(current=>{
        const nonArchived=periodItems.filter(item=>!item.is_archived)
        if(requestedPeriodParam&&nonArchived.some(item=>item.id===requestedPeriodParam))return String(requestedPeriodParam)
        if(current&&nonArchived.some(item=>String(item.id)===String(current)))return String(current)
        const currentActive=nonArchived.find(item=>item.is_active)||nonArchived[0]
        return currentActive?String(currentActive.id):''
      })
    }catch{setError('Unable to load appraisal policies.')}
  }
  useEffect(()=>{load()},[requestedPeriodParam])
  const selectablePeriods=periods.filter(item=>!item.is_archived)
  const activePeriods=periods.filter(item=>item.is_active&&!item.is_archived)
  const activePeriod=activePeriods.length===1?activePeriods[0]:null
  const periodConflict=activePeriods.length>1
  const draftTargetPeriod=selectablePeriods.find(item=>String(item.id)===String(selectedPeriodId))||activePeriod||selectablePeriods[0]||null
  const resolveLifecycleStatus=(policy)=>{
    if(policy?.lifecycle_status)return policy.lifecycle_status
    if(!policy||policy.status==='DRAFT')return 'DRAFT'
    if(policy.status==='RETIRED')return 'RETIRED'
    if(policy.superseded_at)return 'SUPERSEDED'
    const pObj=periods.find(item=>item.id===policy.period)
    if(pObj?.is_active||activePeriod?.id===policy.period){
      if(policy.is_active)return 'ACTIVE'
      const hasNewer=policies.some(other=>other.id!==policy.id&&other.period===policy.period&&other.status==='APPROVED'&&(other.is_active||other.version>policy.version))
      return hasNewer?'SUPERSEDED':'ACTIVE'
    }
    if(activePeriod&&pObj?.start_date&&activePeriod?.start_date&&pObj.start_date>activePeriod.start_date&&policy.status==='APPROVED'){
      return 'SCHEDULED'
    }
    return policy.is_active?'APPROVED':'SUPERSEDED'
  }
  const effectivePolicy=activePeriod
    ?(policies.find(p=>p.id===activePeriod.effective_policy_id)
      ||policies.find(p=>p.period===activePeriod.id&&resolveLifecycleStatus(p)==='ACTIVE')
      ||policies.find(p=>p.period===activePeriod.id&&p.status==='APPROVED'&&!p.superseded_at)
      ||null)
    :null
  const parsedRules=(()=>{try{const obj=JSON.parse(rulesText);return obj&&typeof obj==='object'&&!Array.isArray(obj)?obj:null}catch{return null}})()
  const displayedCategories=(()=>{
    const list=categories.map(([cat,label])=>[cat,parsedRules?.[cat]?.label||label,false])
    if(parsedRules){
      Object.entries(parsedRules).forEach(([cat,rule])=>{
        if(!predefinedCategoryLabels[cat]){
          list.push([cat,(rule&&typeof rule==='object'&&rule.label)||cat.replace(/_/g,' '),true])
        }
      })
    }
    return list
  })()
  const updateCategoryRule=(cat,field,rawVal)=>{
    const base=parsedRules?{...parsedRules}:{}
    const existing=base[cat]&&typeof base[cat]==='object'?{...base[cat]}:{points_per_item:0,max_points:null}
    if(field==='points_per_item'){
      existing.points_per_item=rawVal===''?0:Number(rawVal)
    }else if(field==='max_points'){
      existing.max_points=rawVal===''?null:Number(rawVal)
    }else if(field==='is_enabled'){
      existing.is_enabled=Boolean(rawVal)
    }else if(field==='label'){
      const cleaned=String(rawVal||'')
      if(cleaned.trim())existing.label=cleaned
      else delete existing.label
    }
    base[cat]=existing
    setRulesText(JSON.stringify(base,null,2))
  }
  const addCustomCategory=()=>{
    if(!isDraft)return
    setError('');setMessage('')
    const code=customCode.trim().toUpperCase()
    const label=customLabel.trim()
    if(!categoryCodePattern.test(code)){
      setError('Custom category identifier must be 2–30 uppercase letters, digits, or underscores starting with a letter (e.g. EXTRA).')
      return
    }
    const base=parsedRules?{...parsedRules}:{}
    if(Object.keys(base).some(k=>k.toUpperCase()===code)){
      setError(`Category "${code}" is already defined in this policy draft.`)
      return
    }
    base[code]={points_per_item:0,max_points:null,is_enabled:true,...(label?{label}:{})}
    setRulesText(JSON.stringify(base,null,2))
    setCustomCode('');setCustomLabel('')
    setMessage(`Added custom category "${code}". Set its points and click Save draft or Approve & lock.`)
  }
  const removeCustomCategory=(cat)=>{
    if(!isDraft||predefinedCategoryLabels[cat]||!parsedRules)return
    const next={...parsedRules}
    delete next[cat]
    setRulesText(JSON.stringify(next,null,2))
  }
  const loadFromCriteria=async()=>{
    setError('');setMessage('')
    try{
      const {data}=await api.get('criteria/')
      const list=data.results||data||[]
      const byCat=Object.fromEntries(list.map(item=>[item.category,item]))
      const next={}
      categories.forEach(([cat])=>{
        const c=byCat[cat]
        next[cat]=c&&c.is_enabled!==false
          ?{points_per_item:Number(c.points_per_item||0),max_points:c.max_points!=null&&c.max_points!==''?Number(c.max_points):null,is_enabled:true}
          :{points_per_item:0,max_points:null,is_enabled:c?false:true}
      })
      list.filter(c=>!predefinedCategoryLabels[c.category]).forEach(c=>{
        next[c.category]=c.is_enabled!==false
          ?{points_per_item:Number(c.points_per_item||0),max_points:c.max_points!=null&&c.max_points!==''?Number(c.max_points):null,is_enabled:true,...(c.label?{label:c.label}:{})}
          :{points_per_item:0,max_points:null,is_enabled:false,...(c.label?{label:c.label}:{})}
      })
      setRulesText(JSON.stringify(next,null,2))
      setMessage('Loaded university criteria into draft. Review and click Save draft.')
    }catch(e){
      setError(apiErrorMessage(e,'Could not load configured criteria.'))
    }
  }
  const createDraft=async(explicitPeriod=null)=>{
    if(createInFlightRef.current||busy)return
    setError('');setMessage('')
    const targetPeriod=explicitPeriod&&explicitPeriod.id?explicitPeriod:draftTargetPeriod
    if(!targetPeriod){setError('No appraisal period is available. Create an appraisal period in Administration before drafting a policy.');return}
    if(periodConflict&&targetPeriod.is_active){setError('Multiple active appraisal periods detected. Resolve the configuration conflict before creating a policy draft.');return}
    const version=Math.max(0,...policies.filter(item=>item.period===targetPeriod.id).map(item=>item.version))+1
    createInFlightRef.current=true
    setBusy(true)
    try{
      const {data}=await api.post('policies/',{period:targetPeriod.id,version,rules:{}})
      setSelected(data);setEditorReadOnly(false);setRulesText(JSON.stringify(data.rules,null,2));setMessage('Draft created. Add policy rules and save before approval.');await load()
    }catch(e){
      setError(apiErrorMessage(e,'Unable to create policy draft.'))
    }finally{
      createInFlightRef.current=false
      setBusy(false)
    }
  }
  const saveDraft=async()=>{
    if(!selected||selected.status!=='DRAFT'||editorReadOnly)return
    setError('');setMessage('')
    const validated=parseAndValidatePolicyRules(rulesText)
    if(validated.error){setError(validated.error);return}
    setBusy(true)
    try{
      const {data}=await api.patch(`policies/${selected.id}/`,{rules:validated.rules})
      setSelected(data);setRulesText(JSON.stringify(data.rules,null,2));setMessage('Draft saved. Approval makes this policy immutable.');await load()
    }catch(e){
      setError(apiErrorMessage(e,'Rules must be valid JSON with non-negative points_per_item and optional max_points.'))
    }finally{setBusy(false)}
  }
  const requestApprove=()=>{
    if(!selected||selected.status!=='DRAFT'||editorReadOnly)return
    setError('');setMessage('')
    const validated=parseAndValidatePolicyRules(rulesText)
    if(validated.error){setError(validated.error);return}
    setConfirmApproveRules(validated.rules)
  }
  const confirmApprove=async()=>{
    if(!selected||busy||!confirmApproveRules)return
    setBusy(true);setError('');setMessage('')
    try{
      const {data}=await api.post(`policies/${selected.id}/approve/`,{rules:confirmApproveRules})
      setConfirmApproveRules(null)
      setSelected(data);setEditorReadOnly(true);setRulesText(JSON.stringify(data.rules,null,2))
      const targetIsActive=Boolean(data.period_is_active||activePeriod?.id===data.period)
      setMessage(
        targetIsActive
          ?`Policy Version ${data.version} approved, locked, and activated for ${data.period_name||activePeriod?.name||'the active appraisal period'}.`
          :`Policy Version ${data.version} approved and set as effective policy for ${data.period_name||'its appraisal period'}.`,
      )
      await load()
    }catch(e){
      setConfirmApproveRules(null)
      setError(apiErrorMessage(e,'Unable to approve policy.'))
    }finally{setBusy(false)}
  }
  const openPolicy=(policy,readOnly=false)=>{setSelected(policy);setEditorReadOnly(Boolean(readOnly)||policy.status!=='DRAFT');setRulesText(JSON.stringify(policy.rules,null,2));setCustomCode('');setCustomLabel('');setConfirmApproveRules(null);setMessage('');setError('')}
  const editPolicy=async(policy)=>{
    if(policy.status==='DRAFT'){
      openPolicy(policy,false)
      return
    }
    setError('');setMessage('');setBusy(true)
    try{
      const {data}=await api.post(`policies/${policy.id}/revise/`,{})
      setSelected(data);setEditorReadOnly(false);setRulesText(JSON.stringify(data.rules,null,2));setCustomCode('');setCustomLabel('');setConfirmApproveRules(null)
      setMessage(`Created editable draft Version ${data.version} from Version ${policy.version}.`)
      await load()
    }catch(e){
      setError(apiErrorMessage(e,'Unable to create an editable policy revision.'))
    }finally{
      setBusy(false)
    }
  }
  const requestDeletePolicy=(policy)=>{
    setError('');setMessage('')
    setReplacementPolicyId('')
    setConfirmNoEffective(false)
    setConfirmDeletePolicy(policy)
  }
  const confirmDeleteAction=async()=>{
    if(!confirmDeletePolicy||busy)return
    const deletingActive=resolveLifecycleStatus(confirmDeletePolicy)==='ACTIVE'
    if(deletingActive&&!replacementPolicyId&&!confirmNoEffective){
      setError('Select a replacement approved policy or confirm leaving this period without an effective policy.')
      return
    }
    setBusy(true);setError('');setMessage('')
    try{
      const {data}=await api.delete(`policies/${confirmDeletePolicy.id}/`,{
        data:{
          replacement_policy:replacementPolicyId?Number(replacementPolicyId):null,
          confirm_no_effective_policy:Boolean(confirmNoEffective),
        },
      })
      if(selected?.id===confirmDeletePolicy.id){setSelected(null)}
      setConfirmDeletePolicy(null)
      setMessage(data?.detail||`Policy Version ${confirmDeletePolicy.version} updated.`)
      await load()
    }catch(e){
      setError(apiErrorMessage(e,'Unable to delete or archive policy.'))
    }finally{
      setBusy(false)
    }
  }
  const isDraft=Boolean(selected&&selected.status==='DRAFT'&&!editorReadOnly)
  const selectedPeriod=selected?periods.find(p=>p.id===selected.period):null
  const isSelectedActive=Boolean(selectedPeriod?.is_active||selected?.period_is_active||(activePeriod&&selected?.period===activePeriod.id))
  const isSelectedFuture=Boolean(activePeriod&&selectedPeriod?.start_date&&activePeriod?.start_date&&selectedPeriod.start_date>activePeriod.start_date&&!selectedPeriod.is_active)
  const deleteTargetActive=Boolean(confirmDeletePolicy&&resolveLifecycleStatus(confirmDeletePolicy)==='ACTIVE')
  const deleteReplacementOptions=confirmDeletePolicy
    ?policies.filter(p=>p.id!==confirmDeletePolicy.id&&p.period===confirmDeletePolicy.period&&p.status==='APPROVED')
    :[]
  return <><PageIntro title="Appraisal policies" description="Create, revise, approve, and manage period-specific scoring policies from one place. Approved versions remain immutable and preserved in historical submissions." action={<div className="inline-actions"><Link to="/administration" className="secondary-btn">Configure default criteria</Link>{selectablePeriods.length>0&&<select aria-label="Target appraisal period" value={selectedPeriodId} onChange={e=>setSelectedPeriodId(e.target.value)} disabled={busy}>{selectablePeriods.map(p=><option key={p.id} value={String(p.id)}>{p.name}{p.is_active?' (Active)':''}</option>)}</select>}<button className="primary-btn" onClick={()=>createDraft()} disabled={busy||selectablePeriods.length===0}>{<><Plus size={16}/> New policy draft</>}</button></div>} />{periodConflict&&<div className="alert error" role="alert">Multiple active appraisal periods detected. Resolve the configuration conflict in Administration before approving policies.</div>}{!periodConflict&&periods.length>0&&!activePeriod&&<div className="alert warn" role="status">No active appraisal period is configured. Activate an appraisal period in Administration so faculty appraisals use a period policy.</div>}{!periodConflict&&activePeriod&&!effectivePolicy&&<div className="alert warn" role="status"><span>Active appraisal period <b>{activePeriod.name}</b> has no approved effective policy yet.</span> <button type="button" className="tiny-btn" onClick={()=>{setSelectedPeriodId(String(activePeriod.id));createDraft(activePeriod)}} disabled={busy}>Create draft for active period</button></div>}<div className="stats-grid" style={{marginBottom:'16px'}}><StatCard label="Current active period" value={periodConflict?'Configuration conflict':(activePeriod?.name||'None active')} caption={activePeriod?`${fmtDate(activePeriod.start_date)} – ${fmtDate(activePeriod.end_date)}`:'Configured from backend periods'} icon={ClipboardList} tone="blue"/><StatCard label="Effective policy version" value={effectivePolicy?`Version ${effectivePolicy.version}`:'None active'} caption={effectivePolicy?(effectivePolicy.is_active!==false?'Active for new submissions':'Latest approved'):'Approve a draft for the active period'} icon={ShieldCheck} tone="green"/><StatCard label="Policy activation date" value={effectivePolicy?fmtDateTime(effectivePolicy.activated_at||effectivePolicy.approved_at):'—'} caption={effectivePolicy?`Approved by ${effectivePolicy.approved_by_name||effectivePolicy.approved_by||'Administrator'}`:'Awaiting active policy'} icon={CheckCircle2} tone="purple"/></div>{message&&<div className="alert success" role="status">{message}</div>}{error&&<div className="alert error" role="alert">{error}</div>}<div className="panel table-panel"><div className="table-toolbar"><div><h3>Policy versions</h3><p>{draftTargetPeriod?`New drafts default to: ${draftTargetPeriod.name}${draftTargetPeriod.is_active?' (Active)':''}. Each policy belongs strictly to its selected period.`:'Only approved policies contribute to appraisal scores.'}</p></div></div>{policies.length===0?<EmptyState title="No policies configured" description="Create and approve a scoring policy before faculty submit an appraisal."/>:<div className="table-wrap"><table><thead><tr><th>Period</th><th>Version</th><th>Lifecycle status</th><th>Activation date</th><th>Approved by</th><th>Actions</th></tr></thead><tbody>{policies.map(policy=>{const lifecycle=resolveLifecycleStatus(policy);const periodLabel=policy.period_name||periods.find(item=>item.id===policy.period)?.name||`Period ${policy.period}`;const approverLabel=policy.approved_by_name||policy.approved_by||'—';const activationLabel=policy.activated_at||policy.approved_at;return <tr key={policy.id}><td><b>{periodLabel}</b>{policy.period_is_active&&<small>Active period</small>}</td><td>v{policy.version}{policy.parent_policy&&<small>Revised from #{policy.parent_policy}</small>}</td><td><StatusBadge status={lifecycle}/></td><td>{activationLabel?fmtDateTime(activationLabel):'—'}</td><td>{approverLabel}</td><td><div className="inline-actions"><button type="button" className="tiny-btn" onClick={()=>openPolicy(policy,true)} aria-label={`View policy v${policy.version}`}><Eye size={12}/> View</button>{policy.status!=='RETIRED'&&<button type="button" className="tiny-btn" onClick={()=>editPolicy(policy)} disabled={busy} aria-label={`Edit policy v${policy.version}`}><Pencil size={12}/> Edit</button>}<button type="button" className="tiny-btn red" onClick={()=>requestDeletePolicy(policy)} disabled={busy||(policy.status==='RETIRED'&&Number(policy.submission_count||0)>0)} aria-label={`Delete policy v${policy.version}`}><Trash2 size={12}/> Delete</button></div></td></tr>})}</tbody></table></div>}</div>{selected&&<div className="panel activity-form policy-editor"><div className="panel-heading"><div><h3>{selected.period_name||selectedPeriod?.name||`Period ${selected.period}`} · Version {selected.version} · {resolveLifecycleStatus(selected)}{editorReadOnly&&selected.status==='DRAFT'?' (Read-only view)':''}</h3><p>{isDraft?'Configure category names, custom categories, points per verified activity, and optional category maximum caps.':'Approved policies cannot be edited in place. Use Edit on the policy row to create an editable revision.'}</p></div>{isDraft&&<button type="button" className="secondary-btn" onClick={loadFromCriteria} disabled={busy}>Load university criteria</button>}</div>{parsedRules&&<div className="table-wrap" style={{marginBottom:'14px'}}><table><thead><tr><th>Activity category</th><th>Enabled</th><th>Points per verified item</th><th>Max category score (optional)</th></tr></thead><tbody>{displayedCategories.map(([cat,label,isCustom])=>{const r=parsedRules[cat]||{};const enabled=r.is_enabled!==false;return <tr key={cat}><td><b>{label}</b><small>{cat}{isCustom?' · Custom':''}</small>{isDraft&&<div className="inline-actions" style={{marginTop:'4px'}}><input aria-label={`Display label for ${cat}`} value={r.label??''} placeholder={label} onChange={e=>updateCategoryRule(cat,'label',e.target.value)} style={{maxWidth:'180px'}}/>{isCustom&&<button type="button" className="tiny-btn" onClick={()=>removeCustomCategory(cat)}>Remove</button>}</div>}</td><td><input type="checkbox" style={{width:'auto'}} aria-label={`Enable ${label}`} checked={enabled} disabled={!isDraft} onChange={e=>updateCategoryRule(cat,'is_enabled',e.target.checked)}/></td><td><input type="number" min="0" step="0.01" aria-label={`Points for ${label}`} value={r.points_per_item??''} placeholder="0" readOnly={!isDraft} onChange={e=>updateCategoryRule(cat,'points_per_item',e.target.value)}/></td><td><input type="number" min="0" step="0.01" aria-label={`Max score for ${label}`} value={r.max_points??''} placeholder="No cap" readOnly={!isDraft} onChange={e=>updateCategoryRule(cat,'max_points',e.target.value)}/></td></tr>})}</tbody></table></div>}{isDraft&&<div className="form-grid" style={{marginBottom:'14px',alignItems:'end'}}><label>Custom category code<input aria-label="Custom category code" value={customCode} onChange={e=>setCustomCode(e.target.value)} placeholder="e.g. EXTRA" maxLength={30}/></label><label>Display name (optional)<input aria-label="Custom category label" value={customLabel} onChange={e=>setCustomLabel(e.target.value)} placeholder="e.g. Extra academic contribution" maxLength={120}/></label><div><button type="button" className="secondary-btn" onClick={addCustomCategory} disabled={busy}>Add custom category</button></div></div>}<label>Policy rules (JSON)<textarea value={rulesText} onChange={e=>setRulesText(e.target.value)} rows="10" readOnly={!isDraft} spellCheck="false"/></label><div className="form-actions"><button className="secondary-btn" type="button" onClick={()=>setSelected(null)}>Close</button>{isDraft&&<><button className="secondary-btn" type="button" onClick={saveDraft} disabled={busy}>{busy?'Saving…':'Save draft'}</button><button className="primary-btn" type="button" onClick={requestApprove} disabled={busy}>{busy?'Approving…':'Approve & lock'}</button></>}</div></div>}{confirmApproveRules&&selected&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&!busy&&setConfirmApproveRules(null)}><div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-approve-policy-heading" style={{maxWidth:'500px'}}><div className="modal-heading"><div><span className="eyebrow">CONFIRM POLICY APPROVAL</span><h2 id="confirm-approve-policy-heading">Approve & lock Version {selected.version}?</h2></div><button type="button" className="icon-button" onClick={()=>!busy&&setConfirmApproveRules(null)} aria-label="Cancel approval"><X size={18}/></button></div><div className="modal-body"><p>{isSelectedActive?'Approving this policy will make it effective for the current appraisal period and supersede the previously active policy. Existing submitted appraisals will retain their original policy versions.':`Approving this policy will make it the effective approved policy for ${selected.period_name||selectedPeriod?.name} and supersede any earlier policy for that period without replacing the current active period's policy.`}</p>{isSelectedFuture&&<p className="muted" style={{marginTop:'8px'}}>Note: This policy targets future period {selected.period_name||selectedPeriod?.name}. It will be ready immediately if that period is activated.</p>}</div><div className="modal-actions"><button type="button" className="secondary-btn" onClick={()=>setConfirmApproveRules(null)} disabled={busy}>Cancel</button><button type="button" className="primary-btn" onClick={confirmApprove} disabled={busy}>{busy?'Approving…':'Confirm approval'}</button></div></div></div>}{confirmDeletePolicy&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&!busy&&setConfirmDeletePolicy(null)}><div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-delete-policy-heading" style={{maxWidth:'520px'}}><div className="modal-heading"><div><span className="eyebrow">{Number(confirmDeletePolicy.submission_count||0)>0?'ARCHIVE POLICY':'DELETE POLICY'}</span><h2 id="confirm-delete-policy-heading">{Number(confirmDeletePolicy.submission_count||0)>0?`Archive Version ${confirmDeletePolicy.version}?`:`Delete Version ${confirmDeletePolicy.version}?`}</h2></div><button type="button" className="icon-button" onClick={()=>!busy&&setConfirmDeletePolicy(null)} aria-label="Cancel policy deletion"><X size={18}/></button></div><div className="modal-body"><p>{Number(confirmDeletePolicy.submission_count||0)>0?'This policy is referenced by existing appraisal submissions and will be archived so historical appraisal scores and snapshots remain intact.':'This unused policy has no appraisal submissions and will be permanently deleted.'}</p>{deleteTargetActive&&<div style={{marginTop:'12px'}}><p className="muted" style={{marginBottom:'8px'}}>This is currently the <b>Active</b> policy for its appraisal period. Choose an alternative approved policy to activate, or confirm leaving the period without an effective policy:</p>{deleteReplacementOptions.length>0&&<label>Replacement approved policy<select aria-label="Replacement approved policy" value={replacementPolicyId} onChange={e=>{setReplacementPolicyId(e.target.value);if(e.target.value)setConfirmNoEffective(false)}}><option value="">— No replacement policy selected —</option>{deleteReplacementOptions.map(opt=><option key={opt.id} value={String(opt.id)}>Version {opt.version} ({resolveLifecycleStatus(opt)})</option>)}</select></label>}<label style={{display:'inline-flex',alignItems:'center',gap:'8px',marginTop:'8px'}}><input type="checkbox" style={{width:'auto'}} checked={confirmNoEffective} disabled={Boolean(replacementPolicyId)} onChange={e=>setConfirmNoEffective(e.target.checked)}/> Confirm leaving this appraisal period without an effective policy</label></div>}</div><div className="modal-actions"><button type="button" className="secondary-btn" onClick={()=>setConfirmDeletePolicy(null)} disabled={busy}>Cancel</button><button type="button" className="danger-btn" onClick={confirmDeleteAction} disabled={busy||(deleteTargetActive&&!replacementPolicyId&&!confirmNoEffective)}>{busy?'Processing…':(Number(confirmDeletePolicy.submission_count||0)>0?'Confirm archive':'Confirm delete')}</button></div></div></div>}</>
}

function Activities({user,onNotificationsChanged}){
 const location=useLocation()
 const highlightedActivityId=Number(new URLSearchParams(location.search).get('activity')||0)
 const emptyForm=()=>({category:'PUBLICATION',title:'',description:'',activity_date:new Date().toISOString().slice(0,10),organizer:'',authors:'',journal_or_venue:'',doi:'',role_or_level:''})
 const [items,setItems]=useState([])
 const [show,setShow]=useState(false)
 const [editingActivity,setEditingActivity]=useState(null)
 const [confirmDelete,setConfirmDelete]=useState(null)
 const [deleting,setDeleting]=useState(false)
 const [busy,setBusy]=useState(false)
 const [error,setError]=useState('')
 const [success,setSuccess]=useState('')
 const [fieldErrors,setFieldErrors]=useState({})
 const [form,setForm]=useState(emptyForm)
 const [files,setFiles]=useState([])
 const [fileError,setFileError]=useState('')
 const [previewItem,setPreviewItem]=useState(null)
 const [isLocked,setIsLocked]=useState(false)
 const [isRevision,setIsRevision]=useState(false)
 const [activePeriod,setActivePeriod]=useState(null)
 const [categoryOptions,setCategoryOptions]=useState(categories)

 const load=async()=>{
  try{
   const [actRes,subRes,perRes,catRes]=await Promise.all([
    api.get('activities/'),
    user.role==='FACULTY'?api.get('submissions/'):Promise.resolve({data:[]}),
    user.role==='FACULTY'?api.get('periods/'):Promise.resolve({data:[]}),
    Promise.resolve(api.get('criteria/categories/')).catch(()=>null)
   ])
   if(catRes&&Array.isArray(catRes.data)&&catRes.data.length){
    setCategoryOptions(catRes.data.map(item=>[item.category,item.label||item.category]))
   }
   const activities=actRes.data.results||actRes.data||[]
   setItems(activities)
   if(user.role==='FACULTY'){
    const submissions=subRes.data.results||subRes.data||[]
    const periods=perRes.data.results||perRes.data||[]
    const currentPeriod=periods.find(p=>p.is_active)||null
    setActivePeriod(currentPeriod)
    const lockedStatuses=['SUBMITTED','UNDER_REVIEW','APPROVED','REJECTED']
    const activeSubmission=currentPeriod?submissions.find(s=>s.period===currentPeriod.id||s.period_name===currentPeriod.name):null
    const revisionMode=activeSubmission?.status==='REVISION'
    setIsRevision(Boolean(revisionMode))
    const submissionLocked=Boolean(activeSubmission&&lockedStatuses.includes(activeSubmission.status))
    const fallbackLocked=!currentPeriod&&submissions.length===0&&activities.length>0&&activities.every(a=>a.is_locked)
    const locked=revisionMode?false:Boolean(submissionLocked||fallbackLocked)
    setIsLocked(locked)
    if(locked){
     setShow(false)
     setEditingActivity(null)
     setConfirmDelete(null)
    }
   }
  }catch{
   setError('Unable to load activities.')
  }
 }
 useEffect(()=>{load()},[])

 const isItemLocked=a=>Boolean(a.is_locked)||(isLocked&&(!activePeriod||(a.activity_date>=activePeriod.start_date&&a.activity_date<=activePeriod.end_date)))

 const closeForm=()=>{
  setShow(false)
  setEditingActivity(null)
  setForm(emptyForm())
  setFiles([])
  setFileError('')
  setFieldErrors({})
 }

 const toggleAddForm=()=>{
  if(isLocked)return
  if(show&&!editingActivity){
   closeForm()
   return
  }
  setEditingActivity(null)
  setForm(emptyForm())
  setFiles([])
  setFileError('')
  setFieldErrors({})
  setError('')
  setSuccess('')
  setShow(true)
 }

 const startEdit=a=>{
  if(isItemLocked(a)){
   setError('Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
   return
  }
  setEditingActivity(a)
  setForm({
   category:a.category||'PUBLICATION',
   title:a.title||'',
   description:a.description||'',
   activity_date:a.activity_date||new Date().toISOString().slice(0,10),
   organizer:a.organizer||'',
   authors:a.authors||'',
   journal_or_venue:a.journal_or_venue||'',
   doi:a.doi||'',
   role_or_level:a.role_or_level||'',
  })
  setFiles([])
  setFileError('')
  setFieldErrors({})
  setError('')
  setSuccess('')
  setShow(true)
 }

 const handleFilesSelected=e=>{
  const picked=Array.from(e.target.files||[])
  e.target.value=''
  if(!picked.length)return
  for(const candidate of picked){
   const validationMsg=validateEvidenceFile(candidate)
   if(validationMsg){
    setFileError(validationMsg)
    return
   }
  }
  setFileError('')
  setFiles(current=>{
   const existingKeys=new Set(current.map(item=>`${item.name}:${item.size}`))
   return [...current,...picked.filter(item=>!existingKeys.has(`${item.name}:${item.size}`))]
  })
 }

 const removeStagedFile=index=>{
  setFiles(current=>current.filter((_,i)=>i!==index))
  setFileError('')
 }

 const removeAttachedEvidence=async ev=>{
  setError('');setSuccess('')
  try{
   await api.delete(`evidence/${ev.id}/`)
   setEditingActivity(current=>current?{...current,evidence:(current.evidence||[]).filter(item=>item.id!==ev.id)}:null)
   setSuccess(`Removed "${ev.original_name||'evidence'}".`)
   await load()
  }catch(e){
   setError(apiErrorMessage(e,'Could not remove evidence file.'))
  }
 }

 const requestDelete=a=>{
  if(isItemLocked(a)){
   setError('Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
   return
  }
  setError('')
  setSuccess('')
  setConfirmDelete(a)
 }

 const extractFieldErrors=err=>{
  const data=err.response?.data
  if(!data||typeof data!=='object')return {}
  const next={}
  for(const [field,val] of Object.entries(data)){
   if(field==='detail')continue
   const list=Array.isArray(val)?val:[val]
   next[field]=list.map(item=>typeof item==='string'?item:JSON.stringify(item)).join(' ')
  }
  return next
 }

 const change=e=>{
  const {name,value}=e.target
  setForm(current=>({...current,[name]:value}))
  if(fieldErrors[name])setFieldErrors(current=>({...current,[name]:''}))
 }

 const submit=async e=>{
  e.preventDefault()
  if(editingActivity?isItemLocked(editingActivity):isLocked){
   setError('Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
   closeForm()
   return
  }
  for(const candidate of files){
   const validationMsg=validateEvidenceFile(candidate)
   if(validationMsg){
    setFileError(validationMsg)
    setError(validationMsg)
    return
   }
  }
  setBusy(true);setError('');setSuccess('');setFieldErrors({});setFileError('')
  try{
   const {data}=editingActivity
    ?await api.patch(`activities/${editingActivity.id}/`,form)
    :await api.post('activities/',form)
   if(files.length>0){
    const fd=new FormData()
    files.forEach(item=>fd.append('files',item))
    await api.post(`activities/${data.id}/evidence/`,fd,{headers:{'Content-Type':'multipart/form-data'}})
   }
   setSuccess(editingActivity?'Activity updated successfully.':'Activity saved. It is now pending verification.')
   closeForm()
   await load()
  }catch(e){
   const detailMsg=e.response?.data?.detail
   const isLockError=e.response?.status===409||(typeof detailMsg==='string'&&detailMsg.toLowerCase().includes('locked'))
   if(isLockError){
    setError(typeof detailMsg==='string'?detailMsg:'Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
    closeForm()
    await load()
   }else{
    setFieldErrors(extractFieldErrors(e))
    setError(apiErrorMessage(e,editingActivity?'Could not update activity.':'Could not save activity.'))
   }
  }finally{
   setBusy(false)
  }
 }

 const confirmDeleteActivity=async()=>{
  if(!confirmDelete)return
  setDeleting(true);setError('');setSuccess('')
  try{
   await api.delete(`activities/${confirmDelete.id}/`)
   if(editingActivity?.id===confirmDelete.id)closeForm()
   setConfirmDelete(null)
   setSuccess('Activity deleted.')
   await load()
  }catch(e){
   const detailMsg=e.response?.data?.detail
   const isLockError=e.response?.status===409||(typeof detailMsg==='string'&&detailMsg.toLowerCase().includes('locked'))
   setConfirmDelete(null)
   if(isLockError){
    setError(typeof detailMsg==='string'?detailMsg:'Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
    await load()
   }else{
    setError(apiErrorMessage(e,'Could not delete activity.'))
   }
  }finally{
   setDeleting(false)
  }
 }

 const verify=async(id,verification_status)=>{try{await api.post(`activities/${id}/verify/`,{verification_status});await load();onNotificationsChanged?.()}catch{setError('Could not update verification status.')}}

 return <>
  <PageIntro
   title={user.role==='FACULTY'?'Academic activities':'Department activities'}
   description={user.role==='FACULTY'?'Maintain a complete record of your teaching, research and institutional contributions.':'Review academic activities submitted by faculty in your access scope.'}
   action={user.role==='FACULTY'?(isLocked?<button className="secondary-btn" disabled title="Appraisal is locked. Activities cannot be modified."><Lock size={16}/> Activities locked</button>:<button className="primary-btn" onClick={toggleAddForm}><Plus size={17}/> Add activity</button>):null}
  />
  {isLocked&&<div className="alert info" role="status"><Lock size={16}/><span>Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.</span></div>}
  {isRevision&&!isLocked&&<div className="alert warn" role="status"><AlertCircle size={16}/><span>Revision requested by reviewer: you may edit, add, or delete activities for {activePeriod?.name||'this appraisal period'} before resubmitting.</span></div>}
  {error&&<div className="alert error" role="alert">{error}</div>}
  {success&&<div className="alert success" role="status">{success}</div>}
  {show&&(editingActivity?!isItemLocked(editingActivity):!isLocked)&&<form className="panel activity-form" onSubmit={submit}>
   <div className="panel-heading">
    <div>
     <h3>{editingActivity?'Edit activity':'Add an activity'}</h3>
     <p>{editingActivity?'Update the saved activity details below or attach supporting evidence.':'Enter the activity details and attach evidence, if available.'}</p>
    </div>
    <button className="icon-button" type="button" onClick={closeForm} aria-label="Close activity form"><X size={18}/></button>
   </div>
   <div className="form-grid">
    <label>Activity category
     <select name="category" value={form.category} onChange={change}>{categoryOptions.map(x=><option value={x[0]} key={x[0]}>{x[1]}</option>)}</select>
     {fieldErrors.category&&<small className="field-error">{fieldErrors.category}</small>}
    </label>
    <label>Activity date
     <input type="date" name="activity_date" value={form.activity_date} onChange={change} required aria-invalid={Boolean(fieldErrors.activity_date)}/>
     {fieldErrors.activity_date&&<small className="field-error">{fieldErrors.activity_date}</small>}
    </label>
   </div>
   <label>Title
    <input name="title" value={form.title} onChange={change} required placeholder="Enter activity or publication title" aria-invalid={Boolean(fieldErrors.title)}/>
    {fieldErrors.title&&<small className="field-error">{fieldErrors.title}</small>}
   </label>
   <div className="form-grid">
    <label>Authors (optional)
     <input name="authors" value={form.authors} onChange={change}/>
     {fieldErrors.authors&&<small className="field-error">{fieldErrors.authors}</small>}
    </label>
    <label>Journal / venue / organization
     <input name="journal_or_venue" value={form.journal_or_venue} onChange={change}/>
     {fieldErrors.journal_or_venue&&<small className="field-error">{fieldErrors.journal_or_venue}</small>}
    </label>
   </div>
   <div className="form-grid">
    <label>DOI (if applicable)
     <input name="doi" value={form.doi} onChange={change}/>
     {fieldErrors.doi&&<small className="field-error">{fieldErrors.doi}</small>}
    </label>
    <label>Organizer / funding body
     <input name="organizer" value={form.organizer} onChange={change}/>
     {fieldErrors.organizer&&<small className="field-error">{fieldErrors.organizer}</small>}
    </label>
   </div>
   <label>Role / level (optional)
    <input name="role_or_level" value={form.role_or_level} onChange={change} placeholder="For example, Principal Investigator, Keynote Speaker, National"/>
    {fieldErrors.role_or_level&&<small className="field-error">{fieldErrors.role_or_level}</small>}
   </label>
   <label>Details
    <textarea name="description" value={form.description} onChange={change} rows="3"/>
    {fieldErrors.description&&<small className="field-error">{fieldErrors.description}</small>}
   </label>
   <label>Supporting evidence (PDF, PNG, JPG/JPEG — max {evidenceUploadMaxMb} MB per file; multiple files allowed)
    <input type="file" multiple accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/png,image/jpeg" onChange={handleFilesSelected}/>
    {fileError&&<small className="field-error" role="alert">{fileError}</small>}
   </label>
   {files.length>0&&<div className="staged-files" aria-label="Selected files to upload">
    <small className="hint">{files.length} file(s) ready to upload:</small>
    {files.map((item,idx)=><div className="evidence-item" key={`${item.name}-${idx}`}>
     <div className="evidence-meta">
      <span className="file-type-pill">{evidenceTypeLabel(item)}</span>
      <span className="evidence-name" title={item.name}>{item.name}</span>
      <small className="hint">({Math.max(1,Math.round(item.size/1024))} KB)</small>
     </div>
     <button type="button" className="tiny-btn red" onClick={()=>removeStagedFile(idx)} aria-label={`Remove selected ${item.name}`}>Remove</button>
    </div>)}
   </div>}
   {editingActivity?.evidence?.length>0&&<div className="staged-files" aria-label="Existing attached evidence">
    <small className="hint">Attached evidence ({editingActivity.evidence.length} file(s)):</small>
    <EvidenceList evidenceList={editingActivity.evidence} onPreview={setPreviewItem} canRemove={!isItemLocked(editingActivity)} onRemove={removeAttachedEvidence}/>
   </div>}
   <div className="form-actions">
    <button className="secondary-btn" type="button" onClick={closeForm} disabled={busy}>Cancel</button>
    <button className="primary-btn" disabled={busy}>{busy?'Saving…':(editingActivity?'Update activity':'Save activity')}</button>
   </div>
  </form>}
  <div className="panel table-panel">
   <div className="table-toolbar"><div><h3>Activity history</h3><p>{items.length} record(s) found</p></div><span className="hint">Only verified activities contribute to the score.</span></div>
   {items.length===0?<EmptyState title="No activities yet" description="Add your first research, teaching or academic activity."/>:<div className="table-wrap"><table><thead><tr><th>Activity</th><th>Category</th><th>Date</th><th>Evidence</th><th>Status</th><th>{user.role==='FACULTY'?'Actions':'Review'}</th></tr></thead><tbody>{items.map(a=>{const lockedRow=isItemLocked(a);return <tr key={a.id} className={highlightedActivityId===a.id?'highlighted-row':''}><td><b>{a.title}</b><small>{a.doi||a.journal_or_venue||a.faculty_name||''}</small>{a.reviewer_note&&<small className="hint">Reviewer note: {a.reviewer_note}</small>}</td><td>{a.category_label}</td><td>{fmtDate(a.activity_date)}</td><td>{a.evidence?.length ? <EvidenceList evidenceList={a.evidence} onPreview={setPreviewItem} /> : '—'}</td><td><StatusBadge status={a.verification_status}/></td><td>{user.role==='FACULTY'?(lockedRow?<span className="status-badge neutral" title="Locked because an appraisal for this period has been submitted"><Lock size={11}/> Locked</span>:<div className="inline-actions"><button type="button" className="tiny-btn" onClick={()=>startEdit(a)} disabled={busy||deleting} aria-label={`Edit ${a.title}`}><Pencil size={11}/> Edit</button><button type="button" className="tiny-btn red" onClick={()=>requestDelete(a)} disabled={busy||deleting} aria-label={`Delete ${a.title}`}><Trash2 size={11}/> Delete</button></div>):<div className="inline-actions"><button className="tiny-btn green" onClick={()=>verify(a.id,'VERIFIED')}>Verify</button><button className="tiny-btn red" onClick={()=>verify(a.id,'REJECTED')}>Reject</button></div>}</td></tr>})}</tbody></table></div>}
  </div>
  {confirmDelete&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&!deleting&&setConfirmDelete(null)}>
   <div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="delete-activity-heading" style={{maxWidth:'460px'}}>
    <div className="modal-heading">
     <div>
      <span className="eyebrow">CONFIRM DELETION</span>
      <h2 id="delete-activity-heading">Delete activity?</h2>
      <p>{confirmDelete.category_label} · {fmtDate(confirmDelete.activity_date)}</p>
     </div>
     <button className="icon-button" type="button" onClick={()=>setConfirmDelete(null)} disabled={deleting} aria-label="Close confirmation dialog"><X size={19}/></button>
    </div>
    <div className="modal-body">
     <p style={{fontSize:'12px',color:'#344a60',lineHeight:1.6,margin:0}}>Are you sure you want to permanently delete <b>{confirmDelete.title}</b>? This action cannot be undone.</p>
    </div>
    <div className="modal-actions">
     <button type="button" className="secondary-btn" onClick={()=>setConfirmDelete(null)} disabled={deleting}>Cancel</button>
     <button type="button" className="danger-btn" onClick={confirmDeleteActivity} disabled={deleting}>{deleting?'Deleting…':'Delete activity'}</button>
    </div>
   </div>
  </div>}
  <EvidencePreviewModal evidence={previewItem} onClose={()=>setPreviewItem(null)}/>
 </>
}

function Research({user}){
 const [query,setQuery]=useState('');const [results,setResults]=useState([]);const [busy,setBusy]=useState(false);const [error,setError]=useState('');const [message,setMessage]=useState('');const [importing,setImporting]=useState('')
 const [orcidQuery,setOrcidQuery]=useState('');const [orcidResults,setOrcidResults]=useState([]);const [orcidProfile,setOrcidProfile]=useState(null);const [orcidBusy,setOrcidBusy]=useState(false);const [orcidError,setOrcidError]=useState('')
 const [isLocked,setIsLocked]=useState(false)
 const checkLock=async()=>{
  if(user.role!=='FACULTY')return
  try{
   const [subRes,perRes]=await Promise.all([api.get('submissions/'),api.get('periods/')])
   const submissions=subRes.data.results||subRes.data||[]
   const periods=perRes.data.results||perRes.data||[]
   const activePeriod=periods.find(p=>p.is_active)
   const lockedStatuses=['SUBMITTED','UNDER_REVIEW','APPROVED','REJECTED']
   const activeSubmission=activePeriod?submissions.find(s=>s.period===activePeriod.id||s.period_name===activePeriod.name):null
   if(activeSubmission&&lockedStatuses.includes(activeSubmission.status)){
    setIsLocked(true)
   }
  }catch{}
 }
 useEffect(()=>{checkLock()},[])
 const search=async e=>{e.preventDefault();setBusy(true);setError('');setMessage('');try{const {data}=await api.get('research/crossref/',{params:{q:query}});setResults(data.results||[]);if(!data.results?.length)setMessage('No matching records found. Try another title or author.')}catch(e){setError(apiErrorMessage(e,'Publication search failed.'))}finally{setBusy(false)}}
 const importDoi=async doi=>{
  if(isLocked){
   setError('Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
   return
  }
  setImporting(doi);setError('');setMessage('')
  try{
   await api.post('research/crossref/import/',{doi})
   setMessage('Publication imported to your activities as pending verification.')
   setResults(results.filter(r=>r.doi!==doi))
  }catch(e){
   const detailMsg=e.response?.data?.detail
   const isLockError=e.response?.status===409||(typeof detailMsg==='string'&&detailMsg.toLowerCase().includes('locked'))
   if(isLockError){
    setIsLocked(true)
    setError('Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.')
   }else{
    setError(apiErrorMessage(e,'Could not import publication.'))
   }
  }finally{
   setImporting('')
  }
 }
 const searchOrcid=async e=>{e.preventDefault();setOrcidBusy(true);setOrcidError('');try{const {data}=await api.get('research/orcid/search/',{params:{q:orcidQuery}});setOrcidResults(data.results||[])}catch(e){setOrcidError(e.response?.data?.detail||'ORCID search failed.')}finally{setOrcidBusy(false)}}
 const linkOrcid=async id=>{setOrcidBusy(true);setOrcidError('');try{await api.patch('auth/me/',{orcid_id:id});const {data}=await api.get('research/orcid/profile/',{params:{orcid_id:id}});setOrcidProfile(data);setMessage('ORCID identifier saved to your profile. Publications still need manual confirmation and evidence.')}catch(e){setOrcidError(apiErrorMessage(e,'Could not save or look up this ORCID profile.'))}finally{setOrcidBusy(false)}}
 return <><PageIntro title="Publication finder" description="Discover scholarly records through Crossref and link a public ORCID researcher profile."/>{isLocked&&<div className="alert info" role="status"><Lock size={16}/><span>Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision.</span></div>}{user?.google_scholar_url&&<div className="notice-card"><BookOpen size={19}/><div><b>Google Scholar manual reference</b><p>Use your saved public profile to reconcile works manually; FacultyAdvance does not read it.</p><a href={user.google_scholar_url} target="_blank" rel="noreferrer">Open your Google Scholar profile</a></div></div>}<div className="panel search-panel"><form className="search-form" onSubmit={search}><div className="search-input"><Search size={18}/><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search by paper title, author or keyword…" required/></div><button className="primary-btn" disabled={busy}>{busy?'Searching…':'Search Crossref'}</button></form><p className="hint">Crossref results are suggestions, not proof of authorship. Confirm each record and attach institutional evidence.</p></div>{error&&<div className="alert error">{error}</div>}{message&&<div className="alert success">{message}</div>}{results.length>0&&<div className="research-results">{results.map((r,i)=><div className="panel research-card" key={r.doi||i}><div className="research-type">CROSSREF RESULT</div><h3>{r.title||'Untitled record'}</h3><p>{r.authors||'Author information not listed'}</p><div className="research-meta"><span>{r.venue||'Venue not listed'}</span><span>DOI: {r.doi||'Not available'}</span></div><button className="secondary-btn" disabled={!r.doi||importing===r.doi||isLocked} title={isLocked?'Appraisal is locked. Activities cannot be imported.':''} onClick={()=>importDoi(r.doi)}>{isLocked?<><Lock size={14}/> Locked</>:(importing===r.doi?'Importing…':'Import to my activities')} <ChevronRight size={15}/></button></div>)}</div>}<div className="panel search-panel"><h3>Link your ORCID profile</h3><p className="hint">Search the public ORCID registry, then confirm the matching researcher. This links the identifier to your account; it does not import works or prove authorship.</p><form className="search-form" onSubmit={searchOrcid}><div className="search-input"><Search size={18}/><input value={orcidQuery} onChange={e=>setOrcidQuery(e.target.value)} placeholder="Search ORCID by name or identifier" required/></div><button className="primary-btn" disabled={orcidBusy}>{orcidBusy?'Searching…':'Search ORCID'}</button></form>{orcidError&&<div className="alert error" role="alert">{orcidError}</div>}{orcidProfile&&<div className="status-row"><b>{orcidProfile.display_name}</b><span>{orcidProfile.orcid_id}</span></div>}{orcidResults.map(item=><div className="status-row" key={item.orcid_id}><span>{item.display_name} · {item.orcid_id}</span><button className="secondary-btn" disabled={orcidBusy} onClick={()=>linkOrcid(item.orcid_id)}>Link profile</button></div>)}</div><div className="notice-card"><BookOpen size={19}/><div><b>Google Scholar records</b><p>This app does not scrape Google Scholar. Save your public profile URL in your profile settings, then use it as a manual reference while adding works through Crossref or the activity form. Attach evidence for each claim.</p></div></div></>
}

function buildAppraisalTimeline(submission){
 if(!submission)return []
 const snapshots=Array.isArray(submission.snapshots)?[...submission.snapshots].sort((a,b)=>(a.version_number||0)-(b.version_number||0)):[]
 const reviews=Array.isArray(submission.reviews)?[...submission.reviews]:[]
 const latestReviewId=reviews[0]?.id??null
 const chronologicalReviews=[...reviews].sort((a,b)=>{
  const ta=new Date(a.created_at||0).getTime()||0
  const tb=new Date(b.created_at||0).getTime()||0
  if(ta!==tb)return ta-tb
  return (a.id||0)-(b.id||0)
 })

 const entries=[]
 if(snapshots.length>0){
  snapshots.forEach((snap,idx)=>{
   const ts=snap.created_at||submission.submitted_at
   entries.push({
    key:`snapshot-${snap.id||snap.version_number||idx}`,
    kind:'submission',
    status:'SUBMITTED',
    title:snap.version_number>1?`Revised appraisal resubmitted (v${snap.version_number})`:'Initial appraisal submitted',
    actor:'Faculty submission',
    timestamp:ts,
    comments:snap.faculty_statement||'',
    score:snap.total_score,
    isLatestDecision:false,
    isPastRevision:false,
    sortTime:new Date(ts||0).getTime()||0,
    seq:idx,
   })
  })
 }else if(submission.submitted_at){
  entries.push({
   key:`submission-${submission.id}`,
   kind:'submission',
   status:'SUBMITTED',
   title:'Initial appraisal submitted',
   actor:'Faculty submission',
   timestamp:submission.submitted_at,
   comments:submission.faculty_statement||'',
   score:submission.total_score,
   isLatestDecision:false,
   isPastRevision:false,
   sortTime:new Date(submission.submitted_at).getTime()||0,
   seq:0,
  })
 }

 let revisionCounter=0
 chronologicalReviews.forEach((rev,idx)=>{
  const isRevisionEntry=rev.decision==='REVISION'
  if(isRevisionEntry)revisionCounter+=1
  const isLatest=rev.id===latestReviewId
  const decisionTitle=isRevisionEntry
   ?`Revision requested (#${revisionCounter})`
   :`Reviewer decision: ${rev.decision_label||rev.decision.replace('_',' ').toLowerCase()}`
  entries.push({
   key:`review-${rev.id||idx}`,
   kind:'review',
   status:rev.decision,
   title:decisionTitle,
   actor:rev.reviewer_role?`${rev.reviewer_name||'Reviewer'} · ${rev.reviewer_role}`:(rev.reviewer_name||'Reviewer'),
   timestamp:rev.created_at,
   comments:rev.comments||'',
   isLatestDecision:isLatest,
   isPastRevision:isRevisionEntry&&(!isLatest||submission.status!=='REVISION'),
   sortTime:new Date(rev.created_at||0).getTime()||0,
   seq:100+idx,
  })
 })

 return entries.sort((a,b)=>a.sortTime!==b.sortTime?a.sortTime-b.sortTime:a.seq-b.seq)
}

function AppraisalDecisionHistory({submission}){
 if(!submission)return null
 const reviews=Array.isArray(submission.reviews)?submission.reviews:[]
 const latestReview=reviews[0]||null
 const revisionCount=reviews.filter(r=>r.decision==='REVISION').length
 const timeline=buildAppraisalTimeline(submission)

 return <section className="panel decision-history-panel" aria-label={`Review history for ${submission.period_name}`}>
  <div className="panel-heading">
   <div>
    <h3>Reviewer feedback & decision history — {submission.period_name}</h3>
    <p>Complete chronological record of submissions, revision requests, reviewer comments and status transitions.</p>
   </div>
   <div className="inline-actions">
    <span className="hint">Current status:</span>
    <StatusBadge status={submission.status}/>
   </div>
  </div>

  {latestReview?<div className={`latest-decision-card tone-${latestReview.decision.toLowerCase()}`} role="region" aria-label="Latest reviewer decision">
   <div className="latest-decision-top">
    <div>
     <span className="eyebrow">LATEST REVIEWER DECISION</span>
     <div className="latest-decision-heading">
      <StatusBadge status={latestReview.decision}/>
      <b>{latestReview.reviewer_name||'Reviewer'}</b>
      {latestReview.reviewer_role&&<span className="hint">({latestReview.reviewer_role})</span>}
     </div>
    </div>
    <time className="decision-timestamp" dateTime={latestReview.created_at||''}>{fmtDateTime(latestReview.created_at)}</time>
   </div>
   <p className="latest-decision-comment">{latestReview.comments||'No reviewer comments were provided with this decision.'}</p>
   {revisionCount>0&&<small className="hint">{reviews.length} total review decision(s) · {revisionCount} revision request(s) recorded</small>}
  </div>:<div className="latest-decision-empty">
   <b>No reviewer decision recorded yet</b>
   <p>Your appraisal was submitted on {fmtDateTime(submission.submitted_at)} and is awaiting reviewer evaluation.</p>
  </div>}

  <h4 className="timeline-heading">Chronological status & feedback history ({timeline.length})</h4>
  <ol className="decision-timeline">
   {timeline.map(entry=><li key={entry.key} className={`timeline-entry ${entry.kind} ${entry.isLatestDecision?'latest':''}`}>
    <div className="timeline-marker"/>
    <div className="timeline-body">
     <div className="timeline-meta">
      <StatusBadge status={entry.status}/>
      <b>{entry.title}</b>
      {entry.isLatestDecision&&<span className="notif-state-pill unread">Latest decision</span>}
      {entry.isPastRevision&&<span className="status-badge orange">Previous revision request</span>}
      <time className="timeline-time" dateTime={entry.timestamp||''}>{fmtDateTime(entry.timestamp)}</time>
     </div>
     <div className="timeline-actor">{entry.actor}{entry.score!=null&&` · Verified score snapshot: ${moneyOrScore(entry.score)} pts`}</div>
     {entry.comments
      ?<p className="timeline-comment">{entry.kind==='submission'?`Statement: "${entry.comments}"`:entry.comments}</p>
      :(entry.kind==='review'&&<p className="timeline-comment muted-comment">No written comment provided.</p>)}
    </div>
   </li>)}
  </ol>
 </section>
}

function Appraisal({user,onNotificationsChanged}){
 const location=useLocation()
 const highlightedSubmissionId=Number(new URLSearchParams(location.search).get('submission')||0)
 const [score,setScore]=useState(null);const [periods,setPeriods]=useState([]);const [subs,setSubs]=useState([]);const [statement,setStatement]=useState('');const [selectedHistoryId,setSelectedHistoryId]=useState(0);const [busy,setBusy]=useState(false);const [error,setError]=useState('');const [success,setSuccess]=useState('')
 const load=()=>Promise.all([api.get('score/').then(r=>setScore(r.data)),api.get('periods/').then(r=>setPeriods(r.data.results||r.data)),api.get('submissions/').then(r=>setSubs(r.data.results||r.data))]).catch(()=>setError('Could not load appraisal information.'))
 useEffect(()=>{load()},[])
 useEffect(()=>{
  if(highlightedSubmissionId&&subs.some(s=>s.id===highlightedSubmissionId)){
   setSelectedHistoryId(highlightedSubmissionId)
  }
 },[highlightedSubmissionId,subs])
 const activePeriod=periods.find(p=>p.is_active)
 const activeSubmission=activePeriod?subs.find(s=>s.period===activePeriod.id||s.period_name===activePeriod.name):null
 const focusedSubmission=subs.find(s=>s.id===selectedHistoryId)||activeSubmission||subs[0]||null
 const isRevision=activeSubmission?.status==='REVISION'
 const latestActiveReview=activeSubmission?.reviews?.[0]||null
 const isLockedSubmission=activeSubmission&&['SUBMITTED','UNDER_REVIEW','APPROVED','REJECTED'].includes(activeSubmission.status)

 const submit=async()=>{
  setBusy(true);setError('');setSuccess('')
  try{
   await api.post('submissions/submit/',{faculty_statement:statement})
   setStatement('')
   setSuccess(isRevision?'Your revised appraisal has been resubmitted for review.':'Your appraisal has been submitted for review.')
   await load()
   onNotificationsChanged?.()
  }catch(e){
   setError(apiErrorMessage(e,'Submission failed.'))
  }finally{
   setBusy(false)
  }
 }
 const download=async id=>{try{const r=await api.get(`submissions/${id}/pdf/`,{responseType:'blob'});const url=URL.createObjectURL(r.data);const a=document.createElement('a');a.href=url;a.download=`faculty-appraisal-${id}.pdf`;a.click();if(typeof URL.revokeObjectURL==='function')URL.revokeObjectURL(url)}catch{setError('Could not download report.')}}
 return <><PageIntro title="My appraisal" description="Review your verified activity score, submit your annual appraisal and track review decisions."/>{error&&<div className="alert error">{error}</div>}{success&&<div className="alert success">{success}</div>}<div className="appraisal-summary"><div className="score-card"><span className="eyebrow light-text">CURRENT INDICATIVE SCORE</span><strong>{score?.policy?.configured?moneyOrScore(score.total_score):'—'}</strong><span>Points from verified activities</span><div className="score-foot">Final evaluation is subject to your institution's approved policy.</div></div><div className="panel score-breakdown"><div className="panel-heading"><div><h3>Score breakdown</h3><p>Only verified records are included{score?.policy?.version?` · Policy v${score.policy.version}`:''}.</p></div><ChartNoAxesCombined size={20}/></div>{score?.breakdown?.map(row=>{const hasCap=row.max_points!==null&&row.max_points!==undefined;const isCapped=Boolean(row.is_capped)||(hasCap&&Number(row.raw_subtotal||0)>Number(row.max_points));const isDisabled=row.is_enabled===false;return <div className="breakdown-row" key={row.category}><div className="breakdown-label-group"><span>{row.label} <small>({row.verified_count} verified × {moneyOrScore(row.points_per_item)} pts{hasCap?` · max ${moneyOrScore(row.max_points)} pts`:' · no cap'})</small></span>{isDisabled&&<span className="status-badge neutral">Disabled</span>}{isCapped&&<span className="status-badge warn" title={`Uncapped score: ${moneyOrScore(row.raw_subtotal)} points`}>Capped at {moneyOrScore(row.max_points)}</span>}</div><b>{moneyOrScore(row.subtotal)}</b></div>})}<div className="breakdown-row breakdown-total"><span><b>Total verified score</b></span><b>{score?.policy?.configured?`${moneyOrScore(score?.total_score)} pts`:'—'}</b></div></div></div>{score?.note&&<div className={`alert ${score.policy?.configured?'success':'error'} score-note`} role="status">{score.note}</div>}{activePeriod&&activePeriod.has_effective_policy===false&&<div className="alert warn" role="status">{activePeriod.policy_warning||`No approved appraisal policy is configured for ${activePeriod.name}. Create and approve one on the Criteria page before submissions open.`}</div>}{isRevision&&<div className="alert warn revision-instructions-box" role="alert"><AlertCircle size={18}/><div><b>Revision requested — action required</b>{latestActiveReview&&<p className="revision-feedback-quote"><b>{latestActiveReview.reviewer_name||'Reviewer'}</b> ({fmtDateTime(latestActiveReview.created_at)}): "{latestActiveReview.comments}"</p>}<ol className="revision-steps"><li>Open <Link to="/activities"><b>My activities</b></Link> to add, edit, or upload supporting evidence for activities in <b>{activePeriod?.name||'this appraisal period'}</b>.</li><li>Summarize your updates below and click <b>Resubmit appraisal for review</b> to re-lock and send your revised submission to your reviewer.</li></ol><Link to="/activities" className="secondary-btn" style={{marginTop:'8px'}}>Update my activities <ChevronRight size={14}/></Link></div></div>}{isLockedSubmission&&<div className="alert info" role="status"><Lock size={16}/><span>Your appraisal is currently <b>{activeSubmission.status.replace('_',' ').toLowerCase()}</b> and locked. Activities cannot be modified unless your reviewer requests a revision.</span></div>}{user.role==='FACULTY'&&(!activeSubmission||isRevision)&&<div className="panel submit-panel"><div><h3>{isRevision?'Resubmit revised appraisal':'Submit appraisal'}</h3><p>{isRevision?'Ensure your revised activities and supporting documents are accurate before resubmitting. Resubmitting will re-lock activities.':'Check that activities and supporting evidence are complete before submitting.'}</p><div className="period-info">Active appraisal period: <b>{activePeriod?.name||'No active period configured'}</b></div></div><label>Faculty statement / summary<textarea rows="3" value={statement} onChange={e=>setStatement(e.target.value)} placeholder="Summarize your key contributions or revisions made…"/></label><button className="primary-btn" onClick={submit} disabled={busy||!periods.some(p=>p.is_active)||!score?.policy?.configured}>{busy?'Submitting…':(isRevision?'Resubmit appraisal for review':'Submit for review')} <ChevronRight size={16}/></button></div>}{focusedSubmission&&<AppraisalDecisionHistory submission={focusedSubmission}/>}<div className="panel table-panel"><div className="table-toolbar"><div><h3>Submission history</h3><p>Track your submitted appraisal reports and open decision history for any period.</p></div></div>{subs.length===0?<EmptyState title="No submissions yet" description="Your submitted appraisal forms will appear here."/>:<div className="table-wrap"><table><thead><tr><th>Appraisal period</th><th>Submitted</th><th>Score</th><th>Status</th><th>Latest Decision & Feedback</th><th>Actions</th></tr></thead><tbody>{subs.map(s=>{const latest=s.reviews?.[0];const revReqCount=(s.reviews||[]).filter(r=>r.decision==='REVISION').length;const isFocused=focusedSubmission?.id===s.id;return <tr key={s.id} className={highlightedSubmissionId===s.id||isFocused?'highlighted-row':''}><td><b>{s.period_name}</b></td><td>{fmtDateTime(s.submitted_at)}</td><td>{moneyOrScore(s.total_score)}</td><td><StatusBadge status={s.status}/></td><td>{latest?<div className="table-feedback-cell"><small><b>{latest.reviewer_name||'Reviewer'}</b> · {fmtDateTime(latest.created_at)}</small><small className="table-feedback-comment">{latest.comments||'No comment'}</small>{(s.reviews.length>1||revReqCount>0)&&<small className="hint">{s.reviews.length} decision(s){revReqCount>0?` · ${revReqCount} revision request(s)`:''}</small>}</div>:<span className="hint">Awaiting review</span>}</td><td><div className="inline-actions">{subs.length>1&&<button type="button" className="tiny-btn" onClick={()=>setSelectedHistoryId(s.id)}>{isFocused?'Viewing':'History'}</button>}<button type="button" className="download-btn" onClick={()=>download(s.id)}><ArrowDownToLine size={15}/> PDF</button></div></td></tr>})}</tbody></table></div>}</div></>
}

function Reviews({user,onNotificationsChanged}){
 const location=useLocation()
 const targetSubmissionId=Number(new URLSearchParams(location.search).get('submission')||0)
 const [subs,setSubs]=useState([]);const [selected,setSelected]=useState(null);const [activities,setActivities]=useState([]);const [comments,setComments]=useState('');const [busy,setBusy]=useState(false);const [error,setError]=useState('');const [sort,setSort]=useState('-submitted_at');const [search,setSearch]=useState('');const [page,setPage]=useState(1);const [pageInfo,setPageInfo]=useState({count:0,next:null,previous:null});const [previewItem,setPreviewItem]=useState(null)
 const openedTargetRef=useRef(0)
 const load=()=>api.get('submissions/',{params:{ordering:sort,search,page}}).then(r=>{setSubs(r.data.results||r.data);setPageInfo({count:r.data.count??r.data.length,next:r.data.next,previous:r.data.previous})}).catch(()=>setError('Could not load submissions.'))
 useEffect(()=>{load()},[sort,page])
 const open=async s=>{setSelected(s);setComments('');const r=await api.get('activities/',{params:{faculty:s.faculty}});setActivities(r.data.results||r.data)}
 useEffect(()=>{
  if(!targetSubmissionId||openedTargetRef.current===targetSubmissionId)return
  const match=subs.find(item=>item.id===targetSubmissionId)
  if(match){
   openedTargetRef.current=targetSubmissionId
   open(match).catch(()=>{})
   return
  }
  if(subs.length>0){
   openedTargetRef.current=targetSubmissionId
   api.get(`submissions/${targetSubmissionId}/`).then(r=>{if(r?.data?.id)open(r.data)}).catch(()=>{})
  }
 },[targetSubmissionId,subs])
 const decision=async value=>{
  if(!selected)return
  if(value==='REVISION'&&!comments.trim()){
   setError('Reviewer comments are mandatory when requesting a revision.')
   return
  }
  setBusy(true);setError('')
  try{
   await api.post(`submissions/${selected.id}/review/`,{decision:value,comments:comments.trim()})
   setSelected(null)
   await load()
   onNotificationsChanged?.()
  }catch(e){
   setError(apiErrorMessage(e,'Review could not be saved.'))
  }finally{
   setBusy(false)
  }
 }
 const verify=async(id,value)=>{try{await api.post(`activities/${id}/verify/`,{verification_status:value});const r=await api.get('activities/',{params:{faculty:selected.faculty}});setActivities(r.data.results||r.data);onNotificationsChanged?.()}catch{setError('Could not update activity verification.')}}
 const download=async id=>{try{const r=await api.get(`submissions/${id}/pdf/`,{responseType:'blob'});const url=URL.createObjectURL(r.data);const a=document.createElement('a');a.href=url;a.download=`appraisal-${id}.pdf`;a.click();URL.revokeObjectURL(url)}catch{setError('Could not download report.')}}
 return <><PageIntro title="Appraisal reviews" description="Review faculty submissions, verify activity evidence and record appraisal decisions."/><div className="review-tools"><div className="search-input"><Search size={17}/><input placeholder="Search faculty, employee code or department" value={search} onChange={e=>setSearch(e.target.value)} onKeyDown={e=>e.key==='Enter'&&(page===1?load():setPage(1))}/></div><select value={sort} onChange={e=>setSort(e.target.value)}><option value="-submitted_at">Newest submissions</option><option value="faculty__first_name">Faculty name A–Z</option><option value="faculty__employee_code">Employee code</option><option value="total_score">Score (low to high)</option></select><button className="secondary-btn" onClick={()=>page===1?load():setPage(1)}>Apply</button></div>{error&&<div className="alert error">{error}</div>}<div className="panel table-panel"><div className="table-wrap"><table><thead><tr><th>Faculty member</th><th>Department</th><th>Period</th><th>Submitted</th><th>Score</th><th>Status</th><th>Actions</th></tr></thead><tbody>{subs.map(s=><tr key={s.id}><td><b>{s.faculty_name}</b><small>{s.employee_code||'No employee code'}</small></td><td>{s.department}</td><td>{s.period_name}</td><td>{fmtDate(s.submitted_at)}</td><td>{moneyOrScore(s.total_score)}</td><td><StatusBadge status={s.status}/></td><td><div className="inline-actions"><button className="tiny-btn" onClick={()=>open(s)}>Review</button><button className="download-btn" onClick={()=>download(s.id)}><ArrowDownToLine size={14}/></button></div></td></tr>)}</tbody></table>{subs.length===0&&<EmptyState title="No appraisal submissions" description="Faculty submissions will appear here once they are submitted."/>}</div><div className="table-toolbar"><span className="hint">{pageInfo.count} submissions ? page {page}</span><div className="inline-actions"><button className="secondary-btn" disabled={!pageInfo.previous} onClick={()=>setPage(p=>Math.max(1,p-1))}>Previous</button><button className="secondary-btn" disabled={!pageInfo.next} onClick={()=>setPage(p=>p+1)}>Next</button></div></div></div>{selected&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&setSelected(null)}><div className="review-modal"><div className="modal-heading"><div><span className="eyebrow">APPRAISAL REVIEW</span><h2>{selected.faculty_name}</h2><p>{selected.employee_code} · {selected.department} · {selected.period_name}</p></div><button className="icon-button" onClick={()=>setSelected(null)}><X size={19}/></button></div><div className="modal-body"><div className="status-row"><span>Current status</span><StatusBadge status={selected.status}/></div><div className="status-row"><span>Indicative verified score</span><b>{moneyOrScore(selected.total_score)} points</b></div><h3>Activities and evidence</h3>{activities.length===0?<p className="muted">No linked activity records were found.</p>:activities.map(a=><div className="review-activity" key={a.id}><div><b>{a.title}</b><span>{a.category_label} · {fmtDate(a.activity_date)}</span><small>{a.doi||a.journal_or_venue}</small>{a.evidence?.length>0&&<div style={{marginTop:'6px'}}><EvidenceList evidenceList={a.evidence} onPreview={setPreviewItem}/></div>}</div><StatusBadge status={a.verification_status}/><div className="inline-actions"><button className="tiny-btn green" onClick={()=>verify(a.id,'VERIFIED')}>Verify</button><button className="tiny-btn red" onClick={()=>verify(a.id,'REJECTED')}>Reject</button></div></div>)}<label>Reviewer comments<textarea value={comments} onChange={e=>setComments(e.target.value)} rows="3" placeholder="Add feedback or explain the decision…"/></label></div><div className="modal-actions"><button className="secondary-btn" onClick={()=>decision('UNDER_REVIEW')} disabled={busy}>Mark under review</button><button className="secondary-btn" onClick={()=>decision('REVISION')} disabled={busy}>Request revision</button><button className="danger-btn" onClick={()=>decision('REJECTED')} disabled={busy}>Reject</button><button className="primary-btn" onClick={()=>decision('APPROVED')} disabled={busy}>Approve appraisal</button></div></div></div>}<EvidencePreviewModal evidence={previewItem} onClose={()=>setPreviewItem(null)}/></>
}

function StatusBadge({status}){const map={VERIFIED:['Verified','good'],ACTIVE:['Active','good'],SUPERSEDED:['Approved / Superseded','neutral'],SCHEDULED:['Scheduled','info'],DRAFT:['Draft','warn'],RETIRED:['Archived','neutral'],APPROVED:['Approved','good'],PENDING:['Pending','warn'],SUBMITTED:['Submitted','info'],UNDER_REVIEW:['Under review','warn'],REVISION:['Revision requested','orange'],REJECTED:['Rejected','bad']};const [label,cls]=map[status]||[status||'Not submitted','neutral'];return <span className={`status-badge ${cls}`}>{label}</span>}

async function triggerAuthorizedDownload(evidence){
 const {data}=await api.get(`evidence/${evidence.id}/download/`,{responseType:'blob'})
 const url=URL.createObjectURL(data)
 const link=document.createElement('a')
 link.href=url
 link.download=evidence.original_name||'evidence'
 link.click()
 if(typeof URL.revokeObjectURL==='function')URL.revokeObjectURL(url)
}

function EvidenceRow({evidence,onPreview,canRemove=false,onRemove}){
 const [busy,setBusy]=useState(false)
 const [error,setError]=useState('')
 const name=evidence.original_name||'Document'
 const typeLabel=evidenceTypeLabel(evidence)
 const previewable=isEvidencePreviewable(evidence)

 const download=async()=>{
  setBusy(true);setError('')
  try{
   await triggerAuthorizedDownload(evidence)
  }catch(err){
   const st=err.response?.status
   if(st===403)setError('Not authorized to download this file.')
   else if(st===401)setError('Sign in to access this file.')
   else if(st===404)setError('Evidence file not found.')
   else setError('Download failed. Try again.')
  }finally{setBusy(false)}
 }

 return <div className="evidence-row-wrap">
  <div className="evidence-item">
   <div className="evidence-meta">
    <span className="file-type-pill">{typeLabel}</span>
    <span className="evidence-name" title={name}>{name}</span>
   </div>
   <div className="inline-actions">
    {previewable&&onPreview&&<button type="button" className="tiny-btn" onClick={()=>onPreview(evidence)} aria-label={`Preview ${name}`}><Eye size={11}/> Preview</button>}
    <button type="button" className="download-btn" onClick={download} disabled={busy} aria-label={`Download ${name}`}><ArrowDownToLine size={12}/> {busy?'…':'Download'}</button>
    {canRemove&&onRemove&&<button type="button" className="tiny-btn red" onClick={()=>onRemove(evidence)} aria-label={`Remove ${name}`}><Trash2 size={11}/></button>}
   </div>
  </div>
  {error&&<small className="field-error" role="alert" style={{display:'block',marginTop:'2px'}}>{error}</small>}
 </div>
}

function EvidenceList({evidenceList,onPreview,canRemove=false,onRemove}){
 if(!evidenceList?.length)return null
 return <div className="evidence-list">
  {evidenceList.map(ev=><EvidenceRow key={ev.id} evidence={ev} onPreview={onPreview} canRemove={canRemove} onRemove={onRemove}/>)}
 </div>
}

function EvidencePreviewModal({evidence,onClose}){
 const [previewUrl,setPreviewUrl]=useState('')
 const [loading,setLoading]=useState(false)
 const [error,setError]=useState('')
 const [downloading,setDownloading]=useState(false)

 useEffect(()=>{
  if(!evidence){
   setPreviewUrl('')
   setError('')
   return
  }
  let active=true
  let objectUrl=''
  setLoading(true)
  setError('')
  setPreviewUrl('')
  api.get(`evidence/${evidence.id}/preview/`,{responseType:'blob'})
   .then(({data})=>{
    if(!active)return
    const typeLabel=evidenceTypeLabel(evidence)
    const fallbackMime=typeLabel==='PDF'?'application/pdf':(typeLabel==='PNG'?'image/png':'image/jpeg')
    const mime=evidence.content_type||data?.type||fallbackMime
    const blob=data instanceof Blob?new Blob([data],{type:mime}):new Blob([data],{type:fallbackMime})
    objectUrl=URL.createObjectURL(blob)
    setPreviewUrl(objectUrl)
   })
   .catch(err=>{
    if(!active)return
    const st=err.response?.status
    if(st===403)setError('Not authorized to preview this file.')
    else if(st===401)setError('Sign in to access this file.')
    else if(st===404)setError('Evidence file not found.')
    else setError('Preview could not be loaded.')
   })
   .finally(()=>{
    if(active)setLoading(false)
   })
  return ()=>{
   active=false
   if(objectUrl&&typeof URL.revokeObjectURL==='function')URL.revokeObjectURL(objectUrl)
  }
 },[evidence])

 if(!evidence)return null
 const name=evidence.original_name||'Document'
 const typeLabel=evidenceTypeLabel(evidence)
 const handleDownload=async()=>{
  setDownloading(true)
  try{await triggerAuthorizedDownload(evidence)}catch{setError('Download failed. Try again.')}finally{setDownloading(false)}
 }

 return <div className="modal-backdrop" style={{zIndex:20}} onMouseDown={e=>e.target===e.currentTarget&&onClose()}>
  <div className="review-modal" role="dialog" aria-modal="true" aria-label={`Preview ${name}`}>
   <div className="modal-heading">
    <div>
     <span className="eyebrow">EVIDENCE PREVIEW</span>
     <h2>{name}</h2>
     <p><span className="file-type-pill">{typeLabel}</span> Authorized inline preview</p>
    </div>
    <button type="button" className="icon-button" onClick={onClose} aria-label="Close preview"><X size={19}/></button>
   </div>
   <div className="modal-body">
    {loading&&<div className="loading-card">Loading secure preview…</div>}
    {error&&<div className="alert error" role="alert">{error}</div>}
    {!loading&&!error&&previewUrl&&(typeLabel==='PDF'
     ?<iframe className="evidence-preview-frame" src={previewUrl} title={name}/>
     :<div className="evidence-preview-img-wrap"><img className="evidence-preview-img" src={previewUrl} alt={name}/></div>
    )}
   </div>
   <div className="modal-actions">
    <button type="button" className="secondary-btn" onClick={onClose}>Close</button>
    <button type="button" className="primary-btn" onClick={handleDownload} disabled={downloading}><ArrowDownToLine size={15}/> {downloading?'Downloading…':'Download file'}</button>
   </div>
  </div>
 </div>
}

function AdminAccountsTab({role,label}){
 const [rows,setRows]=useState([]);const [search,setSearch]=useState('');const [appliedSearch,setAppliedSearch]=useState('');const [page,setPage]=useState(1);const [pageInfo,setPageInfo]=useState({count:0,next:null,previous:null})
 const [loading,setLoading]=useState(true);const [error,setError]=useState('');const [success,setSuccess]=useState('')
 const [editingId,setEditingId]=useState(null);const [department,setDepartment]=useState('');const [busy,setBusy]=useState(false)
 const load=async()=>{
  setLoading(true);setError('')
  try{
   const {data}=await api.get('users/',{params:{role,search:appliedSearch||undefined,page,ordering:'first_name'}})
   setRows(data.results||data||[]);setPageInfo({count:data.count??(data.results||data||[]).length,next:data.next||null,previous:data.previous||null})
  }catch(e){setError(apiErrorMessage(e,`Unable to load ${label.toLowerCase()} accounts.`))}finally{setLoading(false)}
 }
 useEffect(()=>{load()},[role,appliedSearch,page])
 const applySearch=e=>{e.preventDefault();setPage(1);setAppliedSearch(search.trim())}
 const startEdit=u=>{setEditingId(u.id);setDepartment(u.department||'');setSuccess('');setError('')}
 const saveDepartment=async u=>{
  const value=department.trim()
  if(!value){setError('Department cannot be empty.');return}
  setBusy(true);setError('');setSuccess('')
  try{
   const {data}=await api.patch(`users/${u.id}/`,{department:value})
   setRows(current=>current.map(item=>item.id===u.id?{...item,...data}:item))
   setEditingId(null);setSuccess(`Department for ${u.first_name||u.username} updated to ${data.department}.`)
  }catch(e){setError(apiErrorMessage(e,'Could not update department.'))}finally{setBusy(false)}
 }
 return <div className="panel table-panel">
  <div className="table-toolbar"><div><h3>{label} accounts</h3><p>{pageInfo.count} account(s) · assign or correct each account's department.</p></div>
   <form className="search-form" onSubmit={applySearch} role="search"><div className="search-input"><Search size={16}/><input aria-label={`Search ${label.toLowerCase()} accounts`} value={search} onChange={e=>setSearch(e.target.value)} placeholder="Name, username, employee code or department"/></div><button className="secondary-btn" type="submit">Search</button></form></div>
  {error&&<div className="alert error" role="alert" style={{margin:'0 20px'}}>{error}</div>}
  {success&&<div className="alert success" role="status" style={{margin:'0 20px'}}>{success}</div>}
  {loading?<div className="loading-card">Loading accounts…</div>:rows.length===0?<EmptyState title={`No ${label.toLowerCase()} accounts found`} description={appliedSearch?'Try a different search term.':'Accounts will appear here once they exist.'}/>:<div className="table-wrap"><table><thead><tr><th>Name</th><th>Username</th><th>Employee code</th><th>Email</th><th>Department</th><th>Actions</th></tr></thead><tbody>{rows.map(u=><tr key={u.id}><td><b>{`${u.first_name||''} ${u.last_name||''}`.trim()||u.username}</b><small>{u.designation||''}</small></td><td>{u.username}</td><td>{u.employee_code||'—'}</td><td>{u.email||'—'}</td><td>{editingId===u.id?<input aria-label={`Department for ${u.username}`} value={department} onChange={e=>setDepartment(e.target.value)} maxLength={120}/>:(u.department||'Unassigned')}</td><td>{editingId===u.id?<div className="inline-actions"><button type="button" className="tiny-btn green" onClick={()=>saveDepartment(u)} disabled={busy}>{busy?'Saving…':'Save'}</button><button type="button" className="tiny-btn" onClick={()=>setEditingId(null)} disabled={busy}>Cancel</button></div>:<button type="button" className="tiny-btn" onClick={()=>startEdit(u)} aria-label={`Change department for ${u.username}`}><Pencil size={11}/> Change department</button>}</td></tr>)}</tbody></table></div>}
  {(pageInfo.previous||pageInfo.next)&&<div className="table-toolbar"><span className="hint">Page {page}</span><div className="inline-actions"><button type="button" className="secondary-btn" disabled={!pageInfo.previous||loading} onClick={()=>setPage(p=>Math.max(1,p-1))}>Previous</button><button type="button" className="secondary-btn" disabled={!pageInfo.next||loading} onClick={()=>setPage(p=>p+1)}>Next</button></div></div>}
 </div>
}

function AdminPeriodsTab(){
 const blank={name:'',start_date:'',end_date:''}
 const [periods,setPeriods]=useState([]);const [loading,setLoading]=useState(true);const [error,setError]=useState('');const [success,setSuccess]=useState('');const [policyWarning,setPolicyWarning]=useState(null)
 const [form,setForm]=useState(blank);const [editing,setEditing]=useState(null);const [viewing,setViewing]=useState(null);const [showForm,setShowForm]=useState(false);const [fieldErrors,setFieldErrors]=useState({});const [busy,setBusy]=useState(false)
 const [confirmActivatePeriod,setConfirmActivatePeriod]=useState(null)
 const [confirmDeletePeriod,setConfirmDeletePeriod]=useState(null)
 const [replacementPeriodId,setReplacementPeriodId]=useState('')
 const [confirmNoActive,setConfirmNoActive]=useState(false)
 const activateInFlightRef=useRef(false)
 const deleteInFlightRef=useRef(false)
 const load=async()=>{setLoading(true);try{const {data}=await api.get('periods/');setPeriods(data.results||data||[])}catch(e){setError(apiErrorMessage(e,'Unable to load appraisal periods.'))}finally{setLoading(false)}}
 useEffect(()=>{load()},[])
 const openCreate=()=>{setEditing(null);setViewing(null);setForm(blank);setFieldErrors({});setError('');setSuccess('');setPolicyWarning(null);setShowForm(true)}
 const openEdit=p=>{if(p.is_archived)return;setEditing(p);setViewing(null);setForm({name:p.name,start_date:p.start_date,end_date:p.end_date});setFieldErrors({});setError('');setSuccess('');setPolicyWarning(null);setShowForm(true)}
 const openView=p=>{setViewing(p);setShowForm(false);setEditing(null);setError('');setSuccess('')}
 const change=e=>{setForm(current=>({...current,[e.target.name]:e.target.value}))}
 const editDateImpactWarning=Boolean(editing&&Number(editing.submission_count||0)>0&&(form.start_date!==editing.start_date||form.end_date!==editing.end_date))
 const submit=async e=>{
  e.preventDefault();setBusy(true);setError('');setSuccess('');setPolicyWarning(null);setFieldErrors({})
  try{
   if(editing)await api.patch(`periods/${editing.id}/`,form);else await api.post('periods/',form)
   setSuccess(editing?'Appraisal period updated.':'Appraisal period created. Activate it when it should accept submissions.')
   setShowForm(false);setEditing(null);setForm(blank);await load()
  }catch(err){
   const data=err.response?.data
   if(data&&typeof data==='object'&&!data.detail){const next={};Object.entries(data).forEach(([k,v])=>{next[k]=(Array.isArray(v)?v:[v]).join(' ')});setFieldErrors(next)}
   setError(apiErrorMessage(err,'Could not save the appraisal period.'))
  }finally{setBusy(false)}
 }
 const requestActivate=p=>{setError('');setSuccess('');setPolicyWarning(null);setConfirmActivatePeriod(p)}
 const confirmActivateAction=async()=>{
  const p=confirmActivatePeriod
  if(!p||activateInFlightRef.current||busy)return
  activateInFlightRef.current=true
  setBusy(true);setError('');setSuccess('');setPolicyWarning(null)
  try{
   const {data}=await api.post(`periods/${p.id}/activate/`)
   setConfirmActivatePeriod(null)
   if(data?.has_effective_policy){
    setSuccess(`${data.name||p.name} is now active with Policy Version ${data.effective_policy_version}.`)
   }else{
    setSuccess(`${data?.name||p.name} is now the active appraisal period.`)
    setPolicyWarning({
     periodId:data?.id||p.id,
     periodName:data?.name||p.name,
     message:data?.policy_warning||`No approved appraisal policy is configured for ${data?.name||p.name}. Create and approve one on the Criteria page.`,
    })
   }
   await load()
  }catch(err){
   setConfirmActivatePeriod(null)
   setError(apiErrorMessage(err,'Could not activate this period.'))
  }finally{
   activateInFlightRef.current=false
   setBusy(false)
  }
 }
 const requestDeletePeriod=p=>{
  setError('');setSuccess('');setPolicyWarning(null)
  setReplacementPeriodId('')
  setConfirmNoActive(false)
  setConfirmDeletePeriod(p)
 }
 const confirmDeleteAction=async()=>{
  const p=confirmDeletePeriod
  if(!p||deleteInFlightRef.current||busy)return
  if(p.is_active&&!replacementPeriodId&&!confirmNoActive){
   setError('Select a replacement appraisal period or confirm leaving no active appraisal period.')
   return
  }
  deleteInFlightRef.current=true
  setBusy(true);setError('');setSuccess('');setPolicyWarning(null)
  try{
   const {data}=await api.delete(`periods/${p.id}/`,{
    data:{
     replacement_period:replacementPeriodId?Number(replacementPeriodId):null,
     confirm_no_active_period:Boolean(confirmNoActive),
    },
   })
   if(viewing?.id===p.id)setViewing(null)
   if(editing?.id===p.id){setEditing(null);setShowForm(false)}
   setConfirmDeletePeriod(null)
   setSuccess(data?.detail||`Appraisal period "${p.name}" updated.`)
   await load()
  }catch(err){
   setError(apiErrorMessage(err,'Unable to delete or archive appraisal period.'))
  }finally{
   deleteInFlightRef.current=false
   setBusy(false)
  }
 }
 const currentActivePeriod=periods.find(p=>p.is_active&&!p.is_archived)||null
 const deletePeriodReferenced=Boolean(confirmDeletePeriod&&(Number(confirmDeletePeriod.submission_count||0)>0||Number(confirmDeletePeriod.policy_count||0)>0))
 const deletePeriodReplacementOptions=confirmDeletePeriod?periods.filter(p=>p.id!==confirmDeletePeriod.id&&!p.is_archived):[]
 return <div className="panel table-panel">
  <div className="table-toolbar"><div><h3>Appraisal periods</h3><p>Only one period can be active at a time. Policies are managed from the Criteria page.</p></div><button type="button" className="primary-btn" onClick={openCreate}><Plus size={15}/> New period</button></div>
  {error&&<div className="alert error" role="alert" style={{margin:'0 20px'}}>{error}</div>}
  {success&&<div className="alert success" role="status" style={{margin:'0 20px'}}>{success}</div>}
  {policyWarning&&<div className="alert warn" role="status" style={{margin:'8px 20px 0'}}><span>{policyWarning.message}</span> <Link to={`/criteria?period=${policyWarning.periodId}`} className="text-link">Create policy on Criteria page <ChevronRight size={14}/></Link></div>}
  {showForm&&<form className="activity-form" onSubmit={submit} style={{padding:'0 20px'}} aria-label={editing?'Edit appraisal period':'Create appraisal period'}>
   {editDateImpactWarning&&<div className="alert warn" role="status" style={{marginBottom:'12px'}}>This period has {editing.submission_count} existing appraisal submission(s). Changing period dates may change eligible activities for editable revisions; finalized submission snapshots remain preserved.</div>}
   <div className="form-grid"><label>Period name<input name="name" value={form.name} onChange={change} required maxLength={120} aria-invalid={Boolean(fieldErrors.name)}/>{fieldErrors.name&&<small className="field-error">{fieldErrors.name}</small>}</label>
    <div className="form-grid"><label>Start date<input type="date" name="start_date" value={form.start_date} onChange={change} required/>{fieldErrors.start_date&&<small className="field-error">{fieldErrors.start_date}</small>}</label><label>End date<input type="date" name="end_date" value={form.end_date} onChange={change} required/>{fieldErrors.end_date&&<small className="field-error">{fieldErrors.end_date}</small>}</label></div></div>
   {fieldErrors.non_field_errors&&<small className="field-error">{fieldErrors.non_field_errors}</small>}
   <div className="form-actions"><button type="button" className="secondary-btn" onClick={()=>setShowForm(false)} disabled={busy}>Cancel</button><button className="primary-btn" disabled={busy}>{busy?'Saving…':(editing?'Save period':'Create period')}</button></div></form>}
  {loading?<div className="loading-card">Loading periods…</div>:periods.length===0?<EmptyState title="No appraisal periods" description="Create the first period to start collecting appraisals."/>:<div className="table-wrap"><table><thead><tr><th>Name</th><th>Start</th><th>End</th><th>Status</th><th>Effective policy</th><th>Actions</th></tr></thead><tbody>{periods.map(p=>{const isReferenced=Number(p.submission_count||0)>0||Number(p.policy_count||0)>0;return <tr key={p.id}><td><b>{p.name}</b>{isReferenced&&<small>{p.submission_count||0} submission(s) · {p.policy_count||0} policy(ies)</small>}</td><td>{fmtDate(p.start_date)}</td><td>{fmtDate(p.end_date)}</td><td>{p.is_archived?<span className="status-badge neutral">Archived</span>:(p.is_active?<span className="status-badge good">Active</span>:<span className="status-badge neutral">Inactive</span>)}</td><td>{p.has_effective_policy?<div className="inline-actions"><span className="status-badge info">v{p.effective_policy_version}</span><Link to={`/criteria?period=${p.id}`} className="text-link">Manage policies</Link></div>:<div className="inline-actions"><span className="status-badge warn">No approved policy</span><Link to={`/criteria?period=${p.id}`} className="text-link">Manage policies</Link></div>}</td><td><div className="inline-actions"><button type="button" className="tiny-btn" onClick={()=>openView(p)} aria-label={`View period ${p.name}`}><Eye size={11}/> View</button>{!p.is_archived&&<button type="button" className="tiny-btn" onClick={()=>openEdit(p)} aria-label={`Edit period ${p.name}`}><Pencil size={11}/> Edit</button>}{!p.is_active&&!p.is_archived&&<button type="button" className="tiny-btn green" onClick={()=>requestActivate(p)} disabled={busy} aria-label={`Activate period ${p.name}`}>Activate</button>}<button type="button" className="tiny-btn red" onClick={()=>requestDeletePeriod(p)} disabled={busy||(p.is_archived&&isReferenced)} aria-label={`Delete period ${p.name}`}><Trash2 size={11}/> Delete</button></div></td></tr>})}</tbody></table></div>}
  {viewing&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&setViewing(null)}><div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="view-period-heading" style={{maxWidth:'500px'}}><div className="modal-heading"><div><span className="eyebrow">APPRAISAL PERIOD DETAILS</span><h2 id="view-period-heading">{viewing.name}</h2></div><button type="button" className="icon-button" onClick={()=>setViewing(null)} aria-label="Close period details"><X size={18}/></button></div><div className="modal-body"><div className="status-row"><span>Status</span><span className={`status-badge ${viewing.is_archived?'neutral':(viewing.is_active?'good':'neutral')}`}>{viewing.is_archived?'Archived':(viewing.is_active?'Active':'Inactive')}</span></div><div className="status-row"><span>Date window</span><b>{fmtDate(viewing.start_date)} – {fmtDate(viewing.end_date)}</b></div><div className="status-row"><span>Effective approved policy</span><b>{viewing.has_effective_policy?`Version ${viewing.effective_policy_version}`:'None active'}</b></div><div className="status-row"><span>Linked records</span><b>{viewing.submission_count??0} submission(s) · {viewing.policy_count??0} policy version(s)</b></div><div style={{marginTop:'12px'}}><Link to={`/criteria?period=${viewing.id}`} className="text-link">Manage policies on Criteria page <ChevronRight size={14}/></Link></div></div><div className="modal-actions"><button type="button" className="secondary-btn" onClick={()=>setViewing(null)}>Close</button>{!viewing.is_archived&&<button type="button" className="primary-btn" onClick={()=>{const p=viewing;setViewing(null);openEdit(p)}}>Edit period</button>}</div></div></div>}
  {confirmActivatePeriod&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&!busy&&setConfirmActivatePeriod(null)}><div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-activate-period-heading" style={{maxWidth:'500px'}}><div className="modal-heading"><div><span className="eyebrow">CONFIRM PERIOD ACTIVATION</span><h2 id="confirm-activate-period-heading">Activate {confirmActivatePeriod.name}?</h2></div><button type="button" className="icon-button" onClick={()=>!busy&&setConfirmActivatePeriod(null)} aria-label="Cancel period activation"><X size={18}/></button></div><div className="modal-body"><p>Activating <b>{confirmActivatePeriod.name}</b> ({fmtDate(confirmActivatePeriod.start_date)} – {fmtDate(confirmActivatePeriod.end_date)}) will make it the sole active appraisal period{currentActivePeriod&&currentActivePeriod.id!==confirmActivatePeriod.id?` and deactivate ${currentActivePeriod.name}`:''}.</p><p className="muted" style={{marginTop:'8px'}}>{confirmActivatePeriod.has_effective_policy?`Its effective approved policy (Version ${confirmActivatePeriod.effective_policy_version}) will be activated automatically.`:'This period has no approved policy yet; submissions will remain blocked until an administrator approves a policy on the Criteria page.'}</p></div><div className="modal-actions"><button type="button" className="secondary-btn" onClick={()=>setConfirmActivatePeriod(null)} disabled={busy}>Cancel</button><button type="button" className="primary-btn" onClick={confirmActivateAction} disabled={busy}>{busy?'Activating…':'Confirm activation'}</button></div></div></div>}
  {confirmDeletePeriod&&<div className="modal-backdrop" onMouseDown={e=>e.target===e.currentTarget&&!busy&&setConfirmDeletePeriod(null)}><div className="review-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-delete-period-heading" style={{maxWidth:'520px'}}><div className="modal-heading"><div><span className="eyebrow">{deletePeriodReferenced?'ARCHIVE APPRAISAL PERIOD':'DELETE APPRAISAL PERIOD'}</span><h2 id="confirm-delete-period-heading">{deletePeriodReferenced?`Archive ${confirmDeletePeriod.name}?`:`Delete ${confirmDeletePeriod.name}?`}</h2></div><button type="button" className="icon-button" onClick={()=>!busy&&setConfirmDeletePeriod(null)} aria-label="Cancel period deletion"><X size={18}/></button></div><div className="modal-body"><p>{deletePeriodReferenced?'This period is referenced by existing appraisal submissions or policy versions and will be safely archived so historical scores, policies, and audit trails remain intact.':'This unused appraisal period has no submissions or policies and will be permanently deleted.'}</p>{confirmDeletePeriod.is_active&&<div style={{marginTop:'12px'}}><p className="muted" style={{marginBottom:'8px'}}>This is currently the <b>Active</b> appraisal period. Select a replacement period to activate, or confirm leaving no active appraisal period:</p>{deletePeriodReplacementOptions.length>0&&<label>Replacement appraisal period<select aria-label="Replacement appraisal period" value={replacementPeriodId} onChange={e=>{setReplacementPeriodId(e.target.value);if(e.target.value)setConfirmNoActive(false)}}><option value="">— No replacement period selected —</option>{deletePeriodReplacementOptions.map(opt=><option key={opt.id} value={String(opt.id)}>{opt.name}</option>)}</select></label>}<label style={{display:'inline-flex',alignItems:'center',gap:'8px',marginTop:'8px'}}><input type="checkbox" style={{width:'auto'}} checked={confirmNoActive} disabled={Boolean(replacementPeriodId)} onChange={e=>setConfirmNoActive(e.target.checked)}/> Confirm leaving no active appraisal period</label></div>}</div><div className="modal-actions"><button type="button" className="secondary-btn" onClick={()=>setConfirmDeletePeriod(null)} disabled={busy}>Cancel</button><button type="button" className="danger-btn" onClick={confirmDeleteAction} disabled={busy||(confirmDeletePeriod.is_active&&!replacementPeriodId&&!confirmNoActive)}>{busy?'Processing…':(deletePeriodReferenced?'Confirm archive':'Confirm delete')}</button></div></div></div>}
 </div>
}

function AdminCriteriaTab(){
 const [criteria,setCriteria]=useState([]);const [loading,setLoading]=useState(true);const [error,setError]=useState('');const [success,setSuccess]=useState('')
 const [editingCat,setEditingCat]=useState('');const [draft,setDraft]=useState({points_per_item:'0',max_points:'',description:'',is_enabled:true});const [busy,setBusy]=useState(false)

 const load=async()=>{
  setLoading(true)
  try{
   const {data}=await api.get('criteria/')
   setCriteria(data.results||data||[])
  }catch(e){
   setError(apiErrorMessage(e,'Unable to load appraisal criteria.'))
  }finally{
   setLoading(false)
  }
 }
 useEffect(()=>{load()},[])

 const byCategory=Object.fromEntries(criteria.map(c=>[c.category,c]))
 const startEdit=(cat)=>{
  const existing=byCategory[cat]
  setEditingCat(cat)
  setDraft({
   points_per_item:existing?String(existing.points_per_item):'0',
   max_points:existing&&existing.max_points!=null?String(existing.max_points):'',
   description:existing?.description||'',
   is_enabled:existing?Boolean(existing.is_enabled):true,
  })
  setError('');setSuccess('')
 }

 const saveCriterion=async(cat,label)=>{
  const pts=Number(draft.points_per_item)
  const rawCap=String(draft.max_points).trim()
  const cap=rawCap===''?null:Number(rawCap)
  if(draft.points_per_item===''||Number.isNaN(pts)||pts<0){
   setError(`${label}: Points per item must be zero or greater.`)
   return
  }
  if(cap!==null&&(Number.isNaN(cap)||cap<0)){
   setError(`${label}: Maximum category score must be zero or greater, or left blank for no limit.`)
   return
  }
  if(draft.is_enabled&&cap!==null&&pts>0&&cap<pts){
   setError(`${label}: Maximum category score cannot be less than points per item for an enabled category.`)
   return
  }
  setBusy(true);setError('');setSuccess('')
  const payload={
   category:cat,
   points_per_item:pts,
   max_points:cap,
   description:draft.description.trim(),
   is_enabled:Boolean(draft.is_enabled),
  }
  try{
   const existing=byCategory[cat]
   if(existing?.id){
    await api.patch(`criteria/${existing.id}/`,payload)
   }else{
    await api.post('criteria/',payload)
   }
   setEditingCat('')
   setSuccess(`Saved criterion for ${label}.`)
   await load()
  }catch(e){
   setError(apiErrorMessage(e,'Could not save appraisal criterion.'))
  }finally{
   setBusy(false)
  }
 }

 return <div className="panel table-panel">
  <div className="table-toolbar">
   <div><h3>Appraisal criteria</h3><p>Configure default university category points and optional category score caps. Create and approve period policies from Appraisal policies.</p></div>
   <div className="inline-actions">
    <Link to="/criteria" className="secondary-btn">Manage policies <ChevronRight size={15}/></Link>
   </div>
  </div>
  {error&&<div className="alert error" role="alert" style={{margin:'0 20px'}}>{error}</div>}
  {success&&<div className="alert success" role="status" style={{margin:'0 20px'}}>{success}</div>}
  {loading?<div className="loading-card">Loading criteria…</div>:<div className="table-wrap"><table><thead><tr><th>Category</th><th>Points / item</th><th>Category max cap</th><th>Description</th><th>Status</th><th>Actions</th></tr></thead><tbody>{categories.map(([cat,label])=>{const c=byCategory[cat];const isEditing=editingCat===cat;return <tr key={cat}><td><b>{c?.category_label||label}</b><small>{cat}</small></td><td>{isEditing?<input type="number" min="0" step="0.01" aria-label={`Points per item for ${label}`} value={draft.points_per_item} onChange={e=>setDraft(d=>({...d,points_per_item:e.target.value}))} style={{width:'95px'}}/>:(c?moneyOrScore(c.points_per_item):'0')}</td><td>{isEditing?<input type="number" min="0" step="0.01" placeholder="No limit" aria-label={`Maximum score for ${label}`} value={draft.max_points} onChange={e=>setDraft(d=>({...d,max_points:e.target.value}))} style={{width:'105px'}}/>:(c?.max_points!=null?moneyOrScore(c.max_points):'No cap')}</td><td>{isEditing?<input aria-label={`Description for ${label}`} value={draft.description} onChange={e=>setDraft(d=>({...d,description:e.target.value}))} maxLength={250} placeholder="Optional rule note"/>:(c?.description||'—')}</td><td>{isEditing?<label style={{display:'inline-flex',alignItems:'center',gap:'5px',margin:0,fontSize:'11px'}}><input type="checkbox" style={{width:'auto'}} aria-label={`Enable ${label}`} checked={draft.is_enabled} onChange={e=>setDraft(d=>({...d,is_enabled:e.target.checked}))}/> Enabled</label>:(c?(c.is_enabled?<span className="status-badge good">Enabled</span>:<span className="status-badge neutral">Disabled</span>):<span className="status-badge neutral">Unconfigured</span>)}</td><td>{isEditing?<div className="inline-actions"><button type="button" className="tiny-btn green" onClick={()=>saveCriterion(cat,label)} disabled={busy}>{busy?'Saving…':'Save'}</button><button type="button" className="tiny-btn" onClick={()=>setEditingCat('')} disabled={busy}>Cancel</button></div>:<button type="button" className="tiny-btn" onClick={()=>startEdit(cat)} aria-label={`Configure ${label}`}><Pencil size={11}/> {c?'Edit':'Configure'}</button>}</td></tr>})}</tbody></table></div>}
 </div>
}

function AdminDashboard(){
 const tabs=[['faculty','Faculty accounts'],['hod','HOD accounts'],['periods','Appraisal periods'],['criteria','Appraisal criteria']]
 const [tab,setTab]=useState('faculty')
 return <><PageIntro title="University administration" description="Manage accounts, department assignments, appraisal periods and criteria without leaving the portal."/>
  <div className="notif-filter-bar" role="tablist" aria-label="Administration sections">{tabs.map(([key,label])=><button key={key} type="button" role="tab" aria-selected={tab===key} className={`notif-filter-btn ${tab===key?'active':''}`} onClick={()=>setTab(key)}>{label}</button>)}</div>
  {tab==='faculty'&&<AdminAccountsTab key="faculty" role="FACULTY" label="Faculty"/>}
  {tab==='hod'&&<AdminAccountsTab key="hod" role="HOD" label="HOD"/>}
  {tab==='periods'&&<AdminPeriodsTab/>}
  {tab==='criteria'&&<AdminCriteriaTab/>}
 </>
}

function ReportsAnalytics({user}){
 const isAdmin=user.role==='ADMIN'||Boolean(user.is_superuser)
 const [periods,setPeriods]=useState([])
 const [periodFilter,setPeriodFilter]=useState('')
 const [deptFilter,setDeptFilter]=useState('')
 const [statusFilter,setStatusFilter]=useState('')
 const [data,setData]=useState(null)
 const [loading,setLoading]=useState(true)
 const [exporting,setExporting]=useState('')
 const [error,setError]=useState('')

 useEffect(()=>{
  api.get('periods/').then(r=>setPeriods(r.data.results||r.data||[])).catch(()=>{})
 },[])

 const buildParams=(overrideDept=null)=>{
  const params={}
  if(periodFilter)params.period=periodFilter
  if(statusFilter)params.status=statusFilter
  const effectiveDept=overrideDept!==null?overrideDept:(isAdmin?deptFilter:'')
  if(effectiveDept)params.department=effectiveDept
  return params
 }

 const load=async()=>{
  setLoading(true);setError('')
  try{
   const {data:res}=await api.get('dashboard/',{params:buildParams()})
   setData(res)
  }catch(e){
   setError(apiErrorMessage(e,'Unable to load appraisal analytics.'))
  }finally{
   setLoading(false)
  }
 }

 useEffect(()=>{load()},[periodFilter,deptFilter,statusFilter])

 const downloadExport=async(kind,overrideDept=null)=>{
  const key=overrideDept?`${kind}:${overrideDept}`:kind
  setExporting(key);setError('')
  try{
   const endpoint=kind==='csv'?'submissions/export_csv/':'submissions/consolidated_pdf/'
   const ext=kind==='csv'?'csv':'pdf'
   const slug=(overrideDept||deptFilter||(isAdmin?'university':user.department)||'report').toLowerCase().replace(/[^a-z0-9]+/g,'-')
   const {data:blob}=await api.get(endpoint,{params:buildParams(overrideDept),responseType:'blob'})
   const url=URL.createObjectURL(blob)
   const link=document.createElement('a')
   link.href=url
   link.download=`appraisal-${kind==='csv'?'export':'consolidated-report'}-${slug}.${ext}`
   link.click()
   if(typeof URL.revokeObjectURL==='function')URL.revokeObjectURL(url)
  }catch(e){
   setError(apiErrorMessage(e,`Could not download ${kind.toUpperCase()} export.`))
  }finally{
   setExporting('')
  }
 }

 const sc=data?.status_counts||{total:data?.submission_count||0,submitted:data?.submitted_count||0,under_review:data?.under_review_count||0,pending:data?.pending_count||0,revision:data?.revision_count||0,approved:data?.approved_count||0,rejected:data?.rejected_count||0}
 const totalSubs=Math.max(1,sc.total||0)
 const statusBars=[
  {key:'SUBMITTED',label:'Submitted',count:sc.submitted||0,tone:'blue'},
  {key:'UNDER_REVIEW',label:'Under review',count:sc.under_review||0,tone:'amber'},
  {key:'REVISION',label:'Revision requested',count:sc.revision||0,tone:'orange'},
  {key:'APPROVED',label:'Approved',count:sc.approved||0,tone:'green'},
  {key:'REJECTED',label:'Rejected',count:sc.rejected||0,tone:'red'},
 ]
 const deptStats=data?.department_stats||[]
 const catBreakdown=data?.category_breakdown||[]

 return <>
  <PageIntro
   title={isAdmin?'Institutional analytics & reports':'Department analytics & reports'}
   description={isAdmin?'University-wide and department-level appraisal statistics, category score distribution and consolidated exports.':`Appraisal submission summary, category breakdown and consolidated reports for ${user.department||'your department'}.`}
   action={<div className="inline-actions">
    <button type="button" className="secondary-btn" onClick={()=>downloadExport('csv')} disabled={Boolean(exporting)||loading}><ArrowDownToLine size={15}/> {exporting==='csv'?'Exporting…':'Export CSV'}</button>
    <button type="button" className="primary-btn" onClick={()=>downloadExport('pdf')} disabled={Boolean(exporting)||loading}><FileText size={15}/> {exporting==='pdf'?'Generating…':'Consolidated PDF'}</button>
   </div>}
  />
  <div className="review-tools analytics-filters" role="region" aria-label="Report filters">
   <select aria-label="Filter by appraisal period" value={periodFilter} onChange={e=>setPeriodFilter(e.target.value)}>
    <option value="">All appraisal periods</option>
    {periods.map(p=><option key={p.id} value={String(p.id)}>{p.name}{p.is_active?' (Active)':''}</option>)}
   </select>
   {isAdmin?<select aria-label="Filter by department" value={deptFilter} onChange={e=>setDeptFilter(e.target.value)}>
    <option value="">All departments (University-wide)</option>
    {(data?.available_departments||[]).map(d=><option key={d} value={d}>{d}</option>)}
   </select>:<span className="role-pill" aria-label="Scoped department">Department: {user.department||'Unassigned'}</span>}
   <select aria-label="Filter by submission status" value={statusFilter} onChange={e=>setStatusFilter(e.target.value)}>
    <option value="">All statuses</option>
    <option value="SUBMITTED">Submitted</option>
    <option value="UNDER_REVIEW">Under review</option>
    <option value="REVISION">Revision requested</option>
    <option value="APPROVED">Approved</option>
    <option value="REJECTED">Rejected</option>
   </select>
   {(periodFilter||deptFilter||statusFilter)&&<button type="button" className="secondary-btn" onClick={()=>{setPeriodFilter('');setDeptFilter('');setStatusFilter('')}}>Reset filters</button>}
  </div>
  {error&&<div className="alert error" role="alert">{error}</div>}
  {loading&&!data?<div className="loading-card">Loading analytics…</div>:data&&<>
   <div className="stats-grid">
    <StatCard label="Total submissions" value={sc.total} caption={`${data.faculty_count} faculty in scope`} icon={ClipboardList}/>
    <StatCard label="Pending review" value={sc.pending} caption={`${sc.revision} revision requested`} icon={ActivityIcon} tone="orange"/>
    <StatCard label="Approved / Rejected" value={`${sc.approved} / ${sc.rejected}`} caption={`${sc.approved} approved · ${sc.rejected} rejected`} icon={ShieldCheck} tone="green"/>
    <StatCard label="Average verified score" value={moneyOrScore(data.score_summary?.average_score)} caption={`Total: ${moneyOrScore(data.score_summary?.total_score)} pts`} icon={ChartNoAxesCombined} tone="purple"/>
   </div>

   <div className="content-grid" style={{marginBottom:'17px'}}>
    <section className="panel" aria-label="Submission status breakdown">
     <div className="panel-heading"><div><h3>Submission status breakdown</h3><p>Counts across review lifecycle stages for the current filter scope.</p></div></div>
     <div className="simple-bar-list">
      {statusBars.map(row=>{const pct=sc.total>0?Math.round((row.count/totalSubs)*100):0;return <div className="simple-bar-row" key={row.key}>
       <div className="simple-bar-meta"><span>{row.label}</span><b>{row.count} <small>({pct}%)</small></b></div>
       <div className="simple-bar-track"><div className={`simple-bar-fill ${row.tone}`} style={{width:`${pct}%`}}/></div>
      </div>})}
     </div>
    </section>

    <section className="panel" aria-label="Category score breakdown">
     <div className="panel-heading"><div><h3>Category-wise score breakdown</h3><p>Aggregated verified points across submitted appraisals (respecting configured caps).</p></div></div>
     <div className="simple-bar-list">
      {catBreakdown.map(cat=><div className="simple-bar-row" key={cat.category}>
       <div className="simple-bar-meta"><span>{cat.label} <small>({cat.verified_count} verified)</small></span><b>{moneyOrScore(cat.total_points)} pts <small>({cat.share_percent}%)</small></b></div>
       <div className="simple-bar-track"><div className="simple-bar-fill blue" style={{width:`${Math.min(100,cat.share_percent||0)}%`}}/></div>
      </div>)}
     </div>
    </section>
   </div>

   <div className="panel table-panel">
    <div className="table-toolbar"><div><h3>Department-wise submission statistics</h3><p>{isAdmin?'Comparison across university departments.':'Consolidated summary for your assigned department.'}</p></div></div>
    {deptStats.length===0?<EmptyState title="No department records" description="No faculty or submissions match the current filter selection."/>:<div className="table-wrap"><table><thead><tr><th>Department</th><th>Faculty</th><th>Submissions</th><th>Pending</th><th>Revision req.</th><th>Approved</th><th>Rejected</th><th>Avg. score</th><th>Report</th></tr></thead><tbody>{deptStats.map(d=><tr key={d.department}><td><b>{d.department}</b></td><td>{d.faculty_count}</td><td>{d.submission_count}</td><td>{d.pending_count}</td><td>{d.revision_count}</td><td>{d.approved_count}</td><td>{d.rejected_count}</td><td>{moneyOrScore(d.average_score)}</td><td><button type="button" className="download-btn" disabled={Boolean(exporting)} onClick={()=>downloadExport('pdf',d.department)} aria-label={`Download consolidated report for ${d.department}`}><ArrowDownToLine size={13}/> PDF</button></td></tr>)}</tbody></table></div>}
   </div>
  </>}
 </>
}

function EmptyState({title,description}){return <div className="empty-state"><div className="empty-icon"><FileText size={22}/></div><b>{title}</b><p>{description}</p></div>}

export default App
