import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from videotranslator.translation.external_store import ExternalStore, build_manifest
from videotranslator.translation.external_contract import ContractError, _envelope
from videotranslator.translation.exchange import Profile, prepare, publish, preview, batches, render


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.jobs = {}

    def job(self, n=8, text="Не меняйте 12,5% 你好 שלום 👌 ```\r\n"):
        p = self.root / f"файл {len(self.jobs)}.mp4"
        p.write_bytes(b"synthetic")
        m = build_manifest(p, "en", "ru", [(4000*i, 4000*i+990, text) for i in range(n)])
        store = ExternalStore(p.with_suffix(".db"))
        store.create(m, p)
        self.jobs[m.job_id] = (store, p)
        return store, p

    def answers(self, s):
        for b in batches(s).values():
            yield dict(_envelope(s.manifest, b.id),
                       segments=[dict(id=k, translation="Текст "+k) for k in b.segment_ids])

    @staticmethod
    def raw(obj):
        return json.dumps(obj).encode()

    def test_provider_specific_plan(self):
        from videotranslator.translation.exchange import defaults, render
        job = self.job()
        q = prepare(*job, 0)
        old = next(iter(batches(q)))
        self.assertIn(b"Qwen download", next(render(q)))
        g = prepare(*job, 1, defaults("chatgpt"))
        self.assertNotEqual(g.plan["profile"]["rows"], q.plan["profile"]["rows"])
        self.assertNotIn(old, batches(g))
        self.assertEqual(prepare(*job, 2), g)
        text = next(render(g)).decode()
        self.assertIn("ChatGPT/CODEX", text)
        self.assertNotIn("Qwen download", text)

    def test_budget(self):
        job = self.job()
        s = prepare(*job, 0)
        self.assertEqual(len(batches(s)), 1)
        self.assertEqual(prepare(*job, 1), s)
        md = self.root / "1.md"
        self.assertEqual(publish(s, md), md.stat().st_size)
        self.assertEqual(md.read_bytes(), next(render(s)))
        for key in ("input_chars", "input_bytes", "output_chars", "output_bytes"):
            lim = s.plan["parts"][0][key]
            for delta in (0, -1):
                t = prepare(*self.job(), 0, Profile(**{key: lim+delta, "reserve": 0}))
                self.assertEqual(len(batches(t)) == 1, delta == 0, key)
        with self.assertRaises(ContractError):
            prepare(*self.job(1, "X"*5000), 0)

    def test_zip(self):
        s = prepare(*self.job(), 0, Profile(rows=3))
        dest = self.root / "例.zip"
        with self.assertRaises(InterruptedError):
            publish(s, dest, cancel=lambda: True)
        with patch.object(ZipFile, "writestr", side_effect=OSError("disk")), self.assertRaises(OSError):
            publish(s, dest)
        self.assertFalse(dest.exists())
        publish(s, dest)
        with ZipFile(dest) as z:
            self.assertEqual(z.namelist(), [f"part_{i:03}_of_004.md" for i in range(1, 5)])
            self.assertEqual([z.read(k) for k in z.namelist()], list(render(s)))
        with self.assertRaises(FileExistsError):
            publish(s, dest)

    def test_import_coverage_all_twelve_parts_and_missing(self):
        s = prepare(*self.job(12), 0, Profile(rows=1, reserve=0))
        answers = list(self.answers(s))
        self.assertEqual(len(answers), 12)
        files = []
        for i, answer in enumerate(answers):
            f = self.root / f"ответ {i+1:02}.json"
            f.write_bytes(self.raw(answer))
            files.append(f)
        pv = preview(self.jobs, files[::-1])
        self.assertEqual(len(pv.details), 12)
        self.assertIn("ответ 12.json", pv.details[0])
        self.assertIn("12 из 12", "\n".join(pv.coverage_details()))
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from videotranslator.ui.qwen import Panel
        panel = SimpleNamespace(app=SimpleNamespace(_problem=Mock()), owner=object())
        with patch("videotranslator.ui.qwen.messagebox.askyesno", return_value=False) as dialog:
            Panel.accept(panel, pv)
        message = dialog.call_args.args[1]
        for file in files:
            self.assertIn(file.name, message)
        self.assertIn("12 из 12", message)
        incomplete = preview(self.jobs, [f for i, f in enumerate(files) if i not in (2, 9)])
        summary = "\n".join(incomplete.coverage_details())
        self.assertIn("10 из 12", summary)
        self.assertIn("3, 10", summary)
        self.assertFalse(s.translations)

    def test_bulk_restart(self):
        a, b = self.job(), self.job()
        files = []
        for j in (a, b):
            s = prepare(*j, 0, Profile(rows=3))
            for obj in self.answers(s):
                f = self.root / f"случайный {len(files)}.json"
                f.write_bytes(self.raw(obj) if files else b"```json\n"+self.raw(obj)+b"\n```")
                files.append(f)
        pv = preview(self.jobs, files[::-1]+[files[1], b"{", b""])
        self.assertEqual(len(pv.errors), 2)
        self.assertEqual(a[0].read().generation, 1)
        pv.apply()
        for store, path in (a, b):
            s = ExternalStore(store.path).read()
            self.assertEqual(s.generation, 2)
            self.assertEqual(s.status, "READY_FOR_REVIEW")
        preview(self.jobs, files).apply()
        self.assertEqual(a[0].read(), a[0].read())
        self.assertEqual(a[0].read().generation, 2)

    def test_replan_conflict_stale(self):
        job = self.job()
        store, video = job
        s = prepare(*job, 0)
        ans = next(self.answers(s))
        first = dict(ans, segments=ans["segments"][:1])
        other = dict(first, segments=[dict(first["segments"][0], translation="other")])
        pv = preview(self.jobs, [self.raw(first), self.raw(other)])
        self.assertTrue(pv.conflicts)
        pv.apply()
        self.assertFalse(store.read().translations)
        stale = preview(self.jobs, [self.raw(ans)])
        preview(self.jobs, [self.raw(first)]).apply()
        with self.assertRaises(ContractError):
            stale.apply()
        t = prepare(*job, 2, Profile(rows=3), mode="missing")
        self.assertEqual(len(t.translations), 1)
        bad = dict(next(self.answers(t)), segments=first["segments"])
        self.assertEqual(len(preview(self.jobs, [self.raw(ans), self.raw(bad)]).errors), 2)
        pv = preview(self.jobs, list(map(self.raw, self.answers(t))))
        mt = video.stat().st_mtime_ns
        video.write_bytes(b"synthetiX")
        os.utime(video, ns=(mt, mt))
        with self.assertRaises(ContractError):
            pv.apply()
        self.assertEqual(store.read(), t)
