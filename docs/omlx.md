# oMLX on Apple Silicon

[oMLX](https://github.com/jundot/omlx#quickstart) serves local models through OpenAI-compatible Chat Completions.
Start oMLX on `127.0.0.1`, load a chat model, and set an API key in its admin settings. Use the model ID
shown by oMLX. An alias can differ from the checkpoint name.

Save the oMLX key at Freehand's hidden prompt:

```bash
freehand login --key-env OMLX_API_KEY
```

Use this example to set the default for new sessions in [Freehand's config](config.md#configjson):

```json
{
  "provider": "openai-chat",
  "api_base": "http://127.0.0.1:8000/v1",
  "auth": "api_key",
  "api_key_env": "OMLX_API_KEY",
  "model": "Qwen4-35B-A3B-oQ4e-mtp"
}
```

Replace `8000` if your oMLX server uses a different port. If you already use a gateway, use a separate
[`FREEHAND_HOME`](config.md#environment-variables) for the login and config in this example. Run `freehand`
from a project folder, or check the connection with `freehand -p 'Reply with exactly OMLX_OK.'`

## Optional Qwen4 settings

The example model is [MLX Community's Qwen4 checkpoint](https://huggingface.co/mlx-community/Qwen4-35B-A3B-oQ4e-mtp).
Use an oMLX release that supports it and review the model card's Trust Remote Code requirement. Enable Lightning MTP
and SSD N-gram Offload in oMLX if your checkpoint and runtime support them. The model card lists about 20.9 GiB
of weights in memory with offload enabled, plus KV cache and runtime buffers.

For a long-context profile, set the server's limits to match your hardware and add these fields to the same Freehand
config. Keep Freehand's context window and output limit within the limits configured in oMLX. Thinking tokens count
toward the output limit, so lower the thinking budget too if you lower the output limit.

```json
{
  "context_window": 1048576,
  "max_output_tokens": 393216,
  "reasoning_effort": "high",
  "send_reasoning": true,
  "request_extra": {
    "thinking_budget": 262144,
    "temperature": 1.0,
    "top_p": 0.95,
    "top_k": 20,
    "min_p": 0.0,
    "presence_penalty": 0.0,
    "repetition_penalty": 1.0,
    "chat_template_kwargs": {
      "enable_thinking": true,
      "preserve_thinking": true
    }
  }
}
```
