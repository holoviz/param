# Releases

## Version 2.7.0

Date: Unreleased

### 🚀 Features

- Add safe, dict-native serialization with `.param.to_dict()` and `.param.from_dict()`, `serializable` and `secret` Parameter attributes, and a Draft 2020-12 JSON Schema document from `.param.schema(properties_only=False)` ([#1282](https://github.com/holoviz/param/pull/1282))

### 🔧 Compatibility

- JSON serialization (`serialize_parameters`, `deserialize_parameters`, `serialize_value`, `deserialize_value`) now runs through the same conversion as `to_dict(safe=False)`. Its wire format is unchanged, except that the auto-generated instance `name` is no longer written; an explicitly set name still round-trips unless it has the auto-generated `<Class>NNNNN` form. `deserialize_parameters` now constructs nested `Parameterized` values instead of returning raw dicts, validates `Path`/`Filename`/`Foldername` values (previously returned unchecked) and raises `ValidationError` instead of `KeyError` for unknown keys. Nested instances that cannot be read back as the same class (subclasses, a `class_` with several Parameterized classes or with `dict`, `class_=Parameterized`) raise `UnserializableException`. JSON deserialization validates every field and raises one `param.ValidationError` (a `ValueError`) listing all invalid fields, and returns nothing unless every field is valid ([#1282](https://github.com/holoviz/param/pull/1282))
- `.param.schema()` still returns a mapping of parameter names to schemas by default, and `Parameter.schema()` a single parameter's schema, but each schema now follows Draft 2020-12: only standard JSON Schema `type` names, `default`, `pattern`, `items` for tuples and ranges, nested `properties` for Parameterized classes (in `$defs` when a class is recursive or used more than once), and `writeOnly` for secrets. Pass `properties_only=False` to `.param.schema()` for the full JSON Schema document. With `safe=True`, Parameter types outside the safe allowlist (for example `Array`, `DataFrame`, `Path`, `Bytes`, `Callable` or custom Parameter subclasses) raise `UnsafeserializableException`. The `JSONSerialization.<type>_schema` hooks and `param.serializer.JSONNullable` were removed; `JSONSerialization.param_schema()` returns the new per-parameter schema ([#1282](https://github.com/holoviz/param/pull/1282))

## Version 2.6.0

Date: Unreleased

Param 2.6.0 lets you change what a reactive expression computes without rebuilding the expressions and callbacks that use it. Use `.rx.dependencies` to see which parameters drive the expression and `.rx.on_redefine()` to find out when the definition changes. Large reactive graphs need fewer watchers, and reading a long chain of expressions now takes time proportional to its length. This release also changes [when watchers run and which updates a thread can defer](upgrade_guide.md#version-2-6).

Many thanks to our new contributors @akzarma, @hackandtoss, @majidaldo and @qwe891951-cloud, as well as to @hoxbro, @MarcSkovMadsen and @philippjfr for their contributions to this release.

### 🚀 Features

- Add `.rx.redefine()` to replace an expression's inputs or wrap its current definition, and `.rx.on_redefine()` to report changes even when the value stays the same ([#1276](https://github.com/holoviz/param/pull/1276), [#1300](https://github.com/holoviz/param/pull/1300))
- Expose the parameters that notify an expression as `.rx.dependencies` ([#1283](https://github.com/holoviz/param/pull/1283))
- Add `param.parameterized.resolve_ref(ref, flat=False)` to inspect direct inputs and `param.parameterized.watch_ref()` to watch them without evaluating the reference ([#1297](https://github.com/holoviz/param/pull/1297), [#1300](https://github.com/holoviz/param/pull/1300))

### ⚡ Enhancements

- Subscribe `rx` expressions only to their direct inputs and avoid repeated work when resolving long chains or branches that share inputs ([#1280](https://github.com/holoviz/param/pull/1280), [#1297](https://github.com/holoviz/param/pull/1297), [#1295](https://github.com/holoviz/param/pull/1295))
- Register watchers on a single parameter in linear time ([#1304](https://github.com/holoviz/param/pull/1304))
- Speed up `Parameter` construction and attribute reads by using Python slots directly, including for the numeric constraints of `Number`, `Integer` and `Range` ([#1287](https://github.com/holoviz/param/pull/1287), [#1312](https://github.com/holoviz/param/pull/1312), [#1313](https://github.com/holoviz/param/pull/1313))
- Reuse normalized paths on repeated reads of `Path`, `Filename` and `Foldername` while still checking the filesystem ([#890](https://github.com/holoviz/param/pull/890))

### 🐛 Bug Fixes

- When `param.reactive.lazy_default` is `True`, defer calling `f` in `param.bind(f, x).rx()` until the expression's value is read ([#1272](https://github.com/holoviz/param/pull/1272))
- Make `@param.depends(..., watch=True)` respond to changes in reactive expressions and bound functions on both functions and methods. A bound function can be the sole positional dependency or a keyword dependency ([#1281](https://github.com/holoviz/param/pull/1281), [#1306](https://github.com/holoviz/param/pull/1306))
- Honor `queued` and `precedence` in `.rx.watch()` on expressions, parameters and bound functions ([#1306](https://github.com/holoviz/param/pull/1306))
- Skip value notifications when a batched redefinition leaves the value unchanged, and support unhashable parameters in derived expressions ([#1306](https://github.com/holoviz/param/pull/1306))
- Make `.rx.dispose(cascade=False)` detach the expression from its inputs so you can dispose of them later ([#1295](https://github.com/holoviz/param/pull/1295))
- Keep dependency lookups current when a subobject is replaced, and pass the resolved values of expressions to functions decorated with `@param.depends` ([#1293](https://github.com/holoviz/param/pull/1293))
- Prevent a slow reference update from overwriting a newer assignment. Replacing one binding no longer interrupts updates to another ([#1302](https://github.com/holoviz/param/pull/1302))
- Update references in dependency order so a bound function that depends on both a parameter and an expression derived from it runs once per batched change ([#1302](https://github.com/holoviz/param/pull/1302), [#1305](https://github.com/holoviz/param/pull/1305))
- Reduce stack use so long chains of synchronous watchers and references that worked in Param 2.5 don't hit the recursion limit sooner ([#1306](https://github.com/holoviz/param/pull/1306))
- Keep concurrent watcher registrations and reference changes from dropping subscriptions ([#1268](https://github.com/holoviz/param/pull/1268))
- Prevent concurrent changes to class defaults from skipping a `default_factory`, and give threads looking up `obj.param.x` the same `Parameter` instance ([#1267](https://github.com/holoviz/param/pull/1267))
- Keep subclasses with the same name selectable in `ClassSelector.get_range()` by qualifying duplicate names ([#1275](https://github.com/holoviz/param/pull/1275))
- Let `Selector` and `ListSelector` match choices by identity when equality has no single truth value, and avoid broadcasting large NumPy arrays during membership checks ([#1296](https://github.com/holoviz/param/pull/1296), [#1301](https://github.com/holoviz/param/pull/1301), [#1305](https://github.com/holoviz/param/pull/1305), [#1310](https://github.com/holoviz/param/pull/1310))
- Let `rx(bind(...))` pick up a new value from one input when another input's `Skip` (for example from `param.collect`) left it unchanged ([#1314](https://github.com/holoviz/param/pull/1314))
- Include the missing accessor's name in the `KeyError` from `unregister_display_accessor()` ([#1278](https://github.com/holoviz/param/pull/1278))

### 🔧 Compatibility

- When a `param.batch()` block exits, Param now updates parameters that follow references (`allow_refs=True`) before running other watchers. A write from one watcher can reach a pending watcher in the same call as the original changes ([#1277](https://github.com/holoviz/param/pull/1277), [#1301](https://github.com/holoviz/param/pull/1301))
- Track changes separately for each watcher in `param.batch()`. By default, a watcher only sees a change followed by a revert if it ran between the two writes ([#1301](https://github.com/holoviz/param/pull/1301), [#1305](https://github.com/holoviz/param/pull/1305))
- Keep batching, discarded events, triggers, reference synchronization and shared defaults local to the thread that entered the context ([#1269](https://github.com/holoviz/param/pull/1269), [#1270](https://github.com/holoviz/param/pull/1270), [#1271](https://github.com/holoviz/param/pull/1271))
- Limit `param.edit_constant(obj)` to `obj` in the thread and asyncio task that entered the block. It no longer changes `constant` metadata or notifies watchers of that metadata ([#1266](https://github.com/holoviz/param/pull/1266))
- Use ordinary assignment for custom `Parameter` slots. Writing `param.Undefined` with `object.__setattr__` now leaves it visible until the parameter is bound to a class ([#1287](https://github.com/holoviz/param/pull/1287))

### 📚 Documentation

- Compare Param's runtime validation with type annotations, runtime type checkers and Pydantic ([#1050](https://github.com/holoviz/param/pull/1050))
- Show how to inspect and watch the direct inputs of a reference ([#1297](https://github.com/holoviz/param/pull/1297))

### 🧹 Maintenance

- Run CI with `pixi.lock` and use Renovate to update locked dependencies, GitHub Actions and pre-commit hooks ([#1257](https://github.com/holoviz/param/pull/1257), [#1259](https://github.com/holoviz/param/pull/1259), [#1262](https://github.com/holoviz/param/pull/1262), [#1264](https://github.com/holoviz/param/pull/1264), [#1274](https://github.com/holoviz/param/pull/1274), [#1284](https://github.com/holoviz/param/pull/1284))
- Relax the version pin on `ty` and update type annotations ([#1265](https://github.com/holoviz/param/pull/1265))
- Ignore the PyTables warning about pickled metadata in the HDF5 deserialization test ([#1290](https://github.com/holoviz/param/pull/1290))
- Give mypy's assertion checks their own cache so parallel type-check jobs don't collide ([#1311](https://github.com/holoviz/param/pull/1311))

## Version 2.5.0

Date: 2026-11-25

Param 2.5.0 introduces `param.Model`, a `Parameterized` subclass that builds its parameters from plain type annotations, and a new `DataFrameLike` parameter that accepts pandas, Polars, PyArrow and any other dataframe supported by Narwhals. Reactive expressions (`rx`) get a large set of new capabilities for building and inspecting complex, asynchronous pipelines, including opt-in error propagation, input overrides, node-local metadata, graph traversal, explicit disposal and partial results across several async inputs, alongside many async bug fixes. `param.batch()` defers watcher notification across every object touched inside it. The release also speeds up the `Parameter` get/set hot paths, making `Number` reads about 2.4x faster and sets that trigger watchers about 2.2x faster. Python 3.10 is no longer supported.

Many thanks to our new contributors @ghostiee-11, @binggao1230, @syahra712 and @YashAnand69, as well as to @Coderambling, @hoxbro and @philippjfr for their contributions to this release.

### 🚀 Features

- Add `param.Model`, a `Parameterized` subclass that synthesizes Parameters from type annotations, with `param.Field` for explicit parameter configuration ([#1133](https://github.com/holoviz/param/pull/1133))
- Add `DataFrameLike` parameter for cross-backend dataframe inputs via Narwhals ([#1144](https://github.com/holoviz/param/pull/1144))
- Add `param.batch()` to globally defer watcher notification ([#1204](https://github.com/holoviz/param/pull/1204), [#1229](https://github.com/holoviz/param/pull/1229), [#1237](https://github.com/holoviz/param/pull/1237))
- Add `Watcher.remove()` to remove a watcher without going through `.param.unwatch` ([#1205](https://github.com/holoviz/param/pull/1205))
- Add opt-in error propagation to `rx` with `error_mode="propagate"` and `process_failures=True` ([#1185](https://github.com/holoviz/param/pull/1185), [#1193](https://github.com/holoviz/param/pull/1193), [#1212](https://github.com/holoviz/param/pull/1212), [#1213](https://github.com/holoviz/param/pull/1213), [#1223](https://github.com/holoviz/param/pull/1223), [#1224](https://github.com/holoviz/param/pull/1224))
- Add `.rx.awaiting` and `.rx.stale` to report whether an expression is still resolving or out of date ([#1176](https://github.com/holoviz/param/pull/1176), [#1183](https://github.com/holoviz/param/pull/1183), [#1186](https://github.com/holoviz/param/pull/1186), [#1191](https://github.com/holoviz/param/pull/1191))
- Add `.rx.overrides` to temporarily replace the inputs of an `rx` node ([#1190](https://github.com/holoviz/param/pull/1190), [#1208](https://github.com/holoviz/param/pull/1208), [#1222](https://github.com/holoviz/param/pull/1222))
- Add node-local `.rx.meta`, `param.current_node()`, `.rx.inputs()` and `.rx.generation` so operations can attach and read per-node state ([#1181](https://github.com/holoviz/param/pull/1181), [#1198](https://github.com/holoviz/param/pull/1198), [#1215](https://github.com/holoviz/param/pull/1215))
- Add `param.collect()` to combine partial results across several async inputs ([#1199](https://github.com/holoviz/param/pull/1199), [#1206](https://github.com/holoviz/param/pull/1206), [#1248](https://github.com/holoviz/param/pull/1248))
- Add `.rx.upstream()` and `.rx.dependents()` to walk the `rx` graph and make `rx` nodes hashable ([#1200](https://github.com/holoviz/param/pull/1200))
- Add `.rx.dispose()` and `.rx.unwatch()`, make `.rx.watch()` return its watchers and fix a `.rx.resolve()` leak ([#1197](https://github.com/holoviz/param/pull/1197))
- Add `.rx.distinct()` to skip propagation when a recompute leaves the value unchanged ([#1209](https://github.com/holoviz/param/pull/1209))
- Add `param.reactive.lazy_default` to make `rx` expressions lazy unless `lazy=False` is passed ([#1244](https://github.com/holoviz/param/pull/1244))
- Guard registered `rx` accessor names from reassignment and add a `memoize` opt-out ([#1194](https://github.com/holoviz/param/pull/1194))
- Add `Comparator.register()` to add how two objects of a type are compared, ahead of the defaults ([#1252](https://github.com/holoviz/param/pull/1252))

### ⚡ Performance

- Speed up the `Parameter` get/set hot paths, making `Number` reads about 2.4x faster and sets that trigger watchers about 2.2x faster ([#1167](https://github.com/holoviz/param/pull/1167))
- Speed up `rx` attribute access and async checks ([#1238](https://github.com/holoviz/param/pull/1238))
- Compare old and new values once per event instead of once per watcher ([#1234](https://github.com/holoviz/param/pull/1234))
- Lazily evaluate registered `rx` accessors instead of resolving every node at construction ([#1182](https://github.com/holoviz/param/pull/1182))
- Serve class-defined `rx` attributes without resolving the node ([#1230](https://github.com/holoviz/param/pull/1230))
- Only re-run async refs when one of their dependencies changes ([#1233](https://github.com/holoviz/param/pull/1233))

### 🐛 Bug Fixes

- Allow callable (dynamic) values for `Date` and `CalendarDate` ([#1163](https://github.com/holoviz/param/pull/1163))
- Fix duplicated parameter names in `watch` ([#1202](https://github.com/holoviz/param/pull/1202))
- Use a class-level default set after the parameters were looked up ([#1219](https://github.com/holoviz/param/pull/1219))
- Remove ref watchers when a ref parameter is overwritten with a plain value ([#1232](https://github.com/holoviz/param/pull/1232))
- Ensure an `rx` node does not publish its previous value on a second read ([#1188](https://github.com/holoviz/param/pull/1188))
- Ensure async `rx` nodes do not resolve when branched ([#1189](https://github.com/holoviz/param/pull/1189))
- Ensure a sync child of an async `rx` node does not resolve it at construction ([#1196](https://github.com/holoviz/param/pull/1196))
- Settle an `rx` generator operation whose stream ends without yielding ([#1192](https://github.com/holoviz/param/pull/1192))
- Make `.rx.updating()` span an asynchronous wait ([#1195](https://github.com/holoviz/param/pull/1195))
- Stop a skipped reference from discarding a sibling argument's genuine change ([#1210](https://github.com/holoviz/param/pull/1210), [#1251](https://github.com/holoviz/param/pull/1251))
- Notify composed `rx.where` watchers on selected branch changes ([#1211](https://github.com/holoviz/param/pull/1211))
- Skip an async `rx` input whose recompute is started by reading it ([#1217](https://github.com/holoviz/param/pull/1217))
- Make `rx.where` return a reactive expression ([#1220](https://github.com/holoviz/param/pull/1220))
- Notify watchers downstream of an async `rx` node of a landing started upstream ([#1226](https://github.com/holoviz/param/pull/1226))
- Return the value of a `when` expression with an `initial` placeholder after an Event fired, also when nothing read it before the event ([#1240](https://github.com/holoviz/param/pull/1240))
- Keep an async reference following its dependencies after one of its runs is superseded while still awaiting ([#1241](https://github.com/holoviz/param/pull/1241))
- Skip an operation whose previous node, or a node it derives from, is still awaiting an async result instead of computing with the stale value ([#1243](https://github.com/holoviz/param/pull/1243), [#1247](https://github.com/holoviz/param/pull/1247))
- Make lazy `rx` expressions call async and generator functions, answer `hasattr` and other attribute probes, and resolve inside callbacks ([#1245](https://github.com/holoviz/param/pull/1245))

### ⚠️ Deprecations

- Deprecate passing bare zero-argument coroutine and generator functions to `param.rx`; wrap them with `param.bind` instead ([#1227](https://github.com/holoviz/param/pull/1227))

### 🔧 Compatibility

- Drop support for Python 3.10 ([#1207](https://github.com/holoviz/param/pull/1207))
- Compare `nan`, `NaT`, `timedelta`, `pd.Timedelta`, paths and UUIDs equal to an equal value, so setting a parameter to `nan` again, or to an equal path, no longer notifies `onlychanged` watchers ([#1252](https://github.com/holoviz/param/pull/1252))

### 📚 Documentation

- Document `rx.watch` `onlychanged` and how it relates to `distinct` ([#1225](https://github.com/holoviz/param/pull/1225))
- Mention `script_repr_suppress_defaults` in the `script_repr` docstring ([#1162](https://github.com/holoviz/param/pull/1162))
- Set `script_repr_suppress_defaults` to `False` in the serialization example ([#1159](https://github.com/holoviz/param/pull/1159))
- Document what a parameter with an asynchronous reference holds while it is pending, how to check whether it is current and how to get partial results with `collect` ([#1249](https://github.com/holoviz/param/pull/1249))
- Document that a parameter named like a `.param` method, e.g. `objects`, has to be looked up as `obj.param['objects']` ([#1242](https://github.com/holoviz/param/pull/1242))
- Document that long chains of watchers or references can raise `RecursionError` and recommend `param.batch()` for deep dataflow graphs ([#1254](https://github.com/holoviz/param/pull/1254))

### 🧪 Tests & CI

- Pin `nodejs>=20` in the type environment ([#1221](https://github.com/holoviz/param/pull/1221))

### 🧹 Maintenance

- Review, fixes and cleanup for the new `rx` features ([#1203](https://github.com/holoviz/param/pull/1203))
- Fix line endings ([#1187](https://github.com/holoviz/param/pull/1187))
- Fix the type check of the `eager_only` argument passed to Narwhals ([#1246](https://github.com/holoviz/param/pull/1246))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.4.2...v2.5.0)

## Version 2.4.2

Date: 2026-09-03

This patch release fixes a cluster of bugs in async `rx` pipelines (stale value propagation, cancellation leaks, branching, invalidation finalizers, and an unhandled exception in async operations), plus a memory leak on short-lived reactive pipelines, a thread-safety issue in the `Parameter` init cache, and a `List` item_type validation bug rejecting subclasses with a custom metaclass.

Many thanks to @philippjfr, @hoxbro, @maximlt, @s-t-e-v-e-n-k and @Coderambling for their contributions to this release.

### 🐛 Bug Fixes

- Fix memory leak on short-lived reactive pipelines ([#1156](https://github.com/holoviz/param/pull/1156))
- Fix `List` item_type validation rejecting subclasses with a custom metaclass ([#1166](https://github.com/holoviz/param/pull/1166))
- Switch to `os.path.commonpath` to fix `FileSelector` path abbreviation splitting on partial path components ([#1165](https://github.com/holoviz/param/pull/1165))
- Fix thread-unsafe init cache rebuild and unmask errors ([#1171](https://github.com/holoviz/param/pull/1171))
- Stop `rx` from propagating a stale value while an async node is awaiting ([#1173](https://github.com/holoviz/param/pull/1173))
- Fix `rx` invalidation finalizer keeping its own node alive ([#1174](https://github.com/holoviz/param/pull/1174))
- Fix superseded async references escaping cancellation ([#1175](https://github.com/holoviz/param/pull/1175))
- Fix branching off an async `rx` node ([#1178](https://github.com/holoviz/param/pull/1178))
- Fix an unhandled exception in an async `rx` operation ([#1179](https://github.com/holoviz/param/pull/1179))
- Fix `async_executor` leaking an event loop per call and leaking cancellations ([#1180](https://github.com/holoviz/param/pull/1180))

### 📚 Documentation

- A few minor text optimizations in Typing.ipynb ([#1161](https://github.com/holoviz/param/pull/1161))

### 🧪 Tests & CI

- Bump pyrefly compat to 1.1.0 ([#1157](https://github.com/holoviz/param/pull/1157))
- Run type CI in parallel ([#1158](https://github.com/holoviz/param/pull/1158))
- Fix feather serialization tests ([#1168](https://github.com/holoviz/param/pull/1168))
- Ignore python 3.10 for feather test ([#1169](https://github.com/holoviz/param/pull/1169))
- Update CI action versions ([#1170](https://github.com/holoviz/param/pull/1170))
- Ignore gmpy2 on Windows for now ([#1172](https://github.com/holoviz/param/pull/1172))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.4.1...v2.4.2)

## Version 2.4.1

Date: 2026-06-09

This patch release adds a mypy plugin to handle the descriptor `__set__` type narrowing issue, reorders `param.List` overloads to allow default type inference, and fixes the conda build.

Many thanks to @philippjfr and @hoxbro for their contributions to this release.

### 🚀 Features

- Add mypy plugin to handle descriptor `__set__` issue ([#1148](https://github.com/holoviz/param/pull/1148))

### 🐛 Bug Fixes

- Reorder `param.List` overloads to allow default type inference ([#1149](https://github.com/holoviz/param/pull/1149))

### 🏗️ Build

- Fix conda build ([b7bcd74](https://github.com/holoviz/param/commit/b7bcd74))

### 📚 Documentation

- Add instructions about basedpyright to Typing docs ([#1151](https://github.com/holoviz/param/pull/1151))

### 🧹 Maintenance

- Fix spelling mistakes and add typos to pre-commit ([#1152](https://github.com/holoviz/param/pull/1152))
- Bump TY version ([#1150](https://github.com/holoviz/param/pull/1150))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.4.0...v2.4.1)

## Version 2.4.0

Date: 2026-05-21

Param 2.4.0 brings first-class static typing support to the entire Param ecosystem — all major parameter types now carry precise type information that flows through to your IDE and type checker, with types inferred directly from your existing parameter declarations. The release also adds a `lazy` mode to reactive expressions (`rx`) and includes performance optimizations that speed up parameter initialization in large class hierarchies.

Many thanks to @philippjfr, @hoxbro and @camriddell for their contributions to this release.

### 🚀 Features

- Implement descriptor factory typing system by implementing `Parameter` generics (`Parameter[_T]`) and add typed overloads for all major Parameter subclasses and add typing for public APIs ([#1066](https://github.com/holoviz/param/pull/1066), [#1112](https://github.com/holoviz/param/pull/1112), [#1130](https://github.com/holoviz/param/pull/1130), [#1131](https://github.com/holoviz/param/pull/1131), [#1132](https://github.com/holoviz/param/pull/1132), [#1134](https://github.com/holoviz/param/pull/1134), [#1136](https://github.com/holoviz/param/pull/1136), [#1137](https://github.com/holoviz/param/pull/1137), [#1141](https://github.com/holoviz/param/pull/1141))
- Add `py.typed` PEP 561 marker so type checkers automatically recognize Param's inline annotations without requiring separate stubs ([#1066](https://github.com/holoviz/param/pull/1066))
- Add `rx(..., lazy=)` argument ([#1106](https://github.com/holoviz/param/pull/1106))

### ⚡ Performance

- Add caches to speed up `Parameter` initialization ([#1124](https://github.com/holoviz/param/pull/1124))
- Optimize `Parameter` instantiation ([#1122](https://github.com/holoviz/param/pull/1122))
- Implement custom `__copy__` for `Parameter` to speed up instance `Parameter` creation ([#1128](https://github.com/holoviz/param/pull/1128))

### 🐛 Bug Fixes

- Use `re.search` for `param.String` regex check ([#1142](https://github.com/holoviz/param/pull/1142))

### 📚 Documentation

- Add Typing user guide ([#1139](https://github.com/holoviz/param/pull/1139))

### 🧪 Tests & CI

- Add `tests/assert_types.py` with `assert_type()` assertions verified in CI ([#1066](https://github.com/holoviz/param/pull/1066))
- Add CI jobs for `mypy`, `pyright`, `pyrefly`, and `ty` ([#1066](https://github.com/holoviz/param/pull/1066), [#1140](https://github.com/holoviz/param/pull/1140))
- Add `zizmor` for GitHub Actions security scanning ([#1143](https://github.com/holoviz/param/pull/1143))


## Version 2.3.3

Date: 2026-03-31

This patch release fixes an issue where `rx` pipelines with shared provenance would not use a shared cache, resulting in unnecessary re-evaluation of shared inputs.

Fixes:

- Ensure shared `rx` inputs are reused ([#1117](https://github.com/holoviz/param/pull/1117))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.3.2...v2.3.3)

## Version 2.3.2

Date: 2026-02-06

This patch release fixes a regression introduced in `Parameterized` by adding a docstring to its `__init__` method, shadowing user-defined class docstrings displayed in IDEs like VSCode.

Fixes:

- Remove Parameterized `__init__` docstring as it shadows class user docstrings ([#1104](https://github.com/holoviz/param/pull/1104))

Compatibility / Tests:

- Pandas 3 test suite compatibility ([#1107](https://github.com/holoviz/param/pull/1107))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.3.1...v2.3.2)

## Version 2.3.1

Date: 2025-11-25

This patch release fixes a regression introduced in the `param.parameterized.edit_constant` context manager.

Fixes:

- Fix `edit_constant` to prevent class value mutation when not constant

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.3.0...v2.3.1)

## Version 2.3.0

Date: 2025-11-13

This minor release brings a number of new features, enhancements, bug fixes, and documentation improvements. Notably, it introduces the new Parameter attributes `default_factory` and `metadata`, and the `ParameterizedABC` class to declare Parameterized abstract base classes. All the docstrings have been improved thanks to a massive effort from @MarcSkovMadsen. Several deprecated APIs have now been removed, and the minimum supported Python version has been bumped to 3.10. Many thanks to our new contributors @Azaya89, @Coderambling, and @ypsah, as well as to @MarcSkovMadsen, @hoxbro, @maximlt, @philippjfr, and all others for their continued maintenance and development efforts.

Features:

- Add a `default_factory` attribute to the base Parameter ([#1092](https://github.com/holoviz/param/pull/1092))
- Add a `metadata` attribute to the base Parameter ([#1094](https://github.com/holoviz/param/pull/1094))
- Allow declaring Parameterized abstract base classes by inheriting from `ParameterizedABC` => This approach should be favored over `__abstract = True` ([#1031](https://github.com/holoviz/param/pull/1031))
- Add `.rx.set()` method ([#957](https://github.com/holoviz/param/pull/957))

Enhancements:

- Add missing docstrings and enhance existing ones ([#992](https://github.com/holoviz/param/pull/992), [#994](https://github.com/holoviz/param/pull/994), [#997](https://github.com/holoviz/param/pull/997), [#998](https://github.com/holoviz/param/pull/998))
- Better error when calling `len()` on a reactive expression ([#1033](https://github.com/holoviz/param/pull/1033))
- Raise `AttributeError` when attempting to set the `value` attribute of a reactive expression ([#1022](https://github.com/holoviz/param/pull/1022))
- Add an `is_instance` attribute to the `List` Parameter ([#1023](https://github.com/holoviz/param/pull/1023))
- Allow `depends(..., on_init=True)` to be applied to async method ([#1067](https://github.com/holoviz/param/pull/1067))
- Add `concrete` keyword to the `descendents` function => Prefer `concrete(<cls>, descendents=True)` over `concrete_descendents(<cls>)` ([#1027](https://github.com/holoviz/param/pull/1027))

Performance Enhancements:

- Improve import time by lazy importing "slow" modules ([#1037](https://github.com/holoviz/param/pull/1037))
- Only update Parameter signatures when needed ([#1038](https://github.com/holoviz/param/pull/1038))

Bug Fixes:

- Fix calling `descendents` on an `object()` instance ([#1024](https://github.com/holoviz/param/pull/1024))
- Ensure `edit_constant` resets class and instance level parameters ([#1015](https://github.com/holoviz/param/pull/1015))
- Ensure `constant` attribute is inherited ([#1017](https://github.com/holoviz/param/pull/1017))
- Ensure type checkers skip `ParameterizedFunction.__init__` ([#1039](https://github.com/holoviz/param/pull/1039))
- Fix `.values()/get_value_generator()` dealing with Dynamic params and an updated default value ([#1058](https://github.com/holoviz/param/pull/1058))
- Do not remove `nested_refs` when updating another ref ([#1061](https://github.com/holoviz/param/pull/1061))
- Fix error message of `ReactiveESMMetaClass` ([#1064](https://github.com/holoviz/param/pull/1064))
- Fix `reactive_ops.__call__` ([#1069](https://github.com/holoviz/param/pull/1069))
- `unwatch` no longer logs a warning and idempotent behavior clarified ([#1018](https://github.com/holoviz/param/pull/1018))
- Remove bad abstract declaration on `SelectorBase` ([#1086](https://github.com/holoviz/param/pull/1086))
- Do not override refs when parameter is triggered ([#1089](https://github.com/holoviz/param/pull/1089))

Documentation:

- Add a new page that lists deprecated and removed APIs ([#1016](https://github.com/holoviz/param/pull/1016))
- Add a version switcher ([#1079](https://github.com/holoviz/param/pull/1079))
- Small refactor and fixes to the API reference ([#1082](https://github.com/holoviz/param/pull/1082))
- README and landing page updates ([#1095](https://github.com/holoviz/param/pull/1095))
- Various minor fixes and improvements ([#1006](https://github.com/holoviz/param/pull/1006), [#1034](https://github.com/holoviz/param/pull/1034), [#1036](https://github.com/holoviz/param/pull/1036), [#1049](https://github.com/holoviz/param/pull/1049), [#1052](https://github.com/holoviz/param/pull/1052), [#1054](https://github.com/holoviz/param/pull/1054))

Breaking changes:

- Direct removal of the undocumented and broken `print_all_param_defaults` function ([#1029](https://github.com/holoviz/param/pull/1029))
- API removals that emitted a deprecation warning since 2.0.0, all included in the table below ([#1085](https://github.com/holoviz/param/pull/1085))

| Warning | Description |
|-|-|
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | Parameter slots / `List._class`: use instead `item_type` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | Parameter slots / `Number.set_hook`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.produce_value`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.as_unicode`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.is_ordered_dict`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.hashable`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.named_objs`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.normalize_path`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.__init__` module / `param.abbreviate_paths`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.parameterized` module / `param.parameterized.all_equal`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.parameterized` module / `param.parameterized.add_metaclass`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.parameterized` module / `param.parameterized.batch_watch`: use instead `batch_call_watchers` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.parameterized` module / `param.parameterized.recursive_repr`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0` | `param.parameterized` module / `param.parameterized.overridable_property`: no replacement |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.set_default`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param._add_parameter`: use instead `.param.add_parameter` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.params`: use instead `.param.values()` or `.param['param']` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.set_param`: use instead `.param.update` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.get_param_values`: use instead `.param.values().items()` (or `.param.values()` for the common case of `dict(....param.get_param_values())`) |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.params_depended_on`: use instead `.param.method_dependencies` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.defaults`: use instead `{k:v.default for k,v in p.param.objects().items()}` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.print_param_defaults`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.print_param_values`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.message`: use instead `.param.log(param.MESSAGE, ...)` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.verbose`: use instead `.param.log(param.VERBOSE, ...)` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.0.0`, soft-deprecated since `1.12.0` | Parameterized `.param` namespace / `.param.debug`: use instead `.param.log(param.DEBUG, ...)` |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.1.0`, `ParamPendingDeprecationWarning` since `2.0.0` | Instantiating most parameters with positional arguments beyond `default` is deprecated |
| `ParamFutureWarning` since `2.2.0`, `ParamDeprecationWarning` since `2.1.0`, `ParamPendingDeprecationWarning` since `2.0.0` | For `Selector` parameters that accept `objects` as first positional argument, and `ClassSelector` parameters that accept `class_` as first positional argument, passing any argument by position is deprecated. |

Deprecations:

- Deprecate setting a parameter value before full instance initialization ([#1025](https://github.com/holoviz/param/pull/1025))
- Deprecate the keyword `what` of `.param.watch_values()` ([#1073](https://github.com/holoviz/param/pull/1073))
- Deprecate the generic Parameter attribute `pickle_default_value` ([#1019](https://github.com/holoviz/param/pull/1019))
- Deprecate the module `version.py` ([#1002](https://github.com/holoviz/param/pull/1002))
- Deprecate Selector's `compute_default_fn` slot and `compute_default()` method ([#1012](https://github.com/holoviz/param/pull/1012))

Compatibility:

- Drop gmpy support in favor of gmpy2 ([#1026](https://github.com/holoviz/param/pull/1026))
- Ensure support for Python 3.14 ([#1077](https://github.com/holoviz/param/pull/1077))
- Bump the minimum Python version to 3.10 ([#1084](https://github.com/holoviz/param/pull/1084))
- Ensure support for PyPy 3.11 and stop testing PyPy 3.10 ([#1080](https://github.com/holoviz/param/pull/1080))

Internal:

- Introduce `_find_stack_level()` utility to emit warnings with the right stack level ([#1083](https://github.com/holoviz/param/pull/1083))

Infrastructure / Tests:

- Add sysmon for coverage ([#1009](https://github.com/holoviz/param/pull/1009))
- Small updates to the build infrastructure ([#1008](https://github.com/holoviz/param/pull/1008))
- Modify workflow to exclude forks ([#1020](https://github.com/holoviz/param/pull/1020))
- Update pre-commit ([#1078](https://github.com/holoviz/param/pull/1078))
- Make the generator tests more robust ([#1080](https://github.com/holoviz/param/pull/1080), [#1088](https://github.com/holoviz/param/pull/1088))

Governance:

- Add [@maximlt](https://github.com/maximlt) ([#1075](https://github.com/holoviz/param/pull/1075))

Contributor Experience:

- Enhance developer experience with the `setup-dev` command ([#1081](https://github.com/holoviz/param/pull/1081))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.2.1...v2.3.0)

## Version 2.2.1

Date: 2025-06-11

This patch release contains a bug fix for nested references. Thanks to @philippjfr for their contribution.

Bug Fixes:

- Do not remove nested_refs when updating another ref ([#1061](https://github.com/holoviz/param/pull/1061))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.2.0...v2.2.1)

## Version 2.2.0

Date: 2024-12-16

This minor release brings a few enhancements and bugfixes. Importantly, it includes some breaking changes, removing deprecated APIs or raising errors during unsafe operations which would previously only emit warnings. Many thanks to @gandhis1 and @JRRudy1 for their first contributions, and to @hoxbro, @maximlt,and @MarcSkovMadsen for their continued maintenance and development efforts.

Enhancements:

- Annotate `depends` and `accept_arguments` decorators ([#962](https://github.com/holoviz/param/pull/962))
- Stop directly importing numpy and add `gen_types` decorator ([#966](https://github.com/holoviz/param/pull/966))

Bug Fixes:

- Added missing `super().__init_subclass__` call in `_ParameterBase.__init_subclass__` ([#969](https://github.com/holoviz/param/pull/969))
- Remove `_dict_update` ([#980](https://github.com/holoviz/param/pull/980))

Documentation:

- Improve some docstrings and set up `ruff` to validate them ([#977](https://github.com/holoviz/param/pull/977), [#982](https://github.com/holoviz/param/pull/982), and [#983](https://github.com/holoviz/param/pull/983))

Breaking changes / Deprecations:

- Remove `_param_watchers`, raise `RuntimeError` on unsafe ops during init, and failed validation of a parameter default after inheritance ([#973](https://github.com/holoviz/param/pull/973))
- Promote many deprecation warnings to future warnings ([#974](https://github.com/holoviz/param/pull/974))

Compatibility:

- Test Python 3.13 ([#971](https://github.com/holoviz/param/pull/971))
- Drop Python 3.8 support ([#986](https://github.com/holoviz/param/pull/986))

Infrastructure / Tests:

- Replace `hatch` with `pixi` ([#971](https://github.com/holoviz/param/pull/971))
- Fix reactive tests failing intermittently on Windows ([#971](https://github.com/holoviz/param/pull/971), [#967](https://github.com/holoviz/param/pull/967))
- Change linting to `ruff` ([#978](https://github.com/holoviz/param/pull/978))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.1.1...v2.2.0)

## Version 2.1.1

Date: 2024-06-25

This minor release contains bug fixes for reactive expressions and a few minor documentation improvements. Thanks to @jrycw for their first contribution! And to @ahuang11, @maximlt, and @philippjfr for their continued maintenance and development efforts.

Bug fixes:

- Ensure `rx._callback` resolves accessors ([#949](https://github.com/holoviz/param/pull/949))
- Ensure refs can be updated by watcher of the same parameter ([#929](https://github.com/holoviz/param/pull/929))
- Recursively resolve references on args and kwargs passed to a reactive operation ([#944](https://github.com/holoviz/param/pull/944))
- Only override the name of a Parameterized instance on Parameter instantiation when `instantiate=True` ([#938](https://github.com/holoviz/param/pull/938))

Documentation:

- Various minor documentation improvements ([#933](https://github.com/holoviz/param/pull/933), [#935](https://github.com/holoviz/param/pull/935), [#941](https://github.com/holoviz/param/pull/941), [#947](https://github.com/holoviz/param/pull/947))

Maintenance:

- Fix `test_reactive_logic_unary_ops` on Python 3.12 ([#946](https://github.com/holoviz/param/pull/946))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.1.0...v2.1.1)

## Version 2.1.0

Date: 2024-03-22

This minor release focuses on improving reactive expressions and support for asynchronous (and synchronous) generators. Many thanks to @maximlt, @Hoxbro and @philippjfr for their continued maintenance and development efforts.

Enhancements:

- Improvements for synchronous and asynchronous generators ([#908](https://github.com/holoviz/param/pull/908))
- Additions to the .rx namespace including `and_`, `bool`, `map`, `not_`, `or_` and `updating` ([#906](https://github.com/holoviz/param/pull/906))
- Add support for adding asynchronous watcher to `rx` ([#917](https://github.com/holoviz/param/pull/917))
- Make it possible to resolve reactive expressions recursively with `.rx.resolve` ([#918](https://github.com/holoviz/param/pull/918))
- Add support for async and generator functions in `.rx.pipe` ([#924](https://github.com/holoviz/param/pull/924))

Bug fixes:

- Ensure that `.param.update` context manager restore refs ([#915](https://github.com/holoviz/param/pull/915))
- Avoid overeager root invalidation on `rx` leading to unnecessary evaluation ([#919](https://github.com/holoviz/param/pull/919))

Deprecations:

- Passing positional arguments to `Parameter` now raises a `ParamDeprecationWarning` ([#921](https://github.com/holoviz/param/pull/921))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.0.2...v2.1.0)

## Version 2.0.2

Date: 2024-01-17

This patch release fixes a few bugs and introduces a performance enhancement. Many thanks to @alfredocarella for their first contribution, and to the maintainers @maximlt and @philippjfr for contributing to this release.

Optimization:

- Minor optimizations in hot codepaths accessing class parameters ([#893](https://github.com/holoviz/param/pull/893))

Bug fixes:

- Unpack partial callables in `iscoroutinefunction` ([#894](https://github.com/holoviz/param/pull/894))
- Fix building Param with `setuptools-scm<7` ([#903](https://github.com/holoviz/param/pull/903))

Documentation:
- Replace *Google Analytics* with *GoatCounter* ([#895](https://github.com/holoviz/param/pull/895))
- Fix a typo in `Outputs.ipynb` ([#892](https://github.com/holoviz/param/pull/892))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.0.1...v2.0.2)

## Version 2.0.1

Date: 2023-11-08

This minor release fixes a number of bugs, including a regression introduced by the replacement of the build backend (`setuptools` for `hatchling`) which led to the `doc` folder being wrongly packaged. Many thanks to @SultanOrazbayev for their first contribution, to @musicinmybrain for spotting the regression and submitting fixes, and to the maintainers @Hoxbro, @jbednar and @maximlt for contributing to this release.

Bug fixes:

- Do not install `doc` folder in *site-packages* ([#878](https://github.com/holoviz/param/pull/878))
- Drop the `feather-format` test dependency ([#879](https://github.com/holoviz/param/pull/879))
- Add `tables` to the `tests-deser` extra ([#880](https://github.com/holoviz/param/pull/880))
- Fix `_state_push` and `_state_pop` ([#884](https://github.com/holoviz/param/pull/884))
- `version.py`: new process should not create a window on Windows ([#882](https://github.com/holoviz/param/pull/882), [#886](https://github.com/holoviz/param/pull/886))
- Don't import `setuptools_scm` if the `.git` folder doesn't exist ([#885](https://github.com/holoviz/param/pull/885))

Documentation:

- Add migration guide to Param 2.0 ([#883](https://github.com/holoviz/param/pull/883))
- Update Parameter API reference ([#881](https://github.com/holoviz/param/pull/881))

[*Full Changelog*](https://github.com/holoviz/param/compare/v2.0.0...v2.0.1)

## Version 2.0.0

Date: 2023-10-24

20 years after its creation, Param has reached version 2.0! Can you guess when Param 3.0 will be released?

Param 2.0 is a major new release available for Python 3.8 and above, significantly streamlining, simplifying, and improving the Param API. Many long-supported but also long-obsolete functions, methods, and usages will now warn loudly so that you can make sure your code is only using the fully supported and safe current approaches. Because upgrading to Param 2 is likely to reveal compatibility issues with older codebases, new releases in the 1.x series are expected to continue for some time, focused on compatibility with the ecosystem rather than adding new features. Thus you can keep using Param 1.x with your older code, but Param 2 is the future!

We would like to thank @minimav for their first contribution, and @droumis, @Hoxbro, @jbednar, @maximlt, @philippjfr and @sdrobert for their contributions. We would also like to thank @ceball, who made the first plans for Param 2.0 quite a few years ago, and we are glad to be delivering on them at last!

### Major enhancements and features

- Parameter slot values are now all inherited correctly across a hierarchy of Parameterized classes, making their behavior much clearer and more consistent. Let's say we have class `B` being a subclass of `A`, itself being a subclass of `param.Parameterized`. If `A` defines `x = Number(1, bounds=(0, 10))` and `B` defines `x = Number(2)`, `B.param['x'].bounds` is now going to be inherited from `A` and equal to `(0, 10)` as you would expect. Parameterized classes have always supported inheritance, but the previous mechanism was based on using `None` to indicate which values should be inherited, which was highly problematic because `None` was also a valid value for many slots. All Parameter slot signatures now default to the new `Undefined` sentinel, finally allowing `None` to be inherited where appropriate. ([#605](https://github.com/holoviz/param/pull/605), [#771](https://github.com/holoviz/param/pull/771), [#791](https://github.com/holoviz/param/pull/791), [#874](https://github.com/holoviz/param/pull/874))
- The `objects` slot of a Selector was previously highly confusing, because it accepted either a dictionary or a list for initialization but then was accessible only as a list, making it difficult to watch or update the objects. There is now a `ListProxy` wrapper around `Selector.objects` (with forward and backward compatibility) to easily update `objects` and watch `objects` updates ([#598](https://github.com/holoviz/param/pull/598), [#825](https://github.com/holoviz/param/pull/825))
- Parameterized classes and instances now have a rich HTML representation that is displayed automatically in a Jupyter/IPython notebook. For a class or instance `p`, just return `p.param` in a notebook cell to see a table of all the Parameters of the class/instance, their state, type, and range, plus the docstring on hover. It is likely we will improve the content and design of this repr based on feedback, so please let us know what you think! ([#425](https://github.com/holoviz/param/pull/425), [#781](https://github.com/holoviz/param/pull/781), [#821](https://github.com/holoviz/param/pull/821), [#831](https://github.com/holoviz/param/pull/831))
- Parameters have all gained the `allow_refs` and `nested_refs` attributes, bringing an exceptionally useful feature that was available in Panel since version 1.2 to Param. Declaring a Parameter with `allow_refs=True` (`False` by default) allows setting this Parameter value with a *reference* to automatically mirror the value of the reference. Supported references include class/instance Parameter objects, functions/methods decorated with `param.depends`, reactive functions and expressions, asynchronous generators and custom objects transformed into a valid reference with a hook registered with `param.parameterized.register_reference_transform`. `nested_refs` indicate whether references should be resolved even when they are nested inside a container ([#843](https://github.com/holoviz/param/pull/843), [#845](https://github.com/holoviz/param/pull/845), [#849](https://github.com/holoviz/param/pull/849), [#865](https://github.com/holoviz/param/pull/865), [#862](https://github.com/holoviz/param/pull/862), [#876](https://github.com/holoviz/param/pull/876))
- Experimental new `rx` reactive expressions: Param is widely used for building web apps in the HoloViz ecosystem, where packages have added various mechanisms for dynamic updates (e.g. `pn.bind` and `pn.depends` in Panel, and `.interactive` in hvPlot). These mechanisms were already built on Param and can be used far more widely than just in those packages, so that functionality has now been generalized, streamlined, and moved into Param. Nearly any Python expression can now be made reactive with `param.rx()`, at which point it will collect and be able to replay any operations (e.g. method calls) performed on them. This reactive programming approach lets you take just about any existing Python workflow and replace attributes with widgets or other reactive values, creating an app with fine-grained user control without having to design callbacks, event handlers, or any other complex logic! `rx` support is still experimental while we get feedback about the API, packaging, and documentation, but it's fully ready to try out and give us suggestions!
([#460](https://github.com/holoviz/param/pull/460), [#842](https://github.com/holoviz/param/pull/842), [#841](https://github.com/holoviz/param/pull/841), [#844](https://github.com/holoviz/param/pull/844), [#846](https://github.com/holoviz/param/pull/846), [#847](https://github.com/holoviz/param/pull/847), [#850](https://github.com/holoviz/param/pull/850), [#851](https://github.com/holoviz/param/pull/851), [#856](https://github.com/holoviz/param/pull/856), [#860](https://github.com/holoviz/param/pull/860), [#854](https://github.com/holoviz/param/pull/854), [#859](https://github.com/holoviz/param/pull/859), [#858](https://github.com/holoviz/param/pull/858), [#873](https://github.com/holoviz/param/pull/873))


### Enhancements

- Parameter slot values that are set to mutable containers (e.g. `Selector(objects=a_list)`) will now be shallow-copied on instantiation, so that the container is no longer confusingly shared between the class and its subclasses and instances ([#826](https://github.com/holoviz/param/pull/826))
- To further clean up the Parameterized namespace (first started in version 1.7.0), the remaining private attributes haven been collected under two private namespaces `_param__private` and `_param__parameters` ([#766](https://github.com/holoviz/param/pull/766), [#790](https://github.com/holoviz/param/pull/790))
- You can now use `.param.update` as a context manager for applying temporary updates ([#779](https://github.com/holoviz/param/pull/779))
- The `name` Parameter has always had special behavior dating to its use in labeling objects in a GUI context, but this behavior is now able to be overridden at the class and instance level ([#740](https://github.com/holoviz/param/pull/740))
- Improved Parameter signatures for static and dynamic code analysis ([#742](https://github.com/holoviz/param/pull/742))
- Removed inferred Parameterized docstring signature and add basic `__signature__` support ([#802](https://github.com/holoviz/param/pull/802))
- For speed, only generate the Parameter docstring in an IPython context ([#774](https://github.com/holoviz/param/pull/774))
- Improve Parameter validation error messages ([#808](https://github.com/holoviz/param/pull/808))
- Support for deserialization of file types into `Array` and `DataFrame` ([#482](https://github.com/holoviz/param/pull/482))
- `Integer` now accepts `numpy.integer` values ([#735](https://github.com/holoviz/param/pull/735))
- `Range` now does stricter validation of the slot values ([#725](https://github.com/holoviz/param/pull/725), [#824](https://github.com/holoviz/param/pull/824))
- `Path` now has `check_exists` attribute, leading it to raise an error if `path` is not found on parameter instantiation ([#800](https://github.com/holoviz/param/pull/800))
- Add top-level `__all__` and move Parameter classes to `parameters.py` ([#853](https://github.com/holoviz/param/pull/853))

### Bug fixes

- Allow type change for `DateRange` and `Date` ([#733](https://github.com/holoviz/param/pull/733))
- Ensure class watchers are not inherited by instance parameter ([#833](https://github.com/holoviz/param/pull/833))
- Fix multi-level indirection in Parameters access ([#840](https://github.com/holoviz/param/pull/840))
- Ensure non-function types are not resolved as empty function declarations ([#753](https://github.com/holoviz/param/pull/753))
- Fix watchers support when the Parameterized instance is falsy ([#769](https://github.com/holoviz/param/pull/769))
- Fix depending on the method of a sub-parameter object ([#765](https://github.com/holoviz/param/pull/765))
- Raise an error on bad non-watched references ([#777](https://github.com/holoviz/param/pull/777))
- Ensure that the root dependency can be resolved, and error otherwise ([#813](https://github.com/holoviz/param/pull/813))
- Fix basic pickling ([#783](https://github.com/holoviz/param/pull/783), [#792](https://github.com/holoviz/param/pull/792))
- Validate that `self` is present in the `__init__` signature of a Parameterized class ([#786](https://github.com/holoviz/param/pull/786))
- No longer force `instantiate` to True when `constant` is True ([#776](https://github.com/holoviz/param/pull/776))
- Instantiate default Parameter values based on all the Parameters available ([#798](https://github.com/holoviz/param/pull/798))
- `Array`: fix `param.pprint` ([#795](https://github.com/holoviz/param/pull/795))
- `Array`: don't hard-code `allow_None` to `True` ([#726](https://github.com/holoviz/param/pull/726))
- `Boolean`: validate the default type ([#722](https://github.com/holoviz/param/pull/722))
- `FileSelector`: made more consistent with `Selector` by defaulting to the first globbed path ([#801](https://github.com/holoviz/param/pull/801))
- `FileSelector`: ensure path separators are consistent on Windows ([#805](https://github.com/holoviz/param/pull/805))
- `Path`: raise a `ValueError` if set to `None` while not allowed ([#799](https://github.com/holoviz/param/pull/799))
- `Selector`: populate `objects` when `check_on_set` is False and `default` is not in `objects` ([#794](https://github.com/holoviz/param/pull/794), [#817](https://github.com/holoviz/param/pull/817))
- `File/MultiFileSelector`: updating `path` updates `objects` ([#814](https://github.com/holoviz/param/pull/814))

### Documentation

- Build the site with `sphinx` directly and refactor the API reference ([#810](https://github.com/holoviz/param/pull/810))
- Update to the latest version of `pydata-sphinx-theme` ([#752](https://github.com/holoviz/param/pull/752))
- Update to Google Analytics 4 ([#758](https://github.com/holoviz/param/pull/758))
- Fix minor errors in the Getting Started ([#787](https://github.com/holoviz/param/pull/787))
- Add OpenCollective sponsor link on the repository page ([#811](https://github.com/holoviz/param/pull/811))

### Infrastructure

- Increase the test suite coverage ([#716](https://github.com/holoviz/param/pull/716), [#717](https://github.com/holoviz/param/pull/717), [#719](https://github.com/holoviz/param/pull/719), [#720](https://github.com/holoviz/param/pull/720), [#739](https://github.com/holoviz/param/pull/739), [#775](https://github.com/holoviz/param/pull/775), [#778](https://github.com/holoviz/param/pull/778))
- Turn warnings into exceptions in the test suite ([#738](https://github.com/holoviz/param/pull/738))
- Add notebook smoke tests ([#750](https://github.com/holoviz/param/pull/750))
- Upgrades to leverage `hatch`, `pyproject.toml` and `pre-commit` ([#749](https://github.com/holoviz/param/pull/749), [#772](https://github.com/holoviz/param/pull/772))
- Add basic benchmark suite using `asv` ([#788](https://github.com/holoviz/param/pull/788))
- Reduce the number of tested Python versions ([#732](https://github.com/holoviz/param/pull/732))
- Run the tests with Python 3.12 ([#863](https://github.com/holoviz/param/pull/863))

### Compatibility

- Drop support for Python 2.7, 3.6, and 3.7 and upgrade the code base accordingly ([#741](https://github.com/holoviz/param/pull/741), [#784](https://github.com/holoviz/param/pull/784))

### Breaking changes

- While it's a major improvement to the definition of Parameters, properly inheriting Parameter slots can result in some Parameter slot values being different in Param 2, because Param 1 was sometimes silently not inheriting slot values.
- User-defined `Parameter` classes should be updated to use `Undefined` as the formal default for any new slots, with the actual default defined on the new `_slot_defaults` dictionary. Otherwise, any new slot will fail to support inheritance, even if it was set to `None`, which would previously support inheritance.
- `Parameterized` methods that were deprecated since Param 1.7.0 have finally been removed. These are now mostly available on the `.param` namespace ([#592](https://github.com/holoviz/param/pull/592))
- No longer supports setting non-Parameter class attributes during initialization, and no longer warns when setting non-Parameter class attributes directly ([#729](https://github.com/holoviz/param/pull/729))
- `instance.param.watchers` no longer returns the transient dict of watchers but instead returns the instance watchers, as the now deprecated `instance._param_watchers` ([#797](https://github.com/holoviz/param/pull/797))
- Removed deprecated `Parameterized.pprint`, `Parameterized._pprint`, `Parameterized.script_repr`, `ParameterizedFunction.script_repr` ([#767](https://github.com/holoviz/param/pull/767))
- Removed `Time.next` method needed only for Python 2, and moved `Parameterized.state_pop` and `Parameterized.state_push` to the `.param` namespace ([#767](https://github.com/holoviz/param/pull/767))
- Some removals were considered harmless and thus implemented immediately without a deprecation period:
  - Removed unused `bounds` slot from `Boolean` and `Event` ([#744](https://github.com/holoviz/param/pull/744), [#755](https://github.com/holoviz/param/pull/755))
  - Removed private Parameter `_internal_name` slot ([#796](https://github.com/holoviz/param/pull/796))

### Deprecations

This section lists functionality that is expected to be removed sometime in the next couple of 2.x releases, so if you use Param 2, please take care of these warnings as soon as you encounter them, and certainly before you upgrade to the next release!

Param 2.0 adds a validation step of the *default* value of a Parameter after the inheritance mechanism has completed if its type has changed (e.g. `x` in class `A` is a `Number` and in class `B(A)` is an `Integer`) or one of its slot values has changed ([#812](https://github.com/holoviz/param/pull/812), [#820](https://github.com/holoviz/param/pull/820), [#857](https://github.com/holoviz/param/pull/857)). We have decided to only emit a warning when this validation fails to make your life easier when upgrading your code from Param 1 to 2, as the validation is performed on class creation which means that any validation error breaks importing your code. You should definitely take care of these warnings, they indicate a Parameter is in an invalid state!

We continue to clean up Param's API ([#734](https://github.com/holoviz/param/pull/734), [#751](https://github.com/holoviz/param/pull/751), [#768](https://github.com/holoviz/param/pull/768), [#797](https://github.com/holoviz/param/pull/797), [#834](https://github.com/holoviz/param/pull/834), [#838](https://github.com/holoviz/param/pull/838)) but have decided to do it in a gentle way, emitting deprecation warnings for a period of time before proceeding with removals. You will find below the complete list of deprecation warnings added in Param 2.0.

- Parameter signature:
  - Instantiating most parameters with positional arguments beyond `default` is deprecated:
    - `String('prefix-test', '^prefix')`: deprecated!
    - `String('prefix-test', regex='^prefix')`: OK
    - `String(default='prefix-test', regex='^prefix')`: OK
  - For `Selector` parameters that accept `objects` as first positional argument, and `ClassSelector` parameters that accept `class_` as first positional argument, passing any argument by position is deprecated:
    - `Selector([1, 2])`: deprecated!
    - `Selector(objects=[1, 2])`: OK
    - `ClassSelector((str, int))`: deprecated!
    - `ClassSelector(class_=(str, int))`: OK
    - It's possible that in the future the signature of these two parameters will be aligned with the other parameters to accept `default` as first and only positional argument, but for now please use an explicit keyword so that your code will be compatible with all versions.
- Parameter slots:
  - `List.class_`: use instead `item_type`.
  - `Number.set_hook`: no replacement
- `param.__init__` module:
  - `param.produce_value`: no replacement
  - `param.as_unicode`: no replacement
  - `param.is_ordered_dict`: no replacement
  - `param.hashable`: no replacement
  - `param.named_objs`: no replacement
  - `param.normalize_path`: no replacement
  - `param.abbreviate_paths`: no replacement
- `param.parameterized` module:
  - `param.parameterized.all_equal`: no replacement
  - `param.parameterized.add_metaclass`: no replacement
  - `param.parameterized.batch_watch`: use instead `batch_call_watchers`
  - `param.parameterized.recursive_repr`: no replacement
  - `param.parameterized.overridable_property`: no replacement
- Parameterized `.param` namespace; many of these methods have been deprecated since version 1.12.0, however, this was just announced in the release notes and we realised many users missed them, sometimes even us included! They now all emit deprecation warnings when executed and are clearly marked as deprecated in the API reference:
  - `.param.set_default`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")`
  - `.param._add_parameter`: use instead `.param.add_parameter`
  - `.param.params`: use instead `.param.values()` or `.param['param']`
  - `.param.set_param`: use instead `.param.update`
  - `.param.get_param_values`: use instead `.param.values().items()` (or `.param.values()` for the common case of `dict(....param.get_param_values())`)
  - `.param.params_depended_on`: use instead `.param.method_dependencies`
  - `.param.defaults`: use instead `{k:v.default for k,v in p.param.objects().items()}`
  - `.param.print_param_defaults`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")`
  - `.param.print_param_values`: use instead `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")`
  - `.param.message`: use instead `.param.log(param.MESSAGE, ...)`
  - `.param.verbose`: use instead `.param.log(param.VERBOSE, ...)`
  - `.param.debug`: use instead `.param.log(param.DEBUG, ...)`
- Running unsafe operations **during Parameterized instance initialization**, instead run these operations after having called `super().__init__(**params)`:
  - `instance.param.objects(instance=True)`
  - `instance.param.trigger("<param_name>")`
  - `instance.param.watch(callback, "<param_name>")`
- Parameterized namespace:
  - `instance._param_watchers` (getter and setter): use instead the property `inst.param.watchers`

[*Full Changelog*](https://github.com/holoviz/param/compare/v1.13.0...v2.0.0)

## Version 1.13.0

Date: 2023-03-14

The `1.13.0` is the last release of Param before the 2.0 release. However, Param 1.13 is meant to receive long-term support; security patches and fixes to critical bugs are planned to be backported to the 1.13.x series.

This release includes a new `Bytes` *Parameter* and a few important bug fixes. This release is also marked by the adoption of a formal project governance, ensuring Param's future as a healthy open-source project. Many thanks to @ovidner and @droumis for their first contributions! And to @maximlt, @Hoxbro, @jlstevens, @philippjfr and @jbednar for their continuing support to fixing and improving Param.

Bug fixes:

* Fix copying when having watchers on e.g. bounds on inherited Parameter types ([#675](https://github.com/holoviz/param/pull/675))
* Allow JSON serialization to work with `json.dumps` ([#655](https://github.com/holoviz/param/pull/655))
* `ListSelector` restricted to `list` type objects ([#531](https://github.com/holoviz/param/pull/531))
* Fix `depends` async wrapper ([#684](https://github.com/holoviz/param/pull/684))
* Allow named colors to be any case ([#711](https://github.com/holoviz/param/pull/711))

New features:

* Add Bytes parameter ([#542](https://github.com/holoviz/param/pull/542))

Documentation:

* Fix param module link ([#682](https://github.com/holoviz/param/pull/682))

Project governance:

* Create initial project governance docs ([#674](https://github.com/holoviz/param/pull/674))

Maintenance:

* Rename `master` branch to `main` ([#672](https://github.com/holoviz/param/pull/672))
* Add more tests ([#710](https://github.com/holoviz/param/pull/710))
* Various CI related fixes ([#680](https://github.com/holoviz/param/pull/680), [#683](https://github.com/holoviz/param/pull/683) and [#709](https://github.com/holoviz/param/pull/709))

## Version 1.12.3

Date: 2022-12-06

The `1.12.3` release adds support for Python 3.11. Many thanks to @musicinmybrain (first contribution!) and @maximlt for contributing to this release.

Enhancements:

* Preserve existing Random seed behavior in Python 3.11 ([#638](https://github.com/holoviz/param/pull/638))
* Add support for Python 3.11 ([#658](https://github.com/holoviz/param/pull/658))

## Version 1.12.2

Date: 2022-06-14

The `1.12.2` release fixes a number of bugs and adds support again for Python 2.7, which was unfortunately no longer supported in the last release. Note however that Param 2.0 will still drop support of Python 2.7 as already announced. Many thanks to @Hoxbro and the maintainers @jbednar, @jlstevens, @maximlt and @philippjfr for contributing to this release.

Bug fixes:

* Match against complete spec name when determining dynamic watchers ([#615](https://github.com/holoviz/param/pull/615))
* Ensure async functionality does not cause python2 syntax errors ([#624](https://github.com/holoviz/param/pull/624))
* Allow (de)serializing `CalendarRange` and `DateRange` `Parameters` ([#625](https://github.com/holoviz/param/pull/625))
* Improve `DateRange` validation ([#627](https://github.com/holoviz/param/pull/627))
* Fix regression in `@param.depends` execution ordering ([#628](https://github.com/holoviz/param/pull/628))
* Ensure `named_objs` does not fail on unhashable objects ([#632](https://github.com/holoviz/param/pull/632))
* Support comparing date-like objects ([#629](https://github.com/holoviz/param/pull/629))
* Fixed `BinaryPower` example in the docs to use the correct name `EvenInteger`([#634](https://github.com/holoviz/param/pull/634))

## Version 1.12.1

The 1.12.1 release fixes a number of bugs related to async callback handling when using `param.depends` and `.param.watch` and a number of documentation and error messages. Many thanks to @HoxBro and the maintainers @jbednar, @jlstevens, @maximlt and @philippjfr for contributing to this release.

Error handling and documentation:

- Fixed description of shared_parameters ([#568](https://github.com/holoviz/param/pull/568))
- Improve the error messages of Date and DateRange ([#579](https://github.com/holoviz/param/pull/579))
- Clarified step error messages and other docs and links ([#604](https://github.com/holoviz/param/pull/604))

Bug fixes:

- Make iscoroutinefunction more robust ([#572](https://github.com/holoviz/param/pull/572))
- Fix for handling misspelled parameter ([#575](https://github.com/holoviz/param/pull/575))
- Handle None serialization for Date, CalendarDate, Tuple, Array, and DataFrame ([#582](https://github.com/holoviz/param/pull/582))
- Support async coroutines in param.depends ([#591](https://github.com/holoviz/param/pull/591))
- Handle async functions in depends with watch=True ([#611](https://github.com/holoviz/param/pull/611))
- Avoid equality check on Watcher ([#612](https://github.com/holoviz/param/pull/612))

Documentation:

- Fix binder ([#564](https://github.com/holoviz/param/pull/564))
- Fixed description of shared_parameters ([#568](https://github.com/holoviz/param/pull/568))

## Version 1.12.0

Version 1.12.0 introduces a complete user manual and website (for the first time since 2003!) along with extensive API improvements gearing up for the 2.0 release (which will be Python3 only).

The pre-2.0 API is still being preserved and no new warnings are added in this release, so the older API can continue to be used with this release, but the next 1.x release is expected to enable warnings for deprecated API. If you have older code using the deprecated Param features below, please update your API calls as described below to be compatible with the 2.0 release when it comes out (or pin to param<2 if you don't need any new Param features). For new users, just use the API documented on the website, and you should be ready to go for either 1.12+ or 2.0+.

Thanks to James A. Bednar for the user guide and 2.0 API support, to Philipp Rudiger for improvements and new capabilities for handling dependencies on subobjects, and to Maxime Liquet and Philipp Rudiger for extensive improvements to the website/docs/package-building/testing.

New features:
- Added future-facing API for certain Parameterized().param methods (see Compatibility below; [#556](https://github.com/holoviz/param/pull/556), [#558](https://github.com/holoviz/param/pull/558), [#559](https://github.com/holoviz/param/pull/559))
- New option `on_init=True` for `@depends` decorator, to run the method in the constructor to ensure initial state is consistent when appropriate ([#540](https://github.com/holoviz/param/pull/540))
- Now resolves subobject dependencies dynamically, allowing dependencies on internal parameters of subobjects to resolve appropriately as those objects are replaced. ([#552](https://github.com/holoviz/param/pull/552))
- Added prettyprinting for numbergen expressions ([#525](https://github.com/holoviz/param/pull/525))
- Improved JSON schema generation ([#458](https://github.com/holoviz/param/pull/458))
- Added more-usable script_repr command, availabie in param namespace, with default values, and showing imports ([#522](https://github.com/holoviz/param/pull/522))
- Added Parameterized.param.pprint(); underlying implementation of script_repr but with defaults suitable for interactive usage rather than generating a .py script. ([#522](https://github.com/holoviz/param/pull/522))
- Watchers can now declare precedence so that events are triggered in the desired order ([#552](https://github.com/holoviz/param/pull/552), [#557](https://github.com/holoviz/param/pull/557))

Bug fixes:
- Fix bug setting attributes in some cases before class is initialized ([#544](https://github.com/holoviz/param/pull/544))
- Ensure None is supported on ListSelector ([#511](https://github.com/holoviz/param/pull/511))
- Switched from deprecated `inspect.getargspec` to the py3 version `inspect.getfullargspec`, which is similar but splits `keyword` args into `varkw` (**) and kw-only args. Falls back to getargspec on Python2. ([#521](https://github.com/holoviz/param/pull/521))

Doc improvements (including complete user guide for the first time!):
- Misc comments/docstrings/docs cleanup ([#507](https://github.com/holoviz/param/pull/507), [#518](https://github.com/holoviz/param/pull/518), [#528](https://github.com/holoviz/param/pull/528), [#553](https://github.com/holoviz/param/pull/553))
- Added comparison with pydantic ([#523](https://github.com/holoviz/param/pull/523))
- Added new user guide sections:
    * Dependencies_and_Watchers user guide ([#536](https://github.com/holoviz/param/pull/536))
    * Dynamic Parameters ([#525](https://github.com/holoviz/param/pull/525))
    * Outputs ([#523](https://github.com/holoviz/param/pull/523))
    * Serialization and Persistence ([#523](https://github.com/holoviz/param/pull/523))

Infrastructure:
- Added testing on Python 3.10 and on Mac OS X and removed slow PyPy/pandas/numpy tests ([#548](https://github.com/holoviz/param/pull/548), [#549](https://github.com/holoviz/param/pull/549), [#526](https://github.com/holoviz/param/pull/526))
- Docs/tests/build infrastructure improvements ([#509](https://github.com/holoviz/param/pull/509), [#521](https://github.com/holoviz/param/pull/521), [#529](https://github.com/holoviz/param/pull/529), [#530](https://github.com/holoviz/param/pull/530), [#537](https://github.com/holoviz/param/pull/537), [#538](https://github.com/holoviz/param/pull/538), [#539](https://github.com/holoviz/param/pull/539), [#547](https://github.com/holoviz/param/pull/547), [#548](https://github.com/holoviz/param/pull/548), [#555](https://github.com/holoviz/param/pull/555))

Compatibility (see [#543](https://github.com/holoviz/param/pull/543) for the complete list):
- Calendardate now accepts date values only ([#517](https://github.com/holoviz/param/pull/517))
- No longer allows modifying name of a Parameter once it is in a Parameterized class, to avoid confusion ([#541](https://github.com/holoviz/param/pull/541))
- Renamed (with old name still accepted for compatibility until 2.0):
    * `.param._add_parameter()`: Now public `.param.add_parameter()`; too useful to keep private! ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.params_depended_on`: Now `.param.method_dependencies` to indicate that it accepts a method name and returns its dependencies ([#559](https://github.com/holoviz/param/pull/559))
    * `.pprint`: Now private `._pprint`; use public `.param.pprint` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `batch_watch`: Now `batch_call_watchers`, to declare that it does not set up watching, it just invokes it. Removed unused operation argument  ([#536](https://github.com/holoviz/param/pull/536))

- Deprecated (but not yet warning unless noted):
    * `.param.debug()`: Use `.param.log(param.DEBUG, ...)` instead ([#556](https://github.com/holoviz/param/pull/556))
    * `.param.verbose()`: Use `.param.log(param.VERBOSE, ...)` instead ([#556](https://github.com/holoviz/param/pull/556))
    * `.param.message()`: Use `.param.log(param.MESSAGE, ...)` instead ([#556](https://github.com/holoviz/param/pull/556))
    * `.param.defaults()`: Use `{k:v.default for k,v in p.param.objects().items()}` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.deprecate()`:  To be repurposed or deleted after 2.0 ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.params()`:  Use `.param.values()` or `.param['param']` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.print_param_defaults()`: Use `for k,v in p.param.objects().items(): print(f"{p.__class__.name}.{k}={repr(v.default)}")` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.print_param_values()`: Use `for k,v in p.param.values().items(): print(f"{p.name}.{k}={v}")` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.set_default()`: Use `p.param.default=` instead ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.set_param()`: Had tricky API; use `.param.update` instead ([#558](https://github.com/holoviz/param/pull/558))
    * `.param.get_param_values()`: Use `.param.values().items()` instead (or `.param.values()` for the common case of `dict(....param.get_param_values())`) ([#559](https://github.com/holoviz/param/pull/559))
    * `.state_pop()`: Will be renamed to `._state_pop` to make private
    * `.state_push()`: Will be renamed to `._state_push` to make private
    * `.initialized`: Will be renamed to `._initialized` to make private
    * Most methods on Parameterized itself have already been deprecated and warning for some time now; see [#543](https://github.com/holoviz/param/pull/543) for the list. Use the corresponding method on the `.param` accessor instead.

- Added:
    * `.param.watchers`: Read-only version of private `_watchers` ([#559](https://github.com/holoviz/param/pull/559))
    * `.param.log()`: Subsumes .debug/verbose/message; all are logging calls. ([#556](https://github.com/holoviz/param/pull/556))
    * `.param.update()`: Dictionary-style updates to parameter values, as a drop-in replacement for `set_param` except for its optional legacy positional-arg syntax ([#558](https://github.com/holoviz/param/pull/558))
    * `.values()`: Dictionary of name:value pairs for parameter values, replacing `get_param_values` but now a dict since python3 preserves order ([#558](https://github.com/holoviz/param/pull/558))
    * `.param.log()`: General-purpose interface to the logging module functionality; replaces .debug, .verbose, .message ([#556](https://github.com/holoviz/param/pull/556))

## Version 1.11.1

(including changes in 1.11.0; 1.11.1 adds only a minor change to fix `param.List(None)`.)

Version 1.11 contains entirely new [documentation](https://param.holoviz.org), plus various enhancements and bugfixess. Thanks to James A. Bednar for the documentation, Philipp Rudiger for the website setup and for many of the other fixes and improvements below, and others as noted below.

Documentation:
- Brand-new website, with getting started, user manual, reference manual, and more! Some user guide sections are still under construction. ([#428](https://github.com/holoviz/param/pull/428),[#464](https://github.com/holoviz/param/pull/464),[#479](https://github.com/holoviz/param/pull/479),[#483](https://github.com/holoviz/param/pull/483),[#501](https://github.com/holoviz/param/pull/501),[#502](https://github.com/holoviz/param/pull/502),[#503](https://github.com/holoviz/param/pull/503),[#504](https://github.com/holoviz/param/pull/504))
- New intro video with examples/Promo.ipynb notebook, thanks to Marc Skov Madsen and Egbert Ammicht ([#488](https://github.com/holoviz/param/pull/488))
- Sort docstring by definition order and precedence, thanks to Andrew Huang ([#445](https://github.com/holoviz/param/pull/445))

Enhancements:
- Allow printing representations for recursively nested Parameterized objects ([#499](https://github.com/holoviz/param/pull/499))
- Allow named colors for param.Color ([#472](https://github.com/holoviz/param/pull/472))
- Allow FileSelector and MultiFileSelector to accept initial values ([#497](https://github.com/holoviz/param/pull/497))
- Add Step slot to Range, thanks to Simon Hansen ([#467](https://github.com/holoviz/param/pull/467))
- Update FileSelector and MultiFileSelector parameters when setting path ([#476](https://github.com/holoviz/param/pull/476))
- Improved error messages ([#475](https://github.com/holoviz/param/pull/475))

Bug Fixes:
- Fix Path to allow folders, as documented but previously not supported ([#495](https://github.com/holoviz/param/pull/495))
- Fix previously unimplemented Parameter._on_set ([#484](https://github.com/holoviz/param/pull/484))
- Fix Python2 IPython output parameter precedence ([#477](https://github.com/holoviz/param/pull/477))
- Fix allow_None for param.Series and param.DataFrame ([#473](https://github.com/holoviz/param/pull/473))
- Fix behavior when both `instantiate` and `constant` are `True` ([#474](https://github.com/holoviz/param/pull/474))
- Fix for versioning when param is inside a separate git-controlled repo (port of fix from autover/pull/67) ([#469](https://github.com/holoviz/param/pull/469))

Compatibility:
- Swapped ObjectSelector and Selector in the inheritance hierarchy, to allow ObjectSelector to be deprecated.  ([#497](https://github.com/holoviz/param/pull/497))
- Now `get_soft_bounds`silently crops softbounds to any hard bounds supplied ; previously soft bounds would be returned even if they were outside the hard bounds ([#498](https://github.com/holoviz/param/pull/498))
- Rename `class_` to `item_type` in List parameter, to avoid clashing semantics with ClassSelector and others with a `class_` slot. `class_` is still accepted as a keyword but is stored in `item_type`. ([#456](https://github.com/holoviz/param/pull/456))

## Version 1.10.1

Minor release for Panel-related bugfixes and minor features, from @philippjfr.

- Fix serialization of Tuple, for use in Panel ([#446](https://github.com/holoviz/param/pull/446))
- Declare asynchronous executor for Panel to use ([#449](https://github.com/holoviz/param/pull/449))
- Switch to GitHub Actions ([#450](https://github.com/holoviz/param/pull/450))

## Version 1.10.0

## Version 1.9.3

- Fixed ClassSelector.get_range when a tuple of types is supplied ([#360](https://github.com/holoviz/param/pull/360))

## Version 1.9.2

- Compatibility with Python 3.8
- Add eager option to watch calls ([#351](https://github.com/holoviz/param/pull/351))
- Add Calendar and CalendarDateRange for real date types ([#348](https://github.com/holoviz/param/pull/348))

## Version 1.9.1

Enhancements:

- Allow param.depends to annotate functions ([#334](https://github.com/holoviz/param/pull/334))
- Add context managers to manage events and edit constant parameters

Bug fixes:

- Ensure that Select constructor does not rely on truthiness ([#337](https://github.com/holoviz/param/pull/337))
- Ensure that param.depends allows mixed Parameter types ([#338](https://github.com/holoviz/param/pull/338))
- Date and DateRange now allow dt.date type ([#341](https://github.com/holoviz/param/pull/341))
- Ensure events aren't dropped in batched mode ([#343](https://github.com/holoviz/param/pull/343))

## Version 1.9.0

Full release with new functionality and some fixes.  New features:

- Added support for instance parameters, allowing parameter metadata to be modified per instance and allowing parameter objects to be passed to Panel objects ([#306](https://github.com/holoviz/param/pull/306))
- Added label slot to Parameter, to allow overriding attribute name for display ([#319](https://github.com/holoviz/param/pull/319))
- Added step slot to Parameter, e.g. to control Panel widget step size ([#326](https://github.com/holoviz/param/pull/326))
- Added keywords_to_params utility for deducing Parameter types and ranges automatically ([#317](https://github.com/holoviz/param/pull/317))
- Added support for multiple outputs from a Parameterized ([#312](https://github.com/holoviz/param/pull/312))
- Added Selector as a more user-friendly version of ObjectSelector, accepting a list of options as a positional argument ([#316](https://github.com/holoviz/param/pull/316))

Changes affecting backwards compatibility:

- Changed from root logger to a param-specific logger; no change to API but will change format of error and warning messages ([#330](https://github.com/holoviz/param/pull/330))
- Old abstract class Selector renamed to SelectorBase; should be no change unless user code added custom classes inherited from Selector without providing a constructor ([#316](https://github.com/holoviz/param/pull/316))

Bugfixes and other improvements:

- Various bugfixes ([#320](https://github.com/holoviz/param/pull/320), [#323](https://github.com/holoviz/param/pull/323), [#327](https://github.com/holoviz/param/pull/327), [#329](https://github.com/holoviz/param/pull/329))
- Other improvements ([#315](https://github.com/holoviz/param/pull/315), [#325](https://github.com/holoviz/param/pull/325))

For more details, you can see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.8.2...v1.9.0).

## Version 1.8.2

Minor release:

- Added output decorator and outputs lookup method ([#299](https://github.com/holoviz/param/pull/299), [#312](https://github.com/holoviz/param/pull/312))

For more details, you can see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.8.2...v1.8.1).

## Version 1.8.1

Minor release:

- Added positional default arguments for nearly all Parameter subclasses (apart from ClassSelector)
- Minor bugfixes for watching callbacks

For more details, you can see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.8.1...v1.8.0).

## Version 1.8.0

Major new feature set: comprehensive support for events, watching, callbacks, and dependencies

- Parameterized methods can now declare `@depends(p,q)` to indicate that they depend on parameters `p` and `q` (defaulting to all parameters)
- Parameterized methods can depend on subobjects with `@depends(p.param,q.param.r)`, where `p.param` indicates dependencies on all parameters of `p` and `q.param.r` indicates a dependency on parameter `r` of `q`.
- Functions and methods can `watch` parameter values, re-running when those values change or when an explicit trigger is issued, and can unwatch them later if needed.
- Multiple events can be batched to trigger callbacks only once for a coordinated set of changes

Other new features:

- Added support in ObjectSelector for selecting lists and dicts ([#268](https://github.com/holoviz/param/pull/268))
- Added pandas DataFrame and Series parameter types ([#285](https://github.com/holoviz/param/pull/285))
- Added support for regular expression validation to String Parameter ([#241](https://github.com/holoviz/param/pull/241), [#245](https://github.com/holoviz/param/pull/245))

For more details, you can see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.8.0...v1.7.0).

## Version 1.7.0

Since the previous release (1.6.1), there should be no changes that affect existing code, only additions:

* A new param namespace object, which in future will allow subclasses of Parameterized to have much cleaner namespaces ([#230](https://github.com/holoviz/param/pull/230)).
* Started testing on python 3.7-dev ([#223](https://github.com/holoviz/param/pull/223)).
* param.version now provides functions to simplify dependants' setup.py/setup.cfg files (see https://github.com/holoviz-dev/autover/pull/49).

Although param should still work on python 3.3, we are no longer testing against it (unsupported by our test environment; [#234](https://github.com/holoviz/param/pull/234)).

For more details, you can see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.6.1...v1.7.0).

## Version 1.6.1

Restores support for the previous versioning system (pre 1.6; see [#225](https://github.com/holoviz/param/pull/225)), and fixes a number of issues with the new versioning system:

* Allow package name to differ from repository name (https://github.com/holoviz-dev/autover/pull/39)
* Allow develop install to work when repository is dirty (https://github.com/holoviz-dev/autover/pull/41)
* Fixed failure to report dirty when commit count is 0 (https://github.com/holoviz-dev/autover/pull/44)

## Version 1.6.0

Notable changes, fixes, and additions since the previous release (1.5.1) are listed below. You can also see a [full list of changes since the previous release](https://github.com/holoviz/param/compare/v1.5.1...v1.6.0).

Changes:
* `param.__version__` is now a string
* `param.version.Version` now supports a tag-based versioning workflow; if using the `Version` class, you will need to update your workflow (see [autover](https://github.com/holoviz-dev/autover) for more details).
* Dropped support for python 2.6 ([#175](https://github.com/holoviz/param/pull/175)).
* No longer attempt to cythonize param during installation via pip ([#166](https://github.com/holoviz/param/pull/166), [#194](https://github.com/holoviz/param/pull/194)).

Fixes:
* Allow `get_param_values()` to work on class ([#162](https://github.com/holoviz/param/pull/162)).
* Fixed incorrect default value for `param.Integer` ([#151](https://github.com/holoviz/param/pull/151)).
* Allow a `String` to be `None` if its default is `None` ([#104](https://github.com/holoviz/param/pull/104)).
* Fixed `ListSelector.compute_default()` ([#212](https://github.com/holoviz/param/pull/212)).
* Fixed checks for `None` in various `Parameter` subclasses ([#208](https://github.com/holoviz/param/pull/208)); fixes problems for subclasses of `Parameterized` that define a custom `__nonzero__` or `__len__`.

Additions:
* Added `DateRange` parameter.

Miscellaneous:
* No longer tested on python 3.2 (unsupported by our test environment; [#218](https://github.com/holoviz/param/pull/218)).

## Version 1.5.1

* Fixed error messages for ClassSelector with tuple of classes
* Added get and contains methods for ParamOverrides

A full list of changes since the previous release is available [here](https://github.com/holoviz/param/compare/v1.5.0...v1.5.1).

## Version 1.5.0

- Added Range, Color, and Date parameters
- Improved ObjectSelector error messages
- Minor bugfixes

A full list of changes since the previous release is available [here](https://github.com/holoviz/param/compare/v1.4.2...v1.5.0).

## Version 1.4.2

- Improved version reporting from version module
- Minor bugfixes

A full list of changes since the previous release is available [here](https://github.com/holoviz/param/compare/v1.4.1...v1.4.2).

## Version 1.4.1

* Selector parameters now respect order of options supplied
* Allowed softbounds to be accessed like an attribute

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.4.0...v1.4.1).

## Version 1.4.0 (2016/07)

* Added support for new [ParamNB](https://github.com/ioam/paramnb) project
* Added new parameter types Action, FileSelector, and ListSelector

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.3.2...v1.4.0).

## Version 1.3.2 (2015/04)

* Added Unicode support for param.String.
* Minor bugfixes.

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.3.1...v1.3.2).

## Version 1.3.1 (2015/03)

* Minor bugfix release to restore pre-1.3.0 script_repr behavior
  (accidentally changed in 1.3.0) and to fix issues with logging.
* Param's logging interface now matches that of Python's logging
  module, making it simpler to use logging (see Python's logging
  module for details). Note therefore that Param's logging methods (a)
  no longer call functions that are passed as arguments (instead,
  Python's logging module does lazy string merges), and (b) no longer
  automatically combine strings passed as arguments (instead, Python's
  logging module supports string formatting).
* Improved set_param() method, now allowing multiple parameters to be
  set easily via keyword arguments (as on initialization).

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.3.0...v1.3.1).

## Version 1.3.0 (2015/03)

* Added 'allow_None' support to all Parameters. Any subclass of
  Parameter that checks types and/or values should be modified to add
  appropriate handling of allow_None.
* Improved pretty printing (script_repr) of Parameterized instances,
  and made available via the pprint method. The script_repr name will
  be removed in a future release.
* Added (reproducible) time-dependent random streams
  (numbergen.TimeAwareRandomState).
* Added label and unit parameters to param.Time class.
* Improved optional IPython extension.

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.2.1...v1.3.0).

## Version 1.2.1 (2014/06)

* Minor bugfix release to fix issues with version when param is
  installed in a foreign git repository
* Made version module optional
* Improved ClassSelector and ParamOverrides

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.2.0...v1.2.1).

## Version 1.2.0 (2014/06)

* Added support for Python 3 (thanks to Marco Elver).
* Dropped support for Python 2.5.
* Added version module.
* Added optional numbergen package.

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.1.0...v1.2.0).

## Version 1.1.0 (2014/05)

* Switched to Python's own logging module.
* Improved support for time when using Dynamic parameters.
* Optional extension for IPython users.

A full list of changes since the previous release is available
[on GitHub](https://github.com/holoviz/param/compare/v1.0.0...v1.1.0).

## Version 1.0.0 (2012/07)

* First standalone release.

## Pre-1.0 (2003)

* Param was originally developed as part of [Topographica](http://ioam.github.io/topographica/), and has been in heavy usage as part of that project since 2003.
