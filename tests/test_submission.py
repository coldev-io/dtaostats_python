import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

SOURCE = Path(__file__).parents[1] / "submit_work.py"
spec = importlib.util.spec_from_file_location("submission", SOURCE)
submission = importlib.util.module_from_spec(spec)
spec.loader.exec_module(submission)


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.wallets = Path(self.temp.name) / "wallets"
        public = self.wallets / "wallet" / "hotkeys" / "minerpub.txt"
        public.parent.mkdir(parents=True)
        self.address = "5CngyS3vsh4ynR2WUVgCwdNCWqZJopSQGx6evxLeWRLxYxZs"
        public.write_text(json.dumps({"ss58Address": self.address}))
        (self.root / "coldev.json").write_text(json.dumps({"hotkeys": [self.address]}))
        self.git("init", "-q")
        self.git("add", "coldev.json")
        self.git("-c", "user.name=Submission Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        self.args = argparse.Namespace(hash=self.git("rev-parse", "HEAD"), wallet="wallet", hotkey="miner",
            wallet_path=self.wallets, netuid=72, network="finney", deadline=9680000, dry_run=True)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def test_exact_hash_and_public_identity_produce_raw40_plan(self):
        plan = submission.prepare(self.root, self.args)
        self.assertEqual(plan["hotkey"], self.address)
        self.assertEqual(plan["payload_type"], "Raw40")
        self.assertTrue(plan["wait_for_finalization"])

    def test_wrong_hash_and_dirty_tree_are_rejected(self):
        self.args.hash = "0" * 40
        with self.assertRaises(ValueError):
            submission.prepare(self.root, self.args)
        self.args.hash = self.git("rev-parse", "HEAD")
        (self.root / "new-code.py").write_text("changed")
        with self.assertRaises(ValueError):
            submission.prepare(self.root, self.args)

    def test_public_hotkey_must_match_committed_identity(self):
        public = self.wallets / "wallet" / "hotkeys" / "minerpub.txt"
        public.write_text(json.dumps({"ss58Address": "different"}))
        with self.assertRaises(ValueError):
            submission.prepare(self.root, self.args)

    def test_dry_run_never_imports_sdk(self):
        with patch.object(submission, "__file__", str(self.root / "submit_work.py")), patch.dict("sys.modules", {"bittensor": None}):
            code = submission.main(["wallet", "miner", self.args.hash, "--dry-run", "--wallet-path", str(self.wallets)])
        self.assertEqual(code, 0)

    def test_finalized_raw40_readback_handles_both_sdk_result_shapes(self):
        expected = "2a432537c340d122c3d93444c1b2e844709d918a"
        registration = {"block": 9671263, "info": {"fields": [[{"Raw40": [list(expected.encode())]}]]}}
        self.assertEqual(submission.decode_commitment(registration), (9671263, expected))
        self.assertEqual(submission.decode_commitment(SimpleNamespace(value=registration)), (9671263, expected))

    def test_readback_rejects_wrong_variant_extra_fields_and_invalid_hash(self):
        for field in ({"Raw39": [list(b"a" * 39)]}, {"Raw40": [list(b"a" * 39)]},
                      {"Raw40": [list(b"z" * 40)]}, {"Raw40": [list(b"\xff" * 40)]}):
            with self.assertRaises((ValueError, UnicodeError)):
                submission.decode_commitment({"block": 1, "info": {"fields": [[field]]}})
        with self.assertRaises(ValueError):
            submission.decode_commitment({"block": 1, "info": {"fields": [[{}, {}]]}})

    def test_finalized_readback_retries_only_reads_when_endpoint_lags(self):
        substrate = Mock()
        substrate.get_chain_finalised_head.side_effect = ["old-head", "new-head"]
        def reg(value):
            return {"block": 1, "info": {"fields": [[{"Raw40": [list(value.encode())]}]]}}
        substrate.query.side_effect = [reg("a" * 40), reg("b" * 40)]
        with patch.object(submission.time, "sleep"):
            result = submission.verify_finalized(substrate, 72, self.address, "b" * 40)
        self.assertEqual(result["hash"], "b" * 40)
        self.assertEqual(result["finalized_head_hash"], "new-head")
        self.assertEqual(substrate.query.call_args.kwargs["block_hash"], "new-head")
        substrate.submit_extrinsic.assert_not_called()
