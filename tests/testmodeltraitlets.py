"""Converting HasTraits classes and observing their instances with Param."""
import subprocess
import sys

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
