import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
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

class Library(unittest.TestCase):
    def test_reads_a_copy_including_unflushed_writes(self):
        root = Path(tempfile.mkdtemp())
        db = sqlite3.connect(root / 'metadata.db')
        db.executescript('''pragma journal_mode=wal; pragma wal_autocheckpoint=0;
            create table books(id integer primary key, title text, path text);
            create table authors(id integer primary key, name text);
            create table books_authors_link(id integer primary key, book int, author int);
            create table data(id integer primary key, book int, format text, name text);
            insert into books values(7,'Dune','A/Dune (7)'), (8,'Gone','A/Gone (8)');
            insert into authors values(1,'Frank Herbert');
            insert into books_authors_link values(1,7,1), (2,8,1);
            insert into data values(1,7,'EPUB','Dune - Frank Herbert'), (2,8,'EPUB','Gone - x');''')
        db.commit()
        (root / 'A/Dune (7)').mkdir(parents=True)
        (root / 'A/Dune (7)/Dune - Frank Herbert.epub').write_bytes(b'x')
        with mock.patch.object(booksweep, 'LIBRARY', str(root)):
            books = {b.id: b for b in booksweep.calibre_books()}
        self.assertEqual((books[7].title, books[7].author), ('Dune', 'Frank Herbert'))
        self.assertTrue(os.path.isfile(books[7].epub))
        self.assertIsNone(books[8].epub)
        db.close()


class Run(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp()) / 'state.json'
        for name, value in (('STATE', self.state), ('load_env', lambda: {}), ('calibre_books', lambda: [BOOK]),
                            ('abs_audiobooks', lambda env: [('x', 'y')]), ('check_text', lambda *a: None),
                            ('busy', lambda: False)):
            patcher = mock.patch.object(booksweep, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_our_voice_gets_its_own_folder(self):
        with mock.patch.object(booksweep.subprocess, 'run') as run:
            run.return_value.returncode = 0
            booksweep.convert(BOOK)
        self.assertTrue(run.call_args.args[0][-1].endswith('/Frank Herbert/Dune (Eric)'))

    def test_waits_while_another_conversion_runs(self):
        with mock.patch.object(booksweep, 'busy', lambda: True), mock.patch.object(booksweep, 'convert') as convert:
            booksweep.main([])
        convert.assert_not_called()

    def test_gave_up_is_saved_even_if_discord_is_down(self):
        booksweep.save_state({'1': {'status': 'retry', 'attempts': 2, 'file_mtime': BOOK.mtime}})
        with mock.patch.object(booksweep, 'convert', return_value=1), \
                mock.patch.object(booksweep, 'post', side_effect=OSError('discord down')):
            booksweep.main([])
        entry = booksweep.load_state()['1']
        self.assertEqual((entry['status'], entry['attempts'], entry.get('reported')), ('failed', 3, None))

    def test_failure_reasons_come_from_the_converter_logs(self):
        bench = Path(tempfile.mkdtemp())
        def case(label, summary, log):
            (bench / label).mkdir()
            (bench / label / 'summary.txt').write_text(summary)
            (bench / label / 'run.log').write_text(log)
            return booksweep.failure_reason(label, bench)
        self.assertIn('copying it into the library failed', case('a', 'exit code: 0\noutput: /srv/x/a.m4b\n', 'fine\n'))
        self.assertIn('empty block', case('b', 'exit code: 1\noutput: NONE\n', 'Block 0 (id x) has no sentences but is marked keep\n'))
        self.assertIn('(#8)', case('c', 'exit code: 1\noutput: NONE\n', 'No valid text found!\nError extracting content from document #8; aborting\n'))
        self.assertIn('last words', case('d', 'exit code: 1\noutput: NONE\n', 'x\nthe last words\n'))
        self.assertEqual(booksweep.failure_reason('missing', bench), 'conversion failed: no log found')

    def test_gave_up_names_the_reason(self):
        booksweep.save_state({'1': {'status': 'retry', 'attempts': 2, 'file_mtime': BOOK.mtime}})
        with mock.patch.object(booksweep, 'convert', return_value=1), \
                mock.patch.object(booksweep, 'failure_reason', return_value='the book has an empty block'), \
                mock.patch.object(booksweep, 'post') as post:
            booksweep.main([])
        self.assertEqual(booksweep.load_state()['1']['reason'], 'the book has an empty block')
        self.assertIn('the book has an empty block', post.call_args[0][1])

    def test_a_failed_copy_is_retried_as_copy_only_and_not_counted_as_a_conversion_failure(self):
        booksweep.save_state({'1': {'status': 'retry', 'attempts': 1, 'file_mtime': BOOK.mtime}})
        reason = booksweep.COPY_FAILED + ' (often folder permissions)'
        with mock.patch.object(booksweep, 'convert', return_value=1) as convert, \
                mock.patch.object(booksweep, 'failure_reason', return_value=reason):
            booksweep.main([])
            entry = booksweep.load_state()['1']
            self.assertEqual((entry['status'], entry['attempts'], entry['copy_attempts']), ('retry', 1, 1))
            self.assertFalse(convert.call_args[0][2])                 # first time: a normal conversion
            booksweep.main([])
        self.assertTrue(convert.call_args[0][2])                      # the next sweep only copies
        self.assertEqual(booksweep.load_state()['1']['copy_attempts'], 2)

    def test_copy_only_gives_up_after_its_own_larger_limit(self):
        booksweep.save_state({'1': {'status': 'retry', 'attempts': 0, 'copy_attempts': booksweep.MAX_COPY_ATTEMPTS - 1,
                                    'reason': booksweep.COPY_FAILED, 'file_mtime': BOOK.mtime}})
        with mock.patch.object(booksweep, 'convert', return_value=1), \
                mock.patch.object(booksweep, 'failure_reason', return_value=booksweep.COPY_FAILED), \
                mock.patch.object(booksweep, 'post'):
            booksweep.main([])
        self.assertEqual(booksweep.load_state()['1']['status'], 'failed')

    def test_prep_options_are_saved_passed_on_and_survive_retry_and_failure(self):
        booksweep.main(['--prep', '1', '--dropfile', 'part0001'])
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'part0001'])
        booksweep.save_state({'1': {**booksweep.load_state()['1'], 'status': 'retry', 'attempts': 0, 'file_mtime': BOOK.mtime}})
        with mock.patch.object(booksweep, 'convert', return_value=1) as convert:
            booksweep.main([])
        self.assertEqual(list(convert.call_args[0][1]), ['--dropfile', 'part0001'])
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'part0001'])   # kept after a failed try
        booksweep.main(['--retry', '1'])
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'part0001'])
        booksweep.main(['--prep', '1'])
        self.assertNotIn('prep', booksweep.load_state()['1'])

    def test_holding_or_finishing_a_book_keeps_its_saved_prep_options(self):
        booksweep.save_state({'1': {'status': 'retry', 'attempts': 0, 'file_mtime': BOOK.mtime, 'prep': ['--dropfile', 'x']}})
        with mock.patch.object(booksweep, 'choose', return_value=(None, [(BOOK, 'its title page does not show this title')])), \
                mock.patch.object(booksweep, 'post'):
            booksweep.main([])
        self.assertEqual(booksweep.load_state()['1']['status'], 'held')
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'x'])
        booksweep.main(['--approve', '1'])
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'x'])
        with mock.patch.object(booksweep, 'convert', return_value=0):
            booksweep.main([])
        self.assertEqual(booksweep.load_state()['1']['status'], 'done')
        self.assertEqual(booksweep.load_state()['1']['prep'], ['--dropfile', 'x'])

    def test_approve_works_before_the_sweep_has_held_the_book(self):
        booksweep.main(['--approve', '1'])
        self.assertEqual(booksweep.load_state()['1']['status'], 'approved')
        self.assertEqual(booksweep.choose([BOOK], [], booksweep.load_state(), BOOK.mtime + 10_000)[0], BOOK)

    def test_approve_after_the_file_changed_since_it_was_held(self):
        booksweep.save_state({'1': {'status': 'held', 'file_mtime': BOOK.mtime - 500, 'title': 'x', 'author': 'y'}})
        booksweep.main(['--approve', '1'])
        state = booksweep.load_state()
        with mock.patch.object(booksweep, 'check_text', return_value='its title page does not show this title'):
            self.assertEqual(booksweep.choose([BOOK], [], state, BOOK.mtime + 10_000)[0], BOOK)


if __name__ == '__main__':
    unittest.main()
