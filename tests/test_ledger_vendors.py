"""台账扩家：同一把尺子量每一家，且不花冤枉钱、不多算厂商（2026-12-29）。离线，不调用真模型。"""
import contextlib, io, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import run_model_ledger as L

ANSWERS = {c["description"]: c["attempts"][-1]["raw_output"] for c in json.loads(
    (ROOT / "docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json").read_text(encoding="utf-8"))["cases"]}


def answer(prompt):
    return next(out for desc, out in ANSWERS.items() if f"变更描述：{desc}" in prompt)


class Vendors(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.dir = Path(t.name)

    def run_vendor(self, vendor, model, commit="abc1234", **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return L.run_vendor(vendor, model, commit, out_dir=self.dir, interval_s=0, **kw)

    def test_any_openai_compatible_vendor_runs_the_same_twelve(self):
        seen = []

        def post(url, payload, headers, timeout=120):
            seen.append((url, payload, headers))
            return {"model": "hy3-20261215", "choices": [{"message": {
                "content": "<think>{先想想}</think>" + answer(payload["messages"][0]["content"])}}], "usage": {"prompt_tokens": 1}}
        with patch.object(L, "http_post_json", post), patch.dict(os.environ, {"TOKENHUB_API_KEY": "sk-secret"}):
            a = self.run_vendor("tencent", "hy3", cost="¥0（免费额度）")
        self.assertEqual((a["hits"], a["complete"], a["vendor"], a["platform"]), (12, True, "腾讯混元", "腾讯 TokenHub"))
        self.assertEqual(seen[0][0], "https://tokenhub.tencentmaas.com/v1/chat/completions")
        self.assertEqual((seen[0][1]["temperature"], seen[0][2]["Authorization"]), (0, "Bearer sk-secret"))
        text = next(self.dir.glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("sk-secret", text); self.assertIn("hy3-20261215", text); self.assertIn("¥0（免费额度）", text)

    def test_model_outside_free_list_is_not_called(self):
        with patch.object(L, "http_post_json", side_effect=AssertionError("不该发请求")), \
                patch.dict(os.environ, {"ECO_ALLOW_PAID": ""}):
            for vendor, model in (("aliyun", "qwen-plus"), ("deepseek", "deepseek-flash")):
                with self.assertRaisesRegex(RuntimeError, "防付费"):
                    self.run_vendor(vendor, model)

    def test_resume_only_asks_unanswered(self):
        asked = []

        def call(model, prompt, stop=[11]):
            if len(asked) == stop[0]:
                stop[0] = 99
                raise RuntimeError("HTTP 403 x: quota")
            asked.append(prompt)
            return answer(prompt), {}, "v"
        with patch.dict(L.VENDORS, {"google": ("Google", call)}):
            with self.assertRaises(RuntimeError):
                self.run_vendor("google", "m")
            half = json.loads(next(self.dir.glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual((len(half["cases"]), half["complete"]), (11, False))
            with self.assertRaisesRegex(ValueError, "不能拼成一轮"):
                self.run_vendor("google", "m", commit="fff0000", resume=half)
            full = self.run_vendor("google", "m", resume=half)
        self.assertEqual((full["hits"], full["complete"], len(asked)), (12, True, 12))

    def test_summary_counts_a_maker_once_and_never_mixes_versions(self):
        with patch.dict(L.VENDORS, {v: (L.VENDORS[v][0], lambda m, p: (answer(p), {}, m)) for v in ("google", "tencent", "zhipu")}):
            self.run_vendor("tencent", "hy3"); self.run_vendor("tencent", "hy3-lite")
            self.run_vendor("google", "g"); self.run_vendor("zhipu", "glm-4.7-flash", commit="fff0000")
        runs, passed = L.summary(self.dir)
        self.assertEqual((len(runs), passed), (4, {"abc1234": {"腾讯混元", "Google"}, "fff0000": {"智谱"}}))
        self.assertEqual({r["wrong_pass"] for r in runs}, {0})

    def test_same_value_in_other_units_is_a_hit(self):
        for v in ("1uF", "1µF", "1000nF"):
            self.assertTrue(L.score_case("C8", "param_change", {"targets": [
                {"refdes": "R3", "attribute": "value", "to_val": "470 Ω"}, {"refdes": "C2", "attribute": "value", "to_val": v}]},
                "BLOCKED_PENDING_SIGNOFF")["targets_ok"], v)

    def test_cli_refuses_moving_alias_and_missing_key(self):
        env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        for model, word in (("gemini-flash-lite-latest", "别名"), ("gemini-3.5-flash-lite", "没有环境变量")):
            p = subprocess.run([sys.executable, str(ROOT / "tools/run_model_ledger.py"), "--vendor", "google", "--model", model],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 2); self.assertIn(word, p.stderr)

    def test_no_private_endpoint_in_repo(self):
        for f in list(ROOT.glob("*/*.py")) + list(ROOT.glob("*.md")) + list((ROOT / "docs").glob("*.md")):
            self.assertNotRegex(f.read_text(encoding="utf-8"), r"https://ws-[a-z0-9]+\.")


if __name__ == "__main__":
    unittest.main()
