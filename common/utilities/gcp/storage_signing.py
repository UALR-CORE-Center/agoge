"""Signing credentials for Cloud Storage URLs on Cloud Run and local development."""

import google.auth
from google.auth.credentials import Signing
from google.auth.transport.requests import Request


def storage_signing_kwargs() -> dict:
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    if isinstance(credentials, Signing):
        return {'credentials': credentials}

    # Cloud Run supplies an access token. The SDK uses it to call IAM signBlob.
    credentials.refresh(Request())
    return {'service_account_email': credentials.service_account_email, 'access_token': credentials.token}
