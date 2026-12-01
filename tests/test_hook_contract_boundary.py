"""Public hook schema must not certify or reject a different native dialect."""
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from agentspec.compiler import SpecCompiler
from agentspec.execution import execution_issues
from agentspec.registry import HarnessRegistry


class HookContractBoundaryTests(unittest.TestCase):
    def test_native_events_are_preserved_but_not_certified_for_execution(self):
        registry = HarnessRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = root / "plugin"
            (plugin / ".codex-plugin").mkdir(parents=True)
            (plugin / ".codex-plugin/plugin.json").write_text(json.dumps({"name": "native"}))
            events = {"PreCompact": [{"hooks": [{"type": "command", "command": "echo compact"}]}]}
            (plugin / "hooks.json").write_text(json.dumps({"hooks": events}))
            source = root / "agent.yaml"
            source.write_text(yaml.safe_dump({"spec_version": "0.1", "name": "demo",
                              "harness": {"adapter": "codex"}, "plugins": ["./plugin"]}))
            plan, report = SpecCompiler(registry.capabilities_map()).compile_file(source)
            self.assertIsNotNone(plan, [d.to_dict() for d in report.items])
            # Either flattened legacy preview or independent native package retains the event.
            native = getattr(plan, "native_plugins", ())
            retained = native[0].hooks if native else plan.hooks_events
            self.assertEqual(retained, events)
            self.assertTrue(any("native" in issue for issue in execution_issues(plan)))

    def test_public_inline_hooks_still_use_public_event_contract(self):
        registry = HarnessRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "agent.yaml"
            source.write_text(yaml.safe_dump({"spec_version": "0.1", "name": "demo",
                "hooks": {"events": {"PreCompact": [{"hooks": [{"type": "command", "command": "echo compact"}]}]}}}))
            plan, report = SpecCompiler(registry.capabilities_map()).compile_file(source)
            self.assertIsNone(plan)
            self.assertTrue(report.errors)
