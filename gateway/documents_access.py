"""能呼叫 API 的金鑰就能使用文件 API，金鑰上沒有任何要開通的項目。

/v1/documents 是 `auth: false` 的 pass-through（見 config.yaml），LiteLLM 只放行完全相符的路徑，子路徑仍照一般路徑驗證，
卻不把它們算作 API 呼叫：沒有逐一列出路徑的金鑰一律被拒。這裡補上兩件事：
1. 把 /v1/documents 列為 LiteLLM 自己的 pass-through 那一類，任何能呼叫模型的金鑰都可用。
2. 只限呼叫 API 的金鑰（Admin UI 的「LLM API」類型）也能讀自己的 /key/info 與 /user/info：文件服務靠它們知道
   擁有者與可用模型。
刻意收緊成只能呼叫特定路徑的金鑰維持原樣。
"""
import sys


def install() -> None:
    LiteLLMRoutes = sys.modules["litellm.proxy._types"].LiteLLMRoutes
    RouteChecks = sys.modules["litellm.proxy.auth.route_checks"].RouteChecks

    LiteLLMRoutes.mapped_pass_through_routes.value.append("/v1/documents")
    original = RouteChecks.is_virtual_key_allowed_to_call_route

    def reads_itself(route, key, request):
        if request is None or request.method != "GET" or "llm_api_routes" not in (key.allowed_routes or []):
            return False
        query = dict(request.query_params)
        # /key/info 不帶參數、/user/info 只帶自己的 user_id，回的才只是呼叫端自己的紀錄
        return (route == "/key/info" and not query) or (route == "/user/info" and query == {"user_id": key.user_id})

    def check(route, valid_token, request=None):
        return (reads_itself(route, valid_token, request)
                or original(route=route, valid_token=valid_token, request=request))

    RouteChecks.is_virtual_key_allowed_to_call_route = staticmethod(check)
