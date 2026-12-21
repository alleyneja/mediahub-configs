"""Pure checks for the sweep: is there already an audiobook, and is an EPUB really the book
its Calibre entry says it is. Calibre rewrites an EPUB's metadata to match its own labels,
so only the contents count. Both checks err towards reporting. Stdlib only."""
import html
import posixpath
import re
import unicodedata
import zipfile

from prep_epub import DEFAULT_DROP

WORDS_PER_PAGE = 275
MIN_WORDS = 5000
ENGLISH = {'the', 'and', 'of', 'to', 'was', 'that', 'with'}
FOREIGN = {'und', 'der', 'das', 'nicht', 'ist', 'que', 'los', 'una', 'les', 'des', 'est', 'het', 'een', 'che', 'gli'}


def _plain(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]', '', s.replace('&', 'and'))


ALIASES = {'nineteeneightyfour': '1984'}


def _title_parts(title):
    """(main title, main title plus subtitle), both normalised."""
    title = re.sub(r'\s*\((george|eric|unabridged)\)', '', title, flags=re.I).strip()
    title = re.sub(r'^(the|a|an)\s+', '', title, flags=re.I)
    main, full = _plain(re.split(r'[:;(_]', title)[0]), _plain(title)
    return ALIASES.get(main, main), ALIASES.get(full, full)


def norm_title(title):
    return _title_parts(title)[0]


def _first_author(author):
    return re.split(r'\s*(?:&|,|;|\band\b)\s*', author)[0]


def norm_author(author):
    """Surname of the first author: "Tony Robbins" and "Anthony Robbins" are one person here,
    because a title has to match as well."""
    name = re.sub(r'(?i)\b(m\.?d\.?|ph\.?d\.?|jr\.?|sr\.?)(?=\W|$)', ' ', _first_author(author))
    words = [w for w in (_plain(w) for w in re.split(r'[\s.]+', name)) if w]
    return words[-1] if words else ''


def _same_title(a, b):
    (main_a, full_a), (main_b, full_b) = _title_parts(a), _title_parts(b)
    if main_a == main_b:
        return True
    # one side wrote the subtitle without a colon
    return ((full_b.startswith(main_a) and full_a.startswith(full_b) and full_a != main_a)
            or (full_a.startswith(main_b) and full_b.startswith(full_a) and full_b != main_b))


def has_audiobook(title, author, abs_items):
    who = norm_author(author)
    return any(norm_author(a) == who and _same_title(title, t) for t, a in abs_items)


def _documents(path):
    """Spine documents as lists of text lines; the document's <title> counts as a line."""
    with zipfile.ZipFile(path) as z:
        opf = re.search(r'full-path="([^"]+)"', z.read('META-INF/container.xml').decode()).group(1)
        base = posixpath.dirname(opf)
        o = z.read(opf).decode('utf-8', 'replace')
        items = {}
        for tag in re.findall(r'<(?:opf:)?item\b[^>]*>', o):
            iid, href = re.search(r'\bid="([^"]+)"', tag), re.search(r'\bhref="([^"]+)"', tag)
            if iid and href:
                items[iid.group(1)] = href.group(1)
        docs = []
        for ref in re.findall(r'<(?:opf:)?itemref[^>]*idref="([^"]+)"', o):
            if ref not in items:
                continue
            raw = z.read(posixpath.normpath(posixpath.join(base, items[ref].replace('%20', ' ')))).decode('utf-8', 'replace')
            head_title = re.search(r'(?s)<title[^>]*>(.*?)</title>', raw)
            body = re.sub(r'(?s)<head.*?</head>', '', raw)
            body = re.sub(r'<br\s*/?>|</p>|</h\d>|</div>|</li>', '\n', body)
            text = html.unescape(re.sub(r'<[^>]+>', '', body))
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            title = html.unescape(head_title.group(1)).strip() if head_title else ''
            docs.append((title, lines))
    return docs


def _publisher_labels(path):
    """The table of contents' own book title, which Calibre leaves alone."""
    with zipfile.ZipFile(path) as z:
        return [html.unescape(t).strip() for n in z.namelist() if n.endswith('.ncx')
                for t in re.findall(r'(?s)<docTitle>\s*<text>(.*?)</text>', z.read(n).decode('utf-8', 'replace'))]


def _has_title_line(docs, want, labels):
    if any(norm_title(t) == want for t in labels):
        return True
    for head_title, lines in docs:
        # "Title Page, Mastery"
        if norm_title(head_title.split(',', 1)[-1].strip()) == want and ',' in head_title:
            return True
        first = lines[0] if lines else ''
        if any(re.search(p, first, re.I) for p in DEFAULT_DROP):
            continue
        if head_title and norm_title(head_title) == want:
            return True
        for n in (1, 2, 3):
            for i in range(len(lines) - n + 1):
                if norm_title(' '.join(lines[i:i + n])) == want:
                    return True
    return False


def check_text(epub_path, title, author, pages):
    try:
        docs = _documents(epub_path)
    except Exception as e:  # anything unreadable is something to report
        return f'could not read the EPUB ({type(e).__name__})'
    if not _has_title_line(docs[:8], norm_title(title), _publisher_labels(epub_path)):
        return 'its title page does not show this title'
    edges = _plain(' '.join(ln for _, lines in docs[:8] + docs[-3:] for ln in lines))
    if norm_author(author) not in edges:
        return 'the author is not named inside'
    words = [w for _, lines in docs for ln in lines for w in re.findall(r'\w+', ln.lower())]
    english = sum(w in ENGLISH for w in words)
    if english <= 2 * sum(w in FOREIGN for w in words):
        return 'the text does not look like English'
    if len(words) < MIN_WORDS:
        return f'only {len(words)} words'
    if pages and not 0.5 <= len(words) / (pages * WORDS_PER_PAGE) <= 2.0:
        return f'{len(words)} words does not fit a {pages}-page book'
    return None
