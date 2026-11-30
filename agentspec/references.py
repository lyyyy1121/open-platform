"""Typed reference validation against a caller-supplied, offline catalog snapshot.

This is a compiler contract: it neither fetches packages nor grants permissions,
verifies signatures, constructs providers, or implements platform services.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry

from .loader import load_yaml, resolve_contained_path

CATALOG_URI = "https://agent-spec.dev/schemas/capability.schema.json"
POLICY_URI = "https://agent-spec.dev/schemas/policy-package.schema.json"


def reference_id(value):
    return value["ref"] if isinstance(value, dict) else value


class ReferenceValidator:
    def __init__(self, catalog, report, validate_schema):
        self.catalog = catalog
        self.report = report
        self.validate_schema = validate_schema
        self.records = []
        self.permissions = []
        self.evaluation_permissions = []
        self.evaluation = False
        self.constraints = {}

    def error(self, code, path, message):
        self.report.error(code, path, message)

    def binding(self, value, kind, path, expected_revision=None):
        name = reference_id(value)
        record = {
            "usage": path,
            "ref": name,
            "kind": kind,
            "category": "binding",
            "status": "unresolved",
        }
        record["phase"] = "eval" if self.evaluation else "run"
        self.records.append(record)
        if self.catalog is None:
            self.report.info(
                "I_REFERENCE_UNRESOLVED",
                path,
                "logical resource binding requires a platform catalog snapshot",
            )
            return
        entry = self.catalog["bindings"].get(name)
        if entry is None:
            self.error(
                "E_BINDING_MISSING",
                path,
                "resource binding is absent from the supplied snapshot",
            )
        elif entry["kind"] != kind:
            self.error("E_REFERENCE_KIND", path, "resource binding has the wrong kind")
        elif expected_revision is not None and entry["revision"] != expected_revision:
            self.error(
                "E_BINDING_VERSION",
                path,
                "referenced artifact revision differs from the catalog snapshot",
            )
        else:
            record.update(status="resolved", revision=entry["revision"])

    def component(self, value, kind, path, root=None, required=(), stack=()):
        request = {"ref": value} if isinstance(value, str) else value
        name = request["ref"]
        local = name.startswith(("./", "../"))
        identity = str((root / name).resolve()) if local and root is not None else name
        expected = "agentspec." + kind + "/v1"
        record = {
            "usage": path,
            "ref": name,
            "kind": kind,
            "category": "component",
            "contract": expected,
            "status": "unresolved",
        }
        record["phase"] = "eval" if self.evaluation else "run"
        record["requires"] = sorted(set(request.get("requires", [])) | set(required))
        if local and root:
            record["source_root"] = str(root.resolve())
        if "version" in request:
            record["requested_version"] = request["version"]
        self.records.append(record)
        if identity in stack or len(stack) >= 32:
            self.error(
                "E_REFERENCE_CYCLE",
                path,
                "component dependencies cycle or exceed the maximum depth of 32",
            )
            return
        previous = self.constraints.setdefault(identity, (kind, request.get("version")))
        if previous[0] != kind or (
            previous[1] and request.get("version") and previous[1] != request["version"]
        ):
            self.error(
                "E_REFERENCE_CONFLICT",
                path,
                "one logical implementation id must resolve to one kind and version",
            )
            return
        if request.get("version"):
            self.constraints[identity] = (kind, request["version"])
        if local:
            if kind != "policy":
                self.error(
                    "E_REFERENCE_LOCAL",
                    path,
                    "local implementation loading is not supported; use a registered id or a policy manifest",
                )
                return
            entry, root = self._policy_manifest(name, path, root)
            if entry is None:
                return
        elif self.catalog is None:
            self.report.info(
                "I_REFERENCE_UNRESOLVED",
                path,
                "implementation kind/version/config/capabilities need a trusted catalog snapshot",
            )
            return
        else:
            entry = self.catalog["components"].get(name)
            if entry is None:
                self.error(
                    "E_REFERENCE_MISSING",
                    path,
                    "implementation is absent from the supplied catalog snapshot",
                )
                return
        if entry["kind"] != kind or entry["contract"] != expected:
            self.error(
                "E_REFERENCE_KIND",
                path,
                "implementation kind or slot contract version does not match",
            )
            return
        if request.get("version", entry["version"]) != entry["version"]:
            self.error(
                "E_REFERENCE_VERSION",
                path,
                "requested exact version differs from the catalog/artifact version",
            )
        requirements = set(record["requires"])
        if not requirements.issubset(entry.get("capabilities", [])):
            self.error(
                "E_REFERENCE_CAPABILITY",
                path,
                "implementation does not supply every requested capability",
            )
        try:
            Draft202012Validator.check_schema(entry["config_schema"])
        except Exception:
            self.error(
                "E_REFERENCE_SCHEMA",
                path,
                "implementation metadata contains an invalid configuration schema",
            )
            return
        try:
            Draft202012Validator(entry["config_schema"], registry=Registry()).validate(
                request.get("config", {})
            )
        except Exception:
            # No remote schema retrieval and no values/credentials in diagnostics.
            self.error(
                "E_REFERENCE_CONFIG",
                path,
                "configuration does not satisfy the implementation's local JSON Schema",
            )
        record.update(
            status="local_draft" if local else "resolved", version=entry["version"]
        )
        if entry.get("integrity"):
            record["integrity"] = entry[
                "integrity"
            ]  # Metadata, not cryptographic verification.
        permissions = (
            self.evaluation_permissions if self.evaluation else self.permissions
        )
        permissions.extend(copy.deepcopy(entry.get("permissions", [])))
        record["permissions"] = copy.deepcopy(entry.get("permissions", []))
        for index, binding in enumerate(entry.get("resources", [])):
            self.binding(binding["ref"], binding["kind"], path + f".resources[{index}]")
        for index, dependency in enumerate(entry.get("dependencies", [])):
            if not local and dependency["ref"].startswith(("./", "../")):
                self.error(
                    "E_REFERENCE_LOCAL",
                    path + f".dependencies[{index}]",
                    "catalog dependencies must use registered ids, not paths relative to the consuming Agent",
                )
                continue
            self.component(
                dependency,
                dependency["kind"],
                path + f".dependencies[{index}]",
                root,
                stack=(*stack, identity),
            )

    def _policy_manifest(self, name, location, root):
        if root is None:
            self.error(
                "E_POLICY_PACKAGE_PATH",
                location,
                "local policy manifest requires an owning bundle root",
            )
            return None, root
        path = resolve_contained_path(root, name, location, self.report)
        if path is None:
            return None, root
        try:
            manifest = load_yaml(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            self.error(
                "E_POLICY_PACKAGE_PATH",
                location,
                "policy manifest cannot be read as YAML",
            )
            return None, root
        count = len(self.report.errors)
        self.validate_schema(manifest, POLICY_URI, location)
        if len(self.report.errors) != count:
            return None, root
        for key in ("rules", "tests"):
            child = resolve_contained_path(
                path.parent, manifest[key], location + "." + key, self.report
            )
            if child is not None and not (
                child.is_file() if key == "rules" else child.is_dir()
            ):
                self.error(
                    "E_POLICY_PACKAGE_PATH",
                    location + "." + key,
                    "policy rules file/tests directory is missing",
                )
        entry = {
            **manifest,
            "kind": "policy",
            "contract": "agentspec.policy/v1",
            "config_schema": manifest.get(
                "config_schema", {"type": "object", "additionalProperties": False}
            ),
        }
        self.report.info(
            "I_POLICY_RELEASE_PENDING",
            location,
            "local policy is a draft; test execution/signature verification/release are not performed",
        )
        return entry, path.parent


def validate_references(
    spec,
    memory,
    rag,
    guards,
    evaluation,
    roots,
    root,
    prefix,
    catalog,
    report,
    validate_schema,
):
    resolver = ReferenceValidator(catalog, report, validate_schema)
    deferred = []
    for kind, block in (("memory", memory), ("rag", rag)):
        if not block:
            continue
        provider = block["provider"]
        if isinstance(provider, dict):
            if "config" in block:
                report.error(
                    "E_REFERENCE_CONFIG_CONFLICT",
                    prefix + kind,
                    "configure provider.config or legacy config, not both",
                )
            resolver.component(
                provider, kind, prefix + kind + ".provider", roots.get(kind, root)
            )
            block["provider"] = provider["ref"]
            if "config" in provider:
                block["config"] = copy.deepcopy(provider["config"])
            deferred.append(kind + ".provider.reference")
        elif catalog is not None:
            resolver.component(
                {"ref": provider, "config": block.get("config", {})},
                kind,
                prefix + kind + ".provider",
                roots.get(kind, root),
            )
        if kind == "memory" and "store" in block:
            resolver.binding(block["store"], "memory_store", prefix + "memory.store")
        if kind == "rag" and isinstance(block.get("reranker"), dict):
            resolver.component(
                block["reranker"],
                "reranker",
                prefix + "rag.reranker",
                roots.get(kind, root),
            )
            deferred.append("rag.reranker.reference")
    sandbox = spec.get("sandbox", {})
    if "provider" in sandbox:
        features = [
            key
            for key in ("gpu", "docker_in_docker", "persistent_workspace")
            if sandbox.get("requirements", {}).get(key)
        ]
        resolver.component(
            sandbox["provider"],
            "sandbox",
            prefix + "sandbox.provider",
            roots.get("sandbox", root),
            features,
        )
    if "template" in sandbox:
        resolver.binding(
            sandbox["template"], "sandbox_template", prefix + "sandbox.template"
        )
    for index, credential in enumerate(sandbox.get("credential_proxy", [])):
        if "cred_id" in credential:
            resolver.binding(
                credential["cred_id"],
                "credential",
                prefix + f"sandbox.credential_proxy[{index}].cred_id",
            )
    for block, kind in (
        ("telemetry", "telemetry_profile"),
        ("identity", "identity_profile"),
    ):
        if "profile" in spec.get(block, {}):
            resolver.binding(spec[block]["profile"], kind, prefix + block + ".profile")
    resolver.permissions.extend(
        copy.deepcopy(
            spec.get("identity", {}).get("permissions", {}).get("require", [])
        )
    )
    context = spec.get("context", {})
    for index, source in enumerate(context.get("sources", [])):
        if "retriever" in source:
            resolver.component(
                source["retriever"],
                "retriever",
                prefix + f"context.sources[{index}].retriever",
                roots.get("context", root),
            )
    compression = context.get("compression", {})
    if "compressor" in compression:
        resolver.component(
            compression["compressor"],
            "compressor",
            prefix + "context.compression.compressor",
            roots.get("context", root),
            (compression.get("strategy", "truncate"),),
        )
    if "entry_compaction" in compression:
        resolver.component(
            compression["entry_compaction"]["processor"],
            "compressor",
            prefix + "context.compression.entry_compaction.processor",
            roots.get("context", root),
            ("tool_result",),
        )
    for index, item in enumerate(guards.get("filters", [])):
        resolver.component(
            item,
            "filter",
            prefix + f"guardrails.filters[{index}]",
            roots.get("guardrails.filters", root),
            (item["stage_scope"],),
        )
    if "policy" in guards:
        resolver.component(
            guards["policy"],
            "policy",
            prefix + "guardrails.policy",
            roots.get("guardrails.policy", root),
        )
    if "rule_pack" in guards.get("filter_policy", {}):
        resolver.component(
            guards["filter_policy"]["rule_pack"],
            "policy",
            prefix + "guardrails.filter_policy.rule_pack",
            roots.get("guardrails.filter_policy", root),
        )
    if evaluation:
        resolver.evaluation = True
        if isinstance(evaluation.get("backend"), dict):
            resolver.component(
                evaluation["backend"],
                "evaluator",
                prefix + "eval.backend",
                roots.get("eval", root),
            )
        for index, metric in enumerate(evaluation.get("metrics", [])):
            if isinstance(metric["scorer"], dict):
                if "config" in metric:
                    report.error(
                        "E_REFERENCE_CONFIG_CONFLICT",
                        prefix + f"eval.metrics[{index}]",
                        "use scorer.config or legacy metric config, not both",
                    )
                resolver.component(
                    metric["scorer"],
                    "scorer",
                    prefix + f"eval.metrics[{index}].scorer",
                    roots.get("eval", root),
                )
        if catalog is not None and "benchmark" in evaluation:
            resolver.binding(
                evaluation["benchmark"]["id"],
                "benchmark",
                prefix + "eval.benchmark",
                evaluation["benchmark"]["version"],
            )
    # A set of requested permissions is an input to admission, never a grant.
    permissions = list(
        {json.dumps(p, sort_keys=True): p for p in resolver.permissions}.values()
    )
    eval_permissions = list(
        {
            json.dumps(p, sort_keys=True): p for p in resolver.evaluation_permissions
        }.values()
    )
    return (
        tuple(resolver.records),
        tuple(permissions),
        tuple(eval_permissions),
        deferred,
    )
