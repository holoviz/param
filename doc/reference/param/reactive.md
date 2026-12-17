# Reactive API

```{eval-rst}
.. currentmodule:: param.reactive
```

## `bind`

```{eval-rst}
.. autosummary::
   :toctree: generated/

   bind
```

## `current_node`

```{eval-rst}
.. autosummary::
   :toctree: generated/

   current_node
```

## `collect`

```{eval-rst}
.. autosummary::
   :toctree: generated/

   collect
```

## `rx`

`rx` allows wrapping objects and then operating on them interactively while recording any operations applied to them.

`==` and `!=` build a comparison expression rather than compare identity, but `rx`
instances are still hashable by identity, so a node can be used as a `dict` key or
`set` member.

See the [Reactive Expressions user guide](../../user_guide/Reactive_Expressions.ipynb)
for error handling (`error_mode`, `ReactiveError`, `.rx.error`, `.rx.label`,
`process_failures`), `.rx.overrides` for masking an input, `.rx.meta`,
`current_node`, `.rx.inputs` and `.rx.generation` for per-node caching and
provenance, `.rx.upstream`/`.rx.downstream` for walking the pipeline graph,
and `.rx.watch`/`.rx.unwatch`/`.rx.dispose` for an expression's lifecycle.

*New in version 2.5.0: `label`, `ReactiveError.label`, `.rx.label`,
`process_failures` on `bind`, `.rx.dispose()`, `.rx.unwatch()`,
`.rx.watch()` returning its watcher(s), `.rx.upstream()`,
`.rx.downstream()`, `.rx.inputs()`, `.rx.generation`, and `collect`.*

```{eval-rst}
.. autosummary::
   :toctree: generated/

   rx
   reactive_ops
   ReactiveError
   InputOverrides
   InputOverridesView
   Collected
   RedefineHandle
   ~RedefineHandle.unregister
```

### Changing an expression's inputs

*New in version 2.6.0.*

Use `.rx.redefine()` to change what an expression computes without replacing the expression itself. For example, switch a price from retail to wholesale after calculating a total:

```python
import param

class Quote(param.Parameterized):
    retail = param.Number(10)
    wholesale = param.Number(10)

quote = Quote()
price = quote.param.retail.rx()
total = price * 3
assert total.rx.value == 30

changes = []
handle = total.rx.on_redefine(lambda node: changes.append(node.rx.dependencies))
price.rx.redefine(quote.param.wholesale)
assert changes == [(quote.param.wholesale,)]
assert total.rx.value == 30

quote.wholesale = 8
assert total.rx.value == 24
handle.unregister()
```

Both prices start at 10, so switching to wholesale leaves the total at 30. The `.rx.on_redefine()` callback still receives `total` because its input now follows a different parameter. Lowering the wholesale price changes the total without calling the callback again. Use `.rx.watch()` for value changes. Inside `param.batch()`, `.rx.on_redefine()` runs once at the end of the batch.

`.rx.dependencies` returns a tuple of the parameters that notify the expression. It can include internal triggers from upstream expressions. If you cache this tuple, refresh it when the definition changes. Call `unregister()` on the returned `RedefineHandle` to stop listening.

You can also wrap the previous definition, for example with `price.rx.redefine(lambda old: old * 0.9)`. Once you redefine a root, you can no longer assign to its `.rx.value`. Update its new inputs or call `.rx.redefine()` again.

### Methods and properties

These methods and properties are available under the `.rx` namespace of reactive expressions ({py:class}`rx`):

```{eval-rst}
.. autosummary::
  :toctree: generated/

  ~reactive_ops.and_
  ~reactive_ops.bool
  ~reactive_ops.buffer
  ~reactive_ops.dependencies
  ~reactive_ops.downstream
  ~reactive_ops.in_
  ~reactive_ops.inputs
  ~reactive_ops.is_
  ~reactive_ops.is_not
  ~reactive_ops.len
  ~reactive_ops.map
  ~reactive_ops.not_
  ~reactive_ops.on_redefine
  ~reactive_ops.or_
  ~reactive_ops.pipe
  ~reactive_ops.redefine
  ~reactive_ops.resolve
  ~reactive_ops.set
  ~reactive_ops.updating
  ~reactive_ops.upstream
  ~reactive_ops.when
  ~reactive_ops.where
  ~reactive_ops.value
  ~reactive_ops.watch
  ~reactive_ops.unwatch
  ~reactive_ops.dispose
  ~reactive_ops.error
  ~reactive_ops.overrides
  ~reactive_ops.label
  ~reactive_ops.meta
  ~reactive_ops.generation
```
