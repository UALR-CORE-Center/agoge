"""Structured AI generation using a site's configured provider and model."""

from typing import TypeVar

import openai
from pydantic import BaseModel

from common.exceptions import RateLimitExceeded, ServiceUnavailable
from core.ai_settings import AiConfiguration
from core.ai_usage import AiUsage


Output = TypeVar('Output', bound=BaseModel)


class AiClient:
    def __init__(self, configuration: AiConfiguration, *, usage: AiUsage):
        self.model = configuration.model
        self.usage = usage
        self.client = openai.OpenAI(api_key=configuration.api_key, max_retries=0, timeout=30.0)

    def generate_structured(
        self,
        *,
        feature: str,
        instructions: str,
        prompt: str,
        response_model: type[Output],
        max_output_tokens: int,
    ) -> Output | None:
        """Generate a typed response, returning None when the provider declines."""
        outcome = 'failed'
        tokens = None
        model = self.model
        try:
            raw = self.client.beta.chat.completions.with_raw_response.parse(
                model=self.model,
                messages=[{'role': 'system', 'content': instructions}, {'role': 'user', 'content': prompt}],
                response_format=response_model,
                max_completion_tokens=max_output_tokens,
                store=False,
            )
            # Capture token counts even if the typed response fails validation.
            payload = raw.http_response.json()
            if isinstance(payload, dict):
                tokens = payload.get('usage')
                model = payload.get('model') or model
            result = raw.parse()
            message = result.choices[0].message
            if message.refusal:
                outcome = 'refused'
                return None
            if message.parsed is not None:
                outcome = 'succeeded'
            return message.parsed
        except openai.ContentFilterFinishReasonError:
            outcome = 'refused'
            return None
        except openai.RateLimitError as error:
            if getattr(error, 'code', None) in ('insufficient_quota', 'credit_balance_exhausted'):
                raise ServiceUnavailable(
                    'The OpenAI account has reached its usage or credit limit. Ask an Agoge administrator to check billing.'
                ) from None
            raise RateLimitExceeded('The AI service is temporarily rate limited. Try again in a moment.') from None
        except openai.APIError:
            raise ServiceUnavailable('The AI service could not generate a response. Try again later.') from None
        except (openai.LengthFinishReasonError, ValueError, AttributeError, IndexError, TypeError):
            raise ServiceUnavailable('The AI service returned an invalid response. Try again.') from None
        finally:
            self.usage.record_provider_call(feature=feature, model=model, outcome=outcome, usage=tokens)
