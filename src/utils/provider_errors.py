"""HTTP statuses for errors from LLM and embedding providers (OpenAI, Gemini, IDUN).

401 and 403 from RAGdoll mean the caller is not logged in or not allowed. A provider
rejecting an API key is something else, and must not look like it: clients such as
RAGdollConfig log the user out on any 401. So a provider's 401 or 403 becomes:

- 400 where the caller checks a key it just entered (listing a provider's models):
  the key is wrong and the caller can fix it;
- 502 where RAGdoll used an agent's stored key on the caller's behalf (chat): the
  agent's configuration is broken, not the caller's request.

Other provider statuses (402 payment, 429 rate limit, ...) keep their meaning.
"""

from typing import Literal


PROVIDER_REJECTED_STATUSES = frozenset({401, 403})


def provider_error_status(
    status_code: int, *, key_from: Literal["caller", "agent"]
) -> int:
    """The status to answer with for a provider error that carried `status_code`."""
    if status_code in PROVIDER_REJECTED_STATUSES:
        return 400 if key_from == "caller" else 502
    return status_code
