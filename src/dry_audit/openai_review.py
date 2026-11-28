"""Structured OpenAI judge for the opt-in semantic review command."""
import json
import random
import sys
from typing import Literal

from openai import APIStatusError, OpenAI
from pydantic import BaseModel

from .rate_limits import Admission, retry_after


MAX_OUTPUT_TOKENS = 3500
MAX_ATTEMPTS = 3

class Verdict(BaseModel):
    id: int
    verdict: Literal['same', 'divergent', 'independent', 'uncertain']
    reason: str


class Batch(BaseModel):
    verdicts: list[Verdict]


class ConfirmedVerdict(Verdict):
    independently_implements_shared_rule: bool
    left_expression: str
    right_expression: str


class ConfirmationBatch(BaseModel):
    verdicts: list[ConfirmedVerdict]


class Explanation(BaseModel):
    id: int
    accepted: bool
    reason: str


class ExplanationBatch(BaseModel):
    verdicts: list[Explanation]


def transient(error):
    labels = {error.code, error.type} - {None}
    if labels & {'insufficient_quota', 'billing_hard_limit_reached', 'billing_not_active', 'invalid_api_key'}:
        return False
    if error.status_code == 503:
        return True
    if error.status_code != 429:
        return False
    # A 429 with an unfamiliar error code can signal a permanent limit.
    return 'rate_limit_exceeded' in labels or (not labels and retry_after(error.response.headers) > 0)


class ReviewSession:
    """One official SDK connection pool and one admission controller for both review passes."""
    def __init__(self, model):
        self.model = model
        self.admission = Admission()
        # Gzip uses the standard-library decoder across supported SDK versions.
        self.client = OpenAI(base_url='https://api.openai.com/v1', timeout=120, max_retries=0,
                             default_headers={'Accept-Encoding': 'gzip'})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def parse(self, instruction, evidence, schema):
        data = json.dumps(evidence, sort_keys=True)
        # UTF-8 byte lengths give conservative input reservations across model
        # tokenizers without downloading a vocabulary or making a counting call.
        schema_bytes = json.dumps(schema.model_json_schema()).encode()
        tokens = len(instruction.encode()) + len(data.encode()) + len(schema_bytes) + MAX_OUTPUT_TOKENS
        for attempt in range(MAX_ATTEMPTS):
            ticket = self.admission.acquire(tokens)
            headers = {}
            pause = 0.
            failure = None
            try:
                raw = self.client.responses.with_raw_response.parse(
                    model=self.model, instructions=instruction, input=data, text_format=schema,
                    max_output_tokens=MAX_OUTPUT_TOKENS, store=False)
                headers = raw.headers
                pause = retry_after(headers)
                result = raw.parse()
                print(json.dumps(dict(guard='semantic-dry', stage=schema.__name__, model=result.model,
                                      response_id=result.id, usage=result.usage.model_dump() if result.usage else None)),
                      file=sys.stderr, flush=True)
                return result
            except APIStatusError as error:
                headers = error.response.headers
                failure = error
                if attempt + 1 == MAX_ATTEMPTS or not transient(error):
                    raise
                pause = max(retry_after(headers), 2 ** attempt) + random.uniform(0, 0.5)
                print(f'OpenAI returned HTTP {error.status_code}; pausing review requests for {pause:g}s '
                      f'before attempt {attempt + 2}/{MAX_ATTEMPTS}.', file=sys.stderr)
                failure = None
            except Exception as error:
                failure = error
                raise
            finally:
                self.admission.finish(ticket, headers, pause=pause, error=failure)
        raise AssertionError('review retries exhausted without a terminal response')


def ask(model, instruction, evidence, *, schema=Batch, session=None):
    if session is None:
        with ReviewSession(model) as standalone:
            return ask(model, instruction, evidence, schema=schema, session=standalone)
    if session.model != model:
        raise ValueError('a review session may only serve its configured model')
    pending = {item['id']: item for item in evidence}
    answers = {}
    for attempt in range(2):
        response = session.parse(instruction, list(pending.values()), schema)
        if response.output_parsed is None:
            raise ValueError(f'no structured verdict for request {response.id}, status {response.status}')
        for row in response.output_parsed.verdicts:
            if row.id not in pending:
                if row.id in answers:
                    raise ValueError(f'duplicate verdict id {row.id} in request {response.id}')
                # fallback-ok: an out-of-range row answers no requested pair; retry every still-missing ID below.
                print(f'Judge returned unexpected pair ID {row.id} in request {response.id}; '
                      'retrying requested IDs still missing.', file=sys.stderr)
                continue
            answers[row.id] = row.model_dump()
            del pending[row.id]
        if not pending:
            return [answers[item['id']] for item in evidence]
        if attempt == 0:
            print(f'Judge omitted pair IDs {sorted(pending)}; retrying those pairs once.', file=sys.stderr)
    raise ValueError(f'judge omitted pair IDs {sorted(pending)} after retry, request {response.id}')


def ask_explanations(model, instruction, evidence, *, session=None):
    return ask(model, instruction, evidence, schema=ExplanationBatch, session=session)
