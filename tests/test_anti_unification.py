import ast

import pytest

from dry_audit.anti_unification import anti_unify, display, structure
from dry_audit.scanner import audit


def expression(source):
    return ast.parse(source, mode='eval').body


@pytest.mark.parametrize(('left', 'right', 'holes'), [
    ('f(1, 1)', 'f(2, 2)', 1),
    ('f(1, 1)', 'f(2, 3)', 2),
    ('f(1, 2)', 'f(2, 1)', 2),
    ('x + 1', 'x * 2', 1),
    ('f(x)', 'f(x, y)', 1),
    ('f(x)', 'g(x)', 1),
    ('f(1)', 'f(True)', 1),
    ('f(x)', 'f(x)', 0),
    ('first() + first()', 'second() + second()', 1),
])
def test_generalization_reconstructs_both_inputs(left, right, holes):
    a, b = expression(left), expression(right)
    result = anti_unify(a, b)
    assert result is not None
    assert len(result.substitutions) == holes
    assert structure(result.instantiate(0)) == structure(a)
    assert structure(result.instantiate(1)) == structure(b)
    assert structure(a) == structure(expression(left))  # no mutation


def test_repeated_holes_preserve_pair_identity():
    result = anti_unify(expression('f(1, 1)'), expression('f(2, 2)'))
    assert display(result.template) == 'f(PARAMETER_0, PARAMETER_0)'


def test_operator_difference_lifts_to_expression_and_prunes_orphan_holes():
    result = anti_unify(expression('f(1) + 3'), expression('g(2) * 4'))
    assert display(result.template) == 'PARAMETER_0'
    assert len(result.substitutions) == 1
    assert display(result.substitutions[0][0]) == 'f(1) + 3'


@pytest.mark.parametrize(('a', 'b'), [('return x', 'raise x'), ('x = 1', 'y = 1'),
                                   ('x = 1', 'x = 1\ny = 2')])
def test_statements_and_binding_targets_cannot_be_holes(a, b):
    assert anti_unify(ast.parse(a), ast.parse(b)) is None


def test_binding_mismatch_cannot_be_hidden_by_a_larger_hole():
    a, b = expression('x + x'), expression('x * y')
    for node in ast.walk(a):
        if isinstance(node, ast.Name):
            node.id = '@local_0'
    for node in ast.walk(b):
        if isinstance(node, ast.Name):
            node.id = {'x': '@local_0', 'y': '@local_1'}[node.id]
    assert anti_unify(a, b) is None


def workflow(name, limit, destination):
    return f'''def {name}(rows):
    validate(rows)
    prepared = prepare(rows)
    record_count(len(prepared))
    result = submit(prepared, timeout={limit})
    verify(result)
    write(result, {destination!r})
    log_result(result)
    return summarize(result)
'''


def test_audit_reports_shared_template_substitutions_and_metrics():
    sources = {'a.py': workflow('train', 60, 'train.json'), 'b.py': workflow('judge', 90, 'judge.json')}
    rows = [row for row in audit(sources)['findings'] if row['rule'] == 'function-generalization']
    assert len(rows) == 1
    row = rows[0]
    assert row['shared_nodes'] >= 40 and row['shared_fraction'] >= .7
    assert {(p['left'], p['right']) for p in row['parameters']} == {('60', '90'), ("'train.json'", "'judge.json'")}
    assert 'PARAMETER_0' in row['template'] and 'PARAMETER_1' in row['template']
    assert [o['path'] for o in row['substitution_order']] == ['a.py', 'b.py']
    assert audit(dict(reversed(list(sources.items())))) == audit(sources)


def test_shared_fraction_parameter_budget_and_minimum_size_each_filter():
    sources = {'a.py': workflow('a', 60, 'a.json'), 'b.py': workflow('b', 90, 'b.json')}
    for options in ({'max_parameters': 1}, {'min_shared_fraction': 1}, {'min_nodes': 1000}):
        assert not any(row['rule'] == 'function-generalization' for row in audit(sources, **options)['findings'])


def test_exact_clones_are_not_reported_again_as_generalizations():
    report = audit({'a.py': workflow('a', 60, 'a.json'), 'b.py': workflow('b', 60, 'a.json')})
    assert len([row for row in report['findings'] if row['rule'] == 'function-clone']) == 1
    assert not any(row['rule'] == 'function-generalization' for row in report['findings'])


def test_signatures_and_control_flow_are_candidate_boundaries():
    base = workflow('a', 60, 'a.json')
    for different in (base.replace('(rows):', '(rows, timeout=90):'),
                      base.replace('    validate(rows)', '    if rows:\n        validate(rows)'),
                      '@decorator\n' + base):
        report = audit({'a.py': base, 'b.py': different})
        assert not any(row['rule'] == 'function-generalization' for row in report['findings'])


def test_broad_expression_hole_does_not_make_unrelated_functions_similar():
    a = 'def a(x):\n    return parse(load(read(decode(x))))\n'
    b = 'def b(x):\n    return unrelated[0] if x else other[1]\n'
    report = audit({'a.py': a, 'b.py': b}, min_nodes=1)
    assert not any(row['rule'] == 'function-generalization' for row in report['findings'])


@pytest.mark.parametrize('options', [{'min_shared_fraction': 0}, {'min_shared_fraction': 1.1},
                                    {'min_shared_fraction': float('nan')}, {'max_parameters': 0}])
def test_invalid_generalization_settings_fail(options):
    with pytest.raises(ValueError):
        audit({}, **options)
