"""Converting HasTraits classes and observing their instances with Param."""
import copy
import gc
import pickle
import subprocess
import sys
import weakref

from contextlib import contextmanager

import param
import pytest

tl = pytest.importorskip("traitlets")


def test_lazy_import():
    pytest.importorskip("pydantic")
    subprocess.run([sys.executable, "-c", """
import sys
import param
assert 'traitlets' not in sys.modules
from pydantic import BaseModel
param.Model.from_pydantic(BaseModel)
assert 'traitlets' not in sys.modules
"""], check=True)


def test_missing_traitlets(monkeypatch):
    monkeypatch.setitem(sys.modules, "traitlets", None)
    with pytest.raises(ImportError, match="Model.from_traitlets requires traitlets"):
        param.Model.from_traitlets(object)


@pytest.mark.parametrize("source", [dict, {}])
def test_invalid_source(source):
    with pytest.raises(TypeError, match="HasTraits"):
        param.Model.from_traitlets(source)


@pytest.mark.parametrize(("trait", "expected"), [
    (tl.Bool(), param.Boolean),
    (tl.Int(), param.Integer),
    (tl.CInt(), param.Integer),
    (tl.Float(), param.Number),
    (tl.CFloat(), param.Number),
    (tl.Unicode(), param.String),
    (tl.CUnicode(), param.String),
    (tl.Bytes(), param.Bytes),
    (tl.Enum(["a", "b"]), param.Selector),
    (tl.CaselessStrEnum(["a", "b"]), param.Selector),
    (tl.List(), param.List),
    (tl.Tuple(tl.Int(), tl.Float()), param.Tuple),
    (tl.Dict(), param.Dict),
    (tl.Instance(dict), param.ClassSelector),
    (tl.Union([tl.Any(), tl.Unicode()]), param.Parameter),
    (tl.Complex(), param.Parameter),
])
def test_trait_types(trait, expected):
    class Source(tl.HasTraits):
        value = trait

    P = param.Model.from_traitlets(Source)
    assert type(P.param.value) is expected
    assert P.param.value.metadata["trait"] == "value"


def test_trait_details():
    class Count(tl.CInt):
        pass

    class Source(tl.HasTraits):
        count = Count(3, min=1, max=5, help="How many?", read_only=True)
        ratio = tl.Float(max=1, allow_none=True)
        choice = tl.Enum([1, 2], default_value=2)
        child = tl.Instance(dict, args=())
        mixed = tl.Union([tl.Unicode(), tl.Int()])

    class Base(param.Model):
        pass

    P = Base.from_traitlets(Source, name="Form")
    assert issubclass(P, Base)
    assert P.__name__ == "Form"
    assert isinstance(P.param.count, param.Integer)
    assert P.param.count.bounds == (1, 5)
    assert P.param.count.doc == "How many?"
    assert P.param.count.constant and not P.param.count.allow_None
    assert P.param.ratio.bounds == (None, 1)
    assert P.param.ratio.allow_None
    assert P.param.choice.objects == [1, 2]
    assert P.param.child.class_ is dict
    assert P.param.mixed.class_ == (str, int)
    p = P()
    assert (p.count, p.choice, p.child, p.mixed) == (3, 2, {}, "")
    assert p.child is not P().child
    with pytest.raises(ValueError):
        P(count=6)


def test_union_allows_none_from_member():
    class Source(tl.HasTraits):
        value = tl.Union([tl.Unicode(), tl.Int(allow_none=True)])

    P = param.Model.from_traitlets(Source)
    assert P.param.value.allow_None
    assert P(value=None).value is None
    source = Source()
    mirror = param.Model.from_traitlets(source)
    mirror.value = None
    assert source.value is None
    assert mirror.param.value.class_ == (str, int)


def test_container_defaults_and_constraints():
    class Source(tl.HasTraits):
        items = tl.List(tl.Int(), default_value=[1], minlen=1, maxlen=3)
        pair = tl.Tuple(tl.Unicode(), tl.Int(), default_value=("a", 1))
        flexible = tl.Tuple(default_value=(1, 2))
        data = tl.Dict(default_value={"a": []})
        other = tl.Any(default_value=[])
        untyped = tl.List()

    P = param.Model.from_traitlets(Source)
    assert P.__name__ == "Source"
    assert P.param.items.item_type is int
    assert P.param.items.bounds == (1, 3)
    assert P.param.pair.length == 2
    assert isinstance(P.param.flexible, param.Tuple)
    assert P.param.flexible.length is None
    assert P.param.untyped.item_type is None
    a, b = P(), P()
    a.items.append(2)
    a.data["a"].append(3)
    a.other.append(4)
    a.flexible = (1,)
    assert (b.items, b.data, b.other, b.flexible) == ([1], {"a": []}, [], (1, 2))
    with pytest.raises(TypeError):
        a.items = ["bad"]
    with pytest.raises(ValueError):
        a.pair = (1,)


def test_mutable_array_default():
    np = pytest.importorskip("numpy")

    class Source(tl.HasTraits):
        data = tl.Any(np.zeros(2))

    P = param.Model.from_traitlets(Source)
    a, b = P(), P()
    a.data[0] = 3
    assert b.data[0] == 0


def test_assign_initially_unset_traits():
    class Source(tl.HasTraits):
        choice = tl.Enum(["a", "b"])
        child = tl.Instance(dict)
        pair = tl.Tuple(tl.Int(), tl.Int())

    source = Source()
    mirror = param.Model.from_traitlets(source)
    assert mirror.choice is mirror.child is mirror.pair is None
    assert isinstance(mirror.param.choice, param.Selector)
    assert mirror.param.choice.objects == ["a", "b"]
    mirror.choice = "b"
    mirror.child = {"key": 1}
    mirror.pair = (1, 2)
    assert (source.choice, source.child, source.pair) == ("b", {"key": 1}, (1, 2))


def test_pickle_does_not_require_local_source_class():
    class Local(tl.HasTraits):
        child = tl.Instance(dict, args=())

    source = Local(child={"count": 2})
    mirror = param.Model.from_traitlets(source)
    clone = pickle.loads(pickle.dumps(mirror))
    assert clone.child == source.child
    clone.child = {}
    assert source.child == {"count": 2}


def test_trait_selection():
    class Source(tl.HasTraits):
        count = tl.Int().tag(sync=True)
        extra = tl.Unicode()
        _hidden = tl.Bool().tag(sync=True)

    convert = param.Model.from_traitlets
    assert set(convert(Source).param) == {"count", "name"}
    assert set(convert(Source, exclude=["count"]).param) == {"name"}
    assert set(convert(Source, include=[]).param) == {"name"}
    assert set(convert(Source, include=["count", "extra", "_hidden"], exclude=["count"]).param) == {
        "name", "extra", "_hidden",
    }


def test_class_does_not_run_dynamic_default():
    class Source(tl.HasTraits):
        count = tl.Int(1)
        _hidden = tl.Unicode()

        @tl.default("count")
        def default_count(self):
            raise AssertionError("Class conversion should not instantiate Source")

    P = param.Model.from_traitlets(Source)
    assert set(P.param) == {"name", "count"}
    assert P().count == 1


def test_instance_and_collisions():
    class Source(tl.HasTraits):
        name = tl.Unicode()
        name_ = tl.Int()
        param = tl.Bool()
        construct = tl.Int()
        unlink = tl.Unicode()

        @tl.default("name")
        def default_name(self):
            return "original"

    source = Source(name_=4, construct=2)
    mirror = param.Model.from_traitlets(source)
    assert mirror.name_ == "original"
    assert mirror.name__ == 4
    assert mirror.construct_ == 2
    assert mirror.param.name_.metadata["trait"] == "name"
    mirror.name_ = "edited"
    source.name_ = 10
    mirror.param_ = True
    source.unlink = "updated"
    assert (source.name, mirror.name__, source.param, mirror.unlink_) == ("edited", 10, True, "updated")
    mirror.unlink()


def test_read_only_and_reactivity():
    class Source(tl.HasTraits):
        count = tl.Int(2, read_only=True)

    source = Source()
    mirror = param.Model.from_traitlets(source)
    double = param.bind(lambda value: value * 2, mirror.param.count)
    total = mirror.param.count.rx() + 1
    assert (double(), total.rx.value) == (4, 3)
    with pytest.raises(TypeError, match="Constant"):
        mirror.count = 6
    source.set_trait("count", 5)
    assert (double(), total.rx.value) == (10, 6)
    assert mirror.param.count.constant


class Incomparable:
    def __eq__(self, other):
        raise RuntimeError("Not comparable")


@pytest.mark.parametrize("kind", ["array", "object", "int"])
def test_no_echo(kind):
    class Source(tl.HasTraits):
        value = tl.Any()

    if kind == "array":
        np = pytest.importorskip("numpy")
        first, second = np.arange(2), np.arange(3)
    elif kind == "object":
        first, second = Incomparable(), Incomparable()
    else:
        first, second = 1, 2
    source = Source()
    mirror = param.Model.from_traitlets(source)
    observed, watched = [], []
    source.observe(observed.append, "value")
    mirror.param.watch(watched.append, "value", onlychanged=False)
    mirror.value = first
    assert source.value is first
    assert len(observed) == len(watched) == 1
    source.value = second
    assert mirror.value is second
    assert len(observed) == len(watched) == 2


def check_no_echo(source, name, value):
    mirror = param.Model.from_traitlets(source)
    observed, watched = [], []
    source.observe(observed.append, name)
    mirror.param.watch(watched.append, name, onlychanged=False)
    setattr(mirror, name, value)
    assert len(observed) == len(watched) == 1
    assert getattr(mirror, name) is value


def test_no_echo_validated_containers():
    class Source(tl.HasTraits):
        items = tl.List(tl.Instance(Incomparable))
        mapping = tl.Dict(value_trait=tl.List(tl.Instance(Incomparable)))

    check_no_echo(Source(), "items", [Incomparable()])
    check_no_echo(Source(), "mapping", {"a": [Incomparable()]})


def test_no_echo_widget_children(widgets):
    first, second = widgets.Button(), widgets.Button()
    check_no_echo(widgets.VBox(children=[first]), "children", (first, second))


def test_no_echo_validated_array():
    np = pytest.importorskip("numpy")

    class Source(tl.HasTraits):
        value = tl.Any()

        @tl.validate("value")
        def validate_value(self, proposal):
            return proposal.value.copy()

    check_no_echo(Source(), "value", np.array([1.0, np.nan]))
    check_no_echo(Source(), "value", np.array(["a", "b"]))


class Validated(tl.HasTraits):
    value = tl.Int(1)
    other = tl.Int(2)

    @tl.validate("value")
    def validate_value(self, proposal):
        if proposal.value < 0:
            raise tl.TraitError("negative")
        return min(10, proposal.value)


@pytest.mark.parametrize("mode", ["single", "update", "batch"])
def test_validation_watcher_order(mode):
    source = Validated()
    mirror = param.Model.from_traitlets(source)
    calls = []

    def record(*events):
        calls.append([(e.name, e.old, e.new) for e in events])

    def write(value, other):
        if mode == "single":
            mirror.value = value
        elif mode == "update":
            mirror.param.update(value=value, other=other)
        else:
            with param.batch():
                mirror.value = value
                mirror.other = other

    mirror.param.watch(record, ["value", "other"])
    with pytest.raises(tl.TraitError, match="negative"):
        write(-1, 8)
    assert calls == []
    assert (mirror.value, mirror.other) == (source.value, source.other) == (1, 2)
    write(25, 9)
    if mode == "batch":
        # Global batches coalesce all writes to the same parameter.
        assert calls == [[("value", 1, 10), ("other", 2, 9)]]
    elif mode == "update":
        assert calls == [[("value", 1, 25), ("other", 2, 9)], [("value", 25, 10)]]
    else:
        assert calls == [[("value", 1, 25)], [("value", 25, 10)]]
    assert mirror.value == source.value == 10


def test_validation_and_rollback():
    source = Validated()
    mirror = param.Model.from_traitlets(source)
    mirror.value = 25
    assert mirror.value == source.value == 10
    mirror.value = 15  # Clamped to the same value: traitlets sends no notification.
    assert mirror.value == source.value == 10
    with pytest.raises(tl.TraitError, match="negative"):
        mirror.value = -1
    assert mirror.value == source.value == 10
    with pytest.raises(tl.TraitError, match="negative"):
        mirror.param.update(value=-3, other=5)
    assert (mirror.value, mirror.other) == (source.value, source.other) == (10, 2)
    mirror.value = 7
    assert source.value == 7


def test_validator_raises_value_error_before_commit():
    class Source(tl.HasTraits):
        value = tl.Int(2)

        @tl.validate("value")
        def validate_value(self, proposal):
            if proposal.value < 0:
                raise ValueError("negative")
            return proposal.value

    source = Source()
    mirror = param.Model.from_traitlets(source)
    with pytest.raises(ValueError, match="negative"):
        mirror.value = -1
    assert mirror.value == source.value == 2


def test_type_coercion():
    class Source(tl.HasTraits):
        value = tl.CFloat()

    source = Source()
    mirror = param.Model.from_traitlets(source)
    mirror.value = 5
    assert type(source.value) is type(mirror.value) is float


@pytest.mark.parametrize("initial", [1, "unbounded"])
def test_widget_can_exceed_inferred_parameter(initial):
    class Flexible(tl.Int):
        def validate(self, obj, value):
            return value

    class Source(tl.HasTraits):
        value = Flexible(1, max=3)

    source = Source(value=initial)
    mirror = param.Model.from_traitlets(source)
    assert mirror.value == initial
    source.value = "unbounded"
    assert mirror.value == "unbounded"
    assert type(mirror.param.value) is param.Parameter
    mirror.value = 4
    assert source.value == 4


def test_shallow_copy_keeps_validation_when_mirror_widens():
    class Source(tl.HasTraits):
        value = tl.Int(max=3)
        items = tl.List()

    source = Source()
    mirror = param.Model.from_traitlets(source)
    clone = copy.copy(mirror)
    assert clone.items is mirror.items
    source.traits()["value"].max = 10
    source.value = 5
    assert mirror.value == 5
    with pytest.raises(ValueError):
        clone.value = 5


@pytest.mark.parametrize("batch", [True, False])
def test_batched_writes(batch):
    holds = []

    class Source(Validated):
        @contextmanager
        def hold_sync(self):
            holds.append("sync")
            yield

        @contextmanager
        def hold_trait_notifications(self):
            holds.append("traits")
            with super().hold_trait_notifications():
                yield

    source = Source()
    mirror = param.Model.from_traitlets(source)
    holds.clear()
    observed = []
    source.observe(lambda change: observed.append((source.value, source.other)), "value")
    if batch:
        with param.batch():
            mirror.value = 15
            mirror.other = 9
    else:
        mirror.param.update(value=15, other=9)
    assert holds == ["sync", "traits"]
    assert observed == [(10, 9)]
    assert (mirror.value, mirror.other) == (10, 9)


def test_link_lifetime():
    class Source(tl.HasTraits):
        count = tl.Int()

    source = Source()
    ref = weakref.ref(source)
    mirror = param.Model.from_traitlets(source)
    changes = []
    mirror.param.watch(lambda e: changes.append(e.new), "count")
    mirror_ref = weakref.ref(mirror)
    del mirror
    gc.collect()
    source.count = 2
    assert changes == [2]
    mirror = mirror_ref()
    del source
    assert ref() is None
    mirror.count = 3
    mirror.unlink()


def test_unlink():
    source = Validated()
    mirror = param.Model.from_traitlets(source)
    mirror.unlink()
    mirror.unlink()
    mirror.value = 3
    source.other = 4
    assert (source.value, mirror.other) == (1, 2)


@pytest.mark.parametrize("duplicate", [copy.copy, copy.deepcopy, lambda obj: pickle.loads(pickle.dumps(obj))])
def test_copy_is_independent(duplicate):
    source = Validated(value=4)
    mirror = param.Model.from_traitlets(source)
    clone = duplicate(mirror)
    assert clone.value == 4
    assert isinstance(clone.param.value, param.Integer)
    clone.unlink()
    clone.value = 3
    assert mirror.value == source.value == 4
    source.value = 6
    assert mirror.value == 6 and clone.value == 3


@pytest.fixture
def widgets(monkeypatch):
    widgets = pytest.importorskip("ipywidgets")
    created = []
    # Include layout and style widgets created implicitly by their parents.
    monkeypatch.setattr(widgets.Widget, "_widget_construction_callback", created.append)
    yield widgets
    for widget in created:
        widget.close()


@pytest.mark.parametrize(("kind", "kwargs", "attr", "first", "second"), [
    ("IntSlider", {"max": 5}, "value", 3, 5),
    ("Dropdown", {"options": ["a", "b"]}, "index", 1, 0),
    ("SelectMultiple", {"options": ["a", "b"]}, "index", (1,), (0, 1)),
    ("Text", {}, "value", "hi", "bye"),
    ("FloatRangeSlider", {}, "value", (0.5, 2.5), (1.0, 3.0)),
])
def test_ipywidgets(widgets, kind, kwargs, attr, first, second):
    widget = getattr(widgets, kind)(**kwargs)
    mirror = param.Model.from_traitlets(widget)
    assert mirror.layout is widget.layout
    setattr(widget, attr, first)
    assert getattr(mirror, attr) == first
    setattr(mirror, attr, second)
    assert getattr(widget, attr) == second
    if kind == "IntSlider":
        mirror.value = 20
        assert mirror.value == widget.value == 5
    if kind == "Dropdown":
        with pytest.raises(tl.TraitError):
            mirror.index = 4
        assert mirror.index == widget.index == 0


def test_all_default_widgets(widgets):
    for cls in param.descendents(widgets.Widget):
        if not cls.__module__.startswith("ipywidgets."):
            continue
        try:
            widget = cls()
        except (tl.TraitError, TypeError):
            continue  # Some widgets require arguments, e.g. options or a callable.
        P = param.Model.from_traitlets(cls)
        assert isinstance(P(), param.Model), cls
        mirror = param.Model.from_traitlets(widget)
        assert isinstance(mirror, param.Model), cls
        for name, p in mirror.param.objects().items():
            if name != "name":
                assert getattr(mirror, name) is getattr(widget, p.metadata["trait"]), (cls, name)
        mirror.unlink()


def test_trait_without_help_has_no_doc():
    class Source(tl.HasTraits):
        value = tl.Int().tag(sync=True)

    assert param.Model.from_traitlets(Source).param.value.doc is None


def test_observer_that_replaces_another_trait_of_the_same_batch():
    class Source(tl.HasTraits):
        category = tl.Int().tag(sync=True)
        selected = tl.Int().tag(sync=True)

        @tl.observe("category")
        def _reset(self, change):
            self.selected = 0

    source = Source(category=0, selected=5)
    mirror = param.Model.from_traitlets(source)
    with source.hold_trait_notifications():
        source.category = 1
        source.selected = 20
    assert source.selected == mirror.selected == 0
