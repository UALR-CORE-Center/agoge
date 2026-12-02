"""Structured AI generation using a site's configured provider and model."""

from typing import TypeVar

import openai
from pydantic import BaseModel, ValidationError

from common.exceptions import RateLimitExceeded, ServiceUnavailable
from core.ai_settings import AiConfiguration


Output = TypeVar('Output', bound=BaseModel)


class AiClient:
    def __init__(self, configuration: AiConfiguration):
        self.model = configuration.model
        self.client = openai.OpenAI(api_key=configuration.api_key, max_retries=0, timeout=30.0)

    def generate_structured(
        self,
        *,
        instructions: str,
        prompt: str,
        response_model: type[Output],
        max_output_tokens: int,
    ) -> Output | None:
        """Generate a typed response, returning None when the provider declines."""
        try:
            result = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[{'role': 'system', 'content': instructions}, {'role': 'user', 'content': prompt}],
                response_format=response_model,
                max_completion_tokens=max_output_tokens,
                store=False,
            )
            message = result.choices[0].message
            return None if message.refusal else message.parsed
        except openai.RateLimitError as error:
            if getattr(error, 'code', None) in ('insufficient_quota', 'credit_balance_exhausted'):
                raise ServiceUnavailable(
                    'The OpenAI account has reached its usage or credit limit. Ask an Agoge administrator to check billing.'
                ) from None
            raise RateLimitExceeded('The AI service is temporarily rate limited. Try again in a moment.') from None
        except openai.APIError:
            raise ServiceUnavailable('The AI service could not generate a response. Try again later.') from None
        except (ValidationError, AttributeError, IndexError, TypeError):
            raise ServiceUnavailable('The AI service returned an invalid response. Try again.') from None
