"""Small JSON worker entrypoint loaded only inside the configured OCI sandbox."""
from __future__ import annotations

import argparse
import builtins
import importlib
import json
import sys
from pathlib import Path
from typing import Any


def _main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--handler", required=True)
    parser.add_argument("--imports", required=True)
    parser.add_argument("--input-count", required=True, type=int)
    args = parser.parse_args()
    allowed = frozenset(args.imports.split(","))
    if not any(args.module == name or args.module.startswith(name + ".") for name in allowed):
        raise ValueError("worker module is absent from the import allowlist")

    original_import = builtins.__import__

    def allowed_module(name: str) -> bool:
        return any(name == entry or name.startswith(entry + ".") for entry in allowed)

    def allowlisted_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            package = (globals or {}).get("__package__")
            if not package:
                raise ImportError("relative import without a package is denied")
            absolute_name = importlib.util.resolve_name("." * level + name, package)
        else:
            absolute_name = name
        if not allowed_module(absolute_name):
            raise ImportError(f"module {absolute_name!r} is outside the research import allowlist")
        return original_import(name, globals, locals, fromlist, level)

    # The container is the security boundary. This import guard is defense in depth
    # for declared workers and is deliberately installed before importing that worker.
    builtins.__import__ = allowlisted_import
    try:
        module = importlib.import_module(args.module)
        handler = getattr(module, args.handler, None)
        if not callable(handler):
            raise ValueError("requested worker handler is not callable")
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("worker payload must be a JSON object")
        context = {
            "input_files": [f"/sandbox/inputs/{index}" for index in range(args.input_count)
                            if Path(f"/sandbox/inputs/{index}").is_file()],
            "scratch_dir": "/sandbox/scratch",
        }
        result: Any = handler(payload, context)
        sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False))
        sys.stdout.write("\n")
        return 0
    finally:
        builtins.__import__ = original_import


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except Exception as exc:  # stderr is output-capped by the host runner
        sys.stderr.write(f"sandbox worker error: {type(exc).__name__}: {exc}\n")
        raise SystemExit(2) from None
