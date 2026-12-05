"""Replay the original HTTP workflow at controlled exchange boundaries."""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from threading import Event, Lock

from dispatch.queries import request_json, running_http, sample_inputs
from tests.support import ExchangeGate, actual_order, endpoints


class PhaseGate(ExchangeGate):
    """Pause an existing callback until the test releases it."""

    def __init__(self):
        super().__init__()
        self._pauses = {}
        self._lock = Lock()

    @contextmanager
    def pause(self, operation, phase, *key):
        tag = (operation, phase, *key)
        entered, resume = Event(), Event()
        with self._lock:
            if tag in self._pauses:
                raise ValueError('phase already paused')
            self._pauses[tag] = (entered, resume)
        try:
            yield entered
        finally:
            resume.set()
            with self._lock:
                del self._pauses[tag]

    def __call__(self, operation, phase, key):
        with self._lock:
            paused = self._pauses.get((operation, phase, *key))
        if paused is not None:
            entered, resume = paused
            entered.set()
            if not resume.wait(timeout=12):
                raise TimeoutError('test did not release phase')
        return super().__call__(operation, phase, key)


OLD = [['a', 'b'], ['c', 'd'], ['e', 'f'], ['h', 'i']]
NEW = [['a', 'b'], ['c', 'd'], ['e', 'g'], ['h', 'i']]


def collect_timeline(call, session):
    """Fetch every resume record one record per page."""
    events, after = [], 0
    while True:
        page = call('GET', '/timeline', session_id=session, after=after, limit=1)
        assert page['next_after'] == after + len(page['events']), page
        events.extend(page['events'])
        if not page['events']:
            return events
        after = page['next_after']


def check_timeline(events, play_first, receipt, initial, final):
    """The three records follow the session's actual commit order."""
    assert [event['position'] for event in events] == [1, 2, 3], events
    kinds = [event['kind'] for event in events]
    assert kinds == (['publication', 'airing', 'publication'] if play_first
                     else ['publication', 'publication', 'airing']), kinds
    opening = events[0]
    assert 'correction_id' not in opening and 'group_id' not in opening, opening
    assert opening['release'] == initial, opening
    published = events[1] if play_first is False else events[2]
    assert published['correction_id'] == 'wall' and published['group_id'] == 'e', published
    assert published['release'] == final, published
    aired = events[1] if play_first else events[2]
    assert aired['receipt'] == receipt, aired
    return events


def replay(base, gate, *, play_first, timeline=False):
    def call(method, route, **values):
        status, result = request_json(base, method, route, values)
        if status != 200:
            raise AssertionError((method, route, status, result))
        return result

    session = 'talk'
    for line in sample_inputs()['lines']:
        call('POST', '/lines', **line)
    call('POST', '/proof', proof_id='proof', pairs=OLD)
    release_params = {'session_id': session, 'proof_id': 'proof'}
    if timeline:
        release_params['timeline'] = True
    initial = call('POST', '/release', **release_params)
    assert endpoints(initial['pairs']) == OLD
    call('POST', '/open', session_id=session)
    cue = {'session_id': session, 'cue_id': 'thanks', 'line_id': 'i', 'language': 'en'}
    call('POST', '/cue', **cue)
    correction = {'session_id': session, 'correction_id': 'wall', 'pairs': NEW}
    gate_key = (session, 'wall', 'e')
    gate.hold('correct', ('reply', 'lookup'), *gate_key)

    def correct():
        return call('POST', '/correct', **correction)

    def air():
        official = call('GET', '/release', session_id=session)
        receipt = call('POST', '/play', **cue)
        assert receipt['status'] == 'played', receipt
        return official, receipt

    if play_first:
        with ThreadPoolExecutor(max_workers=1) as worker:
            with gate.pause('correct', 'reply', *gate_key) as entered:
                pending_call = worker.submit(correct)
                if not entered.wait(timeout=5):
                    raise AssertionError('correction did not reach its reply phase')
                at_air, receipt = air()
            pending = pending_call.result(timeout=12)
    else:
        pending = correct()
    assert pending['status'] == 'pending', pending
    assert endpoints(call('GET', '/release', session_id=session)['pairs']) == OLD
    gate.release('correct', ('reply', 'lookup'), *gate_key)
    confirmed = correct()
    assert confirmed['status'] == 'confirmed', confirmed
    if not play_first:
        at_air, receipt = air()
    assert endpoints(at_air['pairs']) == (OLD if play_first else NEW)
    final = call('GET', '/release', session_id=session)
    assert endpoints(final['pairs']) == NEW
    actuals = call('GET', '/actuals', session_id=session)['actuals']
    assert actual_order(actuals) == [[1, 'i']], actuals
    assert receipt == call('GET', '/result', session_id=session, cue_id='thanks')
    outcome = {'initial': initial, 'official_at_airing': at_air, 'final': final,
               'actuals': actuals, 'receipt': receipt, 'confirmation': confirmed}
    if timeline:
        events = collect_timeline(call, session)
        outcome['events'] = check_timeline(events, play_first, receipt, initial, final)
    return outcome


def run_order(play_first, timeline=False):
    gate = PhaseGate()
    with TemporaryDirectory(prefix='lecture-timeline-example-') as directory:
        with running_http(directory, allow=gate) as base:
            return replay(base, gate, play_first=play_first, timeline=timeline)


def main():
    first = run_order(True)
    second = run_order(False)
    for field in ('initial', 'final', 'actuals', 'receipt', 'confirmation'):
        assert first[field] == second[field], field
    assert first['official_at_airing'] != second['official_at_airing']
    resumed_first = run_order(True, timeline=True)
    resumed_second = run_order(False, timeline=True)
    for field in ('initial', 'final', 'actuals', 'receipt', 'confirmation'):
        assert resumed_first[field] == resumed_second[field], field
    assert resumed_first['official_at_airing'] != resumed_second['official_at_airing']
    print(json.dumps({
        'play_then_confirm': endpoints(first['official_at_airing']['pairs']),
        'confirm_then_play': endpoints(second['official_at_airing']['pairs']),
        'final': endpoints(first['final']['pairs']),
        'actuals': actual_order(first['actuals']),
        'timeline_play_then_confirm': [event['kind'] for event in resumed_first['events']],
        'timeline_confirm_then_play': [event['kind'] for event in resumed_second['events']],
    }, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
