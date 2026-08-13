import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

import workflow_state as workflow


class WorkflowStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp.name) / ".fable" / "workflow.json"
        workflow.command_init(
            Namespace(state=self.state_path, objective="Ship the feature", base_branch="main")
        )

    def tearDown(self):
        self.temp.cleanup()

    def add_slice(self):
        workflow.command_add(
            Namespace(
                state=self.state_path,
                id="slice-1",
                summary="Close one invariant",
                scope="src/feature.py",
                invariant="Broken input is rejected",
                non_scope="No UI changes",
                gate="pytest tests/test_feature.py",
            )
        )

    def test_full_happy_path(self):
        self.add_slice()
        workflow.command_assign(
            Namespace(
                state=self.state_path,
                id="slice-1",
                worker="local",
                branch="codex/slice-1",
                worktree="",
            )
        )
        workflow.command_evidence(
            Namespace(
                state=self.state_path,
                id="slice-1",
                kind="command",
                outcome="pass",
                value="pytest tests/test_feature.py: passed",
                head="abc123",
            )
        )
        workflow.command_set_status(
            Namespace(state=self.state_path, id="slice-1", status="review")
        )
        workflow.command_set_status(
            Namespace(state=self.state_path, id="slice-1", status="done")
        )
        state = workflow.command_close(Namespace(state=self.state_path))
        self.assertEqual("complete", state["status"])
        self.assertEqual([], workflow.validate_state(state))

    def test_done_requires_passing_evidence(self):
        self.add_slice()
        with self.assertRaises(workflow.StateError):
            workflow.command_set_status(
                Namespace(state=self.state_path, id="slice-1", status="done")
            )

    def test_close_rejects_open_slice(self):
        self.add_slice()
        with self.assertRaises(workflow.StateError):
            workflow.command_close(Namespace(state=self.state_path))

    def test_refuted_requires_refutation_evidence(self):
        self.add_slice()
        with self.assertRaises(workflow.StateError):
            workflow.command_set_status(
                Namespace(state=self.state_path, id="slice-1", status="refuted")
            )

    def test_invalid_transition_is_rejected(self):
        self.add_slice()
        workflow.command_evidence(
            Namespace(
                state=self.state_path,
                id="slice-1",
                kind="command",
                outcome="pass",
                value="targeted test passed",
                head="abc123",
            )
        )
        with self.assertRaises(workflow.StateError):
            workflow.command_set_status(
                Namespace(state=self.state_path, id="slice-1", status="done")
            )

    def test_empty_workflow_cannot_close(self):
        with self.assertRaises(workflow.StateError):
            workflow.command_close(Namespace(state=self.state_path))


if __name__ == "__main__":
    unittest.main()
