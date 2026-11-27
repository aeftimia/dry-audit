"""Expression-sorted AST anti-unification with explicit, reusable substitutions.

Statements, bindings and control flow remain structural. A differing expression is
a metavariable, not a promise that eager evaluation as a helper argument is safe.
"""
import ast
import copy
from dataclasses import dataclass


class Hole(ast.expr):
    _fields = ('index',)

    def __init__(self, index):
        self.index = index

    def __reduce__(self):
        return type(self), (self.index,)


@dataclass
class Generalization:
    template: ast.AST
    substitutions: list[tuple[ast.expr, ast.expr]]

    def instantiate(self, side):
        if side not in (0, 1):
            raise ValueError('substitution side must be zero or one')
        substitutions = self.substitutions

        class Substitute(ast.NodeTransformer):
            def visit_Hole(self, node):
                return copy.deepcopy(substitutions[node.index][side])

        return Substitute().visit(copy.deepcopy(self.template))


def structure(node):
    return ast.dump(node, include_attributes=False)


def local_references(node):
    return tuple(child.id for child in ast.walk(node)
                 if isinstance(child, ast.Name) and child.id.startswith('@local_'))


def anti_unify(left, right):
    """Least general common form under an expression-hole restriction.

Repeated ordered pairs of subexpressions reuse a hole. A structural mismatch
propagates to its nearest expression ancestor; if there is none, there is no
admissible template. Canonical local references must agree inside a hole, so a
binding mismatch cannot disappear by replacing a larger enclosing expression.
"""
    incompatible = object()
    substitutions, indices = [], {}

    def hole(a, b):
        if local_references(a) != local_references(b):
            return incompatible
        if any(isinstance(node, (ast.Store, ast.Del, ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Await))
               for expression in (a, b) for node in ast.walk(expression)):
            return incompatible
        key = structure(a), structure(b)
        if key not in indices:
            indices[key] = len(substitutions)
            substitutions.append((a, b))
        return Hole(indices[key])

    def merge(a, b):
        if type(a) is type(b) and isinstance(a, ast.AST):
            if structure(a) == structure(b):
                return copy.deepcopy(a)
            result = copy.copy(a)
            for field in a._fields:
                value = merge(getattr(a, field), getattr(b, field))
                if value is incompatible:
                    break
                setattr(result, field, value)
            else:
                return result
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            values = [merge(x, y) for x, y in zip(a, b, strict=True)]
            if all(value is not incompatible for value in values):
                return values
        elif type(a) is type(b) and not isinstance(a, (ast.AST, list)) and a == b:
            return a
        if isinstance(a, ast.expr) and isinstance(b, ast.expr):
            return hole(a, b)
        return incompatible

    template = merge(left, right)
    if template is incompatible:
        return None
    # A parent hole may replace partial child matches. Drop orphan substitutions
    # and number the remaining holes in source traversal order.
    used = {}
    for node in ast.walk(template):
        if isinstance(node, Hole):
            if node.index not in used:
                used[node.index] = len(used)
            node.index = used[node.index]
    return Generalization(template, [substitutions[index] for index in used])


def display(node):
    """Schematic Python; canonical locals and holes cannot be real identifiers."""
    class Render(ast.NodeTransformer):
        def visit_Hole(self, node):
            return ast.Name(id=f'PARAMETER_{node.index}', ctx=ast.Load())

        def visit_Name(self, node):
            if node.id.startswith('@local_'):
                node.id = node.id.replace('@local_', 'LOCAL_')
            return node

        def visit_arg(self, node):
            if node.arg.startswith('@local_'):
                node.arg = node.arg.replace('@local_', 'LOCAL_')
            return node

        def visit_ExceptHandler(self, node):
            if node.name is not None and node.name.startswith('@local_'):
                node.name = node.name.replace('@local_', 'LOCAL_')
            return self.generic_visit(node)

    return ast.unparse(ast.fix_missing_locations(Render().visit(copy.deepcopy(node))))


def body_size(node):
    return sum(not isinstance(child, Hole) for statement in node.body for child in ast.walk(statement))


def candidate_key(node):
    """Exact signatures and statement layout; read expressions may vary."""
    class Skeleton(ast.NodeTransformer):
        def visit(self, child):
            if isinstance(child, ast.expr) and not any(isinstance(item, (ast.Store, ast.Del))
                                                     for item in ast.walk(child)):
                return Hole(0)
            return super().visit(child)

    header = copy.deepcopy(node)
    header.body = [Skeleton().visit(statement) for statement in header.body]
    return structure(header)
