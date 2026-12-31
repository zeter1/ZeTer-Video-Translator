import unittest
from verify_changelog import verify, version_of

VERSION = "2026.12.31.45"
ENTRY = """## 2026-12-31T12:00:00+03:00 — 2026.12.31.45 · Проверка журнала
### Причина изменения
Предыдущее поведение мешало пользователю увидеть причину ошибки.
### Что изменилось и что это даёт
Добавлена подробная информация о результате и способе восстановления.
### Подробности и проверки
- **Проверки:** автоматические тесты пройдены, реальный EXE не проверялся.
"""
class ChangelogTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(verify(ENTRY, VERSION, "2026.12.30.44"), [])
    def test_duplicate(self):
        self.assertTrue(verify(ENTRY + ENTRY, VERSION))
    def test_mismatch(self):
        self.assertTrue(verify(ENTRY, "2026.12.31.46"))
    def test_empty_section(self):
        self.assertTrue(verify(ENTRY.replace("Предыдущее поведение мешало пользователю увидеть причину ошибки.", ""), VERSION))
    def test_new_timestamp(self):
        self.assertTrue(verify(ENTRY.replace("T12:00:00+03:00", ""), VERSION, "2026.12.30.44"))
    def test_historical_timestamp(self):
        self.assertEqual(verify(ENTRY.replace("T12:00:00+03:00", ""), VERSION), [])
    def test_invalid_date(self):
        self.assertTrue(verify(ENTRY.replace("2026-12-31T", "2026-12-32T"), VERSION, "2026.12.30.44"))
    def test_wrong_date(self):
        self.assertTrue(verify(ENTRY.replace("2026-12-31T", "2026-12-30T"), VERSION, "2026.12.30.44"))
    def test_missing_check_evidence(self):
        self.assertTrue(verify(ENTRY.replace("**Проверки:**", "Другое:"), VERSION, "2026.12.30.44"))
    def test_config(self):
        self.assertEqual(version_of('APP_DIAGNOSTIC_VERSION = "2026.12.31.45"'), VERSION)
if __name__ == "__main__":
    unittest.main()
