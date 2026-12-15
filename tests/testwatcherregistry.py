"""Tests for the identity-indexed watcher lists behind ``param.watchers``."""
import copy
import gc
import pickle
import random
import sys
import threading
import weakref

import param
import pytest

from param._watchers import (
    _LOCK, _LOCKS, _WatcherList, _WatcherSequence, _WatcherStore, _WatchersView,
    _remove_watchers, _watcher_registered,
)
from param.parameterized import Watcher


class P(param.Parameterized):
    a = param.Number(0)
    b = param.Number(0)


class Recorder:
    """Callable that appends its label to a shared log when called."""

    def __init__(self, log, label):
        self.log = log
        self.label = label

    def __call__(self, *events):
        self.log.append(self.label)

    def __repr__(self):
        return f'Recorder({self.label!r})'


def watch_labels(obj, labels, name='a', **kwargs):
    log = []
    return log, [obj.param.watch(Recorder(log, label), name, **kwargs) for label in labels]


def dispatch(obj, log, name='a'):
    log.clear()
    setattr(obj, name, getattr(obj, name) + 1)
    return list(log)


def value_list(obj, name='a'):
    # The indexed list as Param holds it, behind the param.watchers view.
    return obj._param__private.watchers[name]['value']


def contents(lst):
    # Live watchers of a list Param holds, which may carry tombstones.
    return [w for w in lst if w is not None]


def view_list(obj, name='a'):
    return obj.param.watchers[name]['value']


class FalseyOwner(P):

    def __bool__(self):
        return False

    def __len__(self):
        return 0


class OddEqOwner(P):

    def __eq__(self, other):
        raise TypeError('ambiguous comparison')

    __hash__ = P.__hash__


def test_registry_lists_are_lists():
    p = P()
    w = p.param.watch(print, 'a')
    lst = value_list(p)
    assert isinstance(lst, list)
    assert type(lst) is _WatcherList
    assert lst == [w]
    assert p.param.watchers == {'a': {'value': [w]}}


def test_class_and_what_watchers_use_plain_lists():
    # Parameter.watchers is a public dict anyone holding the Parameter may
    # change, so its lists stay plain lists, searched by identity.
    w = P.param.watch(print, 'a')
    try:
        assert type(P.param['a'].watchers['value']) is list
        assert _watcher_registered(w)
    finally:
        P.param.unwatch(w)
    assert not _watcher_registered(w)

    p = P()
    w = p.param.watch(print, 'a', what='bounds')
    assert type(p.param['a'].watchers['bounds']) is list
    assert _watcher_registered(w)
    p.param.unwatch(w)
    assert p.param['a'].watchers['bounds'] == []


def test_order_preserved_through_removals():
    p = P()
    log, ws = watch_labels(p, range(10))
    for i in (0, 9, 4, 5):
        p.param.unwatch(ws[i])
    assert dispatch(p, log) == [1, 2, 3, 6, 7, 8]
    ws.append(p.param.watch(Recorder(log, 10), 'a'))
    p.param.unwatch(ws[2])
    assert dispatch(p, log) == [1, 3, 6, 7, 8, 10]


def test_precedence_sort_is_stable():
    p = P()
    log = []
    for label, prec in [('x', 2), ('y', 1), ('z', 2), ('u', 0), ('v', 1)]:
        p.param.watch(Recorder(log, label), 'a', precedence=prec)
    assert dispatch(p, log) == ['u', 'y', 'v', 'x', 'z']


def test_duplicate_registration():
    p = P()
    log, (w1, w2) = watch_labels(p, ['x', 'y'])
    p.param._register_watcher('append', w1)
    assert contents(value_list(p)) == [w1, w2, w1]
    assert dispatch(p, log) == ['x', 'y', 'x']
    p.param.unwatch(w1)
    assert contents(value_list(p)) == [w2, w1]
    assert _watcher_registered(w1)
    p.param.unwatch(w1)
    assert contents(value_list(p)) == [w2]
    assert not _watcher_registered(w1)
    p.param.unwatch(w1)
    assert contents(value_list(p)) == [w2]


def test_duplicate_after_index_built():
    p = P()
    log, ws = watch_labels(p, range(5))
    p.param.unwatch(ws[4])
    p.param._register_watcher('append', ws[1])
    p.param._register_watcher('append', ws[3])
    assert dispatch(p, log) == [0, 1, 2, 3, 1, 3]
    p.param.unwatch(ws[1])
    assert dispatch(p, log) == [0, 2, 3, 1, 3]
    p.param.unwatch(ws[3])
    p.param.unwatch(ws[3])
    assert dispatch(p, log) == [0, 2, 1]


def test_unwatch_removes_that_object_not_an_equal_one():
    p = P()
    log, (w1, x) = watch_labels(p, ['w', 'x'])
    w2 = Watcher(*w1)
    assert w2 == w1 and w2 is not w1
    p.param._register_watcher('append', w2)
    p.param.unwatch(w2)
    assert value_list(p)[0] is w1
    assert contents(value_list(p)) == [w1, x]


def test_unwatch_matches_rebuilt_watcher_by_fields():
    p = P()
    _, (w,) = watch_labels(p, ['w'])
    p.param.unwatch(Watcher(*w))
    assert contents(value_list(p)) == []


def test_unwatch_missing_is_noop():
    p = P()
    _, (w, x) = watch_labels(p, ['w', 'x'])
    p.param.unwatch(w)
    p.param.unwatch(w)
    assert contents(value_list(p)) == [x]


@pytest.mark.parametrize('owner_cls', [FalseyOwner, OddEqOwner])
def test_unusual_owner_removal(owner_cls):
    o = owner_cls()
    log, ws = watch_labels(o, range(4))
    ws[2].remove()
    o.param.unwatch(ws[0])
    assert dispatch(o, log) == [1, 3]
    _remove_watchers(ws)
    assert dispatch(o, log) == []
    assert not any(_watcher_registered(w) for w in ws)


def test_unwatch_foreign_watcher_never_compares_owners():
    a, b = OddEqOwner(), OddEqOwner()
    wa = a.param.watch(print, 'a')
    wb = b.param.watch(print, 'a')
    b.param.unwatch(wa)
    assert value_list(b) == [wb]
    assert value_list(a) == [wa]


@pytest.mark.parametrize('owner_cls', [FalseyOwner, OddEqOwner])
def test_unusual_owner_class_watcher(owner_cls):
    w = owner_cls.param.watch(print, 'a')
    w.remove()
    assert owner_cls.param['a'].watchers['value'] == []


def test_reverse_changes_dispatch_order():
    p = P()
    log, ws = watch_labels(p, range(4))
    p.param.unwatch(ws[3])  # build the index
    value_list(p).reverse()
    assert dispatch(p, log) == [2, 1, 0]
    p.param.unwatch(ws[1])
    assert dispatch(p, log) == [2, 0]
    assert _watcher_registered(ws[2]) and not _watcher_registered(ws[1])


@pytest.mark.parametrize('mutate', [
    lambda lst, ws, extra: lst.reverse(),
    lambda lst, ws, extra: lst.__setitem__(slice(1, 3), [extra]),
    lambda lst, ws, extra: lst.__setitem__(1, extra),
    lambda lst, ws, extra: lst.__setitem__(slice(None), [extra, *ws[::-1]]),
    lambda lst, ws, extra: lst.insert(0, extra),
    lambda lst, ws, extra: lst.append(extra),
    lambda lst, ws, extra: lst.extend([extra]),
    lambda lst, ws, extra: lst.remove(ws[2]),
    lambda lst, ws, extra: lst.pop(0),
    lambda lst, ws, extra: lst.pop(),
    lambda lst, ws, extra: lst.__delitem__(slice(0, 2)),
    lambda lst, ws, extra: lst.__delitem__(0),
    lambda lst, ws, extra: lst.sort(key=lambda w: -w.fn.label),
    lambda lst, ws, extra: lst.clear(),
    lambda lst, ws, extra: (lst.insert(0, extra), lst.pop()),
], ids=lambda f: None)
@pytest.mark.parametrize('index_built', [False, True])
def test_mutation_through_view(mutate, index_built):
    p = P()
    log, ws = watch_labels(p, range(5))
    extra = Watcher(*ws[0])._replace(fn=Recorder(log, 99))
    if index_built:
        p.param.unwatch(ws[4])
        p.param._register_watcher('append', ws[4])
        value_list(p)._index()
        assert value_list(p)._slots is not None
    lst = view_list(p)
    assert type(lst) is _WatcherSequence
    mutate(lst, ws, extra)
    model = list(lst)
    assert type(value_list(p)) is _WatcherList
    assert dispatch(p, log) == [w.fn.label for w in model]
    for w in [extra, *ws]:
        assert _watcher_registered(w) is any(x is w for x in model)
    for w in [ws[3], extra, ws[0], ws[4]]:
        p.param.unwatch(w)
        for i, x in enumerate(model):
            if x is w:
                del model[i]
                break
        assert list(lst) == model
    assert dispatch(p, log) == [w.fn.label for w in model]


def test_random_operations_match_plain_list():
    rng = random.Random(1234)
    p = P()
    log = []
    lst = None
    model = []
    live = []
    for step in range(3000):
        op = rng.random()
        if op < 0.45 or not live:
            w = p.param.watch(Recorder(log, step), 'a')
            model.append(w)
            live.append(w)
        elif op < 0.9:
            w = live.pop(rng.randrange(len(live)))
            p.param.unwatch(w)
            model.remove(w)
        elif op < 0.95:
            p.param.unwatch(Watcher(*model[0])._replace(fn=Recorder(log, -1)))
        elif op < 0.97:
            value_list(p).reverse()
            model.reverse()
        else:
            w = rng.choice(live)
            assert _watcher_registered(w)
        lst = value_list(p)
        assert len(contents(lst)) == len(model)
    assert all(a is b for a, b in zip(contents(lst), model))
    assert dispatch(p, log) == [w.fn.label for w in model]


def test_bulk_removal():
    p, q = P(), P()
    log, ws = watch_labels(p, range(50))
    qlog, qs = watch_labels(q, range(20), name='b')
    both = p.param.watch(Recorder(log, 'ab'), ['a', 'b'])
    drop = ws[::3] + qs[1::2] + [both, both, Watcher(*ws[1])]
    _remove_watchers(drop)
    expected = [w for i, w in enumerate(ws) if i % 3 and i != 1]
    assert contents(value_list(p)) == expected
    assert contents(value_list(p, 'b')) == []
    assert contents(value_list(q, 'b')) == qs[::2]
    assert dispatch(p, log) == [w.fn.label for w in expected]
    _remove_watchers(ws)
    assert contents(value_list(p)) == []


def test_bulk_removal_with_duplicates():
    p = P()
    log, ws = watch_labels(p, range(10))
    p.param._register_watcher('append', ws[2])
    _remove_watchers(ws[:9])
    assert contents(value_list(p)) == [ws[9], ws[2]]
    assert dispatch(p, log) == [9, 2]


def test_rx_unwatch_list():
    p = P()
    calls = []
    expr = p.param.a.rx() + p.param.b.rx()
    watchers = expr.rx.watch(calls.append)
    p.a = 1
    expr.rx.unwatch(watchers)
    p.a = 2
    assert calls == [1]


def test_dynamic_dependency_rewatch():
    class Sub(param.Parameterized):
        x = param.Number(0)

    class Outer(param.Parameterized):
        sub = param.ClassSelector(class_=Sub)
        count = param.Integer(0)

        @param.depends('sub.x', watch=True)
        def _bump(self):
            self.count += 1

    s1, s2 = Sub(), Sub()
    o = Outer(sub=s1)
    o.sub = s2
    s1.x = 1
    assert o.count == 0
    assert value_list(s1, 'x') == []
    s2.x = 1
    assert o.count == 1


def test_ref_rewatch():
    class Target(param.Parameterized):
        a = param.Number(0, allow_refs=True)
        b = param.Number(0, allow_refs=True)

    src, other = P(), P()
    tgt = Target(a=src.param.a, b=src.param.b)
    src.a = 3
    assert tgt.a == 3
    tgt.a = other.param.a
    assert value_list(src) == []
    assert value_list(src, 'b') != []
    src.b = 2
    assert tgt.b == 2
    other.a = 5
    assert tgt.a == 5


def test_deepcopy_and_pickle_keep_watchers_and_registry():
    p = PickleOwner()
    w = p.param.watch(p.cb, 'a')
    for clone in (copy.deepcopy(p), pickle.loads(pickle.dumps(p))):
        lst = value_list(clone)
        assert type(lst) is _WatcherList
        assert len(lst) == 1 and lst[0].inst is clone
        clone.a = 1
        assert clone.calls == 1
        clone.param.unwatch(lst[0])
        assert value_list(clone) == []
    assert contents(value_list(p)) == [w]


def test_pickle_stores_plain_lists():
    p = PickleOwner()
    p.param.watch(p.cb, 'a')
    data = pickle.dumps(p)
    assert b'_WatcherList' not in data
    assert type(copy.copy(value_list(p))) is list
    assert type(copy.deepcopy(value_list(p))) is list
    assert type(pickle.loads(pickle.dumps(value_list(p)))) is list


class PickleOwner(P):
    calls = param.Integer(0)

    def cb(self, event):
        self.calls += 1


def test_setstate_upgrades_plain_lists():
    p = PickleOwner()
    p.param.watch(p.cb, 'a')
    state = p.__getstate__()
    state['_param__private'].watchers = {'a': {'value': list(value_list(p))}}
    clone = PickleOwner.__new__(PickleOwner)
    clone.__setstate__(state)
    assert type(value_list(clone)) is _WatcherList


def test_watchers_setter_copies_into_indexed_lists():
    p = P()
    log, (w,) = watch_labels(p, ['w'])
    given = {'a': {'value': [w]}}
    p.param.watchers = given
    assert dispatch(p, log) == ['w']
    x = p.param.watch(Recorder(log, 'x'), 'a')
    assert type(p._param__private.watchers) is _WatcherStore
    assert type(value_list(p)) is _WatcherList
    assert given == {'a': {'value': [w]}}
    given['a']['value'].clear()
    assert dispatch(p, log) == ['w', 'x']
    assert _watcher_registered(x)
    p.param.unwatch(w)
    assert dispatch(p, log) == ['x']
    _remove_watchers([x])
    assert p.param.watchers == {'a': {'value': []}}
    p.param.watchers = {}
    p.param.watch(Recorder(log, 'y'), 'a')
    assert dispatch(p, log) == ['y']


def test_unwatch_creates_entries_like_before():
    p = P()
    w = p.param.watch(print, 'a')
    p.param.unwatch(w)
    q = P()
    q.param.unwatch(w)
    assert p.param.watchers == {'a': {'value': []}}
    assert q.param.watchers == {'a': {'value': []}}


# Downstream patterns: each mirrors how a HoloViz package reads or
# mutates the structure directly.

def test_panel_config_get_and_call():
    # panel/config.py: self.param.watchers.get(attr, {}).get('value', [])
    p = P()
    log, _ = watch_labels(p, ['x', 'y'])
    for w in p.param.watchers.get('a', {}).get('value', []):
        w.fn()
    assert log == ['x', 'y']
    assert p.param.watchers.get('b', {}).get('value', []) == []


def test_panel_pane_iterates_all_watchers():
    # panel/pane/base.py, panel/io/embed.py, panel-flowdash editor.py
    p = P()
    wa = p.param.watch(print, 'a')
    wb = p.param.watch(print, 'b', what='value')
    found = [w for pwatchers in p.param.watchers.values()
             for awatchers in pwatchers.values() for w in awatchers]
    assert found == [wa, wb]


def test_panel_embed_value_membership():
    # panel/io/embed.py: Watcher(*link[:-4]) in widget.param.watchers[pname]['value']
    p = P()
    w = p.param.watch(print, 'a')
    assert Watcher(*w) in p.param.watchers['a']['value']


def test_pmui_reverse_in_place_changes_dispatch():
    # panel-material-ui layout/base.py and panel layout/base.py:
    # self.param.watchers['objects']['value'].reverse()
    p = P()
    log, ws = watch_labels(p, ['first', 'second', 'third'])
    p.param.watchers['a']['value'].reverse()
    assert dispatch(p, log) == ['third', 'second', 'first']
    p.param.unwatch(ws[2])
    assert dispatch(p, log) == ['second', 'first']


def test_lumen_name_membership():
    # lumen/views/base.py: 'selection_expr' in self.param.watchers
    p = P()
    assert 'a' not in p.param.watchers
    p.param.watch(print, 'a')
    assert 'a' in p.param.watchers


def test_holoviews_assigns_parameters_watchers_attribute():
    # holoviews/annotators.py: self.param._watchers = []
    p = P()
    log, _ = watch_labels(p, ['x'])
    p.param._watchers = []
    assert dispatch(p, log) == ['x']


def test_panel_document_resets_watchers():
    # panel/io/document.py: pane.param.watchers = {}
    p = P()
    log, _ = watch_labels(p, ['x'])
    p.param.watchers = {}
    assert dispatch(p, log) == []
    assert p.param.watchers == {}


def test_counting_watchers_for_leak_checks():
    # pmui, panel-flowdash and lumen tests count watchers this way.
    p = P()
    ws = [p.param.watch(print, 'a') for _ in range(5)]
    _remove_watchers(ws[:2])
    assert len(p.param.watchers.get('a', {}).get('value', [])) == 3
    assert sum(len(w) for kinds in p.param.watchers.values() for w in kinds.values()) == 3


def test_param_watchers_is_a_live_view():
    p = P()
    w = p.param.watch(print, 'a')
    lst = value_list(p)
    view = p.param.watchers
    assert type(view) is _WatchersView
    assert type(p._param__private.watchers) is _WatcherStore and value_list(p) is lst
    assert view == {'a': {'value': [w]}} and {'a': {'value': [w]}} == view
    assert view['a'] == {'value': [w]} and view['a']['value'] == [w]
    assert view != {'a': {'value': []}}
    assert repr(view) == repr({'a': {'value': [w]}})
    assert list(view) == ['a'] and len(view) == 1 and dict(view.items())['a']['value'] == [w]
    with pytest.raises(KeyError):
        view['b']
    with pytest.raises(KeyError):
        view['a']['bounds']
    # Registrations made after reading show up in the same view.
    x = p.param.watch(print, 'b')
    assert view['b']['value'] == [x]
    p.param.unwatch(w)
    assert view['a']['value'] == [] and not view['a']['value']
    # The setter replaces the store, and existing views follow it.
    seq = view['b']['value']
    p.param.watchers = {}
    assert view == {} and len(seq) == 0 and list(seq) == []


def test_view_mappings_are_read_only():
    p = P()
    log, (w, x) = watch_labels(p, ['w', 'x'])
    for _ in range(10):
        p.param.watch(print, 'a')
    view = p.param.watchers
    for mapping, key in ((view, 'a'), (view['a'], 'value')):
        with pytest.raises(TypeError):
            mapping[key] = {}
        with pytest.raises(TypeError):
            del mapping[key]
        for method in ('pop', 'popitem', 'setdefault', 'update', 'clear'):
            assert not hasattr(mapping, method)
    assert len(view['a']['value']) == 12
    assert dispatch(p, log) == ['w', 'x']
    # The registrations are replaced through the whole-property setter.
    given = [x, w]
    p.param.watchers = {'a': {'value': given}}
    assert type(value_list(p)) is _WatcherList and value_list(p) is not given
    assert dispatch(p, log) == ['x', 'w']
    p.param.unwatch(w)
    assert dispatch(p, log) == ['x'] and given == [x, w]


def test_view_sequence_reads_like_a_list():
    p = P()
    _, ws = watch_labels(p, range(12))
    p.param.unwatch(ws[3])
    p.param.unwatch(ws[7])
    live = [w for i, w in enumerate(ws) if i not in (3, 7)]
    seq = view_list(p)
    assert value_list(p)._dead == 2
    assert len(seq) == 10 and list(seq) == live and list(reversed(seq)) == live[::-1]
    assert seq[0] is live[0] and seq[-1] is live[-1] and seq[3] is live[3]
    assert seq[2:5] == live[2:5]
    assert seq.index(live[4]) == 4 and seq.count(live[4]) == 1
    assert Watcher(*live[1]) in seq and ws[3] not in seq
    assert seq.copy() == live and type(seq.copy()) is list
    assert seq == view_list(p) and seq != live[:-1]
    assert repr(seq) == repr(live)
    with pytest.raises(TypeError):
        hash(seq)
    with pytest.raises(TypeError):
        seq *= 2


def test_unwatch_after_reading_watchers_uses_the_index():
    p = P()
    ws = [p.param.watch(print, 'a') for _ in range(50)]
    for _ in p.param.watchers['a']['value']:
        pass
    p.param.unwatch(ws[10])
    lst = value_list(p)
    assert lst._slots is not None and lst._dead == 1
    _remove_watchers(ws[20:30])
    assert lst._slots is not None and len(view_list(p)) == 39


def test_same_setter_dict_on_two_owners_stays_independent():
    p, q = P(), P()
    shared = {'a': {'value': []}}
    p.param.watchers = shared
    q.param.watchers = shared
    a = p.param.watch(print, 'a')
    b = q.param.watch(print, 'a')
    assert p.param.watchers == {'a': {'value': [a]}}
    assert q.param.watchers == {'a': {'value': [b]}}
    assert shared == {'a': {'value': []}}


@pytest.mark.parametrize('roundtrip', [copy.deepcopy, lambda p: pickle.loads(pickle.dumps(p))])
def test_saved_view_follows_copies(roundtrip):
    p = PickleOwner()
    p.param.watch(p.cb, 'a')
    p.saved = p.param.watchers
    clone = roundtrip(p)
    assert type(clone.saved) is _WatchersView and clone.saved == clone.param.watchers
    assert clone.saved['a']['value'][0].inst is clone
    clone.a += 1
    assert clone.calls == 1
    clone.saved['a']['value'].clear()
    clone.a += 1
    assert clone.calls == 1
    assert len(p.param.watchers['a']['value']) == 1


def test_view_pickles_and_copies_by_owner():
    p = PickleOwner()
    w = p.param.watch(p.cb, 'a')
    assert copy.copy(p.param.watchers)['a']['value'] == [w]
    assert copy.copy(view_list(p)) == [w]


@pytest.mark.parametrize('roundtrip', [copy.deepcopy, lambda p: pickle.loads(pickle.dumps(p))])
def test_copies_unwatch_rebuilt_watchers(roundtrip):
    p = PickleOwner()
    p.param.watch(p.cb, 'a')
    clone = roundtrip(p)
    w, = clone.param.watchers['a']['value']
    clone.param.unwatch(w)
    assert clone.param.watchers['a']['value'] == []


@pytest.mark.parametrize('mutate', [
    lambda lst, extra: lst.reverse(),
    lambda lst, extra: lst.insert(1, extra),
    lambda lst, extra: lst.__setitem__(0, extra),
    lambda lst, extra: lst.__setitem__(slice(1, 3), [extra]),
    lambda lst, extra: lst.__delitem__(1),
    lambda lst, extra: lst.pop(0),
    lambda lst, extra: lst.remove(lst[2]),
    lambda lst, extra: lst.sort(key=lambda w: -w.fn.label),
    lambda lst, extra: lst.append(extra),
    lambda lst, extra: lst.extend([extra, extra]),
    lambda lst, extra: lst.__iadd__([extra]),
    lambda lst, extra: lst.__imul__(2),
    lambda lst, extra: lst.clear(),
], ids=lambda f: None)
def test_indexed_list_tracks_list_methods(mutate):
    # Changes through the list's methods keep the index of a list that only
    # Param holds correct.
    p = P()
    log, ws = watch_labels(p, range(14))
    extra = Watcher(*ws[0])._replace(fn=Recorder(log, 99))
    lst = value_list(p)
    p.param.unwatch(ws[13])
    p.param.unwatch(ws[7])
    assert lst._slots is not None and lst._dead == 1
    mutate(lst, extra)
    model = contents(lst)
    for w in [ws[3], extra, ws[0], ws[4], ws[1]]:
        assert _watcher_registered(w) is any(x is w for x in model)
        p.param.unwatch(w)
        for i, x in enumerate(model):
            if x is w:
                del model[i]
                break
        assert len(contents(lst)) == len(model) and all(a is b for a, b in zip(contents(lst), model))
    assert dispatch(p, log) == [w.fn.label for w in model]


def test_view_copy_ahead_removes_first_occurrence():
    p = P()
    log, (a, m, b, tail) = watch_labels(p, ['a', 'm', 'b', 'tail'])
    p.param.unwatch(tail)
    lst = view_list(p)
    lst[0] = b
    b.remove()
    assert [w.fn.label for w in lst] == ['m', 'b']
    assert dispatch(p, log) == ['m', 'b']


def test_view_identity_before_equal_watcher():
    # The identical watcher is removed even when an equal one comes first.
    p = P()
    log, (a, m) = watch_labels(p, ['a', 'm'])
    lst = view_list(p)
    equal = Watcher(*a)
    lst[:] = [equal, m, a]
    a.remove()
    assert len(lst) == 2 and lst[0] is equal and lst[1] is m


def test_setter_list_removes_identity_first():
    p = P()
    log, (a, b) = watch_labels(p, ['a', 'b'])
    equal = Watcher(*b)
    plain = [equal, a, b]
    p.param.watchers = {'a': {'value': plain}}
    b.remove()
    lst = view_list(p)
    assert len(lst) == 2 and lst[0] is equal and lst[1] is a
    Watcher(*a).remove()
    assert len(lst) == 1 and lst[0] is equal
    assert len(plain) == 3


def test_watchers_setter_accepts_tuples_for_dispatch():
    p = P()
    log, (w,) = watch_labels(p, ['w'])
    p.param.watchers = {'a': {'value': (w,)}}
    assert dispatch(p, log) == ['w']


@pytest.mark.parametrize('n', [4, 40])
@pytest.mark.parametrize('view', [False, True])
def test_bulk_removal_fallback_in_request_order(n, view):
    # [a, b, m, a] with a and b equal: removing [Watcher(*a), a] one at a
    # time removes the first a by fields, then the other a by identity.
    p = P()
    log = []
    a = p.param.watch(Recorder(log, 'a'), 'a')
    b = Watcher(*a)
    m = p.param.watch(Recorder(log, 'm'), 'a')
    filler = [p.param.watch(Recorder(log, i), 'a') for i in range(n)]
    lst = view_list(p) if view else value_list(p)
    lst[:] = [a, b, m, a, *filler]
    expected = [b, m, *filler[1::2]]
    _remove_watchers([Watcher(*a), a, *filler[::2]])
    assert len(contents(lst)) == len(expected) and all(x is y for x, y in zip(contents(lst), expected))


@pytest.mark.parametrize('view', [False, True])
def test_bulk_removal_matches_sequential(view):
    rng = random.Random(7)
    for _ in range(20):
        p, q = P(), P()
        log, wp = watch_labels(p, range(60))
        _, wq = watch_labels(q, range(60))
        lst = view_list(p) if view else value_list(p)
        if rng.random() < 0.5:
            p.param.unwatch(wp[-1])
            p.param._register_watcher('append', wp[-1])
        for _ in range(10):
            lst.insert(rng.randrange(len(lst)), rng.choice(wp))
        drop = rng.sample(wp, 30) + [Watcher(*w) for w in rng.sample(wp, 5)]
        rng.shuffle(drop)
        expected = list(lst)
        for w in drop:
            i = next((i for i, x in enumerate(expected) if x is w), None)
            if i is None:
                i = next((i for i, x in enumerate(expected) if x == w), None)
            if i is not None:
                del expected[i]
        before_q = contents(value_list(q))
        _remove_watchers(drop)
        assert len(contents(lst)) == len(expected) and all(x is y for x, y in zip(contents(lst), expected))
        assert contents(value_list(q)) == before_q
        assert dispatch(p, log) == [w.fn.label for w in expected]


@pytest.mark.parametrize('view', [False, True])
@pytest.mark.parametrize('seed', [0, 1, 2])
def test_concurrent_removal_keeps_other_watchers(seed, view):
    p = P()
    ws = [p.param.watch(lambda *events: None, 'a') for _ in range(2000)]
    lst = view_list(p) if view else value_list(p)
    shuffled = list(ws)
    random.Random(seed).shuffle(shuffled)
    removed = shuffled[:1600]
    barrier = threading.Barrier(4)

    def work(t):
        barrier.wait()
        for w in removed[t::4]:
            w.remove()

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, args=(t,)) for t in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    gone = {id(w) for w in removed}
    expected = [w for w in ws if id(w) not in gone]
    assert len(contents(lst)) == len(expected) and all(x is y for x, y in zip(contents(lst), expected))


def test_reverse_order_removal_frees_tail_slots():
    p = P()
    ws = [p.param.watch(print, 'a') for _ in range(200)]
    lst = value_list(p)
    p.param.unwatch(ws[-1])
    assert lst._slots is not None
    for w in reversed(ws[:-1]):
        p.param.unwatch(w)
        assert not lst._dead
    assert lst == [] and lst._slots == {}


def test_membership_miss_keeps_index():
    p = P()
    ws = [p.param.watch(print, 'a') for _ in range(50)]
    p.param.unwatch(ws[10])
    lst = value_list(p)
    slots = lst._slots
    assert slots is not None
    assert not _watcher_registered(ws[10])
    assert not _watcher_registered(Watcher(*ws[1]))
    assert lst._slots is slots


class Q(param.Parameterized):
    a = param.Number(0, bounds=(-1e9, 1e9))


def test_class_level_plain_lists_tolerate_direct_mutation():
    Q.param.a.watchers.pop('value', None)
    log = []
    a, m, b, tail = (Q.param.watch(Recorder(log, n), 'a') for n in ['a', 'm', 'b', 'tail'])
    try:
        tail.remove()
        lst = Q.param.a.watchers['value']
        list.__setitem__(lst, 0, b)
        b.remove()
        assert [w.fn.label for w in lst] == ['m', 'b']
    finally:
        Q.param.a.watchers.pop('value', None)


def test_metadata_plain_lists_tolerate_direct_mutation():
    q = Q()
    log = []
    a, m, b, tail = (q.param.watch(Recorder(log, n), 'a', 'bounds') for n in ['a', 'm', 'b', 'tail'])
    tail.remove()
    lst = q.param.a.watchers['bounds']
    list.__setitem__(lst, 0, b)
    b.remove()
    assert [w.fn.label for w in lst] == ['m', 'b']


def test_concurrent_first_read_keeps_registration():
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(200):
            q = Q()
            calls = []
            barrier = threading.Barrier(3)
            seen = []

            def read():
                barrier.wait()
                seen.append(q.param.watchers)

            def register():
                barrier.wait()
                q.param.watch(lambda *e: calls.append(1), 'a')

            threads = [threading.Thread(target=f) for f in (read, read, register)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert seen[0] == seen[1] == q.param.watchers
            assert len(seen[0]['a']['value']) == 1
            q.a = 1
            assert calls == [1]
    finally:
        sys.setswitchinterval(interval)


def test_watchers_setter_accepts_mapping_for_dispatch():
    p = P()
    log, (w,) = watch_labels(p, ['w'])
    p.param.watchers = {'a': {'value': {w: None}}}
    assert dispatch(p, log) == ['w']


@pytest.mark.parametrize('order', ['front', 'middle', 'random'])
def test_removal_leaves_order_and_dispatch(order):
    p = P()
    log, ws = watch_labels(p, range(300))
    drop = {'front': ws[:250], 'middle': ws[50:250], 'random': random.Random(3).sample(ws, 250)}[order]
    lst = value_list(p)
    for w in drop:
        p.param.unwatch(w)
    keep = [w for w in ws if w not in drop]
    assert contents(lst) == keep
    raw, slots = list.copy(lst), lst._slots
    assert dispatch(p, log) == [w.fn.label for w in keep]
    # Dispatch skips tombstones in its own copy: the shared list and its
    # index are left as they were.
    assert lst._slots is slots
    assert list.__len__(lst) == len(raw) and all(a is b for a, b in zip(lst, raw))


class R(param.Parameterized):
    a = param.Parameter(0)


def _set_code(marker):
    import inspect
    # Parameter.__set__ is wrapped by instance_descriptor.
    fn = next(
        c.cell_contents for c in param.Parameter.__set__.__closure__
        if inspect.isfunction(c.cell_contents)
    )
    lines, start = inspect.getsourcelines(fn)
    offset = next(i for i, line in enumerate(lines) if marker in line)
    return fn.__code__, start + offset


def _set_pausing_at(obj, marker, action):
    """Set ``obj.a`` and run ``action`` once when ``__set__`` reaches ``marker``."""
    code, line = _set_code(marker)
    hits = []

    def local(frame, event, arg):
        if event == 'line' and frame.f_lineno == line and not hits:
            hits.append(line)
            action()
        return local

    def tracer(frame, event, arg):
        return local if frame.f_code is code else None

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        obj.a = 1
    finally:
        sys.settrace(old)
    assert hits


@pytest.mark.parametrize('tombstone', [False, True])
def test_removal_before_dispatch_copy_keeps_other_watchers(tombstone):
    # Removes a watcher just before Parameter.__set__ copies the list.
    r = R()
    log, ws = watch_labels(r, range(12))
    if tombstone:
        ws[7].remove()
    _set_pausing_at(r, 'ordered = watchers[:]', ws[3].remove)
    assert r.a == 1
    assert log == [i for i in range(12) if i != 3 and not (tombstone and i == 7)]


@pytest.mark.parametrize('tombstones', [0, 30])
def test_compaction_after_dispatch_copy_keeps_every_copied_watcher(tombstones):
    # Another thread removes enough watchers to compact the shared list
    # between Parameter.__set__ copying it and reading _dead. Every watcher
    # in the copy is still called, and tombstones in it are skipped even
    # though the compaction reset _dead.
    r = R()
    log, ws = watch_labels(r, range(80))
    for w in ws[1:1 + tombstones]:
        w.remove()
    lst = value_list(r)
    assert lst._dead == tombstones
    live = [w.fn.label for w in contents(lst)]

    def remove():
        # Stop at the removal that compacts the list.
        for w in ws[1 + tombstones:-1]:
            w.remove()
            if not lst._dead:
                break
        assert None not in lst and len(lst) < 80 - tombstones

    _set_pausing_at(r, 'if watchers._dead:', remove)
    assert log == live


def test_concurrent_set_and_remove_delivers_to_survivors():
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(50):
            r = R()
            log, ws = watch_labels(r, range(40))
            keep = set(range(0, 40, 2))
            barrier = threading.Barrier(2)
            errors = []

            def remove():
                barrier.wait()
                for w in ws[1::2]:
                    w.remove()

            def setter():
                barrier.wait()
                try:
                    for i in range(20):
                        r.a = i + 1
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=f) for f in (remove, setter)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert not errors
            assert keep <= set(log)
            assert log.count(0) == 20
    finally:
        sys.setswitchinterval(interval)


def test_duplicate_handle_removal_matches_plain_list():
    p = P()
    log, (w0, w1, w2) = watch_labels(p, ['w0', 'w1', 'w2'])
    for w in [w0, w1, w0, w2, w0, w1, w0, w2, w0, w0]:
        p.param._register_watcher('append', w)
    lst = value_list(p)
    ws = contents(lst)
    p.param.unwatch(w2)
    ws.remove(w2)
    assert lst._slots is not None
    for w in [w0, w0, w1, w0, w0, w2, w0, w1]:
        p.param.unwatch(w)
        ws.remove(w)
        assert contents(lst) == ws
        assert dispatch(p, log) == [x.fn.label for x in ws]


class TestWatcherEventLocation:
    """Watcher and Event live in param._watchers but keep their public identity."""

    def test_module_and_reexports(self):
        from param import _watchers, parameterized
        assert parameterized.Watcher is _watchers.Watcher
        assert parameterized.Event is _watchers.Event
        assert parameterized.Watcher.__module__ == 'param.parameterized'
        assert parameterized.Event.__module__ == 'param.parameterized'
        assert parameterized._Watcher.__module__ == 'param.parameterized'
        assert repr(parameterized.Event('value', 'x', None, None, 1, 2, 'set')).startswith('Event(')

    def test_pickle_roundtrip_by_reference(self):
        ev = param.parameterized.Event('value', 'x', None, None, 1, 2, 'set')
        w = param.parameterized.Watcher(None, None, len, 'args', True, ('x',), 'value', False)
        base = param.parameterized._Watcher(*w)
        for obj in (ev, w, base):
            data = pickle.dumps(obj)
            assert b'param.parameterized' in data and b'param._watchers' not in data
            assert pickle.loads(data) == obj


def test_bulk_removal_is_all_or_nothing():
    # Every watcher is validated before any is removed.
    p = P()
    log, ws = watch_labels(p, range(4))
    bad = ws[2]._replace(parameter_names=('bogus',))
    with pytest.raises(ValueError, match='bogus'):
        _remove_watchers([ws[0], ws[1], bad, ws[3]])
    assert all(_watcher_registered(w) for w in ws)
    assert dispatch(p, log) == [0, 1, 2, 3]


def test_watch_with_bad_name_registers_nothing():
    p = P()
    log = []
    with pytest.raises(ValueError, match='bogus'):
        p.param.watch(Recorder(log, 'x'), ['a', 'bogus'])
    assert dict(p._param__private.watchers) == {}
    assert dispatch(p, log) == []


def test_inplace_multiply_on_list_with_tombstones():
    p = P()
    log, ws = watch_labels(p, range(12))
    lst = value_list(p)
    p.param.unwatch(ws[4])
    assert lst._dead == 1
    lst *= 2
    keep = [w for w in ws if w is not ws[4]]
    assert lst._dead == 0 and contents(lst) == keep * 2
    assert dispatch(p, log) == [w.fn.label for w in keep * 2]
    p.param.unwatch(ws[0])
    assert contents(lst) == keep[1:] + keep


def test_dispatch_keeps_index_across_interleaved_removal():
    p = P()
    log, ws = watch_labels(p, range(100))
    lst = value_list(p)
    keep = list(ws)
    for w in ws[::2]:
        p.param.unwatch(w)
        keep.remove(w)
        slots = lst._slots
        assert dispatch(p, log) == [x.fn.label for x in keep]
        assert lst._slots is slots


def test_parameter_watcher_lists_stay_plain_lists():
    class S(param.Parameterized):
        a = param.Number(0)
        c = param.Number(0, per_instance=False)

    s1, s2 = S(), S()
    s1.param.watch(lambda e: None, 'a', what='constant')
    s1.param.watch(lambda e: None, 'c', what='constant')
    s2.param.watch(lambda e: None, 'c', what='constant')
    S.param.watch(lambda e: None, 'a')
    # A per_instance=False Parameter is shared by the class and every
    # instance, and its list is the same plain list for all of them.
    shared = S.param['c'].watchers['constant']
    assert s1.param['c'] is S.param['c'] and len(shared) == 2
    for lst in (shared, s1.param['a'].watchers['constant'], S.param['a'].watchers['value']):
        assert type(lst) is list


def test_concurrent_watch_on_separate_and_shared_owners():
    class S(param.Parameterized):
        a = param.Number(0)
        c = param.Number(0, per_instance=False)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        objs = [S() for _ in range(4)]
        barrier = threading.Barrier(len(objs))
        errors = []

        def work(obj):
            barrier.wait()
            try:
                for i in range(200):
                    calls = []
                    ws = [obj.param.watch(lambda e: calls.append(1), 'a') for _ in range(5)]
                    sw = obj.param.watch(lambda e: None, 'c', what='constant')
                    obj.a = i + 1
                    assert len(calls) == 5
                    _remove_watchers(ws)
                    sw.remove()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=work, args=(o,)) for o in objs]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert not errors
        assert all(contents(value_list(o)) == [] for o in objs)
        assert list(S.param['c'].watchers['constant']) == []
    finally:
        sys.setswitchinterval(interval)


class Shared(param.Parameterized):
    c = param.Number(0, per_instance=False)


def test_plain_list_shared_by_two_owners_removes_the_right_watcher():
    # The list of a per_instance=False Parameter is shared by every owner:
    # a removal on one owner cannot run between another owner's removal
    # finding its position and deleting it.
    shared = Shared.param['c'].watchers['constant'] = []
    p, q = Shared(), Shared()
    a = p.param.watch(lambda e: None, 'c', what='constant')
    b = q.param.watch(lambda e: None, 'c', what='constant')
    c = p.param.watch(lambda e: None, 'c', what='constant')
    assert shared == [a, b, c]

    # Both removal paths reach it holding the lock.
    code = param._watchers._remove_watcher_at.__code__
    other = threading.Thread(target=a.remove, daemon=True)
    paused = []

    def tracer(frame, event, arg):
        if frame.f_code is code and frame.f_locals.get('watcher') is b and not paused:
            paused.append(True)
            other.start()
            # Blocked on the lock until this removal finishes.
            other.join(0.2)
            paused.append(other.is_alive())
        return None

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        b.remove()
    finally:
        sys.settrace(old)
    other.join(10)
    assert not other.is_alive()
    assert paused == [True, True]
    assert shared == [c]


def test_append_through_view_waits_for_a_tail_removal():
    # Appending through the view while a removal of the indexed tail is
    # under way must neither drop the new watcher nor keep the removed one.
    p = P()
    removed_fn, added_fn = Recorder([], 'removed'), Recorder([], 'added')
    for _ in range(9):
        p.param.watch(print, 'a')
    tail = p.param.watch(removed_fn, 'a')
    assert value_list(p)._locate(tail) == 9 and value_list(p)._slots is not None
    added = Watcher(*tail._replace(fn=added_fn))
    code = _WatcherList._remove_at.__code__
    started = threading.Event()
    seq = view_list(p)

    def append():
        started.set()
        seq.append(added)

    other = threading.Thread(target=append, daemon=True)
    paused = []

    def tracer(frame, event, arg):
        if frame.f_code is code and not paused:
            paused.append(True)
            other.start()
            started.wait(5)
            other.join(0.2)
            paused.append(other.is_alive())
        return None

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        tail.remove()
    finally:
        sys.settrace(old)
    other.join(10)
    assert not other.is_alive()
    assert paused == [True, True]
    fns = [w.fn for w in view_list(p)]
    assert added_fn in fns and removed_fn not in fns and len(fns) == 10
    assert value_list(p)[-1] is added


def _lock_held():
    """Whether some thread, here the calling one, holds a registry lock."""
    acquired = []

    def probe():
        for lock in (_LOCK, *_LOCKS):
            if not lock.acquire(blocking=False):
                return
            lock.release()
        acquired.append(True)

    th = threading.Thread(target=probe)
    th.start()
    th.join()
    return not acquired


def _probe(run, cls=None):
    """
    Run ``run(owner, hook)`` for two owners, where ``hook`` is user code
    ``run`` triggers. The hook records whether the registry lock is held and
    registers a watcher on the other owner, which deadlocks two threads if
    it runs under the lock. Asserts each hook ran, after collecting so a
    runtime without refcounting runs pending finalizers, and never under
    the lock. Returns the owners.
    """
    cls = P if cls is None else cls
    p, q = cls(), cls()
    held = []

    def hook_for(target):
        def hook():
            held.append(_lock_held())
            target.param.watch(print, 'b')
        return hook

    run(p, hook_for(q))
    run(q, hook_for(p))
    gc.collect()
    assert held == [False, False]
    return p, q


def test_sort_key_runs_outside_the_lock():
    def run(owner, hook):
        owner.param.watch(print, 'a', precedence=1)
        owner.param.watch(print, 'a')
        calls = []

        def key(w):
            if not calls:
                calls.append(True)
                hook()
            return w.precedence

        view_list(owner).sort(key=key)
        assert [w.precedence for w in view_list(owner)] == [0, 1]

    p, q = _probe(run)
    assert len(p.param.watchers['b']['value']) == len(q.param.watchers['b']['value']) == 1


def test_sort_raises_if_the_list_changes_meanwhile():
    p = P()
    p.param.watch(print, 'a')
    p.param.watch(print, 'a')

    def key(w):
        p.param.watch(print, 'a')
        return 0

    with pytest.raises(ValueError, match='modified during sort'):
        view_list(p).sort(key=key)
    assert len(view_list(p)) == 4


def test_slice_assignment_iterates_outside_the_lock():
    def run(owner, hook):
        w = owner.param.watch(print, 'a')

        def items():
            hook()
            yield w

        view_list(owner)[:] = items()
        assert list(view_list(owner)) == [w]

    _probe(run)


class _Finalized:
    def __call__(self, *events):
        pass


@pytest.mark.parametrize('drop', ['setter', 'clear', 'delitem', 'setitem', 'pop'])
def test_dropped_watchers_finalize_outside_the_lock(drop):
    def run(owner, hook):
        fn = _Finalized()
        weakref.finalize(fn, hook)
        owner.param.watch(fn, 'a')
        del fn
        if drop == 'setter':
            owner.param.watchers = {}
        elif drop == 'clear':
            view_list(owner).clear()
        elif drop == 'delitem':
            del view_list(owner)[0]
        elif drop == 'setitem':
            view_list(owner)[0] = owner.param.watch(print, 'b')
        else:
            view_list(owner).pop()

    _probe(run)


class _HookOnEq:
    """Callable whose ``__eq__`` runs a hook, then answers ``result``."""

    def __init__(self, hook, result=False):
        self.hook = hook
        self.result = result

    def __call__(self, *events):
        pass

    def __eq__(self, other):
        self.hook()
        return self.result

    __hash__ = object.__hash__


def test_fallback_equality_runs_outside_the_lock():
    # Removing a stale handle compares fields, which runs user code.
    def run(owner, hook):
        stale = owner.param.watch(lambda e: None, 'a')
        stale.remove()
        owner.param.watch(_HookOnEq(hook), 'a')
        stale.remove()
        assert len(contents(value_list(owner))) == 1

    _probe(run)


class _ClearsOnEq:
    """Callable whose ``__eq__`` clears its owner's watchers on 'a'."""

    def __init__(self, owner):
        self.owner = owner

    def __call__(self, *events):
        pass

    def __eq__(self, other):
        self.owner.param.watchers['a']['value'].clear()
        return True

    __hash__ = object.__hash__


@pytest.mark.parametrize('entry', ['unwatch', 'remove'])
def test_removal_retry_releases_snapshot_outside_the_lock(entry):
    # The match found by comparing goes before it is removed, so the removal
    # retries; the first attempt's snapshot holds the last reference to the
    # second watcher's callback, and its finalizer must run unlocked.
    def run(owner, hook):
        first = owner.param.watch(_ClearsOnEq(owner), 'a')
        fn = _Finalized()
        weakref.finalize(fn, hook)
        owner.param.watch(fn, 'a')
        del fn
        stale = first._replace(fn=print)
        del first
        if entry == 'unwatch':
            owner.param.unwatch(stale)
        else:
            with pytest.raises(ValueError):
                view_list(owner).remove(stale)
        assert list(view_list(owner)) == []

    _probe(run)


class _Meta(param.Parameterized):
    a = param.Number(0)
    b = param.Number(0)


@pytest.mark.parametrize('entry', ['watch', 'unwatch', 'bulk'])
def test_first_metadata_registration_resolves_outside_the_lock(entry):
    # The first registration on a slot copies the class Parameter for the
    # instance, and setting the copy's owner fires the class's 'owner'
    # watchers: they run unlocked, and the copy that gets published is the
    # one registered on.
    hooks = {}

    def on_owner(event):
        hook = hooks.pop(id(event.new), None)
        if hook is not None:
            hook()

    class_watcher = _Meta.param.watch(on_owner, 'a', what='owner')
    try:
        def run(owner, hook):
            hooks[id(owner)] = hook
            w = Watcher(owner, _Meta, print, 'args', True, ('a',), 'constant', False)
            if entry == 'watch':
                w = owner.param.watch(print, 'a', what='constant')
                assert owner.param['a'].watchers['constant'] == [w]
            elif entry == 'unwatch':
                owner.param.unwatch(w)
            else:
                _remove_watchers([w])
            assert not hooks

        _probe(run, _Meta)
    finally:
        _Meta.param.unwatch(class_watcher)


def test_subscript_augmented_assignment_changes_nothing():
    p = P()
    w = p.param.watch(print, 'a')
    with pytest.raises(TypeError, match='extend'):
        p.param.watchers['a']['value'] += [w]
    assert list(view_list(p)) == [w]
    seq = view_list(p)
    with pytest.raises(TypeError, match='extend'):
        seq += [w]
    assert list(view_list(p)) == [w]
    view_list(p).extend([w])
    assert list(view_list(p)) == [w, w]


def test_exposed_list_remove_matches_list_semantics():
    p = P()
    w = p.param.watch(print, 'a')
    twin = Watcher(*w)
    lst = p.param.watchers['a']['value']
    lst.insert(0, twin)
    assert lst == [twin, w] and twin is not w
    # Like list.remove: the first item equal to the argument goes.
    lst.remove(w)
    assert len(lst) == 1 and lst[0] is w
    lst.remove(w)
    assert lst == []
    with pytest.raises(ValueError):
        lst.remove(w)


def _registers_elsewhere():
    """
    From user code: whether the registry lock is held, and whether another
    thread can register a watcher meanwhile (it cannot if the lock is held).
    """
    other = P()
    th = threading.Thread(target=lambda: other.param.watch(print, 'a'))
    th.start()
    th.join(2)
    return _lock_held(), not th.is_alive()


class _Name(str):
    """A parameter name whose ``__eq__`` is user code."""

    calls: list = []

    def __eq__(self, other):
        type(self).calls.append(_registers_elsewhere())
        return str.__eq__(self, other)

    __hash__ = str.__hash__


def test_str_subclass_names_are_stored_as_exact_strs():
    _Name.calls = []
    p = P()
    w1 = p.param.watch(print, _Name('a'))
    w2 = p.param.watch(print, 'a')
    assert [type(k) for k in p._param__private.watchers] == [str]
    assert list(view_list(p)) == [w1, w2]
    p.param.unwatch(w1)
    assert list(view_list(p)) == [w2]
    p.param.watchers = {_Name('b'): {_Name('value'): [w2]}}
    assert [type(k) for k in p._param__private.watchers] == [str]
    assert [type(k) for k in p._param__private.watchers['b']] == [str]
    view = p.param.watchers[_Name('b')][_Name('value')]
    view.append(w1)
    assert list(view) == [w2, w1]
    assert all(c == (False, True) for c in _Name.calls)


def test_non_str_watchers_keys_are_rejected():
    p = P()
    with pytest.raises(TypeError, match='strings'):
        p.param.watchers = {1: {'value': []}}
    assert 1 not in p.param.watchers
    with pytest.raises(KeyError):
        p.param.watchers[1]


class _HookList(list):
    """A list someone put in ``Parameter.watchers``, with its own methods."""

    calls: list = []

    def append(self, item):
        type(self).calls.append(_registers_elsewhere())
        super().append(item)

    def __iter__(self):
        type(self).calls.append(_registers_elsewhere())
        return super().__iter__()


@pytest.mark.parametrize('custom_dict', [False, True])
def test_custom_parameter_watcher_containers_run_unlocked(custom_dict):
    class Q(param.Parameterized):
        a = param.Number(0)

    class HookDict(dict):
        def get(self, key, default=None):
            _HookList.calls.append(_registers_elsewhere())
            return super().get(key, default)

    _HookList.calls = []
    pobj = Q.param['a']
    if custom_dict:
        pobj.watchers = HookDict(pobj.watchers)
    pobj.watchers['value'] = _HookList()
    w = Q.param.watch(print, 'a')
    assert list.__len__(pobj.watchers['value']) == 1
    from param._watchers import _watcher_registered
    assert _watcher_registered(w)
    Q.param.unwatch(w)
    assert list.__len__(pobj.watchers['value']) == 0
    w = Q.param.watch(print, 'a')
    _remove_watchers([w])
    assert list.__len__(pobj.watchers['value']) == 0
    assert _HookList.calls and all(c == (False, True) for c in _HookList.calls)


class _ReplacesOnEq:
    """Callable whose ``__eq__`` once replaces a list's contents, then answers True."""

    def __init__(self):
        self.replace = None

    def __call__(self, *events):
        pass

    def __eq__(self, other):
        replace, self.replace = self.replace, None
        if replace is not None:
            replace()
        return True

    __hash__ = object.__hash__


@pytest.mark.parametrize('how', ['slice', 'setter'])
@pytest.mark.parametrize('entry', ['unwatch', 'remove'])
def test_removal_retries_when_the_list_changes_but_keeps_the_match(entry, how):
    # Comparing makes the exact handle appear before the match it found,
    # in the same list or in one the setter puts in its place: the removal
    # must start over and take the handle, not the old match.
    p = P()
    fn = _ReplacesOnEq()
    candidate = p.param.watch(fn, 'a')
    stale = candidate._replace(fn=print)
    seq = p.param.watchers['a']['value']

    def replace():
        if how == 'slice':
            seq[:] = [stale, candidate]
        else:
            p.param.watchers = {'a': {'value': [stale, candidate]}}

    fn.replace = replace
    if entry == 'unwatch':
        p.param.unwatch(stale)
    else:
        seq.remove(stale)
    remaining = list(seq)
    assert len(remaining) == 1 and remaining[0] is candidate


@pytest.mark.parametrize('entry', ['unwatch', 'remove'])
def test_removal_gives_up_if_the_list_always_changes(entry):
    p = P()
    fn = _ReplacesOnEq()
    candidate = p.param.watch(fn, 'a')
    stale = candidate._replace(fn=print)
    seq = p.param.watchers['a']['value']

    def replace():
        seq.append(Watcher(*candidate))
        fn.replace = replace

    fn.replace = replace
    with pytest.raises(RuntimeError, match='changed'):
        if entry == 'unwatch':
            p.param.unwatch(stale)
        else:
            seq.remove(stale)


def test_instance_registries_lock_per_owner():
    from param._watchers import _owner_lock
    p = P()
    q = next(o for o in iter(P, None) if _owner_lock(o) is not _owner_lock(p))
    wp = p.param.watch(print, 'a')
    assert value_list(p)._lock is _owner_lock(p)
    done = []
    with _owner_lock(p):
        th = threading.Thread(target=lambda: done.append(q.param.watch(print, 'a').remove()))
        th.start()
        th.join(5)
        assert done == [None]
    p.param.watchers = {'a': {'value': [wp]}}
    assert value_list(p)._lock is _owner_lock(p)
    c = copy.deepcopy(p)
    assert value_list(c)._lock is _owner_lock(c)


class _PlainCustom(list):
    pass


@pytest.mark.parametrize('bulk', [False, True])
def test_custom_list_removal_retries_after_reentrant_clear(bulk):
    # Comparing empties a list subclass someone put in Parameter.watchers:
    # the match found before must not be deleted at its old position.
    class Q(param.Parameterized):
        a = param.Number(0)

    lst = Q.param['a'].watchers['value'] = _PlainCustom()
    fn = _ReplacesOnEq()
    candidate = Q.param.watch(fn, 'a')
    fn.replace = lst.clear
    stale = candidate._replace(fn=print)
    if bulk:
        _remove_watchers([stale])
    else:
        Q.param.unwatch(stale)
    assert list(lst) == []


class _HookOwner(P):
    """An owner whose attribute lookups are user code."""

    calls = None

    def __getattribute__(self, name):
        if name == '_param__private':
            calls = _HookOwner.calls
            if calls is not None:
                calls.append(_lock_held())
        return super().__getattribute__(name)


def test_owner_attribute_hooks_run_unlocked():
    p = _HookOwner()
    calls = _HookOwner.calls = []
    try:
        w = p.param.watch(print, 'a')
        seq = p.param.watchers['a']['value']
        seq.append(Watcher(*w))
        seq.extend([Watcher(*w)])
        seq.insert(0, Watcher(*w))
        seq.remove(w)
        assert _watcher_registered(w)
        p.param.unwatch(w)
        _remove_watchers([p.param.watch(print, 'a'), p.param.watch(print, 'b')])
    finally:
        _HookOwner.calls = None
    assert calls and not any(calls)
    assert len(seq) == 2


_PARAMETER_HOOK_CALLS: list | None = None


class _HookNumber(param.Number):
    """A Parameter whose ``watchers`` lookup is user code."""

    def __getattribute__(self, name):
        if name == 'watchers' and _PARAMETER_HOOK_CALLS is not None:
            _PARAMETER_HOOK_CALLS.append(_registers_elsewhere())
        return super().__getattribute__(name)


@pytest.mark.parametrize('on', ['class', 'instance'])
def test_parameter_attribute_hooks_run_unlocked(on):
    global _PARAMETER_HOOK_CALLS

    class Q(param.Parameterized):
        a = _HookNumber(0)

    owner, what = (Q, 'value') if on == 'class' else (Q(), 'constant')
    calls = _PARAMETER_HOOK_CALLS = []
    try:
        w = owner.param.watch(print, 'a', what=what)
        assert _watcher_registered(w)
        owner.param.unwatch(w)
        owner.param.unwatch(w._replace(fn=print))
        _remove_watchers([owner.param.watch(print, 'a', what=what)])
    finally:
        _PARAMETER_HOOK_CALLS = None
    assert calls and all(c == (False, True) for c in calls)
    assert owner.param['a'].watchers[what] == []


def test_rebuilt_class_watcher_removal_races_registration_on_another_slot():
    # Removing a class watcher reads Parameter.watchers while another thread
    # registers the first watcher of another ``what`` on the same Parameter.
    class C(param.Parameterized):
        a = param.Number(0)

    w = C.param.watch(print, 'a')
    by_what = C.param['a'].watchers
    scan = param._watchers._plain_dict.__code__
    current = param._watchers._Slot.current.__code__
    other = threading.Thread(
        target=lambda: C.param.watch(print, 'a', what='constant'), daemon=True,
    )

    def tracer(frame, event, arg):
        # Pause where the key scan of Parameter.watchers has started, below
        # _Slot.current, and let the other thread register meanwhile.
        caller = frame.f_back
        if (
            event == 'call' and caller is not None and caller.f_code is scan
            and current in _callers(caller) and other.ident is None
        ):
            other.start()
            other.join(0.2)
        return None

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        type(w)(*w).remove()
    finally:
        sys.settrace(old)
    other.join(10)
    assert not other.is_alive()
    assert by_what['value'] == []
    assert len(by_what['constant']) == 1


def _callers(frame):
    codes = []
    while frame is not None:
        codes.append(frame.f_code)
        frame = frame.f_back
    return codes
