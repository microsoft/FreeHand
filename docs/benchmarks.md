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
- the API key from the environment (`auth=api_key`), never a ChatGPT sign-in.

A benchmark session has no context window recorded, so the status line shows the context size without `/ <window>`.

## Cost estimates

Harbor reports the same cost estimate the runtime uses for the model's status line. Freehand applies the selected
model's rates to the token counts reported by the API, including cache reads, cache writes and long-context pricing
where applicable. It uses its built-in prices first, then `models.json` if available inside the task container.
The adapter does not copy your local price catalog into the container.

If no prices are available, Freehand uses the cost reported by the API when provided. Otherwise the session cost is
unknown (`null` in Harbor), not zero.

To reproduce the previous flat rates ($10 / $1 / $50 per million input / cached input / output tokens), add this
option to `harbor run`. Prices are in USD **per token** and override the model's rates for the entire run.
Omitting `cache_write` prices cache writes as ordinary input.

```bash
--ak 'pricing_per_token={"input":0.00001,"cached_input":0.000001,"output":0.00005}'
```
