"""Check local policy artifacts without implementing a registry or release service."""

from jsonschema import Draft202012Validator
from referencing import Registry
import yaml

from .loader import load_yaml, resolve_contained_path

POLICY_URI = "https://agent-spec.dev/schemas/policy-package.schema.json"


def validate_policy_artifacts(guards, roots, root, prefix, report, validate_schema):
    selections = [
        (guards.get("policy"), "guardrails.policy", "guardrails.policy"),
        (
            guards.get("filter_policy", {}).get("rule_pack"),
            "guardrails.filter_policy.rule_pack",
            "guardrails.filter_policy",
        ),
    ]
    for selection, location, owner in selections:
        if selection is None:
            continue
        location = prefix + location
        name = selection["package"]
        if not name.startswith(("./", "../")):
            report.info(
                "I_POLICY_ADMISSION_PENDING",
                location,
                "registered policy availability/version/configuration must be checked by platform admission",
            )
            continue
        bundle = roots.get(owner, root)
        if bundle is None:
            report.error(
                "E_POLICY_PACKAGE_PATH",
                location,
                "local policy requires an owning bundle root",
            )
            continue
        path = resolve_contained_path(bundle, name, location, report)
        if path is None:
            continue
        try:
            manifest = load_yaml(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            report.error(
                "E_POLICY_PACKAGE_PATH",
                location,
                "policy manifest cannot be read as YAML",
            )
            continue
        count = len(report.errors)
        validate_schema(manifest, POLICY_URI, location)
        if len(report.errors) != count:
            continue
        if selection.get("version", manifest["version"]) != manifest["version"]:
            report.error(
                "E_POLICY_VERSION",
                location,
                "requested policy version differs from the artifact version",
            )
        for key in ("rules", "tests"):
            child = resolve_contained_path(
                path.parent, manifest[key], location + "." + key, report
            )
            if child is not None and not (
                child.is_file() if key == "rules" else child.is_dir()
            ):
                report.error(
                    "E_POLICY_PACKAGE_PATH",
                    location + "." + key,
                    "policy rules file/tests directory is missing",
                )
        schema = manifest.get(
            "config_schema", {"type": "object", "additionalProperties": False}
        )
        try:
            Draft202012Validator.check_schema(schema)
        except Exception:
            report.error(
                "E_POLICY_CONFIG_SCHEMA",
                location,
                "invalid policy configuration schema",
            )
            continue
        try:
            Draft202012Validator(schema, registry=Registry()).validate(
                selection.get("config", {})
            )
        except Exception:
            report.error(
                "E_POLICY_CONFIG",
                location,
                "configuration does not satisfy the local policy schema; remote schemas are not fetched",
            )
        report.info(
            "I_POLICY_RELEASE_PENDING",
            location,
            "local policy is a draft; tests, signature verification and publication are not performed",
        )
