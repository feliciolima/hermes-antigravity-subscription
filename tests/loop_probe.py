"""Child-process probe: one real ``AIAgent`` turn against the plugin and a scripted fake agy.

Run by tests/test_quota_loops.py (and by hand against another checkout for a baseline):
    python loop_probe.py PLUGIN_DIR MODEL SCENARIO_JSON
The parent sets HOME, HERMES_HOME, ANTIGRAVITY_COMMAND, FAKE_AGY_* and HERMES_DISABLE_LAZY_INSTALLS=1.
Synthetic tokens only. Prints one JSON line; exit code is core's one-shot rule (failed -> 2).
"""
import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

EXPECTED_PYTHON = os.environ.get("PROBE_EXPECT_PYTHON", sys.executable)
plugin_dir, model, scenario = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3]
LABELS = ("felicioht4", "feliciorlima", "felicioht2")
PROVIDER = "antigravity-subscription-directsdk"

sys.path.insert(0, str(plugin_dir))
spec = importlib.util.spec_from_file_location(
    "antigravity_plugin_entry", plugin_dir / "__init__.py", submodule_search_locations=[str(plugin_dir)]
)
entry = importlib.util.module_from_spec(spec)
sys.modules["antigravity_plugin_entry"] = entry
spec.loader.exec_module(entry)

import accounts  # noqa: E402
import run_agent  # noqa: E402  (core's bootstrap may re-exec; the sentinel below catches it)

if sys.executable != EXPECTED_PYTHON:
    sys.exit("bootstrap relaunched")

import providers  # noqa: E402
from agent.credential_pool import load_pool  # noqa: E402
from client import AntigravityClient  # noqa: E402

providers.register_provider(entry.antigravity_profile)
for label in LABELS:
    accounts.register_account(label)
    d = accounts.account_config_dir(label)
    d.mkdir(parents=True, exist_ok=True)
    (d / "jetski-standalone-oauth-token").write_text(f"{label} placeholder-token")
pool = load_pool(PROVIDER)

with patch("model_tools.get_tool_definitions", return_value=[]), patch(
    "model_tools.check_toolset_requirements", return_value={}
), patch("agent.process_bootstrap.OpenAI"):
    agent = run_agent.AIAgent(
        api_key="placeholder", base_url="http://127.0.0.1:1/v1", quiet_mode=True,
        skip_context_files=True, skip_memory=True,
    )
agent.provider = PROVIDER
agent.api_mode = "chat_completions"
agent.model = model
agent._credential_pool = pool
first = pool.entries()[0]
agent._credential_pool_entry_id = first.id
agent.api_key = first.access_token
agent._cached_system_prompt = "Fixture only."
agent._use_prompt_caching = False
agent.compression_enabled = False
agent.save_trajectories = False
agent._swap_credential = MagicMock(return_value=True)

client = AntigravityClient()
agent.client = MagicMock()
agent.client.chat.completions.create.side_effect = lambda **kw: client._create_chat_completion(
    **{**kw, "timeout": 20}
)
streamed: list[str] = []

import agent.retry_utils as retry_utils  # noqa: E402

retry_utils.jittered_backoff = lambda *a, **k: 0.0
os.environ["HERMES_STREAM_RETRIES"] = "0"
with patch.object(agent, "_persist_session"), patch.object(agent, "_save_trajectory"), patch.object(
    agent, "_cleanup_task_resources"
), patch.object(agent, "_create_request_openai_client", return_value=agent.client), patch.object(
    agent, "_close_request_openai_client"
), patch.object(agent, "_try_activate_fallback", return_value=False) as fallback:
    result = agent.run_conversation("Synthetic test", stream_callback=streamed.append)

log = Path(os.environ["FAKE_AGY_LOG"])
rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
marked = [e.label for e in pool.entries() if e.last_status or e.last_error_reason or e.last_error_code or e.model_cooldowns]
failed = bool(result.get("failed") or result.get("partial") or result.get("completed") is False)
print("PROBE " + json.dumps({
    "dispatches": sum(1 for r in rows if "--model" in r["argv"]),
    "marked": marked,
    "swapped": agent._swap_credential.called,
    "fallback_asked": fallback.called,
    "failed": failed,
    "final": str(result.get("final_response") or ""),
    "streamed": "".join(streamed),
}))
client.close()
sys.exit(2 if failed else 0)
