import io, re, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path
import xml.dom.minidom

HERE = Path(__file__).parent
NCX = '''<?xml version="1.0"?><ncx><navMap>
<navPoint id="a" playOrder="1"><navLabel><text>Title</text></navLabel><content src="Title.html"/></navPoint>
<navPoint id="p1" playOrder="2"><navLabel><text>Part I</text></navLabel><content src="Part001.html"/>
  <navPoint id="c1" playOrder="3"><navLabel><text>Ch 1</text></navLabel><content src="Chapter001.html"/></navPoint>
  <navPoint id="c2" playOrder="4"><navLabel><text>Ch 2</text></navLabel><content src="Chapter002.html"/></navPoint>
</navPoint>
<navPoint id="p2" playOrder="5"><navLabel><text>Part II</text></navLabel><content src="Part002.html"/>
  <navPoint id="c3" playOrder="6"><navLabel><text>Ch 3</text></navLabel><content src="Chapter003.html"/></navPoint>
</navPoint>
</navMap></ncx>'''
PAGE = '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>{}</p></body></html>'
FILES = {'Title.html': 'A title that is long enough to keep around', 'Part001.html': 'part I', 'Part002.html': 'part II',
         'Chapter001.html': 'The first chapter has words in it.', 'Chapter002.html': 'The second chapter has words too.',
         'Chapter003.html': 'The third chapter has words as well.'}


def make_epub(path):
    items = ''.join(f'<item id="i{n}" href="{n}" media-type="application/xhtml+xml"/>' for n in FILES)
    spine = ''.join(f'<itemref idref="i{n}"/>' for n in FILES)
    opf = f'<?xml version="1.0"?><package><manifest>{items}<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest><spine toc="ncx">{spine}</spine></package>'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="OEBPS/package.opf"/></rootfiles></container>')
        z.writestr('OEBPS/package.opf', opf)
        z.writestr('OEBPS/toc.ncx', NCX)
        for n, t in FILES.items():
            z.writestr('OEBPS/' + n, PAGE.format(t))


class NestedNcx(unittest.TestCase):
    def run_prep(self, *args):
        d = tempfile.mkdtemp()
        src, dst = f'{d}/in.epub', f'{d}/out.epub'
        make_epub(src)
        subprocess.run([sys.executable, '-I', str(HERE / 'prep_epub.py'), src, dst, *args], check=True, capture_output=True)
        return zipfile.ZipFile(dst)

    def test_dropping_a_part_that_contains_chapters_removes_it_from_the_toc_but_keeps_the_chapters(self):
        z = self.run_prep('--dropfile', r'Part00\d\.html$')
        ncx = z.read('OEBPS/toc.ncx').decode()
        xml.dom.minidom.parseString(ncx)                       # still well-formed
        self.assertNotIn('Part00', ncx)
        for ch in ('Chapter001', 'Chapter002', 'Chapter003', 'Title'):
            self.assertIn(ch + '.html', ncx)
        self.assertEqual(ncx.count('<navPoint'), ncx.count('</navPoint>'))
        self.assertNotIn('OEBPS/Part001.html', z.namelist())

    def test_childless_entries_still_drop_and_nothing_else_changes(self):
        z = self.run_prep('--dropfile', r'Title\.html$')
        ncx = z.read('OEBPS/toc.ncx').decode()
        self.assertNotIn('Title.html', ncx)
        self.assertEqual(ncx.count('<navPoint'), 5)            # the 5 others untouched
        self.assertIn('Part001.html', ncx)

    def test_sub_rewrites_kept_documents_only(self):
        z = self.run_prep('--sub', r'first chapter', 'opening chapter', '--sub', r'(third) chapter', r'\1 part')
        self.assertIn('The opening chapter has words', z.read('OEBPS/Chapter001.html').decode())
        self.assertIn('The third part has words', z.read('OEBPS/Chapter003.html').decode())
        self.assertIn('second chapter', z.read('OEBPS/Chapter002.html').decode())


if __name__ == '__main__':
    unittest.main()
