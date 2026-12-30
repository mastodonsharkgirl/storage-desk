"""Synthetic model fixtures. Never import a runtime or load weights."""

import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import models


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, path, content=b"example"):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        return file

    def run_scan(self):
        return models.scan([self.root])

    def test_equal_size_requires_equal_hash(self):
        a = self.put(".lmstudio/models/a.gguf", b"aaa")
        self.put("Work/b.gguf", b"aaa")
        self.put("Work/c.gguf", b"bbb")
        self.put("Work/d.gguf", b"longer")
        result = models.scan([self.root, self.root / "Work"])
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(result["bytes"], 15)
        self.assertEqual(result["duplicateBytes"], 3)
        self.assertEqual(result["duplicateGroups"], 1)
        entries = {Path(x["path"]).name: x for x in result["items"]}
        self.assertEqual(entries["a.gguf"]["engine"], "LM Studio")
        self.assertEqual(
            entries["b.gguf"]["sha256"], hashlib.sha256(a.read_bytes()).hexdigest()
        )
        self.assertEqual(entries["b.gguf"]["duplicateOf"], str(a))
        self.assertEqual(entries["c.gguf"]["state"], "verified distinct")
        self.assertEqual(entries["d.gguf"]["state"], "unique size")
        self.assertTrue(all(r["protected"] for r in result["items"]))
        json.dumps(result)

    def test_shared_hardlink_is_not_credit(self):
        source = self.put("a.gguf")
        try:
            os.link(source, self.root / "alias.gguf")
        except OSError:
            self.skipTest("Hard links unavailable")
        result = self.run_scan()
        self.assertEqual(result["bytes"], len(b"example"))
        self.assertEqual(result["duplicateBytes"], 0)
        self.assertEqual(result["hashBytes"], 0)
        self.assertTrue(all(r["state"] == "shared hardlink" for r in result["items"]))

    def test_ollama_references_scoped_to_one_store(self):
        digest = hashlib.sha256(b"example").hexdigest()
        layer = {"digest": "sha256:" + digest}
        obj = json.dumps({"layers": [layer]}).encode("utf8")
        one = self.put(".ollama/models/blobs/sha256-" + digest)
        self.put(".ollama/models/manifests/hub/library/test/v1", obj)
        self.put(".ollama/models/manifests-v2/hub/library/test/v2", obj)
        self.put(".ollama/models/manifests-v2/hub/library/test/bad", b"invalid")
        other = self.put("elsewhere/blobs/sha256-" + digest)
        report = self.run_scan()
        files = {r["path"]: r for r in report["items"]}
        self.assertEqual(report["manifests"], 2)
        self.assertEqual(report["manifestErrors"], 1)
        self.assertEqual(
            files[str(one)]["references"],
            ["hub/library/test/v1", "hub/library/test/v2"],
        )
        self.assertEqual(files[str(other)]["references"], [])
        self.assertEqual(report["unresolved"], 0)

    def test_known_receipt_size_requests_a_hash_without_claiming_match(self):
        self.put("one.gguf", b"model")
        self.put("two.gguf", b"different")
        result = models.scan([self.root], receipt_sizes={5})
        by_size = {f["bytes"]: f for f in result["items"]}
        self.assertEqual(by_size[5]["sha256"], hashlib.sha256(b"model").hexdigest())
        self.assertEqual(by_size[5]["state"], "unique size")
        self.assertFalse(by_size[9]["sha256"])
        self.assertEqual(result["duplicateBytes"], 0)

    def test_hash_budget(self):
        self.put("a.gguf")
        self.put("b.gguf")
        report = models.inventory(models.discover([self.root]), hash_limit=1)
        self.assertTrue(report["limited"])
        self.assertEqual(report["duplicateBytes"], 0)
        self.assertEqual(report["unverified"], 2)
        self.assertFalse(any(r["sha256"] for r in report["items"]))

    def test_hugging_face_and_comfyui(self):
        self.put("ComfyUI/models/checkpoints/model.safetensors")
        self.put(
            "huggingface/hub/models--Org--Name/blobs/" + "e" * 64, b"x" * models.MIB
        )
        self.put("Work/other.bin", b"y" * models.MIB)
        self.put("Work/ggml-tiny.bin", b"z" * models.MIB)
        self.put("Work/.git/model.gguf")
        self.put("Work/node_modules/model.gguf")
        report = self.run_scan()
        self.assertEqual(len(report["items"]), 3)
        self.assertEqual(
            {r["engine"] for r in report["items"]},
            {"Hugging Face", "ComfyUI", "Standalone"},
        )
        self.assertEqual(report["items"][0]["name"], "Org/Name")

    def test_skip_placeholders_and_links(self):
        for attr in (0x400, 0x1000, 0x40000, 0x400000):
            self.assertFalse(
                models.safe(
                    SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=attr)
                )
            )
        self.assertFalse(models.safe(SimpleNamespace(st_mode=stat.S_IFLNK)))
        with patch("models.fixed", return_value=False):
            self.assertEqual(self.run_scan()["roots"], [])

    def test_mutation_between_discovery_and_verification(self):
        p = self.put("old.gguf")
        self.put("new.gguf")
        info = models.discover([self.root])
        p.write_bytes(b"replaced")
        result = models.inventory(info)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["duplicateBytes"], 0)

    def test_private_save(self):
        self.put("example.gguf")
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            report = self.run_scan()
            models.save(report)
            output = self.root / "Storage Desk" / "Monitor" / "models.json"
            self.assertEqual(json.loads(output.read_text()), report)
            self.assertEqual([output], list(output.parent.iterdir()))


if __name__ == "__main__":
    unittest.main()
