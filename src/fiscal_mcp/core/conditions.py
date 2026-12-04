"""Bounded evaluation of the mapping conditions, in place of Odoo domains and safe_eval.

Domains: a list of (path, operator, value) joined with AND; operators =, !=, in, not in.
Expressions: names, attribute access over dicts, comparisons, and/or/not, bool() and
literals. Anything else is refused, so a mapping cannot run code.
"""

import ast
from typing import Any

DOMAIN_OPERATORS = {
    "=": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "in": lambda a, b: a in b,
    "not in": lambda a, b: a not in b,
}

COMPARE_OPERATORS = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: lambda a, b: a is b,
    ast.IsNot: lambda a, b: a is not b,
}


class ConditionError(ValueError):
    """A condition uses something the evaluator does not allow."""


def _get(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name)
    return None


def _read(source: Any, path: str) -> Any:
    for part in path.split("."):
        source = _get(source, part)
        if source is None:
            return None
    return source


def matches_domain(source: dict[str, Any], domain: str) -> bool:
    try:
        terms = ast.literal_eval(domain)
    except (ValueError, SyntaxError) as error:
        raise ConditionError(f"Invalid domain {domain!r}") from error
    for term in terms:
        if not (isinstance(term, (list, tuple)) and len(term) == 3):
            raise ConditionError(f"Only (path, operator, value) terms are supported: {domain!r}")
        path, operator, expected = term
        if operator not in DOMAIN_OPERATORS:
            raise ConditionError(f"Unsupported domain operator {operator!r}")
        if not DOMAIN_OPERATORS[operator](_read(source, path), expected):
            return False
    return True


def evaluate(expression: str, names: dict[str, Any]) -> Any:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as error:
        raise ConditionError(f"Invalid expression {expression!r}") from error
    return _eval(tree.body, names)


def _eval(node: ast.AST, names: dict[str, Any]) -> Any:
    match node:
        case ast.Constant(value=value):
            return value
        case ast.Name(id=name):
            if name not in names:
                raise ConditionError(f"Unknown name {name!r}")
            return names[name]
        case ast.Attribute(value=value, attr=attr):
            if attr.startswith("_"):
                raise ConditionError(f"Private attributes are not allowed: {attr!r}")
            return _get(_eval(value, names), attr)
        case ast.BoolOp(op=ast.And(), values=values):
            result = True
            for item in values:
                result = _eval(item, names)
                if not result:
                    return result
            return result
        case ast.BoolOp(op=ast.Or(), values=values):
            result = False
            for item in values:
                result = _eval(item, names)
                if result:
                    return result
            return result
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            return not _eval(operand, names)
        case ast.Compare(left=left, ops=ops, comparators=comparators):
            current = _eval(left, names)
            for op, right_node in zip(ops, comparators, strict=True):
                right = _eval(right_node, names)
                compare = COMPARE_OPERATORS.get(type(op))
                if compare is None:
                    raise ConditionError(f"Unsupported comparison {type(op).__name__}")
                # an ordering against a missing value is false, as Odoo would see False
                if (current is None or right is None) and type(op) not in (
                    ast.Eq,
                    ast.NotEq,
                    ast.Is,
                    ast.IsNot,
                ):
                    return False
                if not compare(current, right):
                    return False
                current = right
            return True
        case ast.Call(func=ast.Name(id="bool"), args=[arg], keywords=[]):
            return bool(_eval(arg, names))
        case ast.List(elts=elts) | ast.Tuple(elts=elts):
            return [_eval(item, names) for item in elts]
    raise ConditionError(f"Not allowed in a condition: {ast.dump(node)[:80]}")
