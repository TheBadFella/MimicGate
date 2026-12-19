# ChatGPT Model Switching

MimicGate supports browser-backed ChatGPT model switching. When a request includes
a configured model id, MimicGate opens the ChatGPT model picker, selects the
matching model and effort, waits for confirmation, and then sends the prompt.

On the ChatGPT UI checked on December 4, 2026, the composer button shows the
current effort (inside a conversation it can also show the version, such as
`6 Extra High`). Its menu has **Select model** (`Latest`, `GPT-6.2`, `GPT-6`,
and `GPT-5.6`, marked as leaving on December 23, on the checked account) and a
**Power** slider with five positions: `Instant`, `Medium`, `High`,
`Extra High`, and a top level that was locked on the checked account. Model
availability and the number of Power levels vary by account and plan.
MimicGate also keeps the older Advanced/Configure picker fallbacks.

## Quick Use

OpenAI-compatible request:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer dummy123" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-6.2",
    "reasoning_effort": "high",
    "messages": [{"role": "user", "content": "Say which mode you are using."}]
  }'
```

For `/v1/responses`, use the same base model with `"reasoning": {"effort": "high"}`.
Clients normally send these fields from their saved model and reasoning settings;
users do not need to edit JSON for each request.

Native request:

```bash
curl http://localhost:8000/chat \
  -H "Authorization: Bearer dummy123" \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-6", "message": "Hello from a selected model."}'
```

List configured and discovered model ids:

```bash
curl http://localhost:8000/v1/models -H "Authorization: Bearer dummy123"
```

The model list advertises base models rather than a separate entry for each
reasoning effort. For example, select `gpt-6.2` and send `reasoning_effort` instead
of choosing `gpt-6.2-high` from the list. Distinct Pro entries remain listed.

Existing effort-suffixed ids still work, including older ids such as
`gpt-5.5-thinking`. Clients without a reasoning setting can continue sending
these ids, although they no longer appear in `/v1/models` when their base model
is also listed. A standalone configured model remains listed even if its name
ends in an effort label.
Ollama's model list and effort profiles remain unchanged.

An explicit `reasoning_effort` overrides the configured effort for a base model.
Without it, configured models use `CHATGPT_MODEL_SETTINGS`; `mimicgate-browser`
preserves the browser selection unless a default model is configured. Keep
legacy suffixed requests free of a conflicting effort field: configured aliases
use the explicit field when supplied, while dynamically resolved suffixes take
precedence over that field. This compatibility behavior is unchanged.

Requested effort is mapped to the available browser controls, using the nearest
available level when necessary. The API field does not create effort levels
that the account's picker does not offer.

## Configuration

`CHATGPT_MODEL_ALIASES` maps public API ids to visible ChatGPT **Model** labels:

```env
CHATGPT_MODEL_ALIASES=gpt-6.2=GPT-6.2,gpt-6=GPT-6
```

Format:

```text
public_id=Primary UI Label|Alternate UI Label|Another Alternate
```

`CHATGPT_MODEL_SETTINGS` maps those ids to a **Power** level (or the **Effort**
submenu on older layouts):

```env
CHATGPT_MODEL_SETTINGS=gpt-6.2=Instant,gpt-6.2-medium=Medium,gpt-6.2-high=High,gpt-6.2-extra-high=Extra High,gpt-6.2-pro=Pro,gpt-6=Instant,gpt-6-medium=Medium,gpt-6-high=High,gpt-6-extra-high=Extra High,gpt-6-pro=Pro
```

These are the built-in defaults. The built-in aliases also accept the bare names
`Instant`, `Thinking` (High), and `Pro` as GPT-6.2 requests. Ids that are no longer listed, such as
`gpt-5.6-sol` or `gpt-5.5-thinking` (GPT-5.5 + High), still resolve and are
selected when the account's picker still offers that version.

### Power levels

MimicGate selects Power levels by position: `Instant` (or `low`), `Medium`,
`High`, and `Extra High` (`xhigh`) are the first four. `Pro`, `max`, and `ultra`
select the top position, whatever ChatGPT names it. After moving the slider,
MimicGate reads the level name from the slider's own description and uses it to
confirm the switch. If the slider cannot reach the requested position, for
example because the top level is locked or its usage limit was reached,
MimicGate logs a warning and, as for any failed switch, continues with the
current selection unless `CHATGPT_MODEL_SWITCH_STRICT=true`. An account whose
slider has only four positions maps `Pro`, `max`, and `ultra` to `Extra High`.

If a request uses `mimicgate-browser`, MimicGate keeps the current browser-selected
model unless `CHATGPT_DEFAULT_MODEL` is set:

```env
CHATGPT_DEFAULT_MODEL=gpt-6.2-high
```

By default, if a configured model is not visible in the account's picker, MimicGate
logs the visible options and continues with the currently selected browser
model. To fail the request instead:

```env
CHATGPT_MODEL_SWITCH_STRICT=true
```

`CHATGPT_MODEL_SWITCH_TIMEOUT` is measured in milliseconds and controls how long
MimicGate waits for the selected model label to appear after clicking an option.
For example:

```env
CHATGPT_MODEL_SWITCH_TIMEOUT=10000  # 10 seconds
```

Do not set `CHATGPT_MODEL_SWITCH_TIMEOUT=1` expecting one second; that is 1 ms.

## Per-app reasoning defaults

Apps that do not send reasoning effort can use a default configured in MimicGate:

```env
CHATGPT_APP_REASONING_EFFORTS=karakeep=medium,paperlessgpt=high,linkwarden=low,mealie=medium
```

The app name comes from the URL path. For example, requests to
`http://mimicgate:8000/paperlessgpt/v1/chat/completions` use `high`, while requests
to `/karakeep/v1/chat/completions` use `medium`. Each app can keep sending a base
model such as `gpt-6.2`; model selection remains separate from effort.

Set this variable on the MimicGate container and recreate it after changing the
value. The supplied Compose file passes it through from the host environment.
Other Compose files must include it under the MimicGate service's `environment`.
The apps themselves do not need a reasoning setting.

Defaults apply to app-scoped Chat Completions and Responses, including streamed
and asynchronous chat requests. They also apply to image attachments sent in
those requests. They do not apply to image-generation, native `/chat`, or Ollama
routes, or to other providers.

Explicit request effort (`reasoning_effort` for Chat Completions or
`reasoning.effort` for Responses) takes precedence. Legacy effort-suffixed model
IDs and Pro selections retain their existing behavior. A legacy effort-suffixed
`CHATGPT_DEFAULT_MODEL` also retains its behavior when a browser alias is used.
Avoid sending contradictory model suffixes and explicit effort fields.

Plain `/v1/...` requests and unknown app names keep the existing effort defaults.
An empty variable leaves behavior unchanged. Matching is case-insensitive;
app names use letters, digits, dots, underscores, or hyphens. Malformed entries,
unknown effort values, and duplicate app names fail validation at startup.
Effort is mapped to the account's available browser controls as usual.

## Notes

- Model availability depends on the logged-in ChatGPT account and plan. Free/Go
  accounts may show Luna and a Think control instead of these controls.
- MimicGate uses **Select model** and **Power** on the current picker, and only
  tries the older **Show advanced options**, **Model**, and **Effort** controls
  when **Select model** is missing.
- UI labels change over time. Update `CHATGPT_MODEL_ALIASES` when ChatGPT
  renames picker items.
- The CLI also supports `/model <name>`, which changes the model id sent to the
  API for later messages.
- Issue #8 is implemented by `src/chatgpt/model_registry.py` and
  `ChatGPTClient.ensure_model()`.

---

# Google Gemini Model Switching

When `PROVIDER=gemini`, MimicGate supports browser-backed model switching for Google Gemini (`https://gemini.google.com`).

MimicGate opens Gemini's model picker (the composer button labelled `Selected model: ...`) to select the requested model tier before submitting the prompt. The picker checked on December 19, 2026 lists `Auto`, `Helium` (Everyday help) and `Neon` (Deeper analysis), plus a separate **Thinking level** submenu (`Low`, `Medium`, `High`). The December 4, 2026 picker showed `4 Hydrogen` in the Everyday help row and also offered `4 Carbon`. Names and availability vary by Google account and plan. A request's reasoning effort sets the Thinking level (`low` and below select Low, `medium` selects Medium, `high` and above select High); see the [Gemini provider guide](GEMINI_PROVIDER_GUIDE.md#reasoning-effort).

## Available Gemini Models

| Public Model ID | Menu Label | Description |
| :--- | :--- | :--- |
| `gemini-browser` | *(Active model)* | Preserves whichever model is currently selected in the browser UI. |
| `gemini-auto` | `Auto` | Lets Gemini pick a mode for each prompt. |
| `gemini-4-hydrogen` | `4 Hydrogen` or `Helium` (Everyday help) | Everyday mode. Selects the Everyday help row under either name. |
| `gemini-4-neon` | `4 Neon` (Deeper analysis) | Deeper analysis mode. |
| `gemini-4-carbon` | `4 Carbon` (Code & complex work) | Code and complex work. Offered as an upgrade on plans without access, so selecting it fails there. |

Earlier ids still work but are no longer listed by `/v1/models`. They map to the closest current mode:

- `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-flash`, `gemini-2.0-flash`, `gemini-1.5-flash` select the Everyday help mode (`4 Hydrogen` or `Helium`).
- `gemini-3.1-pro`, `gemini-pro`, `gemini-1.5-pro` select `4 Neon`.
- `gemini-extended-thinking` selects `4 Neon` with the **High** Thinking level.

## Configuration

### Default Model (`GEMINI_DEFAULT_MODEL`)

Sets the model selected when a request does not specify one, or when `gemini-browser` is requested:

```env
GEMINI_DEFAULT_MODEL=gemini-browser
```

Default: `gemini-browser` (preserves the model currently selected in the Gemini web UI). To lock MimicGate to a specific model regardless of what is selected in the UI:

```env
GEMINI_DEFAULT_MODEL=gemini-4-hydrogen
```

### Model Fallback Control (`GEMINI_MODEL_FALLBACK`)

Controls behavior when an application sends a model ID that is not supported by Gemini (for example, downstream apps configured with ChatGPT model names like `gpt-6.2` or `gpt-4o`):

```env
# Allow unrecognized models to fall back to GEMINI_DEFAULT_MODEL (default)
GEMINI_MODEL_FALLBACK=true

# Reject unrecognized models with HTTP 400 and log an error with supported models
GEMINI_MODEL_FALLBACK=false
```

When `GEMINI_MODEL_FALLBACK=true`, MimicGate logs a warning and routes the request to `GEMINI_DEFAULT_MODEL`.
When `GEMINI_MODEL_FALLBACK=false`, MimicGate rejects the request with HTTP 400 and logs an error listing available models.

---

## Related Documentation

- [Documentation Index](README.md): Overview of all MimicGate Gateway guides and manuals.
- [Gemini Provider Guide](GEMINI_PROVIDER_GUIDE.md): Dedicated Gemini setup, models, and features.
- [API Reference](API_REFERENCE.md): Complete endpoint specifications and parameters.
- [Environment Variables](ENVIRONMENT_VARIABLES.md): Full reference of model configuration variables.
- [Installation & Setup Guide](INSTALLATION_AND_SETUP.md): Getting started with MimicGate.
