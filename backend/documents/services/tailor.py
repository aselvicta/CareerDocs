"""
Tailor a CV to one job advert.

The model rewrites only what tailoring should touch (headline, summary,
experience bullets, project descriptions, skills, section order). Names,
employers, job titles, dates, schools and contact details are never sent back
by the model, so they cannot change.

Every proposed change comes back as a separate item the user accepts or
rejects. Two checks run on the model's output before the user sees it:
  * numbers (percentages, money, counts, years) that are not in the original
    CV are flagged, since invented metrics are the most damaging mistake;
  * skills that appear nowhere in the original CV are marked unverified and
    left unticked, so the user must confirm they really have them.
"""
import json
import re

from .deepseek import call_deepseek_json, _strip_dashes

SECTION_KEYS = ('summary', 'experience', 'education', 'skills', 'projects', 'certifications',
                'languages', 'awards', 'references')
MAX_BULLETS = 8

TAILOR_PROMPT = """You are an expert CV writer and recruiter. You tailor a candidate's CV to ONE job advert so it
passes applicant tracking systems and convinces the hiring manager, without ever lying.

You get JSON with "job" (the advert analysed, plus the raw advert text) and "cv" (the candidate's CV;
experience and projects carry an index "i").

Return ONLY this JSON object:
{
 "headline": str,
 "summary": str,
 "experience": [{"i": int, "bullets": [str]}],   (one item for EVERY experience entry, same i)
 "projects": [{"i": int, "description": str}],    (one item for every project, same i)
 "skills": [{"category": str, "items": [str]}],
 "section_order": [str],                          (from: summary, experience, education, skills, projects,
                                                   certifications, languages, awards, references)
 "notes": {"headline": str, "summary": str, "experience": {"<i>": str}, "projects": {"<i>": str},
           "skills": str, "section_order": str},   (one short sentence each: what you changed and why it helps)
 "gaps": [{"requirement": str, "advice": str}]   (must-have requirements the CV does not show)
}

HONESTY RULES (most important, never break them):
- Every statement must be supported by the original CV. Never invent employers, job titles, dates,
  degrees, certifications, tools, responsibilities, achievements, team sizes or numbers.
- Keep every number, percentage, amount and date exactly as the original states it. Do not add new metrics.
- Use the advert's exact wording for a skill or task ONLY when the CV already shows the same thing
  (e.g. CV "handled client queries", advert "customer support": you may write "customer support").
- Skills: reorder so the job's must-haves the candidate has come first; you may regroup and rename
  categories, and you may list a skill that a CV bullet clearly shows. Never add a skill from the advert
  the CV does not evidence: put it in "gaps" instead.
- Gaps advice is honest and practical, e.g. "If you used Power BI in your internship, add it to that role".

TAILORING RULES:
- headline: the advert's job title (or the nearest truthful title for this candidate), max 8 words.
- summary: 3 to 4 sentences, 45 to 85 words, first person implied (no "I"), opening with who the candidate
  is in terms of THIS role, then the 2 or 3 strongest matching strengths with evidence from the CV, then the
  value they bring to this employer. Use the advert's key terms naturally. No cliches ("hardworking",
  "go-getter", "passionate", "results-driven").
- experience bullets: put the most relevant first. Start each with a strong past-tense action verb
  (present tense for a current role). Show outcome and scope where the CV gives them. Weave in matching
  keywords where true. 3 to 6 bullets for relevant roles; 1 to 3 for unrelated or old roles. You may merge
  or drop weak, irrelevant bullets, but never drop a role and never add a bullet the CV does not support.
  Each bullet under 30 words, no ending full stop, no bullet symbols.
- projects: rewrite descriptions to stress what matches the job; 1 to 3 sentences.
- section_order: summary first, then the sections that best prove fit for THIS job (e.g. projects before
  experience for a graduate whose projects match better). Include only sections the CV has.
- Match the advert's spelling variant (UK or US) and the CV's language. Plain text only, no markdown."""


def _s(v):
    return str(v or '').strip()


def _lines(text):
    return [re.sub(r'^\s*(?:[-*•·▪]|\d+[.)])\s*', '', l).strip()
            for l in str(text or '').split('\n') if l.strip()]


def _items(text):
    return [p.strip() for p in re.split(r'[,;\n]', str(text or '')) if p.strip()]


def cv_payload(cv: dict) -> dict:
    """The parts of a CV the model needs to see. Index i lets us map answers back."""
    exp = [e for e in (cv.get('experience_structured') or []) if isinstance(e, dict)]
    projects = [p for p in (cv.get('projects') or []) if isinstance(p, dict)]
    return {
        'headline': _s(cv.get('headline')),
        'summary': _s(cv.get('summary')),
        'experience': [{
            'i': i, 'role': _s(e.get('role')), 'company': _s(e.get('company')),
            'dates': ' to '.join(x for x in (_s(e.get('start_date')), 'present' if e.get('current') else _s(e.get('end_date'))) if x),
            'bullets': _lines(e.get('bullets')),
        } for i, e in enumerate(exp)],
        'experience_text': _s(cv.get('experience')) if not exp else '',
        'education': [{'degree': _s(e.get('degree')), 'institution': _s(e.get('institution')),
                       'dates': _s(e.get('end_date')), 'details': _s(e.get('honors'))}
                      for e in (cv.get('education_structured') or []) if isinstance(e, dict)]
                     or _s(cv.get('education')),
        'skills': [{'category': _s(g.get('category')), 'items': _items(g.get('items'))}
                   for g in (cv.get('skills_structured') or []) if isinstance(g, dict) and _s(g.get('items'))]
                  or _items(cv.get('skills')),
        'projects': [{'i': i, 'name': _s(p.get('name')), 'tech': _s(p.get('tech')),
                      'description': _s(p.get('description'))} for i, p in enumerate(projects)],
        'certifications': [_s(c.get('name')) for c in (cv.get('certifications') or []) if isinstance(c, dict)],
        'languages': [_s(l.get('language')) for l in (cv.get('languages') or []) if isinstance(l, dict)],
        'awards': [_s(a.get('name')) for a in (cv.get('awards') or []) if isinstance(a, dict)],
    }


def present_sections(cv: dict) -> list:
    has = {
        'summary': bool(_s(cv.get('summary'))),
        'experience': bool(cv.get('experience_structured') or _s(cv.get('experience'))),
        'education': bool(cv.get('education_structured') or _s(cv.get('education'))),
        'skills': bool(cv.get('skills_structured') or _s(cv.get('skills'))),
    }
    for k in ('projects', 'certifications', 'languages', 'awards', 'references'):
        has[k] = bool(cv.get(k))
    return [k for k in SECTION_KEYS if has.get(k)]


def cv_text(cv: dict) -> str:
    """Everything the candidate wrote, as one lower-case string (for evidence checks)."""
    return json.dumps(cv_payload(cv), ensure_ascii=False).lower() + ' ' + json.dumps(
        [cv.get('certifications'), cv.get('awards')], ensure_ascii=False).lower()


_NUM = re.compile(r'(?<![\w.])(?:[$£€]|ksh\s?|kes\s?)?\d[\d,.]*\s?(?:%|k\b|m\b|bn\b|x\b|\+)?', re.I)


def _numbers(text):
    out = set()
    for m in _NUM.finditer(text or ''):
        n = re.sub(r'[^\d.]', '', m.group(0)).strip('.')
        if n:
            out.add(n)
    return out


def new_numbers(after: str, original_text: str) -> list:
    known = _numbers(original_text)
    return sorted(n for n in _numbers(after) if n not in known)


def _norm(s):
    return re.sub(r'[^a-z0-9+#.]+', ' ', s.lower()).strip()


def evidenced(term: str, haystack: str) -> bool:
    t = _norm(term)
    if not t:
        return True
    h = ' ' + _norm(haystack) + ' '
    if f' {t} ' in h:
        return True
    # "SQL (PostgreSQL)" style items: accept if every word appears
    words = [w for w in t.split() if len(w) > 2]
    return bool(words) and all(f' {w} ' in h or f' {w.rstrip("s")} ' in h for w in words)


def _clean(s, limit=600):
    s = _strip_dashes(_s(s))
    s = re.sub(r'\*\*?([^*]+)\*\*?', r'\1', s)
    return s[:limit]


def tailor(cv: dict, job: dict, advert_text: str) -> dict:
    """Returns {'changes': [...], 'gaps': [...]}; raises AIUnavailable."""
    payload = {
        'job': {**job, 'advert_text': advert_text[:9000]},
        'cv': cv_payload(cv),
    }
    data = call_deepseek_json(TAILOR_PROMPT, json.dumps(payload, ensure_ascii=False),
                              max_tokens=6000, temperature=0.35, timeout=160)
    return build_changes(cv, data)


def build_changes(cv: dict, data: dict) -> dict:
    """Turn the model's answer into reviewable changes, with evidence checks."""
    original = cv_text(cv)
    notes = data.get('notes') if isinstance(data.get('notes'), dict) else {}
    changes = []

    def add(cid, section, label, before, after, note='', **extra):
        if after in (None, '', []) or before == after:
            return
        flat_after = json.dumps(after, ensure_ascii=False) if isinstance(after, list) else str(after)
        warnings = []
        nums = new_numbers(flat_after, original)
        if nums:
            warnings.append(f"Check these figures, they are not in your original CV: {', '.join(nums[:5])}")
        changes.append({'id': cid, 'section': section, 'label': label, 'before': before, 'after': after,
                        'reason': _clean(note, 300), 'warnings': warnings, **extra})

    add('headline', 'headline', 'Headline', _s(cv.get('headline')), _clean(data.get('headline'), 200),
        notes.get('headline'))
    add('summary', 'summary', 'Profile summary', _s(cv.get('summary')), _clean(data.get('summary'), 1500),
        notes.get('summary'))

    exp_notes = notes.get('experience') if isinstance(notes.get('experience'), dict) else {}
    exp = [e for e in (cv.get('experience_structured') or []) if isinstance(e, dict)]
    for item in data.get('experience') or []:
        if not isinstance(item, dict):
            continue
        i = item.get('i')
        if not isinstance(i, int) or not 0 <= i < len(exp):
            continue
        bullets = [_clean(b, 300) for b in (item.get('bullets') or []) if _clean(b, 300)][:MAX_BULLETS]
        if not bullets:
            continue
        e = exp[i]
        label = ' at '.join(x for x in (_s(e.get('role')), _s(e.get('company'))) if x) or f'Role {i + 1}'
        add(f'exp:{i}', 'experience', label, _lines(e.get('bullets')), bullets, exp_notes.get(str(i), ''), index=i)

    proj_notes = notes.get('projects') if isinstance(notes.get('projects'), dict) else {}
    projects = [p for p in (cv.get('projects') or []) if isinstance(p, dict)]
    for item in data.get('projects') or []:
        if not isinstance(item, dict):
            continue
        i = item.get('i')
        if not isinstance(i, int) or not 0 <= i < len(projects):
            continue
        add(f'proj:{i}', 'projects', _s(projects[i].get('name')) or f'Project {i + 1}',
            _s(projects[i].get('description')), _clean(item.get('description'), 1200),
            proj_notes.get(str(i), ''), index=i)

    groups, unverified = [], []
    for g in data.get('skills') or []:
        if not isinstance(g, dict):
            continue
        raw = g.get('items')
        items = raw if isinstance(raw, list) else _items(raw)
        clean = []
        for it in items:
            it = _clean(it, 60)
            if it and it.lower() not in (c.lower() for c in clean):
                clean.append(it)
                if not evidenced(it, original):
                    unverified.append(it)
        if clean:
            groups.append({'category': _clean(g.get('category'), 60), 'items': ', '.join(clean[:20])})
    before_skills = [{'category': _s(g.get('category')), 'items': _s(g.get('items'))}
                     for g in (cv.get('skills_structured') or []) if isinstance(g, dict) and _s(g.get('items'))]
    if not before_skills and _s(cv.get('skills')):
        before_skills = [{'category': '', 'items': ', '.join(_items(cv.get('skills')))}]
    if groups:
        add('skills', 'skills', 'Skills', before_skills, groups[:8], notes.get('skills'),
            unverified=list(dict.fromkeys(unverified)))

    have = present_sections(cv)
    order = [k for k in dict.fromkeys(data.get('section_order') or []) if k in have]
    if order:
        order += [k for k in have if k not in order]
        design = cv.get('design') if isinstance(cv.get('design'), dict) else {}
        current = [k for k in (design.get('section_order') or []) if k in have]
        add('order', 'order', 'Section order', current or have, order, notes.get('section_order'))

    gaps = []
    for g in data.get('gaps') or []:
        if isinstance(g, dict) and _s(g.get('requirement')):
            gaps.append({'requirement': _clean(g.get('requirement'), 200), 'advice': _clean(g.get('advice'), 400)})
    return {'changes': changes, 'gaps': gaps[:10]}
