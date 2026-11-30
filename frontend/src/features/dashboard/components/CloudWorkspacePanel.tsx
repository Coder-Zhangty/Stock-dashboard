import { useEffect, useRef, useState } from 'react'
import { Cloud, X } from 'lucide-react'
import { useCloudWorkspace } from '../../../contexts/CloudWorkspaceContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../../services/api'
import {
  authorizeDevice, confirmSignInCode, fetchDevices, revokeDevice, sendSignInCode, signInMethods, startOAuth, supportsPasskeys, usePasskey,
  type AuthDevice, type CodeChannel, type SignInMethods,
} from '../../../services/auth'
import { objectHistory, restoreAssets, restoreObject, revisionHistory } from '../../../services/cloudWorkspace'
import type { AuthSession, WorkspaceTier } from '../../../types/auth'
import type { HistoryEntry, ObjectVersion } from '../../../types/cloudWorkspace'
import type { WatchlistItem } from '../../../types'
import type { useCloudLayout } from '../useCloudLayout'

type Tab = 'layouts' | 'watchlist' | 'history' | 'account'
type HistoryKind = 'layout' | 'assets' | 'drawings' | 'scripts'

export default function CloudWorkspacePanel({ session, layout, instrument, close, signIn, logout, openPrimary }: {
  session: AuthSession | null
  layout: ReturnType<typeof useCloudLayout>
  instrument: WatchlistItem | null
  close: () => void
  signIn: () => void
  logout: () => Promise<void>
  openPrimary?: () => void
}) {
  const { t, locale } = useI18n()
  const cloud = useCloudWorkspace()
  const dialog = useRef<HTMLDialogElement>(null)
  const [tab, setTab] = useState<Tab>(() => new URLSearchParams(location.search).has('device') ? 'account' : 'layouts')
  const [name, setName] = useState('')
  const [groupId, setGroupId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [historyKind, setHistoryKind] = useState<HistoryKind>('layout')
  const [history, setHistory] = useState<Array<HistoryEntry | ObjectVersion>>([])
  const [devices, setDevices] = useState<AuthDevice[]>([])
  const [methods, setMethods] = useState<SignInMethods>()
  const [linkCode, setLinkCode] = useState<{ mode: CodeChannel; dest: string }>()
  const [verification, setVerification] = useState('')
  const [target, setTarget] = useState('')
  const [tier, setTier] = useState<WorkspaceTier>('PRO')
  const [deleteConfirm, setDeleteConfirm] = useState(false)
  const [deviceCode, setDeviceCode] = useState('')
  const active = layout.active
  const groups = cloud.assets?.watch_groups ?? []
  const selectedGroup = groups.find((group) => group.id === groupId) ?? groups[0]
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
  const layoutBusy = layout.status === 'saving' || layout.status === 'loading'
  const failures = cloud.delta?.store.outbox.filter((entry) => entry.failure) ?? []

  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    return () => { node?.close() }
  }, [])
  useEffect(() => { setName(active?.workspace_name ?? ''); setDeleteConfirm(false) }, [active?.workspace_id, active?.workspace_name])
  useEffect(() => {
    if (!session || tab !== 'account') return
    let current = true
    void fetchDevices().then((rows) => { if (current) setDevices(rows) }).catch((cause) => { if (current) setError(toErrorMessage(cause)) })
    void signInMethods().then((result) => { if (current) setMethods(result) }).catch(() => {})
    return () => { current = false }
  }, [session, tab])

  function getHistory() {
    if (historyKind === 'drawings' || historyKind === 'scripts') return objectHistory(historyKind)
    if (historyKind === 'assets') return revisionHistory('/assets')
    return active ? revisionHistory(`/layouts/${active.workspace_id}`) : Promise.resolve([])
  }

  useEffect(() => {
    if (tab !== 'history') return
    let current = true
    setHistory([])
    void getHistory().then((rows) => { if (current) setHistory(rows) }).catch((cause) => { if (current) setError(toErrorMessage(cause)) })
    return () => { current = false }
  }, [historyKind, tab, active?.workspace_id])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try { await task() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  function editGroup(changes: Partial<Pick<NonNullable<typeof selectedGroup>, 'name' | 'color'>>) {
    if (!selectedGroup) return
    cloud.editAssets((assets) => ({ ...assets,
      watch_groups: assets.watch_groups.map((group) => group.id === selectedGroup.id ? { ...group, ...changes } : group),
    }))
  }

  function addGroup() {
    const id = crypto.randomUUID()
    cloud.editAssets((assets) => ({ ...assets, watch_groups: [...assets.watch_groups, { id, name: t('cloud.newGroup'), color: '#5b93ef', items: [] }] }))
    setGroupId(id)
  }

  const objectVersions = new Map<string, number>()
  for (const row of history) {
    if ('resource' in row) objectVersions.set(row.resource, Math.max(row.version, objectVersions.get(row.resource) ?? 0))
  }

  return <dialog ref={dialog} className="cloud-workspace-dialog" aria-labelledby="cloud-workspace-title"
    onCancel={(event) => { event.preventDefault(); close() }} onClick={(event) => { if (event.target === dialog.current) close() }}>
    <div className="cloud-workspace-content">
      <header className="workspace-sidebar-heading"><h2 id="cloud-workspace-title"><Cloud size={16} />{t('cloud.title')}</h2>
        <button className="workspace-tool" type="button" onClick={close} aria-label={t('workspace.close')}><X size={17} /></button></header>
      {!session ? <section className="studio-section">
        <p>{t('cloud.signInHint')}</p><button type="button" className="workspace-tool studio-primary" onClick={() => { close(); signIn() }}>{t('cloud.signIn')}</button>
      </section> : <>
        <div className="cloud-context">
          <strong>{session.name} · {cloud.state?.tier ?? session.tier}</strong>
          <span role="status" data-connected={cloud.sync.connected}>{t(cloud.sync.connected ? 'cloud.connected' : 'cloud.connecting')}</span>
        </div>
        <nav className="studio-actions" aria-label={t('cloud.title')}>
          {(['layouts', 'watchlist', 'history', 'account'] as const).map((name) =>
            <button key={name} type="button" className="workspace-tool" aria-pressed={tab === name}
              onClick={() => { setError(''); setNotice(''); setTab(name) }}>{t(`cloud.${name}`)}</button>)}
        </nav>
        {cloud.sync.error && <p className="studio-error" role="alert">{cloud.sync.error} <button type="button" className="workspace-tool" onClick={() => void cloud.reload()}>{t('cloud.reload')}</button></p>}
        {cloud.delta?.error && <p className="studio-error" role="alert">{cloud.delta.error} <button type="button" className="workspace-tool"
          onClick={cloud.delta.refresh}>{t('workspace.retryDrawings')}</button></p>}
        {cloud.delta && <p role="status">{t('cloud.outbox')}: {cloud.delta.store.outbox.length}</p>}
        {!!failures.length && <ul className="cloud-rows">{failures.map(({ op, failure }) => <li key={op.operation_id}>
          <span role="alert">{t('cloud.syncConflict')} · {op.entity_type} · {op.entity_id}
            <small>{failure?.reason || failure?.conflicting_fields.join(', ')}</small></span>
          <button type="button" className="workspace-tool" disabled={busy} onClick={() => void run(async () => {
            await cloud.delta!.resolve(op.entity_type, op.entity_id, false)
          })}>{t('cloud.useCloud')}</button>
          {failure?.status === 'conflict' && <button type="button" className="workspace-tool" disabled={busy}
            onClick={() => void run(async () => { await cloud.delta!.resolve(op.entity_type, op.entity_id, true) })}>{t('cloud.keepLocal')}</button>}
        </li>)}</ul>}
        {error && <p className="studio-error" role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        {tab === 'layouts' && (openPrimary ? <section className="studio-section">
          <p>{t('desktop.localLayout')}</p>
          <button type="button" className="workspace-tool studio-primary" onClick={() => { close(); openPrimary() }}>
            {t('desktop.lastLayout')}
          </button>
        </section> : <section className="studio-section">
          {layout.quota && <p>{t('cloud.quota')} · {layout.quota.panes} {t('workspace.charts')} · {layout.quota.active_alerts} {t('cloud.alertQuota')}
            {' · '}{layout.quota.deep_agent_daily} {t('cloud.agentQuota')} · {layout.quota.concurrent_scans} {t('cloud.scanQuota')}</p>}
          {active && <label className="studio-field">{t('cloud.layouts')}<select value={active.workspace_id} disabled={layoutBusy || busy}
            onChange={(event) => void layout.load(event.target.value)}>
            {layout.layouts.every((item) => item.workspace_id !== active.workspace_id) &&
              <option value={active.workspace_id}>{active.workspace_name}</option>}
            {layout.layouts.map((item) => <option key={item.workspace_id} value={item.workspace_id}>{item.workspace_name}</option>)}
          </select></label>}
          <label className="studio-field">{t('cloud.layoutName')}<input value={name} maxLength={72} onChange={(event) => setName(event.target.value)} /></label>
          <div className="studio-actions">
            <button className="workspace-tool studio-primary" type="button" disabled={layoutBusy || !name.trim()} onClick={() => void layout.create(name.trim())}>{t('cloud.saveCopy')}</button>
            <button className="workspace-tool" type="button" disabled={!active || layoutBusy || !name.trim()} onClick={() => void layout.save(name.trim())}>{t('cloud.save')}</button>
            <button className="workspace-tool" type="button" disabled={layoutBusy} onClick={() => active
              ? void layout.load(active.workspace_id, true) : void cloud.reload()}>{t('cloud.reload')}</button>
            {layout.layouts.length > 1 && <button className="workspace-tool" type="button" disabled={layoutBusy}
              onClick={() => { if (deleteConfirm) void layout.remove(); else setDeleteConfirm(true) }}>
              {t(deleteConfirm ? 'cloud.confirmDelete' : 'cloud.deleteLayout')}</button>}
          </div>
          <p role="status">{t(`cloud.status.${layout.status}`)}{active && ` · v${active.version}`}</p>
          {layout.error && <p className="studio-error">{layout.error}</p>}
        </section>)}
        {tab === 'watchlist' && <section className="studio-section">
          <div className="studio-actions">
            {groups.map((group) => <button type="button" className="workspace-tool" key={group.id} aria-pressed={group.id === selectedGroup?.id}
              onClick={() => setGroupId(group.id)}><i className="cloud-group-dot" style={{ background: group.color }} />{group.name} · {group.items.length}</button>)}
            <button type="button" className="workspace-tool" disabled={!cloud.assets || groups.length >= 20} onClick={addGroup}>{t('cloud.newGroup')}</button>
          </div>
          {selectedGroup && <>
            <div className="studio-settings">
              <label className="studio-field">{t('cloud.name')}<input key={selectedGroup.id} value={selectedGroup.name}
                maxLength={60} onChange={(event) => editGroup({ name: event.target.value })} /></label>
              <label className="studio-field">{t('indicator.color')}<input aria-label={t('indicator.color')} type="color"
                value={selectedGroup.color} onChange={(event) => editGroup({ color: event.target.value })} /></label>
            </div>
            <div className="studio-actions">
              <button type="button" className="workspace-tool" disabled={!instrument || selectedGroup.items.length >= 260}
                onClick={() => instrument && cloud.editAssets((assets) => ({ ...assets, watch_groups: assets.watch_groups.map((group) =>
                  group.id === selectedGroup.id && !group.items.some((item) => item.code === instrument.code && item.market === instrument.market)
                    ? { ...group, items: [instrument, ...group.items] } : group),
                }))}>{t('cloud.addCurrent')}</button>
              <button type="button" className="workspace-tool" disabled={groups.length < 2 || !!selectedGroup.items.length} onClick={() =>
                cloud.editAssets((assets) => ({ ...assets, watch_groups: assets.watch_groups.filter((group) => group.id !== selectedGroup.id) }))
              }>{t('cloud.deleteGroup')}</button>
              <button type="button" className="workspace-tool" disabled={busy} onClick={() => void run(async () => {
                let rows: WatchlistItem[] = []
                try { rows = JSON.parse(localStorage.getItem('trade-dashboard:guest-watchlist') ?? '[]') } catch { /* no local list */ }
                if (!rows.length && session.role === 'admin') rows = await requestJson<WatchlistItem[]>('/api/watchlist?legacy=true')
                if (!rows.length) { setNotice(t('cloud.noLocalItems')); return }
                cloud.editAssets((assets) => ({ ...assets, watch_groups: assets.watch_groups.map((group) => {
                  if (group.id !== selectedGroup.id) return group
                  const indexed = new Map(group.items.map((item) => [`${item.market}:${item.code}`, item]))
                  for (const { id, ...item } of rows) if (!indexed.has(`${item.market}:${item.code}`)) indexed.set(`${item.market}:${item.code}`, item)
                  return { ...group, items: [...indexed.values()].slice(0, 260) }
                }) }))
              })}>{t('cloud.importLocal')}</button>
            </div>
            <ul className="cloud-rows">{selectedGroup.items.map((item) =>
              <li key={`${item.market}:${item.code}`}><span>{item.code} · {item.name} <small>{item.market}</small></span>
                <button type="button" className="workspace-tool" aria-label={`${t('cloud.remove')} ${item.code}`} onClick={() =>
                  cloud.editAssets((assets) => ({ ...assets, watch_groups: assets.watch_groups.map((group) => group.id === selectedGroup.id
                    ? { ...group, items: group.items.filter((value) => value.market !== item.market || value.code !== item.code) } : group) }))
                }><X size={14} /></button></li>)}</ul>
          </>}
        </section>}
        {tab === 'history' && <section className="studio-section">
          <div className="studio-actions">{(['layout', 'assets', 'drawings', 'scripts'] as const).map((kind) =>
            <button key={kind} className="workspace-tool" type="button" aria-pressed={historyKind === kind}
              onClick={() => setHistoryKind(kind)}>{t(`cloud.history.${kind}`)}</button>)}</div>
          {!history.length && <p>{t('cloud.noHistory')}</p>}
          <ul className="cloud-rows">{history.map((row) => <li key={`${row.name}:${row.version}`}>
            <span><strong>{row.name}</strong><small>v{row.version} · {date.format(row.updated_at)}{'deleted' in row && row.deleted && ` · ${t('cloud.deleted')}`}</small></span>
            <button className="workspace-tool" type="button" disabled={busy || cloud.sync.assetsDirty || layoutBusy ||
              ('resource' in row ? row.version === objectVersions.get(row.resource) : historyKind === 'layout'
                ? row.version === active?.version : row.version === cloud.assets?.version)}
              onClick={() => void run(async () => {
                if ('resource' in row) await restoreObject(row, objectVersions.get(row.resource) ?? row.version)
                else if (historyKind === 'assets' && cloud.assets) {
                  await restoreAssets(cloud.assets.version, row.version)
                  await cloud.reload()
                } else await layout.restore(row.version)
                setHistory(await getHistory())
              })}>{t('cloud.restore')}</button>
          </li>)}</ul>
        </section>}
        {tab === 'account' && <section className="studio-section">
          <h3>{t('cloud.devices')}</h3>
          <small>{t('cloud.userId')}: {session.userId}</small>
          <ul className="cloud-rows">{devices.map((device) => <li key={device.id}>
            <span><strong>{device.current ? t('cloud.currentDevice') : t('cloud.device')} · {device.device_name || device.platform}</strong>
              <small>{date.format(new Date(device.last_seen_at ?? device.created_at))} · {device.ip_address} {device.ip_region}</small>
              <small>{device.user_agent}</small></span>
            {!device.current && <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(async () => {
              await revokeDevice(device.id)
              setDevices(await fetchDevices())
            })}>{t('cloud.revoke')}</button>}
          </li>)}</ul>
          <div className="studio-actions">
            {methods?.oauth.map((provider) => <button key={provider} className="workspace-tool" type="button" disabled={busy}
              onClick={() => void run(() => startOAuth(provider, true))}>{t('cloud.link')} {t(`cloud.oauth.${provider}`)}</button>)}
            {methods?.passkey && supportsPasskeys() && <button className="workspace-tool" type="button" disabled={busy}
              onClick={() => void run(async () => { await usePasskey('register'); setNotice(t('cloud.identityLinked')) })}>{t('cloud.addPasskey')}</button>}
            {methods?.email_code && !session.email.endsWith('.invalid') && <button className="workspace-tool" type="button"
              onClick={() => { setLinkCode({ mode: 'email', dest: session.email }); setVerification('') }}>{t('cloud.link')} {t('cloud.email')}</button>}
            {methods?.sms_code && <button className="workspace-tool" type="button"
              onClick={() => { setLinkCode({ mode: 'sms', dest: '' }); setVerification('') }}>{t('cloud.link')} {t('cloud.phone')}</button>}
            <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(async () => { await logout(); close() })}>{t('cloud.signOut')}</button>
          </div>
          <form className="studio-section" onSubmit={(event) => {
            event.preventDefault()
            void run(async () => { await authorizeDevice(deviceCode); setDeviceCode(''); setNotice(t('cloud.deviceAuthorized')) })
          }}>
            <label className="studio-field">{t('cloud.deviceCode')}<input required maxLength={8} pattern="[A-Z0-9]{8}" value={deviceCode}
              onChange={(event) => setDeviceCode(event.target.value.trim().toUpperCase())} /></label>
            <button type="submit" className="workspace-tool" disabled={busy}>{t('cloud.approveDevice')}</button>
          </form>
          {linkCode && <form className="studio-section" onSubmit={(event) => {
            event.preventDefault()
            void run(async () => {
              await confirmSignInCode(linkCode.mode, linkCode.dest, verification, true)
              setLinkCode(undefined)
              setNotice(t('cloud.identityLinked'))
            })
          }}>
            <label className="studio-field">{t(linkCode.mode === 'email' ? 'cloud.email' : 'cloud.phone')}
              <input value={linkCode.dest} readOnly={linkCode.mode === 'email'} type={linkCode.mode === 'email' ? 'email' : 'tel'}
                onChange={(event) => setLinkCode({ ...linkCode, dest: event.target.value })} /></label>
            <button type="button" className="workspace-tool" disabled={busy || !linkCode.dest} onClick={() => void run(async () => {
              await sendSignInCode(linkCode.mode, linkCode.dest)
              setNotice(t('cloud.codeSent'))
            })}>{t('cloud.sendCode')}</button>
            <label className="studio-field">{t('cloud.code')}<input required value={verification} pattern="[0-9]{6}" maxLength={6}
              inputMode="numeric" autoComplete="one-time-code" onChange={(event) => setVerification(event.target.value)} /></label>
            <button className="workspace-tool" disabled={busy} type="submit">{t('cloud.link')}</button>
          </form>}
          {session.role === 'admin' && <form className="studio-section" onSubmit={(event) => {
            event.preventDefault()
            void run(async () => {
              await requestJson(`/api/cloud-workspace/users/${encodeURIComponent(target)}/tier`, {
                method: 'PUT', headers: WORKSPACE_HEADERS, body: JSON.stringify({ tier }),
              })
              setNotice(t('cloud.tierSaved'))
            })
          }}>
            <h3>{t('cloud.tierAdmin')}</h3>
            <label className="studio-field">{t('cloud.userId')}<input required value={target} onChange={(event) => setTarget(event.target.value.trim())} /></label>
            <label className="studio-field">{t('cloud.tier')}<select value={tier} onChange={(event) => setTier(event.target.value as WorkspaceTier)}>
              <option>FREE</option><option>PRO</option><option>ELITE</option>
            </select></label>
            <button className="workspace-tool" type="submit" disabled={busy}>{t('cloud.save')}</button>
          </form>}
        </section>}
        {cloud.sync.assetsDirty && <p role="status">{t('cloud.status.pending')}</p>}
        {cloud.sync.assetError && <p role="alert" className="studio-error">{cloud.sync.assetError === 'conflict' ? t('cloud.assetConflict') : cloud.sync.assetError}
          {' '}<button type="button" className="workspace-tool" onClick={() => void cloud.discardAssetDraft()}>{t('cloud.reload')}</button></p>}
      </>}
    </div>
  </dialog>
}
