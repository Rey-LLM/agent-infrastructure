# Release review fixture

From an initialized local profile, run `agentos demo --profile local` through uv. The command starts a loopback API on a temporary port, runs the two fixture agents and ordered join, prints their findings, and leaves durable result and event records in the profile.

The runtime wheel ships the [workflow JSON](../../packages/agentos-server/src/agentos_server/examples/release_review.json). The bundled release notes include migration and compatibility, with rollback and known issues marked missing by the fixture checks.

See the [quick start](../../docs/quickstart.md) to initialize a temporary profile, save the run ID, and retrieve its result and events after restart.
