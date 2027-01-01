"""Tests for creating Models from annotated constraints, pydantic models and JSON schemas."""
import datetime as dt
import inspect
import re
import enum
import typing as t

import param
import pytest


# Annotated constraints

def test_annotated_types_bounds():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        a: t.Annotated[int, at.Ge(0), at.Lt(10)] = 1
        b: t.Annotated[float, at.Interval(gt=0, le=1)] = 0.5

    assert P.param.a.bounds == (0, 10)
    assert P.param.a.inclusive_bounds == (True, False)
    assert P.param.b.bounds == (0, 1)
    assert P.param.b.inclusive_bounds == (False, True)
    with pytest.raises(ValueError):
        P(a=10)


def test_annotated_types_bounds_on_optional():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        a: t.Annotated[float | None, at.Ge(2)] = None
        b: t.Optional[t.Annotated[float, at.Le(5)]] = None

    assert P.param.a.bounds == (2, None)
    assert P.param.a.allow_None
    assert P.param.b.bounds == (None, 5)


def test_annotated_types_multiple_of_sets_step():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        x: t.Annotated[float, at.MultipleOf(0.25)] = 0.5

    assert P.param.x.step == 0.25


def test_annotated_types_length_bounds_list():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        items: t.Annotated[list[int], at.MinLen(1), at.MaxLen(3)] = [1]

    assert P.param.items.bounds == (1, 3)
    with pytest.raises(ValueError):
        P(items=[1, 2, 3, 4])


def test_annotated_constraints_on_required_fields():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        x: t.Annotated[int, at.Ge(1)]
        y: t.Annotated[float, {"bounds": (1, 5)}]
        items: t.Annotated[list[int], at.MinLen(1)]

    class Q(P):
        x: t.Annotated[int, at.Ge(2)]

    assert P._model_required == {"x", "y", "items"}
    assert Q.param.x.bounds == (2, None)
    assert P(x=1, y=1, items=[1]).x == 1
    with pytest.raises(TypeError, match="'x'"):
        P(y=1, items=[1])
    for invalid in ({"x": 0}, {"x": None}, {"y": 0}, {"items": []}):
        with pytest.raises(ValueError):
            P(**{"x": 1, "y": 1, "items": [1], **invalid})
    with pytest.raises(ValueError):
        Q(x=1, y=1, items=[1])


def test_annotated_constraints_on_default_factory():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        items: t.Annotated[list[int], at.MinLen(1)] = param.Field(default_factory=lambda: [1])

    class Q(P):
        items: t.Annotated[list[int], at.MinLen(2)] = param.Field(default_factory=lambda: [1, 2])

    assert P().items == [1]
    assert Q().items == [1, 2]
    with pytest.raises(ValueError):
        Q(items=[1])


def test_annotated_mapping_bounds_take_precedence():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        x: t.Annotated[int, {"bounds": (0, 5)}, at.Le(100)] = 1

    assert P.param.x.bounds == (0, 5)


def test_unrelated_annotated_metadata_is_ignored():
    class Meta:
        ge = 5

    class P(param.Model):
        x: t.Annotated[int, Meta()] = 1

    assert P.param.x.bounds is None


# pydantic

class Level(enum.Enum):
    LOW = "low"
    HIGH = "high"


@pytest.fixture
def models():
    pydantic = pytest.importorskip("pydantic")

    class Address(pydantic.BaseModel):
        city: str = "Berlin"
        zip: str = pydantic.Field("10115", pattern=r"^\d{5}$")

    class Query(pydantic.BaseModel):
        """Run a SQL query."""

        sql: str = pydantic.Field(description="The SQL to run", title="SQL")
        limit: int = pydantic.Field(100, ge=1, le=1000)
        ratio: float | None = pydantic.Field(None, gt=0, lt=1)
        mode: t.Literal["fast", "slow"] = "fast"
        level: Level = Level.LOW
        since: dt.date | None = None
        at: dt.datetime | None = None
        tags: list[str] = pydantic.Field(default_factory=list, max_length=5)
        address: Address = pydantic.Field(default_factory=Address)
        others: list[Address] = []
        token: pydantic.SecretStr | None = None

    return pydantic, Address, Query


def test_from_pydantic_parameter_types(models):
    _, _, Query = models
    P = param.Model.from_pydantic(Query)

    assert issubclass(P, param.Model)
    assert P.__name__ == "Query"
    assert P.__doc__ == "Run a SQL query."
    assert isinstance(P.param.sql, param.String)
    assert isinstance(P.param.limit, param.Integer)
    assert isinstance(P.param.ratio, param.Number)
    assert isinstance(P.param.mode, param.Selector)
    assert isinstance(P.param.level, param.Selector)
    assert isinstance(P.param.since, param.CalendarDate)
    assert isinstance(P.param.at, param.Date)
    assert isinstance(P.param.tags, param.List)
    assert isinstance(P.param.address, param.ClassSelector)
    assert isinstance(P.param.token, param.String)


def test_from_pydantic_field_details(models):
    _, _, Query = models
    P = param.Model.from_pydantic(Query)

    assert P.param.sql.doc == "The SQL to run"
    assert P.param.sql.label == "SQL"
    assert P.param.limit.default == 100
    assert P.param.limit.bounds == (1, 1000)
    assert P.param.ratio.bounds == (0, 1)
    assert P.param.ratio.inclusive_bounds == (False, False)
    assert P.param.ratio.allow_None
    assert P.param.mode.objects == ["fast", "slow"]
    assert P.param.level.objects == [Level.LOW, Level.HIGH]
    assert P.param.level.default is Level.LOW
    assert P.param.tags.item_type is str
    assert P.param.tags.bounds == (0, 5)
    assert P._model_required == {"sql"}


def test_from_pydantic_required_fields(models):
    _, _, Query = models
    P = param.Model.from_pydantic(Query)

    with pytest.raises(TypeError, match="'sql'"):
        P()
    assert P(sql="SELECT 1").sql == "SELECT 1"


def test_from_pydantic_default_factories_are_not_shared(models):
    _, _, Query = models
    P = param.Model.from_pydantic(Query)

    a, b = P(sql="a"), P(sql="b")
    a.tags.append("x")
    assert b.tags == []
    assert a.address is not b.address


def test_from_pydantic_nested_models(models):
    _, Address, Query = models
    P = param.Model.from_pydantic(Query)

    nested = P.param.address.class_
    assert issubclass(nested, param.Model)
    assert nested.__name__ == "Address"
    assert P.param.others.item_type is nested
    assert P(sql="x").address.city == "Berlin"
    assert nested.param.zip.regex == r"^\d{5}$"
    with pytest.raises(ValueError):
        nested(zip="abc")


def test_from_pydantic_reuses_converted_nested_models(models):
    pydantic, Address, _ = models

    class Route(pydantic.BaseModel):
        start: Address
        end: Address

    P = param.Model.from_pydantic(Route)
    assert P.param.start.class_ is P.param.end.class_


def test_from_pydantic_instance(models):
    _, Address, Query = models
    q = Query(sql="SELECT 2", address=Address(city="Paris"), others=[Address(city="Rome")])

    p = param.Model.from_pydantic(q)

    assert isinstance(p, param.Model)
    assert p.sql == "SELECT 2"
    assert p.address.city == "Paris"
    assert isinstance(p.address, type(p).param.address.class_)
    assert [o.city for o in p.others] == ["Rome"]


def test_from_pydantic_custom_name_and_base(models):
    _, _, Query = models

    class Base(param.Model):
        pass

    P = Base.from_pydantic(Query, name="QueryForm")
    assert P.__name__ == "QueryForm"
    assert issubclass(P, Base)
    assert issubclass(P.param.address.class_, Base)


def test_from_pydantic_self_referencing_model():
    pydantic = pytest.importorskip("pydantic")

    class Node(pydantic.BaseModel):
        value: int = 0
        children: list["Node"] = []

    Node.model_rebuild()
    P = param.Model.from_pydantic(Node)
    assert isinstance(P.param.children, param.List)
    assert P().children == []

    tree = param.Model.from_pydantic(Node(value=1, children=[Node(value=2)]))
    assert tree.children[0].value == 2


def test_from_pydantic_unwraps_secret_values():
    pydantic = pytest.importorskip("pydantic")

    class Credentials(pydantic.BaseModel):
        token: pydantic.SecretStr | None = None

    P = param.Model.from_pydantic(Credentials)
    assert isinstance(P.param.token, param.String)
    assert param.Model.from_pydantic(Credentials(token="abc")).token == "abc"


def test_from_pydantic_required_constrained_fields():
    pydantic = pytest.importorskip("pydantic")

    class Form(pydantic.BaseModel):
        page: int = pydantic.Field(gt=0)
        zip: str = pydantic.Field(pattern=r"^\d{5}$")
        tags: list[str] = pydantic.Field(min_length=1)
        sizes: list[int] = pydantic.Field([1], min_length=1)

    for P in (param.Model.from_pydantic(Form), param.Model.from_json_schema(Form.model_json_schema())):
        assert P._model_required == {"page", "zip", "tags"}
        assert P.param.page.bounds == (0, None)
        assert P.param.zip.regex == r"^\d{5}$"
        draft = P.construct()
        assert draft.missing_required() == ["page", "tags", "zip"]
        with pytest.raises(ValueError):
            draft.page = 0
        assert P(page=1, zip="10115", tags=["a"]).sizes == [1]

    assert param.Model.from_pydantic(Form(page=3, zip="10115", tags=["a"])).page == 3


def test_from_pydantic_float_accepts_int():
    pydantic = pytest.importorskip("pydantic")

    class Data(pydantic.BaseModel):
        weights: list[float] = [1, 2]
        value: float | str = 1

    p = param.Model.from_pydantic(Data)()
    assert p.weights == [1, 2]
    assert p.value == 1
    with pytest.raises(TypeError):
        p.weights = ["a"]


def test_from_pydantic_default_factory_with_validated_data():
    pydantic = pytest.importorskip("pydantic", minversion="2.10")

    class Order(pydantic.BaseModel):
        name: str = "a"
        label: str = pydantic.Field(default_factory=lambda data: data["name"].upper())

    P = param.Model.from_pydantic(Order)
    with pytest.raises(TypeError, match="label"):
        P()
    assert param.Model.from_pydantic(Order(name="b")).label == "B"


@pytest.fixture
def hierarchy():
    pydantic = pytest.importorskip("pydantic")

    class Base(pydantic.BaseModel):
        size: int = pydantic.Field(5, gt=0, description="Size", title="SIZE")
        names: list[str] = pydantic.Field(default_factory=lambda: ["a"])

    class Sub(Base):
        size: int = -1
        names: list[int]
        extra: int = 2

    return Base, Sub


def test_from_pydantic_accepts_subclass_instances(hierarchy):
    pydantic = pytest.importorskip("pydantic")
    Base, Sub = hierarchy

    class Holder(pydantic.BaseModel):
        item: Base
        items: list[Base] = []

    p = param.Model.from_pydantic(Holder(item=Sub(names=[1]), items=[Sub(names=[2])]))
    assert p.item.extra == 2
    assert p.items[0].names == [2]
    assert isinstance(p.item, type(p).param.item.class_)


def test_from_pydantic_redeclared_fields_replace_inherited(hierarchy):
    S = param.Model.from_pydantic(hierarchy[1])

    assert S.param.size.default == -1
    assert S.param.size.bounds is None
    assert S.param.size.doc is None
    assert S.param.size.label == "Size"
    assert S.param.names.item_type is int
    assert S._model_required == {"names"}


def test_from_pydantic_generic_model():
    pydantic = pytest.importorskip("pydantic")
    T = t.TypeVar("T")

    class Box(pydantic.BaseModel, t.Generic[T]):
        value: T

    P = param.Model.from_pydantic(Box[int])
    assert isinstance(P.param.value, param.Integer)
    assert P(value=1).value == 1


def test_from_pydantic_rejects_param_field_name():
    pydantic = pytest.importorskip("pydantic")

    class Bad(pydantic.BaseModel):
        param: int = 1

    with pytest.raises(ValueError, match="'param'"):
        param.Model.from_pydantic(Bad)


def test_from_pydantic_rejects_non_models():
    pytest.importorskip("pydantic")
    with pytest.raises(TypeError):
        param.Model.from_pydantic(dict)


# JSON schema

def test_from_json_schema_basic_types():
    schema = {
        "title": "Settings",
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer", "default": 3},
            "ratio": {"type": "number", "default": 0.5},
            "enabled": {"type": "boolean", "default": True},
            "extra": {"type": "object"},
            "anything": {},
        },
        "required": ["name"],
    }
    P = param.Model.from_json_schema(schema)

    assert P.__name__ == "Settings"
    assert isinstance(P.param.name, param.String)
    assert isinstance(P.param.count, param.Integer)
    assert isinstance(P.param.ratio, param.Number)
    assert isinstance(P.param.enabled, param.Boolean)
    assert isinstance(P.param.extra, param.Dict)
    assert type(P.param.anything) is param.Parameter
    p = P(name="x")
    assert (p.count, p.ratio, p.enabled) == (3, 0.5, True)


def test_from_json_schema_required_and_optional():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
        "required": ["a"],
    }
    P = param.Model.from_json_schema(schema, name="P")

    assert P._model_required == {"a"}
    assert P.param.b.allow_None
    assert P(a="x").b is None


def test_from_json_schema_keeps_property_schema_in_metadata():
    prop = {"type": "string", "format": "password", "title": "Secret"}
    P = param.Model.from_json_schema({"type": "object", "properties": {"secret": prop}})

    assert P.param.secret.metadata["json_schema"] == prop
    assert P.param.secret.label == "Secret"


def test_from_json_schema_numeric_constraints():
    schema = {"type": "object", "properties": {
        "a": {"type": "integer", "minimum": 0, "maximum": 10, "default": 1},
        "b": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, "multipleOf": 0.1, "default": 0.5},
    }}
    P = param.Model.from_json_schema(schema)

    assert P.param.a.bounds == (0, 10)
    assert P.param.a.inclusive_bounds == (True, True)
    assert P.param.b.bounds == (0, 1)
    assert P.param.b.inclusive_bounds == (False, False)
    assert P.param.b.step == 0.1
    with pytest.raises(ValueError):
        P(a=11)


def test_from_json_schema_string_pattern():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "zip": {"type": "string", "pattern": r"^\d{5}$", "default": "10115"},
    }})
    assert P.param.zip.regex == r"^\d{5}$"
    with pytest.raises(ValueError):
        P(zip="abc")


def test_from_json_schema_dates():
    schema = {"type": "object", "properties": {
        "day": {"type": "string", "format": "date", "default": "2024-05-01",
                "formatMinimum": "2024-01-01", "formatMaximum": "2024-12-31"},
        "when": {"type": "string", "format": "date-time", "default": "2024-05-01T12:00:00Z"},
    }}
    P = param.Model.from_json_schema(schema)

    assert isinstance(P.param.day, param.CalendarDate)
    assert P.param.day.default == dt.date(2024, 5, 1)
    assert P.param.day.bounds == (dt.date(2024, 1, 1), dt.date(2024, 12, 31))
    assert isinstance(P.param.when, param.Date)
    assert P.param.when.default == dt.datetime(2024, 5, 1, 12, tzinfo=dt.timezone.utc)


def test_from_json_schema_enum_and_const_options():
    schema = {"type": "object", "properties": {
        "mode": {"type": "string", "enum": ["fast", "slow"], "default": "fast"},
        "color": {"type": "string", "enum": ["r", "g"], "enumNames": ["Red", "Green"], "default": "r"},
        "plan": {"type": "string", "oneOf": [{"const": "free", "title": "Free"}, {"const": "pro", "title": "Pro"}],
                 "default": "free"},
    }}
    P = param.Model.from_json_schema(schema)

    assert P.param.mode.objects == ["fast", "slow"]
    assert P.param.color.names == {"Red": "r", "Green": "g"}
    assert P.param.plan.names == {"Free": "free", "Pro": "pro"}
    with pytest.raises(ValueError):
        P(mode="medium")


def test_from_json_schema_nullable_unions():
    schema = {"type": "object", "properties": {
        "a": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
        "b": {"type": ["string", "null"], "default": "x"},
        "c": {"anyOf": [{"type": "integer"}, {"type": "string"}], "default": 1},
    }}
    P = param.Model.from_json_schema(schema)

    assert isinstance(P.param.a, param.Integer) and P.param.a.allow_None
    assert isinstance(P.param.b, param.String) and P.param.b.allow_None
    assert isinstance(P.param.c, param.ClassSelector)
    assert set(P.param.c.class_) == {int, str}


def test_from_json_schema_arrays():
    schema = {"type": "object", "properties": {
        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3, "default": []},
        "choices": {"type": "array", "items": {"enum": ["a", "b", "c"]}, "default": []},
        "pair": {"type": "array", "prefixItems": [{"type": "integer"}, {"type": "string"}], "default": [1, "a"]},
    }}
    P = param.Model.from_json_schema(schema)

    assert isinstance(P.param.tags, param.List)
    assert P.param.tags.item_type is str
    assert P.param.tags.bounds == (0, 3)
    assert isinstance(P.param.choices, param.ListSelector)
    assert P.param.choices.objects == ["a", "b", "c"]
    assert isinstance(P.param.pair, param.Tuple)
    assert P.param.pair.length == 2


def test_from_json_schema_refs_and_nested_objects():
    schema = {
        "type": "object",
        "$defs": {"Address": {"type": "object", "properties": {
            "city": {"type": "string", "default": "Berlin"},
        }}},
        "properties": {
            "home": {"$ref": "#/$defs/Address"},
            "work": {"allOf": [{"$ref": "#/$defs/Address"}], "description": "Office"},
            "inline": {"type": "object", "properties": {"x": {"type": "integer", "default": 1}}},
        },
        "required": ["home"],
    }
    P = param.Model.from_json_schema(schema)

    Address = P.param.home.class_
    assert issubclass(Address, param.Model)
    assert Address.__name__ == "Address"
    assert P.param.work.class_ is Address
    assert P.param.work.doc == "Office"
    assert P.param.inline.class_.__name__ == "Inline"
    with pytest.raises(TypeError, match="'home'"):
        P()
    assert P(home=Address()).home.city == "Berlin"
    assert P(home=Address()).work is None


def test_from_json_schema_recursive_ref_does_not_loop():
    schema = {
        "type": "object",
        "$defs": {"Node": {"type": "object", "properties": {
            "value": {"type": "integer", "default": 0},
            "children": {"type": "array", "items": {"$ref": "#/$defs/Node"}, "default": []},
        }}},
        "properties": {"root": {"$ref": "#/$defs/Node"}},
    }
    P = param.Model.from_json_schema(schema)
    assert issubclass(P.param.root.class_, param.Model)


def test_from_json_schema_param_export_round_trip():
    class Orig(param.Parameterized):
        n = param.Integer(5, bounds=(0, 10))
        x = param.Number(0.5, bounds=(0, 1), inclusive_bounds=(False, True))
        s = param.Selector(default="b", objects=["a", "b"])
        r = param.Range((1, 2), bounds=(0, 10))
        nt = param.NumericTuple((1, 2, 3), length=3)
        lst = param.List([1], item_type=int)
        when = param.Date(dt.datetime(2024, 1, 1))
        day = param.CalendarDate(dt.date(2024, 1, 1))
        flag = param.Boolean(True)
        maybe = param.Number(None, allow_None=True)

    document = Orig.param.schema(properties_only=False)
    properties = {"type": "object", "properties": Orig.param.schema()}
    for schema in (document, properties):
        P = param.Model.from_json_schema(schema, name="Orig")

        for pname in ("n", "x", "s", "r", "nt", "lst", "when", "day", "flag", "maybe"):
            assert type(P.param[pname]) is type(Orig.param[pname]), pname
            assert P.param[pname].default == Orig.param[pname].default, pname
            assert P.param[pname].allow_None == Orig.param[pname].allow_None, pname
        assert P.param.n.bounds == (0, 10)
        assert P.param.x.inclusive_bounds == (False, True)
        assert P.param.s.objects == ["a", "b"]
        assert P.param.r.bounds == (0, 10)
        assert P.param.nt.length == 3
        assert P.param.lst.item_type is int


def test_from_json_schema_param_export_nested_and_recursive():
    class Inner(param.Parameterized):
        x = param.Integer(1)

    class Node(param.Parameterized):
        child = param.ClassSelector(class_=param.Parameterized, default=None, allow_None=True)

    Node.param.child.class_ = Node

    class Outer(param.Parameterized):
        inner = param.ClassSelector(class_=Inner, default=Inner())
        node = param.ClassSelector(class_=Node, default=None, allow_None=True)

    schema = Outer.param.schema(properties_only=False)
    assert "Node" in schema["$defs"]
    P = param.Model.from_json_schema(schema)

    InnerModel = P.param.inner.class_
    assert issubclass(InnerModel, param.Model)
    assert P().inner.x == 1
    NodeModel = P.param.node.class_
    assert P.param.node.allow_None
    assert NodeModel.param.child.allow_None
    assert P(node=NodeModel(child=NodeModel())).node.child.child is None


def test_from_json_schema_param_export_secret():
    class Orig(param.Parameterized):
        token = param.String("abc", secret=True)

    schema = Orig.param.schema(properties_only=False)
    prop = schema["properties"]["token"]
    assert prop.get("writeOnly")
    P = param.Model.from_json_schema(schema)

    assert type(P.param.token) is param.String
    assert P.param.token.metadata["json_schema"] == prop


def test_from_json_schema_fixed_length_numeric_array_is_tuple():
    schema = {"type": "object", "properties": {
        "rgb": {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3},
        "legacy": {"type": "array", "additionalItems": {"type": "number", "minimum": 0, "maximum": 1},
                   "minItems": 2, "maxItems": 2},
        "free": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 3},
    }}
    P = param.Model.from_json_schema(schema)

    assert type(P.param.rgb) is param.NumericTuple
    assert P.param.rgb.length == 3
    assert type(P.param.legacy) is param.Range
    assert P.param.legacy.bounds == (0, 1)
    assert type(P.param.free) is param.List


def test_from_json_schema_pattern_in_union_is_not_regex():
    schema = {"type": "object", "properties": {
        "mixed": {"anyOf": [{"type": "string", "pattern": "^a"}, {"type": "integer"}]},
    }}
    P = param.Model.from_json_schema(schema)
    assert P(mixed=3).mixed == 3


def test_from_json_schema_matches_from_pydantic(models):
    _, _, Query = models
    from_model = param.Model.from_pydantic(Query)
    from_schema = param.Model.from_json_schema(Query.model_json_schema())

    for pname in ("sql", "limit", "ratio", "mode", "since", "at", "tags", "address", "others", "token"):
        assert type(from_schema.param[pname]) is type(from_model.param[pname]), pname
    assert from_schema.param.limit.bounds == from_model.param.limit.bounds
    assert from_schema._model_required == from_model._model_required


def test_from_json_schema_rejects_invalid_input():
    with pytest.raises(TypeError):
        param.Model.from_json_schema("not a schema")
    with pytest.raises(ValueError, match="object"):
        param.Model.from_json_schema({"type": "string"})
    with pytest.raises(ValueError, match="underscore"):
        param.Model.from_json_schema({"type": "object", "properties": {"_x": {"type": "string"}}})


def test_from_json_schema_param_properties_nested():
    class Inner(param.Parameterized):
        x = param.Integer(1)

    class Outer(param.Parameterized):
        inner = param.ClassSelector(class_=Inner, default=Inner())

    P = param.Model.from_json_schema({"type": "object", "properties": Outer.param.schema()})

    assert issubclass(P.param.inner.class_, param.Model)
    assert P().inner.x == 1


def test_from_json_schema_number_accepts_integers():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "weights": {"type": "array", "items": {"type": "number"}, "default": [1, 2]},
        "value": {"type": ["number", "string"], "default": 1},
        "other": {"anyOf": [{"type": "number"}, {"type": "string"}], "default": 1},
    }})
    p = P(weights=[1, 2.5])
    assert p.weights == [1, 2.5]
    assert (p.value, p.other) == (1, 1)


def test_from_json_schema_converts_nested_defaults():
    item = {"type": "object", "properties": {
        "x": {"type": "integer"}, "day": {"type": "string", "format": "date"},
    }}
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "items": {"type": "array", "items": item, "default": [{"x": 1, "day": "2024-01-01"}]},
        "days": {"type": "array", "items": {"type": "string", "format": "date"}, "default": ["2024-01-01"]},
    }})
    p = P()
    assert isinstance(p.items[0], P.param.items.item_type)
    assert (p.items[0].x, p.items[0].day) == (1, dt.date(2024, 1, 1))
    assert p.days == [dt.date(2024, 1, 1)]


def test_from_json_schema_mutable_defaults_are_not_shared():
    schema = {"type": "object", "properties": {
        "any": {"default": ["a"]},
        "union": {"anyOf": [{"type": "array"}, {"type": "string"}], "default": ["a"]},
        "items": {"type": "array", "default": ["a"]},
    }}
    P = param.Model.from_json_schema(schema)
    a, b = P(), P()
    P.param["items"].default.append("class")
    for pname in ("any", "union", "items"):
        getattr(a, pname).append("b")
        assert getattr(b, pname) == ["a"]
        assert schema["properties"][pname]["default"] == ["a"]


def test_from_json_schema_openapi_keywords():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "closed": {"type": "integer", "minimum": 0, "exclusiveMinimum": False, "default": 0},
        "open": {"type": "integer", "maximum": 5, "exclusiveMaximum": True, "default": 0},
        "maybe": {"type": "integer", "nullable": True},
    }, "required": ["maybe"]})
    assert P.param.closed.inclusive_bounds == (True, True)
    assert P.param.open.bounds == (None, 5)
    assert P.param.open.inclusive_bounds == (True, False)
    assert P.param.maybe.allow_None


def test_from_json_schema_true_property():
    P = param.Model.from_json_schema({"type": "object", "properties": {"m": True}})
    assert type(P.param.m) is param.Parameter


def test_from_json_schema_root_ref():
    P = param.Model.from_json_schema({
        "$ref": "#/$defs/Node",
        "$defs": {"Node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}},
    })
    assert P.__name__ == "Node"
    assert P(child=P()).child.child is None


# A field called `name`

def _named(prop, required=True, title="User"):
    return param.Model.from_json_schema({
        "title": title, "type": "object", "properties": {"name": prop},
        "required": ["name"] if required else [],
    })


def _named_pydantic():
    pydantic = pytest.importorskip("pydantic")

    class User(pydantic.BaseModel):
        name: str

    return param.Model.from_pydantic(User)


@pytest.mark.parametrize("create", [_named_pydantic, lambda: _named({"type": "string"})], ids=["pydantic", "schema"])
def test_name_is_an_ordinary_field(create):
    User = create()
    assert User.__name__ == "User"
    assert not User.param.name.constant
    assert User.param.name.doc is None
    with pytest.raises(TypeError, match="'name'"):
        User()

    draft = User.construct()
    assert draft.name == ""
    assert draft.missing_required() == ["name"]
    draft.name = "alice"
    assert draft.missing_required() == []

    user = User(name="bob")
    events = []
    user.param.watch(events.append, "name")
    user.name = "carol"
    assert [e.new for e in events] == ["carol"]
    with pytest.raises(ValueError):
        user.name = None


def test_name_field_is_not_generated():
    User = _named({"type": "string"}, required=False)
    assert User.name is None
    assert User().name is None
    assert User().param.values(onlychanged=True) == {}


def test_name_field_default_equal_to_class_name():
    User = _named({"type": "string", "default": "User"}, required=False)
    assert User().name == "User"


@pytest.mark.parametrize("prop,good,bad", [
    ({"type": "string", "pattern": "^[a-z]+$"}, "a", "A"),
    ({"type": "integer", "minimum": 1}, 2, 0),
    ({"type": "boolean"}, True, "x"),
    ({"enum": ["a", "b"]}, "b", "c"),
    ({"type": "array", "items": {"type": "string"}}, ["a"], [1]),
])
def test_name_field_of_any_type(prop, good, bad):
    User = _named(prop)
    user = User(name=good)
    assert user.name == good
    with pytest.raises((TypeError, ValueError)):
        user.name = bad
    with pytest.raises((TypeError, ValueError)):
        user.name = None
    assert good == User(**user.param.values()).name
    repr(user), str(user), user.param.pprint(), user.param._repr_html_()
    user.param.log(param.INFO, "message")


def test_name_field_that_looks_generated_is_kept():
    user = _named({"type": "string"})(name="User00012")
    assert user.param.values(onlychanged=True) == {"name": "User00012"}
    assert "User00012" in user.param.pprint()
    data = user.param.to_dict()
    assert data["name"] == "User00012"
    other = type(user)(name="x")
    other.param.from_dict(data)
    assert other.name == "User00012"


def test_name_field_of_nested_default_is_kept():
    P = param.Model.from_json_schema({
        "type": "object",
        "properties": {"owner": {
            "type": "object", "properties": {"name": {"type": "string"}}, "default": {"name": "alice"},
        }},
    })
    assert P().owner.name == "alice"
    assert P().owner is not P().owner


def test_name_field_mutable_default_is_not_shared():
    P = _named({"type": "array", "default": ["a"]}, required=False)
    P().name.append("b")
    assert P().name == ["a"]


def test_name_field_in_subclasses():
    User = _named({"type": "string"})

    class Admin(User):
        role: str = "admin"

    admin = Admin(name="alice")
    admin.name = "bob"
    assert (admin.name, Admin.param.name.default) == ("bob", "")


def test_name_field_declared_by_pydantic_subclass():
    pydantic = pytest.importorskip("pydantic")

    class Base(pydantic.BaseModel):
        size: int = 1

    class Named(Base):
        name: str | None = None

    P = param.Model.from_pydantic(Named)
    assert issubclass(P, param.Model.from_pydantic(Base).__mro__[1])
    assert P().name is None
    Converted = P.__mro__[1]
    assert re.match("Base[0-9]+", Converted().name)


def test_models_without_name_field_keep_identifier():
    P = param.Model.from_json_schema({"title": "P", "type": "object", "properties": {"x": {"type": "integer"}}})
    assert re.match("P[0-9]+", P().name)
    assert P.param.name.constant


# Combining and referencing schemas

USER = {"type": "object", "title": "User", "properties": {"email": {"type": "string"}}, "required": ["email"]}


def test_from_json_schema_all_of_with_own_properties():
    Admin = param.Model.from_json_schema({
        "title": "Admin", "type": "object", "$defs": {"User": USER},
        "allOf": [{"$ref": "#/$defs/User"}],
        "properties": {"role": {"type": "string"}}, "required": ["role"],
    })
    assert {"email", "role"} <= set(Admin.param)
    assert Admin._model_required == {"email", "role"}


def test_from_json_schema_ref_with_sibling_properties():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"User": USER},
        "properties": {
            "user": {"$ref": "#/$defs/User", "title": "Owner", "description": "The owner"},
            "extended": {"$ref": "#/$defs/User", "properties": {"role": {"type": "string"}}, "required": ["role"]},
        },
    })
    User, Extended = P.param.user.class_, P.param.extended.class_
    assert (User.__name__, P.param.user.label, P.param.user.doc) == ("User", "Owner", "The owner")
    assert "role" not in User.param
    assert Extended.__name__ == "Extended"
    assert Extended._model_required == {"email", "role"}


def test_from_json_schema_extended_definition_has_its_own_class():
    P = param.Model.from_json_schema({
        "type": "object",
        "$defs": {"User": USER, "Admin": {"allOf": [
            {"$ref": "#/$defs/User"}, {"properties": {"role": {"type": "string"}}},
        ]}},
        "properties": {
            "user": {"$ref": "#/$defs/User"}, "admin": {"$ref": "#/$defs/Admin"}, "again": {"$ref": "#/$defs/Admin"},
        },
    })
    assert P.param.admin.class_.__name__ == "Admin"
    assert P.param.again.class_ is P.param.admin.class_
    assert "role" in P.param.admin.class_.param
    assert "role" not in P.param.user.class_.param


def test_from_json_schema_all_of_constrains_same_property():
    P = param.Model.from_json_schema({
        "type": "object",
        "allOf": [
            {"properties": {"n": {"type": "integer"}}},
            {"properties": {"n": {"minimum": 3}}},
        ],
    })
    assert type(P.param.n) is param.Integer
    assert P.param.n.bounds == (3, None)


def test_from_json_schema_equal_names_in_different_places():
    def item(prop):
        return {"type": "object", "properties": {prop: {"type": "integer"}}}

    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"a": {"Item": item("x")}, "b": {"Item": item("y")}},
        "properties": {"a": {"$ref": "#/$defs/a/Item"}, "b": {"$ref": "#/$defs/b/Item"}},
    })
    assert "x" in P.param.a.class_.param
    assert "y" in P.param.b.class_.param


@pytest.mark.parametrize("definition", [
    {"type": "array", "items": {"$ref": "#/$defs/X"}},
    {"type": "array", "prefixItems": [{"$ref": "#/$defs/X"}]},
    {"anyOf": [{"type": "string"}, {"type": "array", "items": {"$ref": "#/$defs/X"}}]},
    {"anyOf": [{"$ref": "#/$defs/X"}, {"type": "null"}]},
    {"anyOf": [{"$ref": "#/$defs/X"}, {"type": "integer"}]},
    {"allOf": [{"$ref": "#/$defs/X"}]},
    {"$ref": "#/$defs/X"},
    {"type": "object", "properties": {"x": {"$ref": "#/$defs/X"}}},
    {"type": "object", "properties": {"x": {"type": "array", "items": {"$ref": "#"}}}},
    {"type": "array", "items": {"anyOf": [{"$ref": "#/$defs/X"}, {"type": "null"}]}},
    {"type": "array", "prefixItems": [{"anyOf": [{"$ref": "#/$defs/X"}, {"type": "null"}]}]},
    {"type": "array", "items": {"$ref": "#/$defs/X", "minItems": 1}},
    {"anyOf": [{"$ref": "#/$defs/X", "minLength": 1}, {"type": "null"}]},
    {"anyOf": [{"$ref": "#/$defs/X", "minLength": 1}, {"type": "integer"}]},
    {"type": "object", "properties": {"x": {"$ref": "#/$defs/X", "additionalProperties": False}}},
    {"type": "object", "properties": {"x": {"allOf": [{"$ref": "#/$defs/X"}, {"required": ["x"]}]}}},
    {"type": "object", "properties": {"x": {"allOf": [
        {"$ref": "#/$defs/X"}, {"properties": {"x": {"$ref": "#/$defs/X", "minProperties": 1}}},
    ]}}},
    {"type": ["object", "string"], "properties": {"x": {"$ref": "#/$defs/X", "minProperties": 1}}},
    {"anyOf": [{"type": "integer"}, {"oneOf": [{"$ref": "#/$defs/X", "minLength": 1}, {"type": "null"}]}]},
    {"anyOf": [{"type": "integer"}, {"oneOf": [{"oneOf": [{"$ref": "#/$defs/X"}]}]}]},
])
def test_from_json_schema_cyclic_references_end(definition):
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"X": definition}, "properties": {"x": {"$ref": "#/$defs/X"}},
    })
    assert P().x is None


def test_from_json_schema_extension_refers_to_what_it_extends():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"User": USER},
        "properties": {"admin": {"allOf": [
            {"$ref": "#/$defs/User"}, {"properties": {"manager": {"$ref": "#/$defs/User"}}},
        ]}},
    })
    assert P.param.admin.class_.param.manager.class_.__name__ == "User"


def test_from_json_schema_nested_extensions_of_the_same_definition():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"User": USER},
        "properties": {
            "department": {"allOf": [{"$ref": "#/$defs/User"}, {"properties": {
                "lead": {"allOf": [{"$ref": "#/$defs/User"}, {"properties": {"phone": {"type": "string"}}}]},
            }}]},
        },
    })
    Lead = P.param.department.class_.param.lead.class_
    assert {"email", "phone"} <= set(Lead.param)


def test_from_json_schema_extension_of_nullable_definition_reuses_it():
    P = param.Model.from_json_schema({
        "type": "object",
        "$defs": {"User": USER, "Maybe": {"anyOf": [{"$ref": "#/$defs/User"}, {"type": "null"}]}},
        "properties": {"admin": {"allOf": [
            {"$ref": "#/$defs/Maybe"}, {"properties": {"manager": {"$ref": "#/$defs/Maybe"}}},
        ]}},
    })
    Manager = P.param.admin.class_.param.manager.class_
    assert Manager.__name__ == "User"
    assert Manager._model_required == {"email"}


def test_from_json_schema_metadata_holds_original_schema():
    first, second = {"type": "integer"}, {"minimum": 3}
    P = param.Model.from_json_schema({
        "type": "object", "properties": {"m": first},
        "allOf": [{"properties": {"n": first}}, {"properties": {"n": second}}],
    })
    assert P.param.m.metadata["json_schema"] == first
    assert P.param.n.metadata["json_schema"] == {"allOf": [first, second]}


def test_from_json_schema_type_list_behind_reference():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"Val": {"type": ["integer", "string", "null"]}},
        "properties": {"x": {"$ref": "#/$defs/Val", "description": "A value"}},
    })
    assert set(P.param.x.class_) == {int, str}


def test_from_json_schema_required_nested_object_matches_pydantic():
    pydantic = pytest.importorskip("pydantic")

    class Address(pydantic.BaseModel):
        city: str = "Berlin"

    class Person(pydantic.BaseModel):
        address: Address

    for P in (param.Model.from_pydantic(Person), param.Model.from_json_schema(Person.model_json_schema())):
        assert P._model_required == {"address"}


# Arrays

@pytest.mark.parametrize("array", [{"type": "array"}, {"type": "array", "items": {"type": "number"}}])
def test_from_json_schema_very_long_fixed_length_array_is_list(array):
    P = param.Model.from_json_schema({
        "type": "object", "properties": {"x": {**array, "minItems": 10**9, "maxItems": 10**9}}, "required": ["x"],
    })
    assert type(P.param.x) is param.List
    assert P.param.x.bounds == (10**9, 10**9)


def test_from_json_schema_fixed_length_arrays_when_required():
    P = param.Model.from_json_schema({
        "type": "object",
        "properties": {
            "any": {"type": "array", "minItems": 3, "maxItems": 3},
            "numbers": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
            "prefix": {"type": "array", "prefixItems": [{"type": "string"}] * 3},
            "fraction": {"type": "array", "minItems": 1.5, "maxItems": 1.5},
        },
        "required": ["any", "numbers", "prefix"],
    })
    assert [P.param[p].length for p in ("any", "numbers", "prefix")] == [3, 3, 3]
    assert type(P.param.numbers) is param.NumericTuple
    assert type(P.param.fraction) is param.List


def test_from_json_schema_union_items():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "simple": {"type": "array", "items": {"anyOf": [{"type": "integer"}, {"type": "string"}]}},
        # A list cannot be checked with isinstance(item, list[int]), so nothing is checked.
        "mixed": {"type": "array", "items": {"anyOf": [
            {"type": "integer"}, {"type": "array", "items": {"type": "integer"}},
        ]}},
    }})
    assert P.param.simple.item_type == (int, str)
    assert P(mixed=[1, [2]]).mixed == [1, [2]]


# Unions and boolean schemas

def test_from_json_schema_union_defaults():
    target = {"anyOf": [{"type": "object", "properties": {"x": {"type": "integer"}}}, {"type": "string"}]}
    when = {"anyOf": [{"type": "string", "format": "date"}, {"type": "integer"}]}
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "target": {**target, "default": {"x": 1}},
        "text": {**target, "default": "a"},
        "when": {**when, "default": "2024-01-02"},
    }})
    assert P().target.x == 1
    assert P().text == "a"
    assert P().when == dt.date(2024, 1, 2)


def test_from_json_schema_nullable_ref_to_union():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"Val": {"anyOf": [{"type": "integer"}, {"type": "string"}]}},
        "properties": {"x": {"anyOf": [{"$ref": "#/$defs/Val"}, {"type": "null"}]}},
    })
    assert set(P.param.x.class_) == {int, str}
    assert P.param.x.allow_None


def test_from_json_schema_boolean_schemas():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "never": False,
        "always": True,
        "either": {"anyOf": [{"type": "integer"}, False]},
        "combined": {"allOf": [True, {"type": "integer"}]},
        "pair": {"type": "array", "prefixItems": [True, {"type": "integer"}]},
    }})
    assert "never" not in P.param
    assert type(P.param.always) is param.Parameter
    assert type(P.param.either) is param.Integer
    assert type(P.param.combined) is param.Integer
    assert P.param.pair.length == 2


def test_from_json_schema_property_that_resolves_to_false():
    P = param.Model.from_json_schema({
        "type": "object", "$defs": {"Never": False},
        "allOf": [{"properties": {"b": {"type": "string"}}}],
        "properties": {"a": {"$ref": "#/$defs/Never"}, "b": False, "c": {"type": "string"}},
    })
    assert set(P.param) == {"c", "name"}


@pytest.mark.parametrize("required", [True, False])
def test_from_json_schema_enum_of_arrays(required):
    P = param.Model.from_json_schema({
        "type": "object", "properties": {"pair": {"enum": [[1, 2], [3, 4]]}}, "required": ["pair"] * required,
    })
    assert P.param.pair.objects == [[1, 2], [3, 4]]
    assert P(pair=[3, 4]).pair == [3, 4]


@pytest.mark.parametrize("name", ["param", "construct", "missing_required", "from_pydantic", "from_json_schema"])
def test_from_json_schema_rejects_names_of_model_attributes(name):
    with pytest.raises(ValueError, match=f"Cannot convert field '{name}'"):
        param.Model.from_json_schema({"type": "object", "properties": {name: {"type": "boolean"}}})


@pytest.mark.parametrize("multiple,step", [(2, 2), (2.0, 2), (0.5, None)])
def test_multiple_of_on_integer(multiple, step):
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        n: t.Annotated[int, at.MultipleOf(multiple)] = 0

    Q = param.Model.from_json_schema({
        "type": "object", "properties": {"n": {"type": "integer", "multipleOf": multiple}},
    })
    assert P.param.n.step == Q.param.n.step == step


def test_from_json_schema_property_that_is_no_identifier():
    P = param.Model.from_json_schema({"type": "object", "properties": {
        "first-name": {"type": "string"}, "class": {"type": "string"}, "x": {"type": "string"},
    }})
    assert set(inspect.signature(P).parameters) == {"x", "name"}
    assert P(**{"first-name": "a"}).param.values()["first-name"] == "a"


# Constraints

@pytest.mark.parametrize("prop,bounds,inclusive", [
    ({"minimum": 1, "exclusiveMinimum": 5}, (5, None), (False, True)),
    ({"minimum": 5, "exclusiveMinimum": 1}, (5, None), (True, True)),
    ({"maximum": 5, "exclusiveMaximum": 5}, (None, 5), (True, False)),
    ({"minimum": 5, "exclusiveMinimum": True}, (5, None), (False, True)),
    ({"minimum": 5, "exclusiveMinimum": False}, (5, None), (True, True)),
])
def test_from_json_schema_tighter_bound_wins(prop, bounds, inclusive):
    P = param.Model.from_json_schema({"type": "object", "properties": {"x": {"type": "integer", **prop}}})
    assert P.param.x.bounds == bounds
    assert P.param.x.inclusive_bounds == inclusive


@pytest.mark.parametrize("exclusive,bound,inclusive", [
    (False, dt.date(2024, 1, 1), True), (True, dt.date(2024, 1, 1), False),
    ("2024-02-01", dt.date(2024, 2, 1), False), ("2023-02-01", dt.date(2024, 1, 1), True),
])
def test_from_json_schema_date_limits(exclusive, bound, inclusive):
    P = param.Model.from_json_schema({"type": "object", "properties": {"x": {
        "type": "string", "format": "date", "formatMinimum": "2024-01-01", "formatExclusiveMinimum": exclusive,
    }}})
    assert P.param.x.bounds == (bound, None)
    assert P.param.x.inclusive_bounds == (inclusive, True)


def test_annotated_constraints_are_combined():
    at = pytest.importorskip("annotated_types")

    class P(param.Model):
        a: t.Annotated[int, at.Ge(5), at.Gt(1)] = 5
        b: t.Annotated[int, at.Ge(5), at.Gt(5), at.Ge(0)] = 6
        day: t.Annotated[dt.date, at.Ge(dt.date(2024, 1, 1))] = dt.date(2024, 1, 1)
        when: t.Annotated[dt.datetime, at.Lt(dt.datetime(2024, 1, 1))] = dt.datetime(2023, 1, 1)

    assert (P.param.a.bounds, P.param.a.inclusive_bounds) == ((5, None), (True, True))
    assert (P.param.b.bounds, P.param.b.inclusive_bounds) == ((5, None), (False, True))
    assert P.param.day.bounds == (dt.date(2024, 1, 1), None)
    assert P.param.when.inclusive_bounds == (True, False)


def test_annotated_pydantic_field_on_model():
    pydantic = pytest.importorskip("pydantic")

    class P(param.Model):
        n: t.Annotated[int, pydantic.Field(ge=1, le=10)] = 1
        code: t.Annotated[str, pydantic.Field(pattern=r"^[0-9]{3}$")] = "123"
        items: t.Annotated[list[int], pydantic.Field(min_length=1)] = [1]

    assert P.param.n.bounds == (1, 10)
    assert P.param.code.regex == r"^[0-9]{3}$"
    assert P.param.items.bounds == (1, None)


def test_from_pydantic_required_field_drops_inherited_factory(hierarchy):
    S = param.Model.from_pydantic(hierarchy[1])
    draft = S.construct()
    assert draft.names == []
    assert draft.missing_required() == ["names"]
