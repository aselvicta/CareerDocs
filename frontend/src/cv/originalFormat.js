import { api, downloadExport } from '../api'

/** Word file names only: the original design can be kept for .docx, not PDF. */
export const isWordFile = file => !!file && /\.docx$/i.test(file.name || '')

/**
 * Download a CV in the user's own Word design. Returns the server's report
 * ({ applied: [], skipped: [{ label, reason }] }) so the caller can say what
 * could not be placed in their layout.
 */
export async function downloadOriginal(cv) {
  const report = await api.get(`/cvs/${cv.id}/export/original/?check=1`)
  const name = `${(cv.title || cv.full_name || 'CV').replace(/[^\p{L}\p{N}\- ]+/gu, '').trim().replace(/\s+/g, '_') || 'CV'}.docx`
  await downloadExport(`/cvs/${cv.id}/export/original/`, name)
  return report
}

/** One line for a toast, or '' when everything was placed. */
export function skippedSummary(report) {
  const s = report?.skipped || []
  if (!s.length) return ''
  const names = s.slice(0, 3).map(x => x.label).join(', ')
  return `Not in your Word file: ${names}${s.length > 3 ? ` and ${s.length - 3} more` : ''}. Open the CV in CareerDocs to see why.`
}
