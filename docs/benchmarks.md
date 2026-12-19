# Benchmark runs (Harbor)

The runtime in `src/freehand/runtime/` is standard-library Python that runs on 3.9, so it can be copied into a task
container as it is. `freehand.integrations.harbor:FreehandAgent` is the Harbor adapter.

Harbor is not a dependency of Freehand; install it next to Freehand in the environment that runs the benchmark
(it needs Python 3.12 or later):

```bash
pip install git+https://github.com/microsoft/FreeHand harbor
harbor run -p tasks/<task> -a freehand.integrations.harbor:FreehandAgent -m gpt-6-astra \
  --ak reasoning_effort=high --ak api_base=http://<proxy>/v1
```

`api_base` includes `/v1`.

The adapter fixes a few settings so that runs are comparable with each other:

- one JSON response per request (no streaming) and no `prompt_cache_key`;
- the API key from the environment (`auth=api_key`), never a ChatGPT sign-in;
- flat prices for the cost in the model's status line ($10 / $1 / $50 per million input / cached input / output
  tokens), whatever the built-in price table says.

For known models, the status line shows context use and capacity, for example `context 12,000 / 272,000 tokens`.
Harbor uses the limits shipped with Freehand, so the host's local model cache cannot change a run.
The runtime also uses this limit for its [compaction fallback](config.md#optional-context-compaction).

Use `--ak context_window=131072` to match a deployment's limit. For unknown models the status line shows only
the current size. Use `--ak context_window=null` to reproduce that behavior on a known model.
