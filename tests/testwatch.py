"""Unit test for watch mechanism."""
import asyncio
import contextvars
import copy
import gc
import pickle
import re
import sys
import threading
import unittest
import warnings
import weakref

import param
import pytest

from param.parameterized import Skip, batch, batch_call_watchers, discard_events

from .utils import MockLoggingHandler


class Accumulator:

    def __init__(self):
        self.args = []
        self.kwargs = []

    def __call__(self, *args, **kwargs):
        self.args.append(args)
        self.kwargs.append(kwargs)

    def call_count(self):
        return max(len(self.args), len(self.kwargs))

    def args_for_call(self, number):
        return self.args[number]

    def kwargs_for_call(self, number):
        return self.kwargs[number]



class SimpleWatchExample(param.Parameterized):
    a = param.Parameter(default=0)
    b = param.Parameter(default=0)
    c = param.Parameter(default=0)
    d = param.Integer(default=0)
    e = param.Event()
    f = param.Event()

    def method(self, event):
        self.b = self.a * 2


class SimpleWatchSubclass(SimpleWatchExample):
    pass


class WatchMethodExample(SimpleWatchSubclass):

    @param.depends('a', watch='queued')
    def _clip_a(self):
        if self.a > 3:
            self.a = 3

    @param.depends('b', watch=True)
    def _clip_b(self):
        if self.b > 10:
            self.b = 10

    @param.depends('b', watch=True)
    def _set_c(self):
        self.c = self.b*2

    @param.depends('c', watch=True)
    def _set_d_bounds(self):
        self.param.d.bounds = (self.c, self.c*2)

    @param.depends('e', watch=True)
    def _e_event_triggered(self):
        assert self.e is True
        self.d = 30

    @param.depends('f', watch=True)
    def _f_event_triggered(self):
        assert self.f is True
        self.b = 420

class WatchSubclassExample(WatchMethodExample):

    pass


class TestWatch(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        log = param.parameterized.get_logger()
        cls.log_handler = MockLoggingHandler(level='DEBUG')
        log.addHandler(cls.log_handler)

    def setUp(self):
        super().setUp()
        self.accumulator = 0
        self.list_accumulator = []

    def tearDown(self):
        SimpleWatchExample.param.d.bounds = None

    def test_triggered_when_changed(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.a = 2
        self.assertEqual(self.accumulator, 3)

    def test_triggered_ignore_skip(self):
        def accumulator(change):
            if change.new > 1:
                raise Skip()
            self.accumulator += 1

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_discard_events_decorator(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        with discard_events(obj):
            obj.a = 1
        self.assertEqual(self.accumulator, 0)
        obj.a = 2
        self.assertEqual(self.accumulator, 2)

    def test_priority_levels(self):
        def accumulator1(change):
            self.list_accumulator.append('A')
        def accumulator2(change):
            self.list_accumulator.append('B')

        obj = SimpleWatchExample()
        obj.param.watch(accumulator1, 'a', precedence=2)
        obj.param.watch(accumulator2, 'a', precedence=1)

        obj.a = 1
        assert self.list_accumulator == ['B', 'A']

    def test_priority_levels_batched(self):
        def accumulator1(change):
            self.list_accumulator.append('A')
        def accumulator2(change):
            self.list_accumulator.append('B')

        obj = SimpleWatchExample()
        obj.param.watch(accumulator1, 'a', precedence=2)
        obj.param.watch(accumulator2, 'b', precedence=1)

        obj.param.update(a=1, b=2)
        assert self.list_accumulator == ['B', 'A']

    def test_triggered_when_changed_iterator_type(self):
        def accumulator(change):
            self.accumulator = change.new

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        obj.a = []
        self.assertEqual(self.accumulator, [])
        obj.a = ()
        self.assertEqual(self.accumulator, tuple())

    def test_triggered_when_changed_mapping_type(self):
        def accumulator(change):
            self.accumulator = change.new

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        obj.a = []
        self.assertEqual(self.accumulator, [])
        obj.a = {}
        self.assertEqual(self.accumulator, {})

    def test_untriggered_when_unchanged(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.a = 1
        self.assertEqual(self.accumulator, 1)

    def test_triggered_when_unchanged_complex_type(self):
        def accumulator(change):
            self.accumulator += 1

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a')
        subobj = object()
        obj.a = subobj
        self.assertEqual(self.accumulator, 1)
        obj.a = subobj
        self.assertEqual(self.accumulator, 2)

    def test_triggered_when_unchanged_if_not_onlychanged(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()
        obj.param.watch(accumulator, 'a', onlychanged=False)
        obj.a = 1

        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].what, 'value')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 1)
        self.assertEqual(args[0].type, 'set')

        obj.a = 1
        args = accumulator.args_for_call(1)
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].what, 'value')
        self.assertEqual(args[0].old, 1)
        self.assertEqual(args[0].new, 1)
        self.assertEqual(args[0].type, 'set')

    def test_untriggered_when_unwatched(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        watcher = obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.param.unwatch(watcher)
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_warning_unwatching_when_unwatched(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        watcher = obj.param.watch(accumulator, 'a')
        obj.param.unwatch(watcher)
        # Idempotent, not error raised.
        obj.param.unwatch(watcher)

    def test_watcher_remove(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        watcher = obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        watcher.remove()
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_watcher_remove_idempotent(self):
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        watcher = obj.param.watch(accumulator, 'a')
        watcher.remove()
        # Idempotent, no error raised.
        watcher.remove()

    def test_watcher_remove_class_level(self):
        accumulator = Accumulator()

        obj = SimpleWatchSubclass
        watcher = obj.param.watch(accumulator, ['a', 'b'])
        obj.param.update(a=23, b=42)
        self.assertEqual(accumulator.call_count(), 1)

        watcher.remove()
        obj.param.update(a=0, b=0)
        self.assertEqual(accumulator.call_count(), 1)

    def test_watcher_remove_only_removes_one_registration(self):
        # Two watchers registered with identical fields (same callback,
        # same parameter, same options) are tuple-equal. Removing one
        # must only drop a single registration, not both.
        def accumulator(change):
            self.accumulator += change.new

        obj = SimpleWatchExample()
        watcher1 = obj.param.watch(accumulator, 'a')
        watcher2 = obj.param.watch(accumulator, 'a')
        self.assertEqual(watcher1, watcher2)
        self.assertIsNot(watcher1, watcher2)

        watcher1.remove()
        obj.a = 1
        self.assertEqual(self.accumulator, 1)

        watcher2.remove()
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_watcher_remove_on_falsy_instance(self):
        # remove() must resolve the owner via `inst is None`, not
        # `inst or cls`: an inst that is falsy (e.g. defines __len__)
        # must not be mistaken for a missing inst and routed to cls.
        class FalsyWatchExample(param.Parameterized):
            a = param.Parameter(default=0)

            def __len__(self):
                return 0

        obj = FalsyWatchExample()
        self.assertFalse(obj)

        def accumulator(change):
            self.accumulator += change.new

        watcher = obj.param.watch(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)

        watcher.remove()
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_watcher_survives_deepcopy_and_can_be_unwatched(self):
        # Parameterized.__setstate__ rebuilds each stored watcher as a
        # new Watcher with the same field values, so a watcher copied
        # alongside its object must still be usable to unwatch it.
        calls = []

        def accumulator(change):
            calls.append(change.new)

        obj = SimpleWatchExample()
        watcher = obj.param.watch(accumulator, 'a')

        obj2, watcher2 = copy.deepcopy((obj, watcher))
        self.assertIsNot(watcher2, watcher)
        self.assertIs(watcher2.inst, obj2)

        obj2.param.unwatch(watcher2)
        obj2.a = 1
        self.assertEqual(calls, [])

        # The original watcher and object are unaffected.
        obj.a = 5
        self.assertEqual(calls, [5])

    def test_watcher_survives_pickle_roundtrip_and_can_be_unwatched(self):
        obj = SimpleWatchExample()
        watcher = obj.param.watch(obj.method, 'a')

        obj2, watcher2 = pickle.loads(pickle.dumps((obj, watcher)))
        self.assertIsNot(watcher2, watcher)
        self.assertIs(watcher2.inst, obj2)

        watcher2.remove()
        obj2.a = 1
        self.assertEqual(obj2.b, 0)

        # The original watcher and object are unaffected.
        obj.a = 5
        self.assertEqual(obj.b, 10)

    def test_simple_batched_watch_setattr(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a', 'b'])

        obj.a = 2
        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)

        self.assertEqual(len(args), 1)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 2)
        self.assertEqual(args[0].type, 'changed')

        obj.b = 3
        self.assertEqual(accumulator.call_count(), 2)
        args = accumulator.args_for_call(1)

        self.assertEqual(len(args), 1)
        self.assertEqual(args[0].name, 'b')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 3)
        self.assertEqual(args[0].type, 'changed')

    def test_batched_watch_context_manager(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a','b'])

        with param.parameterized.batch_call_watchers(obj):
            obj.a = 2
            obj.b = 3

        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)

        self.assertEqual(len(args), 2)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 2)
        self.assertEqual(args[0].type, 'changed')
        self.assertEqual(args[1].name, 'b')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 3)
        self.assertEqual(args[1].type, 'changed')

    def test_nested_batched_watch_setattr(self):

        obj = SimpleWatchExample()

        accumulator = Accumulator()
        obj.param.watch(accumulator, ['a', 'c'])

        def set_c(*events):
            obj.c = 3

        obj.param.watch(set_c, ['a', 'b'])

        obj.param.update(a=2)
        self.assertEqual(obj.c, 3)

        # Change inside watch callback should have triggered
        # second call to accumulator
        self.assertEqual(accumulator.call_count(), 2)

    def test_simple_batched_watch(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a','b'])
        obj.param.update(a=23, b=42)

        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 23)
        self.assertEqual(args[0].type, 'changed')

        self.assertEqual(args[1].name, 'b')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 42)
        self.assertEqual(args[1].type, 'changed')

    def test_simple_class_batched_watch(self):

        accumulator = Accumulator()

        obj = SimpleWatchSubclass
        watcher = obj.param.watch(accumulator, ['a','b'])
        obj.param.update(a=23, b=42)

        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 23)
        self.assertEqual(args[0].type, 'changed')

        self.assertEqual(args[1].name, 'b')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 42)
        self.assertEqual(args[1].type, 'changed')

        SimpleWatchExample.param.unwatch(watcher)
        obj.param.update(a=0, b=0)

    def test_simple_batched_watch_callback_reuse(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a','b'])
        obj.param.watch(accumulator, ['c'])

        obj.param.update(a=23, b=42, c=99)

        self.assertEqual(accumulator.call_count(), 2)
        for args in [accumulator.args_for_call(i) for i in [0,1]]:
            if len(args) == 1: # ['c']
                self.assertEqual(args[0].name, 'c')
                self.assertEqual(args[0].old, 0)
                self.assertEqual(args[0].new, 99)
                self.assertEqual(args[0].type, 'changed')

            elif len(args) == 2: # ['a', 'b']
                self.assertEqual(args[0].name, 'a')
                self.assertEqual(args[0].old, 0)
                self.assertEqual(args[0].new, 23)
                self.assertEqual(args[0].type, 'changed')

                self.assertEqual(args[1].name, 'b')
                self.assertEqual(args[1].old, 0)
                self.assertEqual(args[1].new, 42)
                self.assertEqual(args[0].type, 'changed')
            else:
                raise Exception('Invalid number of arguments')

    def test_context_manager_batched_watch_reuse(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a','b'])
        obj.param.watch(accumulator, ['c'])

        with param.parameterized.batch_call_watchers(obj):
            obj.a = 23
            obj.b = 42
            obj.c = 99

        self.assertEqual(accumulator.call_count(), 2)
        for args in [accumulator.args_for_call(i) for i in [0, 1]]:
            if len(args) == 1:  # ['c']
                self.assertEqual(args[0].name, 'c')
                self.assertEqual(args[0].old, 0)
                self.assertEqual(args[0].new, 99)
                self.assertEqual(args[0].type, 'changed')

            elif len(args) == 2:  # ['a', 'b']
                self.assertEqual(args[0].name, 'a')
                self.assertEqual(args[0].old, 0)
                self.assertEqual(args[0].new, 23)
                self.assertEqual(args[0].type, 'changed')

                self.assertEqual(args[1].name, 'b')
                self.assertEqual(args[1].old, 0)
                self.assertEqual(args[1].new, 42)
                self.assertEqual(args[0].type, 'changed')
            else:
                raise Exception('Invalid number of arguments')

    def test_subclass_batched_watch(self):

        accumulator = Accumulator()

        obj = SimpleWatchSubclass()

        obj.param.watch(accumulator, ['b','c'])
        obj.param.update(b=23, c=42)

        self.assertEqual(accumulator.call_count(), 1)
        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'b')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 23)
        self.assertEqual(args[0].type, 'changed')

        self.assertEqual(args[1].name, 'c')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 42)
        self.assertEqual(args[1].type, 'changed')

    def test_nested_batched_watch(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()

        def update(*changes):
            obj.param.update(a=10, d=12)

        obj.param.watch(accumulator, ['a', 'b', 'c', 'd'])
        obj.param.watch(update, ['b', 'c'])
        obj.param.update(b=23, c=42)

        self.assertEqual(accumulator.call_count(), 2)
        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'b')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 23)
        self.assertEqual(args[0].type, 'changed')

        self.assertEqual(args[1].name, 'c')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 42)
        self.assertEqual(args[1].type, 'changed')

        args = accumulator.args_for_call(1)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 10)
        self.assertEqual(args[0].type, 'changed')

        self.assertEqual(args[1].name, 'd')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 12)
        self.assertEqual(args[1].type, 'changed')

    def test_nested_batched_watch_not_onlychanged(self):
        accumulator = Accumulator()

        obj = SimpleWatchSubclass()

        obj.param.watch(accumulator, ['b','c'], onlychanged=False)
        obj.param.update(b=0, c=0)

        self.assertEqual(accumulator.call_count(), 1)

        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 2)

        self.assertEqual(args[0].name, 'b')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 0)
        self.assertEqual(args[0].type, 'set')

        self.assertEqual(args[1].name, 'c')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 0)
        self.assertEqual(args[1].type, 'set')

    def test_watch_param_slot(self):
        obj = SimpleWatchExample()

        cls_events = []
        SimpleWatchExample.param.watch(cls_events.append, 'd', what='bounds')

        obj.param.objects('existing')['d'].bounds = (1, 2)

        assert len(cls_events) == 1
        assert cls_events[0].name == 'd'
        assert cls_events[0].what == 'bounds'
        assert cls_events[0].new == (1, 2)

        inst_events = []
        obj.param.watch(inst_events.append, 'd', what='bounds')

        obj.param.objects('existing')['d'].bounds = (3, 4)

        assert len(cls_events) == 1
        assert len(inst_events) == 1
        assert inst_events[0].name == 'd'
        assert inst_events[0].what == 'bounds'
        assert inst_events[0].new == (3, 4)

    def test_param_watch_no_side_effect(self):
        # Example 1 of https://github.com/holoviz/param/issues/829

        class P(param.Parameterized):
            x = param.Parameter()

        store = []
        P.param.watch(store.append, 'x')

        P.x = 10

        assert len(store) == 1
        assert 'value' in P.param.x.watchers

        p = P()

        assert 'value' in P.param.x.watchers

        # Checking this does not have bad side-effects
        p.param.x

        # Watcher still on the class Parameter
        assert 'value' in P.param.x.watchers
        # Watcher not on the instance
        assert p.param.x.watchers == {}

        P.x = 20
        # Watcher still triggered
        assert len(store) == 2

        p.x = 30
        # Watcher not triggered on instance update
        assert len(store) == 2

    def test_param_watch_multiple_instances(self):
        # Example 4 of https://github.com/holoviz/param/issues/829

        class P(param.Parameterized):
            x = param.Parameter()
            l = param.List([])

            @param.depends('x:constant', watch=True)
            def cb(self):
                self.l.append(self.param.x.constant)

        assert P.param.x.watchers == {}

        p = P()

        # Creating the instance ???
        assert P.param.x.watchers == {}

        p2 = P()

        # Modify constant on p2.param.x
        p2.param.x.constant = True

        # The event should only trigger on p2, not p
        assert p2.l == [True]
        assert p.l == []

    def test_watch_deepcopy(self):
        obj = SimpleWatchExample()

        obj.param.watch(obj.method, ['a'])
        obj.param.watch(lambda x: None, 'd', what='bounds')

        copied = copy.deepcopy(obj)

        copied.a = 2

        self.assertEqual(copied.b, 4)
        self.assertEqual(obj.b, 0)

    def test_watch_event_value_trigger(self):
        obj = WatchMethodExample()
        obj.e = True
        self.assertEqual(obj.d, 30)
        self.assertEqual(obj.e, False)

    def test_watch_event_trigger_method(self):
        obj = WatchMethodExample()
        obj.param.trigger('e')
        self.assertEqual(obj.d, 30)
        self.assertEqual(obj.e, False)

    def test_watch_event_batched_trigger_method(self):
        obj = WatchMethodExample()
        obj.param.trigger('e', 'f')
        self.assertEqual(obj.d, 30)
        self.b = 420
        self.assertEqual(obj.e, False)
        self.assertEqual(obj.f, False)

    def test_watch_watchers_exposed(self):
        obj = SimpleWatchExample()

        obj.param.watch(lambda: '', ['a', 'b'])

        pw = obj.param.watchers
        assert isinstance(pw, dict)
        for pname in ('a', 'b'):
            assert pname in pw
            assert 'value' in pw[pname]
            assert isinstance(pw[pname]['value'], list) and len(pw[pname]['value']) == 1
            assert isinstance(pw[pname]['value'][0], param.parameterized.Watcher)

    def test_watch_watchers_modified(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()

        obj.param.watch(accumulator, ['a', 'b'])

        pw = obj.param.watchers
        del pw['a']

        obj.param.update(a=1, b=1)

        assert accumulator.call_count() == 1
        args = accumulator.args_for_call(0)
        assert len(args) == 1
        assert args[0].name == 'b'

    def test_watch_watchers_setter_public(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()

        obj.param.watch(accumulator, ['a', 'b'])

        obj.param.watchers = {}

        obj.param.update(a=1, b=1)

        assert accumulator.call_count() == 0

    def test_watch_watchers_class_error(self):
        with pytest.raises(
            TypeError,
            match=r"Accessing `\.param\.watchers` is only supported on a Parameterized instance, not class\."
        ):
            SimpleWatchExample.param.watchers

    def test_watch_watchers_class_set_error(self):
        with pytest.raises(
            TypeError,
            match=r"Setting `\.param\.watchers` is only supported on a Parameterized instance, not class\."
        ):
            SimpleWatchExample.param.watchers = {}

    def test_watch_error_unsafe_before_initialized(self):
        class P(param.Parameterized):

            x = param.Parameter()

            def __init__(self, **params):
                with pytest.raises(
                    RuntimeError,
                    match=re.escape(
                        '(Un)registering a watcher on a partially initialized Parameterized instance '
                        'is not allowed. Ensure you have called super().__init__(**) in the '
                        'Parameterized instance constructor before trying to set up a watcher.',
                    )
                ):
                    self.param.watch(print, 'x')

        P()


    def test_watch_raises_bad_parameter(self):
        obj = SimpleWatchExample()
        with pytest.raises(
            ValueError,
            match="does_not_exist parameter was not found in list of parameters of class SimpleWatchExample"
        ):
            obj.param.watch(lambda e: print(e), 'does_not_exist')


class TestWatchMethod(unittest.TestCase):

    def test_dependent_params(self):
        obj = WatchMethodExample()

        obj.b = 3
        self.assertEqual(obj.c, 6)

    def test_multiple_watcher_dispatch_queued(self):
        obj = WatchMethodExample()
        obj2 = SimpleWatchExample()

        def link(event):
            obj2.a = event.new

        obj.param.watch(link, 'a', queued=True)
        obj.a = 4
        self.assertEqual(obj.a, 3)
        self.assertEqual(obj2.a, 3)

    def test_multiple_watcher_dispatch(self):
        obj = WatchMethodExample()
        obj2 = SimpleWatchExample()

        def link(event):
            obj2.b = event.new

        obj.param.watch(link, 'b')
        obj.b = 11
        self.assertEqual(obj.b, 10)
        self.assertEqual(obj2.b, 11)

    def test_multiple_watcher_dispatch_on_param_attribute(self):
        obj = WatchMethodExample()
        accumulator = Accumulator()

        obj.param.watch(accumulator, 'd', 'bounds')
        obj.c = 2
        self.assertEqual(obj.param.d.bounds, (2, 4))
        self.assertEqual(accumulator.call_count(), 1)

        args = accumulator.args_for_call(0)
        self.assertEqual(len(args), 1)

        self.assertEqual(args[0].name, 'd')
        self.assertEqual(args[0].what, 'bounds')
        self.assertEqual(args[0].old, None)
        self.assertEqual(args[0].new, (2, 4))
        self.assertEqual(args[0].type, 'changed')

    def test_depends_with_watch_on_subclass(self):
        obj = WatchSubclassExample()

        obj.b = 3
        self.assertEqual(obj.c, 6)

    def test_deepcopy_nested_watcher(self):
        class Branch(param.Parameterized):
            child = param.ClassSelector(class_=SimpleWatchExample, default=SimpleWatchExample())

        class Parent(param.Parameterized):
            branch = param.ClassSelector(class_=Branch, default=Branch())
            observed = param.List()

            @param.depends('branch.child.a', watch=True)
            def record(self):
                self.observed.append(self.branch.child.a)

        parent = Parent()
        copied = copy.deepcopy(parent)
        copied.branch.child.a = 1
        assert copied.observed == [1]
        assert parent.observed == []

        old = copied.branch.child
        copied.branch.child = SimpleWatchExample(a=2)
        old.a = 3
        copied.branch.child.a = 4
        assert copied.observed == [1, 2, 4]
        assert parent.observed == []

    def test_watcher_method_deepcopy(self):
        obj = WatchMethodExample(b=5)

        copied = copy.deepcopy(obj)

        copied.b = 11
        self.assertEqual(copied.b, 10)
        self.assertEqual(obj.b, 5)


class TestWatchValues(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.accumulator = 0
        self.list_accumulator = []

    def test_triggered_when_values_changed(self):
        def accumulator(a):
            self.accumulator += a

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.a = 2
        self.assertEqual(self.accumulator, 3)

    def test_untriggered_when_values_unchanged(self):
        def accumulator(a):
            self.accumulator += a

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.a = 1
        self.assertEqual(self.accumulator, 1)

    def test_untriggered_when_values_unwatched(self):
        def accumulator(a):
            self.accumulator += a

        obj = SimpleWatchExample()
        watcher = obj.param.watch_values(accumulator, 'a')
        obj.a = 1
        self.assertEqual(self.accumulator, 1)
        obj.param.unwatch(watcher)
        obj.a = 2
        self.assertEqual(self.accumulator, 1)

    def test_priority_levels(self):
        def accumulator1(**kwargs):
            self.list_accumulator.append('A')
        def accumulator2(**kwargs):
            self.list_accumulator.append('B')

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator1, 'a', precedence=2)
        obj.param.watch_values(accumulator2, 'a', precedence=1)

        obj.a = 1
        assert self.list_accumulator == ['B', 'A']

    def test_priority_levels_batched(self):
        def accumulator1(**kwargs):
            self.list_accumulator.append('A')
        def accumulator2(**kwargs):
            self.list_accumulator.append('B')

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator1, 'a', precedence=2)
        obj.param.watch_values(accumulator2, 'b', precedence=1)

        obj.param.update(a=1, b=2)
        assert self.list_accumulator == ['B', 'A']

    def test_simple_batched_watch_values_setattr(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator, ['a','b'])

        obj.a = 2
        self.assertEqual(accumulator.call_count(), 1)
        kwargs = accumulator.kwargs_for_call(0)

        self.assertEqual(len(kwargs), 1)
        self.assertEqual(kwargs, {'a':2})

        obj.b = 3
        self.assertEqual(accumulator.call_count(), 2)
        kwargs = accumulator.kwargs_for_call(1)
        self.assertEqual(kwargs, {'b':3})

    def test_simple_batched_watch_values(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator, ['a','b'])
        obj.param.update(a=23, b=42)

        self.assertEqual(accumulator.call_count(), 1)
        kwargs = accumulator.kwargs_for_call(0)
        self.assertEqual(kwargs, {'a':23, 'b':42})

    def test_simple_batched_watch_values_callback_reuse(self):

        accumulator = Accumulator()

        obj = SimpleWatchExample()
        obj.param.watch_values(accumulator, ['a','b'])
        obj.param.watch_values(accumulator, ['c'])

        obj.param.update(a=23, b=42, c=99)

        self.assertEqual(accumulator.call_count(), 2)
        for kwargs in [accumulator.kwargs_for_call(i) for i in [0,1]]:
            if len(kwargs) == 1: # ['c']
                self.assertEqual(kwargs, {'c':99})
            elif len(kwargs) == 2: # ['a', 'b']
                self.assertEqual(kwargs, {'a':23, 'b':42})
            else:
                raise Exception('Invalid number of arguments')


class TestWatchAttributes(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.accumulator = []

    def tearDown(self):
        SimpleWatchExample.param['d'].bounds = None

    def test_watch_class_param_attribute(self):
        def accumulator(a):
            self.accumulator += [a.new]

        SimpleWatchExample.param.watch(accumulator, ['d'], 'bounds')
        SimpleWatchExample.param['d'].bounds = (0, 3)
        assert self.accumulator == [(0, 3)]

    def test_watch_instance_param_attribute(self):
        def accumulator(a):
            self.accumulator += [a.new]

        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['d'], 'bounds')

        # Ensure watching an instance parameter makes copy
        assert obj.param.objects('current')['d'] is not SimpleWatchExample.param['d']

        obj.param['d'].bounds = (0, 3)
        assert SimpleWatchExample.param['d'].bounds is None
        assert self.accumulator == [(0, 3)]


class TestTrigger(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.accumulator = 0

    def test_simple_trigger_one_param(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a'])
        obj.param.trigger('a')
        self.assertEqual(accumulator.call_count(), 1)

        args = accumulator.args_for_call(0)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 0)
        self.assertEqual(args[0].type, 'triggered')

    def test_simple_trigger_when_batched(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a'])
        with param.parameterized.batch_call_watchers(obj):
            obj.param.trigger('a')
        self.assertEqual(accumulator.call_count(), 1)

        args = accumulator.args_for_call(0)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 0)
        # Note: This is not strictly correct
        self.assertEqual(args[0].type, 'changed')

    def test_simple_trigger_one_param_change(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a'])
        obj.a = 42
        self.assertEqual(accumulator.call_count(), 1)

        obj.param.trigger('a')
        self.assertEqual(accumulator.call_count(), 2)

        args = accumulator.args_for_call(0)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 42)
        self.assertEqual(args[0].type, 'changed')

        args = accumulator.args_for_call(1)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 42)
        self.assertEqual(args[0].new, 42)
        self.assertEqual(args[0].type, 'triggered')

    def test_simple_trigger_two_params(self):
        accumulator = Accumulator()
        obj = SimpleWatchExample()
        obj.param.watch(accumulator, ['a','b'])
        obj.param.trigger('a','b')
        self.assertEqual(accumulator.call_count(), 1)

        args = accumulator.args_for_call(0)
        self.assertEqual(args[0].name, 'a')
        self.assertEqual(args[0].old, 0)
        self.assertEqual(args[0].new, 0)
        self.assertEqual(args[0].type, 'triggered')

        self.assertEqual(args[1].name, 'b')
        self.assertEqual(args[1].old, 0)
        self.assertEqual(args[1].new, 0)
        self.assertEqual(args[1].type, 'triggered')

    def test_sensitivity_of_widget_name(self):
        # From: https://github.com/holoviz/param/issues/614

        class ExampleWidget(param.Parameterized):
            value = param.Number(default=1)


        class Example(param.Parameterized):
            da = param.Number(default=1)
            date_picker = param.Parameter(ExampleWidget())
            picker = param.Parameter(ExampleWidget())

            @param.depends(
                "date_picker.value",
                "picker.value",
                watch=True,
            )
            def load_data(self):
                self.da += 1  # To trigger plot_time

            @param.depends("da")
            def plot_time(self):
                return self.da


        example = Example()
        example.picker.value += 1
        assert example.da == 2

        example.picker.value += 1
        assert example.da == 3

    def test_trigger_error_unsafe_before_initialized(self):
        class P(param.Parameterized):

            x = param.Parameter()

            def __init__(self, **params):
                with pytest.raises(
                    RuntimeError,
                    match=re.escape(
                        'Triggering watchers on a partially initialized Parameterized instance '
                        'is not allowed. Ensure you have called super().__init__(**params) in '
                        'the Parameterized instance constructor before trying to set up a watcher.',
                    )
                ):
                    self.param.trigger('x')

        P()

    def test_watch_multiple_same_parameter_name(self):
        class P(param.Parameterized):
            x = param.Integer()

        p = P()
        runs = []
        p.param.watch(runs.append, ["x", "x"])
        p.x = 1
        assert len(runs) == 1


class TestBatch:

    def test_without_batch_two_objects_glitch(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        calls = []
        param.bind(lambda x, y: calls.append(x + y), a.param.x, b.param.y, watch=True)

        a.x = 2
        b.y = 20

        assert calls == [12, 22]

    def test_batch_across_two_parameterized_instances(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        calls = []
        param.bind(lambda x, y: calls.append(x + y), a.param.x, b.param.y, watch=True)

        with batch():
            a.x = 2
            b.y = 20

        assert calls == [22]

    def test_batch_plain_multi_param_watcher(self):
        class P(param.Parameterized):
            a = param.Number(default=1)
            b = param.Number(default=10)

        p = P()
        calls = []
        p.param.watch(lambda *events: calls.append([e.new for e in events]), ['a', 'b'])

        with batch():
            p.a = 2
            p.b = 20

        assert calls == [[2, 20]]

    def test_batch_depends_watch(self):
        class Q(param.Parameterized):
            a = param.Number(default=1)
            b = param.Number(default=10)
            log = param.List(default=[])

            @param.depends('a', 'b', watch=True)
            def _combine(self):
                self.log.append(self.a + self.b)

        q = Q()
        with batch():
            q.a = 2
            q.b = 20

        assert q.log == [22]

    def test_batch_three_independent_classes(self):
        class C(param.Parameterized):
            p = param.Number(default=1)

        class D(param.Parameterized):
            q = param.Number(default=1)

        class E(param.Parameterized):
            r = param.Number(default=1)

        c, d, e = C(), D(), E()
        calls = []
        param.bind(
            lambda p, q, r: calls.append(p + q + r),
            c.param.p, d.param.q, e.param.r, watch=True,
        )

        with batch():
            c.p = 10
            d.q = 100
            e.r = 1000

        assert calls == [1110]

    def test_batch_nesting_drains_once_at_outermost_exit(self):
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda e: calls.append(e.new), 'x')

        with batch():
            with batch():
                p.x = 5
            assert calls == []
        assert calls == [5]

    def test_batch_composes_with_batch_call_watchers(self):
        class P(param.Parameterized):
            a = param.Number(default=1)
            b = param.Number(default=10)

        p = P()
        calls = []
        p.param.watch(lambda *events: calls.append([e.new for e in events]), ['a', 'b'])

        with batch():
            with param.parameterized.batch_call_watchers(p):
                p.a = 2
                p.b = 20

        assert calls == [[2, 20]]

    def test_batch_inside_queued_watcher_delivers_only_latest_value(self):
        p = SimpleWatchExample()
        calls = []
        p.param.watch(lambda event: calls.append(event.new), 'a')

        def update(event):
            p.a = 1
            with batch():
                p.a = 2

        p.param.watch(update, 'e', queued=True)
        p.e = True
        assert calls == [2]

    @pytest.mark.parametrize('via_ref', [False, True])
    def test_batch_inside_batch_call_watchers_combines_events(self, via_ref):
        p = SimpleWatchExample()
        calls = []

        def record(*events):
            calls.append([(event.name, event.new) for event in events])

        if via_ref:
            param.parameterized.watch_ref(p.param.a.rx() + p.param.b, record)
        else:
            p.param.watch(record, ['a', 'b'])

        with batch_call_watchers(p):
            p.a = 1
            with batch():
                p.b = 2

        assert calls == [[('a', 1), ('b', 2)]]

    def test_deep_chain_coalesces_bound_inputs_in_batch_call_watchers(self):
        """A shallow write and a deep write must share the owner's queue."""
        # At seven frames per hop the rx input arrives near the default
        # recursion limit, after the direct Parameter has been queued.
        nodes = [SimpleWatchExample() for _ in range(121)]
        for upstream, downstream in zip(nodes, nodes[1:]):
            def forward(event, target=downstream):
                target.a = event.new

            upstream.param.watch(forward, 'a')

        p = nodes[-1]
        node = p.param.a.rx() + 1
        calls = []
        param.bind(lambda a, b: calls.append((a, b)), node, p.param.b, watch=True)
        with batch_call_watchers(p):
            p.b = 3
            nodes[0].a = 1
            assert not calls
        assert calls == [(2, 3)]

    def test_batch_exception_still_notifies(self):
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda e: calls.append(e.new), 'x')

        with pytest.raises(ValueError, match='boom'):
            with batch():
                p.x = 7
                raise ValueError('boom')

        assert calls == [7]

    def test_batch_thread_isolation(self):
        class P(param.Parameterized):
            x = param.Number(default=1)

        class Q(param.Parameterized):
            y = param.Number(default=1)

        p, q = P(), Q()
        p_calls, q_calls = [], []
        p.param.watch(lambda e: p_calls.append(e.new), 'x')
        q.param.watch(lambda e: q_calls.append(e.new), 'y')

        # Both threads are inside their own, still-open `batch()` at the
        # same time (forced by the barrier), to prove two concurrent
        # transactions do not share one registry.
        barrier = threading.Barrier(2)

        def worker(obj, attr, value):
            with batch():
                setattr(obj, attr, value)
                barrier.wait(timeout=5)

        t1 = threading.Thread(target=worker, args=(p, 'x', 99))
        t2 = threading.Thread(target=worker, args=(q, 'y', 88))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert p_calls == [99]
        assert q_calls == [88]

    def test_batch_not_joined_by_thread_inheriting_its_context(self):
        # Threads inherit the context of the thread that starts them when
        # sys.flags.thread_inherit_context is set (the default on
        # free-threaded builds); copy_context reproduces that anywhere.
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda e: calls.append((e.new, threading.get_ident())), 'x')

        with batch():
            thread = threading.Thread(
                target=contextvars.copy_context().run, args=(setattr, p, 'x', 2)
            )
            thread.start()
            thread.join(timeout=5)
            assert calls == [(2, thread.ident)]

    def test_batch_in_thread_inheriting_context_flushes_itself(self):
        class P(param.Parameterized):
            x = param.Number(default=1)
            y = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda *events: calls.append(sorted(e.name for e in events)), ['x', 'y'])

        def worker():
            with batch():
                p.x = 2
                p.y = 2

        with batch():
            thread = threading.Thread(target=contextvars.copy_context().run, args=(worker,))
            thread.start()
            thread.join(timeout=5)
            assert calls == [['x', 'y']]

    def test_batch_does_not_change_ordinary_unbatched_watch_behavior(self):
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda e: calls.append(e.new), 'x')
        p.x = 2
        assert calls == [2]

    def test_batch_coalesces_watch_values_across_owners(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        calls = []
        cb = lambda **kwargs: calls.append(kwargs)
        a.param.watch_values(cb, 'x')
        b.param.watch_values(cb, 'y')

        with batch():
            a.x = 2
            b.y = 20

        assert calls == [{'x': 2, 'y': 20}]

    def test_batch_respects_precedence_across_owners_and_groups(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        order = []
        shared = lambda *events: order.append('shared')
        early = lambda *events: order.append('early')
        a.param.watch(shared, 'x', precedence=5)
        b.param.watch(shared, 'y', precedence=5)
        a.param.watch(early, 'x', precedence=1)

        with batch():
            a.x = 2
            b.y = 20

        assert order == ['early', 'shared']

    def test_batch_does_not_merge_the_same_callback_registered_with_different_settings(self):
        # `shared` is registered with a different precedence on each
        # owner: merging them would leave one owner's precedence
        # silently overridden, so they stay separate calls instead,
        # each still running at its own precedence.
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        order = []
        shared = lambda *events: order.append('shared')
        middle = lambda *events: order.append('middle')
        a.param.watch(shared, 'x', precedence=5)
        b.param.watch(shared, 'y', precedence=1)
        a.param.watch(middle, 'x', precedence=3)

        with batch():
            a.x = 2
            b.y = 20

        assert order == ['shared', 'middle', 'shared']

    def test_batch_does_not_merge_watchers_with_different_onlychanged(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        calls = []
        shared = lambda *events: calls.append(len(events))
        a.param.watch(shared, 'x')
        b.param.watch(shared, 'y', onlychanged=False)

        with batch():
            a.x = 2
            b.y = 20

        assert calls == [1, 1]

    def test_batch_does_not_merge_watchers_with_different_modes(self):
        # `a` is watched positionally (`mode='args'`), `b` by keyword
        # (`mode='kwargs'` via `watch_values`); merging would have to
        # guess which mode wins and silently drop the other owner's event.
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        received = []
        shared = lambda *args, **kwargs: received.append((args, kwargs))
        a.param.watch(shared, 'x')
        b.param.watch_values(shared, 'y')

        with batch():
            a.x = 2
            b.y = 20

        assert len(received) == 2
        assert received[0][0][0].new == 2
        assert received[1][1] == {'y': 20}

    def test_batch_keeps_a_keyword_name_collision_across_owners_separate(self):
        # Both `a` and `c` are watched with `watch_values` for a parameter
        # named `x`; merging into one kwargs call would let one owner's
        # value silently overwrite the other's under the same key.
        class A(param.Parameterized):
            x = param.Number(default=1)

        class C(param.Parameterized):
            x = param.Number(default=100)

        a, c = A(), C()
        calls = []
        shared = lambda **kwargs: calls.append(dict(kwargs))
        a.param.watch_values(shared, 'x')
        c.param.watch_values(shared, 'x')

        with batch():
            a.x = 2
            c.x = 200

        assert sorted(calls, key=lambda d: d['x']) == [{'x': 2}, {'x': 200}]

    def test_batch_merges_bound_methods_of_the_same_instance(self):
        # `obj.method` creates a new bound-method object on every access,
        # but two of them referring to the same instance and function
        # compare equal, so they merge like any other shared callback.
        calls = []

        class Logger(param.Parameterized):
            def log(self, *events):
                calls.append(len(events))

        logger = Logger()

        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        a.param.watch(logger.log, 'x')
        b.param.watch(logger.log, 'y')

        with batch():
            a.x = 2
            b.y = 20

        assert calls == [2]

    def test_batch_coalesces_a_queued_watcher_across_owners(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()
        calls = []
        cb = lambda *events: calls.append('cb')
        a.param.watch(cb, 'x', queued=True)
        b.param.watch(cb, 'y', queued=True)

        with batch():
            a.x = 2
            b.y = 20

        assert calls == ['cb']

    @pytest.mark.parametrize('use', [
        lambda obj: batch_call_watchers(obj),
        lambda obj: obj.param.update(x=2),
        lambda obj: discard_events(obj),
    ], ids=['batch_call_watchers', 'update', 'discard_events'])
    def test_batch_does_not_leave_an_object_permanently_batched(self, use):
        # `batch_call_watchers`/`.param.update()`/`discard_events` save
        # `_BATCH_WATCH`, temporarily set it, then restore it. Used inside
        # `batch()`, the saved value must be the real prior flag, not a
        # value that only looks true because a transaction happens to be
        # open, or the object is left permanently "batched" afterwards.
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        with batch():
            use(p)

        assert p.param._BATCH_WATCH is False

        calls = []
        p.param.watch(lambda e: calls.append(e.new), 'x')
        p.x = 5
        assert calls == [5]

    def test_batch_delivers_a_queued_watchers_own_side_effect(self):
        # A `queued=True` watcher that sets another attribute on its own
        # owner queues that new event rather than firing inline; `batch()`
        # must keep draining until that queued event is also delivered,
        # not stop after the first pass.
        class P(param.Parameterized):
            a = param.Number(default=1)
            b = param.Number(default=1)

        p = P()
        log = []
        p.param.watch(lambda *e: (log.append(('a', p.a)), setattr(p, 'b', p.b + 1)), 'a', queued=True)
        p.param.watch(lambda *e: log.append(('b', p.b)), 'b')

        with batch():
            p.a = 5

        assert log == [('a', 5), ('b', 2)]

    def test_batch_delivers_a_cascading_sets_settled_value_not_a_mix(self):
        # A watcher on `a` sets an attribute on an unrelated `b` as a side
        # effect; a callback watching two of `b`'s parameters must see the
        # fully settled state for both, never a value from partway through.
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)
            z = param.Number(default=0)

        a, b = A(), B()
        seen = []
        param.bind(lambda y, z: seen.append((y, z)), b.param.y, b.param.z, watch=True)
        a.param.watch(lambda *e: setattr(b, 'z', 2), 'x')

        with batch():
            a.x = 20
            b.y = 20

        assert all(pair == (20, 2) for pair in seen)

    def test_batch_still_delivers_other_objects_when_one_watcher_raises(self):
        class A(param.Parameterized):
            x = param.Number(default=1)

        class B(param.Parameterized):
            y = param.Number(default=10)

        a, b = A(), B()

        def bad(*events):
            raise ValueError('boom')

        calls = []
        a.param.watch(bad, 'x')
        b.param.watch(lambda *events: calls.append(events[0].new), 'y')

        with pytest.raises(ValueError, match='boom'):
            with batch():
                a.x = 2
                b.y = 20

        assert calls == [20]

    def test_batch_flushes_touched_objects_in_touch_order(self):
        classes = [type(f'_BatchOrder{i}', (param.Parameterized,), {'x': param.Number(default=1)})
                   for i in range(5)]
        objs = [cls() for cls in classes]
        order = []
        for i, obj in enumerate(objs):
            obj.param.watch(lambda e, i=i: order.append(i), 'x')

        with batch():
            for obj in objs:
                obj.x = 2

        assert order == [0, 1, 2, 3, 4]

    def test_batch_ignores_a_transaction_already_closed_by_the_time_it_runs(self):
        # A task started inside the block inherits the same `batch()`
        # transaction through `contextvars` (`asyncio.create_task` copies
        # the current `Context`), but by the time it actually runs, the
        # block may already have exited and flushed. It must fall back to
        # ordinary, immediate behavior rather than queuing into a
        # transaction that will never drain again.
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        calls = []
        p.param.watch(lambda e: calls.append(e.new), 'x')

        async def main():
            with batch():
                task = asyncio.ensure_future(asyncio.sleep(0))
                await task

                async def setter():
                    p.x = 99
                deferred = asyncio.ensure_future(setter())
            # `batch()` has already exited and flushed by this point; the
            # task above hasn't run its body yet.
            await deferred

        asyncio.run(main())
        assert calls == [99]

    def test_batch_body_error_is_not_masked_by_a_flush_error(self):
        # A watcher raising during the flush must not replace the error
        # that was already propagating out of the block; it is reported
        # as a warning instead, so it is not silently lost either.
        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()

        def bad(*events):
            raise RuntimeError('flush boom')

        p.param.watch(bad, 'x')

        with pytest.warns(RuntimeWarning, match='flush boom'):
            with pytest.raises(ValueError, match='body boom'):
                with batch():
                    p.x = 2
                    raise ValueError('body boom')

    @pytest.mark.parametrize(('kind', 'length'), [
        ('ref', 180), ('watch', 102), ('watch_values', 102), ('queued', 102),
    ])
    def test_unbatched_chain_reaches_tail(self, kind, length):
        """These chains fit the default recursion budget in Param 2.5.

        Under pytest without coverage the ceilings are about 190 reference
        hops and 106 watcher hops. An extra frame per hop drops both below
        these lengths.
        """
        class Node(param.Parameterized):
            value = param.Integer(0, allow_refs=True)

        nodes = [Node()]
        for _ in range(length):
            upstream = nodes[-1]
            if kind == 'ref':
                nodes.append(Node(value=upstream.param.value))
                continue
            nodes.append(Node())
            if kind == 'watch_values':
                def forward_value(value, node=nodes[-1]):
                    node.value = value

                upstream.param.watch_values(forward_value, 'value')
            else:
                def forward(event, node=nodes[-1]):
                    node.value = event.new

                upstream.param.watch(forward, 'value', queued=kind == 'queued')

        nodes[0].value = 1
        assert all(node.value == 1 for node in nodes)

    @pytest.mark.parametrize('kind', ['ref', 'watch'])
    def test_batch_propagates_through_chain_deeper_than_recursion_limit(self, kind):
        # Documented workaround for chains that raise RecursionError
        # without batch() (#1236): the flush must stay iterative.
        class Node(param.Parameterized):
            value = param.Parameter(default=0, allow_refs=True)

        n = 2 * sys.getrecursionlimit()
        if kind == 'ref':
            nodes = [Node()]
            for _ in range(n):
                nodes.append(Node(value=nodes[-1].param.value))
        else:
            nodes = [Node() for _ in range(n)]
            for upstream, downstream in zip(nodes, nodes[1:]):
                upstream.param.watch(
                    lambda e, downstream=downstream: setattr(downstream, 'value', e.new), 'value'
                )

        with batch():
            nodes[0].value = 1
        assert all(node.value == 1 for node in nodes)

    @pytest.mark.parametrize('ref_first', [True, False])
    def test_batch_folds_reference_relay_into_follower_dispatch(self, ref_first):
        class Source(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=())

        class Follower(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=(), allow_refs=True)
            name_ = param.String(default='')

        source = Source()
        follower = Follower(rows=source.param.rows)
        calls = []
        follower.param.watch(
            lambda *events: calls.append({e.name: (e.old, e.new) for e in events}),
            ['rows', 'name_'],
        )

        with batch():
            if ref_first:
                source.rows = (1, 2)
                follower.name_ = 'a'
            else:
                follower.name_ = 'a'
                source.rows = (1, 2)

        assert calls == [{'rows': ((), (1, 2)), 'name_': ('', 'a')}]

    def test_batch_folds_reference_relay_into_depends_watch(self):
        class Source(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=())

        class Follower(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=(), allow_refs=True)
            name_ = param.String(default='')

            @param.depends('rows', 'name_', watch=True)
            def _parse(self):
                self.parses.append((self.rows, self.name_))

        source = Source()
        follower = Follower(rows=source.param.rows)
        follower.parses = []

        with batch():
            follower.name_ = 'a'
            source.rows = (1,)

        assert follower.parses == [((1,), 'a')]

    @pytest.mark.parametrize('trigger_first', [True, False])
    def test_batch_trigger_preserves_change(self, trigger_first):
        class P(param.Parameterized):
            x = param.Integer()
            y = param.Integer(allow_refs=True)

        p = P()
        follower = P(y=p.param.x)
        calls = []
        p.param.watch(lambda *events: calls.append([(e.name, e.old, e.new, e.type) for e in events]), ['x', 'y'])

        with batch():
            if trigger_first:
                p.param.trigger('x')
            p.x = 1
            if not trigger_first:
                p.param.trigger('x')
            p.y = 2

        assert follower.y == 1
        assert calls == [[('x', 0, 1, 'triggered'), ('y', 0, 2, 'changed')]]

    def test_batch_repeated_trigger_notifies_once(self):
        p = SimpleWatchExample()
        calls = []
        p.param.watch(lambda *events: calls.append([(e.old, e.new, e.type) for e in events]), 'a')

        with batch():
            p.param.trigger('a')
            p.param.trigger('a')

        assert calls == [[(0, 0, 'triggered')]]

    @pytest.mark.parametrize('via_watcher', [True, False])
    def test_batch_trigger_survives_return_to_initial_value(self, via_watcher):
        p = SimpleWatchExample()
        calls = []
        p.param.watch(lambda e: setattr(p, 'a', 0), 'b')
        p.param.watch(calls.append, 'a', precedence=1)

        with batch():
            p.a = 1
            p.param.trigger('a')
            if via_watcher:
                p.b = 1
            else:
                p.a = 0

        assert [(e.old, e.new, e.type) for e in calls] == [(0, 0, 'triggered')]

    def test_batch_folds_watcher_set_into_pending_watcher(self):
        class P(param.Parameterized):
            x = param.Number(default=0)
            y = param.Number(default=0)

        a, b = P(), P()
        a.param.watch(lambda e: setattr(b, 'y', e.new * 10), 'x', precedence=0)
        calls = []
        b.param.watch(
            lambda *events: calls.append({e.name: (e.old, e.new) for e in events}),
            ['x', 'y'], precedence=1,
        )

        with batch():
            b.x = 1
            b.y = 5
            a.x = 2

        # The earlier write to y keeps its old value in the folded event.
        assert calls == [{'x': (0, 1), 'y': (0, 20)}]

    @pytest.mark.parametrize('final', [0, 5])
    @pytest.mark.parametrize('via_watcher', [True, False])
    def test_batch_folds_from_first_write_to_final_value(self, final, via_watcher):
        class P(param.Parameterized):
            x = param.Number(default=0)
            y = param.Number(default=0)
            trigger = param.Number(default=0)

        p = P()
        p.param.watch(lambda e: setattr(p, 'y', final), 'trigger', precedence=0)
        only_y, with_x, every_set = [], [], []
        p.param.watch(lambda e: only_y.append((e.old, e.new)), 'y', precedence=1)
        p.param.watch(
            lambda *es: with_x.append({e.name: (e.old, e.new) for e in es}),
            ['x', 'y'], precedence=1,
        )
        p.param.watch(
            lambda *es: every_set.append({e.name: (e.old, e.new) for e in es}),
            'y', onlychanged=False, precedence=1,
        )

        with batch():
            p.y = 5
            p.y = 10
            p.x = 1
            if via_watcher:
                p.trigger = 1
            else:
                p.y = final

        assert only_y == ([(0, final)] if final else [])
        assert with_x == ([{'x': (0, 1), 'y': (0, final)}] if final else [{'x': (0, 1)}])
        assert every_set == [{'y': (0, final)}]

    @pytest.mark.parametrize('second', [1, 2])
    def test_batch_keeps_metadata_events_from_distinct_owners(self, second):
        class P(param.Parameterized):
            x = param.Number()

        a, b = P(), P()
        b.param.x.precedence = 0
        calls = []

        def record(*events):
            calls.append([(e.cls, e.old, e.new) for e in events])

        for obj in (a, b):
            obj.param.watch(record, 'x', what='precedence')
        with batch():
            a.param.x.precedence = 1
            b.param.x.precedence = second

        assert calls == [[(a, None, 1), (b, 0, second)]]

    def test_batch_set_after_watcher_ran_dispatches_again(self):
        class P(param.Parameterized):
            x = param.Number(default=0)
            y = param.Number(default=0)

        a, b = P(), P()
        a.param.watch(lambda e: setattr(b, 'y', e.new * 10), 'x', precedence=1)
        calls = []
        b.param.watch(lambda *events: calls.append([e.name for e in events]), ['x', 'y'], precedence=0)

        with batch():
            b.x = 1
            a.x = 2

        assert calls == [['x'], ['y']]

    @pytest.mark.parametrize('onlychanged', [True, False])
    def test_batch_revert_after_watcher_ran(self, onlychanged):
        """Only the deferred watcher should fold the change and its revert together."""
        class P(param.Parameterized):
            x = param.Integer()
            y = param.Integer()

        def revert(event):
            if event.new == 1:
                p.x = 0

        p = P()
        deferred, seen = [], []
        p.param.watch(lambda e: deferred.append((e.old, e.new)), 'x', precedence=0)
        p.param.watch(lambda e: setattr(p, 'x', 1), 'y', precedence=1)
        p.param.watch(lambda e: seen.append((e.old, e.new)), 'x', precedence=2, onlychanged=onlychanged)
        p.param.watch(revert, 'x', precedence=3)

        with batch():
            p.y = 1

        assert seen == [(0, 1), (1, 0)]
        assert deferred == []

    def test_batch_keeps_precedence_order_when_folding(self):
        class P(param.Parameterized):
            x = param.Number(default=0)
            y = param.Number(default=0)

        a, b = P(), P()
        order = []
        a.param.watch(lambda e: (order.append('a'), setattr(b, 'y', 1)), 'x', precedence=2)
        b.param.watch(lambda *e: order.append('b-low'), ['x', 'y'], precedence=0)
        b.param.watch(lambda *e: order.append('b-high'), ['x', 'y'], precedence=5)

        with batch():
            a.x = 1
            b.x = 1

        # b-low ran before the write to y, so it hears about it in the next pass.
        assert order == ['b-low', 'a', 'b-high', 'b-low']

    @pytest.mark.parametrize('source_first', [True, False])
    def test_batch_settles_converging_relays_before_notifying(self, source_first):
        class P(param.Parameterized):
            x = param.Integer(0, allow_refs=True)
            y = param.Integer(0)

        source = P()
        mid = P(x=source.param.x)
        target = P(x=param.bind(lambda x, y: x + y, mid.param.x, mid.param.y))
        calls = []
        target.param.watch(lambda e: calls.append((e.old, e.new)), 'x')

        with batch():
            if source_first:
                source.x = 5
                mid.y = 1
            else:
                mid.y = 1
                source.x = 5

        assert calls == [(0, 6)]

    @pytest.mark.parametrize('chain_first', [True, False])
    @pytest.mark.parametrize('kind', ['parameter', 'rx', 'mixed'])
    def test_batch_evaluates_bind_once_across_reference_chain(self, chain_first, kind):
        """The bind should see only the final inputs, regardless of registration order."""
        class P(param.Parameterized):
            x = param.Integer(allow_refs=True)

        inputs = []

        def total(*values):
            inputs.append(values)
            return sum(values)

        chain = [P() for _ in range(11)]
        refs = [node.param.x for node in chain]
        if kind == 'rx':
            refs = [ref.rx() for ref in refs]
        elif kind == 'mixed':
            refs[::2] = [ref.rx() for ref in refs[::2]]
        bound = param.bind(total, *refs)
        target = P()
        if not chain_first:
            target.x = bound
        for source, follower in zip(chain, chain[1:]):
            follower.x = source.param.x
        if chain_first:
            target.x = bound
        inputs.clear()
        calls = []
        target.param.watch(lambda e: calls.append((e.old, e.new)), 'x')

        with batch():
            chain[0].x = 2
            chain[0].x = 1

        assert inputs == [(1,) * len(chain)]
        assert calls == [(0, len(chain))]

    def test_batch_reference_cycle(self):
        """Competing relays should settle even when two followers refer to each other."""
        class P(param.Parameterized):
            x = param.Integer(allow_refs=True)

        source, a, b = P(), P(), P()
        a.x = param.bind(max, source.param.x, b.param.x)
        b.x = a.param.x
        target = P(x=param.bind(lambda x, y: x + y, source.param.x, b.param.x))

        with batch():
            source.x = 1

        assert (a.x, b.x, target.x) == (1, 1, 2)

    def test_batch_rewires_reference_during_flush(self):
        """A relay that already ran can acquire another input during the same flush."""
        class P(param.Parameterized):
            x = param.Integer(allow_refs=True)

        source, follower = P(), P()
        target = P(x=source.param.x)

        def rewire(x):
            if x:
                target.x = follower.param.x
            return x

        switch = P(x=param.bind(rewire, source.param.x))
        follower.x = source.param.x.rx() + 1
        calls = []
        target.param.watch(lambda e: calls.append((e.old, e.new)), 'x')

        with batch():
            source.x = 2

        assert (switch.x, follower.x, target.x) == (2, 3, 3)
        assert calls == [(0, 3)]

    def test_batch_reference_chain_dispatches_each_follower_once(self):
        class Node(param.Parameterized):
            value = param.Parameter(default=0, allow_refs=True)
            other = param.Parameter(default=0)

        nodes = [Node()]
        for _ in range(5):
            nodes.append(Node(value=nodes[-1].param.value))
        calls = {i: 0 for i in range(len(nodes))}
        for i, node in enumerate(nodes):
            node.param.watch(lambda *e, i=i: calls.__setitem__(i, calls[i] + 1), ['value', 'other'])

        with batch():
            for node in nodes:
                node.other = 1
            nodes[0].value = 1

        assert all(node.value == 1 for node in nodes)
        assert calls == dict.fromkeys(calls, 1)

    def test_batch_follower_reached_only_through_follower_dispatches_once(self):
        class Table(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=())

        class Editor(param.Parameterized):
            rows = param.ClassSelector(class_=tuple, default=(), allow_refs=True)
            analyst = param.String(default='')

            @param.depends('rows', 'analyst', watch=True)
            def _reparse(self):
                self.parses.append((self.rows, self.analyst))

        table = Table()
        first = Editor(rows=table.param.rows)
        second = Editor(rows=first.param.rows)
        first.parses, second.parses = [], []

        with batch():
            second.analyst = 'a'
            table.rows = (1,)

        assert first.parses == [((1,), '')]
        assert second.parses == [((1,), 'a')]

    @pytest.mark.skipif(sys.implementation.name == 'pypy', reason='Relies on reference counting')
    @pytest.mark.parametrize('where', ['watcher', 'block', 'both'])
    def test_batch_error_freed_without_gc(self, where):
        # An exception raised out of batch(), from a watcher while flushing
        # or from the block itself, must not be kept alive by a reference
        # cycle through the frames it was raised from.
        class Payload:
            pass

        class P(param.Parameterized):
            x = param.Number(default=1)

        p = P()
        held = [Payload()]
        ref = weakref.ref(held[0])

        def bad(*events):
            raise RuntimeError(held[0])

        if where != 'block':
            p.param.watch(bad, 'x')

        gc.collect()
        gc.disable()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                try:
                    with batch():
                        p.x = 2
                        if where != 'watcher':
                            raise ValueError(held[0])
                except (ValueError, RuntimeError):
                    pass
            held.clear()
            assert ref() is None
        finally:
            gc.enable()


@pytest.mark.parametrize(('on_class', 'what'), [(False, 'value'), (False, 'precedence'), (True, 'value')])
def test_bulk_watch_and_unwatch_keep_a_live_list(on_class, what):
    """Replacing the list per operation copies a quadratic number of entries."""
    class P(param.Parameterized):
        x = param.Number()

    params = P.param if on_class else P().param
    first = params.watch(int, 'x', what=what)
    registry = params.x.watchers if on_class or what != 'value' else params.watchers['x']
    live = registry[what]
    watchers = [first] + [params.watch(int, 'x', what=what) for _ in range(99)]
    assert live == watchers
    for watcher in watchers:
        assert live[0] is watcher
        params.unwatch(watcher)
    assert live == []


def test_unwatch_rechecks_position_after_reentrant_equality():
    """A callback comparison can remove a watcher ahead of the match."""
    class Callback:
        def __call__(self, event):
            pass

        def __eq__(self, other):
            assert not param.parameterized._watcher_lock.locked()
            first.remove()
            return False

    obj = SimpleWatchExample()
    first = obj.param.watch(Callback(), 'a')
    match = obj.param.watch(int, 'a')
    last = obj.param.watch(str, 'a')
    live = obj.param.watchers['a']['value']
    match.remove()
    assert live == [last]


def _run_concurrently(fn, n_threads=8):
    barrier = threading.Barrier(n_threads)
    errors = []

    def target(i):
        try:
            barrier.wait(timeout=5)
            fn(i)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=target, args=(i,)) for i in range(n_threads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    return errors


class TestConcurrentWatcherRegistration:

    def test_unwatch_from_finalizer_during_swap_does_not_deadlock(self, monkeypatch):
        """Finalizers can remove both parameter and rx watchers during a swap."""
        class P(param.Parameterized):
            x = param.Number(0)

        p = P()
        dead = p.param.watch(lambda event: None, 'x')
        source = param.rx(0)
        subscription = source._subscribe(lambda event: None)
        lock = param.parameterized._watcher_lock
        subscriber_lock = param.reactive._subscriber_lock
        finalized = []

        class CheckedSubscriberLock:
            def __enter__(self):
                assert not lock.locked()
                subscriber_lock.acquire()

            def __exit__(self, *exc_info):
                subscriber_lock.release()

        class FinalizerOnAcquire:
            def __enter__(self):
                if not lock.acquire(timeout=2):
                    raise RuntimeError('deadlock')
                if not finalized:
                    finalized.append(True)
                    try:
                        subscription.remove()
                        p.param.unwatch(dead)
                    except BaseException:
                        lock.release()
                        raise

            def __exit__(self, *exc_info):
                lock.release()

        monkeypatch.setattr(param.parameterized, '_watcher_lock', FinalizerOnAcquire())
        monkeypatch.setattr(param.reactive, '_subscriber_lock', CheckedSubscriberLock())
        live = p.param.watch(lambda event: None, 'x')
        assert p.param.watchers['x']['value'] == [live]
        assert not source._subscribers

    def test_concurrent_watch_keeps_every_watcher(self):
        class P(param.Parameterized):
            x = param.Number(default=0)

        n_threads = 8
        for _ in range(150):
            p = P()
            errors = _run_concurrently(lambda i: p.param.watch(lambda e: None, 'x'), n_threads)
            assert errors == []
            assert len(p.param.watchers['x']['value']) == n_threads

    def test_concurrent_watch_and_unwatch(self):
        class P(param.Parameterized):
            x = param.Number(default=0)

        p = P()
        keep = [p.param.watch(lambda e: None, 'x') for _ in range(8)]

        def churn(i):
            for _ in range(50):
                p.param.unwatch(p.param.watch(lambda e: None, 'x'))

        assert _run_concurrently(churn) == []
        assert p.param.watchers['x']['value'] == keep

    def test_concurrent_metadata_watch_uses_one_parameter(self, monkeypatch):
        class P(param.Parameterized):
            x = param.Number(default=0)

        p = P()
        calls = []
        barrier = threading.Barrier(2)
        instantiate = param.parameterized._instantiate_param_obj

        def copy_parameter(*args):
            parameter = instantiate(*args)
            barrier.wait(timeout=5)
            return parameter

        def register(i):
            p.param.watch(lambda e: calls.append(i), 'x', what='precedence')

        monkeypatch.setattr(param.parameterized, '_instantiate_param_obj', copy_parameter)
        assert _run_concurrently(register, 2) == []
        p.param.x.precedence = 1
        assert sorted(calls) == [0, 1]

    @pytest.mark.parametrize('what', ['value', 'precedence'])
    def test_watch_during_dispatch_starts_with_next_event(self, what, monkeypatch):
        """Pause the first comparison while another thread registers a watcher."""
        class P(param.Parameterized):
            x = param.Number(0)

        p = P()
        calls = []
        barrier = threading.Barrier(2, timeout=5)

        def changed(event):
            if event.new == 1:
                barrier.wait()
                barrier.wait()
            return True

        def write(value):
            if what == 'value':
                p.x = value
            else:
                p.param.x.precedence = value

        def run(i):
            if i == 0:
                write(1)
            else:
                barrier.wait()
                p.param.watch(lambda e: calls.append(('late', e.new)), 'x', what=what)
                barrier.wait()

        monkeypatch.setattr(param.parameterized.Parameters, '_changed', staticmethod(changed))
        p.param.watch(lambda e: calls.append(('first', e.new)), 'x', what=what)
        assert _run_concurrently(run, 2) == []
        write(2)
        assert calls == [('first', 1), ('first', 2), ('late', 2)]

    def test_unwatch_during_comparison_does_not_skip_the_next(self, monkeypatch):
        class P(param.Parameterized):
            x = param.Number(default=0)

        calls = []

        def changed(event):
            P.param.unwatch(watcher)
            return True

        monkeypatch.setattr(param.parameterized.Parameters, '_changed', staticmethod(changed))
        watcher = P.param.watch(lambda e: calls.append('first'), 'x', what='precedence')
        P.param.watch(lambda e: calls.append('second'), 'x', what='precedence')
        P.param.x.precedence = 1
        assert calls == ['first', 'second']


class TestConcurrentRefRewiring:

    def test_concurrent_updates_keep_both_references(self, monkeypatch):
        class P(param.Parameterized):
            x = param.Number(default=0, allow_refs=True)
            y = param.Number(default=0, allow_refs=True)

        source, target = P(), P()
        barrier = threading.Barrier(2)
        rewatch = param.parameterized.Parameters._rewatch_refs

        def together(*args):
            barrier.wait(timeout=5)
            rewatch(*args)

        monkeypatch.setattr(param.parameterized.Parameters, '_rewatch_refs', together)
        refs = [('x', source.param.x), ('y', source.param.y.rx() + 1)]
        assert _run_concurrently(lambda i: setattr(target, *refs[i]), 2) == []
        source.x = 2
        source.y = 3
        assert (target.x, target.y) == (2, 4)

    def test_rx_unsubscribe_during_invalidation(self):
        """An inline invalidator can drop a subscription while dispatch collects readers."""
        source = param.rx(0)
        calls = []

        class Reader:
            def invalidate(self, event, invalidation):
                watcher.remove()

        reader = Reader()
        invalidate = param.parameterized._WeakInvalidator(reader.invalidate, unbatched=True)
        watcher = source._subscribe(invalidate)
        source.rx.watch(calls.append)
        source.rx.value = 1
        assert calls == [1]

    def test_concurrent_dynamic_dependencies_follow_only_current_source(self):
        class Source(param.Parameterized):
            x = param.Number(default=0)

        calls = []

        class Target(param.Parameterized):
            source = param.Parameter()

            @param.depends('source.x', watch=True)
            def record(self):
                calls.append(self.source.x)

        for _ in range(30):
            sources = [Source() for _ in range(8)]
            target = Target(source=sources[0])
            assert _run_concurrently(lambda i: setattr(target, 'source', sources[i])) == []
            calls.clear()
            for source in sources:
                source.x = 1
            assert calls == [1]

    def test_concurrent_ref_updates_leave_one_ref_watcher(self):
        class Source(param.Parameterized):
            x = param.Number(default=0)

        class Target(param.Parameterized):
            x = param.Number(default=0, allow_refs=True)

        sources = [Source() for _ in range(8)]
        target = Target()

        def repoint(i):
            for _ in range(30):
                target.x = sources[i].param.x

        assert _run_concurrently(repoint) == []
        assert len(target._param__private.ref_watchers) == 1
        current = target._param__private.refs['x'].owner
        registered = [
            s for s in sources
            if any(getattr(w.fn, '__self__', None) is not None and w.fn.__self__.self is target
                   for w in s.param.watchers.get('x', {}).get('value', []))
        ]
        assert registered == [current]


@pytest.fixture
def count_changed():
    # Restore the classmethod descriptor itself; monkeypatch would put
    # back the bound method returned by getattr.
    descriptor = param.parameterized.Parameters.__dict__['_changed']
    calls = []

    def counting(cls, event):
        calls.append(event)
        return descriptor.__func__(cls, event)

    param.parameterized.Parameters._changed = classmethod(counting)
    try:
        yield calls
    finally:
        param.parameterized.Parameters._changed = descriptor


@pytest.mark.parametrize('what', ['value', 'precedence'])
def test_changed_comparison_runs_once_per_event(count_changed, what):
    class P(param.Parameterized):
        x = param.List(default=[])

    def set_x(value):
        if what == 'value':
            target.x = value
        else:
            target.param.x.precedence = value

    target = P() if what == 'value' else P
    acc = Accumulator()
    for _ in range(5):
        target.param.watch(acc, 'x', what=what)
    target.param.watch(acc, 'x', what=what, onlychanged=False)

    set_x([{'a': 1}] if what == 'value' else 3)
    assert len(count_changed) == 1
    assert acc.call_count() == 6

    count_changed.clear()
    acc.args.clear()
    acc.kwargs.clear()
    set_x([{'a': 1}] if what == 'value' else 3)
    assert len(count_changed) == 1
    assert acc.call_count() == 1


def _run_in_thread(fn, context=None):
    """Run ``fn`` to completion in a new thread, in ``context`` or a fresh
    one, and return what it returned or raise what it raised.
    """
    result = {}

    def target():
        try:
            result['value'] = (context or contextvars.Context()).run(fn)
        except BaseException as e:
            result['error'] = e

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    if 'error' in result:
        raise result['error']
    return result.get('value')


class TestWatchStateIsolation:

    def setup_method(self):
        class P(param.Parameterized):
            x = param.Number(default=0)
            y = param.Number(default=0)

        self.p = P()
        self.calls = []
        self.p.param.watch(
            lambda *events: self.calls.extend(
                (e.name, e.new, threading.get_ident()) for e in events
            ), ['x', 'y']
        )

    @pytest.mark.parametrize('use', [
        lambda obj: batch_call_watchers(obj),
        lambda obj: discard_events(obj),
    ], ids=['batch_call_watchers', 'discard_events'])
    def test_other_thread_is_not_batched(self, use):
        with use(self.p):
            ident = _run_in_thread(lambda: (setattr(self.p, 'y', 1), threading.get_ident())[1])
            assert self.calls == [('y', 1, ident)]

    def test_discard_events_keeps_events_of_other_thread(self):
        with discard_events(self.p):
            self.p.x = 1
            _run_in_thread(lambda: setattr(self.p, 'y', 1))
        assert [c[:2] for c in self.calls] == [('y', 1)]

    @pytest.mark.parametrize('outer', [
        lambda obj: batch(), batch_call_watchers,
    ], ids=['batch', 'batch_call_watchers'])
    def test_batch_relay_does_not_drain_another_threads_queue(self, outer):
        class Follower(param.Parameterized):
            value = param.Number(allow_refs=True)

        follower = Follower(value=self.p.param.y.rx() + 1)

        def update():
            with batch():
                self.p.y = 2
            return threading.get_ident()

        with outer(self.p):
            self.p.x = 1
            ident = _run_in_thread(update, contextvars.copy_context())
            assert follower.value == 3
            assert self.calls == [('y', 2, ident)]
        assert self.calls == [('y', 2, ident), ('x', 1, threading.get_ident())]

    def test_queued_watcher_does_not_defer_another_threads_write(self):
        def write_y(event):
            _run_in_thread(lambda: setattr(self.p, 'y', 2), contextvars.copy_context())
            assert [c[:2] for c in self.calls] == [('x', 1), ('y', 2)]

        self.p.param.watch(write_y, 'x', queued=True)
        self.p.x = 1

    def test_pickle_does_not_copy_active_batch(self):
        obj = SimpleWatchExample()
        obj.param.watch(obj.method, 'a')
        with batch_call_watchers(obj):
            obj.a = 1
            restored = pickle.loads(pickle.dumps(obj))
            restored.a = 2
            assert restored.b == 4
            assert obj.b == 0
        assert obj.b == 2

    def test_batch_flag_not_left_set_by_overlapping_threads(self):
        entered, release = threading.Event(), threading.Event()

        def other():
            with batch_call_watchers(self.p):
                entered.set()
                release.wait(timeout=5)
                self.p.y = 2

        thread = threading.Thread(target=contextvars.Context().run, args=(other,))
        try:
            with batch_call_watchers(self.p):
                thread.start()
                assert entered.wait(timeout=5)
                self.p.x = 1
        finally:
            release.set()
            thread.join(timeout=5)
        assert not thread.is_alive()

        assert not self.p.param._BATCH_WATCH
        assert sorted(c[:2] for c in self.calls) == [('x', 1), ('y', 2)]
        self.p.x = 3
        assert self.calls[-1][:2] == ('x', 3)

    def test_concurrent_updates_deliver_every_event(self):
        n_threads, n_updates = 4, 20
        barrier = threading.Barrier(n_threads)

        def update(i):
            barrier.wait(timeout=5)
            for k in range(n_updates):
                self.p.param.update(x=i * 1000 + k + 1)

        threads = [threading.Thread(target=update, args=(i,)) for i in range(n_threads)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert len(self.calls) == n_threads * n_updates
        assert not self.p.param._BATCH_WATCH
        self.p.x = -1
        assert self.calls[-1][:2] == ('x', -1)

    def test_trigger_in_other_thread_does_not_mark_sets_as_triggered(self):
        events = []
        self.p.param.watch(events.append, 'y')
        started, release = threading.Event(), threading.Event()

        def block(event):
            started.set()
            release.wait(timeout=5)

        self.p.param.watch(block, 'x')
        thread = threading.Thread(
            target=contextvars.Context().run, args=(self.p.param.trigger, 'x')
        )
        thread.start()
        try:
            assert started.wait(timeout=5)
            self.p.y = 0
        finally:
            release.set()
            thread.join(timeout=5)
        assert not thread.is_alive()

        assert events == []

    def test_trigger_flag_reset_when_watcher_raises(self):
        def fail(event):
            raise RuntimeError('fail')

        self.p.param.watch(fail, 'x')
        with pytest.raises(RuntimeError):
            self.p.param.trigger('x')
        assert not self.p.param._TRIGGER
        self.p.y = 0
        assert self.calls == [('x', 0, threading.get_ident())]

    def test_update_error_restores_outer_batch_flag(self):
        with batch_call_watchers(self.p):
            with pytest.raises(ValueError):
                self.p.param.update(z=1)
            assert self.p.param._BATCH_WATCH
            self.p.x = 1
            assert self.calls == []
        assert self.calls[0][:2] == ('x', 1)

    @pytest.mark.parametrize('operation', ['update', 'queued_watcher'])
    def test_aborted_dispatch_does_not_replay_pending_events(self, operation):
        def fail(event):
            self.p.y = 1
            raise ValueError('failed')

        if operation == 'update':
            with pytest.raises(ValueError):
                self.p.param.update(y=1, unknown=2)
        else:
            self.p.param.watch(fail, 'x', queued=True)
            with pytest.raises(ValueError, match='failed'):
                self.p.x = 1

        self.calls.clear()
        self.p.y = 2
        assert [c[:2] for c in self.calls] == [('y', 2)]

    def test_invalid_trigger_keeps_outer_events(self):
        with batch_call_watchers(self.p):
            self.p.x = 1
            with pytest.raises(KeyError):
                self.p.param.trigger('unknown')
        assert [c[:2] for c in self.calls] == [('x', 1)]

    def test_copied_context_does_not_outlive_batch(self):
        with batch_call_watchers(self.p):
            context = contextvars.copy_context()
        context.run(setattr, self.p, 'x', 1)
        assert [c[:2] for c in self.calls] == [('x', 1)]

    def test_inherited_context_in_other_thread_is_not_batched(self):
        with batch_call_watchers(self.p):
            _run_in_thread(lambda: setattr(self.p, 'x', 1), contextvars.copy_context())
            assert [c[:2] for c in self.calls] == [('x', 1)]


class TestEventModeIsolation:

    @pytest.mark.parametrize('where', ['same_thread', 'other_thread', 'nested_trigger'])
    def test_update_does_not_stop_event_reset_on_another_instance(self, where):
        class P(param.Parameterized):
            e = param.Event(per_instance=False)
            other = param.Event()

        a, b = P(), P()

        def fire(event):
            b.e = True

        def on_update(event):
            if where == 'same_thread':
                fire(event)
            elif where == 'other_thread':
                _run_in_thread(lambda: fire(event), contextvars.copy_context())
            else:
                _run_in_thread(lambda: b.param.trigger('other'), contextvars.copy_context())

        fired = []
        b.param.watch(fired.append, 'e')
        b.param.watch(fire, 'other')
        a.param.watch(on_update, 'e')
        a.param.update(e=True)
        assert [event.new for event in fired] == [True]
        assert b.e is False

    def test_update_does_not_stop_event_reset_in_other_thread(self):
        class P(param.Parameterized):
            e = param.Event()

        p = P()

        def fire():
            p.e = True
            return p.e

        def on_update(event):
            assert p.e is True
            assert _run_in_thread(fire, contextvars.copy_context()) is False

        p.param.watch(on_update, 'e')
        p.param.update(e=True)

    @pytest.mark.parametrize('failure', ['setter', 'watcher'])
    def test_event_resets_after_update_raises(self, failure):
        class P(param.Parameterized):
            e = param.Event()
            x = param.Number(default=0)

        def fail(event):
            raise ValueError('failed')

        p = P()
        p.param.watch(fail, 'x')
        with pytest.raises(ValueError):
            p.param.update(e=True, x='not a number' if failure == 'setter' else 1)
        p.e = True
        assert p.e is False
