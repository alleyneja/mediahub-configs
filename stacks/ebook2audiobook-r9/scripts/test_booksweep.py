import unittest
from dataclasses import replace
from unittest import mock

import booksweep
from booksweep import Book, choose

NOW = 1_000_000.0
BOOK = Book(1, 'Dune', 'Frank Herbert', '/x/dune.epub', NOW - 3600)


@mock.patch.object(booksweep, 'check_text', return_value=None)
class Choose(unittest.TestCase):
    def pick(self, books, abs_items=(), state=None):
        return choose(books, list(abs_items), state or {}, NOW)

    def test_converts_a_missing_one(self, _):
        self.assertEqual(self.pick([BOOK])[0].id, 1)

    def test_existing_audiobook_is_skipped(self, _):
        self.assertIsNone(self.pick([BOOK], [('Dune (George)', 'Frank Herbert')])[0])

    def test_done_but_not_yet_scanned(self, _):
        self.assertIsNone(self.pick([BOOK], state={'1': {'status': 'done', 'file_mtime': BOOK.mtime}})[0])

    def test_file_still_being_written(self, _):
        self.assertIsNone(self.pick([replace(BOOK, mtime=NOW - 60)])[0])

    def test_second_entry_of_the_same_book(self, _):
        state = {'1': {'status': 'done', 'title': 'Dune', 'author': 'Frank Herbert'}}
        self.assertIsNone(self.pick([replace(BOOK, id=2)], state=state)[0])

    def test_no_epub_is_held_once(self, _):
        books = [replace(BOOK, epub=None)]
        self.assertEqual(self.pick(books)[1][0][1], 'no EPUB')
        self.assertEqual(self.pick(books, state={'1': {'status': 'held', 'file_mtime': BOOK.mtime}})[1], [])

    def test_failed_stays_failed_until_the_file_changes(self, _):
        state = {'1': {'status': 'failed', 'attempts': 3, 'file_mtime': BOOK.mtime}}
        self.assertIsNone(self.pick([BOOK], state=state)[0])
        self.assertEqual(self.pick([replace(BOOK, mtime=NOW - 1200)], state=state)[0].id, 1)

    def test_mismatch_is_held_and_the_next_book_goes(self, check):
        check.side_effect = ['wrong book', None]
        chosen, held = self.pick([BOOK, replace(BOOK, id=2, title='Emma')])
        self.assertEqual((chosen.id, held[0][1]), (2, 'wrong book'))

    def test_approved_book_skips_the_check(self, check):
        check.return_value = 'wrong book'
        state = {'1': {'status': 'approved', 'file_mtime': BOOK.mtime}}
        self.assertEqual(self.pick([BOOK], state=state)[0].id, 1)


if __name__ == '__main__':
    unittest.main()
