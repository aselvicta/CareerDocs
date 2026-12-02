import { useMemo, useState } from 'react'
import { ChevronDown, Plus } from 'lucide-react'
import { ATS_GOAL, atsLevel, atsReadiness } from './atsGuide'

const PANEL_NAMES = { personal: 'Personal details', summary: 'Profile', experience: 'Experience', education: 'Education', skills: 'Skills', design: 'Design' }

/**
 * ATS readiness meter with a goal marker and the next few steps to reach it.
 * The score updates live as the user edits. One step at a time is shown in full,
 * so the list never feels like a wall of homework.
 */
export function AtsGuide({ cv, job, jobTitle, onGo, onAddSkill }) {
  const r = useMemo(() => atsReadiness(cv, job), [cv, job])
  const [showAll, setShowAll] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  const reached = r.score >= ATS_GOAL
  const [next, ...rest] = r.steps
  const later = showAll ? rest : rest.slice(0, 2)

  return (
    <section className={`ats ${reached ? 'is-reached' : ''}`} aria-label="ATS readiness">
      <button type="button" className="ats__top" onClick={() => setCollapsed(c => !c)} aria-expanded={!collapsed}>
        <span className="ats__title">
          ATS readiness{jobTitle ? <small> for {jobTitle}</small> : null}
        </span>
        <span className="ats__nums"><strong>{r.score}%</strong> <span>goal {ATS_GOAL}%</span></span>
        <ChevronDown size={16} className="ats__chev" aria-hidden />
      </button>

      <div className="ats__bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={r.score}
        aria-label={`${r.score} percent, goal ${ATS_GOAL} percent`}>
        <span className="ats__fill" style={{ width: `${r.score}%` }} />
        <span className="ats__goal" style={{ left: `${ATS_GOAL}%` }} title={`Goal: ${ATS_GOAL}%`} />
      </div>
      <p className="ats__level">
        {atsLevel(r.score)} · {r.done} of {r.total} done
        {!reached && <> · {ATS_GOAL - r.score} points to go</>}
        {r.keywords && <> · keywords {r.keywords.score}%</>}
      </p>

      {!collapsed && (
        reached && !next ? (
          <p className="ats__win">Your CV is ready for applicant tracking systems. Tailor it to each job to keep the score high.</p>
        ) : next ? (
          <div className="ats__steps">
            <div className="ats__next">
              <span className="ats__eyebrow">{reached ? 'Optional' : 'Next step'}</span>
              <strong>{next.label}</strong>
              <p>{next.hint}</p>
              <div className="ats__actions">
                {next.keyword && onAddSkill && (
                  <button type="button" className="btn btn-secondary btn--sm" onClick={() => onAddSkill(next.keyword)}>
                    <Plus size={14} /> I have it, add to skills
                  </button>
                )}
                <button type="button" className="btn btn-ghost btn--sm" onClick={() => onGo(next.panel)}>
                  Go to {PANEL_NAMES[next.panel] || 'section'}
                </button>
              </div>
            </div>
            {later.length > 0 && (
              <ol className="ats__later">
                {later.map(s => (
                  <li key={s.id}>
                    <button type="button" onClick={() => onGo(s.panel)} title={s.hint}>
                      <span>{s.label}</span>{s.points ? <small>+{s.points}</small> : null}
                    </button>
                  </li>
                ))}
              </ol>
            )}
            {rest.length > 2 && (
              <button type="button" className="ats__more" onClick={() => setShowAll(v => !v)}>
                {showAll ? 'Show fewer' : `Show all ${r.steps.length} steps`}
              </button>
            )}
          </div>
        ) : null
      )}
    </section>
  )
}
