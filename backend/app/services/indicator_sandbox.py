"""Interpreter for the supported Python indicator subset. Model source is never executed by Python."""
from __future__ import annotations

import ast
import math
import operator


FIELDS = {"open", "high", "low", "close", "volume", "hl2", "hlc3"}
CALLS = {
    "ta.sma": 2, "ta.ema": 2, "ta.wma": 2, "ta.rsi": 2, "ta.macd": 4,
    "ta.stoch": 6, "ta.atr": 4, "ta.bollinger_bands": 3, "ta.stdev": 2,
    "ta.highest": 2, "ta.lowest": 2, "ta.crossover": 2, "ta.crossunder": 2,
    "ta.vwap": 4, "ta.lag": 2, "ta.where": 3, "np.abs": 1, "np.minimum": 2, "np.maximum": 2,
}
IMPORTS = {("numpy", "np"), ("ta", None)}
BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
           ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
RESERVED = {"bars", "params", "ta", "np", "calculate"}


class SandboxError(ValueError):
    pass


def _targets(target: ast.expr) -> list[str]:
    nodes = target.elts if isinstance(target, ast.Tuple) else [target]
    if not 1 <= len(nodes) <= 3 or any(not isinstance(node, ast.Name) for node in nodes):
        raise SandboxError("Only names and simple tuple unpacking can be assigned")
    names = [node.id for node in nodes]
    if len(set(names)) != len(names) or any(name.startswith("_") or name in RESERVED for name in names):
        raise SandboxError("Reserved or duplicate variable name")
    return names


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return f"{node.func.value.id}.{node.func.attr}"
    return ""


def _key(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def validate_program(code: str, parameters: set[str], outputs: set[str], *, legacy_imports: bool = False) -> tuple[ast.FunctionDef, bool]:
    if len(code) > 6000:
        raise SandboxError("Indicator source is too long")
    try:
        tree = ast.parse(code)
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise SandboxError("Invalid indicator Python syntax") from exc
    if sum(1 for _ in ast.walk(tree)) > 420 or not tree.body:
        raise SandboxError("Indicator program is too large or empty")
    for statement in tree.body[:-1]:
        if not legacy_imports or not isinstance(statement, ast.Import) or any(
            (alias.name, alias.asname) not in IMPORTS for alias in statement.names
        ):
            raise SandboxError("Imports and top-level statements are not allowed")
    function = tree.body[-1]
    if not isinstance(function, ast.FunctionDef) or function.name != "calculate" or function.decorator_list \
            or function.returns or getattr(function, "type_params", ()):
        raise SandboxError("Expected one def calculate(bars, params)")
    args = function.args
    if [arg.arg for arg in args.args] != ["bars", "params"] or any(arg.annotation for arg in args.args) \
            or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or args.defaults:
        raise SandboxError("Expected calculate(bars, params) without annotations or defaults")
    if not 1 <= len(function.body) <= 26:
        raise SandboxError("Use at most 25 statements and a final return")
    names: set[str] = set()
    reads_volume = False

    def expression(node: ast.expr):
        nonlocal reads_volume
        if isinstance(node, ast.Constant) and type(node.value) in (int, float, bool):
            if abs(node.value) <= 1e9:
                return
        elif isinstance(node, ast.Name) and node.id in names:
            return
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            key = _key(node.slice)
            if node.value.id == "bars" and key in FIELDS:
                reads_volume |= key == "volume"
                return
            if node.value.id == "params" and key in parameters:
                return
        elif isinstance(node, ast.BinOp) and type(node.op) in {*BINARY, ast.BitAnd, ast.BitOr}:
            expression(node.left)
            expression(node.right)
            return
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Invert)):
            expression(node.operand)
            return
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in COMPARE:
            expression(node.left)
            expression(node.comparators[0])
            return
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name not in CALLS:
                raise SandboxError(f"Unsupported function {name or '(expression)'} on line {node.lineno}")
            if len(node.args) != CALLS[name] or node.keywords:
                raise SandboxError(f"{name} requires {CALLS[name]} positional arguments on line {node.lineno}")
            reads_volume |= name == "ta.vwap"
            for argument in node.args:
                expression(argument)
            return
        elif isinstance(node, ast.Tuple) and 2 <= len(node.elts) <= 3:
            for element in node.elts:
                expression(element)
            return
        raise SandboxError(f"Unsupported Python expression: {type(node).__name__} (line {node.lineno})")

    for statement in function.body[:-1]:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            raise SandboxError("Only local assignments are allowed before the return")
        expression(statement.value)
        names.update(_targets(statement.targets[0]))
    final = function.body[-1]
    if not isinstance(final, ast.Return) or not isinstance(final.value, ast.Dict):
        raise SandboxError("Return a dictionary of the declared plot and signal IDs")
    keys = [_key(key) for key in final.value.keys]
    if len(keys) != len(set(keys)) or set(keys) != outputs:
        raise SandboxError("Returned IDs must exactly match declared plots and strategy signals")
    for value in final.value.values:
        expression(value)
    return function, reads_volume


def evaluate(code: str, rows: dict, params: dict, outputs: dict[str, str], sessions: list[int] | None) -> dict:
    import numpy as np
    from app.services import ta

    # Older saved scripts may include inert declarations. Only the function body is interpreted.
    body, _ = validate_program(code, set(params), set(outputs), legacy_imports=True)
    bars = {key: ta.series(value) for key, value in rows.items()}
    size = len(bars["close"])
    bars["hl2"] = (bars["high"] + bars["low"]) / 2
    bars["hlc3"] = (bars["high"] + bars["low"] + bars["close"]) / 3
    variables = {}

    def numeric(value):
        if isinstance(value, tuple):
            raise SandboxError("Unpack a tuple before using it in a numeric expression")
        return np.asarray(value, dtype=float)

    def period(value):
        if not isinstance(value, (int, float, np.number)) or isinstance(value, (bool, np.bool_)) \
                or not math.isfinite(value) or int(value) != value or not 1 <= value <= 500:
            raise SandboxError("Operator periods must be scalar integers from 1 to 500")
        return int(value)

    def vector(value):
        array = numeric(value)
        if array.ndim == 0:
            return np.full(size, array.item())
        if array.shape != (size,):
            raise SandboxError("Series must match the input bars")
        return array

    def boolean(value):
        values = numeric(value)
        if np.any(np.isfinite(values) & (values != 0) & (values != 1)):
            raise SandboxError("Signals must contain booleans or missing values")
        return values

    def lag(value, steps):
        count = min(period(steps), size)
        return np.r_[np.full(count, np.nan), vector(value)[:size - count]]

    def deviation(value):
        if not isinstance(value, (int, float, np.number)) or not 0 <= value <= 100:
            raise SandboxError("Band multiplier must be a scalar from 0 to 100")
        return value

    def where(condition, yes, no):
        condition = boolean(condition)
        return np.where(np.isfinite(condition), np.where(condition == 1, numeric(yes), numeric(no)), np.nan)

    functions = {
        **{f"ta.{name}": lambda value, length, name=name: getattr(ta, name)(vector(value), period(length))
           for name in ("sma", "ema", "wma", "rsi", "stdev", "highest", "lowest")},
        "ta.macd": lambda value, fast, slow, signal: ta.macd(vector(value), period(fast), period(slow), period(signal)),
        "ta.stoch": lambda h, l, c, k, d, s: ta.stoch(vector(h), vector(l), vector(c), period(k), period(d), period(s)),
        "ta.atr": lambda h, l, c, length: ta.atr(vector(h), vector(l), vector(c), period(length)),
        "ta.bollinger_bands": lambda data, length, mult: ta.bollinger_bands(vector(data), period(length), deviation(mult)),
        "ta.crossover": lambda a, b: ta.crossover(vector(a), vector(b)),
        "ta.crossunder": lambda a, b: ta.crossunder(vector(a), vector(b)),
        "ta.vwap": lambda h, l, c, v: ta.vwap(vector(h), vector(l), vector(c), vector(v), sessions),
        "ta.lag": lag, "ta.where": where,
        "np.abs": lambda a: np.abs(numeric(a)),
        "np.minimum": lambda a, b: np.minimum(numeric(a), numeric(b)),
        "np.maximum": lambda a, b: np.maximum(numeric(a), numeric(b)),
    }

    def run(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return variables[node.id]
        if isinstance(node, ast.Subscript):
            key = _key(node.slice)
            if node.value.id == "bars":
                return bars[key]
            value = params[key]
            return bars[value] if isinstance(value, str) else value
        if isinstance(node, ast.Tuple):
            elements = tuple(run(element) for element in node.elts)
            if any(isinstance(element, tuple) for element in elements):
                raise SandboxError("Nested tuples are not supported")
            return elements
        if isinstance(node, ast.Call):
            return functions[_call_name(node)](*(run(arg) for arg in node.args))
        if isinstance(node, ast.BinOp):
            left, right = run(node.left), run(node.right)
            if isinstance(node.op, (ast.BitAnd, ast.BitOr)):
                left, right = boolean(left), boolean(right)
                operation = np.logical_and if isinstance(node.op, ast.BitAnd) else np.logical_or
                return np.where(np.isfinite(left) & np.isfinite(right), operation(left, right), np.nan)
            return BINARY[type(node.op)](numeric(left), numeric(right))
        if isinstance(node, ast.Compare):
            left, right = numeric(run(node.left)), numeric(run(node.comparators[0]))
            return np.where(np.isfinite(left) & np.isfinite(right), COMPARE[type(node.ops[0])](left, right), np.nan)
        if isinstance(node, ast.UnaryOp):
            value = run(node.operand)
            if isinstance(node.op, ast.Invert):
                signal = boolean(value)
                return np.where(np.isfinite(signal), signal == 0, np.nan)
            return -numeric(value) if isinstance(node.op, ast.USub) else numeric(value)
        raise SandboxError("Unexpected interpreter expression")

    def encode(value, kind):
        if kind == "band":
            if not isinstance(value, tuple) or len(value) != 2:
                raise SandboxError("Band output must be a tuple (upper, lower)")
            return [encode(side, "line") for side in value]
        values = vector(value)
        if kind == "marker":
            values = boolean(values)
        return [float(item) if np.isfinite(item) else None for item in values]

    with np.errstate(all="ignore"):
        for statement in body.body[:-1]:
            names = _targets(statement.targets[0])
            value = run(statement.value)
            if len(names) == 1 and isinstance(statement.targets[0], ast.Name):
                variables[names[0]] = value
            elif isinstance(value, tuple) and len(value) == len(names):
                variables.update(zip(names, value))
            else:
                raise SandboxError("Tuple assignment does not match the operator result")
        final = body.body[-1].value
        return {_key(key): encode(run(value), outputs[_key(key)])
                for key, value in zip(final.keys, final.values)}
