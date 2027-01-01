type RecordField = {
  name: string
  label: string
  type?: 'date' | 'long'
  maxLength?: number
  optional?: boolean
}

export const recordTypes = {
  allergy: {
    path: 'allergies', title: 'substance', attachment: false,
    fields: [
      { name: 'clinical_date', label: 'clinicalDate', type: 'date' },
      { name: 'substance', label: 'substance', maxLength: 200 },
      { name: 'reaction', label: 'reaction', maxLength: 500, type: 'long' },
      { name: 'severity', label: 'severity', maxLength: 60 },
      { name: 'allergy_status', label: 'status', maxLength: 60 },
    ],
  },
  chronic_condition: {
    path: 'chronic-conditions', title: 'condition_name', attachment: false,
    fields: [
      { name: 'onset_date', label: 'onsetDate', type: 'date' },
      { name: 'condition_name', label: 'conditionName', maxLength: 200 },
      { name: 'condition_status', label: 'status', maxLength: 60 },
    ],
  },
  laboratory_result: {
    path: 'lab-results', title: 'test_name', attachment: true,
    fields: [
      { name: 'exam_date', label: 'examDate', type: 'date' },
      { name: 'test_name', label: 'testName', maxLength: 200 },
      { name: 'value', label: 'labValue', maxLength: 500, optional: true },
      { name: 'unit', label: 'unit', maxLength: 80, optional: true },
      { name: 'reference_range', label: 'referenceRange', maxLength: 120, optional: true },
    ],
  },
  imaging_result: {
    path: 'imaging-results', title: 'imaging_type', attachment: true,
    fields: [
      { name: 'exam_date', label: 'examDate', type: 'date' },
      { name: 'imaging_type', label: 'imagingType', maxLength: 200 },
      { name: 'findings', label: 'findings', maxLength: 4000, type: 'long', optional: true },
      { name: 'impression', label: 'impression', maxLength: 4000, type: 'long', optional: true },
    ],
  },
} satisfies Record<string, { path: string; title: string; attachment: boolean; fields: RecordField[] }>

export type RecordKind = keyof typeof recordTypes
export type EntryKind = RecordKind | 'encounter'
type RecordValue = string | number | boolean | null | RecordContent | RecordValue[]
export type RecordContent = { [name: string]: RecordValue | undefined }
export type RecordVersion = {
  version_number: number
  status: string
  snapshot: RecordContent
  created_at?: string | null
  signed_at?: string | null
  correction_reason?: string | null
}
export type TimelineRecord = {
  entry_type: string
  clinical_date: string
  tenant_id?: number | null
  public_uuid?: string
  facility_name: string | null
  clinician_name: string | null
  status?: string
  content?: RecordContent
}

export function isRecordKind(kind: string): kind is RecordKind {
  return Object.hasOwn(recordTypes, kind)
}

export function recordFields(kind: RecordKind): readonly RecordField[] {
  return recordTypes[kind].fields
}

export function contentRows(value: RecordValue | undefined): RecordContent[] {
  return Array.isArray(value) ? value.filter((row): row is RecordContent =>
    row != null && typeof row === 'object' && !Array.isArray(row)) : []
}

export const attachmentFormats = { 'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg' }
