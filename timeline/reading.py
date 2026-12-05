"""Merge the two stores' resume events into one continuous per-session feed."""
import json


def _committed_events(editor, floor):
    """Events on the continuous prefix of the shared commit order.

    Tokens are assigned under one lock and committed in that order, so the
    committed events at any moment form a prefix of the token order. A gap
    means a later commit is still in flight; events past the gap belong to a
    later snapshot and become visible on a later read.
    """
    events = []
    for token, session_id, correction_id, group_id, release in editor.execute('''
        SELECT token, session_id, correction_id, group_id, release FROM timeline_publications
    '''):
        events.append((token, session_id, correction_id, group_id, release, None))
    for token, session_id, receipt in floor.execute('''
        SELECT token, session_id, receipt FROM timeline_airings
    '''):
        events.append((token, session_id, None, None, None, receipt))
    events.sort(key=lambda event: event[0])
    committed = []
    for expected, event in enumerate(events, 1):
        if event[0] != expected:
            break
        committed.append(event)
    return committed


def read_timeline(editor, floor, session_id, after, limit):
    """One page of the session's resume record at a common read snapshot."""
    committed = _committed_events(editor, floor)
    own = [event for event in committed if event[1] == session_id]
    page = own[after:after + limit]
    events = []
    for position, (token, _, correction_id, group_id, release, receipt) in enumerate(page, after + 1):
        if release is not None:
            event = {'position': position, 'kind': 'publication', 'release': json.loads(release)}
            if correction_id is not None:
                event['correction_id'] = correction_id
                event['group_id'] = group_id
        else:
            event = {'position': position, 'kind': 'airing', 'receipt': json.loads(receipt)}
        events.append(event)
    return {'events': events, 'next_after': after + len(page)}
