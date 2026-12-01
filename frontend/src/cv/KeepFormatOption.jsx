import { isWordFile } from './originalFormat'

/** "Keep my design" choice shown after a CV file is picked. Word only: PDFs cannot be edited in place. */
export function KeepFormatOption({ file, checked, onChange }) {
  if (!file) return null
  if (!isWordFile(file)) {
    return (
      <p className="keepfmt keepfmt--off">
        Want to keep your own design? Upload the Word (.docx) version instead: PDFs cannot be edited in place,
        so this one will use a CareerDocs template.
      </p>
    )
  }
  return (
    <label className="keepfmt">
      <input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} />
      <span>
        <strong>Keep my Word design</strong>
        <small>Download edited or tailored versions in your own layout, fonts and colours. You can still use any CareerDocs template too.</small>
      </span>
    </label>
  )
}
