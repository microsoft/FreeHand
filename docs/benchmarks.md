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

A benchmark session has no context window recorded, so the status line shows the context size without `/ <window>`.

The adapter validates and writes ATIF v1.7 to `trajectory.json` alongside the native logs. The downloaded `harness`
directory can also be exported with `freehand sessions export --session-dir <directory> --format atif` as long as its
`.harness.trace` sibling is kept with it. Treat the exported trajectory as sensitive, just like the native logs.

To require the real validator in a development environment with Harbor installed (tested with Harbor 0.28.0), run
`FREEHAND_REQUIRE_HARBOR=1 uv run --no-sync pytest -q tests/test_atif.py`.
