"""Rule-based bug planting for Python source, using the standard `ast` module.

Each mutator finds one kind of realistic bug (based on common fix-commit patterns) on the
target lines and returns it as a full-line replacement, which is the protocol's
language-neutral mutant format.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Callable, Iterator
from dataclasses import dataclass


@dataclass
class Mutant:
    file: str
    start_line: int
    end_line: int
    replacement: str
    pattern: str
    description: str

    def to_dict(self) -> dict:
        return self.__dict__.copy()


_CMP_SWAP: dict[type, type] = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
_BIN_SWAP: dict[type, type] = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.Div,
    ast.Div: ast.Mult,
    ast.FloorDiv: ast.Mult,
    ast.Mod: ast.FloorDiv,
}
_WRITE_VERBS = (
    "save", "delete", "remove", "insert", "update", "write", "commit", "send",
    "add", "append", "put", "post", "publish", "charge", "refund", "notify", "log_audit",
)


class _Source:
    def __init__(self, path: str, text: str) -> None:
        self.path = path
        self.text = text
        self.lines = text.splitlines(keepends=True)
        if self.lines and not self.lines[-1].endswith("\n"):
            self.lines[-1] += "\n"

    def segment(self, node: ast.AST) -> str:
        return ast.get_source_segment(self.text, node) or ""

    def replace_node(self, node: ast.AST, new_text: str) -> tuple[int, int, str]:
        """Return (start_line, end_line, replacement) replacing node's exact span."""
        start, end = node.lineno, node.end_lineno or node.lineno
        first = self.lines[start - 1]
        last = self.lines[end - 1]
        prefix = _cut_bytes(first, 0, node.col_offset)
        suffix = _cut_bytes(last, node.end_col_offset or 0, None)
        return start, end, prefix + new_text + suffix

    def replace_stmt_with_pass(self, node: ast.stmt) -> tuple[int, int, str]:
        start, end = node.lineno, node.end_lineno or node.lineno
        first = self.lines[start - 1]
        indent = first[: len(first) - len(first.lstrip())]
        return start, end, f"{indent}pass\n"


def _cut_bytes(line: str, start: int, end: int | None) -> str:
    """ast column offsets are UTF-8 byte offsets."""
    raw = line.encode("utf-8")
    return raw[start:end].decode("utf-8", errors="replace")


def _touches(node: ast.AST, targets: set[int]) -> bool:
    start = getattr(node, "lineno", None)
    if start is None:
        return False
    end = getattr(node, "end_lineno", start) or start
    return any(line in targets for line in range(start, end + 1))


def _short(text: str, limit: int = 70) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _unparse_swap(node: ast.AST, mutate: Callable[[ast.AST], None]) -> str:
    clone = copy.deepcopy(node)
    mutate(clone)
    return ast.unparse(clone)


# ------------------------------------------------------------------ mutators


def _remove_guard(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    """`if cond: raise X` / `if cond: return` guards removed: missing permission or validation check."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.If) or node.orelse or not _touches(node, targets):
            continue
        if len(node.body) == 1 and isinstance(node.body[0], (ast.Raise, ast.Return)):
            start, end, repl = src.replace_stmt_with_pass(node)
            yield Mutant(
                src.path, start, end, repl, "remove-guard",
                f"Removed the check `if {_short(src.segment(node.test))}: …`",
            )


def _negate_condition(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.While)) and node.lineno in targets:
            test = node.test
            if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
                new = ast.unparse(test.operand)
            else:
                new = f"not ({ast.unparse(test)})"
            start, end, repl = src.replace_node(test, new)
            yield Mutant(
                src.path, start, end, repl, "inverted-condition",
                f"Inverted the condition `{_short(src.segment(test))}`",
            )


def _compare(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or not _touches(node, targets):
            continue
        for i, op in enumerate(node.ops):
            swap = _CMP_SWAP.get(type(op))
            if swap is None:
                continue

            def mutate(n: ast.AST, i: int = i, swap: type = swap) -> None:
                n.ops[i] = swap()  # type: ignore[attr-defined]

            new = _unparse_swap(node, mutate)
            start, end, repl = src.replace_node(node, new)
            pattern = "off-by-one" if type(op) in (ast.Lt, ast.LtE, ast.Gt, ast.GtE) else "wrong-comparison"
            yield Mutant(
                src.path, start, end, repl, pattern,
                f"Changed `{_short(src.segment(node))}` to `{_short(new)}`",
            )


def _arithmetic(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not _touches(node, targets):
            continue
        swap = _BIN_SWAP.get(type(node.op))
        if swap is None:
            continue
        if isinstance(node.op, ast.Add) and (
            _is_str(node.left) or _is_str(node.right)
        ):
            continue  # string concatenation, not arithmetic

        def mutate(n: ast.AST, swap: type = swap) -> None:
            n.op = swap()  # type: ignore[attr-defined]

        new = _unparse_swap(node, mutate)
        start, end, repl = src.replace_node(node, new)
        yield Mutant(
            src.path, start, end, repl, "wrong-arithmetic",
            f"Changed `{_short(src.segment(node))}` to `{_short(new)}`",
        )


def _is_str(node: ast.AST) -> bool:
    return isinstance(node, ast.JoinedStr) or (
        isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


_AUG_SWAP: dict[type, type] = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}


def _aug_assign(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    """`x += y` becomes `x -= y` (and so on), or the update is dropped entirely."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.AugAssign) or not _touches(node, targets):
            continue
        swap = _AUG_SWAP.get(type(node.op))
        if swap is not None:

            def mutate(n: ast.AST, swap: type = swap) -> None:
                n.op = swap()  # type: ignore[attr-defined]

            new = _unparse_swap(node, mutate)
            start, end, repl = src.replace_node(node, new)
            yield Mutant(src.path, start, end, repl, "wrong-arithmetic",
                         f"Changed `{_short(src.segment(node))}` to `{_short(new)}`")
        start, end, repl = src.replace_stmt_with_pass(node)
        yield Mutant(src.path, start, end, repl, "missing-side-effect",
                     f"Skipped the update `{_short(src.segment(node))}`")


def _boolean_ops(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if isinstance(node, ast.BoolOp) and _touches(node, targets):

            def mutate(n: ast.AST) -> None:
                n.op = ast.Or() if isinstance(n.op, ast.And) else ast.And()  # type: ignore[attr-defined]

            new = _unparse_swap(node, mutate)
            start, end, repl = src.replace_node(node, new)
            yield Mutant(
                src.path, start, end, repl, "wrong-logic",
                f"Changed `{_short(src.segment(node))}` to `{_short(new)}`",
            )


def _wrong_return(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Return)
            and node.value is not None
            and not (isinstance(node.value, ast.Constant) and node.value.value is None)
            and _touches(node, targets)
        ):
            start, end, repl = src.replace_node(node, "return None")
            yield Mutant(
                src.path, start, end, repl, "wrong-return",
                f"Returned `None` instead of `{_short(src.segment(node.value))}`",
            )


def _swallow_exception(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            for stmt in node.body:
                if isinstance(stmt, ast.Raise) and _touches(stmt, targets):
                    start, end, repl = src.replace_stmt_with_pass(stmt)
                    yield Mutant(
                        src.path, start, end, repl, "swallowed-exception",
                        f"Swallowed the error instead of `{_short(src.segment(stmt))}`",
                    )


def _missing_side_effect(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and _touches(node, targets)
        ):
            func = node.value.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if any(name.lower().startswith(v) for v in _WRITE_VERBS):
                start, end, repl = src.replace_stmt_with_pass(node)
                yield Mutant(
                    src.path, start, end, repl, "missing-side-effect",
                    f"Skipped the call `{_short(src.segment(node))}`",
                )


def _constants(src: _Source, tree: ast.AST, targets: set[int]) -> Iterator[Mutant]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and type(node.value) in (int, float, bool)
            and node.lineno in targets
        ):
            if isinstance(node.value, bool):
                new = repr(not node.value)
                pattern = "flipped-flag"
            else:
                new = repr(node.value + 1)
                pattern = "wrong-constant"
            start, end, repl = src.replace_node(node, new)
            yield Mutant(
                src.path, start, end, repl, pattern,
                f"Changed the constant `{src.segment(node)}` to `{new}`",
            )


MUTATORS = (
    _remove_guard,
    _swallow_exception,
    _missing_side_effect,
    _compare,
    _aug_assign,
    _negate_condition,
    _boolean_ops,
    _arithmetic,
    _wrong_return,
    _constants,
)


def generate(path: str, text: str, target_lines: list[int]) -> list[Mutant]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    src = _Source(path, text)
    targets = set(target_lines)
    seen: set[tuple[int, int, str]] = set()
    out: list[Mutant] = []
    for mutator in MUTATORS:
        for m in mutator(src, tree, targets):
            key = (m.start_line, m.end_line, m.replacement)
            original = "".join(src.lines[m.start_line - 1 : m.end_line])
            if key in seen or m.replacement == original:
                continue
            seen.add(key)
            out.append(m)
    return out
