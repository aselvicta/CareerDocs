"""
Export a CV in the user's own Word design.

We keep the .docx they uploaded plus a snapshot of the CV fields we read from
it. On export we compare the snapshot with the CV's current fields and, for
each part that changed, find the paragraphs that hold the old text in their
file and put the new text there. Fonts, sizes, colours, bullets, tables,
columns and spacing all stay theirs: we only change words.

What cannot be done faithfully is reported instead of guessed: a role added
in CareerDocs has no place in their layout, and section order is part of
their design.
"""
import copy
import io
import re
from difflib import SequenceMatcher

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

SNAPSHOT_KEYS = ('full_name', 'headline', 'email', 'phone', 'location', 'summary',
                 'experience_structured', 'education_structured', 'skills_structured', 'projects')
BULLET_PREFIX = re.compile('^\\s*(?:[•●▪◦■‣⁃\\-*–·>➢✔]|\\d+[.)])\\s*')
MATCH = 0.78  # similarity needed to call a paragraph "the same text"


def snapshot(cv_data: dict) -> dict:
    return {k: copy.deepcopy(cv_data.get(k)) for k in SNAPSHOT_KEYS}


def _norm(s):
    return re.sub(r'[^a-z0-9]+', '', str(s or '').lower())


def _s(v):
    return str(v or '').strip()


def _lines(text):
    return [BULLET_PREFIX.sub('', l).strip() for l in str(text or '').split('\n') if BULLET_PREFIX.sub('', l).strip()]


def _sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    m = SequenceMatcher(None, a, b, autojunk=False)
    if m.real_quick_ratio() < MATCH or m.quick_ratio() < MATCH:
        return 0.0
    return m.ratio()


class _Doc:
    """All editable paragraphs in reading order: body (incl. tables and text boxes), then headers and footers."""

    def __init__(self, data: bytes):
        self.doc = Document(io.BytesIO(data))
        els = [p for p in self.doc.element.body.iter(qn('w:p')) if not _in_fallback(p)]
        for section in self.doc.sections:
            for part in (section.header, section.footer, section.first_page_header, section.first_page_footer):
                try:
                    if part.is_linked_to_previous and part is not section.header:
                        continue
                    els += [p for p in part._element.iter(qn('w:p')) if not _in_fallback(p)]
                except Exception:  # noqa: BLE001  (missing header parts)
                    continue
        seen, self.paras = set(), []
        for el in els:
            if id(el) not in seen:
                seen.add(id(el))
                self.paras.append(Paragraph(el, None))
        self.used = set()

    def text(self, i):
        return self.paras[i].text

    def find(self, old, after=-1, allow_used=False):
        """Index of the paragraph that best matches `old`, preferring ones after `after`."""
        target = _norm(old)
        if len(target) < 3:
            return None
        best, best_score = None, 0.0
        for i, p in enumerate(self.paras):
            if i in self.used and not allow_used:
                continue
            have = _norm(p.text)
            if not have:
                continue
            score = _sim(target, have)
            if score < MATCH and len(target) > 25 and target in have and len(target) / len(have) > 0.6:
                score = MATCH  # paragraph = label + text, e.g. "Profile: ..."
            if score >= MATCH:
                score += 0.05 if i > after else 0  # keep document order when texts repeat
                if score > best_score:
                    best, best_score = i, score
        return best

    def find_block(self, old):
        """Indexes of 1 to 4 consecutive paragraphs that together hold `old` (wrapped summaries)."""
        one = self.find(old)
        if one is not None:
            return [one]
        target = _norm(old)
        if len(target) < 20:
            return None
        n = len(self.paras)
        for size in (2, 3, 4):
            for i in range(n - size + 1):
                idx = [j for j in range(i, i + size)]
                if any(j in self.used for j in idx) or any(not _norm(self.text(j)) for j in idx):
                    continue
                if _sim(target, ''.join(_norm(self.text(j)) for j in idx)) >= MATCH:
                    return idx
        return None

    def save(self):
        out = io.BytesIO()
        self.doc.save(out)
        return out.getvalue()


def _in_fallback(el):
    return any(a.tag.endswith('}Fallback') for a in el.iterancestors())


def set_text(p: Paragraph, new: str):
    """Replace a paragraph's words, keeping its style, bullet and the formatting of its first word."""
    full = p.text
    m = BULLET_PREFIX.match(full)
    keep = len(m.group(0)) if m else 0  # a typed bullet ("• ") stays; Word list numbering lives in pPr anyway
    children = [c for c in p._p if c.tag in (qn('w:r'), qn('w:hyperlink'))]
    pos, target, cut = 0, None, 0
    for c in children:
        t = ''.join(x.text or '' for x in c.iter(qn('w:t')))
        if c.tag == qn('w:r') and t and pos + len(t) > keep:
            target, cut = c, max(0, keep - pos)
            break
        pos += len(t)
    if target is None:
        run = p.add_run(new)
        return run
    ts = list(target.iter(qn('w:t')))
    head = ''.join(x.text or '' for x in ts)[:cut]
    ts[0].text = head + new
    ts[0].set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    for x in ts[1:]:
        x.text = ''
    after = False
    for c in list(p._p):
        if c is target:
            after = True
            continue
        if not after:
            continue
        if c.tag in (qn('w:r'), qn('w:hyperlink')):
            for x in c.iter(qn('w:t')):
                x.text = ''
            for tag in ('w:tab', 'w:br', 'w:cr'):
                for x in list(c.iter(qn(tag))):
                    x.getparent().remove(x)


def replace_inline(p: Paragraph, old: str, new: str) -> bool:
    """Swap a short value inside a paragraph (name, email, job title) without touching the rest."""
    for r in p._p.iter(qn('w:t')):
        if r.text and old in r.text:
            r.text = r.text.replace(old, new, 1)
            return True
    if old in p.text:
        if _s(p.text) == old:
            set_text(p, new)
            return True
    return False


def _remove(p: Paragraph):
    el = p._p
    parent = el.getparent()
    # A table cell must keep at least one paragraph.
    if parent.tag == qn('w:tc') and len(parent.findall(qn('w:p'))) <= 1:
        for t in el.iter(qn('w:t')):
            t.text = ''
        return
    parent.remove(el)


def _clone_after(p: Paragraph) -> Paragraph:
    el = copy.deepcopy(p._p)
    p._p.addnext(el)
    return Paragraph(el, None)


def fill_slots(doc: _Doc, slots: list, texts: list):
    """Write `texts` into the paragraphs at `slots`, cloning the last one or removing extras."""
    paras = [doc.paras[i] for i in slots]
    last = paras[-1]
    for k, text in enumerate(texts):
        if k < len(paras):
            set_text(paras[k], text)
        else:
            last = _clone_after(last)
            set_text(last, text)
    for extra in paras[len(texts):]:
        _remove(extra)
    doc.used.update(slots)


def _entry_key(e, a, b):
    return (_norm(e.get(a)), _norm(e.get(b)))


def _pair_entries(old_list, new_list, a, b):
    """Match snapshot entries to current ones by (title, organisation), else by position."""
    old_list = [e for e in (old_list or []) if isinstance(e, dict)]
    new_list = [e for e in (new_list or []) if isinstance(e, dict)]
    pairs, taken = [], set()
    for i, o in enumerate(old_list):
        j = next((j for j, n in enumerate(new_list) if j not in taken and _entry_key(n, a, b) == _entry_key(o, a, b)), None)
        if j is None and i < len(new_list) and i not in taken and (_norm(new_list[i].get(a)) == _norm(o.get(a))
                                                                   or _norm(new_list[i].get(b)) == _norm(o.get(b))):
            j = i
        if j is not None:
            taken.add(j)
        pairs.append((o, new_list[j] if j is not None else None))
    added = [n for j, n in enumerate(new_list) if j not in taken]
    return pairs, added


def render(data: bytes, snap: dict, cv: dict, section_order_changed=False):
    """Returns (docx bytes, report) where report = {'applied': [...], 'skipped': [{'label', 'reason'}]}."""
    doc = _Doc(data)
    applied, skipped = [], []

    def skip(label, reason):
        skipped.append({'label': label, 'reason': reason})

    # Short values: replaced where they appear.
    for key, label in (('full_name', 'Name'), ('headline', 'Headline'), ('email', 'Email'),
                       ('phone', 'Phone'), ('location', 'Location')):
        old, new = _s(snap.get(key)), _s(cv.get(key))
        if old == new or not new:
            continue
        if not old:
            skip(label, 'Your file has no place for it, so it was left out of the Word version.')
            continue
        done = False
        for i, p in enumerate(doc.paras):
            if old in p.text and replace_inline(p, old, new):
                done = True
                break
        if not done:
            i = doc.find(old)
            if i is not None:
                set_text(doc.paras[i], new)
                done = True
        (applied.append(label) if done else skip(label, 'Could not find it in your file.'))

    # Summary
    old, new = _s(snap.get('summary')), _s(cv.get('summary'))
    if old != new and new:
        block = doc.find_block(old) if old else None
        if block:
            fill_slots(doc, block, [new])
            applied.append('Profile summary')
        else:
            skip('Profile summary', 'Could not find your original summary in the file.' if old else
                 'Your file has no summary section to put it in.')

    # Experience bullets (and role title or employer edits)
    pairs, added = _pair_entries(snap.get('experience_structured'), cv.get('experience_structured'), 'role', 'company')
    for o, n in pairs:
        label = ' at '.join(x for x in (_s(o.get('role')), _s(o.get('company'))) if x) or 'A role'
        if n is None:
            skip(label, 'You removed this role. Delete it in Word if you want it gone.')
            continue
        for k in ('role', 'company', 'location'):
            if _s(o.get(k)) and _s(n.get(k)) and _s(o.get(k)) != _s(n.get(k)):
                for p in doc.paras:
                    if replace_inline(p, _s(o.get(k)), _s(n.get(k))):
                        break
        ob, nb = _lines(o.get('bullets')), _lines(n.get('bullets'))
        if ob == nb or not nb:
            continue
        slots, prev = [], -1
        for b in ob:
            i = doc.find(b, after=prev)
            if i is not None and i not in slots:
                slots.append(i)
                prev = i
        if not slots:
            skip(label, 'Could not find these bullet points in your file.')
            continue
        slots.sort()
        fill_slots(doc, slots, nb)
        applied.append(label)
    for n in added:
        label = ' at '.join(x for x in (_s(n.get('role')), _s(n.get('company'))) if x) or 'A new role'
        skip(label, 'Added in CareerDocs, so your file has no place for it. Download a CareerDocs template to include it.')

    # Education details (honours, grade)
    pairs, _ = _pair_entries(snap.get('education_structured'), cv.get('education_structured'), 'degree', 'institution')
    for o, n in pairs:
        if n and _s(o.get('honors')) != _s(n.get('honors')) and _s(n.get('honors')):
            i = doc.find(_s(o.get('honors'))) if _s(o.get('honors')) else None
            label = _s(o.get('degree')) or 'Education'
            if i is not None:
                fill_slots(doc, [i], [_s(n.get('honors'))])
                applied.append(label)
            else:
                skip(label, 'Could not find those details in your file.')

    # Projects
    pairs, added = _pair_entries(snap.get('projects'), cv.get('projects'), 'name', 'tech')
    for o, n in pairs:
        if not n:
            continue
        old, new = _s(o.get('description')), _s(n.get('description'))
        if old == new or not new:
            continue
        label = _s(o.get('name')) or 'A project'
        block = doc.find_block(old) if old else None
        if block:
            fill_slots(doc, block, [new])
            applied.append(label)
        else:
            skip(label, 'Could not find this project description in your file.')
    for n in added:
        skip(_s(n.get('name')) or 'A new project', 'Added in CareerDocs, so your file has no place for it.')

    _skills(doc, snap.get('skills_structured') or [], cv.get('skills_structured') or [], applied, skip)

    if section_order_changed:
        skip('Section order', 'Your Word file keeps its own section order.')
    return doc.save(), {'applied': applied, 'skipped': skipped}


def _skills(doc, old_groups, new_groups, applied, skip):
    def items(g):
        return [x.strip() for x in re.split(r'[,;\n]', str(g.get('items') or '')) if x.strip()]

    old_groups = [g for g in old_groups if isinstance(g, dict) and items(g)]
    new_groups = [g for g in new_groups if isinstance(g, dict) and items(g)]
    if [(_s(g.get('category')), items(g)) for g in old_groups] == [(_s(g.get('category')), items(g)) for g in new_groups]:
        return
    if not new_groups:
        return
    # 1) One paragraph per group: "Tools: Excel, SQL" or just "Excel, SQL".
    slots, styled = [], []
    for g in old_groups:
        cat, joined = _s(g.get('category')), ', '.join(items(g))
        i = None
        for cand in ([f'{cat}: {joined}'] if cat else []) + [joined]:
            i = doc.find(cand)
            if i is not None:
                break
        if i is not None and i not in slots:
            slots.append(i)
            styled.append(':' in doc.text(i)[:60])
    if slots:
        with_cat = any(styled)
        texts = [f"{_s(g.get('category'))}: {', '.join(items(g))}" if with_cat and _s(g.get('category'))
                 else ', '.join(items(g)) for g in new_groups]
        order = sorted(range(len(slots)), key=lambda k: slots[k])
        fill_slots(doc, [slots[k] for k in order], texts)
        applied.append('Skills')
        return
    # 2) One skill per line (a bullet list of skills).
    wanted = {_norm(x) for g in old_groups for x in items(g)}
    slots = [i for i, p in enumerate(doc.paras) if i not in doc.used and _norm(p.text) in wanted and _norm(p.text)]
    if len(slots) >= 2:
        fill_slots(doc, slots, [x for g in new_groups for x in items(g)])
        applied.append('Skills')
        return
    skip('Skills', 'Could not find your skills list in the file.')
