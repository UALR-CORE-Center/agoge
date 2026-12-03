"""Daily counts for provider requests made by a site's AI features."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import re
from typing import Literal

from google.cloud.firestore import Increment

from common.constants.database import DbCollections, DbOperators
from common.document_database.document_database import DocumentDatabase
from common.utilities.gcp.cloud_logger import Logger, LoggerNames


AiOutcome = Literal['succeeded', 'refused', 'failed']
_OUTCOMES = ('succeeded', 'refused', 'failed')
_COUNT_FIELDS = (
    'requests', *_OUTCOMES, 'input_tokens', 'output_tokens', 'total_tokens', 'requests_without_token_usage',
)
_FEATURE_LABEL = re.compile(r'[a-z][a-z0-9_]{0,63}')
_MODEL_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}')
_MAX_COUNT = (1 << 63) - 1
logger = Logger(LoggerNames.API)


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _valid_count(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_COUNT


@dataclass(frozen=True)
class AiTokens:
    input_tokens: int
    output_tokens: int
    total_tokens: int

    def __post_init__(self):
        if not all(_valid_count(count) for count in (self.input_tokens, self.output_tokens, self.total_tokens)):
            raise ValueError('Token counts must be nonnegative integers.')

    @classmethod
    def from_provider(cls, usage: object | None) -> 'AiTokens | None':
        if usage is None:
            return None

        def read(name):
            return usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name, None)

        input_tokens = read('input_tokens')
        output_tokens = read('output_tokens')
        total_tokens = read('total_tokens')
        input_tokens = read('prompt_tokens') if input_tokens is None else input_tokens
        output_tokens = read('completion_tokens') if output_tokens is None else output_tokens
        if not all(_valid_count(count) for count in (input_tokens, output_tokens, total_tokens)):
            return None
        return cls(input_tokens, output_tokens, total_tokens)


class AiUsage:
    def __init__(self, db: DocumentDatabase):
        self.db = db

    def record_provider_call(self, *, feature: str, model: str, outcome: AiOutcome, usage: object | None = None):
        """Track an attempted provider call without changing its result on storage failure."""
        try:
            self.record(feature=feature, model=model, outcome=outcome, usage=AiTokens.from_provider(usage))
        except Exception as error:
            logger.warning('Could not record AI usage.', error_type=type(error).__name__)

    def record(self, *, feature: str, model: str, outcome: AiOutcome, usage: AiTokens | None = None):
        if not isinstance(feature, str) or not _FEATURE_LABEL.fullmatch(feature) or outcome not in _OUTCOMES:
            raise ValueError('Use a fixed AI feature label and a valid outcome.')
        if not isinstance(model, str) or not _MODEL_LABEL.fullmatch(model) or model.lower().startswith(('sk-', 'sess-')):
            model = 'unknown'

        day = _utc_today().isoformat()
        identifier = sha256(f'{day}\n{feature}\n{model}'.encode()).hexdigest()
        data = {
            'day': day, 'feature': feature, 'model': model,
            'requests': Increment(1), outcome: Increment(1),
        }
        if usage is None:
            data['requests_without_token_usage'] = Increment(1)
        else:
            data.update(input_tokens=Increment(usage.input_tokens), output_tokens=Increment(usage.output_tokens),
                        total_tokens=Increment(usage.total_tokens))

        # Counter increments are atomic in Firestore. An automatic retry after an
        # ambiguous write could count a request twice, so attempt the write once.
        collection = self.db.db.collection(DbCollections.AI_USAGE.value)
        collection.document(identifier).set(data, merge=True, retry=None, timeout=5)

    def summary(self, days: int) -> dict:
        last = _utc_today()
        first = (last - timedelta(days=days - 1)).isoformat()
        end = last.isoformat()
        documents = self.db.query(DbCollections.AI_USAGE, filters=[
            ('day', DbOperators.GREATER_THAN_EQ, first), ('day', DbOperators.LESS_THAN_EQ, end),
        ])
        totals = dict.fromkeys(_COUNT_FIELDS, 0)
        breakdown = {}
        for document in documents:
            feature, model = document['feature'], document['model']
            counts = breakdown.setdefault((feature, model), dict.fromkeys(_COUNT_FIELDS, 0))
            for field in _COUNT_FIELDS:
                value = document.get(field, 0)
                counts[field] += value
                totals[field] += value
        rows = [{'feature': feature, 'model': model, **counts} for (feature, model), counts in breakdown.items()]
        rows.sort(key=lambda row: (-row['requests'], row['feature'], row['model']))
        return {'date_from': first, 'date_to': end, 'totals': totals, 'breakdown': rows}
