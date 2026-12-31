"""哪些金鑰能到 /v1/documents：gateway/documents_access.py 之後的 LiteLLM 路由檢查。

在鎖定版本的 LiteLLM 裡執行，不需資料庫。需要 gateway/.venv（scripts/setup.sh），沒有時略過。
"""
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / "gateway/.venv/bin/python"

CHECK = """
from starlette.requests import Request
from litellm.proxy._types import UserAPIKeyAuth
from litellm.proxy.auth.route_checks import RouteChecks
import documents_access

documents_access.install()

def allowed(routes, path, query=""):
    request = Request({"type": "http", "method": "GET", "path": path, "headers": [], "query_string": query.encode()})
    key = UserAPIKeyAuth(allowed_routes=routes, user_id="alice")
    try:
        RouteChecks.is_virtual_key_allowed_to_call_route(route=path, valid_token=key, request=request)
        RouteChecks.non_proxy_admin_allowed_routes_check(None, None, path, request, key, {})
    except Exception:
        return False
    return True

for routes in ([], ["llm_api_routes"]):
    for path in ("/v1/documents/doc_x", "/v1/documents/doc_x/result", "/key/info"):
        assert allowed(routes, path), (routes, path)
    for path in ("/key/generate", "/v1/documentsx/y"):
        assert not allowed(routes, path), (routes, path)
assert not allowed(["llm_api_routes"], "/key/info", "key=sk-another")
assert allowed(["llm_api_routes"], "/user/info", "user_id=alice")
for query in ("", "user_id=bob", "user_id=alice&user_id=bob"):
    assert not allowed(["llm_api_routes"], "/user/info", query), query
for path in ("/v1/documents/doc_x", "/key/info"):
    assert not allowed(["/v1/chat/completions"], path), path
"""


@unittest.skipUnless(PYTHON.exists(), "the gateway is not installed (scripts/setup.sh)")
class DocumentsAccess(unittest.TestCase):
    def test_every_key_that_calls_the_api_reaches_documents(self):
        run = subprocess.run([str(PYTHON), "-c", CHECK], capture_output=True, text=True, timeout=120,
                             env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "gateway"),
                                  "LITELLM_LOCAL_MODEL_COST_MAP": "True"})
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
