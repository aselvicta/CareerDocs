"""
Get the text of a job advert from a link, pasted text or a file, then pull out
what tailoring needs (title, company, must-have requirements, ATS keywords).

Links: we fetch the page ourselves. Most job boards embed a schema.org
JobPosting in JSON-LD, which is the cleanest source; otherwise we strip the
page down to readable text. Only public http(s) hosts are fetched (no private,
loopback or link-local addresses), redirects are checked hop by hop, and the
download is capped.

Images are read in the browser (OCR) and arrive here as text.
"""
import html
import ipaddress
import json
import logging
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import requests

from .cv_import import _docx_text, _pdf_text, ImportError_
from .deepseek import call_deepseek_json, _strip_dashes

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_PAGE_BYTES = 3 * 1024 * 1024
MAX_TEXT = 15_000
MIN_TEXT = 120
FETCH_TIMEOUT = 15
MAX_REDIRECTS = 4
# A normal browser user agent: many job boards refuse obvious bots for public adverts.
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/130.0 Safari/537.36')
SIGN_IN_HOSTS = ('linkedin.com', 'glassdoor.', 'indeed.')


class AdvertError(Exception):
    """User-facing problem getting the advert."""


# ---------------------------------------------------------------- text tidy
def tidy(text: str) -> str:
    text = html.unescape(text or '')
    text = text.replace('\r', '')
    text = re.sub(r'[ \t ​]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def html_to_text(markup: str) -> str:
    p = _TextExtractor()
    try:
        p.feed(markup or '')
        p.close()
    except Exception:  # noqa: BLE001  (broken HTML: keep what we got)
        pass
    return tidy(''.join(p.out))


_SKIP = {'script', 'style', 'noscript', 'svg', 'nav', 'footer', 'header', 'form', 'button',
         'iframe', 'select', 'option', 'template', 'aside'}
_BLOCK = {'p', 'div', 'section', 'article', 'br', 'li', 'ul', 'ol', 'tr', 'h1', 'h2', 'h3', 'h4',
          'h5', 'h6', 'dt', 'dd', 'table', 'main', 'blockquote', 'pre'}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag == 'li':
            self.out.append('\n- ')
        elif tag in _BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.out.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


class _PageParser(HTMLParser):
    """Collects JSON-LD blocks, the <title> and meta descriptions."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ld, self.meta, self.title = [], {}, ''
        self._in_ld = self._in_title = False
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script' and (a.get('type') or '').lower() == 'application/ld+json':
            self._in_ld, self._buf = True, []
        elif tag == 'title':
            self._in_title = True
        elif tag == 'meta':
            key = (a.get('property') or a.get('name') or '').lower()
            if key in ('og:title', 'og:description', 'description', 'og:site_name') and a.get('content'):
                self.meta[key] = a['content']

    def handle_endtag(self, tag):
        if tag == 'script' and self._in_ld:
            self.ld.append(''.join(self._buf))
            self._in_ld = False
        elif tag == 'title':
            self._in_title = False

    def handle_data(self, data):
        if self._in_ld:
            self._buf.append(data)
        elif self._in_title:
            self.title += data


# ---------------------------------------------------------------- JSON-LD JobPosting
def _walk(node):
    if isinstance(node, list):
        for n in node:
            yield from _walk(n)
    elif isinstance(node, dict):
        yield node
        for key in ('@graph', 'mainEntity', 'itemListElement'):
            if key in node:
                yield from _walk(node[key])


def _is_job(node):
    t = node.get('@type')
    types = t if isinstance(t, list) else [t]
    return any(str(x).lower() == 'jobposting' for x in types)


def _name(v):
    if isinstance(v, dict):
        return str(v.get('name') or '')
    if isinstance(v, list):
        return ', '.join(filter(None, (_name(x) for x in v)))
    return str(v or '')


def _place(loc):
    if isinstance(loc, list):
        return '; '.join(filter(None, (_place(x) for x in loc)))
    if not isinstance(loc, dict):
        return str(loc or '')
    addr = loc.get('address') if isinstance(loc.get('address'), dict) else {}
    parts = [addr.get('addressLocality'), addr.get('addressRegion'), _name(addr.get('addressCountry'))]
    return ', '.join(str(p) for p in parts if p) or _name(loc)


def jobposting_text(ld_blocks):
    for raw in ld_blocks:
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        for node in _walk(data):
            if not _is_job(node):
                continue
            lines = []
            if node.get('title'):
                lines.append(f"Job title: {html_to_text(str(node['title']))}")
            if node.get('hiringOrganization'):
                lines.append(f"Company: {_name(node['hiringOrganization'])}")
            loc = _place(node.get('jobLocation'))
            if node.get('jobLocationType') == 'TELECOMMUTE':
                loc = (loc + ' (remote)').strip()
            if loc:
                lines.append(f'Location: {loc}')
            if node.get('employmentType'):
                et = node['employmentType']
                lines.append(f"Employment type: {', '.join(et) if isinstance(et, list) else et}")
            if node.get('validThrough'):
                lines.append(f"Closing date: {str(node['validThrough'])[:10]}")
            lines.append('')
            for key, label in (('description', ''), ('responsibilities', 'Responsibilities'),
                               ('qualifications', 'Qualifications'), ('skills', 'Skills'),
                               ('experienceRequirements', 'Experience'),
                               ('educationRequirements', 'Education')):
                val = node.get(key)
                if isinstance(val, dict):
                    val = val.get('description') or _name(val)
                if isinstance(val, list):
                    val = '\n'.join(_name(v) if isinstance(v, dict) else str(v) for v in val)
                if val:
                    body = html_to_text(str(val))
                    lines.append(f'{label}:\n{body}' if label else body)
            text = tidy('\n'.join(lines))
            if len(text) >= MIN_TEXT:
                return text
    return ''


# ---------------------------------------------------------------- fetching links
def _check_host(url):
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise AdvertError('Use a full link that starts with http:// or https://')
    if parsed.username or parsed.password:
        raise AdvertError('Links with a user name or password are not supported.')
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    if port not in (80, 443, 8080, 8443):
        raise AdvertError('That link uses an unusual port. Paste the advert text instead.')
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise AdvertError('We could not find that website. Check the link.') from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split('%')[0])
        if not ip.is_global or ip.is_multicast:
            raise AdvertError('That link points to a private address and cannot be opened.')


def fetch_url(url: str) -> dict:
    """Returns {'text', 'title', 'source'}; raises AdvertError."""
    url = (url or '').strip()
    if not re.match(r'^https?://', url, re.I):
        url = 'https://' + url
    session = requests.Session()
    session.trust_env = False  # never route through an environment proxy
    headers = {'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8',
               'Accept-Language': 'en;q=0.9'}
    resp = None
    for _ in range(MAX_REDIRECTS + 1):
        _check_host(url)
        try:
            resp = session.get(url, headers=headers, timeout=FETCH_TIMEOUT, stream=True, allow_redirects=False)
        except requests.RequestException as exc:
            raise AdvertError('That page did not load. Check the link, or paste the advert text instead.') from exc
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get('Location')
            resp.close()
            if not loc:
                break
            url = urljoin(url, loc)
            continue
        break
    else:
        raise AdvertError('That link redirects too many times. Paste the advert text instead.')

    host = (urlparse(url).hostname or '').lower()
    behind_login = any(h in host for h in SIGN_IN_HOSTS)
    if resp.status_code in (401, 403, 429, 999) or resp.status_code >= 400:
        resp.close()
        hint = ' This site hides adverts from apps that are not signed in.' if behind_login or resp.status_code in (401, 403, 999) else ''
        raise AdvertError(f'The job site refused the request ({resp.status_code}).{hint} '
                          'Paste the advert text, or upload a screenshot or PDF of it.')

    body = b''
    for chunk in resp.iter_content(64 * 1024):
        body += chunk
        if len(body) > MAX_PAGE_BYTES:
            break
    resp.close()

    ctype = (resp.headers.get('Content-Type') or '').lower()
    if 'pdf' in ctype or body[:5] == b'%PDF-':
        return {'text': _clip(_read_pdf(body)), 'title': '', 'source': url}
    if 'html' not in ctype and 'text' not in ctype and not body.lstrip()[:1] == b'<':
        raise AdvertError('That link is not a web page or PDF. Download the advert and upload it instead.')

    markup = body.decode(resp.encoding or 'utf-8', errors='replace')
    page = _PageParser()
    try:
        page.feed(markup)
    except Exception:  # noqa: BLE001
        pass
    text = jobposting_text(page.ld)
    if not text:
        text = html_to_text(_main_html(markup))
        lead = page.meta.get('og:title') or tidy(page.title)
        if lead and lead not in text[:400]:
            text = f'{lead}\n\n{text}'
    if len(text) < MIN_TEXT:
        hint = ' This site needs you to sign in to see adverts.' if behind_login else ''
        raise AdvertError(f'We could not find the advert on that page.{hint} '
                          'Paste the advert text, or upload a screenshot or PDF of it.')
    return {'text': _clip(text), 'title': tidy(page.meta.get('og:title') or page.title), 'source': url}


def _main_html(markup):
    """Prefer <main> or <article> when the page has one: it skips menus and cookie banners."""
    for tag in ('main', 'article'):
        m = re.search(rf'<{tag}\b[^>]*>(.*)</{tag}>', markup, re.S | re.I)
        if m and len(m.group(1)) > 500:
            return m.group(1)
    m = re.search(r'<body\b[^>]*>(.*)</body>', markup, re.S | re.I)
    return m.group(1) if m else markup


def _clip(text):
    text = tidy(text)
    return text[:MAX_TEXT]


def _read_pdf(data):
    try:
        text = _pdf_text(data)
    except ImportError_ as exc:
        raise AdvertError(str(exc)) from exc
    if len(tidy(text)) < MIN_TEXT:
        raise AdvertError('That PDF has no readable text (it may be a scan). Upload a screenshot of it instead, '
                          'we can read text in images.')
    return text


# ---------------------------------------------------------------- files
def read_file(upload) -> str:
    name = (getattr(upload, 'name', '') or '').lower()
    if upload.size > MAX_FILE_BYTES:
        raise AdvertError('That file is over 8 MB. Upload a smaller copy, or paste the text.')
    data = upload.read()
    if name.endswith('.pdf') or data[:5] == b'%PDF-':
        text = _read_pdf(data)
    elif name.endswith('.docx') or data[:2] == b'PK':
        try:
            text = _docx_text(data)
        except ImportError_ as exc:
            raise AdvertError(str(exc)) from exc
    elif name.endswith(('.txt', '.md')):
        text = data.decode('utf-8', errors='replace')
    elif name.endswith(('.html', '.htm')):
        text = html_to_text(data.decode('utf-8', errors='replace'))
    elif name.endswith('.doc'):
        raise AdvertError('Old .doc files are not supported. Save it as .docx or PDF first.')
    elif re.search(r'\.(png|jpe?g|webp|gif|bmp|heic)$', name):
        raise AdvertError('Images are read in your browser. Refresh the page and try again.')
    else:
        raise AdvertError('Upload a PDF, Word (.docx), text file or an image of the advert.')
    text = _clip(text)
    if len(text) < MIN_TEXT:
        raise AdvertError('We could not find enough text in that file. Paste the advert instead.')
    return text


# ---------------------------------------------------------------- understanding the advert
ANALYZE_PROMPT = """You read job adverts for a CV tailoring tool. Return ONLY a JSON object:
{
 "job_title": str, "company": str, "location": str,
 "seniority": "entry" | "junior" | "mid" | "senior" | "lead" | "executive" | "",
 "summary": str (one sentence: what the role is for),
 "responsibilities": [str] (up to 8, short),
 "must_have": [str] (hard requirements: skills, tools, qualifications, years of experience, licences; up to 12),
 "nice_to_have": [str] (up to 8),
 "keywords": [str] (12 to 25 terms an applicant tracking system will scan for: tools, technologies,
    methods, certifications, domain terms and core skills, copied EXACTLY as the advert spells them,
    each 1 to 4 words, no soft filler like "team player" unless the advert stresses it),
 "soft_skills": [str] (up to 6),
 "language_variant": "UK" | "US" | ""
}
Use only what the advert says. Ignore cookie notices, menus, other job listings and company boilerplate.
If the text is not a job advert, return {"error": "not_a_job"}."""


def _str_list(v, limit, length=120):
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        s = _strip_dashes(str(x or '').strip())[:length]
        if s and s.lower() not in (o.lower() for o in out):
            out.append(s)
    return out[:limit]


def analyze(text: str) -> dict:
    data = call_deepseek_json(ANALYZE_PROMPT, text[:MAX_TEXT], max_tokens=1500, temperature=0.1, timeout=90)
    if data.get('error') == 'not_a_job':
        raise AdvertError('That does not look like a job advert. Check you copied the whole advert.')
    return {
        'job_title': str(data.get('job_title') or '')[:200],
        'company': str(data.get('company') or '')[:200],
        'location': str(data.get('location') or '')[:200],
        'seniority': str(data.get('seniority') or '')[:20],
        'summary': _strip_dashes(str(data.get('summary') or ''))[:400],
        'responsibilities': _str_list(data.get('responsibilities'), 8, 200),
        'must_have': _str_list(data.get('must_have'), 12, 200),
        'nice_to_have': _str_list(data.get('nice_to_have'), 8, 200),
        'keywords': _str_list(data.get('keywords'), 25, 60),
        'soft_skills': _str_list(data.get('soft_skills'), 6, 60),
        'language_variant': data.get('language_variant') if data.get('language_variant') in ('UK', 'US') else '',
    }
