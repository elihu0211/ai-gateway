"""Puts the address of the caller in the usage record of every request, as LiteLLM does for a chat request by itself.

A successful `/v1/ocr` lost it: LiteLLM notes the address under `metadata`, keeps the record from `litellm_metadata`
and carries only the fields of the key from one to the other. `/v1/documents` never had it, and took one that the
caller wrote in the body for it. gateway/run.sh has LiteLLM run `install` while a worker starts, before it answers.
"""
import inspect
import sys
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

FIELD = "requester_ip_address"


def expect(function: Callable[..., Any], *names: str) -> inspect.Signature:
    """The signature of `function`, or an error at startup when a new LiteLLM no longer takes `names`."""
    signature = inspect.signature(function)
    if not set(names) <= signature.parameters.keys():
        raise RuntimeError(f"LiteLLM's {function.__name__} has changed: usage records would lose the caller's address")
    return signature


def carry_address(helpers: Any) -> None:
    """For `/v1/ocr`. What the gateway noted replaces what the caller may have written in `litellm_metadata`."""
    merge = helpers.add_missing_spend_metadata_to_litellm_metadata
    expect(merge, "litellm_metadata", "metadata")

    def merged(litellm_metadata: MutableMapping[str, Any], metadata: Mapping[str, Any]) -> Any:
        result = merge(litellm_metadata, metadata)
        if FIELD in metadata:
            result[FIELD] = metadata[FIELD]
        return result

    helpers.add_missing_spend_metadata_to_litellm_metadata = merged


def note_address(endpoints: Any) -> None:
    """For `/v1/documents`. `request.client` is what LiteLLM itself records for the other routes."""
    prepare = endpoints.init_kwargs_for_pass_through_endpoint
    signature = expect(prepare, "request")

    def prepared(*args: Any, **kwargs: Any) -> Any:
        result = prepare(*args, **kwargs)
        client = signature.bind(*args, **kwargs).arguments["request"].client
        result["litellm_params"]["metadata"][FIELD] = client.host if client else ""
        return result

    endpoints.init_kwargs_for_pass_through_endpoint = staticmethod(prepared)


def keep_in_failures(module: Any) -> None:
    """For a `/v1/documents` request that failed: its record is made from the top of the request, where the body of the
    caller also is, and not from what `note_address` filled in."""
    build = module._build_passthrough_failure_request_payload
    signature = expect(build, "parsed_body", "kwargs")

    def built(*args: Any, **kwargs: Any) -> Any:
        payload = build(*args, **kwargs)
        prepared = signature.bind(*args, **kwargs).arguments.get("kwargs") or {}
        noted = prepared.get("litellm_params", {}).get("metadata", {}).get(FIELD, "")
        written = payload.get("metadata")
        payload["metadata"] = {**(written if isinstance(written, dict) else {}), FIELD: noted}
        return payload

    module._build_passthrough_failure_request_payload = built


def install() -> None:
    carry_address(sys.modules["litellm.litellm_core_utils.core_helpers"])
    documents = sys.modules["litellm.proxy.pass_through_endpoints.pass_through_endpoints"]
    note_address(documents.HttpPassThroughEndpointHelpers)
    keep_in_failures(documents)
