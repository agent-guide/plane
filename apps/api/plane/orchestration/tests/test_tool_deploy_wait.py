from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from django.test import SimpleTestCase

MODULE_PATH = Path(__file__).parents[5] / "scripts" / "lib" / "deployment_wait.py"
spec = spec_from_file_location("deployment_wait", MODULE_PATH)
module = module_from_spec(spec)
spec.loader.exec_module(module)


class DeploymentWaitTests(SimpleTestCase):
    def test_waits_until_requested_release_is_applied_and_stable(self):
        states = iter([
            {"id": "d1", "appliedReleaseNumber": None, "operationState": "applying"},
            {"id": "d1", "appliedReleaseNumber": 7, "operationState": "applying"},
            {"id": "d1", "appliedReleaseNumber": 7, "operationState": "stable"},
        ])
        sleeps = []
        result = module.wait_for_applied_deployment(
            release=7, fetch=lambda: next(states), sleep=sleeps.append, monotonic=lambda: 0)
        self.assertEqual(result["appliedReleaseNumber"], 7)
        self.assertEqual(sleeps, [3, 3])

    def test_partial_failure_stops_without_requesting_online(self):
        with self.assertRaisesRegex(RuntimeError, "d2 apply failed"):
            module.wait_for_applied_deployment(release=8, fetch=lambda: {
                "id": "d2", "appliedReleaseNumber": None, "operationState": "stable",
                "lifecycleState": "partial_failure", "failureCode": "conflict"})

    def test_timeout_requires_operation_inspection_before_retry(self):
        clock = iter([0, 601])
        with self.assertRaisesRegex(TimeoutError, "inspect operations before retry"):
            module.wait_for_applied_deployment(
                release=9, fetch=lambda: {"id": "d3", "operationState": "applying"},
                sleep=lambda _seconds: None, monotonic=lambda: next(clock))


class ToolRedeployOrderingTests(SimpleTestCase):
    def test_apply_wait_precedes_online_and_timeout_never_repeats_apply(self):
        script = (Path(__file__).parents[5] / "scripts" / "redeploy-tool-package.sh").read_text()
        apply = script.index('f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}/apply"')
        wait = script.index("wait_for_applied_deployment(release=rel")
        online = script.index('f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}/online"')
        self.assertLess(apply, wait)
        self.assertLess(wait, online)
        self.assertIn("不重复 apply", script)
        self.assertIn("等待 applied，实例 {new_dep}", script)
