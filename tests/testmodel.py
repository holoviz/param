import copy
import datetime as dt
import enum
import pickle
import sys
import typing as t

import param
import pytest


class PickledModel(param.Model):
    a: str
    b: int


def test_literal_annotation_infers_selector():
    class P(param.Model):
        mode: t.Literal["read", "write"]

    assert isinstance(P.param.mode, param.Selector)
    assert P.param.mode.objects == ["read", "write"]

    p = P(mode="read")
    assert p.mode == "read"
    p.mode = "write"

    with pytest.raises(ValueError):
        p.mode = "delete"


def test_literal_annotation_supports_explicit_default_value():
    class P(param.Model):
        mode: t.Literal["read", "write"] = "write"

    assert isinstance(P.param.mode, param.Selector)
    assert P.param.mode.objects == ["read", "write"]
    assert P.param.mode.default == "write"
    assert P().mode == "write"


def test_enum_annotation_infers_selector():
    class Status(enum.Enum):
        PENDING = "pending"
        DONE = "done"

    class P(param.Model):
        status: Status

    assert isinstance(P.param.status, param.Selector)
    assert P.param.status.objects == [Status.PENDING, Status.DONE]

    p = P(status=Status.PENDING)
    p.status = Status.DONE
    with pytest.raises(ValueError):
        p.status = "done"


def test_optional_enum_annotation_allows_none():
    class Status(enum.Enum):
        PENDING = "pending"
        DONE = "done"

    class P(param.Model):
        status: Status | None = None

    assert isinstance(P.param.status, param.Selector)
    assert P.param.status.allow_None is True
    assert P().status is None


def test_datetime_annotation_infers_date():
    class P(param.Model):
        when: dt.datetime = dt.datetime(2024, 1, 1, 12)

    assert isinstance(P.param.when, param.Date)
    p = P()
    p.when = dt.datetime(2025, 6, 1)
    with pytest.raises(ValueError):
        p.when = "2025-06-01"


def test_date_annotation_infers_calendar_date():
    class P(param.Model):
        day: dt.date = dt.date(2024, 1, 1)

    assert isinstance(P.param.day, param.CalendarDate)
    p = P()
    p.day = dt.date(2025, 6, 1)
    with pytest.raises(ValueError):
        p.day = dt.datetime(2025, 6, 1)


def test_optional_date_annotation_allows_none():
    class P(param.Model):
        day: dt.date | None = None

    assert isinstance(P.param.day, param.CalendarDate)
    assert P.param.day.allow_None is True
    assert P().day is None


def test_list_of_any_annotation_does_not_validate_items():
    class P(param.Model):
        items: list[t.Any] = []
        objs: list[object] = []

    assert P.param.items.item_type is None
    assert P(items=[1, "a"], objs=[None]).items == [1, "a"]


def test_class_annotation_infers_classselector():
    class Address:
        pass

    class P(param.Model):
        address: Address

    assert isinstance(P.param.address, param.ClassSelector)
    assert P.param.address.class_ is Address

    p = P(address=Address())
    with pytest.raises(ValueError):
        p.address = "not an address"


def test_nested_model_annotation_infers_classselector():
    class Child(param.Model):
        name: str = "child"

    class Parent(param.Model):
        child: Child

    assert isinstance(Parent.param.child, param.ClassSelector)
    assert Parent.param.child.class_ is Child

    child = Child()
    assert Parent(child=child).child is child
    with pytest.raises(ValueError):
        Parent(child="not a child")


def test_optional_class_annotation_allows_none():
    class Address:
        pass

    class P(param.Model):
        address: Address | None = None

    assert isinstance(P.param.address, param.ClassSelector)
    assert P.param.address.allow_None is True
    assert P().address is None


def test_concrete_union_annotation_infers_classselector():
    class P(param.Model):
        value: int | str

    assert isinstance(P.param.value, param.ClassSelector)
    assert P.param.value.class_ == (int, str)

    p = P(value=1)
    p.value = "one"
    with pytest.raises(ValueError):
        p.value = 1.5


def test_optional_concrete_union_annotation_allows_none():
    class P(param.Model):
        value: int | str | None = None

    assert isinstance(P.param.value, param.ClassSelector)
    assert P.param.value.class_ == (int, str)
    assert P.param.value.allow_None is True
    assert P().value is None


def test_concrete_custom_class_union_annotation_infers_classselector():
    class Cat:
        pass

    class Dog:
        pass

    class P(param.Model):
        pet: Cat | Dog

    assert P.param.pet.class_ == (Cat, Dog)
    P(pet=Cat())
    P(pet=Dog())
    with pytest.raises(ValueError):
        P(pet="not a pet")


def test_union_with_typing_construct_remains_unvalidated_parameter():
    class P(param.Model):
        value: int | list[str] = 1

    assert type(P.param.value) is param.Parameter


def test_any_and_object_annotations_remain_unvalidated_parameters():
    class P(param.Model):
        any_value: t.Any = None
        object_value: object = None

    assert type(P.param.any_value) is param.Parameter
    assert type(P.param.object_value) is param.Parameter


def test_literal_field_specification_supports_default_and_optional():
    class P(param.Model):
        mode: t.Literal["light", "dark"] = param.Field(default="dark")
        optional_mode: t.Literal["auto", "manual"] | None = param.Field(default=None)

    assert isinstance(P.param.mode, param.Selector)
    assert P.param.mode.objects == ["light", "dark"]
    assert P.param.mode.default == "dark"

    assert isinstance(P.param.optional_mode, param.Selector)
    assert P.param.optional_mode.objects == ["auto", "manual"]
    assert P.param.optional_mode.allow_None is True
    assert P.param.optional_mode.default is None
    assert P().optional_mode is None


def test_classvar_annotation_is_not_parameterized():
    class P(param.Model):
        shared: t.ClassVar[int] = 7
        value: int = 1

    assert "shared" not in P.param
    assert "value" in P.param
    assert P.shared == 7
    assert P().value == 1


def test_bare_classvar_annotation_is_not_parameterized():
    class P(param.Model):
        shared: t.ClassVar = 7
        value: int = 1

    assert "shared" not in P.param
    assert "value" in P.param
    assert P.shared == 7
    assert P().value == 1


def test_annotated_metadata_sets_doc_and_parameter_attributes():
    class P(param.Model):
        title: t.Annotated[str, {"doc": "Title text", "constant": True}] = "hello"

    assert isinstance(P.param.title, param.String)
    assert P.param.title.doc == "Title text"
    assert P.param.title.constant is True
    assert P().title == "hello"


def test_annotated_metadata_supports_inferred_parameter_kwargs():
    class P(param.Model):
        value: t.Annotated[int, {"bounds": (0, 10)}] = 4

    assert isinstance(P.param.value, param.Integer)
    assert P.param.value.bounds == (0, 10)
    assert P().value == 4


def test_annotated_and_optional_unwrap_regardless_of_nesting_order():
    class AnnotatedThenOptional(param.Model):
        value: t.Annotated[t.Optional[int], {"bounds": (0, 10)}] = None

    class OptionalThenAnnotated(param.Model):
        value: t.Optional[t.Annotated[int, {"bounds": (0, 10)}]] = None

    for cls in (AnnotatedThenOptional, OptionalThenAnnotated):
        assert isinstance(cls.param.value, param.Integer)
        assert cls.param.value.allow_None is True
        assert cls.param.value.bounds == (0, 10)
        assert cls().value is None


def test_field_parameter_allows_overriding_inferred_parameter_class():
    class P(param.Model):
        value: int = param.Field(default=1.5, parameter=param.Number, bounds=(0, None))

    assert isinstance(P.param.value, param.Number)

    p = P()
    assert p.value == 1.5
    p.value = 2.25
    with pytest.raises(ValueError):
        p.value = "not-a-number"


def test_field_parameter_override_can_replace_literal_selector_behavior():
    class P(param.Model):
        mode: t.Literal["light", "dark"] = param.Field(
            default="sepia", parameter=param.String
        )

    assert isinstance(P.param.mode, param.String)
    p = P()
    assert p.mode == "sepia"
    p.mode = "custom-theme"


def test_field_parameter_instance_override_preserves_its_own_default():
    shared = param.String(default="reused", regex=r"^r")

    class P(param.Model):
        value: str = param.Field(parameter=shared)

    assert P.param.value.default == "reused"
    assert P().value == "reused"


def test_field_parameter_instance_is_not_bound_to_multiple_models():
    """A reusable parameter instance must remain unbound after model creation."""
    shared = param.String(default="reused")

    class First(param.Model):
        value: str = param.Field(parameter=shared)

    class Second(param.Model):
        value: str = param.Field(parameter=shared)

    assert First().value == Second().value == "reused"
    assert shared.owner is None


def test_field_parameter_instance_override_is_not_treated_as_required():
    shared = param.String(default="reused")

    class P(param.Model):
        value: str = param.Field(parameter=shared)

    P()


def test_field_parameter_instance_override_validates_default_and_preserves_original():
    """Field overrides must run constructor validation without changing the supplied parameter."""
    shared = param.String(default="reused", regex=r"^r")

    with pytest.raises(ValueError, match="regex"):
        class Invalid(param.Model):
            value: str = param.Field(default="invalid", parameter=shared)

    class Valid(param.Model):
        value: str = param.Field(default="replaced", parameter=shared)

    assert shared.default == "reused"
    assert Valid.param.value.default == "replaced"
    assert Valid().value == "replaced"


def test_field_parameter_instance_override_runs_constructor_rules():
    """Readonly overrides must preserve constructor-derived constant and instantiate settings."""
    shared = param.String(default="initial")

    class P(param.Model):
        value: str = param.Field(parameter=shared, readonly=True)

    assert P.param.value.readonly is True
    assert P.param.value.constant is True
    assert P.param.value.instantiate is False
    assert shared.readonly is False


def test_annotation_only_field_is_required():
    class P(param.Model):
        name: str
        count: int = 0

    with pytest.raises(TypeError, match="name"):
        P()

    p = P(name="bob")
    assert p.name == "bob"
    assert p.count == 0


def test_field_without_default_is_required():
    class P(param.Model):
        value: int = param.Field(bounds=(0, None))

    with pytest.raises(TypeError, match="value"):
        P()

    assert P(value=1).value == 1


def test_multiple_missing_required_fields_are_all_reported():
    class P(param.Model):
        a: str
        b: int
        c: float = 1.0

    with pytest.raises(TypeError, match="'a', 'b'"):
        P()

    assert P(a="x", b=1).a == "x"


def test_required_fields_are_inherited_by_subclasses():
    class Base(param.Model):
        name: str

    class Sub(Base):
        extra: int

    with pytest.raises(TypeError, match="extra"):
        Sub(name="ok")

    with pytest.raises(TypeError, match="name"):
        Sub(extra=1)

    s = Sub(name="ok", extra=1)
    assert s.name == "ok"
    assert s.extra == 1


def test_subclass_can_satisfy_inherited_required_field_with_a_default():
    class Base(param.Model):
        name: str

    class Sub(Base):
        name: str = "default-name"

    assert Sub().name == "default-name"


def test_literal_annotation_without_default_is_required():
    class P(param.Model):
        mode: t.Literal["read", "write"]

    with pytest.raises(TypeError, match="'mode'"):
        P()


def test_construct_skips_required_check():
    class P(param.Model):
        label: str
        count: int
        flag: bool = True

    p = P.construct(count=2)
    assert p.label == ""
    assert p.count == 2
    assert p.missing_required() == ["label"]


def test_construct_tracks_required_fields_as_they_are_set():
    class P(param.Model):
        a: str
        b: int

    p = P.construct()
    assert p.missing_required() == ["a", "b"]
    p.a = ""
    assert p.missing_required() == ["b"]
    p.param.update(b=1)
    assert p.missing_required() == []


def test_construct_instances_are_independent():
    class P(param.Model):
        a: str

    p1, p2 = P.construct(), P.construct()
    p1.a = "x"
    assert p1.missing_required() == []
    assert p2.missing_required() == ["a"]


@pytest.mark.parametrize("duplicate", [
    copy.copy, copy.deepcopy, lambda p: pickle.loads(pickle.dumps(p)),
], ids=["copy", "deepcopy", "pickle"])
def test_construct_copies_track_required_fields_separately(duplicate):
    p = PickledModel.construct()
    q = duplicate(p)
    q.a = "x"
    assert p.missing_required() == ["a", "b"]
    assert q.missing_required() == ["b"]
    p.b = 1
    assert p.missing_required() == ["a"]
    assert q.missing_required() == ["b"]


def test_missing_required_is_empty_for_regular_instances():
    class P(param.Model):
        a: str

    assert P(a="x").missing_required() == []


def test_construct_updates_missing_required_before_callbacks_run():
    class P(param.Model):
        a: str
        b: str
        seen: list = param.Field(default_factory=list)

        @param.depends("a", watch=True)
        def _on_a(self):
            self.seen.append(self.missing_required())

    p = P.construct()
    p.a = "x"
    assert p.seen == [["b"]]


def test_construct_missing_required_is_available_on_init():
    class P(param.Model):
        a: str
        b: str
        seen: list = param.Field(default_factory=list)

        @param.depends("a", watch=True, on_init=True)
        def _on_a(self):
            missing = self.missing_required()
            if not self.seen:
                self.b = "set on init"
            self.seen = [*self.seen, missing]

    p = P.construct()
    assert p.seen == [["a", "b"]]
    assert p.missing_required() == ["a"]


def test_construct_tracks_fields_while_events_are_held_back():
    class P(param.Model):
        a: str
        b: str

    p = P.construct()
    with param.parameterized.batch_call_watchers(p):
        p.a = "x"
        assert p.missing_required() == ["b"]
    with param.parameterized.discard_events(p):
        p.b = "x"
    assert p.missing_required() == []


def test_construct_ignores_rejected_values():
    class P(param.Model):
        a: int

    p = P.construct()
    with pytest.raises(ValueError):
        p.a = "x"
    assert p.missing_required() == ["a"]


def test_required_field_drops_inherited_default_factory():
    class Base(param.Model):
        names: list[str] = param.Field(default_factory=lambda: ["a"])

    class Sub(Base):
        names: list[str]

    p = Sub.construct()
    assert p.names == []
    assert p.missing_required() == ["names"]


def test_required_field_drops_inherited_default_of_another_type():
    class Base(param.Model):
        flag: str = "hello"
        day: int = 42
        choice: str = "c"
        data: str = "d"

    class Sub(Base):
        flag: bool
        day: dt.date
        choice: t.Literal["a", "b"]
        data: dict

    p = Sub.construct()
    assert (p.flag, p.day, p.choice, p.data) == (False, None, "a", None)
    assert p.missing_required() == ["choice", "data", "day", "flag"]


def test_default_factory_field_drops_inherited_default_of_another_type():
    class Base(param.Model):
        flag: str = "hello"
        day: int = 42

    class Sub(Base):
        flag: bool = param.Field(default_factory=lambda: True)
        day: dt.date = param.Field(default_factory=lambda: dt.date(2025, 1, 1))

    assert (Sub.flag, Sub.day) == (False, None)
    assert (Sub().flag, Sub().day) == (True, dt.date(2025, 1, 1))


def test_required_tuple_of_any_length():
    class P(param.Model):
        rgb: tuple[int, int, int]
        bare: tuple
        optional: tuple | None = None

    assert P.param.rgb.length == 3
    assert P.construct().rgb == (0, 0, 0)
    p = P(rgb=(1, 2, 3), bare=(1, 2, 3, 4))
    assert p.bare == (1, 2, 3, 4)
    assert p.optional is None
    with pytest.raises(ValueError):
        p.rgb = (1, 2)


def test_construct_validates_supplied_values():
    class P(param.Model):
        a: int

    with pytest.raises(ValueError):
        P.construct(a="x")


def test_enum_annotation_without_default_is_required():
    class Status(enum.Enum):
        PENDING = "pending"
        DONE = "done"

    class P(param.Model):
        status: Status

    with pytest.raises(TypeError, match="'status'"):
        P()


@pytest.mark.parametrize(
    "annotation,expected_type,extra_check",
    [
        (list, param.List, None),
        (dict, param.Dict, None),
        (tuple, param.ClassSelector, lambda p: p.class_ is tuple),
        (set, param.ClassSelector, lambda p: p.class_ is set),
    ],
)
def test_bare_container_annotations_infer_typed_parameters(annotation, expected_type, extra_check):
    class P(param.Model):
        value: annotation = param.Field(default_factory=annotation)

    assert isinstance(P.param.value, expected_type)
    if extra_check is not None:
        assert extra_check(P.param.value)


def test_dict_annotation_with_key_value_types_infers_dict_without_type_checking():
    class P(param.Model):
        value: dict[str, int] = param.Field(default_factory=dict)

    assert isinstance(P.param.value, param.Dict)

    p = P()
    p.value = {"a": 1}
    p.value = {1: "not-a-str-key-or-int-value"}


def test_list_union_element_type_infers_tuple_of_item_types():
    class P(param.Model):
        value: list[str | int] = param.Field(default_factory=list)

    assert P.param.value.item_type == (str, int)

    p = P()
    p.value = ["a", 1]
    with pytest.raises(TypeError):
        p.value = [1.5]


def test_ellipsis_tuple_annotation_accepts_variable_lengths():
    """A variadic tuple must not inherit Tuple's fixed-length default."""
    class Required(param.Model):
        value: tuple[int, ...]

    assert isinstance(Required.param.value, param.ClassSelector)
    assert Required.param.value.class_ is tuple
    assert Required(value=()).value == ()
    assert Required(value=(1, 2, 3)).value == (1, 2, 3)
    with pytest.raises(ValueError):
        Required(value=[1, 2])

    class WithDefault(param.Model):
        value: tuple[int, ...] = (1, 2, 3)

    assert WithDefault().value == (1, 2, 3)
    WithDefault().value = (1, 2, 3, 4)


def test_private_string_annotation_is_not_evaluated():
    """Private implementation attributes are not model fields or forward references."""
    class P(param.Model):
        _cache: "UndefinedPrivateType" = None  # noqa: F821

    assert "_cache" not in P.param


def test_private_annotation_stays_a_plain_class_attribute():
    class P(param.Model):
        _cache: int = 3

    assert "_cache" not in P.param
    assert P._cache == 3
    assert "_cache" not in P._model_required
    P()


def test_parameter_override_preserves_optional_derived_allow_none():
    class P(param.Model):
        value: int | None = param.Field(default=1, parameter=param.Number)

    assert isinstance(P.param.value, param.Number)
    assert P.param.value.allow_None is True

    p = P()
    p.value = None
    assert p.value is None


def test_parameter_override_explicit_allow_none_takes_precedence():
    class P(param.Model):
        value: int | None = param.Field(
            default=1, parameter=param.Number, allow_None=False
        )

    assert P.param.value.allow_None is False


def test_broken_string_annotation_raises_instead_of_silently_dropping_validation():
    with pytest.raises(NameError):
        class P(param.Model):
            value: "DoesNotExist"  # noqa: F821


@pytest.mark.skipif(
    sys.version_info < (3, 14),
    reason="__annotate_func__ deferred evaluation is Python 3.14+ (PEP 649)",
)
def test_broken_forward_reference_raises_instead_of_silently_dropping_fields():
    with pytest.raises(NameError):
        class P(param.Model):
            value: DoesNotExist  # noqa: F821
