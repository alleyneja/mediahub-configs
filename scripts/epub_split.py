"""split_epub.py SRC_DIR(unzipped) OPF_REL OUT.epub TITLE AUTHOR FIRST LAST [--skip i,j]
Builds a new epub from spine items FIRST..LAST (inclusive) of an unzipped epub."""
import sys,re,os,html,zipfile,shutil,posixpath
from xml.sax.saxutils import escape
src,opf_rel,out,title,author,first,last=sys.argv[1:8]; first=int(first); last=int(last)
skip={int(x) for x in sys.argv[9].split(',')} if len(sys.argv)>9 and sys.argv[8]=='--skip' else set()
opf_path=os.path.join(src,opf_rel); base=posixpath.dirname(opf_rel)
t=open(opf_path,encoding='utf8').read()
items=re.findall(r'<item\b[^>]*/>',t)
def attr(s,a):
    m=re.search(r'\b'+a+r'="([^"]*)"',s); return m.group(1) if m else None
man={attr(i,'id'):i for i in items}
spine=re.findall(r'<itemref[^>]*idref="([^"]+)"',t)
keep=[s for k,s in enumerate(spine) if first<=k<=last and k not in skip]
keepset=set(keep)
def rd(href): return open(os.path.join(src,base,href),encoding='utf8',errors='ignore').read()
# resources referenced by kept pages
refs=set()
for s in keep:
    href=attr(man[s],'href'); h=posixpath.dirname(href); x=rd(href)
    for r in re.findall(r'(?:src|href|xlink:href)="([^"#]+)"',x)+re.findall(r'url\(([^)]+)\)',x):
        r=r.strip('\'"'); refs.add(posixpath.normpath(posixpath.join(h,r)))
newitems=[]; files=[]
for iid,i in man.items():
    href=attr(i,'href'); mt=attr(i,'media-type')
    if mt=='application/x-dtbncx+xml': continue
    if 'html' in mt:
        if iid in keepset: newitems.append(i); files.append(href)
    else:
        if posixpath.normpath(href) in refs or mt=='text/css' or 'font' in mt or href.endswith(('.css','.ttf','.otf')):
            newitems.append(i); files.append(href)
# css referenced by css
ids={attr(i,'id') for i in newitems}
# NCX
def heading(s):
    x=rd(attr(man[s],'href'))
    x=re.sub(r'(?s)<head.*?</head>','',x)
    txt=re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',x))).strip()
    m=re.search(r'(?is)<h\d[^>]*>(.*?)</h\d>',x)
    h=re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>','',m.group(1)))).strip() if m else ''
    return (h or txt[:60] or 'Section').strip()
nav=[]
for n,s in enumerate(keep,1):
    href=attr(man[s],'href'); txt=re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',re.sub(r'(?s)<head.*?</head>','',rd(href))))).strip()
    if len(txt.split())<40: continue   # skip image/blank/short pages from the TOC
    nav.append((heading(s),href))
uid='split-'+re.sub(r'\W+','-',title.lower())
ncx='<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="%s"/></head><docTitle><text>%s</text></docTitle><navMap>'%(uid,escape(title))
for n,(h,href) in enumerate(nav,1):
    ncx+='<navPoint id="n%d" playOrder="%d"><navLabel><text>%s</text></navLabel><content src="%s"/></navPoint>'%(n,n,escape(h),escape(href))
ncx+='</navMap></ncx>'
opf='<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
opf+='<dc:title>%s</dc:title><dc:creator opf:role="aut">%s</dc:creator><dc:language>en</dc:language><dc:identifier id="uid">%s</dc:identifier>'%(escape(title),escape(author),uid)
cov=re.search(r'<meta[^>]*name="cover"[^>]*content="([^"]+)"',t) or re.search(r'<meta[^>]*content="([^"]+)"[^>]*name="cover"',t)
if cov and cov.group(1) in ids: opf+='<meta name="cover" content="%s"/>'%cov.group(1)
opf+='</metadata><manifest><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'+''.join(newitems)+'</manifest><spine toc="ncx">'
opf+=''.join('<itemref idref="%s"/>'%s for s in keep)+'</spine></package>'
with zipfile.ZipFile(out,'w') as z:
    z.writestr('mimetype','application/epub+zip',compress_type=zipfile.ZIP_STORED)
    z.writestr('META-INF/container.xml','<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="%s" media-type="application/oebps-package+xml"/></rootfiles></container>'%(posixpath.join(base,'book.opf') if base else 'book.opf'))
    z.writestr(posixpath.join(base,'book.opf') if base else 'book.opf',opf)
    z.writestr(posixpath.join(base,'toc.ncx') if base else 'toc.ncx',ncx)
    for f in sorted(set(files)):
        p=os.path.join(src,base,f)
        if os.path.exists(p): z.write(p,posixpath.join(base,f) if base else f)
        else: print('MISSING',f)
words=0
for s in keep:
    words+=len(re.sub(r'<[^>]+>',' ',rd(attr(man[s],'href'))).split())
print(out,'spine',len(keep),'toc',len(nav),'files',len(set(files)),'words~',words)
