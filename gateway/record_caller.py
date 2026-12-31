"""把呼叫端位址寫進每個請求的用量紀錄，就像 LiteLLM 自己對 chat 請求所做的那樣。

成功的請求走 `litellm_metadata` 的路由（如 `/v1/responses`、`/v1/messages`）時會遺失它：LiteLLM 把位址記在 `metadata`，紀錄卻取自 `litellm_metadata`，兩者之間只搬金鑰的
欄位。`/v1/documents` 從來沒有位址，還會採用呼叫端自己寫在主體裡的值。gateway/run.sh 讓 LiteLLM 在 worker
啟動時、回應任何請求前執行 `install`。
"""
import inspect
import sys
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

FIELD = "requester_ip_address"


def expect(function: Callable[..., Any], *names: str) -> inspect.Signature:
    """`function` 的簽章；新版 LiteLLM 不再接受 `names` 時，啟動時就報錯。"""
    signature = inspect.signature(function)
    if not set(names) <= signature.parameters.keys():
        raise RuntimeError(f"LiteLLM's {function.__name__} has changed: usage records would lose the caller's address")
    return signature


def carry_address(helpers: Any) -> None:
    """用於紀錄取自 `litellm_metadata` 的路由。閘道記下的值取代呼叫端可能寫在 `litellm_metadata` 的值。"""
    merge = helpers.add_missing_spend_metadata_to_litellm_metadata
    expect(merge, "litellm_metadata", "metadata")

    def merged(litellm_metadata: MutableMapping[str, Any], metadata: Mapping[str, Any]) -> Any:
        result = merge(litellm_metadata, metadata)
        if FIELD in metadata:
            result[FIELD] = metadata[FIELD]
        return result

    helpers.add_missing_spend_metadata_to_litellm_metadata = merged


def note_address(endpoints: Any) -> None:
    """用於 `/v1/documents`。`request.client` 是 LiteLLM 自己為其他路由記錄的值。"""
    prepare = endpoints.init_kwargs_for_pass_through_endpoint
    signature = expect(prepare, "request")

    def prepared(*args: Any, **kwargs: Any) -> Any:
        result = prepare(*args, **kwargs)
        client = signature.bind(*args, **kwargs).arguments["request"].client
        result["litellm_params"]["metadata"][FIELD] = client.host if client else ""
        return result

    endpoints.init_kwargs_for_pass_through_endpoint = staticmethod(prepared)


def keep_in_failures(module: Any) -> None:
    """用於失敗的 `/v1/documents` 請求：它的紀錄取自請求最上層（呼叫端的主體也在那裡），而不是 `note_address`
    填入的內容。"""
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
