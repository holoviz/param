# Parameterized

## `Parameterized`

```{eval-rst}
.. currentmodule:: param
```

```{eval-rst}
.. autosummary::
  :toctree: generated/
  :nosignatures:

  Parameterized
  ParameterizedABC
  Model
```

## Annotation-based fields

Use {py:class}`Model` to declare parameters with type annotations and {py:func}`Field` to specify defaults and other parameter options. See the [typing guide](../../user_guide/Typing) for examples.

```{eval-rst}
.. autosummary::
  :toctree: generated/

  Field
```

## `.param` namespace

These methods and properties are available under the `.param` namespace
of {py:class}`Parameterized` classes and instances.

```{eval-rst}
.. currentmodule:: param.parameterized
```

```{eval-rst}
.. autosummary::
  :toctree: generated/

  ~Parameters
  ~Parameters.__getitem__
  ~Parameters.__dir__
  ~Parameters.__iter__
  ~Parameters.__contains__
  ~Parameters.__getattr__
  ~Parameters.add_parameter
  ~Parameters.deserialize_parameters
  ~Parameters.deserialize_value
  ~Parameters.force_new_dynamic_value
  ~Parameters.get_value_generator
  ~Parameters.inspect_value
  ~Parameters.log
  ~Parameters.method_dependencies
  ~Parameters.objects
  ~Parameters.outputs
  ~Parameters.pprint
  ~Parameters.schema
  ~Parameters.set_dynamic_time_fn
  ~Parameters.serialize_parameters
  ~Parameters.serialize_value
  ~Parameters.trigger
  ~Parameters.unwatch
  ~Parameters.update
  ~Parameters.values
  ~Parameters.warning
  ~Parameters.watch
  ~Parameters.watch_values
  ~Parameters.watchers
```

## Event-related classes

```{eval-rst}
.. autosummary::
  :toctree: generated/
  :nosignatures:

  Event
  Watcher
  PInfo
```

## `ParameterizedFunction`

```{eval-rst}
.. currentmodule:: param
```

```{eval-rst}
.. autosummary::
  :toctree: generated/

  ParameterizedFunction
  ParameterizedFunction.name
  ParameterizedFunction.instance
  ParamOverrides
  ParamOverrides.extra_keywords
  ParamOverrides.param_keywords
  ParamOverrides.get
```

## Helpers

```{eval-rst}
.. currentmodule:: param
```

```{eval-rst}
.. autosummary::
  :toctree: generated/

  batch
  parameterized.batch_call_watchers
  parameterized.classlist
  concrete_descendents
  depends
  descendents
  discard_events
  edit_constant
  output
  parameterized.register_reference_transform
  parameterized.resolve_ref
  parameterized.resolve_value
  parameterized.watch_ref
  script_repr
```

## Module variables

```{eval-rst}
.. autosummary::
  :toctree: generated/

  parameterized.warnings_as_exceptions
```
