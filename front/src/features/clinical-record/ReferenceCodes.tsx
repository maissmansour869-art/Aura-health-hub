import { useId, useState } from 'react'
import type { FormEvent } from 'react'
import { Plus } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useMutation } from '../../shared/api/useMutation'
import { useResource } from '../../shared/api/useResource'
import { Button, Dialog, ErrorNotice, Field, Loading, Notice, PageHeading, Panel, Status, Table } from '../../shared/ui'
import { useSession } from '../identity-tenant/session'

type CodeSet = { uuid: string; name: string; version: string }
type Code = { uuid: string; code: string; display_name: string; active: boolean }
type Editor =
  | { kind: 'set'; item?: CodeSet }
  | { kind: 'code'; setUuid: string; item?: Code }

const setsPath = 'reference-code-sets/'
const codesPath = (setUuid: string) => setsPath + setUuid + '/codes/'

export function ReferenceCodePicker({ name, initial }: { name: string; initial?: unknown }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const id = useId()
  const [open, setOpen] = useState(false)
  const [setUuid, setSetUuid] = useState('')
  const [selected, setSelected] = useState<Record<string, string>>(() => Object.fromEntries(
    Array.isArray(initial) ? initial.filter(value => typeof value === 'string').map(uuid => [uuid, uuid]) : [],
  ))
  const sets = useResource<CodeSet[]>(request, open ? setsPath : null)
  const codes = useResource<Code[]>(request, open && setUuid ? codesPath(setUuid) : null)

  return <div className="stack">
    {Object.entries(selected).map(([uuid, label]) => <div key={uuid} className="actions">
      <input type="hidden" name={name} value={uuid} />
      <bdi>{label}</bdi>
      <Button variant="ghost" onClick={() => setSelected(current => {
        const remaining = { ...current }
        delete remaining[uuid]
        return remaining
      })}>{t('removeRow')}</Button>
    </div>)}
    <div><Button variant="secondary" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      {t('referenceCodes')}
    </Button></div>
    {open && <>
      <Field id={id} label={t('referenceCodeSets')}>
        <select id={id} value={setUuid} onChange={event => setSetUuid(event.target.value)}>
          <option value="">{t('select')}</option>
          {sets.data?.map(set => <option key={set.uuid} value={set.uuid}>{set.name} · {set.version}</option>)}
        </select>
      </Field>
      {(sets.loading || codes.loading) && <Loading />}
      <ErrorNotice error={sets.error ?? codes.error} />
      {sets.error != null && <div><Button variant="secondary" onClick={sets.refresh}>{t('retry')}</Button></div>}
      {codes.error != null && <div><Button variant="secondary" onClick={codes.refresh}>{t('retry')}</Button></div>}
      {codes.data?.filter(code => code.active && !Object.hasOwn(selected, code.uuid)).map(code =>
        <div key={code.uuid}><Button variant="ghost" disabled={Object.keys(selected).length >= 50}
          onClick={() => setSelected(current => ({ ...current, [code.uuid]: code.code + ' · ' + code.display_name }))}>
          <Plus size={16} aria-hidden="true" /><bdi>{code.code} · {code.display_name}</bdi>
        </Button></div>,
      )}
    </>}
  </div>
}

function CatalogEditor({ editor, onClose, onSaved }: { editor: Editor; onClose: () => void; onSaved: () => void }) {
  const { t } = useTranslation()
  const { request } = useSession()
  const id = useId()
  const mutation = useMutation(request)
  const editing = Boolean(editor.item)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const text = (field: string) => String(data.get(field) ?? '').trim()
    const method = editing ? 'PATCH' : 'POST'
    if (editor.kind === 'set') {
      const path = editor.item ? setsPath + editor.item.uuid + '/' : setsPath
      void mutation.save(path, method, { name: text('name'), version: text('version') }, onSaved)
    } else {
      const path = editor.item ? 'reference-codes/' + editor.item.uuid + '/' : codesPath(editor.setUuid)
      void mutation.save(path, method, {
        code: text('code'), display_name: text('display_name'), active: data.has('active'),
      }, onSaved)
    }
  }

  const title = editor.kind === 'set' ? (editing ? 'editCodeSet' : 'addCodeSet') : (editing ? 'editCode' : 'addCode')
  return <Dialog title={t(title)} onClose={() => { if (!mutation.busy) onClose() }}>
    <form className="stack" onSubmit={submit} aria-busy={mutation.busy}>
      <fieldset className="stack plain-fields" disabled={mutation.busy}>
        {editor.kind === 'set' ? <>
          <Field id={id + '-name'} label={t('codeSetName')}>
            <input id={id + '-name'} name="name" defaultValue={editor.item?.name} dir="auto" required maxLength={150} />
          </Field>
          <Field id={id + '-version'} label={t('codeSetVersion')}>
            <input id={id + '-version'} name="version" defaultValue={editor.item?.version} dir="auto" required maxLength={60} />
          </Field>
        </> : <>
          <Field id={id + '-code'} label={t('referenceCode')}>
            <input id={id + '-code'} name="code" defaultValue={editor.item?.code} dir="auto" required maxLength={100} />
          </Field>
          <Field id={id + '-label'} label={t('codeDisplayName')}>
            <input id={id + '-label'} name="display_name" defaultValue={editor.item?.display_name} dir="auto" required maxLength={200} />
          </Field>
          <label className="check"><input type="checkbox" name="active" defaultChecked={editor.item?.active ?? true} />{t('Active')}</label>
        </>}
      </fieldset>
      <ErrorNotice error={mutation.error} />
      <div className="actions">
        <Button type="submit" disabled={mutation.busy}>{t(mutation.busy ? 'working' : 'save')}</Button>
        <Button variant="secondary" disabled={mutation.busy} onClick={onClose}>{t('cancel')}</Button>
      </div>
    </form>
  </Dialog>
}

export function ReferenceCodes() {
  const { t } = useTranslation()
  const { request } = useSession()
  const [selected, setSelected] = useState<CodeSet | null>(null)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [saved, setSaved] = useState(false)
  const sets = useResource<CodeSet[]>(request, setsPath)
  const codes = useResource<Code[]>(request, selected ? codesPath(selected.uuid) : null)

  function edit(value: Editor) {
    setSaved(false)
    setEditor(value)
  }

  return <div className="stack">
    <PageHeading title={t('referenceCodeSets')} description={t('referenceCodeSetsHelp')} actions={sets.data &&
      <Button onClick={() => edit({ kind: 'set' })}><Plus size={18} aria-hidden="true" />{t('addCodeSet')}</Button>} />
    {saved && <Notice kind="success">{t('saved')}</Notice>}
    <Panel>
      {sets.loading && <Loading />}
      <ErrorNotice error={sets.error} />
      {sets.error != null && <Button variant="secondary" onClick={sets.refresh}>{t('retry')}</Button>}
      {sets.data && <Table label={t('referenceCodeSets')} headings={[t('codeSetName'), t('codeSetVersion'), t('actions')]}
        rows={sets.data.map(item => [
          <bdi>{item.name}</bdi>, <bdi>{item.version}</bdi>,
          <div className="actions">
            <Button variant="secondary" aria-pressed={selected?.uuid === item.uuid} onClick={() => setSelected(item)}>{t('viewCodes')}</Button>
            <Button variant="ghost" onClick={() => edit({ kind: 'set', item })}>{t('edit')}</Button>
          </div>,
        ])} />}
    </Panel>
    {selected && <Panel title={t('referenceCodes')}>
      <div className="stack">
        <div className="actions">
          <strong><bdi>{sets.data?.find(item => item.uuid === selected.uuid)?.name ?? selected.name}</bdi></strong>
          {codes.data && <Button onClick={() => edit({ kind: 'code', setUuid: selected.uuid })}>
            <Plus size={18} aria-hidden="true" />{t('addCode')}
          </Button>}
        </div>
        {codes.loading && <Loading />}
        <ErrorNotice error={codes.error} />
        {codes.error != null && <Button variant="secondary" onClick={codes.refresh}>{t('retry')}</Button>}
        {codes.data && <Table label={t('referenceCodes')} headings={[t('referenceCode'), t('codeDisplayName'), t('status'), t('actions')]}
          rows={codes.data.map(item => [
            <bdi>{item.code}</bdi>, <bdi>{item.display_name}</bdi>, <Status value={item.active ? 'Active' : 'Inactive'} />,
            <Button variant="ghost" onClick={() => edit({ kind: 'code', setUuid: selected.uuid, item })}>{t('edit')}</Button>,
          ])} />}
      </div>
    </Panel>}
    {editor && <CatalogEditor editor={editor} onClose={() => setEditor(null)} onSaved={() => {
      if (editor.kind === 'set') sets.refresh()
      else codes.refresh()
      setEditor(null)
      setSaved(true)
    }} />}
  </div>
}
