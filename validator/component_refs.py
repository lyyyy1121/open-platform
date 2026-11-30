"""Static, explicit component selection and typed parameter binding. No package I/O."""

import copy
import re

SINGLETONS = ("instructions", "memory", "rag", "harness", "context", "sandbox")
NAMED = {
    "skills": "name",
    "tools": "name",
    "hooks": "id",
    "guardrails": "name",
    "agents": "name",
}
PROTECTED = {
    "name",
    "id",
    "ref",
    "use",
    "uses",
    "provider",
    "adapter",
    "runtime",
    "callable",
    "command",
    "url",
    "credential_ref",
    "cred_id",
    "parameters",
    "result_schema",
    "io",
    "plugin",
    "spec_version",
    "version",
}


def exported(exports, key):
    kind, _, name = key.partition("/")
    declaration = exports.get(kind)
    return (
        declaration is True
        if not name
        else isinstance(declaration, list) and name in declaration
    )


def export_components(spec):
    """Extract in-memory definitions; bundle file loading remains a future builder job."""
    available = {k: spec[k] for k in SINGLETONS if k in spec}
    for kind in ("memory", "rag"):
        for name, item in spec.get(kind, {}).get("instances", {}).items():
            available[kind + "/" + name] = item
    for kind, values, field in (
        ("skills", spec.get("skills", []), "name"),
        ("tools", spec.get("tools", {}).get("functions", []), "name"),
        ("tools", spec.get("tools", {}).get("builtins", []), "name"),
        ("hooks", spec.get("runtime", {}).get("hooks", []), "id"),
        ("guardrails", spec.get("guardrails", {}).get("policies", []), "name"),
        ("agents", spec.get("agents", []), "name"),
    ):
        for value in values:
            if isinstance(value, dict) and field in value:
                available[kind + "/" + value[field]] = value
            elif kind == "tools" and isinstance(value, str):
                available[kind + "/" + value] = value
    available.update(
        ("mcp/" + name, value) for name, value in spec.get("mcp", {}).items()
    )
    exports = spec.get("plugin", {}).get("exports", {})
    return {
        key: copy.deepcopy(value)
        for key, value in available.items()
        if exported(exports, key)
    }


def pointer_parent(value, pointer):
    tokens = [s.replace("~1", "/").replace("~0", "~") for s in pointer[1:].split("/")]
    if not pointer.startswith("/") or any(
        re.search(r"~(?![01])", s) for s in pointer.split("/")
    ):
        raise ValueError("binding path must be an existing JSON Pointer")
    structural = tokens[: tokens.index("config")] if "config" in tokens else tokens
    if set(structural) & PROTECTED:
        raise ValueError(
            "binding cannot replace component identity, implementation, credentials or contracts"
        )
    current = value
    for token in tokens[:-1]:
        if isinstance(current, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", token):
                raise ValueError(
                    "binding array index must be a nonnegative canonical integer"
                )
            current = current[int(token)]
        else:
            current = current[token]
    final = tokens[-1]
    if isinstance(current, list):
        if not re.fullmatch(r"0|[1-9][0-9]*", final):
            raise ValueError(
                "binding array index must be a nonnegative canonical integer"
            )
        final = int(final)
    current[final]  # Only replacement; never implicit insertion or append.
    return current, final


def protected_fields(value, path=()):
    result = {}
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "config":
                continue
            if key in PROTECTED:
                result[path + (key,)] = item
            else:
                result.update(protected_fields(item, path + (key,)))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            result.update(protected_fields(item, path + (i,)))
    return result


def bind_inputs(
    validator, schema, bindings, components, exports, supplied, loc, *, author=False
):
    """Validate the public input contract and replace only declared component fields."""
    components = copy.deepcopy(components)
    schema = copy.deepcopy(schema)
    before = len(validator.report.errors)
    validator.json_schema(schema, loc + ".inputs")
    if len(validator.report.errors) > before:
        return components, {}
    if (
        schema.get("type", "object") != "object"
        or schema.get("additionalProperties", False) is not False
    ):
        validator.error(loc, "package inputs must be a closed object schema")
        return components, {}
    schema.setdefault("type", "object")
    schema.setdefault("additionalProperties", False)
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return components, {}
    values = {
        k: copy.deepcopy(p["default"])
        for k, p in properties.items()
        if isinstance(p, dict) and "default" in p
    }
    values.update(copy.deepcopy(supplied))
    for key in supplied.keys() - properties.keys():
        validator.error(loc + ".with", f"undeclared package input {key!r}")
    for key in properties:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            validator.error(loc, "package input names must be identifiers")
    for i, b in enumerate(bindings):
        if b["input"] not in properties:
            validator.error(
                loc + f".bindings[{i}]", "binding references an undeclared input"
            )
    bound = {b["input"] for b in bindings}
    for key in properties.keys() - bound:
        validator.error(loc, f"input {key!r} has no declared binding")
    from jsonschema import Draft202012Validator
    from referencing.exceptions import Unresolvable

    check_schema = copy.deepcopy(schema)
    if author:
        check_schema.pop("required", None)
    try:
        errors = list(
            Draft202012Validator(check_schema, registry=validator.registry).iter_errors(
                values
            )
        )
    except Unresolvable as exc:
        validator.error(loc + ".with", f"unresolved schema reference: {exc}")
        return components, values
    for error in errors:
        validator.error(loc + ".with", error.message)
    if errors:
        return components, values
    destinations = []
    for i, b in enumerate(bindings):
        path = loc + f".bindings[{i}]"
        target, pointer = b["target"], b["path"]
        if not exported(exports, target):
            validator.error(path, "binding target is not an exported component")
            continue
        if target not in components:
            validator.error(
                path, "binding requires an inline exported component definition"
            )
            continue
        if any(
            t == target
            and (
                p == pointer
                or p.startswith(pointer + "/")
                or pointer.startswith(p + "/")
            )
            for t, p in destinations
        ):
            validator.error(path, "overlapping input binding destinations")
            continue
        destinations.append((target, pointer))
        try:
            parent, key = pointer_parent(components[target], pointer)
            if b["input"] in values:
                replacement = values[b["input"]]
                tokens = [
                    s.replace("~1", "/").replace("~0", "~")
                    for s in pointer[1:].split("/")
                ]
                if "config" not in tokens and protected_fields(
                    parent[key]
                ) != protected_fields(replacement):
                    raise ValueError(
                        "binding cannot replace an ancestor of protected identity or contract fields"
                    )
                parent[key] = copy.deepcopy(replacement)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            validator.error(path, "invalid binding destination: " + str(exc))
    return components, values


def slots(spec):
    for kind in SINGLETONS:
        if kind in spec:
            yield spec, kind, kind, None
            if kind in ("memory", "rag") and isinstance(spec[kind], dict):
                for name in spec[kind].get("instances", {}):
                    yield spec[kind]["instances"], name, kind, None
    for key in spec.get("mcp", {}):
        yield spec["mcp"], key, "mcp", None
    for values, kind, rename in (
        (spec.get("skills", []), "skills", "name"),
        (spec.get("tools", {}).get("functions", []), "tools", "name"),
        (spec.get("tools", {}).get("builtins", []), "tools", None),
        (spec.get("runtime", {}).get("hooks", []), "hooks", "id"),
        (spec.get("guardrails", {}).get("policies", []), "guardrails", "name"),
        (spec.get("agents", []), "agents", "name"),
    ):
        for i in range(len(values)):
            yield values, i, kind, rename


def apply_export_defaults(spec, components):
    result = copy.deepcopy(spec)
    for parent, key, kind, rename in list(slots(result)):
        value = parent[key]
        if parent is result:
            target = kind
        elif kind in ("memory", "rag", "mcp"):
            target = kind + "/" + key
        elif isinstance(value, dict):
            target = kind + "/" + value.get(rename or "name", "")
        elif kind == "tools" and isinstance(value, str):
            target = kind + "/" + value
        else:
            continue
        if target in components:
            parent[key] = copy.deepcopy(components[target])
    result.pop("plugin", None)
    return result


def portable_component(kind, value):
    """Do not accidentally resolve package files relative to the consuming Agent."""
    if kind in ("skills", "agents") and isinstance(value, str):
        return False
    if kind == "instructions" and isinstance(value, dict) and "file" in value:
        return False
    if isinstance(value, dict):
        if "use" in value:
            return False
        if kind == "sandbox" and value.get("files"):
            return False
        if kind in ("tools", "mcp") and any(
            isinstance(value.get(k), str) and value[k].startswith(("./", "../"))
            for k in ("callable", "command")
        ):
            return False
        if kind in ("memory", "rag"):
            if any(
                not portable_component(kind, item)
                for item in value.get("instances", {}).values()
            ):
                return False
        if kind == "agents":
            if value.get("uses"):
                return False
            for parent, key, child_kind, _ in slots(value):
                if not portable_component(child_kind, parent[key]):
                    return False
    return True


def resolve_components(spec, validator, prefix):
    result = copy.deepcopy(spec)
    packages = {}
    start_errors = len(validator.report.errors)
    for i, item in enumerate(result.get("uses", [])):
        loc = prefix + f"uses[{i}]"
        alias = item.get("as", item["ref"].rsplit("/", 1)[-1])
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", alias) or alias in packages:
            validator.error(
                loc,
                "invalid or duplicate import namespace; provide a unique identifier using as",
            )
            continue
        descriptor = validator.descriptor("packages", item["ref"], loc)
        packages[alias] = None
        if descriptor is None:
            continue
        if item["version"] != descriptor["version"]:
            validator.error(loc, "package version differs from resolved descriptor")
        if item.get("integrity", descriptor["integrity"]) != descriptor["integrity"]:
            validator.error(loc, "package integrity differs from resolved descriptor")
        for key in descriptor.get("components", {}):
            if not exported(descriptor["exports"], key):
                validator.error(
                    loc, "descriptor contains an unexported component: " + key
                )
        components, values = bind_inputs(
            validator,
            descriptor["inputs_schema"],
            descriptor.get("bindings", []),
            descriptor.get("components", {}),
            descriptor["exports"],
            item.get("with", {}),
            loc,
        )
        packages[alias] = (descriptor, components)
        if values:
            item["with"] = values
    unresolved = False
    for parent, key, kind, rename in list(slots(result)):
        entry = parent[key]
        if not isinstance(entry, dict) or "use" not in entry:
            continue
        loc = prefix + kind + ".use"
        alias, _, target = entry["use"].partition("/")
        if alias not in packages:
            validator.error(
                loc, "component reference uses an undeclared package namespace"
            )
            unresolved = True
            continue
        if packages[alias] is None:
            unresolved = True
            continue
        descriptor, components = packages[alias]
        if target.split("/", 1)[0] != kind or not exported(
            descriptor["exports"], target
        ):
            validator.error(
                loc, "component kind or export does not match the destination slot"
            )
            unresolved = True
            continue
        if target not in components:
            validator.report.warn(
                loc,
                "unverified component definition; supply resolved package components in the trusted catalog",
            )
            unresolved = True
            continue
        value = copy.deepcopy(components[target])
        before = len(validator.report.errors)
        validator.component_shape(target, value, loc)
        if len(validator.report.errors) > before:
            unresolved = True
            continue
        if kind in NAMED:
            exported_name = target.partition("/")[2]
            actual_name = value.get(NAMED[kind]) if isinstance(value, dict) else value
            if actual_name != exported_name:
                validator.error(loc, "export name differs from component identity")
                unresolved = True
                continue
        if not portable_component(kind, value):
            validator.error(
                loc,
                "package components must be self-contained; file resources or nested imports require a resolved bundle",
            )
            unresolved = True
            continue
        if "as" in entry:
            if rename is None or not isinstance(value, dict):
                validator.error(
                    loc, "as is only supported for named inline list components"
                )
                unresolved = True
                continue
            value[rename] = entry["as"]
        parent[key] = value
    if unresolved or len(validator.report.errors) > start_errors:
        return None
    return result
