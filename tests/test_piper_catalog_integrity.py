import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from videotranslator.models.catalog import get_model
from videotranslator.models.manager_v8 import RuntimeModelManager

class PiperCatalogIntegrityTests(unittest.TestCase):
    def test_pinned_catalog_has_official_model_and_config_hashes(self):
        expected = {
            "dmitri": "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a",
            "denis": "879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841",
            "irina": "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd",
            "ruslan": "0e1ca670683224328d07a6b28d45295dd00de18f50d4b94b62882b8e39681ffa",
        }
        for slug, sha in expected.items():
            item = get_model(f"piper-{slug}-ru")
            self.assertEqual(item["sha256"], sha)
            self.assertIn("/resolve/6992629d6fdfcf57cbf19cae34e747a532a390f6/", item["url"])
            self.assertIn("/resolve/6992629d6fdfcf57cbf19cae34e747a532a390f6/", item["config_url"])
            self.assertRegex(item["config_sha256"], r"^[a-f0-9]{64}$")

    def test_valid_json_wrong_hash_rejected_in_unicode_directory(self):
        with tempfile.TemporaryDirectory(prefix="Piper тест голоса ") as directory:
            manager = RuntimeModelManager(directory)
            item = get_model("piper-dmitri-ru")
            path = manager._item_path(item)
            path.mkdir(parents=True)
            model = path / item["filename"]
            config = path / item["config_filename"]
            model.write_bytes(b"fixture")
            config.write_text('{"valid": true}', encoding="utf-8")
            with mock.patch.object(manager, "_sha256", return_value=item["sha256"]):
                self.assertEqual(manager.verify(item["id"])["integrity"], "config_checksum_failed")
                with self.assertRaisesRegex(RuntimeError, "SHA256"):
                    manager._validate_piper_voice_directory(item, path)

    def test_bad_download_preserves_target_and_reports_hashes(self):
        import io
        from videotranslator.models.manager_v8 import ModelChecksumError
        class Response(io.BytesIO):
            headers = {"Content-Length": "3"}
            status = 200
        with tempfile.TemporaryDirectory(prefix="Piper тест ") as directory:
            manager = RuntimeModelManager(directory)
            target = Path(directory) / "голос.onnx"
            target.write_bytes(b"old")
            with mock.patch("urllib.request.urlopen", return_value=Response(b"bad")):
                with self.assertRaises(ModelChecksumError) as raised:
                    manager._download("https://example.invalid/voice.onnx?secret=hidden", target, "0"*64)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertFalse(target.with_suffix(".onnx.part").exists())
            self.assertEqual(raised.exception.evidence["expected_sha256"], "0"*64)
            self.assertEqual(raised.exception.evidence["observed_sha256"], hashlib.sha256(b"bad").hexdigest())
            self.assertEqual(raised.exception.evidence["http_status"], 200)
            self.assertEqual(raised.exception.evidence["bytes_received"], 3)
            self.assertEqual(raised.exception.evidence["host"], "example.invalid")
