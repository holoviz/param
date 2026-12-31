import asyncio
import contextvars
import gc
import sys
import threading
import time
import warnings
import weakref

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import param
import pytest

from param._utils import ParamFutureWarning
from param.parameterized import Skip, _syncing, resolve_ref
from param.reactive import bind, rx


async def wait_for_async_ref(obj, name, *, delay=0.0, timeout=0.5, interval=0.005):
    if delay:
        await asyncio.sleep(delay)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = obj._param__private.async_refs.get(name)
        if task is not None:
            return task
        await asyncio.sleep(interval)
    pytest.fail(f"Async ref {name!r} was not registered within {timeout} seconds")


async def wait_for_value(obj, attr, expected, *, delay=0.0, timeout=0.5, interval=0.005):
    if delay:
        await asyncio.sleep(delay)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if getattr(obj, attr) == expected:
            return
        await asyncio.sleep(interval)
    pytest.fail(f"{attr} on {type(obj).__name__} never became {expected!r}")

class Parameters(param.Parameterized):

    string = param.String(default="string", allow_refs=True)

    dictionary = param.Dict(default={}, allow_refs=True, nested_refs=True)

    string_list = param.List(default=[], item_type=str, allow_refs=True, nested_refs=True)

    no_refs = param.Parameter(allow_refs=False)

    @param.depends('string')
    def formatted_string(self):
        if self.string.endswith('?'):
            raise Skip()
        return self.string + '!'

    @param.depends('string')
    def formatted_string_skip_return(self):
        if self.string.endswith('?'):
            return Skip
        return self.string + '!'

class Subclass(Parameters):

    no_refs = param.Parameter()

class SubclassOverride(Parameters):

    no_refs = param.Parameter(allow_refs=True)

class Nested(param.Parameterized):

    subobject = param.ClassSelector(class_=Parameters)

    @param.depends('subobject.string')
    def string(self):
        return self.subobject.string + '!'


def test_class_explicit_no_refs():
    assert Parameters._param__private.explicit_no_refs == ['no_refs']

def test_subclass_explicit_no_refs():
    assert Subclass._param__private.explicit_no_refs == ['no_refs']

def test_subclass_explicit_no_refs_override():
    assert SubclassOverride._param__private.explicit_no_refs == []

def test_parameterized_warns_explicit_no_ref():
    class ImplicitRefsParameters(param.Parameterized):
        parameter = param.Parameter(default="string")

    p = Parameters()
    with pytest.raises(Exception) as e:
        ImplicitRefsParameters(parameter=p.param.string)
    assert f"Parameter 'parameter' on {ImplicitRefsParameters} is being given a valid parameter reference <param.parameterized.String" in str(e.value)

def test_parameter_ref():
    p = Parameters()
    p2 = Parameters(string=p.param.string)

    assert p.string == p2.string
    p.string = 'new_string'
    assert p2.string == 'new_string'

def test_param_ref_no_desync_on_trigger():
    # See https://github.com/holoviz/param/issues/1076
    p = Parameters(string='foo')
    p2 = Parameters(string=p.param.string)

    assert p.string == p2.string == 'foo'

    p2.param.trigger('string')

    p.string = 'bar'

    assert p.string == p2.string == 'bar'

def test_parameter_ref_update():
    p = Parameters()
    p2 = Parameters(string=p.param.string)
    p3 = Parameters(string='new string')

    p2.string = p3.param.string
    assert p2.string == 'new string'
    p.string = 'still linked'
    assert p2.string != 'still linked'
    p3.string = 'newly linked'
    assert p2.string == 'newly linked'

def test_parameter_ref_update_falsy_source():
    # _update_ref removes the old ref's watcher via Watcher.remove(),
    # which must resolve the owner via `inst is None`, not `inst or
    # cls`: a falsy source (e.g. one defining __len__) must not be
    # mistaken for a missing inst, or its watcher leaks (registered on
    # the instance, but "removed" from the class, which is a no-op).
    class FalsySource(param.Parameterized):
        string = param.String(default="string")

        def __len__(self):
            return 0

    src1 = FalsySource(string="from src1")
    assert not src1

    p2 = Parameters(string=src1.param.string)
    assert src1._param__private.watchers['string']['value']

    p3 = Parameters(string="from src3")
    p2.string = p3.param.string
    assert p2.string == "from src3"

    # The watcher registered on src1 while it was the ref source must
    # be gone now that p2 points at p3 instead.
    assert src1._param__private.watchers['string']['value'] == []

@pytest.mark.parametrize('make_ref', [
    lambda p: p.param.string,
    lambda p: bind(lambda x: x, p.param.string),
    lambda p: bind(lambda x: x, p.param.string.rx()),
    lambda p: p.param.string.rx(),
], ids=['param', 'bind', 'bind_rx', 'rx'])
def test_parameter_ref_overwrite_with_value_removes_watchers(make_ref):
    p = Parameters()
    targets = []
    for _ in range(5):
        p2 = Parameters(string=make_ref(p))
        p2.string = 'plain'
        targets.append(weakref.ref(p2))
    del p2
    gc.collect()

    assert p._param__private.watchers.get('string', {}).get('value', []) == []
    assert all(t() is None for t in targets)

def test_parameter_ref_overwrite_with_value_keeps_other_refs():
    p = Parameters()
    p2 = Parameters(string=p.param.string, string_list=[p.param.string])

    p2.string = 'plain'
    assert p2._param__private.refs.keys() == {'string_list'}
    p.string = 'linked'
    assert p2.string == 'plain'
    assert p2.string_list == ['linked']
    assert len(p._param__private.watchers['string']['value']) == 1
    ref_watchers = p2._param__private.ref_watchers
    assert len(ref_watchers) == 1
    assert ref_watchers[0][0] == ('string_list',)

def test_constructor_ref_overwrite_with_value():
    p = Parameters(string='linked')
    p2 = Parameters(string=p.param.string)
    assert p2.string == 'linked'
    assert len(p2._param__private.ref_watchers) == 1

    p2.string = 'plain'
    assert p2._param__private.refs == {}
    assert p2._param__private.ref_watchers == []
    assert p._param__private.watchers['string']['value'] == []
    p.string = 'changed'
    assert p2.string == 'plain'

def test_parameter_ref_update_context():
    p = Parameters(string='linked')
    p2 = Parameters(string=p.param.string)

    assert p2.string == 'linked'
    with p2.param.update(string='override'):
        assert p2.string == 'override'
        p.string = 'not yet linked'
        assert p2.string == 'override'
    assert p2.string == 'not yet linked'
    p.string = 'relinked'
    assert p2.string == 'relinked'

def test_bind_ref():
    p = Parameters()
    p2 = Parameters(string=bind(lambda x: x + '!', p.param.string))
    assert p2.string == 'string!'
    p.string = 'new string'
    assert p2.string == 'new string!'

def test_bind_ref_skip():
    p = Parameters()

    def skip_fn(s):
        if s == 'invalid':
            raise Skip()
        return s + '!'
    p2 = Parameters(string=bind(skip_fn, p.param.string))
    assert p2.string == 'string!'
    p.string = 'new string'
    assert p2.string == 'new string!'
    p.string = 'invalid'
    assert p2.string == 'new string!'

def test_reactive_ref():
    string = rx('string')
    rx_string = string+'!'
    p = Parameters(string=rx_string)
    assert p.string == 'string!'
    string.rx.value = 'new string'
    assert p.string == 'new string!'

def test_nested_list_parameter_ref():
    p = Parameters()
    p2 = Parameters(string_list=[p.param.string, 'other'])
    p3 = Parameters(string='foo')

    assert p2.string_list == ['string', 'other']
    p2.string_list = [p3.param.string, 'another']
    assert p2.string_list == ['foo', 'another']

def test_nested_nested_parameter_ref_not_overwritten():
    # Ensure refs are not removed when updating another ref
    p = Parameters(string='bar')
    p2 = Parameters(string='foo')
    p3 = Parameters(string=p.param.string, string_list=[p2.param.string, 'other'])
    p4 = Parameters()

    assert p3.string_list == ['foo', 'other']
    p3.string = p4.param.string
    p.string = 'fizz'
    p2.string = 'buzz'
    assert p3.string == 'string'
    assert p3.string_list == ['buzz', 'other']

def test_nested_dict_key_parameter_ref():
    p = Parameters()
    p2 = Parameters(dictionary={p.param.string: 'value'})
    p3 = Parameters(string='foo')

    assert p2.dictionary == {'string': 'value'}
    p2.dictionary = {p3.param.string: 'new_value'}
    assert p2.dictionary == {'foo': 'new_value'}

def test_nested_dict_value_parameter_ref():
    p = Parameters()
    p2 = Parameters(dictionary={'key': p.param.string})
    p3 = Parameters(string='foo')

    assert p2.dictionary == {'key': 'string'}
    p2.dictionary = {'new key': p3.param.string}
    assert p2.dictionary == {'new key': 'foo'}

def test_nested_param_method_ref():
    p = Parameters()
    nested = Nested(subobject=p)
    p2 = Parameters(string=nested.string)

    assert p2.string == 'string!'
    p.string = 'new string'
    assert p2.string == 'new string!'

def test_nested_param_method_skip():
    p = Parameters()
    p2 = Parameters(string=p.formatted_string)

    assert p2.string == 'string!'
    p.string = 'new string?'
    assert p2.string == 'string!'

def test_nested_param_method_skip_return():
    p = Parameters()
    p2 = Parameters(string=p.formatted_string_skip_return)

    assert p2.string == 'string!'
    p.string = 'new string?'
    assert p2.string == 'string!'

async def test_async_function_ref():
    async def gen_strings():
        await asyncio.sleep(0.02)
        return 'string!'

    p = Parameters(string=gen_strings)

    await asyncio.sleep(0.1)
    assert p.string == 'string!'

async def _coroutine_string():
    return 'string!'

async def _async_gen_string():
    yield 'string!'

def _gen_string():
    yield 'string!'

async def _coroutine_concat(a, b):
    return a + b

BARE_ASYNC_REFS = [
    pytest.param(_coroutine_string, r"param\.bind\(_coroutine_string\)", id='coroutine'),
    pytest.param(_async_gen_string, r"param\.bind\(_async_gen_string\)", id='async_gen'),
    pytest.param(_gen_string, r"param\.bind\(_gen_string\)", id='gen'),
    pytest.param(
        partial(_coroutine_concat, 'string', '!'),
        r"param\.bind\(_coroutine_concat, \.\.\.\)", id='partial'
    ),
]

BARE_ASYNC_FUNCTIONS = [pytest.param(p.values[0], id=p.id) for p in BARE_ASYNC_REFS]

@pytest.mark.parametrize('fn', BARE_ASYNC_FUNCTIONS)
async def test_bare_async_ref_resolves_on_init_without_warning(fn):
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        p = Parameters(string=fn)
    await wait_for_value(p, 'string', 'string!')

@pytest.mark.parametrize('fn', BARE_ASYNC_FUNCTIONS)
async def test_bare_async_ref_resolves_on_set_without_warning(fn):
    p = Parameters()
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        p.string = fn
    await wait_for_value(p, 'string', 'string!')

@pytest.mark.parametrize('fn, match', BARE_ASYNC_REFS)
async def test_bare_async_ref_warns_in_rx(fn, match):
    with pytest.warns(ParamFutureWarning, match=match):
        expr = rx(fn)
    await wait_for_value(expr.rx, 'value', 'string!')

@pytest.mark.parametrize('fn, match', BARE_ASYNC_REFS)
async def test_bound_async_ref_in_rx_does_not_warn(fn, match):
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr = rx(bind(fn))
    await wait_for_value(expr.rx, 'value', 'string!')

@pytest.mark.parametrize('fn', BARE_ASYNC_FUNCTIONS)
async def test_bare_async_function_on_non_ref_parameter_is_kept(fn):
    class NoRefs(param.Parameterized):
        value = param.Parameter()

    p = NoRefs(value=fn)
    await asyncio.sleep(0.1)
    assert p.value is fn

@pytest.mark.parametrize('resolve', [
    pytest.param(lambda fn: rx(1).rx.pipe(lambda a, b: b, fn), id='pipe_arg'),
    pytest.param(lambda fn: rx([1]) + [fn], id='operand'),
    pytest.param(lambda fn: rx(True).rx.where(fn, 0), id='where'),
    pytest.param(lambda fn: setattr(rx(1).rx, 'value', fn), id='set_value'),
    pytest.param(lambda fn: param.reactive.collect(fn), id='collect'),
    pytest.param(
        lambda fn: rx(1).rx.pipe(lambda a, b: b, rx(2)).rx.overrides.args.__setitem__(1, fn),
        id='override'
    ),
])
def test_bare_async_ref_warns_in_rx_operations(resolve):
    with pytest.warns(ParamFutureWarning, match="function itself will be passed on") as record:
        resolve(_gen_string)
    assert not any('param.bind' in str(w.message) for w in record)

def test_bare_async_function_in_set_does_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr = rx(1).rx.pipe(lambda a, b: b, {_gen_string})
    assert expr.rx.value == {_gen_string}

@pytest.mark.skipif(sys.version_info < (3, 14), reason='Annotations are evaluated lazily from Python 3.14')
async def test_rx_async_function_with_unresolvable_annotation():
    async def fetch() -> Unresolvable:  # noqa: F821
        return 'string!'

    with pytest.warns(ParamFutureWarning, match=r"param\.bind\(fetch\)"):
        expr = rx(fetch)
    await wait_for_value(expr.rx, 'value', 'string!')

def test_rx_operation_warns_once():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', ParamFutureWarning)
        source = rx(1)
        expr = source.rx.pipe(lambda a, b: a, _gen_string)
        source.rx.value = 2
        assert expr.rx.value == 2
    assert sum(issubclass(w.category, ParamFutureWarning) for w in caught) == 1

async def _coroutine_echo(value):
    return value

async def _async_gen_echo(value):
    yield value

def _gen_echo(value):
    yield value

ARG_ASYNC_FUNCTIONS = [
    pytest.param(_coroutine_echo, id='coroutine'),
    pytest.param(_async_gen_echo, id='async_gen'),
    pytest.param(_gen_echo, id='gen'),
    pytest.param(partial(_coroutine_concat, 'string'), id='partial'),
]

@pytest.mark.parametrize('fn', ARG_ASYNC_FUNCTIONS)
async def test_rx_keeps_async_function_requiring_args_as_value(fn):
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr = rx(fn)
        await asyncio.sleep(0.05)
        assert expr.rx.value is fn

@pytest.mark.parametrize('fn', ARG_ASYNC_FUNCTIONS)
@pytest.mark.parametrize('build, expected', [
    pytest.param(lambda fn: rx(1).rx.pipe(lambda a, b: b, fn), lambda fn: fn, id='pipe_arg'),
    pytest.param(lambda fn: rx([1]) + [fn], lambda fn: [1, fn], id='operand'),
    pytest.param(lambda fn: rx(True).rx.where(fn, 0), lambda fn: fn, id='where'),
])
async def test_rx_operation_keeps_async_function_requiring_args_as_value(fn, build, expected):
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr = build(fn)
        await asyncio.sleep(0.05)
        assert expr.rx.value == expected(fn)

@pytest.mark.parametrize('fn', ARG_ASYNC_FUNCTIONS)
async def test_rx_value_set_keeps_async_function_requiring_args(fn):
    expr = rx(1)
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr.rx.value = fn
    assert expr.rx.value is fn

@pytest.mark.parametrize('fn', ARG_ASYNC_FUNCTIONS)
async def test_rx_value_set_on_async_root_keeps_async_function_requiring_args(fn):
    expr = rx(bind(_gen_string))
    await wait_for_value(expr.rx, 'value', 'string!')
    with warnings.catch_warnings():
        warnings.simplefilter('error', ParamFutureWarning)
        expr.rx.value = fn
    await asyncio.sleep(0.05)
    assert expr.rx.value is fn

async def test_rx_resolves_async_function_with_only_default_args():
    async def fetch(value='string!'):
        return value

    with pytest.warns(ParamFutureWarning, match=r"param\.bind\(fetch\)"):
        expr = rx(fetch)
    await wait_for_value(expr.rx, 'value', 'string!')

def test_parameter_still_calls_async_function_requiring_args():
    with pytest.raises(TypeError, match="missing 1 required positional argument"):
        Parameters(string=_gen_echo)

async def test_async_bind_ref():
    p = Parameters()

    async def exclaim(string):
        await asyncio.sleep(0.05)
        return string + '!'

    p2 = Parameters(string=bind(exclaim, p.param.string))
    await asyncio.sleep(0.1)
    assert p2.string == 'string!'
    p.string = 'new string'
    await asyncio.sleep(0.1)
    assert p2.string == 'new string!'

@pytest.mark.parametrize('queued', [False, True])
async def test_async_ref_not_awaiting_when_sibling_raises(queued):
    """A failed relay must invalidate older writes without promising a new result."""
    def check(value):
        if value == 'bad':
            raise ValueError('bad input')
        return [value]

    source = Parameters(string='initial')
    target = Parameters(
        string_list=bind(check, source.param.string),
        string=bind(_coroutine_echo, source.param.string),
    )
    await wait_for_value(target, 'string', 'initial')
    expr = target.param.string.rx()
    if queued:
        source.string = 'stale'
        assert expr.rx.awaiting

    with pytest.raises(ValueError, match='bad input'):
        source.string = 'bad'
    await asyncio.sleep(0)
    assert target.string == 'initial'
    assert not expr.rx.awaiting

    source.string = 'next'
    assert expr.rx.awaiting
    await wait_for_value(target, 'string', 'next')
    assert not expr.rx.awaiting

async def test_async_ref_not_awaiting_when_executor_rejects_task(monkeypatch):
    def reject(task):
        raise RuntimeError('executor closed')

    source = Parameters(string='initial')
    target = Parameters(string=bind(_coroutine_echo, source.param.string))
    await wait_for_value(target, 'string', 'initial')
    expr = target.param.string.rx()
    monkeypatch.setattr(param.parameterized, 'async_executor', reject)
    with pytest.raises(RuntimeError, match='executor closed'):
        source.string = 'bad'
    assert not expr.rx.awaiting

async def test_async_generator_ref():
    async def gen_strings():
        yield 'string?'
        await asyncio.sleep(0.02)
        yield 'string!'

    p = Parameters(string=gen_strings)

    await wait_for_value(p, 'string', 'string?', delay=0.01, timeout=0.1)
    await wait_for_value(p, 'string', 'string!', delay=0.1, timeout=0.1)

async def test_generator_ref():
    def gen_strings():
        yield 'string?'
        time.sleep(0.05)
        yield 'string!'

    p = Parameters(string=gen_strings)

    await wait_for_value(p, 'string', 'string?', delay=0.01, timeout=0.1)
    await wait_for_value(p, 'string', 'string!', delay=0.05, timeout=0.3)

async def test_async_generator_ref_cancelled():
    tasks = []
    async def gen_strings1():
        tasks.append(asyncio.current_task())
        i = 0
        while True:
            yield str(i)
            await asyncio.sleep(0.01)

    async def gen_strings2():
        tasks.append(asyncio.current_task())
        i = 0
        while True:
            yield str(i)
            await asyncio.sleep(0.01)

    p = Parameters(string=gen_strings1)
    task1 = await wait_for_async_ref(p, 'string', delay=0.01, timeout=0.1)
    assert p.string is not None
    p.string = gen_strings2
    task2 = await wait_for_async_ref(p, 'string', delay=0.01, timeout=0.1)
    assert len(tasks) == 2
    async_task1, async_task2 = tasks
    assert async_task1.done()
    assert not async_task2.done()
    assert task1 is async_task1
    assert task2 is async_task2
    assert p._param__private.async_refs['string'] is task2

async def test_async_ref_cancelled_on_dependency_change():
    started, finished = [], []

    class Source(param.Parameterized):
        x = param.Number(default=0)

    async def slow(i):
        started.append(i)
        await asyncio.sleep(0.1)
        finished.append(i)
        return str(i)

    source = Source()
    p = Parameters(string=bind(slow, source.param.x))
    for i in (1, 2, 3):
        source.x = i
        await asyncio.sleep(0.01)

    await wait_for_value(p, 'string', '3', timeout=1)
    assert started == [0, 1, 2, 3]
    assert finished == [3]

    await asyncio.sleep(0.05)
    assert 'string' not in p._param__private.async_refs

async def test_async_ref_follows_dependency_after_superseded_run():
    class Source(param.Parameterized):
        x = param.Number(default=0)

    async def slow(i):
        await asyncio.sleep(0.02)
        return str(i)

    source = Source()
    p = Parameters(string=bind(slow, source.param.x))
    source.x = 1
    await wait_for_value(p, 'string', '1')
    assert 'string' in p._param__private.refs
    assert p._param__private.syncing == set()

    source.x = 2
    await wait_for_value(p, 'string', '2')

async def test_async_ref_keeps_following_after_cancelled_run():
    class Source(param.Parameterized):
        x = param.Number(default=0)

    async def slow(i):
        await asyncio.sleep(0.1 if i == 1 else 0.01)
        return str(i)

    source = Source()
    p = Parameters(string=bind(slow, source.param.x))
    await wait_for_value(p, 'string', '0')
    values = []
    p.param.watch(lambda event: values.append(event.new), 'string')
    source.x = 1
    await asyncio.sleep(0.01)
    source.x = 2
    await wait_for_value(p, 'string', '2')
    await asyncio.sleep(0.15)
    assert values == ['2']

    source.x = 3
    await wait_for_value(p, 'string', '3')

async def test_queued_async_ref_does_not_overwrite_manual_value(monkeypatch):
    queued = []
    monkeypatch.setattr(param.parameterized, 'async_executor', queued.append)
    target = Parameters()
    target.string = _coroutine_string
    target.string = 'manual'
    run, = queued
    await run()
    assert target.string == 'manual'
    assert not target._param__private.refs


async def test_set_during_async_ref_run_unbinds_ref():
    class Source(param.Parameterized):
        x = param.Number(default=0)

    async def slow(i):
        await asyncio.sleep(0.05)
        return str(i)

    source = Source()
    p = Parameters(string=bind(slow, source.param.x))
    await wait_for_value(p, 'string', '0')
    source.x = 1
    await asyncio.sleep(0.01)
    p.string = 'user'
    await asyncio.sleep(0.1)
    assert p.string == 'user'
    assert 'string' not in p._param__private.refs

@pytest.mark.parametrize('bare', [False, True], ids=['bound', 'bare'])
async def test_async_ref_not_rerun_on_unrelated_ref_change(bare):
    runs = []

    class Source(param.Parameterized):
        x = param.Number(default=0)
        y = param.String(default='a')

    source = Source()

    async def slow(i=0):
        runs.append(i)
        await asyncio.sleep(0.01)
        return str(i)

    ref = slow if bare else bind(slow, source.param.x)
    p = Parameters(string=ref, string_list=[source.param.y])
    await wait_for_value(p, 'string', '0')
    assert runs == [0]

    source.y = 'b'
    assert p.string_list == ['b']
    await asyncio.sleep(0.05)
    assert runs == [0]

    if not bare:
        source.x = 1
        await wait_for_value(p, 'string', '1')
        assert runs == [0, 1]

async def test_generator_ref_not_rerun_on_unrelated_ref_change():
    runs = []

    class Source(param.Parameterized):
        y = param.String(default='a')

    def gen():
        runs.append(None)
        yield 'string'

    source = Source()
    p = Parameters(string=gen, string_list=[source.param.y])
    await wait_for_value(p, 'string', 'string')
    source.y = 'b'
    await asyncio.sleep(0.05)
    assert len(runs) == 1

async def test_async_generator_ref_cancelled_on_dependency_change():
    emitted = []

    class Source(param.Parameterized):
        x = param.Number(default=0)

    async def gen(i):
        while True:
            emitted.append(i)
            yield str(i)
            await asyncio.sleep(0.01)

    source = Source()
    p = Parameters(string=bind(gen, source.param.x))
    await asyncio.sleep(0.05)
    source.x = 1
    await asyncio.sleep(0.05)
    source.x = 2
    await wait_for_value(p, 'string', '2', timeout=0.5)

    emitted.clear()
    await asyncio.sleep(0.05)
    assert set(emitted) == {2}

async def test_generator_ref_cancelled():
    threads = []
    def gen_strings1():
        threads.append(threading.current_thread())
        i = 0
        while True:
            yield str(i)
            time.sleep(0.01)

    def gen_strings2():
        threads.append(threading.current_thread())
        i = 0
        while True:
            yield str(i)
            time.sleep(0.01)

    p = Parameters(string=gen_strings1)
    task1 = await wait_for_async_ref(p, 'string', delay=0.03, timeout=0.1)
    assert p.string is not None
    p.string = gen_strings2
    task2 = await wait_for_async_ref(p, 'string', delay=0.06, timeout=0.2)
    assert task1 is not task2
    assert task1.done()
    assert not task2.done()
    assert len(threads) == 2

def test_resolve_ref_parameter():
    p = Parameters()
    refs = resolve_ref(p.param.string)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_direct_inputs():
    p = Parameters()
    expr = rx(p.param.string) + '!'
    ref = bind(str, expr)

    sources = resolve_ref(ref)
    assert resolve_ref(ref, flat=True) == sources
    assert p.param.string in sources
    assert all(isinstance(dep, param.Parameter) for dep in sources)
    assert resolve_ref(ref, flat=False)[0] is expr

    nested = {'values': [ref, p.param.no_refs]}
    assert resolve_ref(nested, flat=False) == []
    first, second = resolve_ref(nested, recursive=True, flat=False)
    assert first is expr
    assert second is p.param.no_refs

def test_resolve_ref_depends_method():
    p = Parameters()
    refs = resolve_ref(p.formatted_string)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_recursive_list():
    p = Parameters()
    nested = [[p.param.string]]
    refs = resolve_ref(nested, recursive=True)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_recursive_set():
    p = Parameters()
    nested = {(p.param.string,)}  # Parameters aren't hashable
    refs = resolve_ref(nested, recursive=True)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_recursive_tuple():
    p = Parameters()
    nested = ((p.param.string,),)
    refs = resolve_ref(nested, recursive=True)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_recursive_dict():
    p = Parameters()
    nested = {'0': {'0': p.param.string}}
    refs = resolve_ref(nested, recursive=True)
    assert len(refs) == 1
    assert refs[0] is p.param.string

def test_resolve_ref_recursive_slice():
    p = Parameters()
    nested = [slice(p.param.string)]
    refs = resolve_ref(nested, recursive=True)
    assert len(refs) == 1
    assert refs[0] is p.param.string


@pytest.mark.parametrize('replacement', ['manual', 'other_ref', 'newer_value'])
def test_inflight_ref_does_not_overwrite_newer_write(replacement):
    started, resume = threading.Event(), threading.Event()

    def slow(value):
        if value == 'slow':
            started.set()
            assert resume.wait(5)
        return value

    source, other = Parameters(), Parameters(string='new')
    target = Parameters(string=bind(slow, source.param.string))
    seen = []
    target.param.watch(lambda e: seen.append(e.new), 'string')
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(setattr, source, 'string', 'slow')
        try:
            assert started.wait(5)
            if replacement == 'newer_value':
                source.string = 'new'
            else:
                target.string = 'new' if replacement == 'manual' else other.param.string
        finally:
            resume.set()
        task.result(timeout=5)

    assert target.string == 'new'
    assert seen == ['new']
    source.string = 'first'
    other.string = 'second'
    assert target.string == {'manual': 'new', 'other_ref': 'second', 'newer_value': 'first'}[replacement]


@pytest.mark.parametrize('parameter', [param.String, param.Parameter])
@pytest.mark.parametrize('kind', ['parameter', 'rx', 'bind'])
def test_relay_result_rebinds_to_reference(parameter, kind):
    """A returned reference replaces the original binding, even on an untyped target."""
    class Target(param.Parameterized):
        value = parameter(allow_refs=True)

    source, other = Parameters(), Parameters(string='other')
    ref = other.param.string
    if kind == 'rx':
        ref = ref.rx()
    elif kind == 'bind':
        ref = bind(str, ref)
    target = Target(value=bind(lambda v: ref if v == 'switch' else v, source.param.string))
    source.string = 'switch'
    assert target.value == 'other'
    source.string = 'old'
    assert target.value == 'other'
    other.string = 'new'
    assert target.value == 'new'


@pytest.mark.parametrize('generator', [False, True])
async def test_async_relay_result_rebinds_to_reference(generator):
    other = Parameters(string='other')

    async def compute():
        return other.param.string

    async def stream():
        yield other.param.string

    target = Parameters(string=stream if generator else compute)
    await wait_for_value(target, 'string', 'other')
    other.string = 'new'
    assert target.string == 'new'


def test_relay_superseded_while_resolving_returned_reference():
    """The original source can change again before its replacement is ready."""
    source, other = Parameters(), Parameters()

    def replace(value):
        source.string = 'newer'
        return value

    replacement = bind(replace, other.param.string)
    target = Parameters(string=bind(lambda v: replacement if v == 'switch' else v, source.param.string))
    source.string = 'switch'
    other.string = 'stale'
    assert target.string == 'newer'
    source.string = 'next'
    assert target.string == 'next'


def test_relay_result_does_not_replace_pending_assignment():
    """The old binding can still deliver a reference while a new one is resolving."""
    source, other, new = Parameters(), Parameters(), Parameters(string='new')
    target = Parameters(string=bind(lambda v: other.param.string if v == 'switch' else v, source.param.string))

    def compute(value):
        source.string = 'switch'
        return value

    target.string = bind(compute, new.param.string)
    other.string = 'stale'
    assert target.string == 'new'
    new.string = 'next'
    assert target.string == 'next'


def test_stale_relay_result_cannot_install_a_reference():
    source, other, target = Parameters(), Parameters(), Parameters()

    def compute(value):
        if value == 'change':
            target.string = 'manual'
            return other.param.string
        return value

    target.string = bind(compute, source.param.string)
    source.string = 'change'
    other.string = 'stale'
    assert target.string == 'manual'


@pytest.mark.parametrize('rebind', [True, False])
def test_ref_assignment_during_validation(rebind):
    started, resume = threading.Event(), threading.Event()

    class SlowString(param.String):
        def _validate(self, val):
            if val == 'slow':
                started.set()
                assert resume.wait(5)
            super()._validate(val)

    class Target(param.Parameterized):
        string = SlowString(allow_refs=True)

    source, other = Parameters(string='slow'), Parameters(string='new')
    target = Target()
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(setattr, target, 'string', source.param.string)
        try:
            assert started.wait(5)
            if rebind:
                target.string = other.param.string
            else:
                source.string = 'new'
        finally:
            resume.set()
        task.result(timeout=5)

    assert target.string == 'new'
    assert target._param__private.refs['string'] is (other if rebind else source).param.string
    source.string = 'first'
    other.string = 'second'
    assert target.string == ('second' if rebind else 'first')


def test_rewiring_preserves_unrelated_reference():
    """Both sources can change while the new binding resolves its first value."""
    source = Parameters()
    target = Parameters(string=source.param.string)
    ready, resume = threading.Event(), threading.Event()

    def slow(value):
        if not value:
            ready.set()
            assert resume.wait(5)
        return value

    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(setattr, target, 'dictionary', bind(slow, source.param.dictionary))
        try:
            assert ready.wait(5)
            source.string = 'changed'
            source.dictionary = {'x': 1}
            assert target.string == 'changed'
        finally:
            resume.set()
        task.result(timeout=5)
    assert target.dictionary == {'x': 1}


def test_ref_assignment_does_not_retry_own_writes():
    """A function writing its own input must not keep the assignment spinning."""
    source, other = Parameters(), Parameters()
    target = Parameters(string=other.param.string)

    def append(value):
        if len(value) < 20:
            source.string = value + '!'
        return value

    target.string = bind(append, source.param.string)
    assert source.string == 'string!'
    assert target.string == 'string'
    source.string = 'a sufficiently long string'
    other.string = 'changed'
    assert target.string == source.string


def test_ref_assignment_under_contention():
    """A writer that wins every initial read must not prevent binding or lose its last write."""
    source, target = Parameters(), Parameters()
    binder = threading.get_ident()
    writes = iter(['first', 'second', 'third'])
    seen = []
    target.param.watch(lambda e: seen.append(e.new), 'string')

    def slow(value):
        if not seen and threading.get_ident() == binder and (new := next(writes, None)):
            pool.submit(setattr, source, 'string', new).result(timeout=5)
        return value

    with ThreadPoolExecutor(1) as pool:
        target.string = bind(slow, source.param.string)
    assert seen == [source.string]
    assert target.string == source.string
    source.string = 'later'
    assert target.string == 'later'


def test_constant_rejects_ref_without_subscribing():
    """A reference cannot replace a constant even if their current values match."""
    source, target = Parameters(), Parameters()
    target.param.string.constant = True
    with pytest.raises(TypeError, match='Constant parameter'):
        target.string = source.param.string
    source.string = 'changed'
    assert target.string == 'string'
    assert not source.param.watchers.get('string', {}).get('value')


def test_rejected_ref_assignment_preserves_binding():
    source, other = Parameters(), Parameters()
    target = Parameters(string=source.param.string)
    with pytest.raises(ValueError):
        target.string = other.param.dictionary
    source.string = 'changed'
    assert target.string == 'changed'
    assert not other.param.watchers.get('dictionary', {}).get('value')


def test_batched_mixed_ref_evaluates_once():
    source = Parameters()
    calls = []

    def compute(value, derived):
        calls.append((value, derived))
        return str(len(calls))

    target = Parameters(string=bind(compute, source.param.string, source.param.string.rx() + '!'))
    with param.batch():
        source.string = 'changed'
    assert calls == [('string', 'string!'), ('changed', 'changed!')]
    assert target.string == '2'


def test_syncing_visible_to_watcher():
    """Panel watchers identify frontend updates by the names being synced."""
    target = Parameters()
    seen = []
    target.param.watch(lambda e: seen.append(target._param__private.syncing), 'string')
    with _syncing(target, ['string']):
        target.string = 'changed'
    assert seen == [{'string'}]
    assert not target._param__private.syncing


def test_watcher_adjusting_synced_value_preserves_binding():
    source = Parameters()
    target = Parameters(string=source.param.string)

    def trim(event):
        target.string = event.new.strip()

    target.param.watch(trim, 'string')
    source.string = ' padded '
    assert target.string == 'padded'
    source.string = 'next'
    assert target.string == 'next'


def test_watcher_can_replace_synced_reference():
    source, other = Parameters(), Parameters()
    target = Parameters(string=source.param.string)

    def rebind(event):
        if event.new == 'switch':
            target.string = other.param.string

    target.param.watch(rebind, 'string')
    source.string = 'switch'
    source.string = 'old'
    other.string = 'new'
    assert target.string == 'new'


@pytest.mark.parametrize('mode', ['skip', 'async'])
async def test_watcher_write_unbinds_unwritten_ref(mode, monkeypatch):
    """A skipped or queued result isn't part of the current synchronous update."""
    queued = []
    monkeypatch.setattr(param.parameterized, 'async_executor', queued.append)

    def skip(value):
        if value == 'skip':
            raise Skip()
        return value

    async def echo(value):
        return value

    source = Parameters()
    target = Parameters(
        string=bind(skip if mode == 'skip' else echo, source.param.string),
        string_list=[source.param.string],
    )

    def override(event):
        if event.new == ['skip']:
            target.string = 'manual'

    target.param.watch(override, 'string_list')
    source.string = 'skip'
    source.string = 'next'
    for run in queued:
        await run()
    assert target.string == 'manual'


def test_syncing_does_not_leak_to_other_thread():
    source = Parameters()
    target = Parameters(string=source.param.string)
    with _syncing(target, ['string']), ThreadPoolExecutor(1) as pool:
        ctx = contextvars.copy_context()
        pool.submit(ctx.run, setattr, target, 'string', 'manual').result(timeout=5)
    source.string = 'changed'
    assert target.string == 'manual'


def test_syncing_overlapping_threads_restores_empty():
    p = Parameters()
    entered, release = threading.Event(), threading.Event()

    def sync():
        with _syncing(p, ['dictionary']):
            entered.set()
            assert release.wait(timeout=5)
            return p._param__private.syncing

    with ThreadPoolExecutor(1) as pool:
        with _syncing(p, ['string']):
            task = pool.submit(contextvars.copy_context().run, sync)
            assert entered.wait(timeout=5)
        release.set()
        assert task.result(timeout=5) == {'dictionary'}
    assert not p._param__private.syncing


def test_syncing_is_not_serialized():
    p = Parameters()
    with _syncing(p, ['string']):
        state = p._param__private.__getstate__()
    assert 'syncing' not in state
    restored = Parameters()
    restored._param__private.__setstate__(dict(state, syncing={'string'}))
    assert not restored._param__private.syncing
