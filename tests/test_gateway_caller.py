"""Tests for gateway/record_caller.py. Standard library only: python3 -m unittest discover -s tests"""
import pathlib
import sys
import types
import unittest
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "gateway"))
import record_caller  # noqa: E402

CALLER, FORGED = "203.0.113.7", "198.51.100.1"


def request(host: str | None) -> Any:
    return types.SimpleNamespace(client=types.SimpleNamespace(host=host) if host else None)


class Ocr(unittest.TestCase):
    def merge(self, litellm_metadata: dict[str, Any], metadata: dict[str, Any]) -> Any:
        def add_missing(litellm_metadata: Any, metadata: Any) -> Any:  # as LiteLLM's: only the fields of the key
            litellm_metadata.update({k: v for k, v in metadata.items() if "user_api_key" in k})
            return litellm_metadata

        helpers = types.SimpleNamespace(add_missing_spend_metadata_to_litellm_metadata=add_missing)
        record_caller.carry_address(helpers)
        return helpers.add_missing_spend_metadata_to_litellm_metadata(litellm_metadata, metadata)

    def test_the_address_the_gateway_noted_is_carried_over(self):
        noted = {"user_api_key": "hash", "requester_ip_address": CALLER, "other": 1}
        for written in ({}, {"requester_ip_address": FORGED}):
            self.assertEqual(self.merge({"model_group": "pp-ocr", **written}, noted),
                             {"model_group": "pp-ocr", "user_api_key": "hash", "requester_ip_address": CALLER})

    def test_none_is_made_up(self):
        self.assertEqual(self.merge({}, {"user_api_key": "hash"}), {"user_api_key": "hash"})


class Documents(unittest.TestCase):
    def setUp(self):
        class Helpers:
            @staticmethod
            def init_kwargs_for_pass_through_endpoint(request: Any, user_api_key_dict: Any, body: Any = None) -> Any:
                return {"litellm_params": {"metadata": {"user_api_key": user_api_key_dict, **(body or {})}}}

        self.helpers = Helpers
        record_caller.note_address(Helpers)

    def test_the_address_is_that_of_the_connection_not_of_the_body(self):
        for body in (None, {"requester_ip_address": FORGED}):
            for host, expected in ((CALLER, CALLER), (None, "")):
                kwargs = self.helpers.init_kwargs_for_pass_through_endpoint(
                    request=request(host), user_api_key_dict="hash", body=body)
                self.assertEqual(kwargs["litellm_params"]["metadata"],
                                 {"user_api_key": "hash", "requester_ip_address": expected})
        kwargs = self.helpers().init_kwargs_for_pass_through_endpoint(request(CALLER), "hash")  # by position
        self.assertEqual(kwargs["litellm_params"]["metadata"]["requester_ip_address"], CALLER)


class FailedDocuments(unittest.TestCase):
    def payload(self, body: dict[str, Any], kwargs: dict[str, Any] | None) -> Any:
        def build(parsed_body: Any, kwargs: Any, logging_obj: Any) -> Any:
            return {**parsed_body, **(kwargs or {})}

        module = types.SimpleNamespace(_build_passthrough_failure_request_payload=build)
        record_caller.keep_in_failures(module)
        return module._build_passthrough_failure_request_payload(parsed_body=body, kwargs=kwargs, logging_obj=None)

    def test_a_failure_has_the_noted_address_and_never_the_written_one(self):
        noted = {"litellm_params": {"metadata": {"requester_ip_address": CALLER}}}
        forged = {"metadata": {"requester_ip_address": FORGED, "case": "a"}}
        self.assertEqual(self.payload({}, noted)["metadata"], {"requester_ip_address": CALLER})
        self.assertEqual(self.payload(forged, noted)["metadata"], {"requester_ip_address": CALLER, "case": "a"})
        for body in ({}, {"metadata": "text"}, {"metadata": {"requester_ip_address": FORGED}}):
            self.assertEqual(self.payload(body, None)["metadata"], {"requester_ip_address": ""})


class Upgrade(unittest.TestCase):
    def test_a_changed_litellm_does_not_start(self):
        changed = types.SimpleNamespace(add_missing_spend_metadata_to_litellm_metadata=lambda one, two: one,
                                        init_kwargs_for_pass_through_endpoint=lambda scope: scope,
                                        _build_passthrough_failure_request_payload=lambda body: body)
        for attach in (record_caller.carry_address, record_caller.note_address, record_caller.keep_in_failures):
            with self.assertRaises(RuntimeError):
                attach(changed)


if __name__ == "__main__":
    unittest.main()
