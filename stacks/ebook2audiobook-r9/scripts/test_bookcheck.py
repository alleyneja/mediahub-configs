import os
import tempfile
import unittest
import zipfile

from bookcheck import check_text, has_audiobook, norm_author

FILLER = '<p>' + 'the boy and the girl went to the house of a friend. ' * 600 + '</p>'
GERMAN = '<p>' + 'der Junge und das Mädchen gingen nicht in die Stadt, und er war mit der Frau. ' * 600 + '</p>'


def make_epub(docs, ncx_title=None, head_titles=None):
    fd, path = tempfile.mkstemp(suffix='.epub')
    os.close(fd)
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="c.opf"/></rootfiles></container>')
        items = ''.join(f'<item id="d{i}" href="d{i}.html" media-type="application/xhtml+xml"/>' for i in range(len(docs)))
        refs = ''.join(f'<itemref idref="d{i}"/>' for i in range(len(docs)))
        z.writestr('c.opf', f'<package><manifest>{items}</manifest><spine>{refs}</spine></package>')
        if ncx_title:
            z.writestr('toc.ncx', f'<ncx><docTitle><text>{ncx_title}</text></docTitle></ncx>')
        for i, d in enumerate(docs):
            head = f'<title>{head_titles[i]}</title>' if head_titles and i < len(head_titles) else ''
            z.writestr(f'd{i}.html', f'<html><head>{head}</head><body>{d}</body></html>')
    return path


class Matching(unittest.TestCase):
    def test_author_spelling(self):
        self.assertEqual(norm_author('J. K. Rowling'), norm_author('J.K. Rowling'))
        self.assertEqual(norm_author('Tony Dungy, Nathan Whitaker'), norm_author('Tony Dungy'))

    def test_spellings_seen_in_audiobookshelf(self):
        for title, author, a_title, a_author in (
                ('The Body Keeps the Score: Brain, Mind', 'Bessel van der Kolk', 'The Body Keeps the Score', 'Bessel van der Kolk M.D.'),
                ('Moby Dick', 'Herman Melville', 'Moby-Dick; or, The Whale', 'Herman Melville'),
                ('Money', 'Anthony Robbins', 'Money: Master the Game', 'Tony Robbins'),
                ('The Intelligent Investor Rev Ed._ The Definitive Book', 'Benjamin Graham', 'The Intelligent Investor Rev Ed.', 'Benjamin Graham'),
                ('The Obstacle Is the Way: The Timeless Art of Turning', 'Ryan Holiday',
                 'The Obstacle Is the Way The Timeless Art of Turning (Unabridged)', 'Ryan Holiday'),
                ('Nineteen Eighty-Four', 'George Orwell', '1984', 'George Orwell')):
            self.assertTrue(has_audiobook(title, author, [(a_title, a_author)]), title)

    def test_a_sequel_is_not_the_first_book(self):
        self.assertFalse(has_audiobook('Foundation', 'Isaac Asimov', [('Foundation and Empire', 'Isaac Asimov')]))
        self.assertFalse(has_audiobook('Dune: Messiah', 'Frank Herbert', [('Children of Dune', 'Frank Herbert')]))

    def test_has_audiobook(self):
        self.assertTrue(has_audiobook('Mastery', 'Robert Greene', [('Mastery (George)', 'Robert Greene')]))
        self.assertTrue(has_audiobook('Mastery', 'Robert Greene', [('Mastery (Eric)', 'Robert Greene')]))
        self.assertTrue(has_audiobook('Dare to Lead: Brave Work', 'Brené Brown', [('Dare to Lead', 'Brene Brown')]))
        self.assertFalse(has_audiobook('Emma', 'Jane Austen', [('Emma', 'Alexander McCall Smith')]))


class TextCheck(unittest.TestCase):
    def test_correct_book(self):
        book = make_epub(['<h1>DUNE</h1><p>Frank Herbert</p>', FILLER])
        self.assertIsNone(check_text(book, 'Dune', 'Frank Herbert', 26))

    def test_title_split_over_lines(self):
        book = make_epub(['<h1>Harry Potter</h1><h2>and the Chamber of Secrets</h2><p>J.K. Rowling</p>', FILLER])
        self.assertIsNone(check_text(book, 'Harry Potter and the Chamber of Secrets', 'J.K. Rowling', None))

    def test_image_title_page_with_publisher_labels(self):
        for book in (make_epub(['<img/>', '<p>Andy Weir</p>', FILLER], ncx_title='Project Hail Mary'),
                     make_epub(['<img/>', '<p>Andy Weir</p>', FILLER], head_titles=['Title Page, Project Hail Mary'])):
            self.assertIsNone(check_text(book, 'Project Hail Mary: A Novel', 'Andy Weir', None))

    def test_later_book_listing_the_title_under_also_by(self):
        book = make_epub(['<h1>A Court of Frost and Starlight</h1><p>Sarah J. Maas</p>',
                          '<p>Also by Sarah J. Maas</p><p>A Court of Thorns and Roses</p>', FILLER])
        self.assertIsNotNone(check_text(book, 'A Court of Thorns and Roses', 'Sarah J. Maas', None))

    def test_next_book_in_series(self):
        book = make_epub(['<h1>Harry Potter and the Prisoner of Azkaban</h1><p>J.K. Rowling</p>', FILLER])
        self.assertIsNotNone(check_text(book, 'Harry Potter and the Chamber of Secrets', 'J.K. Rowling', None))

    def test_copyright_page_naming_the_previous_book(self):
        book = make_epub(['<h1>Harry Potter and the Prisoner of Azkaban</h1>',
                          '<p>Sequel to Harry Potter and the Chamber of Secrets. Copyright \u00a9 J.K. Rowling</p>', FILLER],
                         ncx_title='Harry Potter and the Prisoner of Azkaban')
        self.assertIsNotNone(check_text(book, 'Harry Potter and the Chamber of Secrets', 'J.K. Rowling', None))

    def test_essays_about_the_book(self):
        book = make_epub(['<h1>Mockingbird Essays</h1><p>Essays on To Kill a Mockingbird by Harper Lee</p>', FILLER])
        self.assertIsNotNone(check_text(book, 'To Kill a Mockingbird', 'Harper Lee', None))

    def test_german_edition(self):
        book = make_epub(['<h1>Dune</h1><p>Frank Herbert</p>', GERMAN])
        self.assertIn('English', check_text(book, 'Dune', 'Frank Herbert', None))

    def test_wrong_author(self):
        book = make_epub(['<h1>Emma</h1><p>Someone Else</p>', FILLER])
        self.assertIsNotNone(check_text(book, 'Emma', 'Jane Austen', None))

    def test_too_short_or_wrong_length(self):
        stub = make_epub(['<h1>Dune</h1><p>Frank Herbert</p>'])
        self.assertIsNotNone(check_text(stub, 'Dune', 'Frank Herbert', None))
        book = make_epub(['<h1>Dune</h1><p>Frank Herbert</p>', FILLER])
        self.assertIsNotNone(check_text(book, 'Dune', 'Frank Herbert', 600))

    def test_broken_file_is_reported_not_raised(self):
        fd, path = tempfile.mkstemp()
        os.write(fd, b'not a zip')
        os.close(fd)
        self.assertIsNotNone(check_text(path, 'Dune', 'Frank Herbert', None))


if __name__ == '__main__':
    unittest.main()
