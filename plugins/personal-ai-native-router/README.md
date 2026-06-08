# Personal AI-native Router Plugin

Conservative Hermes gateway pre-dispatch hook for Jongyun's Personal AI-native layer.

## Purpose

Connect authorized Telegram DM messages to:

- `/home/ubuntu/.hermes/scripts/personal_ai_native_conversation_router.py`
- `capture` route → Personal AI-native capture inbox/action queue
- `status` route → Personal AI-native action status updater/outcome ledger

## Safety contract

The plugin consumes a message only when all conditions are true:

1. Gateway message is user-originated, not internal.
2. Platform is enabled for the plugin; default: `telegram` only.
3. Chat type is `dm`; groups/channels fall through.
4. User is already authorized by the normal gateway authorization check.
5. Message is normal text and not a slash command.
6. Router returns high-confidence `capture` or `status`.
7. Router execution succeeds.

Everything else returns `{"action": "allow"}` and continues to the normal Hermes assistant flow.

## Configuration

Enable with:

```bash
hermes plugins enable personal-ai-native-router
hermes gateway restart
```

Current expected `plugins.enabled` includes:

```yaml
plugins:
  enabled:
    - image_gen/openai-codex
    - personal-ai-native-router
    - web/ddgs
```

Optional environment overrides:

- `HERMES_PERSONAL_AI_NATIVE_ROUTER_ENABLED=false` disables the hook.
- `HERMES_PERSONAL_AI_NATIVE_ROUTER_PLATFORMS=telegram` controls allowed platforms.
- `HERMES_PERSONAL_AI_NATIVE_ROUTER_MIN_CONFIDENCE=0.88` controls consume threshold.
- `HERMES_PERSONAL_AI_NATIVE_ROUTER_NO_REFRESH=true` keeps hook latency low.
- `HERMES_PERSONAL_AI_NATIVE_ROUTER_TIMEOUT=20` bounds router subprocess runtime.
- `HERMES_PERSONAL_AI_NATIVE_ROUTER_SCRIPT=/path/to/router.py` overrides script path.

## Verification

```bash
cd /home/ubuntu/.hermes/hermes-agent
uv run --with pytest-timeout --with pytest-asyncio pytest -q \
  tests/plugins/test_personal_ai_native_router_plugin.py \
  tests/gateway/test_pre_gateway_dispatch.py

venv/bin/python - <<'PY'
from hermes_cli.plugins import get_plugin_manager
m=get_plugin_manager(); m.discover_and_load(force=True)
print([p for p in m.list_plugins() if p['key']=='personal-ai-native-router'])
print(len(m._hooks.get('pre_gateway_dispatch', [])))
PY

hermes gateway restart
hermes gateway status
```
