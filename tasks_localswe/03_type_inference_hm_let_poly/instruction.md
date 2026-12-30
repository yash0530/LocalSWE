# Hindley-Milner Type Inference Engine (Algorithm W)

Fix and complete the Hindley-Milner type inference engine and pattern-match exhaustiveness/redundancy checker in `hm/`.

## Repository Layout

- `hm/__init__.py` — public package exports
- `hm/ast.py` — immutable dataclass AST for mini-ML expressions and patterns
- `hm/types.py` — type representation, substitutions, unification, alpha-equivalence, ADT registry, environment, and exception classes
- `hm/infer.py` — Algorithm W type inference with let-polymorphism, syntactic value restriction, `let rec`, mutable references, ADTs, and `match` checking
- `hm/exhaustiveness.py` — Maranget-style pattern matrix usefulness, exhaustiveness, and redundancy checker
- `tests/test_smoke.py` — basic smoke tests (**protected; do not modify**)

## Public API & Semantics

### Types & Environments (`hm/types.py`)
- Primitive types: `TInt`, `TBool`, `TString`, `TUnit` (constants for `TCon("int")`, `TCon("bool")`, `TCon("string")`, `TCon("unit")`).
- Compound types: `TVar(id: int)`, `TCon(name: str, args: tuple[Type, ...] = ())`, `TFun(arg: Type, ret: Type)`, `TRef(elem: Type)`, `TTuple(elems: tuple[Type, ...])`.
- `Scheme(vars: frozenset[int], body: Type)` — polymorphic type scheme.
- `TypeEnv(bindings: dict[str, Scheme])` with `.extend(name, scheme)` and `.lookup(name)`.
- `ADTDef(name: str, type_params: tuple[int, ...], ctors: dict[str, tuple[Type, ...]])` and `ADTRegistry` with `.register(adt_def)`, `.lookup_ctor(name)`, `.lookup_type(name)`.
- Exceptions (all inherit from `HMError`):
  - `TypeInferenceError`
  - `UnificationError` (subclass of `TypeInferenceError`)
  - `OccursCheckError` (subclass of `UnificationError`)
  - `PatternMatchError` (subclass of `TypeInferenceError`)
  - `NonExhaustiveMatchError` (subclass of `PatternMatchError`, with `.witness: Pattern | None`)
  - `RedundantPatternError` (subclass of `PatternMatchError`, with `.arm_index: int`)
- Helpers:
  - `unify(t1: Type, t2: Type) -> dict[int, Type]` (must enforce the occurs check)
  - `apply_subst(subst: dict[int, Type], t: Type) -> Type`
  - `ftv_type(t: Type) -> set[int]`, `ftv_scheme(s: Scheme) -> set[int]`, `ftv_env(env: TypeEnv) -> set[int]`
  - `alpha_equiv(t1: Type, t2: Type) -> bool` — equivalence up to bijective renaming of free type variables
  - `schemes_equiv(s1: Scheme, s2: Scheme) -> bool` — equivalence up to bijective renaming of quantified variables (with free type variables matching identically)
  - `format_type(t: Type) -> str`, `format_scheme(s: Scheme) -> str` (function types formatted with `->`; schemes with used quantified variables prefixed with `forall`).

### Type Inference (`hm/infer.py`)
- `is_non_expansive(expr: Expr) -> bool` — syntactic value test (Wright's value restriction):
  - Non-expansive: literals (`IntLit`, `BoolLit`, `StrLit`, `UnitLit`), `Var`, `Lam`, `Tuple` (iff all elements non-expansive), `Ctor` (iff all args non-expansive), `Let` / `LetRec` (iff both `value` and `body` non-expansive).
  - Expansive: `Ref`, `Deref`, `Assign`, `App`, `If`, `Match`, `Seq`, `BinOp`, `UnOp`, and any compound expression containing an expansive subexpression (outside a `Lam`).
- `infer_expr(expr: Expr, env: TypeEnv | None = None, adts: ADTRegistry | None = None, *, check_exhaustiveness: bool = True, check_redundancy: bool = True) -> Type`
- `infer_scheme(expr: Expr, env: TypeEnv | None = None, adts: ADTRegistry | None = None, *, check_exhaustiveness: bool = True, check_redundancy: bool = True) -> Scheme`
  - Generalizes free type variables not present in `env` **if and only if** `is_non_expansive(expr)`.
- Key rules:
  - **Let-polymorphism**: `Let(name, value, body)` generalizes free type variables of `value`'s type not in the substituted environment if and only if `is_non_expansive(value)`. Expansive bindings remain monomorphic (their type variables stay shared in the environment/substitution).
  - **Mutable references**:
    - `Ref(e)` has type `TRef(T)` where `e: T`.
    - `Deref(e)` requires `e: TRef(T)` and has type `T`.
    - `Assign(r, v)` requires `r: TRef(T)`, `v: T`, and has type `TUnit`.
    - Value restriction must prevent unsound polymorphic references (including through nested expressions, bindings, tuples, constructors, closures, and `let rec`).
  - **Recursive bindings (`LetRec`)**: `name` is bound monomorphically to a fresh type variable while inferring `value` (no polymorphic recursion), unified with `value`'s type (with occurs check), then generalized iff `is_non_expansive(value)`.
  - **Operators**:
    - Arithmetic (`+`, `-`, `*`, `/`): `int -> int -> int`
    - String concatenation (`++`): `string -> string -> string`
    - Ordering (`<`, `<=`, `>`, `>=`): `int -> int -> bool`
    - Equality (`==`, `!=`): polymorphic `a -> a -> bool` (both operands must unify)
    - Logical (`&&`, `||`): `bool -> bool -> bool`
    - Unary `neg`: `int -> int`; unary `not`: `bool -> bool`
  - **Sequencing (`Seq(first, second)`)**: `first` may have any type; `second`'s type is returned.
  - **If (`If(cond, t, e)`)**: `cond` must unify with `bool`; `t` and `e` must unify.
  - **Tuples (`Tuple(elems)`)**: `len(elems) >= 2` (else `TypeInferenceError`).
  - **Constructors (`Ctor(name, args)`)**: instantiate constructor signature from `adts`, check arity, unify argument types, return instantiated ADT type. Unknown constructor or wrong arity raises `TypeInferenceError`.
  - **Match (`Match(scrutinee, arms)`)**:
    - Must have at least 1 arm (else `NonExhaustiveMatchError`).
    - Each arm pattern is type-checked against the scrutinee type; duplicate variable names in a single pattern raise `TypeInferenceError`.
    - Variables bound by a pattern are monomorphic in the arm body (may shadow outer bindings).
    - All arm bodies must unify.
    - After inferring the match (and applying the current substitution to the scrutinee type), run redundancy checking (if `check_redundancy=True`) and exhaustiveness checking (if `check_exhaustiveness=True`).

### Pattern Exhaustiveness & Redundancy (`hm/exhaustiveness.py`)
- `is_useful(matrix: list[list[Pattern]], vector: list[Pattern], types: list[Type], adts: ADTRegistry) -> bool`
- `find_missing_witness(patterns: list[Pattern], scrutinee_type: Type, adts: ADTRegistry) -> Pattern | None`
- `find_redundant_indices(patterns: list[Pattern], scrutinee_type: Type, adts: ADTRegistry) -> list[int]`
- `check_match(scrutinee_type: Type, patterns: list[Pattern], adts: ADTRegistry) -> None`
  - Raises `RedundantPatternError(arm_index=...)` if any arm is unreachable given the preceding arms (checked before exhaustiveness).
  - Raises `NonExhaustiveMatchError(witness=...)` if any value of `scrutinee_type` is unmatched. Uninhabited ADTs (registered with zero constructors) have no missing witness. Missing witnesses use `PWild()` for unconstrained subpatterns.
- Supports nested ADT constructors, tuples, booleans, unit, infinite literal types (`int`, `string`), references, wildcards, and variable patterns.

## Verification

Run the smoke test suite with:

```bash
pytest tests/test_smoke.py
```

The final evaluation runs additional hidden tests covering soundness, polymorphism, value restriction, recursion, occurs checks, ADTs, and pattern-match exhaustiveness/redundancy. Only pure Python >= 3.11 standard library and `pytest` may be used.
