import { useState } from 'react'
import { ArrowUp, Check, Undo2, Wand2 } from 'lucide-react'
import { api } from '../api'
import { useToast } from '../ToastContext'

const EXAMPLES = {
  cv: [
    'Make my profile shorter and more confident',
    'Start every bullet with a strong action verb',
    'Put my skills section before experience',
    'Fix grammar and spelling everywhere',
  ],
  letter: [
    'Make it shorter, under 300 words',
    'Sound more enthusiastic but still formal',
    'Mention I can start immediately',
    'Fix grammar and spelling',
  ],
}

/**
 * "Describe a change": the user types what they want in plain words and AI edits
 * the open document. The change lands in the live preview straight away and can
 * be undone; nothing is saved until the user saves.
 */
export function AskAI({ kind = 'cv', doc, onApply }) {
  const { addToast } = useToast()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [last, setLast] = useState(null) // {summary, note, changed, new_numbers, undo}

  async function run(instruction = text) {
    const ask = instruction.trim()
    if (!ask || busy) return
    setBusy(true)
    try {
      const r = await api.post('/ai/edit/', { kind, doc, instruction: ask })
      const keys = Object.keys(r.changes || {})
      if (keys.length) {
        const undo = Object.fromEntries(keys.map(k => [k, doc[k]]))
        onApply(r.changes)
        setText('')
        setLast({ ...r, undo })
      } else {
        setLast({ ...r, undo: null })
      }
    } catch (e) {
      addToast(e?.message || 'That did not work. Try again in a minute.', 'error')
    } finally {
      setBusy(false)
    }
  }

  function undo() {
    if (!last?.undo) return
    onApply(last.undo)
    setLast(null)
    addToast('Change undone.', 'success')
  }

  return (
    <section className="ask" aria-label="Describe a change">
      <div className="ask__head">
        <Wand2 size={16} aria-hidden />
        <strong>Describe a change</strong>
        <span>Tell AI what to change and it edits the {kind === 'letter' ? 'letter' : 'CV'} for you.</span>
      </div>
      <form className="ask__box" onSubmit={e => { e.preventDefault(); run() }}>
        <textarea
          rows={2}
          value={text}
          maxLength={1000}
          disabled={busy}
          onChange={e => setText(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); run() } }}
          placeholder={kind === 'letter' ? 'e.g. Make the opening paragraph stronger' : 'e.g. Rewrite my Pesaflow bullets to focus on SQL'}
          aria-label="What would you like to change?"
        />
        <button type="submit" className="ask__send" disabled={busy || !text.trim()} aria-label="Apply change">
          {busy ? <span className="ask__spin" aria-hidden /> : <ArrowUp size={16} />}
        </button>
      </form>

      {busy && <p className="ask__status">Editing your {kind === 'letter' ? 'letter' : 'CV'}...</p>}

      {!busy && last && (
        <div className="ask__result" role="status">
          {last.changed?.length > 0 && (
            <p className="ask__done">
              <Check size={14} aria-hidden /> <span>{last.summary} <em>Changed: {last.changed.join(', ')}.</em></span>
              {last.undo && <button type="button" className="ask__undo" onClick={undo}><Undo2 size={13} /> Undo</button>}
            </p>
          )}
          {last.new_numbers?.length > 0 && (
            <p className="ask__warn">New numbers appeared ({last.new_numbers.join(', ')}). Check they are true, or undo.</p>
          )}
          {last.note && <p className="ask__note">{last.note}</p>}
        </div>
      )}

      {!busy && !last && (
        <div className="ask__examples">
          {EXAMPLES[kind].map(x => (
            <button key={x} type="button" onClick={() => setText(x)}>{x}</button>
          ))}
        </div>
      )}
    </section>
  )
}
