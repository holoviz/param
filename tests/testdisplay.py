import pytest

import param
from param.display import (
    _display_accessors,
    register_display_accessor,
    unregister_display_accessor,
)


def _make_accessor(tag, module_name=__name__):
    def accessor(obj):
        return (tag, obj)

    accessor.__module__ = module_name
    return accessor


def test_unregister_missing_display_accessor_error_message():
    with pytest.raises(KeyError, match=r"No such display accessor: 'missing_accessor'"):
        unregister_display_accessor('missing_accessor')


def test_register_and_unregister_display_accessor_on_bound_function():
    name = '_test_display_accessor'
    accessor = _make_accessor('v1')
    existing_bound = param.bind(lambda x: x, x=1)

    try:
        register_display_accessor(name, accessor)
        assert _display_accessors[name] is accessor
        assert getattr(existing_bound, name) == ('v1', existing_bound)

        new_bound = param.bind(lambda x: x, x=2)
        assert getattr(new_bound, name) == ('v1', new_bound)

        unregister_display_accessor(name)
        assert name not in _display_accessors
        assert not hasattr(existing_bound, name)
        assert not hasattr(new_bound, name)
    finally:
        if name in _display_accessors:
            unregister_display_accessor(name)


def test_register_duplicate_display_accessor_rules():
    name = '_test_duplicate_accessor'
    accessor_a1 = _make_accessor('a1', module_name='module_a')
    accessor_a2 = _make_accessor('a2', module_name='module_a')
    accessor_b = _make_accessor('b1', module_name='module_b')
    bound = param.bind(lambda x: x, x=1)

    try:
        register_display_accessor(name, accessor_a1)
        assert getattr(bound, name) == ('a1', bound)

        # Re-registering from the same module overrides without force=True
        register_display_accessor(name, accessor_a2)
        assert getattr(bound, name) == ('a2', bound)

        # Re-registering from a different module raises KeyError unless force=True
        with pytest.raises(
            KeyError,
            match=rf"Display accessor '{name}' already registered\.",
        ):
            register_display_accessor(name, accessor_b)

        register_display_accessor(name, accessor_b, force=True)
        assert getattr(bound, name) == ('b1', bound)
    finally:
        if name in _display_accessors:
            unregister_display_accessor(name)
