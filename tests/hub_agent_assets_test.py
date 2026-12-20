#!/usr/bin/env python3
"""Focused checks for the hub's CLI install and authentication assets."""
import contextlib
import io
import json
import os
import sys
from importlib.machinery import SourceFileLoader
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.argv = ["stackwatch"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sw = SourceFileLoader("stackwatch_assets", os.path.join(ROOT, "stackwatch")).load_module()
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


installer = sw.HUB_AGENT_INSTALLER
check("https://claude.ai/install.sh" in installer and "https://chatgpt.com/codex/install.sh" in installer,
      "uses both official native installers")
check('id -un' in installer and '!= "swadmin"' in installer, "requires installer to run as swadmin")
check("claude --version" in installer and "codex --version" in installer
      and "claude login" not in installer.lower() and "codex login" not in installer.lower(),
      "verifies binaries without starting either login flow")

config = sw.hub_codex_config("https://sample-openai.openai.azure.com/openai/v1", {m: m for m in sw.DEPLOYMENTS})
check('model = "gpt-6.2-sol"' in config and 'model_provider = "azure"' in config
      and 'model_reasoning_effort = "low"' in config, "selects the requested default model")
check('base_url = "https://sample-openai.openai.azure.com/openai/v1"' in config
      and 'wire_api = "responses"' in config, "uses the Azure Responses endpoint")
check('command = "/opt/stackwatch/codex-imds-token"' in config
      and "api_key" not in config.lower() and "env_key" not in config.lower(),
      "uses command-backed auth without an API key")

catalog = json.loads(sw.hub_codex_model_catalog_json())
slugs = [model["slug"] for model in catalog["models"]]
check(slugs == ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"],
      "catalog contains exactly the three authorized models")
check("astra" not in json.dumps(catalog).lower(), "catalog has no extra model references")

calls = []


class FakeOpener:
    def open(self, request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"access_token":"synthetic-test-token"}')


auth_ns = {"__name__": "codex_imds_auth_test"}
stdout = io.StringIO()
with patch("urllib.request.build_opener", return_value=FakeOpener()):
    exec(compile(sw.HUB_CODEX_AUTH_HELPER, "<codex-imds-token>", "exec"), auth_ns)
    with contextlib.redirect_stdout(stdout):
        rc = auth_ns["main"]()
request, timeout = calls[0]
query = parse_qs(urlparse(request.full_url).query)
check(rc == 0 and stdout.getvalue() == "synthetic-test-token\n", "auth helper prints only the returned token")
check(urlparse(request.full_url).hostname == "169.254.169.254"
      and query.get("resource") == ["https://cognitiveservices.azure.com"]
      and query.get("api-version") == ["2018-02-01"]
      and request.get_header("Metadata") == "true" and timeout == 5,
      "auth helper requests a scoped token from IMDS without a proxy")

print(f"{passed} hub agent asset checks passed")
