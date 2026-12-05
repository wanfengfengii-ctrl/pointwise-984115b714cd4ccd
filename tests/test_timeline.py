import json
import sqlite3
import unittest
from threading import Event, Thread

from tests.support import HttpCase, actual_order, endpoints, scenario
from timeline.journal import initialize_airings, initialize_publications
from timeline.reading import read_timeline


OLD = [['a', 'b'], ['c', 'd'], ['e', 'f'], ['h', 'i']]
NEW = [['a', 'b'], ['c', 'd'], ['e', 'g'], ['h', 'i']]
SWAP = [['a', 'd'], ['c', 'b'], ['e', 'g'], ['h', 'i']]
PARTIAL = [['a', 'b'], ['c', 'd'], ['e', 'g'], ['h', 'i']]


class TimelineTests(HttpCase):
    def prepare_timeline(self, session_id=None, opened=True):
        session_id = session_id or self.session_id
        pairs = self.load_lines()
        self.post('/proof', proof_id='proof', pairs=pairs)
        release = self.post('/release', session_id=session_id, proof_id='proof', timeline=True)
        if opened:
            self.post('/open', session_id=session_id)
        return release

    def timeline(self, code=200, session_id=None, **params):
        return self.get('/timeline', code, session_id=session_id or self.session_id, **params)

    def collect(self, session_id=None, limit=1):
        events, after = [], 0
        while True:
            page = self.timeline(session_id=session_id, after=after, limit=limit)
            self.assertEqual(page['next_after'], after + len(page['events']))
            events.extend(page['events'])
            if not page['events']:
                return events
            after = page['next_after']

    def correct(self, pairs, correction_id='wall', code=200):
        return self.post('/correct', code, session_id=self.session_id,
                         correction_id=correction_id, pairs=pairs)

    def test_release_timeline_setting(self):
        self.load_lines()
        self.post('/proof', proof_id='proof', pairs=[['a', 'b']])
        for bad in ('yes', 1, 0, None, ['true']):
            rejected = self.post('/release', 400, session_id='talk', proof_id='proof', timeline=bad)
            self.assertEqual(rejected['error'], 'invalid_timeline')
        release = self.post('/release', session_id='talk', proof_id='proof', timeline=True)
        self.assertEqual(set(release), {'session_id', 'proof_id', 'pairs'})
        self.assertEqual(self.post('/release', session_id='talk', proof_id='proof'), release)
        self.assertEqual(self.post('/release', session_id='talk', proof_id='proof', timeline=True), release)
        changed = self.post('/release', 409, session_id='talk', proof_id='proof', timeline=False)
        self.assertEqual(changed['error'], 'timeline_conflict')
        self.post('/release', session_id='plain', proof_id='proof')
        self.assertEqual(self.post('/release', session_id='plain', proof_id='proof'),
                         self.get('/release', session_id='plain'))
        changed = self.post('/release', 409, session_id='plain', proof_id='proof', timeline=True)
        self.assertEqual(changed['error'], 'timeline_conflict')
        self.post('/release', session_id='off', proof_id='proof', timeline=False)
        changed = self.post('/release', 409, session_id='off', proof_id='proof', timeline=True)
        self.assertEqual(changed['error'], 'timeline_conflict')
        scenario('t1.release_setting', {'first': True, 'repeat': [None, True, False]},
                 ['invalid_timeline', 'timeline_conflict'],
                 ['invalid_timeline', 'timeline_conflict'], None, None,
                 ['edition/releases.py', 'dispatch/queries.py'],
                 'The first release fixes the setting; repeats may omit it, changes are conflicts.')

    def test_timeline_request_errors(self):
        self.assertEqual(self.get('/timeline', 404, session_id='missing')['error'], 'unknown_release')
        self.prepare(opened=False)
        self.assertEqual(self.get('/timeline', 409, session_id=self.session_id)['error'],
                         'timeline_not_enabled')
        self.assertEqual(self.get('/timeline', 400)['error'], 'invalid_session_id')
        for params in ({'after': '-1'}, {'after': 'x'}, {'after': '1.5'}, {'after': ''},
                       {'limit': '0'}, {'limit': '101'}, {'limit': '-5'}, {'limit': 'x'},
                       {'limit': '2.5'}, {'after': '1', 'limit': '1', 'extra': '1'}):
            with self.subTest(params=params):
                self.timeline(400, **params)
        self.prepare_timeline('enabled', opened=False)
        for params in ({'after': 'x'}, {'limit': '0'}, {'limit': '101'}):
            with self.subTest(params=params):
                self.timeline(400, session_id='enabled', **params)

    def test_release_without_setting_counts_as_plain(self):
        self.prepare(opened=False)
        with sqlite3.connect(self.data_dir / 'editorial.sqlite3') as editor:
            editor.execute('DELETE FROM release_settings')
        self.assertEqual(self.get('/timeline', 409, session_id=self.session_id)['error'],
                         'timeline_not_enabled')

    def test_initial_publication_before_open(self):
        release = self.prepare_timeline(opened=False)
        page = self.timeline()
        self.assertEqual(page['next_after'], 1)
        self.assertEqual(len(page['events']), 1)
        event = page['events'][0]
        self.assertEqual(event['position'], 1)
        self.assertEqual(event['kind'], 'publication')
        self.assertNotIn('correction_id', event)
        self.assertNotIn('group_id', event)
        self.assertEqual(event['release'], release)
        self.assertEqual(event['release'], self.get('/release', session_id=self.session_id))
        self.assertEqual(self.timeline(after=1), {'events': [], 'next_after': 1})
        self.assertEqual(self.timeline(after=5), {'events': [], 'next_after': 5})

    def test_play_then_confirm_order(self):
        self.prepare_timeline()
        receipt = self.play(self.issue('thanks', 'i', 'en'))
        self.correct(NEW)
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication'])
        self.assertEqual([event['position'] for event in events], [1, 2, 3])
        self.assertEqual(endpoints(events[0]['release']['pairs']), OLD)
        self.assertEqual(events[1]['receipt'], receipt)
        self.assertEqual(endpoints(events[2]['release']['pairs']), NEW)
        self.assertEqual(events[2]['correction_id'], 'wall')
        self.assertEqual(events[2]['group_id'], 'e')
        self.assertEqual(events[2]['release'], self.get('/release', session_id=self.session_id))
        scenario('t2.play_then_confirm', {'order': ['play i', 'confirm wall']},
                 ['publication', 'airing', 'publication'], [event['kind'] for event in events],
                 NEW, endpoints(events[2]['release']['pairs']),
                 ['timeline/journal.py', 'timeline/reading.py', 'edition/corrections.py',
                  'playout/receipts.py'],
                 'The airing of i commits before the new table is published.')

    def test_confirm_then_play_order(self):
        self.prepare_timeline()
        self.correct(NEW)
        receipt = self.play(self.issue('thanks', 'i', 'en'))
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'publication', 'airing'])
        self.assertEqual([event['position'] for event in events], [1, 2, 3])
        self.assertEqual(endpoints(events[1]['release']['pairs']), NEW)
        self.assertEqual(events[2]['receipt'], receipt)
        scenario('t2.confirm_then_play', {'order': ['confirm wall', 'play i']},
                 ['publication', 'publication', 'airing'], [event['kind'] for event in events],
                 NEW, endpoints(events[1]['release']['pairs']),
                 ['timeline/journal.py', 'timeline/reading.py', 'edition/corrections.py',
                  'playout/receipts.py'],
                 'The new table is published before the airing of i commits.')

    def test_play_during_pending_correction(self):
        self.prepare_timeline()
        cue = self.issue('thanks', 'i', 'en')
        key = (self.session_id, 'wall', 'e')
        self.gate.hold('correct', ('reply', 'lookup'), *key)
        self.assertEqual(self.correct(NEW)['status'], 'pending')
        self.assertEqual([event['kind'] for event in self.collect()], ['publication'])
        receipt = self.play(cue)
        self.assertEqual(receipt['status'], 'played')
        self.assertEqual([event['kind'] for event in self.collect()], ['publication', 'airing'])
        self.gate.release('correct', ('reply', 'lookup'), *key)
        self.assertEqual(self.correct(NEW)['status'], 'confirmed')
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication'])
        self.assertEqual(events[1]['receipt'], receipt)
        self.assertEqual(endpoints(events[2]['release']['pairs']), NEW)
        scenario('t3.pending_switch_unrelated_airing', {'held': 'wall', 'airing': 'i'},
                 ['publication', 'airing', 'publication'], [event['kind'] for event in events],
                 NEW, endpoints(events[2]['release']['pairs']),
                 ['timeline/journal.py', 'timeline/reading.py', 'edition/corrections.py',
                  'playout/play.py'],
                 'The site switch awaits confirmation; the unrelated airing of i proceeds.')

    def test_lost_reply_keeps_single_airing(self):
        self.prepare_timeline()
        cue = self.issue('thanks', 'i', 'en')
        key = (self.session_id, 'thanks')
        self.gate.hold('play', ('reply', 'lookup'), *key)
        self.assertEqual(self.play(cue)['status'], 'pending')
        events = self.collect()
        self.assertEqual([event['kind'] for event in events], ['publication', 'airing'])
        self.assertEqual(events[1]['receipt']['status'], 'played')
        self.assertEqual(events[1]['receipt']['line']['line_id'], 'i')
        self.assertEqual(self.play(cue)['status'], 'pending')
        self.assertEqual(self.collect(), events)
        self.gate.release('play', ('lookup',), *key)
        result = self.result('thanks')
        self.assertEqual(result['status'], 'played')
        self.assertEqual(self.play(cue), result)
        self.assertEqual(self.collect(), events)
        self.restart()
        self.assertEqual(self.collect(), events)
        scenario('t4.lost_reply_single_airing', {'held': 'thanks'},
                 1, sum(1 for event in events if event['kind'] == 'airing'),
                 'played', events[1]['receipt']['status'],
                 ['timeline/journal.py', 'playout/receipts.py', 'dispatch/cues.py'],
                 'The committed airing stands even while the original ticket still shows pending.')

    def test_kept_group_adds_no_publication(self):
        self.prepare_timeline()
        self.play(self.issue('a-cue', 'a', 'zh'))
        confirmed = self.correct(SWAP, correction_id='swap')
        self.assertEqual([group['status'] for group in confirmed['groups']], ['kept', 'applied'])
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication'])
        self.assertEqual(events[2]['group_id'], 'e')
        self.assertEqual(endpoints(events[2]['release']['pairs']), PARTIAL)

    def test_independent_groups_publish_in_effect_order(self):
        self.prepare_timeline()
        self.play(self.issue('i-cue', 'i', 'en'))
        key = (self.session_id, 'swap', 'a')
        self.gate.hold('correct', ('deliver',), *key)
        waiting = self.correct(SWAP, correction_id='swap')
        self.assertEqual([group['status'] for group in waiting['groups']], ['pending', 'applied'])
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication'])
        self.assertEqual(events[2]['group_id'], 'e')
        self.assertEqual(endpoints(events[2]['release']['pairs']), PARTIAL)
        self.gate.release('correct', ('deliver',), *key)
        confirmed = self.correct(SWAP, correction_id='swap')
        self.assertEqual([group['status'] for group in confirmed['groups']], ['applied', 'applied'])
        cue = self.issue('h-cue', 'h', 'zh')
        self.gate.hold('play', ('reply', 'lookup'), self.session_id, 'h-cue')
        self.assertEqual(self.play(cue)['status'], 'pending')
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication', 'publication', 'airing'])
        self.assertEqual([event['position'] for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(endpoints(events[2]['release']['pairs']), PARTIAL)
        self.assertEqual(endpoints(events[3]['release']['pairs']), SWAP)
        self.assertEqual(events[2]['correction_id'], 'swap')
        self.assertEqual(events[3]['correction_id'], 'swap')
        self.assertEqual(events[2]['group_id'], 'e')
        self.assertEqual(events[3]['group_id'], 'a')
        airings = [event for event in events if event['kind'] == 'airing']
        self.assertEqual([event['receipt']['line']['line_id'] for event in airings], ['i', 'h'])
        self.assertEqual(self.correct(SWAP, correction_id='swap'), confirmed)
        self.assertEqual(self.play(cue)['status'], 'pending')
        self.assertEqual(self.collect(), events)
        self.gate.release('play', ('lookup',), self.session_id, 'h-cue')
        self.assertEqual(self.result('h-cue')['status'], 'played')
        self.assertEqual(self.collect(), events)
        scenario('t5.independent_groups_effect_order', {'groups': ['e', 'a'], 'lost': 'h-cue'},
                 ['publication', 'airing', 'publication', 'publication', 'airing'],
                 [event['kind'] for event in events],
                 [PARTIAL, SWAP],
                 [endpoints(events[2]['release']['pairs']), endpoints(events[3]['release']['pairs'])],
                 ['timeline/journal.py', 'timeline/reading.py', 'edition/corrections.py',
                  'playout/receipts.py'],
                 'Each publication keeps the table confirmed at its own moment; h airs once.')

    def test_unplayed_and_reissue_add_no_record(self):
        self.prepare_timeline()
        old_b = self.issue('old-b', 'b', 'en')
        confirmed = self.correct(SWAP, correction_id='swap')
        self.assertEqual([group['status'] for group in confirmed['groups']], ['applied', 'applied'])
        declined = self.play(old_b)
        self.assertEqual([declined['status'], declined['reason']], ['unplayed', 'stale_pair'])
        self.issue('fresh-b', 'b', 'en')
        self.issue('fresh-b', 'b', 'en')
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'publication', 'publication'])
        self.assertEqual([event['group_id'] for event in events[1:]], ['a', 'e'])

    def test_duplicate_delivery_adds_no_record(self):
        self.prepare_timeline()
        first = self.issue('en-1', 'i', 'en')
        duplicate = self.issue('en-2', 'i', 'en')
        self.play(first)
        rejected = self.play(duplicate)
        self.assertEqual([rejected['status'], rejected['reason']], ['unplayed', 'already_played'])
        events = self.collect()
        self.assertEqual([event['kind'] for event in events], ['publication', 'airing'])

    def test_two_sessions_keep_independent_positions(self):
        pairs = self.load_lines()
        self.post('/proof', proof_id='proof', pairs=pairs)
        for session_id in ('alpha', 'beta'):
            self.post('/release', session_id=session_id, proof_id='proof', timeline=True)
            self.post('/open', session_id=session_id)
        self.post('/cue', session_id='alpha', cue_id='alpha-i', line_id='i', language='en')
        self.post('/play', session_id='alpha', cue_id='alpha-i', line_id='i', language='en')
        self.post('/correct', session_id='beta', correction_id='wall', pairs=NEW)
        self.post('/correct', session_id='alpha', correction_id='wall', pairs=NEW)
        self.post('/cue', session_id='beta', cue_id='beta-i', line_id='i', language='en')
        self.post('/play', session_id='beta', cue_id='beta-i', line_id='i', language='en')
        alpha = self.collect('alpha')
        beta = self.collect('beta')
        self.assertEqual([event['kind'] for event in alpha], ['publication', 'airing', 'publication'])
        self.assertEqual([event['kind'] for event in beta], ['publication', 'publication', 'airing'])
        self.assertEqual([event['position'] for event in alpha], [1, 2, 3])
        self.assertEqual([event['position'] for event in beta], [1, 2, 3])
        self.assertEqual(alpha[1]['receipt']['cue_id'], 'alpha-i')
        self.assertEqual(beta[2]['receipt']['cue_id'], 'beta-i')

    def test_pagination_defaults_and_bounds(self):
        self.prepare_timeline()
        delivery = [('i', 'en'), ('h', 'zh'), ('a', 'zh'), ('b', 'en'),
                    ('c', 'zh'), ('d', 'en'), ('e', 'zh'), ('f', 'en')]
        for line_id, language in delivery:
            self.play(self.issue(f'cue-{line_id}', line_id, language))
        page = self.timeline()
        self.assertEqual(len(page['events']), 9)
        self.assertEqual(page['next_after'], 9)
        self.assertEqual(len(self.timeline(limit=100)['events']), 9)
        seen, after = [], 0
        while True:
            page = self.timeline(after=after, limit=4)
            seen.extend(page['events'])
            if not page['events']:
                break
            after = page['next_after']
        self.assertEqual([event['position'] for event in seen], list(range(1, 10)))
        self.assertEqual(seen, self.timeline(limit=100)['events'])

    def test_positions_stay_fixed_while_log_grows(self):
        self.prepare_timeline()
        first = self.timeline(limit=1)
        self.assertEqual(first['events'][0]['position'], 1)
        self.play(self.issue('i-cue', 'i', 'en'))
        self.correct(NEW)
        self.play(self.issue('h-cue', 'h', 'zh'))
        self.assertEqual(self.timeline(limit=1), first)
        full = self.timeline(limit=100)
        self.assertEqual(len(full['events']), 4)
        self.assertEqual(full['events'][0], first['events'][0])
        for position, event in enumerate(full['events'], 1):
            self.assertEqual(event['position'], position)

    def test_restart_and_close_keep_delivered_positions(self):
        self.prepare_timeline()
        receipt = self.play(self.issue('i-cue', 'i', 'en'))
        self.correct(NEW)
        before = self.collect()
        archive = self.post('/close', session_id=self.session_id)
        self.assertEqual(self.collect(), before)
        self.restart()
        self.assertEqual(self.collect(), before)
        self.assertEqual(self.get('/archive', archive_id=archive['archive_id']), archive)
        self.assertEqual(self.result('i-cue'), receipt)
        self.assertEqual(self.get('/release', session_id=self.session_id), before[-1]['release'])

    def test_restart_recovers_commit_order(self):
        self.prepare_timeline()
        self.play(self.issue('i-cue', 'i', 'en'))
        self.restart()
        self.correct(NEW)
        events = self.collect()
        self.assertEqual([event['kind'] for event in events],
                         ['publication', 'airing', 'publication'])
        self.assertEqual([event['position'] for event in events], [1, 2, 3])

    def test_timeline_query_does_not_advance_business(self):
        self.prepare_timeline()
        cue = self.issue('thanks', 'i', 'en')
        self.gate.hold('play', ('reply', 'lookup'), self.session_id, 'thanks')
        self.assertEqual(self.play(cue)['status'], 'pending')
        self.gate.hold('correct', ('reply', 'lookup'), self.session_id, 'wall', 'e')
        self.assertEqual(self.correct(NEW)['status'], 'pending')
        self.collect()
        self.assertEqual(self.result('thanks')['status'], 'pending')
        self.assertEqual(self.correct(NEW)['status'], 'pending')
        self.assertEqual(self.post('/close', 409, session_id=self.session_id)['error'],
                         'correction_pending')
        self.gate.release('play', ('lookup',), self.session_id, 'thanks')
        self.gate.release('correct', ('reply', 'lookup'), self.session_id, 'wall', 'e')
        self.assertEqual(self.result('thanks')['status'], 'played')
        self.assertEqual(self.correct(NEW)['status'], 'confirmed')
        archive = self.post('/close', session_id=self.session_id)
        self.assertEqual(actual_order(archive['actuals']), [[1, 'i']])

    def test_unchanged_confirmation_adds_no_record(self):
        self.prepare_timeline()
        result = self.correct(OLD)
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(result['groups'], [])
        self.assertEqual([event['kind'] for event in self.collect()], ['publication'])

    def test_interleaved_reads_stay_on_common_snapshots(self):
        self.prepare_timeline()
        cues = [self.issue(f'cue-{line}', line, language)
                for line, language in [('i', 'en'), ('h', 'zh'), ('a', 'zh'), ('b', 'en')]]
        pages, errors, stop = [], [], Event()

        def reader():
            after = 0
            while not stop.is_set():
                try:
                    page = self.timeline(after=after, limit=2)
                except Exception as exc:  # noqa: BLE001 - collected for the main thread
                    errors.append(exc)
                    return
                pages.append((after, page['events']))
                after = page['next_after']

        thread = Thread(target=reader)
        thread.start()
        for cue in cues:
            self.play(cue)
        self.correct(NEW)
        stop.set()
        thread.join(timeout=10)
        self.assertEqual(errors, [])
        final = self.timeline(limit=100)['events']
        self.assertEqual(len(final), 6)
        self.assertTrue(pages)
        for after, events in pages:
            for offset, event in enumerate(events):
                self.assertEqual(event['position'], after + offset + 1)
                self.assertEqual(event, final[event['position'] - 1])

    def test_plain_session_business_as_usual(self):
        self.prepare()
        self.play(self.issue('a', 'a', 'zh'))
        self.correct(NEW)
        self.assertEqual(self.get('/timeline', 409, session_id=self.session_id)['error'],
                         'timeline_not_enabled')
        archive = self.post('/close', session_id=self.session_id)
        self.assertEqual(actual_order(archive['actuals']), [[1, 'a']])
        self.assertEqual(self.get('/timeline', 409, session_id=self.session_id)['error'],
                         'timeline_not_enabled')


class SnapshotTests(unittest.TestCase):
    def test_page_waits_for_continuous_prefix(self):
        editor = sqlite3.connect(':memory:')
        initialize_publications(editor)
        floor = sqlite3.connect(':memory:')
        initialize_airings(floor)
        release = json.dumps({'session_id': 's', 'proof_id': 'p', 'pairs': []})
        receipt = json.dumps({'session_id': 's', 'cue_id': 'c', 'status': 'played'})
        editor.execute("INSERT INTO timeline_publications VALUES (1, 's', NULL, NULL, ?)", (release,))
        floor.execute("INSERT INTO timeline_airings VALUES (2, 's', ?)", (receipt,))
        floor.execute("INSERT INTO timeline_airings VALUES (4, 's', ?)", (receipt,))
        page = read_timeline(editor, floor, 's', 0, 10)
        self.assertEqual([event['position'] for event in page['events']], [1, 2])
        self.assertEqual(page['next_after'], 2)
        editor.execute(
            "INSERT INTO timeline_publications VALUES (3, 's', 'wall', 'e', ?)", (release,))
        page = read_timeline(editor, floor, 's', 0, 10)
        self.assertEqual([event['position'] for event in page['events']], [1, 2, 3, 4])
        self.assertEqual(page['events'][2]['correction_id'], 'wall')
        self.assertEqual(page['events'][2]['group_id'], 'e')
        self.assertEqual(page['events'][3]['kind'], 'airing')
        self.assertEqual(page['next_after'], 4)
