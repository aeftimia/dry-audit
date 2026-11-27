"""Admission for concurrent review requests sharing one OpenAI project's limits."""
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import math
import re
import threading
import time


MINUTE = 60
ADMISSION_SECONDS = 300
DIMENSIONS = {'requests', 'tokens', 'project-requests', 'project-tokens', 'requests-project', 'tokens-project'}
DURATION = re.compile(r'(\d+(?:\.\d+)?)(ms|s|m|h|d)')
SECONDS = {'ms': .001, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}


def nonnegative(number):
    value = float(number)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f'invalid rate-limit value {number!r}')
    return value


def reset_seconds(text):
    if re.fullmatch(r'\d+(?:\.\d+)?', text):
        return nonnegative(text)
    parts = list(DURATION.finditer(text))
    if not parts or ''.join(m[0] for m in parts) != text:
        raise ValueError(f'invalid rate-limit reset duration {text!r}')
    return nonnegative(sum(float(m[1]) * SECONDS[m[2]] for m in parts))


def retry_after(headers):
    delays = [0.0]
    if 'retry-after-ms' in headers:
        delays.append(nonnegative(headers['retry-after-ms']) / 1000)
    if 'retry-after' in headers:
        value = headers['retry-after']
        if re.fullmatch(r'\d+(?:\.\d+)?', value):
            delays.append(nonnegative(value))
        else:
            delays.append(max(0., parsedate_to_datetime(value).timestamp() - time.time()))
    return max(delays)


@dataclass
class Budget:
    name: str
    limit: int | None
    remaining: int
    reset: float
    latest: int
    measured: bool

    def cost(self, tokens):
        return tokens if 'tokens' in self.name else 1


class Admission:
    def __init__(self):
        self.condition = threading.Condition()
        self.budgets = {}
        self.active = {}
        self.serial = 0
        self.resume_at = 0.
        self.probe = True
        self.throttled_through = 0
        self.failure = None

    def acquire(self, tokens):
        """Reserve capacity before sending. Start with one probe while limits are unknown."""
        deadline = time.monotonic() + ADMISSION_SECONDS
        with self.condition:
            while True:
                if self.failure is not None:
                    raise RuntimeError('another request failed in this review session') from self.failure
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError('timed out waiting for shared OpenAI rate-limit capacity')
                wake = self.resume_at
                for name, budget in tuple(self.budgets.items()):
                    if now >= budget.reset:
                        if budget.limit is None:
                            # Only a remaining count was supplied. Learn the
                            # new window with one request instead of assuming a capacity.
                            del self.budgets[name]
                            self.probe = True
                            continue
                        budget.remaining = budget.limit - sum(budget.cost(n) for n in self.active.values())
                        budget.reset = now + MINUTE
                    cost = budget.cost(tokens)
                    if budget.limit is not None and cost > budget.limit:
                        raise ValueError(f'conservative request reservation {cost} exceeds OpenAI {budget.name} '
                                         f'limit {budget.limit}; reduce the evidence per batch or use a larger limit')
                    if cost > budget.remaining:
                        wake = max(wake, budget.reset)
                if wake <= now and not (self.probe and self.active):
                    self.serial += 1
                    self.active[self.serial] = tokens
                    for budget in self.budgets.values():
                        budget.remaining -= budget.cost(tokens)
                    return self.serial
                until = min(wake, deadline) if wake > now else deadline
                self.condition.wait(timeout=until-now)

    def finish(self, ticket, headers, *, pause=0., error=None):
        with self.condition:
            spent = self.active.pop(ticket)
            try:
                if error is not None:
                    self.failure = error
                now = time.monotonic()
                for name in DIMENSIONS:
                    limit_key, remain_key, reset_key = [f'x-ratelimit-{part}-{name}' for part in ('limit', 'remaining', 'reset')]
                    if not any(k in headers for k in (limit_key, remain_key, reset_key)):
                        continue
                    old = self.budgets.get(name)
                    if old is None and limit_key not in headers and remain_key not in headers:
                        continue  # a reset alone gives no capacity information
                    cap = old.limit if old is not None else None
                    if limit_key in headers:
                        cap = int(nonnegative(headers[limit_key]))
                    reset = old.reset if old is not None else now + MINUTE
                    if reset_key in headers:
                        reset = now + reset_seconds(headers[reset_key])
                    new = Budget(name, cap, 0, reset, ticket, remain_key in headers or (old is not None and old.measured))
                    if remain_key in headers:
                        new.remaining = int(nonnegative(headers[remain_key])) - sum(new.cost(n) for n in self.active.values())
                    elif old is not None:
                        new.remaining = old.remaining
                    else:
                        # A limit alone bounds the local window; remain in
                        # single-request mode until the service reports headroom.
                        new.remaining = cap - new.cost(spent) - sum(new.cost(n) for n in self.active.values())
                    if cap is not None:
                        new.remaining = min(new.remaining, cap)
                    if old is not None and old.latest > ticket:
                        old.remaining = min(old.remaining, new.remaining)
                        old.reset = max(old.reset, new.reset)
                        if cap is not None and (old.limit is None or old.limit > cap):
                            old.limit = cap
                    else:
                        self.budgets[name] = new
                if pause:
                    self.resume_at = max(self.resume_at, now + pause)
                    self.throttled_through = self.serial
                    self.probe = True
                elif now >= self.resume_at and ticket > self.throttled_through:
                    self.probe = not self.budgets or any(not budget.measured for budget in self.budgets.values())
            except (ValueError, TypeError, OverflowError) as invalid_header:
                self.failure = invalid_header
                raise
            finally:
                self.condition.notify_all()
