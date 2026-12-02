import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle, ArrowLeft, ArrowRight, Check, CheckCircle2, ClipboardPaste, FileDown, FileText, FileUp,
  Image as ImageIcon, Link2, Mail, Pencil, RotateCcw, Sparkles, Target, Upload,
} from 'lucide-react'
import { api } from '../api'
import { useToast } from '../ToastContext'
import { CVDocument } from '../cv/CVDocument'
import { ScaledDoc } from '../cv/ScaledDoc'
import { SECTION_LABEL } from '../cv/templates'
import { rememberJob } from '../cv/atsGuide'
import { downloadOriginal, skippedSummary } from '../cv/originalFormat'
import { isImage, readImageText } from '../tailor/ocr'
import { applyChanges, matchScore, toPayload, wordDiff } from '../tailor/tailorLogic'
import '../tailor/tailor.css'

const STEPS = [
  { id: 'cv', label: 'Your CV' },
  { id: 'job', label: 'The job' },
  { id: 'review', label: 'Review' },
]
const RUN_STEPS = [
  'Reading the job requirements',
  'Matching them to your experience',
  'Rewriting your summary and bullet points',
  'Ordering skills and sections for this job',
  'Checking nothing was made up',
]
const CV_ACCEPT = '.docx,.pdf'
const ADVERT_ACCEPT = '.pdf,.docx,.txt,.html,.htm,.png,.jpg,.jpeg,.webp,.gif,.bmp,image/*'
const MAX_MB = 8

/**
 * Tailor a CV to one job: pick or upload a CV, give the advert (link, pasted text,
 * PDF/Word file or a photo), then review every AI change before saving a new copy.
 */
export function TailorCV() {
  const [sp] = useSearchParams()
  const navigate = useNavigate()
  const { addToast } = useToast()

  const [step, setStep] = useState(() => (Number(sp.get('cv')) ? 'job' : 'cv'))
  const [cvId, setCvId] = useState(() => Number(sp.get('cv')) || null)
  const [advert, setAdvert] = useState(null) // {text, source, job}
  const [advertText, setAdvertText] = useState('')
  const [result, setResult] = useState(null) // {job, changes, gaps}
  const [original, setOriginal] = useState(null)
  const [running, setRunning] = useState(false)
  const [saved, setSaved] = useState(null) // {cv, application, report}

  async function runTailor() {
    if (!cvId || !advertText.trim()) return
    setRunning(true)
    try {
      const edited = advertText.trim() !== (advert?.text || '').trim()
      const [res, cv] = await Promise.all([
        api.post('/tailor/run/', { cv_id: cvId, job_text: advertText, job: edited ? null : advert?.job }),
        api.get(`/cvs/${cvId}/`),
      ])
      setOriginal(cv)
      setResult(res)
      setStep('review')
      window.scrollTo({ top: 0 })
    } catch (e) {
      addToast(e?.message || 'Tailoring failed. Try again.', 'error')
    } finally {
      setRunning(false)
    }
  }

  const stepIndex = STEPS.findIndex(s => s.id === step)

  return (
    <div className={`tl ${step === 'review' ? 'tl--wide' : ''}`}>
      <Link to="/cv" className="dv-crumb"><ArrowLeft size={14} style={{ verticalAlign: '-2px' }} /> My CVs</Link>
      <div className="pg-head" style={{ marginTop: '0.4rem' }}>
        <div>
          <h1 className="pg-title">Tailor your CV to a job</h1>
          <p className="pg-sub">AI rewrites your CV for one advert using only what is true about you. You check every change before anything is saved.</p>
        </div>
      </div>

      <ol className="tl-steps" aria-label="Progress">
        {STEPS.map((s, i) => (
          <li key={s.id} className={i < stepIndex ? 'is-done' : i === stepIndex ? 'is-active' : ''}>
            <button type="button" disabled={i >= stepIndex || running || !!saved} onClick={() => setStep(s.id)}>
              <span className="tl-steps__dot">{i < stepIndex ? <Check size={13} strokeWidth={3} /> : i + 1}</span>
              {s.label}
            </button>
          </li>
        ))}
      </ol>

      {step === 'cv' && (
        <PickCV
          selected={cvId}
          onSelect={setCvId}
          onNext={() => setStep('job')}
        />
      )}

      {step === 'job' && (
        running ? <RunProgress /> : (
          <JobStep
            advert={advert}
            advertText={advertText}
            onAdvert={a => { setAdvert(a); setAdvertText(a?.text || '') }}
            onAdvertText={setAdvertText}
            onBack={() => setStep('cv')}
            onRun={runTailor}
          />
        )
      )}

      {step === 'review' && result && original && !saved && (
        <Review
          original={original}
          result={result}
          advertSource={advert?.source}
          advertText={advertText}
          onRetry={() => { setStep('job'); runTailor() }}
          onSaved={setSaved}
        />
      )}

      {saved && (
        <Done
          saved={saved}
          job={result?.job || {}}
          onLetter={() => {
            const { cv, application } = saved
            const q = new URLSearchParams({ cv: cv.id, auto: '1' })
            if (application) q.set('application', application.id)
            navigate(`/letters/new?${q}`, {
              state: { tailorJob: { text: advertText, job_title: result?.job?.job_title || '', company: result?.job?.company || '' } },
            })
          }}
        />
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ step 1 */
function PickCV({ selected, onSelect, onNext }) {
  const { addToast } = useToast()
  const [cvs, setCvs] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [keep, setKeep] = useState(true)
  const input = useRef(null)

  useEffect(() => {
    api.get('/cvs/?preview=1&limit=24')
      .then(d => setCvs(Array.isArray(d) ? d : []))
      .catch(() => setCvs([]))
  }, [])

  async function upload(file) {
    if (!file) return
    if (!/\.(docx|pdf)$/i.test(file.name)) { addToast('Upload your CV as a Word (.docx) or PDF file.', 'warning'); return }
    if (file.size > 5 * 1024 * 1024) { addToast('That file is over 5 MB.', 'warning'); return }
    setUploading(true)
    const fd = new FormData()
    fd.append('file', file)
    fd.append('template', 'classic')
    if (keep && /\.docx$/i.test(file.name)) fd.append('keep_format', '1')
    try {
      const data = await api.postMultipart('/cvs/import/', fd)
      setCvs(prev => [data.cv, ...(prev || [])])
      onSelect(data.cv.id)
      addToast('CV uploaded and saved to My CVs.', 'success')
    } catch (e) {
      addToast(e?.message || 'Upload failed.', 'error')
    } finally {
      setUploading(false)
    }
  }

  return (
    <section className="tl-card">
      <h2 className="tl-h2">Which CV should we start from?</h2>
      <p className="tl-muted">Your original stays as it is. The tailored version is saved as a new CV.</p>
      <div className="tl-cvgrid">
        <button type="button" className="tl-cvup" onClick={() => input.current?.click()} disabled={uploading}>
          <Upload size={22} />
          <strong>{uploading ? 'Reading your CV...' : 'Upload a CV'}</strong>
          <span>Word or PDF</span>
          <input ref={input} type="file" accept={CV_ACCEPT} hidden onChange={e => { upload(e.target.files?.[0]); e.target.value = '' }} />
        </button>
        {cvs === null && [0, 1, 2].map(i => <div key={i} className="skel" style={{ aspectRatio: '794 / 1000' }} />)}
        {cvs?.map(cv => (
          <button
            key={cv.id}
            type="button"
            className={`tl-cvpick ${selected === cv.id ? 'is-selected' : ''}`}
            onClick={() => onSelect(cv.id)}
            aria-pressed={selected === cv.id}
          >
            <div className="tl-cvpick__thumb"><ScaledDoc clip><CVDocument cv={cv} /></ScaledDoc></div>
            <span className="tl-cvpick__name">{cv.title}</span>
            {cv.source_name && <span className="fmt-badge" title={cv.source_name}>Your Word design</span>}
            {selected === cv.id && <span className="tl-cvpick__tick"><Check size={14} strokeWidth={3} /></span>}
          </button>
        ))}
      </div>
      <label className="tl-check tl-keep">
        <input type="checkbox" checked={keep} onChange={e => setKeep(e.target.checked)} />
        <span>When I upload a Word (.docx) CV, keep my own design so I can download the tailored version in it. PDFs always use a CareerDocs template.</span>
      </label>
      {cvs?.length === 0 && <p className="tl-muted">You have no CVs yet. Upload one, or <Link to="/cv/templates">create one from a template</Link>.</p>}
      <div className="tl-foot">
        <span />
        <button type="button" className="btn btn-primary" disabled={!selected || uploading} onClick={onNext}>
          Next: the job <ArrowRight size={16} />
        </button>
      </div>
    </section>
  )
}

/* ------------------------------------------------------------------ step 2 */
function JobStep({ advert, advertText, onAdvert, onAdvertText, onBack, onRun }) {
  const [mode, setMode] = useState('link')
  const [url, setUrl] = useState('')
  const [paste, setPaste] = useState('')
  const [busy, setBusy] = useState('')
  const [ocr, setOcr] = useState(null)
  const [error, setError] = useState('')
  const [drag, setDrag] = useState(false)
  const input = useRef(null)

  async function read(body, label) {
    setBusy(label); setError('')
    try {
      const data = body instanceof FormData ? await api.postMultipart('/tailor/advert/', body) : await api.post('/tailor/advert/', body)
      onAdvert(data)
    } catch (e) {
      setError(e?.message || 'We could not read that advert.')
    } finally {
      setBusy(''); setOcr(null)
    }
  }

  async function readFile(file) {
    setError('')
    if (!file) return
    if (file.size > MAX_MB * 1024 * 1024) { setError(`That file is over ${MAX_MB} MB.`); return }
    if (isImage(file)) {
      setBusy('Reading the text in your image'); setOcr(0)
      try {
        const text = await readImageText(file, p => setOcr(p))
        if (text.length < 80) { setError('We could not read enough text in that image. Try a sharper screenshot, or paste the text.'); setBusy(''); setOcr(null); return }
        await read({ text }, 'Understanding the advert')
      } catch {
        setError('Reading the image failed. Check your connection, or paste the advert text instead.')
        setBusy(''); setOcr(null)
      }
      return
    }
    if (!/\.(pdf|docx|txt|html?)$/i.test(file.name)) { setError('Upload a PDF, Word (.docx), text file or a photo of the advert.'); return }
    const fd = new FormData()
    fd.append('file', file)
    await read(fd, 'Reading the advert')
  }

  function onPasteImage(e) {
    const item = [...(e.clipboardData?.items || [])].find(i => i.type.startsWith('image/'))
    if (item) {
      e.preventDefault()
      readFile(item.getAsFile())
    }
  }

  const job = advert?.job

  if (busy) {
    return (
      <section className="tl-card tl-busy" aria-live="polite">
        <span className="tl-spinner" />
        <strong>{busy}...</strong>
        {ocr !== null && <div className="tl-bar"><span style={{ width: `${Math.round(ocr * 100)}%` }} /></div>}
        {ocr !== null && <small className="tl-muted">The first image takes a little longer while the text reader loads.</small>}
      </section>
    )
  }

  if (advert) {
    return (
      <section className="tl-card">
        <div className="tl-jobhead">
          <div>
            <span className="tl-eyebrow">Job advert read</span>
            <h2 className="tl-h2">{job?.job_title || 'Job advert'}{job?.company ? <span className="tl-muted"> at {job.company}</span> : null}</h2>
            {(job?.location || job?.seniority) && <p className="tl-muted">{[job.location, job.seniority && `${job.seniority} level`].filter(Boolean).join(' · ')}</p>}
          </div>
          <button type="button" className="btn btn-ghost btn--sm" onClick={() => onAdvert(null)}><RotateCcw size={14} /> Use a different advert</button>
        </div>
        {job?.summary && <p>{job.summary}</p>}
        {job?.must_have?.length > 0 && (
          <div className="tl-block">
            <h3 className="tl-h3">What they require</h3>
            <ul className="tl-list">{job.must_have.map(r => <li key={r}>{r}</li>)}</ul>
          </div>
        )}
        {job?.keywords?.length > 0 && (
          <div className="tl-block">
            <h3 className="tl-h3">Keywords applicant tracking systems will look for</h3>
            <div className="tl-chips">{job.keywords.map(k => <span key={k} className="tl-chip">{k}</span>)}</div>
          </div>
        )}
        <details className="tl-details">
          <summary>Check or correct the advert text</summary>
          <p className="tl-muted">If something was missed or extra text came in (menus, other jobs), fix it here. Edits are used when you tailor.</p>
          <textarea className="form-control" rows={12} value={advertText} onChange={e => onAdvertText(e.target.value)} />
        </details>
        <div className="tl-foot">
          <button type="button" className="btn btn-ghost" onClick={onBack}><ArrowLeft size={16} /> Back</button>
          <button type="button" className="btn btn-primary" onClick={onRun} disabled={advertText.trim().length < 120}>
            <Sparkles size={16} /> Tailor my CV
          </button>
        </div>
      </section>
    )
  }

  return (
    <section className="tl-card" onPaste={onPasteImage}>
      <h2 className="tl-h2">Which job are you applying for?</h2>
      <p className="tl-muted">Give us the advert any way you have it. The more complete it is, the better the match.</p>
      <div className="seg tl-seg" role="tablist">
        <button type="button" role="tab" aria-selected={mode === 'link'} className={mode === 'link' ? 'is-active' : ''} onClick={() => { setMode('link'); setError('') }}><Link2 size={15} /> Link</button>
        <button type="button" role="tab" aria-selected={mode === 'paste'} className={mode === 'paste' ? 'is-active' : ''} onClick={() => { setMode('paste'); setError('') }}><ClipboardPaste size={15} /> Paste text</button>
        <button type="button" role="tab" aria-selected={mode === 'file'} className={mode === 'file' ? 'is-active' : ''} onClick={() => { setMode('file'); setError('') }}><FileUp size={15} /> File or photo</button>
      </div>

      {mode === 'link' && (
        <form className="tl-urlrow" onSubmit={e => { e.preventDefault(); if (url.trim()) read({ url: url.trim() }, 'Opening the advert') }}>
          <input className="form-control" type="url" inputMode="url" placeholder="https://careers.example.com/jobs/junior-data-analyst" value={url} onChange={e => setUrl(e.target.value)} autoFocus />
          <button type="submit" className="btn btn-primary" disabled={!url.trim()}>Read advert</button>
        </form>
      )}
      {mode === 'link' && <p className="tl-hint">Works with most company career pages and job boards. LinkedIn and a few others hide adverts unless you are signed in: for those, paste the text or upload a screenshot.</p>}

      {mode === 'paste' && (
        <>
          <textarea className="form-control" rows={12} value={paste} onChange={e => setPaste(e.target.value)} autoFocus
            placeholder="Paste the whole advert: job title, company, responsibilities and requirements. You can also paste a screenshot here." />
          <div className="tl-foot tl-foot--tight">
            <small className="tl-muted">{paste.trim().length < 120 ? 'Paste the full advert for the best result.' : `${paste.trim().split(/\s+/).length} words`}</small>
            <button type="button" className="btn btn-primary" disabled={paste.trim().length < 120} onClick={() => read({ text: paste }, 'Understanding the advert')}>Use this advert</button>
          </div>
        </>
      )}

      {mode === 'file' && (
        <div
          className={`imp-drop ${drag ? 'is-drag' : ''}`}
          onDragOver={e => { e.preventDefault(); setDrag(true) }}
          onDragLeave={() => setDrag(false)}
          onDrop={e => { e.preventDefault(); setDrag(false); readFile(e.dataTransfer.files?.[0]) }}
          onClick={() => input.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.current?.click() } }}
        >
          <span className="tl-fileicons"><FileText size={24} /><ImageIcon size={24} /></span>
          <strong>Drop the advert here, or click to browse</strong>
          <span>PDF, Word, text, or a photo or screenshot (PNG, JPG). Up to {MAX_MB} MB. You can also paste a screenshot with {navigator.platform?.includes('Mac') ? '⌘' : 'Ctrl'}+V.</span>
          <input ref={input} type="file" accept={ADVERT_ACCEPT} hidden onChange={e => { readFile(e.target.files?.[0]); e.target.value = '' }} />
        </div>
      )}

      {error && <p className="imp-error" role="alert">{error}</p>}

      <div className="tl-foot">
        <button type="button" className="btn btn-ghost" onClick={onBack}><ArrowLeft size={16} /> Back</button>
        <span />
      </div>
    </section>
  )
}

function RunProgress() {
  const [i, setI] = useState(0)
  useEffect(() => {
    const t = setInterval(() => setI(n => Math.min(n + 1, RUN_STEPS.length - 1)), 9000)
    return () => clearInterval(t)
  }, [])
  return (
    <section className="tl-card" aria-live="polite">
      <div className="imp-progress">
        <ol>
          {RUN_STEPS.map((s, n) => (
            <li key={s} className={n < i ? 'is-done' : n === i ? 'is-active' : ''}>
              <span className="imp-progress__dot">{n < i ? <Check size={12} strokeWidth={3} /> : null}</span>
              {s}
            </li>
          ))}
        </ol>
      </div>
      <p className="tl-muted" style={{ textAlign: 'center' }}>This usually takes 30 to 90 seconds. Keep this tab open.</p>
    </section>
  )
}

/* ------------------------------------------------------------------ step 3 */
const asText = v => (Array.isArray(v) ? v.map(b => `• ${b}`).join('\n') : String(v ?? ''))
const fromText = (v, isList) => (isList ? v.split('\n').map(l => l.replace(/^\s*[•\-*]\s*/, '').trim()).filter(Boolean) : v)

function Review({ original, result, advertSource, advertText, onRetry, onSaved }) {
  const { addToast } = useToast()
  const { job, changes, gaps } = result
  const [accepted, setAccepted] = useState(() => new Set(changes.map(c => c.id)))
  const [confirmed, setConfirmed] = useState(() => new Set())
  const [edits, setEdits] = useState({})
  const [title, setTitle] = useState(() => `${original.title || 'CV'} - ${[job.job_title, job.company].filter(Boolean).join(' at ') || 'tailored'}`.slice(0, 200))
  const [track, setTrack] = useState(true)
  const [saving, setSaving] = useState(false)
  const hasWord = !!original.source_name
  const [format, setFormat] = useState(hasWord ? 'original' : 'template')

  const tailored = useMemo(() => applyChanges(original, changes, accepted, confirmed, edits), [original, changes, accepted, confirmed, edits])
  const before = useMemo(() => matchScore(original, job), [original, job])
  const after = useMemo(() => matchScore(tailored, job), [tailored, job])

  const toggle = (set, id) => set(prev => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })
  const allOn = accepted.size === changes.length

  async function save() {
    setSaving(true)
    try {
      const payload = toPayload(tailored, title.trim() || 'Tailored CV')
      if (hasWord) payload.source_from = original.id
      const cv = await api.post('/cvs/', payload)
      rememberJob(cv.id, job) // the editor's ATS guide keeps scoring against this job
      let application = null
      if (track && job.job_title) {
        const jobUrl = /^https?:\/\//.test(advertSource || '') ? advertSource : ''
        application = await api.post('/applications/', {
          job_title: job.job_title.slice(0, 200), company: (job.company || '').slice(0, 200), job_url: jobUrl,
          status: 'draft', cv: cv.id, job_description: advertText || '',
          notes: `CV tailored with CareerDocs. Keyword match ${before.score}% to ${after.score}%.`,
        }).catch(() => { addToast('CV saved, but adding the job to Applications failed.', 'warning'); return null })
      }
      let report = null
      if (format === 'original' && hasWord) {
        report = await downloadOriginal(cv).catch(e => { addToast(e?.message || 'Word download failed. Try again from the next screen.', 'error'); return null })
      }
      addToast('Tailored CV saved. Your original is unchanged.', 'success')
      onSaved({ cv, application, report, format })
      window.scrollTo({ top: 0 })
    } catch (e) {
      addToast(e?.message || 'Save failed.', 'error')
      setSaving(false)
    }
  }

  return (
    <div className="tl-review">
      <div className="tl-review__main">
        <section className="tl-card tl-score">
          <div>
            <span className="tl-eyebrow">Tailored for</span>
            <h2 className="tl-h2">{job.job_title || 'This job'}{job.company ? <span className="tl-muted"> at {job.company}</span> : null}</h2>
          </div>
          <div className="tl-score__nums" aria-label={`Keyword match ${before.score} percent before, ${after.score} percent after`}>
            <ScoreRing value={before.score} label="Before" muted />
            <ArrowRight size={18} className="tl-muted" />
            <ScoreRing value={after.score} label="After" />
          </div>
          {(after.matched.length > 0 || after.missing.length > 0) && (
            <div className="tl-kw">
              {after.matched.map(k => <span key={k} className={`tl-chip tl-chip--ok ${before.matched.includes(k) ? '' : 'is-new'}`} title={before.matched.includes(k) ? 'Already in your CV' : 'Added by tailoring'}><Check size={12} strokeWidth={3} /> {k}</span>)}
              {after.missing.map(k => <span key={k} className="tl-chip tl-chip--miss" title="Not in your CV">{k}</span>)}
            </div>
          )}
          <p className="tl-hint">Keyword match is how many of the advert's key terms your CV contains. Missing terms are only worth adding if they are true for you.</p>
        </section>

        <div className="tl-changes-head">
          <h2 className="tl-h2">{changes.length} suggested change{changes.length === 1 ? '' : 's'}</h2>
          <button type="button" className="btn btn-ghost btn--sm" onClick={() => setAccepted(allOn ? new Set() : new Set(changes.map(c => c.id)))}>
            {allOn ? 'Reject all' : 'Accept all'}
          </button>
        </div>

        {changes.map(c => (
          <ChangeCard
            key={c.id}
            change={c}
            wordOnly={format === 'original' && c.section === 'order'}
            on={accepted.has(c.id)}
            onToggle={() => toggle(setAccepted, c.id)}
            edit={edits[c.id]}
            onEdit={v => setEdits(prev => {
              const next = { ...prev }
              if (v === undefined) delete next[c.id]
              else next[c.id] = v
              return next
            })}
            confirmed={confirmed}
            onConfirm={s => toggle(setConfirmed, s)}
          />
        ))}

        {gaps?.length > 0 && (
          <section className="tl-card tl-gaps">
            <h2 className="tl-h2"><Target size={18} /> What the job asks for that your CV does not show</h2>
            <p className="tl-muted">We did not add these, because we cannot know if they are true. If you do have them, add them in the editor after saving.</p>
            <ul>
              {gaps.map(g => <li key={g.requirement}><strong>{g.requirement}</strong>{g.advice && <span>{g.advice}</span>}</li>)}
            </ul>
          </section>
        )}

        <section className="tl-card tl-save">
          <label className="ed-field">
            <span className="ed-field__label">Name for the tailored CV</span>
            <input className="form-control" value={title} maxLength={200} onChange={e => setTitle(e.target.value)} />
          </label>
          {hasWord && (
            <fieldset className="tl-format">
              <legend className="ed-field__label">Format</legend>
              <label className={`tl-format__opt ${format === 'original' ? 'is-on' : ''}`}>
                <input type="radio" name="fmt" checked={format === 'original'} onChange={() => setFormat('original')} />
                <span><strong>My own Word design</strong><small>Your file ({original.source_name}) with the new wording. Downloads as .docx when you save.</small></span>
              </label>
              <label className={`tl-format__opt ${format === 'template' ? 'is-on' : ''}`}>
                <input type="radio" name="fmt" checked={format === 'template'} onChange={() => setFormat('template')} />
                <span><strong>CareerDocs template</strong><small>The design in the preview. Change it any time in the editor.</small></span>
              </label>
            </fieldset>
          )}
          {job.job_title && (
            <label className="tl-check">
              <input type="checkbox" checked={track} onChange={e => setTrack(e.target.checked)} />
              Add {job.company ? `${job.job_title} at ${job.company}` : job.job_title} to my Applications with this CV
            </label>
          )}
          <div className="tl-foot tl-foot--tight">
            <button type="button" className="btn btn-ghost" onClick={onRetry} disabled={saving}><RotateCcw size={15} /> Try again</button>
            <button type="button" className="btn btn-primary" onClick={save} disabled={saving}>
              {saving ? 'Saving...' : `Save tailored CV (${accepted.size} change${accepted.size === 1 ? '' : 's'})`}
            </button>
          </div>
        </section>
      </div>

      <aside className="tl-review__preview">
        <div className="tl-preview-head"><span>Preview</span><small className="tl-muted">{format === 'original' ? 'Shown in a CareerDocs template. Your Word download keeps your own layout.' : 'Updates as you accept or reject changes'}</small></div>
        <div className="tl-preview-doc">
          <ScaledDoc markers><CVDocument cv={tailored} /></ScaledDoc>
        </div>
      </aside>
    </div>
  )
}

function Done({ saved, job, onLetter }) {
  const { addToast } = useToast()
  const { cv, application, format } = saved
  const [report, setReport] = useState(saved.report)
  const [busy, setBusy] = useState(false)
  const skipped = report?.skipped || []

  async function word() {
    setBusy(true)
    try {
      const r = await downloadOriginal(cv)
      setReport(r)
      const msg = skippedSummary(r)
      if (msg) addToast(msg, 'warning')
    } catch (e) { addToast(e?.message || 'Download failed.', 'error') } finally { setBusy(false) }
  }

  return (
    <section className="tl-card tl-done">
      <CheckCircle2 size={36} className="tl-done__icon" />
      <h2 className="tl-h2">Your tailored CV is saved</h2>
      <p className="tl-muted">
        {cv.title}.{format === 'original' && report ? ' Your Word file has downloaded.' : ''}
        {application ? ` ${job.job_title}${job.company ? ` at ${job.company}` : ''} is on your Applications board.` : ''}
      </p>

      {skipped.length > 0 && (
        <div className="tl-warn tl-done__skipped">
          <AlertTriangle size={14} />
          <div>
            <strong>Not placed in your Word file</strong>
            <ul>{skipped.map(s => <li key={s.label}><b>{s.label}:</b> {s.reason}</li>)}</ul>
          </div>
        </div>
      )}

      <div className="tl-next">
        <button type="button" className="tl-next__main" onClick={onLetter}>
          <span className="home-action__icon"><Mail size={20} /></span>
          <span>
            <strong>Write the cover letter</strong>
            <small>We already have the advert and your tailored CV, so the first draft is written for you in the same design.</small>
          </span>
          <ArrowRight size={18} />
        </button>
        <div className="tl-next__row">
          {cv.source_name && (
            <button type="button" className="btn btn-secondary" onClick={word} disabled={busy}>
              <FileDown size={16} /> {busy ? 'Preparing...' : format === 'original' && report ? 'Download Word again' : 'Download in my Word design'}
            </button>
          )}
          <Link to={`/print/cv/${cv.id}`} className="btn btn-secondary"><FileDown size={16} /> PDF (CareerDocs template)</Link>
          <Link to={`/cv/${cv.id}/edit`} className="btn btn-ghost"><Pencil size={16} /> Edit CV</Link>
          {application && <Link to={`/applications/${application.id}`} className="btn btn-ghost">Open the job</Link>}
        </div>
      </div>
    </section>
  )
}

function ScoreRing({ value, label, muted }) {
  const r = 26
  const c = 2 * Math.PI * r
  return (
    <div className={`tl-ring ${muted ? 'is-muted' : ''}`}>
      <svg viewBox="0 0 64 64" width="64" height="64" aria-hidden>
        <circle cx="32" cy="32" r={r} className="tl-ring__track" />
        <circle cx="32" cy="32" r={r} className="tl-ring__val" strokeDasharray={c} strokeDashoffset={c * (1 - value / 100)} />
      </svg>
      <strong>{value}%</strong>
      <small>{label}</small>
    </div>
  )
}

function ChangeCard({ change: c, wordOnly, on, onToggle, edit, onEdit, confirmed, onConfirm }) {
  const [editing, setEditing] = useState(false)
  const isList = Array.isArray(c.after) && typeof c.after[0] === 'string'
  const editable = ['headline', 'summary', 'experience', 'projects'].includes(c.section)
  const shown = edit ?? c.after
  const sectionName = { headline: 'Headline', order: 'Layout' }[c.section] || SECTION_LABEL[c.section] || c.section

  return (
    <section className={`tl-change ${on ? 'is-on' : 'is-off'}`}>
      <header className="tl-change__head">
        <label className="tl-switch">
          <input type="checkbox" checked={on} onChange={onToggle} />
          <span className="tl-switch__ui" aria-hidden />
          <span className="tl-switch__text">{on ? 'Using' : 'Keeping original'}</span>
        </label>
        <div className="tl-change__title">
          <span className="tl-tag">{sectionName}</span>
          <strong>{c.label}</strong>
        </div>
        {editable && on && (
          <button type="button" className="btn btn-ghost btn--sm" onClick={() => setEditing(e => !e)}>
            <Pencil size={13} /> {editing ? 'Done' : 'Edit'}
          </button>
        )}
      </header>
      {c.reason && <p className="tl-change__why">{c.reason}</p>}
      {wordOnly && <p className="tl-hint">Your Word file keeps its own section order. This only changes the CareerDocs template version.</p>}
      {c.warnings?.map(w => <p key={w} className="tl-warn"><AlertTriangle size={14} /> {w}</p>)}

      {c.section === 'skills' ? (
        <SkillsDiff change={c} confirmed={confirmed} onConfirm={onConfirm} />
      ) : c.section === 'order' ? (
        <div className="tl-order">
          <ol>{c.before.map(k => <li key={k}>{SECTION_LABEL[k] || k}</li>)}</ol>
          <ArrowRight size={16} className="tl-muted" />
          <ol>{c.after.map(k => <li key={k}>{SECTION_LABEL[k] || k}</li>)}</ol>
        </div>
      ) : editing ? (
        <div>
          <textarea
            className="form-control"
            rows={isList ? Math.min(12, shown.length + 2) : c.section === 'headline' ? 1 : 5}
            value={asText(shown)}
            onChange={e => onEdit(fromText(e.target.value, isList))}
          />
          {edit !== undefined && <button type="button" className="tl-link" onClick={() => onEdit(undefined)}>Undo my edits</button>}
        </div>
      ) : (
        <Diff before={asText(c.before)} after={asText(shown)} />
      )}
    </section>
  )
}

function Diff({ before, after }) {
  const parts = useMemo(() => wordDiff(before, after), [before, after])
  if (!before) return <div className="tl-diff"><ins>{after}</ins></div>
  return (
    <div className="tl-diff">
      {parts.map((p, i) => (p.type === 'add' ? <ins key={i}>{p.text}</ins> : p.type === 'del' ? <del key={i}>{p.text}</del> : <span key={i}>{p.text}</span>))}
    </div>
  )
}

function SkillsDiff({ change, confirmed, onConfirm }) {
  const unverified = new Set((change.unverified || []).map(s => s.toLowerCase()))
  const beforeItems = new Set(change.before.flatMap(g => String(g.items).split(',').map(s => s.trim().toLowerCase())))
  return (
    <div className="tl-skills">
      {change.after.map(g => (
        <div key={g.category + g.items} className="tl-skills__group">
          {g.category && <span className="tl-skills__cat">{g.category}</span>}
          <div className="tl-chips">
            {String(g.items).split(',').map(s => s.trim()).filter(Boolean).map(s => {
              if (unverified.has(s.toLowerCase())) {
                const ok = confirmed.has(s)
                return (
                  <label key={s} className={`tl-chip tl-chip--check ${ok ? 'is-ok' : ''}`} title="Not found in your CV. Tick only if you really have this skill.">
                    <input type="checkbox" checked={ok} onChange={() => onConfirm(s)} /> {s}
                  </label>
                )
              }
              return <span key={s} className={`tl-chip ${beforeItems.has(s.toLowerCase()) ? '' : 'is-new'}`}>{s}</span>
            })}
          </div>
        </div>
      ))}
      {unverified.size > 0 && (
        <p className="tl-warn"><AlertTriangle size={14} /> Dashed skills are not in your original CV, so they are left out. Tick them only if you really have them.</p>
      )}
    </div>
  )
}
