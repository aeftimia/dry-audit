"""Structured OpenAI judge for the opt-in semantic review command."""
import json
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel


class Verdict(BaseModel):
    id: int
    verdict: Literal['same', 'divergent', 'independent', 'uncertain']
    reason: str


class Batch(BaseModel):
    verdicts: list[Verdict]


class Explanation(BaseModel):
    id: int
    accepted: bool
    reason: str


class ExplanationBatch(BaseModel):
    verdicts: list[Explanation]


def ask(model, instruction, evidence, *, schema=Batch):
    with OpenAI(base_url='https://api.openai.com/v1', timeout=120, max_retries=0) as client:
        response = client.responses.parse(model=model, instructions=instruction,
                                          input=json.dumps(evidence), text_format=schema,
                                          max_output_tokens=3500, store=False)
    if response.output_parsed is None:
        raise ValueError(f'no structured verdict for request {response.id}, status {response.status}')
    return [row.model_dump() for row in response.output_parsed.verdicts]


def ask_explanations(model, instruction, evidence):
    return ask(model, instruction, evidence, schema=ExplanationBatch)
