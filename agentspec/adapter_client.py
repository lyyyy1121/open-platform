"""Read-only portion of SPEC 0.2 §13.3. No harness implementation or session API."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence

from .spec02_contracts import ContractError, validate_contract, validate_descriptor


def inspect_adapter(
    command: Sequence[str], operation: str, *, timeout: float = 10
) -> dict:
    """Invoke an explicitly selected adapter's describe/probe with a JSON empty input.

    This inspects claims only. It does not certify harness support, execute a task,
    obtain credentials or expose untrusted diagnostic output in exceptions.
    """
    if (
        isinstance(command, (str, bytes))
        or not command
        or not all(isinstance(x, str) and x for x in command)
    ):
        raise ValueError("command must be a nonempty argument list")
    if operation not in {"describe", "probe"}:
        raise ValueError(
            "Only describe/probe are implemented; build/collect invocation is deferred"
        )
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    # Do not forward arbitrary token-bearing environment variables to inspection.
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "PATHEXT",
            "LANG",
            "LC_ALL",
        }
    }
    try:
        result = subprocess.run(
            [*command, operation],
            input="{}\n",
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
            timeout=timeout,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise ContractError(
            f"Adapter {operation} failed: {type(error).__name__}"
        ) from None
    try:

        def reject_constant(_):
            raise ValueError("Non-JSON numeric value")

        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("Duplicate JSON member")
                value[key] = item
            return value

        payload = json.loads(
            result.stdout,
            parse_constant=reject_constant,
            object_pairs_hook=unique_object,
        )
    except ValueError:
        raise ContractError(
            "Adapter stdout must contain exactly one valid JSON document"
        ) from None
    if result.returncode:
        validate_contract(payload, "adapter-wire.schema.json", "error")
        raise ContractError(
            "Adapter returned a nonzero exit status with an error document"
        )
    if operation == "describe":
        validate_descriptor(payload)
    else:
        validate_contract(payload, "adapter-wire.schema.json", "probeOutput")
    return payload
