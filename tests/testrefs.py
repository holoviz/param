import asyncio
import dataclasses
import gc
import sys
import threading
import time
import typing as t
import warnings
import weakref

from functools import partial

import param
import pytest

from param._utils import ParamFutureWarning
from param.parameterized import Skip, resolve_ref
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


class _SpecChild(param.Parameterized):
    value = param.Integer(0)

    @param.depends('value')
    def dec(self):
        return 1

    def raw(self):
        return 1


class _SpecOwner(param.Parameterized):
    x = param.Integer(1)
    y = param.Integer(2)
    child = param.ClassSelector(class_=_SpecChild)
    missing = param.ClassSelector(class_=_SpecChild, default=None)
    sub = _SpecChild

    @param.depends('x:constant')
    def what(self):
        return 1

    @param.depends('child.param')
    def subparams(self):
        return 1

    @param.depends('child.value')
    def dotted(self):
        return 1

    @param.depends('x')
    def base(self):
        return 1

    @param.depends('base', 'y')
    def method_spec(self):
        return 1

    @param.depends('y', 'child.value', 'x')
    def ordered(self):
        return 1

    @param.depends('y', 'child.value', 'x:constant')
    def mixed(self):
        return 1

    @param.depends('missing.value', 'x')
    def missing_sub(self):
        return 1

    @param.depends('child.raw')
    def undecorated(self):
        return 1

    @param.depends('sub.dec')
    def class_sub(self):
        return 1

    @param.depends('child.typo.value')
    def typo(self):
        return 1


def _spec_owner():
    return _SpecOwner(child=_SpecChild())


def _pdeps(obj, name):
    return [
        (d.inst if d.inst is not None else d.cls).param[d.name]
        for d in obj.param.method_dependencies(name)
    ]


def _snapshot(fn):
    return list(param.bind(fn).rx.dependencies)


def test_resolve_ref_spec_plain_and_dotted_order():
    s = _spec_owner()
    assert resolve_ref(param.bind(s.ordered)) == [s.param.y, s.child.param.value, s.param.x]


def test_resolve_ref_spec_method_name():
    s = _spec_owner()
    assert resolve_ref(param.bind(s.method_spec)) == [s.param.x, s.param.y]


def test_resolve_ref_spec_undecorated_method_depends_on_all_params():
    s = _spec_owner()
    expected = [s.child.param.name, s.child.param.value]
    assert _snapshot(s.undecorated) == expected
    assert _pdeps(s, 'undecorated') == expected
    assert resolve_ref(param.bind(s.undecorated)) == expected


def test_resolve_ref_spec_method_on_class_subobject():
    s = _spec_owner()
    assert resolve_ref(param.bind(s.class_sub)) == [_SpecChild.param.value]
    assert _pdeps(s, 'class_sub') == [_SpecChild.param.value]


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_unknown_attribute_raises(snapshot):
    s = _spec_owner()
    resolve = _snapshot if snapshot else lambda fn: resolve_ref(param.bind(fn))
    with pytest.raises(AttributeError, match=r"'child\.typo\.value'.*attribute 'typo'"):
        resolve(s.typo)


def test_resolve_ref_spec_what_reports_parameter():
    s = _spec_owner()
    assert resolve_ref(param.bind(s.what)) == [s.param.x]
    assert resolve_ref(param.bind(s.mixed)) == [s.param.y, s.child.param.value, s.param.x]


def test_watch_ref_spec_what_watches_metadata():
    s = _spec_owner()
    seen = []
    watchers = param.parameterized.watch_ref(s.what, lambda *events: seen.extend(e.what for e in events))
    s.param.x.constant = True
    assert seen == ['constant']
    for watcher in watchers:
        watcher.remove()


def test_resolve_ref_spec_subobject_param_expands():
    s = _spec_owner()
    expected = [s.param.child, s.child.param.name, s.child.param.value]
    assert resolve_ref(param.bind(s.subparams)) == expected


def test_resolve_ref_spec_missing_subobject_skipped():
    s = _spec_owner()
    assert resolve_ref(param.bind(s.missing_sub)) == [s.param.x]


def test_allow_refs_spec_missing_subobject_skipped():
    class Target(param.Parameterized):
        value = param.Parameter(allow_refs=True)

    s = _spec_owner()
    target = Target(value=param.bind(s.missing_sub))
    assert target.value == 1
    s.x = 2
    assert target.value == 1


def test_resolve_ref_spec_non_method_raises():
    @param.depends('x')
    def fn():
        return 1
    with pytest.raises(ValueError, match='since it is not a method'):
        resolve_ref(fn)


class _DynamicOwner(param.Parameterized):
    child = param.Dynamic()

    @param.depends('child.value')
    def dotted(self):
        return 1


def test_resolve_ref_spec_reads_dynamic_subobject_once():
    produced = []

    def make():
        produced.append(_SpecChild())
        return produced[-1]

    s = _DynamicOwner(child=make)
    refs = resolve_ref(param.bind(s.dotted))
    assert len(produced) == 1
    assert refs == [produced[0].param.value]


class _PropertyOwner(param.Parameterized):

    reads = 0

    @property
    def child(self):
        type(self).reads += 1
        return _SpecChild()

    @param.depends('child.value')
    def dotted(self):
        return 1


def test_resolve_ref_spec_reads_property_subobject_once():
    s = _PropertyOwner()
    _PropertyOwner.reads = 0
    refs = resolve_ref(param.bind(s.dotted))
    assert _PropertyOwner.reads == 1
    assert len(refs) == 1 and refs[0].name == 'value'


def test_dependencies_spec_what():
    s = _spec_owner()
    assert _snapshot(s.what) == [s.param.x]


def test_dependencies_spec_subobject_param():
    s = _spec_owner()
    assert _snapshot(s.subparams) == [s.param.child, s.child.param.name, s.child.param.value]


def test_dependencies_spec_mixed_order():
    s = _spec_owner()
    assert _snapshot(s.mixed) == [s.param.y, s.child.param.value, s.param.x]


def test_dependencies_spec_missing_subobject_skipped():
    s = _spec_owner()
    assert _snapshot(s.missing_sub) == [s.param.x]


@pytest.mark.parametrize('name', [
    'what', 'subparams', 'dotted', 'mixed', 'missing_sub', 'method_spec',
    'undecorated', 'class_sub',
])
def test_dependencies_spec_same_members_as_method_dependencies(name):
    # Membership only: method_dependencies lists static before dynamic
    # dependencies, resolve_ref keeps declaration order.
    s = _spec_owner()
    refs = _snapshot(getattr(s, name))
    assert sorted(map(id, refs)) == sorted(map(id, _pdeps(s, name)))


def test_dependencies_spec_does_not_run_dynamic_generator():
    produced = []

    def make():
        produced.append(_SpecChild())
        return produced[-1]

    s = _DynamicOwner(child=make)
    assert _snapshot(s.dotted) == []
    assert produced == []
    child = s.child
    assert _snapshot(s.dotted) == [child.param.value]
    assert produced == [child]


def test_dependencies_spec_does_not_read_property():
    s = _PropertyOwner()
    _PropertyOwner.reads = 0
    assert _snapshot(s.dotted) == []
    assert _PropertyOwner.reads == 0


class _ReplaceChild(param.Parameterized):
    value = param.Integer(0)
    flag = 1

    @param.depends('value')
    def calc(self):
        return 1


class _ReplaceOwner(param.Parameterized):
    child = param.ClassSelector(class_=_ReplaceChild)

    @param.depends('child.calc')
    def via_method(self):
        return 1

    @param.depends('child.value:value')
    def via_qualifier(self):
        return 1

    @param.depends('child.flag')
    def bad_leaf(self):
        return 1


@pytest.mark.parametrize('name', ['via_method', 'via_qualifier'])
def test_resolve_ref_spec_replaceable_path_live(name):
    s = _ReplaceOwner(child=_ReplaceChild())
    assert resolve_ref(param.bind(getattr(s, name))) == [s.child.param.value]


@pytest.mark.parametrize('name', ['via_method', 'via_qualifier'])
def test_dependencies_spec_replaceable_path_snapshot(name):
    s = _ReplaceOwner(child=_ReplaceChild())
    assert _snapshot(getattr(s, name)) == [s.child.param.value]


class _Box:
    def __init__(self, item):
        self.item = item


class _BoxOwner(param.Parameterized):
    box = param.Parameter()

    @param.depends('box.item.value')
    def deep(self):
        return 1


def test_resolve_ref_spec_through_plain_container():
    item = _ReplaceChild()
    s = _BoxOwner(box=_Box(item))
    assert resolve_ref(param.bind(s.deep)) == [item.param.value]
    assert _snapshot(s.deep) == [item.param.value]
    assert _pdeps(s, 'deep') == [item.param.value]
    calls = []
    param.bind(lambda v: calls.append(v), param.bind(s.deep), watch=True)
    item.value = 5
    assert calls


def test_resolve_ref_spec_plain_container_leaf_not_parameterized_raises():
    s = _BoxOwner(box=_Box(object()))
    with pytest.raises(ValueError, match="'box.item' is not a Parameterized"):
        resolve_ref(param.bind(s.deep))


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_non_reference_leaf_raises(snapshot):
    s = _ReplaceOwner(child=_ReplaceChild())
    resolve = _snapshot if snapshot else lambda fn: resolve_ref(param.bind(fn))
    with pytest.raises(AttributeError, match=r"'child\.flag'.*'flag' of 'child' is neither"):
        resolve(s.bad_leaf)


class _ClsOwner(param.Parameterized):
    x = param.Integer(1)

    @classmethod
    @param.depends('x')
    def source(cls):
        return 1

    @param.depends('source')
    def f(self):
        return 1


def test_dependencies_spec_classmethod_matches_live():
    s = _ClsOwner()
    assert resolve_ref(param.bind(s.f)) == [_ClsOwner.param.x]
    assert _snapshot(s.f) == [_ClsOwner.param.x]


class _ReprOwner(param.Parameterized):
    reprs = 0
    child = param.ClassSelector(class_=_SpecChild)

    def __repr__(self):
        type(self).reprs += 1
        raise RuntimeError('repr')

    @param.depends('child.typo')
    def typo(self):
        return 1


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_errors_do_not_call_repr(snapshot):
    s = _ReprOwner(child=_SpecChild())
    with pytest.raises(AttributeError, match="'typo'"):
        if snapshot:
            _snapshot(s.typo)
        else:
            resolve_ref(param.bind(s.typo))
    assert _ReprOwner.reprs == 0


class _RefChild(param.Parameterized):
    value = param.Integer(1)

    def __init__(self, **params):
        super().__init__(**params)
        self.ref = param.bind(lambda v: v, self.param.value)

    @classmethod
    @param.depends('value')
    def calc(cls):
        return 1


class _RefChildSub(_RefChild):
    pass


class _RefOwner(param.Parameterized):
    child = param.ClassSelector(class_=_RefChild)

    @param.depends('child.ref')
    def via_ref(self):
        return self.child.ref()

    @param.depends('child.calc')
    def via_classmethod(self):
        return 1


@pytest.mark.parametrize('name', ['via_ref', 'via_classmethod'])
def test_resolve_ref_spec_replaceable_reference_leaf_live(name):
    s = _RefOwner(child=_RefChild())
    params = resolve_ref(param.bind(getattr(s, name)))
    assert [p.name for p in params] == ['value']


@pytest.mark.parametrize('name', ['via_ref', 'via_classmethod'])
def test_dependencies_spec_replaceable_reference_leaf_snapshot(name):
    s = _RefOwner(child=_RefChild())
    params = _snapshot(getattr(s, name))
    assert [p.name for p in params] == ['value']


class _PropertyChildOwner(_RefOwner):
    reads = 0

    @property
    def child(self):
        type(self).reads += 1
        raise RuntimeError('getter')

    @param.depends('child.value')
    def dotted(self):
        return 1


def test_dependencies_spec_does_not_read_property_overriding_parameter():
    s = _PropertyChildOwner()
    assert _snapshot(s.dotted) == []
    assert _PropertyChildOwner.reads == 0


class _RaisingDinfo:
    reads = 0

    @property
    def _dinfo(self):
        type(self).reads += 1
        raise RuntimeError('dinfo')


def test_dependencies_spec_does_not_read_dinfo_property():
    child = _RefChild()
    child.ref = _RaisingDinfo()
    s = _RefOwner(child=child)
    assert _snapshot(s.via_ref) == []
    assert _RaisingDinfo.reads == 0


@dataclasses.dataclass(slots=True)
class _SlotBox:
    item: _ReplaceChild


def test_resolve_ref_spec_through_slotted_container():
    item = _ReplaceChild()
    s = _BoxOwner(box=_SlotBox(item))
    assert resolve_ref(param.bind(s.deep)) == [item.param.value]
    assert _snapshot(s.deep) == [item.param.value]
    assert _pdeps(s, 'deep') == [item.param.value]
    assert _snapshot(s.deep)[0] is item.param.value


class _ParamSegmentOwner(param.Parameterized):
    child = param.ClassSelector(class_=_SpecChild)

    @param.depends('child.param.value')
    def bad(self):
        return 1

    @param.depends('child.param')
    def whole(self):
        return 1


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_intermediate_param_raises(snapshot):
    s = _ParamSegmentOwner(child=_SpecChild())
    match = r"'child\.param\.value'.*'child\.param'.*'child\.value'"
    with pytest.raises(ValueError, match=match):
        if snapshot:
            _snapshot(s.bad)
        else:
            resolve_ref(param.bind(s.bad))


def test_dependencies_spec_terminal_param_expands():
    s = _ParamSegmentOwner(child=_SpecChild())
    assert _snapshot(s.whole) == [s.param.child, *(s.child.param[n] for n in s.child.param)]


class _OutputOwner(param.Parameterized):
    value = param.Integer(1)

    @param.output(param.Integer)
    def output(self):
        return self.value

    @param.depends('output')
    def f(self):
        return 1


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_output_only_method_depends_on_all_params(snapshot):
    s = _OutputOwner()
    expected = [s.param.name, s.param.value]
    if snapshot:
        assert _snapshot(s.f) == expected
    else:
        assert resolve_ref(param.bind(s.f)) == expected
    assert _pdeps(s, 'f') == expected


class _ForwardingProxy:
    reads = 0

    def __init__(self, target):
        self.target = target

    def __getattr__(self, key):
        type(self).reads += 1
        return getattr(self.target, key)


def test_dependencies_spec_does_not_forward_to_proxy():
    child = _RefChild()
    child.ref = _ForwardingProxy(_RaisingDinfo())
    s = _RefOwner(child=child)
    assert _snapshot(s.via_ref) == []
    assert _ForwardingProxy.reads == 0
    assert _RaisingDinfo.reads == 0


def test_dependencies_spec_does_not_run_transforms_on_leaf():
    calls = []

    class Leaf:
        pass

    def transform(obj):
        if isinstance(obj, Leaf):
            calls.append(obj)
        return obj

    child = _RefChild()
    child.ref = Leaf()
    s = _RefOwner(child=child)
    param.parameterized._reference_transforms.append(transform)
    try:
        with pytest.raises(AttributeError, match="neither a parameter nor a reference"):
            _snapshot(s.via_ref)
    finally:
        param.parameterized._reference_transforms.remove(transform)
    assert calls == []


def test_dependencies_spec_rx_leaf():
    child = _RefChild()
    child.ref = child.param.value.rx() + 1
    s = _RefOwner(child=child)
    assert _snapshot(s.via_ref) == [child.param.value]


class _NamedBox(t.NamedTuple):
    item: _ReplaceChild


def test_resolve_ref_spec_through_named_tuple():
    item = _ReplaceChild()
    s = _BoxOwner(box=_NamedBox(item))
    assert resolve_ref(param.bind(s.deep)) == [item.param.value]
    assert _pdeps(s, 'deep') == [item.param.value]
    snapshot = _snapshot(s.deep)
    assert snapshot == [item.param.value]
    assert snapshot[0] is item.param.value


class _ClsOutputOwner(param.Parameterized):
    value = param.Integer(1)

    @classmethod
    @param.output(param.Integer)
    def output(cls):
        return 1

    @classmethod
    @param.depends()
    def nothing(cls):
        return 1

    @param.depends('output')
    def f(self):
        return 1

    @param.depends('nothing')
    def g(self):
        return 1


@pytest.mark.parametrize('snapshot', [False, True])
def test_resolve_ref_spec_output_only_classmethod_depends_on_all_params(snapshot):
    s = _ClsOutputOwner()
    expected = [_ClsOutputOwner.param.name, _ClsOutputOwner.param.value]
    if snapshot:
        assert _snapshot(s.f) == expected
        assert _snapshot(s.g) == []
    else:
        assert resolve_ref(param.bind(s.f)) == expected
        assert resolve_ref(param.bind(s.g)) == []
    assert [p.name for p in _pdeps(s, 'f')] == ['name', 'value']


def test_resolve_ref_spec_stored_reference_direct_owner():
    for kind in ('parameter', 'method'):
        src = _StoredSource()
        stored = src.param.value if kind == 'parameter' else src.calc
        s = _StoredOwner(child=_StoredSource())
        s.child.stored = stored
        for flat in (True, False):
            deps = resolve_ref(s.dotted, flat=flat)
            assert deps == [src.param.value]
        seen = []
        watchers = param.parameterized.watch_ref(s.dotted, seen.append)
        s.child.value += 1
        assert not seen
        src.value += 1
        assert len(seen) == 1
        for watcher in watchers:
            watcher.remove()


class _BoxNoDict:
    __slots__ = ('item',)
    reads = 0

    @property
    def __dict__(self):
        type(self).reads += 1
        raise RuntimeError('proxy forced')


class _SlotBoxOwner(param.Parameterized):
    box = param.Parameter()

    @param.depends('box.item.value')
    def f(self):
        return 1


def test_dependencies_spec_does_not_read_proxy_dict():
    child = _ProxyHolder()
    box = _BoxNoDict()
    box.item = child
    s = _SlotBoxOwner(box=box)
    _BoxNoDict.reads = 0
    assert param.bind(s.f).rx.dependencies == (child.param.value,)
    assert _BoxNoDict.reads == 0


class _ClassMetaOwner(param.Parameterized):
    x = param.Integer(0)
    child = param.ClassSelector(class_=param.Parameterized, default=None, allow_None=True)

    @classmethod
    @param.depends('x:constant')
    def meta(cls):
        return cls.param.x.constant

    @classmethod
    @param.depends('child.x')
    def via_child(cls):
        return 1


@pytest.mark.parametrize('name, error', [('meta', AttributeError), ('via_child', AttributeError)])
def test_watch_classmethod_specs_raise(name, error):
    method = getattr(_ClassMetaOwner, name)
    with pytest.raises(error):
        param.parameterized.watch_ref(method, lambda *e: None)
    with pytest.raises(error):
        param.bind(lambda v: v, method, watch=True)


_FLAT_PARITY_CASES = [
    *((_spec_owner, name) for name in (
        'what', 'subparams', 'dotted', 'base', 'method_spec', 'ordered',
        'mixed', 'missing_sub', 'undecorated', 'class_sub',
    )),
    *((lambda: _ReplaceOwner(child=_ReplaceChild()), name) for name in ('via_method', 'via_qualifier')),
    # Not 'via_classmethod': method_dependencies binds a classmethod leaf to
    # the instance, while resolving the classmethod reports its class.
    (lambda: _RefOwner(child=_RefChild()), 'via_ref'),
]


@pytest.mark.parametrize('make, name', _FLAT_PARITY_CASES, ids=[name for _, name in _FLAT_PARITY_CASES])
def test_resolve_ref_spec_flat_values_agree(make, name):
    # flat=False is what bind, depends, rx and watch_ref subscribe to.
    s = make()
    for ref in (getattr(s, name), param.bind(getattr(s, name))):
        flat = resolve_ref(ref)
        direct = resolve_ref(ref, flat=False)
        assert all(isinstance(p, param.Parameter) for p in direct)
        assert {id(p) for p in flat} == {id(p) for p in direct}
        assert {id(p) for p in flat} == {id(p) for p in _snapshot(getattr(s, name))}


class _ClassProxy:
    reads = 0

    def __init__(self, target):
        self.target = target

    @property
    def __class__(self):
        type(self).reads += 1
        raise RuntimeError('proxy forced')

    def __getattr__(self, key):
        type(self).reads += 1
        return getattr(self.target, key)


class _ProxyHolder(param.Parameterized):
    value = param.Integer(0)


class _ProxyOwner(param.Parameterized):
    child = param.ClassSelector(class_=_ProxyHolder)

    @param.depends('child.ref')
    def leaf(self):
        return 1

    @param.depends('child.ref.value')
    def through(self):
        return 1


@pytest.mark.parametrize('name', ['leaf', 'through'])
def test_dependencies_spec_does_not_read_proxy_class(name):
    child = _ProxyHolder()
    child.ref = _ClassProxy(_ProxyHolder())
    s = _ProxyOwner(child=child)
    _ClassProxy.reads = 0
    bound = param.bind(getattr(s, name))
    assert _ClassProxy.reads == 0
    if name == 'leaf':
        assert bound.rx.dependencies == ()
    else:
        with pytest.raises(ValueError, match="'child.ref' is not a Parameterized"):
            bound.rx.dependencies
    assert _ClassProxy.reads == 0


class _StoredSource(param.Parameterized):
    value = param.Integer(0)

    @param.depends('value')
    def calc(self):
        return self.value


class _StoredOwner(param.Parameterized):
    child = param.ClassSelector(class_=_StoredSource)

    def source(self):
        return 1

    @param.depends('source')
    def g(self):
        return 1

    @param.depends('child.stored')
    def dotted(self):
        return 1


@pytest.mark.parametrize('kind', ['parameter', 'method'])
def test_resolve_ref_spec_stored_reference(kind):
    src = _StoredSource()
    stored = src.param.value if kind == 'parameter' else src.calc
    s = _StoredOwner(child=_StoredSource())
    s.source = stored
    s.child.stored = stored
    for fn in (s.g, s.dotted):
        live = resolve_ref(param.bind(fn))
        snapshot = _snapshot(fn)
        assert len(live) == len(snapshot) == 1
        assert live[0] is snapshot[0] is src.param.value
