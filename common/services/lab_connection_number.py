import secrets

from common.constants.database import DbCollections
from common.exceptions import BadRequest


MIN_LAB_CONNECTION_NUMBER = 10000
# Reserve 90000–99999 for fixed physical-lab MQTT IDs. Existing IDs still resolve.
MAX_LAB_CONNECTION_NUMBER = 89999
LAB_CONNECTION_NUMBER_PATTERN = r'^[1-9][0-9]{4}$'
PHYSICAL_LAB_MQTT_TOPIC_ID_PATTERN = r'^9[0-9]{4}$'


class LabConnectionNumberPool:
    """Share the existing per-site five-digit pool across both lab capabilities."""

    def __init__(self, client, minimum=MIN_LAB_CONNECTION_NUMBER, maximum=MAX_LAB_CONNECTION_NUMBER):
        self.client = client
        self.minimum = minimum
        self.maximum = maximum
        # Keep the existing cursor document and deployed numbering sequence.
        self.cursor = client.collection(DbCollections.WIREGUARD_ENDPOINT_CURSOR.value).document('allocation')

    def twin_claim(self, number):
        return self.client.collection(DbCollections.DIGITAL_TWIN_CONNECTION.value).document(number)

    def wrap(self, number):
        return self.minimum + (number - self.minimum) % (self.maximum - self.minimum + 1)

    def random_start(self):
        return self.minimum + secrets.randbelow(self.maximum - self.minimum + 1)

    def scan_from(self, transaction, start, limit):
        endpoints = self.client.collection(DbCollections.WIREGUARD_ENDPOINT.value)
        for offset in range(limit):
            candidate = str(self.wrap(start + offset))
            if endpoints.document(candidate).get(transaction=transaction).exists:
                continue
            if not self.twin_claim(candidate).get(transaction=transaction).exists:
                return candidate
        return None

    def scan(self, transaction, limit):
        """Find a free number and advance the cursor in the caller's transaction.

        Call after any other reads. Only writes may follow this method within
        the same Firestore transaction.
        """
        cursor = self.cursor.get(transaction=transaction)
        next_number = cursor.to_dict().get('next_number') if cursor.exists else self.minimum
        if type(next_number) is not int:
            raise BadRequest('Lab connection allocation cursor is invalid')
        if not self.minimum <= next_number <= self.maximum:
            next_number = self.minimum

        available = self.scan_from(transaction, next_number, limit)
        next_number = int(available) + 1 if available else next_number + limit
        transaction.set(self.cursor, {'next_number': self.wrap(next_number)})
        return available
