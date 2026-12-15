"""Explicit activation of reviewed, installed single-module tools."""

import hashlib
import inspect
import sys
from importlib import metadata, util
from pathlib import Path
from typing import Annotated

from agentos.models import StrictInput
from agentos.tools import PluginManifest
from pydantic import Field

from agentos_server.broker import ToolRegistry
from agentos_server.profile import LocalProfile, LocalProfileError, _check_owned


class Approvals(StrictInput):
    plugins: Annotated[tuple[PluginManifest, ...], Field(min_length=1, max_length=8)]


def verify(spec: PluginManifest) -> metadata.EntryPoint:
    (distribution,) = metadata.distributions(name=spec.distribution)
    if distribution.version != spec.version or distribution.name != spec.distribution:
        raise ValueError("Distribution mismatch")
    (entry,) = distribution.entry_points.select(group="agentos.trusted_tools", name=spec.name)
    if entry.value != spec.entry_point or entry.module in sys.modules:
        raise ValueError("Unapproved or previously imported module")
    filename = entry.module + ".py"
    if not any(str(file) == filename for file in distribution.files or ()):
        raise ValueError("Expected an installed top-level source module")
    source = Path(str(distribution.locate_file(filename)))
    resolved = util.find_spec(entry.module)
    if (
        not resolved
        or not resolved.origin
        or source.is_symlink()
        or source.resolve(strict=True) != Path(resolved.origin).resolve(strict=True)
        or source.stat().st_size > 262144
        or hashlib.sha256(source.read_bytes()).hexdigest() != spec.source_sha256
    ):
        raise ValueError("Source mismatch")
    return entry


def activate(profile: LocalProfile, registry: ToolRegistry) -> None:
    """Verify the entire required set before importing any handler."""
    path = profile.directory / "plugins.json"
    try:
        _check_owned(path)
        with path.open("rb") as file:
            raw = file.read(16385)
        if len(raw) > 16384:
            raise ValueError("Plugin settings too large")
        specs = sorted(Approvals.model_validate_json(raw).plugins, key=lambda item: item.name)
        if len({s.name for s in specs}) != len(specs) or any(
            s.name in registry.manifests for s in specs
        ):
            raise ValueError("Duplicate tool name")
        entries = [(spec, verify(spec)) for spec in specs]
        if len({entry.module for _, entry in entries}) != len(entries):
            raise ValueError("Expected one approved handler per module")
        for spec, entry in entries:
            if entry.module in sys.modules:
                raise ValueError("Unexpected import")
            handler = entry.load()
            if not inspect.iscoroutinefunction(handler) or handler.__module__ != entry.module:
                raise ValueError("Invalid entry point")
            inspect.signature(handler).bind(object(), "operation")
            registry.register(spec, handler)
    except Exception:
        raise LocalProfileError(
            "Check the private plugins.json file and trusted tool installation."
        ) from None
