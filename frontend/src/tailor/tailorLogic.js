/**
 * Pure helpers for the Tailor flow: word diff, keyword match score, and
 * applying the changes the user accepted to a copy of their CV.
 */

/** Word-level diff: [{ type: 'same' | 'add' | 'del', text }]. LCS, fine for CV-sized text. */
export function wordDiff(before, after) {
  const a = String(before || '').split(/(\s+)/).filter(Boolean)
  const b = String(after || '').split(/(\s+)/).filter(Boolean)
  if (a.length * b.length > 400000) return [{ type: 'del', text: before }, { type: 'add', text: after }]
  const n = a.length
  const m = b.length
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const out = []
  const push = (type, text) => {
    const last = out[out.length - 1]
    if (last && last.type === type) last.text += text
    else out.push({ type, text })
  }
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) { push('same', a[i]); i++; j++ } else if (dp[i + 1][j] >= dp[i][j + 1]) { push('del', a[i]); i++ } else { push('add', b[j]); j++ }
  }
  while (i < n) push('del', a[i++])
  while (j < m) push('add', b[j++])
  return out
}

const norm = s => ` ${String(s || '').toLowerCase().replace(/[^a-z0-9+#.]+/g, ' ').trim()} `

/** Does the CV text contain this keyword? Accepts simple plurals ("dashboard" / "dashboards"). */
export function hasKeyword(haystack, keyword) {
  const k = norm(keyword).trim()
  if (!k) return false
  if (haystack.includes(` ${k} `)) return true
  if (k.endsWith('s') && haystack.includes(` ${k.slice(0, -1)} `)) return true
  return haystack.includes(` ${k}s `)
}

/** All CV text that an applicant tracking system reads, normalised for matching. */
export function cvHaystack(cv) {
  const parts = [cv.headline, cv.summary, cv.experience, cv.education, cv.skills]
  for (const e of cv.experience_structured || []) parts.push(e.role, e.company, e.bullets)
  for (const e of cv.education_structured || []) parts.push(e.degree, e.institution, e.honors)
  for (const s of cv.skills_structured || []) parts.push(s.category, s.items)
  for (const p of cv.projects || []) parts.push(p.name, p.tech, p.description)
  for (const c of cv.certifications || []) parts.push(c.name, c.issuer)
  for (const l of cv.languages || []) parts.push(l.language)
  for (const a of cv.awards || []) parts.push(a.name, a.description)
  return norm(parts.filter(Boolean).join(' \n '))
}

/** Keyword coverage: { score 0-100, matched: [], missing: [] }. Must-haves count double. */
export function matchScore(cv, job) {
  const hay = cvHaystack(cv)
  const seen = new Set()
  const terms = []
  for (const k of job?.keywords || []) {
    const key = k.toLowerCase()
    if (!seen.has(key)) { seen.add(key); terms.push({ term: k, weight: 1 }) }
  }
  // Short must-haves ("SQL", "Power BI") are keywords too; long sentences are not scanned literally.
  for (const k of job?.must_have || []) {
    const key = k.toLowerCase()
    if (k.split(/\s+/).length > 4) continue
    const t = terms.find(x => x.term.toLowerCase() === key)
    if (t) t.weight = 2
    else if (!seen.has(key)) { seen.add(key); terms.push({ term: k, weight: 2 }) }
  }
  if (!terms.length) return { score: 0, matched: [], missing: [] }
  let got = 0
  let total = 0
  const matched = []
  const missing = []
  for (const t of terms) {
    total += t.weight
    if (hasKeyword(hay, t.term)) { got += t.weight; matched.push(t.term) } else missing.push(t.term)
  }
  return { score: Math.round((got / total) * 100), matched, missing }
}

/** Remove skills the user did not confirm from a skills change's groups. */
function filterSkills(groups, unverified, confirmed) {
  const drop = new Set((unverified || []).filter(s => !confirmed.has(s)).map(s => s.toLowerCase()))
  return groups
    .map(g => ({
      category: g.category,
      items: String(g.items || '').split(',').map(s => s.trim()).filter(s => s && !drop.has(s.toLowerCase())).join(', '),
    }))
    .filter(g => g.items)
}

/**
 * Build the tailored CV from the original and the accepted changes.
 * `edits` holds the user's own edits to a change's suggested text (by change id).
 */
export function applyChanges(cv, changes, accepted, confirmedSkills, edits = {}) {
  const out = {
    ...cv,
    design: { ...(cv.design || {}) },
    experience_structured: (cv.experience_structured || []).map(e => ({ ...e })),
    projects: (cv.projects || []).map(p => ({ ...p })),
  }
  for (const c of changes) {
    if (!accepted.has(c.id)) continue
    const after = edits[c.id] ?? c.after
    if (c.section === 'headline') out.headline = after
    else if (c.section === 'summary') out.summary = after
    else if (c.section === 'experience' && out.experience_structured[c.index]) {
      out.experience_structured[c.index].bullets = Array.isArray(after) ? after.join('\n') : after
    } else if (c.section === 'projects' && out.projects[c.index]) out.projects[c.index].description = after
    else if (c.section === 'skills') {
      out.skills_structured = filterSkills(after, c.unverified, confirmedSkills)
      out.skills = ''
    } else if (c.section === 'order') out.design.section_order = after
  }
  return out
}

/** Fields POST /cvs/ accepts, copied from the source CV (never ids, share tokens or timestamps). */
export const CV_FIELDS = [
  'template', 'design', 'photo', 'headline', 'links', 'full_name', 'email', 'phone', 'location', 'summary',
  'experience', 'education', 'skills', 'experience_structured', 'education_structured', 'skills_structured',
  'certifications', 'projects', 'languages', 'awards', 'references',
]

export function toPayload(cv, title) {
  const out = { title }
  for (const k of CV_FIELDS) if (cv[k] !== undefined && cv[k] !== null) out[k] = cv[k]
  return out
}
