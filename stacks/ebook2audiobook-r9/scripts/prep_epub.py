#!/usr/bin/env python3
"""Clean an epub before ebook2audiobook converts it.

    prep_epub.py <in.epub> <out.epub> [--drop REGEX]... [--dropfile REGEX]... [--sub REGEX REPL]... [--verse] [--list]

1. Drops documents nobody wants read aloud, matched on the document's first line of
   text (DEFAULT_DROP below, plus any --drop), and documents with no text at all
   (e2a OCRs image-only pages such as the cover into gibberish). Each drop is removed
   from the zip, manifest, spine and nav.xhtml/toc.ncx: e2a reads EVERY manifest
   document, and one left out of the spine lands at a random spot in the chapter order.
2. Spells out decades: e2a reads "1960s" as "one thousand, nine hundred and sixtys"
   (its year2words() only matches bare 4-digit years). "1960s" -> "nineteen-sixties",
   "'60s"/"’60s" -> "sixties".

3. --verse (poetry epubs, e.g. Wilson's Odyssey): removes margin line-number spans
   (class "right-num", which e2a reads aloud as "ten", "twenty"...) and joins each
   <div class="block"> of one-<p>-per-line verse into a single paragraph, so the voice
   pauses at punctuation instead of at every line break.

--dropfile REGEX drops documents whose file name (href) matches, for sample chapters of the
next book and similar that have no telling first line.

--sub REGEX REPL rewrites the HTML of every kept document (re.S; REPL may use \1). For layouts the
converter splits into text-less stubs: e2a aborts on a document with no sentence, e.g. a lone
"chapter" label (Endurance).

--list prints each document's first line and whether it would be dropped, writes nothing.
Stdlib only. Run with python3 -I.
"""
import html
import posixpath
import re
import sys
import zipfile

DEFAULT_DROP = [r'^Cover$', r'^Contents\b', r'^Table of Contents', r'^Praise\b', r'^Other (Works|Books)',
                r'^Also by\b', r'^Credits$', r'^Copyright\b', r'^About the Publisher', r'^Footnotes$',
                r'^\*',  # one-footnote documents (Calibre splits each into its own file)
                r'^Index$',
                # publisher/legal/promo pages found in the Calibre library (Dec 2026 dry run)
                r'(?i)^(international )?(acclaim|praise) for', r'(?i)^other titles by', r'(?i)^[a-z.\' ]*books? by\b',
                r'(?i)^about the author', r'(?i)^(text )?copyright ©', r'(?i)^this book is a work of fiction',
                r'(?i)^(penguin|berkley)\b', r'(?i)^a .{0,40} press book', r'(?i)^more from\b', r'(?i)^visit\b',
                r'(?i)^(arthur a\. levine books|jeremy p\. tarcher)', r'(?i)^first published in',
                r'(?i)^the complete works of']
TENS = {0: 'hundreds', 1: 'tens', 2: 'twenties', 3: 'thirties', 4: 'forties', 5: 'fifties',
        6: 'sixties', 7: 'seventies', 8: 'eighties', 9: 'nineties'}
CENT = {10: 'ten', 11: 'eleven', 12: 'twelve', 13: 'thirteen', 14: 'fourteen', 15: 'fifteen',
        16: 'sixteen', 17: 'seventeen', 18: 'eighteen', 19: 'nineteen', 20: 'twenty'}


def decades(s):
    def full(m):
        c, d = int(m.group(1)), int(m.group(2))
        if c == 20 and d == 0:
            return 'two-thousands'
        return f'{CENT[c]}-{TENS[d]}'
    s = re.sub(r'\b(1\d|20)(\d)0s\b', full, s)
    return re.sub(r"(?<![\w])['’]([1-9])0s\b", lambda m: TENS[int(m.group(1))], s)


def first_line(raw):
    s = re.sub(r'(?s)<head.*?</head>', '', raw)
    s = re.sub(r'<br\s*/?>|</p>|</h\d>|</div>|</li>', '\n', s)
    s = html.unescape(re.sub(r'<[^>]+>', '', s))
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    return lines[0] if lines else ''


def verse(s):
    s = re.sub(r'\s*<span class="right-num">\s*\d*\s*</span>', '', s)
    def join(m):
        return re.sub(r'</p>\s*<p\b[^>]*>', ' ', m.group(0))
    return re.sub(r'<div class="block">.*?</div>', join, s, flags=re.S)



def unwrap_ncx(s, drop):
    """Remove NCX entries for dropped documents that CONTAIN other entries (e.g. a "Part I" entry with its chapters
    nested inside). The simple pattern in main() only removes entries with no children, so a dropped parent stayed
    in the table of contents and e2a failed on it (Endurance, Dec 2026: "No valid text found ... document #8").
    The entry's own wrapper is removed; its children stay."""
    out, pos, stack = [], 0, []   # stack: True = this navPoint is being removed
    for m in re.finditer(r'<navPoint\b[^>]*>|</navPoint>', s):
        out.append(s[pos:m.start()])
        pos = m.end()
        if m.group(0).startswith('</'):
            removing = stack.pop() if stack else False
            if not removing:
                out.append(m.group(0))
            continue
        head = re.match(r'(?:(?!<navPoint\b|</navPoint>).)*?<content\b[^>]*\bsrc="([^"#]+)', s[m.end():], flags=re.S)
        removing = bool(head and head.group(1) in drop)
        stack.append(removing)
        if removing:
            # skip this entry's own <navLabel> and <content>, keep whatever follows (its children)
            tail = re.match(r'(?:(?!<navPoint\b|</navPoint>).)*?<content\b[^>]*/>', s[m.end():], flags=re.S)
            pos = m.end() + tail.end() if tail else pos
        else:
            out.append(m.group(0))
    out.append(s[pos:])
    return ''.join(out)

def main():
    args = sys.argv[1:]
    do_verse = '--verse' in args
    args = [a for a in args if a != '--verse']
    dropfiles = []
    while '--dropfile' in args:
        i = args.index('--dropfile'); dropfiles.append(args[i + 1]); del args[i:i + 2]
    subs = []
    while '--sub' in args:
        i = args.index('--sub'); subs.append((args[i + 1], args[i + 2])); del args[i:i + 3]
    listing = '--list' in args
    drops = list(DEFAULT_DROP)
    while '--drop' in args:
        i = args.index('--drop'); drops.append(args[i + 1]); del args[i:i + 2]
    args = [a for a in args if a != '--list']
    src, dst = args[0], (args[1] if len(args) > 1 else None)
    zi = zipfile.ZipFile(src)
    opf = re.search(r'full-path="([^"]+)"', zi.read('META-INF/container.xml').decode()).group(1)
    base = posixpath.dirname(opf)
    o = zi.read(opf).decode('utf-8')
    items = {}
    for tag in re.findall(r'<item\b[^>]*>', o):
        iid, href = re.search(r'id="([^"]+)"', tag).group(1), re.search(r'href="([^"]+)"', tag).group(1)
        if href.endswith(('html', 'htm')):
            items[iid] = href
    spine = re.findall(r'<itemref[^>]*idref="([^"]+)"', o)
    nav = re.search(r'<item\b[^>]*properties="nav"[^>]*>', o)
    nav_href = re.search(r'href="([^"]+)"', nav.group(0)).group(1) if nav else None
    drop = set()
    for iid in spine:
        href = items.get(iid)
        if not href or href == nav_href:
            continue
        fl = first_line(zi.read(posixpath.join(base, href)).decode('utf-8', 'replace'))
        hit = (not fl) or any(re.search(p, fl, re.I) for p in drops) or any(re.search(p, href) for p in dropfiles)
        if hit:
            drop.add(href)
        if listing:
            print(f'{"DROP" if hit else "keep":4}  {href:32} {fl[:70]}')
    if listing or not dst:
        return
    with zipfile.ZipFile(dst, 'w') as zo:
        for it in zi.infolist():
            rel = posixpath.relpath(it.filename, base) if base else it.filename
            if rel in drop:
                continue
            data = zi.read(it.filename)
            if it.filename == opf:
                s = data.decode('utf-8')
                s = re.sub(r'\s*<item\b[^>]*href="([^"]+)"[^>]*/>', lambda m: '' if m.group(1) in drop else m.group(0), s)
                gone = {i for i, h in items.items() if h in drop}
                s = re.sub(r'\s*<itemref[^>]*idref="([^"]+)"[^>]*/>', lambda m: '' if m.group(1) in gone else m.group(0), s)
                s = re.sub(r'\s*<reference[^>]*href="([^"#]+)[^"]*"[^>]*/>', lambda m: '' if m.group(1) in drop else m.group(0), s)
                data = s.encode('utf-8')
            elif rel.endswith(('html', 'htm', 'xhtml')):
                s = data.decode('utf-8', 'replace')
                if rel == nav_href:
                    s = re.sub(r'<li>\s*<a[^>]*href="([^"#]+)[^"]*"[^>]*>.*?</a>\s*</li>', lambda m: '' if m.group(1) in drop else m.group(0), s, flags=re.S)
                if do_verse:
                    s = verse(s)
                if rel != nav_href:
                    for pat, rep in subs:
                        s = re.sub(pat, rep, s, flags=re.S)
                data = decades(s).encode('utf-8')
            elif rel.endswith('.ncx'):
                s = data.decode('utf-8')
                s = re.sub(r'<navPoint\b(?:(?!<navPoint\b).)*?<content src="([^"#]+)[^"]*"\s*/>\s*</navPoint>',
                           lambda m: '' if m.group(1) in drop else m.group(0), s, flags=re.S)
                s = unwrap_ncx(s, {posixpath.relpath(d, posixpath.dirname(rel)) if posixpath.dirname(rel) else d for d in drop})
                data = s.encode('utf-8')
            zo.writestr(it, data, compress_type=zipfile.ZIP_STORED if it.filename == 'mimetype' else zipfile.ZIP_DEFLATED)
    print(f'dropped {len(drop)} documents: {", ".join(sorted(drop))}')


if __name__ == '__main__':
    main()
