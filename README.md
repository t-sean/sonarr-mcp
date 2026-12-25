# Sonarr MCP

Set `SONARR_URL` to the Sonarr server URL and `SONARR_API_KEY` to its API key.
`MCP_HOST` and `MCP_PORT` control the HTTP listener (defaults: `localhost` and
`8787`); use `0.0.0.0` as the host when clients connect from another container.

Sonarr requests use connection and read-inactivity timeouts, in seconds:
`SONARR_CONNECT_TIMEOUT` (default `3.05`) and `SONARR_READ_TIMEOUT` (default
`20`). Both must be positive finite numbers. These are not a total request
deadline: DNS resolution, multiple connection attempts, or a response that
continues sending data can take longer. Set the client timeout with sufficient
headroom and investigate Sonarr connectivity and logs if requests are slow.

Upstream failures are returned as MCP tool errors rather than empty results.
No automatic retries are performed. A failed or timed-out change may already
have been applied; check Sonarr before retrying it.

Run focused tests with `uv run --locked python -m unittest discover -s tests`.