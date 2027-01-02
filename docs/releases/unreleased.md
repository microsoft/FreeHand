# Freehand release notes (unreleased)

## CLI updates

`install.sh` and `freehand update` now default to the latest final release on PyPI, matching automatic updates
and terminal notices. Previously, the script and manual updates of script installations followed GitHub `main`.

**Existing `install.sh` users who want to stay on `main`:** set `"update_channel": "main"` in
`~/.freehand/config.json` and run `freehand update`. The terminal will tell you when newer commits are available,
but it won't install them automatically, even with `auto_update` enabled. To follow releases, leave the key unset
or set it to `"release"`. See [Updates](../usage.md#updates).
