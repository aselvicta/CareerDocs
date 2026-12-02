/**
 * ATS readiness: a 0-100 score from checks an applicant tracking system (and the
 * recruiter reading after it) cares about, plus the next steps to reach the goal.
 * Runs in the browser on every edit, so the score moves as the user types.
 *
 * With a job (keywords from /tailor/advert/), 40% of the score is keyword match.
 */
import { matchScore } from '../tailor/tailorLogic'
import { getTemplate } from './templates'

export const ATS_GOAL = 85

const words = s => String(s || '').trim().split(/\s+/).filter(Boolean).length
const lines = s => String(s || '').split('\n').map(l => l.replace(/^\s*[•\-*]\s*/, '').trim()).filter(Boolean)
const WEAK_START = /^(responsible for|duties|tasks|worked on|helped|assisted|i\b|my\b|was\b|in charge of)/i
const HAS_NUMBER = /\d/

function skillItems(cv) {
  const fromGroups = (cv.skills_structured || []).flatMap(g => String(g.items || '').split(','))
  const plain = String(cv.skills || '').split(/[,\n]/)
  return [...fromGroups, ...plain].map(s => s.trim()).filter(Boolean)
}

/** Each check: { id, label, weight, done, hint, panel }. Weights add up to 100. */
export function atsChecks(cv) {
  const roles = (cv.experience_structured || []).filter(e => e.role || e.company)
  const bullets = roles.flatMap(e => lines(e.bullets))
  const latest = roles[0]
  const latestBullets = latest ? lines(latest.bullets).length : 0
  const withNumbers = bullets.filter(b => HAS_NUMBER.test(b)).length
  const weak = bullets.filter(b => WEAK_START.test(b)).length
  const sum = words(cv.summary)
  const skills = skillItems(cv)
  const edu = (cv.education_structured || []).filter(e => e.degree || e.institution)
  const t = getTemplate(cv.template)
  const contactMissing = [['name', cv.full_name], ['email', cv.email], ['phone', cv.phone], ['city', cv.location]]
    .filter(([, v]) => !String(v || '').trim()).map(([k]) => k)
  const hasLinkedIn = (cv.links || []).some(l => /linkedin/i.test(`${l.label} ${l.url}`))
  const datedRoles = roles.filter(e => e.start_date && (e.end_date || e.current)).length
  const plainExperience = !roles.length && String(cv.experience || '').trim()

  return [
    {
      id: 'contact', weight: 10, panel: 'personal', done: !contactMissing.length,
      label: 'Complete your contact details',
      hint: `Add your ${contactMissing.join(', ')}. ATS systems file your CV under these.`,
    },
    {
      id: 'experience', weight: 15, panel: 'experience', done: roles.length > 0 && !plainExperience,
      label: plainExperience ? 'Split your experience into roles' : 'Add at least one role',
      hint: plainExperience
        ? 'Plain text experience is hard for ATS systems to read. Add each job as a role with a title, employer and dates.'
        : 'Internships, part-time work, attachments and volunteering all count.',
    },
    {
      id: 'dates', weight: 5, panel: 'experience', done: roles.length > 0 && datedRoles === roles.length,
      label: 'Give every role start and end dates',
      hint: 'Use the same style everywhere, e.g. "Jun 2024". Missing dates often get a CV filtered out.',
    },
    {
      id: 'summary', weight: 10, panel: 'summary', done: sum >= 35 && sum <= 110,
      label: sum ? (sum < 35 ? 'Make your profile a little longer' : 'Trim your profile') : 'Write a short profile',
      hint: 'Two to four sentences, 40 to 80 words, naming the role you want and your strongest skills.',
    },
    {
      id: 'headline', weight: 5, panel: 'personal', done: !!String(cv.headline || '').trim(),
      label: 'Add a headline',
      hint: 'Use the job title you are applying for, e.g. "Junior Data Analyst". ATS systems match on it.',
    },
    {
      id: 'bullets', weight: 10, panel: 'experience', done: latestBullets >= 3,
      label: 'Give your latest role 3 or more bullet points',
      hint: `${latest ? `${latest.role || 'Your latest role'} has ${latestBullets}.` : ''} One achievement per line.`,
    },
    {
      id: 'numbers', weight: 10, panel: 'experience', done: bullets.length > 0 && withNumbers / bullets.length >= 0.4,
      label: 'Add numbers to your achievements',
      hint: `${withNumbers} of ${bullets.length} bullets have a number. Aim for 4 in 10: people served, time saved, size of a dataset.`,
    },
    {
      id: 'verbs', weight: 5, panel: 'experience', done: bullets.length > 0 && weak === 0,
      label: 'Start bullets with action verbs',
      hint: `${weak} bullet${weak === 1 ? '' : 's'} start with words like "Responsible for" or "Helped". Try "Built", "Led", "Cut".`,
    },
    {
      id: 'education', weight: 10, panel: 'education', done: edu.length > 0,
      label: 'Add your education',
      hint: 'Qualification, school and year. Many ATS filters check for a degree or diploma.',
    },
    {
      id: 'skills', weight: 10, panel: 'skills', done: skills.length >= 8,
      label: skills.length ? `Add more skills (${skills.length} of 8)` : 'Add your skills',
      hint: 'List 8 to 15 skills using the exact words employers use in adverts.',
    },
    {
      id: 'linkedin', weight: 5, panel: 'personal', done: hasLinkedIn,
      label: 'Add your LinkedIn link',
      hint: 'Recruiters check it after the ATS passes you.',
    },
    {
      id: 'layout', weight: 5, panel: 'design', done: !t.aside && !(cv.photo && t.photo),
      label: 'Use a one-column layout without a photo',
      hint: 'Side columns and photos can scramble the order an ATS reads. Try Classic or Clean ATS in the Design tab.',
    },
  ]
}

export function atsLevel(score) {
  if (score >= ATS_GOAL) return 'Ready to send'
  if (score >= 70) return 'Almost there'
  if (score >= 45) return 'On the way'
  return 'Getting started'
}

/**
 * { score, checks, steps, done, total, keywords? }. `steps` are the unmet items,
 * most valuable first; missing job keywords are steps too.
 */
export function atsReadiness(cv, job) {
  const checks = atsChecks(cv)
  const base = checks.reduce((n, c) => n + (c.done ? c.weight : 0), 0)
  let score = base
  let keywords = null
  const steps = checks.filter(c => !c.done).sort((a, b) => b.weight - a.weight)
    .map(c => ({ ...c, points: job ? Math.round(c.weight * 0.6) : c.weight }))
  if (job && (job.keywords?.length || job.must_have?.length)) {
    keywords = matchScore(cv, job)
    score = Math.round(base * 0.6 + keywords.score * 0.4)
    const must = new Set((job.must_have || []).map(k => k.toLowerCase()))
    const missing = [...keywords.missing].sort((a, b) => must.has(b.toLowerCase()) - must.has(a.toLowerCase()))
    missing.slice(0, 6).forEach((k, i) => steps.splice(Math.min(1 + i * 2, steps.length), 0, {
      id: `kw:${k}`, keyword: k, panel: 'skills', weight: must.has(k.toLowerCase()) ? 8 : 4,
      label: `Show "${k}" if you have it`,
      hint: must.has(k.toLowerCase())
        ? 'The advert lists this as a requirement. Add it to your skills or a bullet only if it is true.'
        : 'The advert mentions this. Use the same words in a bullet or your skills if it is true.',
    }))
  }
  const done = checks.filter(c => c.done).length + (keywords ? keywords.matched.length : 0)
  const total = checks.length + (keywords ? keywords.matched.length + keywords.missing.length : 0)
  return { score, steps, done, total, keywords }
}

/* The job a CV is being checked against, remembered per CV in this browser. */
const jobKey = id => `cd.atsJob.${id}`
export function rememberJob(cvId, job) {
  try {
    if (job) localStorage.setItem(jobKey(cvId), JSON.stringify({
      job_title: job.job_title || '', company: job.company || '', keywords: job.keywords || [], must_have: job.must_have || [],
    }))
    else localStorage.removeItem(jobKey(cvId))
  } catch { /* storage full or blocked: the guide still works without a job */ }
}
export function loadJob(cvId) {
  try { return JSON.parse(localStorage.getItem(jobKey(cvId)) || 'null') } catch { return null }
}
