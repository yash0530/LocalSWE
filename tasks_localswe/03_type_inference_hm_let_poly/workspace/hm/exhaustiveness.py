"""Pattern-match exhaustiveness and redundancy checker (starter implementation)."""
from __future__ import annotations

from typing import List, Optional, Set

from .ast import PBool, PCtor, PInt, PStr, PTuple, PUnit, PVar, PWild, Pattern
from .types import (
    ADTRegistry,
    NonExhaustiveMatchError,
    RedundantPatternError,
    TBool,
    TCon,
    TInt,
    TString,
    TUnit,
    Type,
)


def is_useful(
    matrix: List[List[Pattern]],
    vector: List[Pattern],
    types: List[Type],
    adts: ADTRegistry,
) -> bool:
    """Check whether vector is useful with respect to matrix."""
    if not matrix:
        return True
    if not vector:
        return False
    for row in matrix:
        if isinstance(row[0], (PWild, PVar)):
            return False
    return True


def find_missing_witness(
    patterns: List[Pattern],
    scrutinee_type: Type,
    adts: ADTRegistry,
) -> Optional[Pattern]:
    if not patterns:
        return PWild()
    if any(isinstance(p, (PWild, PVar)) for p in patterns):
        return None
    if scrutinee_type == TBool:
        seen = {p.value for p in patterns if isinstance(p, PBool)}
        for v in (True, False):
            if v not in seen:
                return PBool(v)
        return None
    if scrutinee_type == TUnit:
        if any(isinstance(p, PUnit) for p in patterns):
            return None
        return PUnit()
    if isinstance(scrutinee_type, TCon) and scrutinee_type not in (TInt, TString):
        adt = adts.lookup_type(scrutinee_type.name)
        if adt is not None:
            seen_ctors: Set[str] = {p.name for p in patterns if isinstance(p, PCtor)}
            for cname, arg_ts in adt.ctors.items():
                if cname not in seen_ctors:
                    return PCtor(cname, tuple(PWild() for _ in arg_ts))
            return None
    return PWild()


def find_redundant_indices(
    patterns: List[Pattern],
    scrutinee_type: Type,
    adts: ADTRegistry,
) -> List[int]:
    redundant: List[int] = []
    seen_wild = False
    for idx, p in enumerate(patterns):
        if seen_wild:
            redundant.append(idx)
        elif isinstance(p, (PWild, PVar)):
            seen_wild = True
    return redundant


def check_match(
    scrutinee_type: Type,
    patterns: List[Pattern],
    adts: ADTRegistry,
) -> None:
    redundant = find_redundant_indices(patterns, scrutinee_type, adts)
    if redundant:
        raise RedundantPatternError(f"Redundant pattern at arm {redundant[0]}", arm_index=redundant[0])
    witness = find_missing_witness(patterns, scrutinee_type, adts)
    if witness is not None:
        raise NonExhaustiveMatchError("Non-exhaustive pattern match", witness=witness)
