"""
Edit a CV or letter from a plain-language instruction ("make my summary shorter",
"move Python to the top of my skills", "make it sound more confident").

The model returns only the fields it changed. Everything it sends back is checked
against a whitelist and the expected shape, so it cannot touch ids, photos or
anything else. Nothing is saved here: the editor applies the change to the open
document, the user sees it in the live preview and can undo it, then saves.

Numbers that were not in the document before are flagged, unless the user typed
them in the instruction, because invented metrics are the most damaging mistake.
"""
import json
import re

from ..catalog import TEMPLATE_IDS
from .deepseek import call_deepseek_json, _strip_dashes
from .tailor import new_numbers

MAX_INSTRUCTION = 1000

# field -> allowed keys of each entry (None for plain text fields)
CV_LISTS = {
    'experience_structured': ('role', 'company', 'location', 'start_date', 'end_date', 'current', 'bullets'),
    'education_structured': ('degree', 'institution', 'location', 'start_date', 'end_date', 'honors'),
    'skills_structured': ('category', 'items'),
    'projects': ('name', 'description', 'tech', 'url'),
    'certifications': ('name', 'issuer', 'date', 'url'),
    'languages': ('language', 'proficiency'),
    'awards': ('name', 'issuer', 'date', 'description'),
    'references': ('name', 'title', 'company', 'email', 'phone'),
    'links': ('label', 'url'),
}
CV_TEXT = {'headline': 200, 'full_name': 200, 'email': 254, 'phone': 50, 'location': 200, 'summary': 3000}
LETTER_TEXT = {'body': 8000, 'recipient_name': 200, 'recipient_title': 200, 'company': 200,
               'sender_headline': 200, 'sender_location': 200, 'title': 200}
SECTIONS = ('summary', 'experience', 'education', 'skills', 'projects', 'certifications',
            'languages', 'awards', 'references')

LABELS = {
    'headline': 'Headline', 'full_name': 'Name', 'email': 'Email', 'phone': 'Phone', 'location': 'Location',
    'summary': 'Profile', 'experience_structured': 'Experience', 'education_structured': 'Education',
    'skills_structured': 'Skills', 'projects': 'Projects', 'certifications': 'Certifications',
    'languages': 'Languages', 'awards': 'Awards', 'references': 'References', 'links': 'Links',
    'template': 'Template', 'accent': 'Colour', 'section_order': 'Section order',
    'body': 'Letter', 'recipient_name': 'Recipient', 'recipient_title': 'Recipient title', 'company': 'Company',
    'sender_headline': 'Your headline', 'sender_location': 'Your location', 'title': 'Title',
}

COMMON_RULES = """
HONESTY RULES (never break them):
- Do exactly what the user asks and nothing more. Leave every other field out of "changes".
- Never invent employers, job titles, dates, degrees, tools, skills, achievements or numbers. You may
  rephrase, shorten, reorder, split, merge, regroup and fix grammar. New facts may only come from the
  user's instruction itself.
- If the request needs facts you do not have (e.g. "add a metric to every bullet"), make the best honest
  edit you can and say in "note" what the user should fill in. If the request is unrelated to the
  document or impossible, return "changes": {} and explain in "note".
- Plain text only: no markdown, no asterisks. Bullet lists are one bullet per line, no bullet symbols.
"""

CV_PROMPT = """You edit a candidate's CV exactly as they ask. You get JSON with "instruction" and "cv".

Return ONLY this JSON object:
{
 "changes": { <only the fields you changed, each with its COMPLETE new value> },
 "summary": str,   (one short sentence, what you changed, addressed to the user: "Shortened your profile to 3 sentences.")
 "note": str       (optional: anything the user must check or fill in, else "")
}

Fields you may return in "changes", with the same shape as in "cv":
 headline, full_name, email, phone, location, summary (strings);
 experience_structured, education_structured, skills_structured, projects, certifications, languages,
 awards, references, links (complete lists of objects: return the WHOLE list, every entry, in the order
 you want, keeping unchanged entries exactly as they were);
 template (one of the ids in "templates"), accent (a #rrggbb colour), section_order (list from: """ + ', '.join(SECTIONS) + """).
""" + COMMON_RULES + """
- Experience "bullets" is one string with one achievement per line. Strong bullets start with an action
  verb and keep every number exactly as written.
- Skills "items" is one comma separated string.
"""

LETTER_PROMPT = """You edit a letter exactly as the writer asks. You get JSON with "instruction" and "letter".

Return ONLY this JSON object:
{
 "changes": { <only the fields you changed, each with its complete new value> },
 "summary": str,   (one short sentence, what you changed, addressed to the user)
 "note": str       (optional: anything the user must check or fill in, else "")
}

Fields you may return in "changes": body, recipient_name, recipient_title, company, sender_headline,
sender_location, title (all strings). "body" is the letter text between the greeting and the sign off,
paragraphs separated by a blank line, no greeting line and no signature.
""" + COMMON_RULES


class EditError(Exception):
    pass


def _s(v, limit):
    s = _strip_dashes(str(v if v is not None else '').strip())
    s = re.sub(r'\*\*?([^*\n]+)\*\*?', r'\1', s)
    return s[:limit]


def _clean_list(value, keys):
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:40]:
        if not isinstance(item, dict):
            continue
        entry = {}
        for k in keys:
            if k == 'current':
                entry[k] = bool(item.get(k))
            elif k == 'bullets':
                raw = item.get(k)
                if isinstance(raw, list):
                    raw = '\n'.join(str(x) for x in raw)
                lines = [re.sub(r'^\s*(?:[-*•·▪]|\d+[.)])\s+', '', l).strip() for l in str(raw or '').split('\n')]
                entry[k] = _s('\n'.join(l for l in lines if l), 4000)
            elif k == 'items' and isinstance(item.get(k), list):
                entry[k] = _s(', '.join(str(x) for x in item[k]), 1000)
            else:
                entry[k] = _s(item.get(k), 2000 if k in ('description', 'honors') else 300)
        if any(v for v in entry.values() if v is not True and v is not False):
            out.append(entry)
    return out


def _doc_text(doc):
    return json.dumps(doc, ensure_ascii=False)


def clean_cv_changes(raw, current):
    changes = {}
    for field, limit in CV_TEXT.items():
        if field in raw:
            changes[field] = _s(raw[field], limit)
    for field, keys in CV_LISTS.items():
        if field in raw:
            value = _clean_list(raw[field], keys)
            if value is not None:
                changes[field] = value
    design = {}
    if raw.get('template') in TEMPLATE_IDS:
        changes['template'] = raw['template']
    if isinstance(raw.get('accent'), str) and re.fullmatch(r'#[0-9a-fA-F]{6}', raw['accent'].strip()):
        design['accent'] = raw['accent'].strip().lower()
    order = raw.get('section_order')
    if isinstance(order, list):
        order = [s for s in dict.fromkeys(str(x).lower() for x in order) if s in SECTIONS]
        if order:
            design['section_order'] = order + [s for s in SECTIONS if s not in order]
    if design:
        changes['design'] = {**(current.get('design') or {}), **design}
    # Drop "changes" that are identical to what is there.
    return {k: v for k, v in changes.items() if current.get(k) != v}


def clean_letter_changes(raw, current):
    changes = {f: _s(raw[f], limit) for f, limit in LETTER_TEXT.items() if f in raw}
    return {k: v for k, v in changes.items() if (current.get(k) or '') != v}


def _labels(changes):
    out = []
    for k, v in changes.items():
        if k == 'design':
            out += [LABELS[d] for d in ('accent', 'section_order') if d in v]
        else:
            out.append(LABELS.get(k, k))
    return list(dict.fromkeys(out))


def edit(kind: str, doc: dict, instruction: str) -> dict:
    """Returns {changes, summary, note, changed: [labels], new_numbers: []}. Raises EditError / AIUnavailable."""
    instruction = (instruction or '').strip()[:MAX_INSTRUCTION]
    if len(instruction) < 3:
        raise EditError('Say what you would like to change.')
    if not isinstance(doc, dict):
        raise EditError('Nothing to edit yet.')
    if kind == 'letter':
        current = {k: doc.get(k) or '' for k in LETTER_TEXT}
        current['letter_type'] = doc.get('letter_type') or ''
        prompt, payload = LETTER_PROMPT, {'instruction': instruction, 'letter': current}
    else:
        current = {k: doc.get(k) or '' for k in CV_TEXT}
        current.update({k: doc.get(k) if isinstance(doc.get(k), list) else [] for k in CV_LISTS})
        current['template'] = doc.get('template') or ''
        current['design'] = doc.get('design') if isinstance(doc.get('design'), dict) else {}
        prompt = CV_PROMPT
        payload = {'instruction': instruction, 'templates': TEMPLATE_IDS,
                   'cv': {**{k: v for k, v in current.items() if k != 'design'},
                          'accent': current['design'].get('accent', ''),
                          'section_order': current['design'].get('section_order', [])}}

    data = call_deepseek_json(prompt, json.dumps(payload, ensure_ascii=False), max_tokens=5000, temperature=0.3)
    raw = data.get('changes') if isinstance(data.get('changes'), dict) else {}
    changes = clean_letter_changes(raw, current) if kind == 'letter' else clean_cv_changes(raw, current)

    known = _doc_text(current) + ' ' + instruction
    added = new_numbers(_doc_text({k: v for k, v in changes.items() if k != 'design'}), known)
    note = _s(data.get('note'), 600)
    summary = _s(data.get('summary'), 300) or ('Done.' if changes else '')
    if not changes and not note:
        note = 'No change was needed for that request. Try saying which section to change.'
    return {'changes': changes, 'summary': summary, 'note': note, 'changed': _labels(changes), 'new_numbers': added}
