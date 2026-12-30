import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.core.errors import MalformedProviderResponseError, ProviderError
from app.core.logging import redact_text
from app.engine.generator import OpenRouterProvider, validate_provider_json_envelope


def test_validate_provider_json_envelope_accepts_valid():
    payload = validate_provider_json_envelope(
        {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"sql": "SELECT 1", "explanation": "Constant query"})
                    }
                }
            ]
        }
    )
    assert payload.sql == "SELECT 1"


def test_validate_provider_json_envelope_rejects_malformed_and_extra_fields():
    with pytest.raises(MalformedProviderResponseError):
        validate_provider_json_envelope({})
    with pytest.raises(MalformedProviderResponseError):
        validate_provider_json_envelope({"choices": [{"message": {"content": "not json"}}]})
    with pytest.raises(MalformedProviderResponseError):
        validate_provider_json_envelope(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"sql": "SELECT 1", "database_url": "sqlite:///etc/passwd"}
                            )
                        }
                    }
                ]
            }
        )


@pytest.mark.asyncio
async def test_openrouter_timeout_and_auth_error_do_not_leak_secret():
    secret = "sk-or-v1-super-secret-value-123456"
    provider = OpenRouterProvider(api_key=secret, timeout_seconds=1.0)

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.side_effect = httpx.ReadTimeout("timeout")

    with patch("app.engine.generator.httpx.AsyncClient", return_value=mock_client):
        with pytest.raises(ProviderError) as exc_info:
            await provider.generate("count customers", "Table: customers")
    assert exc_info.value.code == "PROVIDER_TIMEOUT"
    assert secret not in exc_info.value.message

    assert secret not in redact_text(
        f"Bearer {secret} postgresql://user:pass@host/db", secrets=(secret,)
    )
