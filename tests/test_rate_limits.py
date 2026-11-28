from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from importlib import import_module
import json
import threading
import time

import openai
import pytest

from dry_audit import openai_review as api
from dry_audit.rate_limits import Admission, reset_seconds, retry_after

# Exercise the HTTP transport actually used by the installed SDK (httpx for
# OpenAI 2, httpx2 for OpenAI 3), including its raw-response JSON parsing.
httpx = import_module(openai.DefaultHttpxClient.__bases__[0].__module__)


def budget(name, limit, remaining, reset='1m'):
    return {f'x-ratelimit-limit-{name}': str(limit), f'x-ratelimit-remaining-{name}': str(remaining),
            f'x-ratelimit-reset-{name}': reset}


def test_cold_start_serializes_until_first_response_and_reserves_project_tokens():
    gate = Admission()
    first = gate.acquire(10)
    waiting = threading.Event()
    def acquire():
        waiting.set()
        return gate.acquire(7)
    with ThreadPoolExecutor(1) as pool:
        other = pool.submit(acquire)
        assert waiting.wait(timeout=1)
        assert not other.done()
        gate.finish(first, budget('requests', 100, 99) | budget('tokens', 1000, 950) | budget('project-tokens', 25, 12))
        second = other.result(timeout=1)
    assert gate.budgets['project-tokens'].remaining == 5
    third = gate.acquire(5)
    gate.finish(third, budget('project-tokens', 25, 0))
    gate.finish(second, budget('project-tokens', 25, 20))
    assert gate.budgets['project-tokens'].remaining <= 0  # older response cannot reopen depleted budget


def test_missing_headers_remain_serial_and_throttle_resumes_with_one_probe(monkeypatch):
    gate = Admission()
    first = gate.acquire(2)
    gate.finish(first, {})
    assert gate.probe
    a = gate.acquire(2)
    gate.finish(a, budget('requests', 100, 99))
    assert not gate.probe
    b = gate.acquire(2)
    gate.finish(b, {}, pause=1)
    assert gate.probe
    clock = time.monotonic()
    assert gate.resume_at > clock
    now = [clock]
    monkeypatch.setattr(time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(gate.condition, 'wait', lambda timeout: now.__setitem__(0, now[0] + timeout))
    c = gate.acquire(2)
    assert now[0] == gate.resume_at
    gate.finish(c, budget('requests', 100, 99))
    assert not gate.probe


def test_header_durations_retry_precedence_and_dates(monkeypatch):
    assert reset_seconds('1m30s500ms') == 90.5
    assert reset_seconds('0.25') == .25
    with pytest.raises(ValueError):
        reset_seconds('1s?')
    monkeypatch.setattr(time, 'time', lambda: 1000.)
    assert retry_after({'retry-after': formatdate(1005, usegmt=True), 'retry-after-ms': '8000'}) == 8


def test_partial_headers_preserve_prior_cap_and_cannot_raise_a_stale_limit():
    gate = Admission()
    gate.finish(gate.acquire(5), {'x-ratelimit-limit-tokens': '100'})
    assert gate.probe and gate.budgets['tokens'].remaining == 95
    gate.finish(gate.acquire(4), {'x-ratelimit-remaining-tokens': '80'})
    assert not gate.probe
    older, newer = gate.acquire(4), gate.acquire(4)
    gate.finish(newer, {'x-ratelimit-remaining-tokens': '48'})
    gate.finish(older, budget('tokens', 25, 17))
    assert gate.budgets['tokens'].limit == 25
    assert gate.budgets['tokens'].remaining <= 17


def test_hard_capacity_failure_and_bounded_wait(monkeypatch):
    gate = Admission()
    gate.finish(gate.acquire(5), budget('tokens-project', 30, 0, reset='1h'))
    with pytest.raises(ValueError, match='exceeds'):
        gate.acquire(31)
    now = [time.monotonic()]
    monkeypatch.setattr(time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(gate.condition, 'wait', lambda timeout: now.__setitem__(0, now[0]+timeout))
    with pytest.raises(TimeoutError, match='waiting'):
        gate.acquire(5)


def reply(value):
    return {'id': 'resp_local', 'object': 'response', 'created_at': 0, 'model': 'test', 'status': 'completed',
            'output': [{'type': 'message', 'id': 'm', 'role': 'assistant', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': json.dumps({'verdicts': [value]}), 'annotations': []}]}]}


def mock_client(monkeypatch, responses):
    calls = []
    def handle(request):
        calls.append(json.loads(request.content))
        return responses[len(calls)-1]
    conn = httpx.Client(transport=httpx.MockTransport(handle))
    sdk = openai.OpenAI(api_key='test-token', http_client=conn, max_retries=0)
    def create(**settings):
        assert settings['max_retries'] == 0
        return sdk
    monkeypatch.setattr(api, 'OpenAI', create)
    return calls, conn


def test_partial_batch_retries_only_missing_ids(monkeypatch):
    first = {'id': 7, 'verdict': 'independent', 'reason': 'Separate checks.'}
    second = dict(first, id=3)
    calls, _ = mock_client(monkeypatch, [httpx.Response(200, json=reply(row)) for row in (first, second)])
    with api.ReviewSession('test') as session:
        assert api.ask('test', 'Review.', [{'id': 3}, {'id': 7}], session=session) == [second, first]
    assert json.loads(calls[1]['input']) == [{'id': 3}]


def test_unexpected_id_retries_missing_requested_pair(monkeypatch):
    wrong = {'id': 5, 'verdict': 'independent', 'reason': 'Unrequested.'}
    right = dict(wrong, id=0)
    calls, _ = mock_client(monkeypatch, [httpx.Response(200, json=reply(row)) for row in (wrong, right)])
    with api.ReviewSession('test') as session:
        assert api.ask('test', 'Review.', [{'id': 0}], session=session) == [right]
    assert json.loads(calls[1]['input']) == [{'id': 0}]


def test_detection_and_explanations_share_sdk_connection_and_limits(monkeypatch):
    first = {'id': 0, 'verdict': 'independent', 'reason': 'Separate checks.'}
    second = {'id': 0, 'accepted': False, 'reason': 'The targets must agree.'}
    calls, conn = mock_client(monkeypatch, [
        httpx.Response(200, headers=budget('tokens', 100000, 95000), json=reply(first)),
        httpx.Response(200, headers=budget('tokens', 100000, 85000), json=reply(second))])
    with api.ReviewSession('test') as session:
        assert api.ask('test', 'Review code.', [{'id': 0}], session=session) == [first]
        assert session.admission.budgets['tokens'].remaining == 95000
        assert api.ask_explanations('test', 'Review explanation.', [{'id': 0}], session=session) == [second]
        assert session.admission.budgets['tokens'].remaining == 85000
    assert conn.is_closed and len(calls) == 2


@pytest.mark.parametrize(('status', 'code'), [(429, 'insufficient_quota'), (401, 'invalid_api_key'), (400, 'bad_request')])
def test_terminal_status_stops_all_workers_without_retry(monkeypatch, status, code):
    calls, _ = mock_client(monkeypatch, [httpx.Response(status, headers={'retry-after': '0.01'},
        json={'error': {'message': 'test error', 'type': code, 'code': code}})])
    with api.ReviewSession('test') as session:
        with pytest.raises(openai.APIStatusError):
            api.ask('test', 'Review.', [], session=session)
        with pytest.raises(RuntimeError, match='another request failed'):
            api.ask('test', 'Second job.', [], session=session)
    assert len(calls) == 1


@pytest.mark.parametrize(('status', 'code'), [(429, 'rate_limit_exceeded'), (503, 'service_unavailable')])
def test_transient_failure_retries_at_most_three_times(monkeypatch, status, code):
    calls, _ = mock_client(monkeypatch, [httpx.Response(status, headers={'retry-after-ms': '3000'},
        json={'error': {'message': 'retry later', 'type': code, 'code': code}}) for _ in range(3)])
    with api.ReviewSession('test') as session:
        clock = [time.monotonic()]
        start = clock[0]
        monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(session.admission.condition, 'wait', lambda timeout: clock.__setitem__(0, clock[0] + timeout))
        with pytest.raises(openai.APIStatusError):
            api.ask('test', 'Review.', [], session=session)
        assert clock[0] >= start+6
    assert len(calls) == 3
