import unittest
from audiobook_chapterfix import clean, plan, needs_fix


def mk(rows):
    out, t = [], 0
    for title, secs in rows:
        out.append({'t': title, 's': t, 'e': t + int(secs * 1000)})
        t += int(secs * 1000)
    return out


class Titles(unittest.TestCase):
    def test_cuts_at_break_and_semicolon(self):
        self.assertEqual(clean('Be Impeccable with Your Word; [break] T HE FIRST A GREEMENT'), 'Be Impeccable with Your Word')

    def test_spaced_capitals_and_number_words(self):
        self.assertEqual(clean('I N T R O D U C T I O N; '), 'Introduction')
        self.assertEqual(clean('two T HE F IRST A GREEMENT; '), '2. The First Agreement')

    def test_normal_title_untouched(self):
        self.assertEqual(clean('Chapter 1 - The Boy Who Lived'), 'Chapter 1 - The Boy Who Lived')


class Plans(unittest.TestCase):
    def test_harry_potter_heading_merges_into_chapter(self):
        ch = mk([('Title Page', 6), ("and the Philosopher's Stone; [break]J K", 6), ('Dedication', 12),
                 ('Chapter 1 - The Boy Who Lived', 1), ('The Boy Who Lived; [break] Mr and Mrs Dursley', 1900),
                 ('Chapter 2 - The Vanishing Glass', 1), ('The Vanishing Glass; [break] Nearly ten years', 1400),
                 ('Also By', 40)])
        got = [(x['t'], x['s']) for x in plan(ch)]
        self.assertEqual([t for t, _ in got], ['Opening', 'Chapter 1 - The Boy Who Lived', 'Chapter 2 - The Vanishing Glass', 'Also By'])
        self.assertEqual(got[1][1], ch[3]['s'])           # the chapter starts at its own heading, not 1 s late

    def test_four_agreements_heading_plus_title(self):
        ch = mk([('Acknowledgments; [break] I WOULD', 160), ('two T HE F IRST A GREEMENT; ', 6),
                 ('Be Impeccable with Your Word; [break] T HE FIRST', 1500), ('Prayers; [break]P LEASE', 500)])
        self.assertEqual([x['t'] for x in plan(ch)], ['Acknowledgments', '2. The First Agreement: Be Impeccable with Your Word', 'Prayers'])

    def test_sentence_heading_is_dropped_in_favour_of_body_title(self):
        ch = mk([('Intro; [break]x', 100), ('Living is easy with eyes closed, misunderstanding everything you see.', 6), ('Domestication; [break] y', 900)])
        self.assertEqual([x['t'] for x in plan(ch)][-1], 'Domestication')

    def test_sentence_or_empty_titles_become_numbered_sections_with_a_hint(self):
        ch = mk([('Far out in the uncharted backwaters of the unfashionable end of the Western Spiral Arm', 600),
                 ('[break]A beginning is the time for taking the most delicate care', 700)])
        got = [x['t'] for x in plan(ch)]
        self.assertTrue(got[0].startswith('Section 1: Far out in the uncharted'))
        self.assertTrue(got[1].startswith('Section 2: A beginning is the time'))

    def test_apostrophes_survive_title_casing(self):
        self.assertEqual(clean("DON'T MAKE ASSUMPTIONS; "), "Don't Make Assumptions")

    def test_covers_whole_book_without_gaps(self):
        ch = mk([('A', 4), ('B; [break]b', 900), ('C', 3), ('D; [break]d', 800)])
        new = plan(ch)
        self.assertEqual(new[0]['s'], 0)
        self.assertEqual(new[-1]['e'], ch[-1]['e'])
        for a, b in zip(new, new[1:]):
            self.assertEqual(a['e'], b['s'])


class Selection(unittest.TestCase):
    def test_human_read_and_fixed_books_are_left_alone(self):
        self.assertFalse(needs_fix(mk([('Opening Credits', 5), ('Chapter 1', 900)])))
        self.assertTrue(needs_fix(mk([('Chapter 1; [break] It was', 900)])))
        fixed = plan(mk([('A', 4), ('B; [break]b', 900)]))
        self.assertFalse(needs_fix(fixed))


if __name__ == '__main__':
    unittest.main()
