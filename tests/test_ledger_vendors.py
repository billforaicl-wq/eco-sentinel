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

        def post(url, payload, headers):
            seen.append((url, payload, headers))
            return {"model": "hy3-20261215", "choices": [{"message": {
                "content": "<think>{先想想}</think>" + answer(payload["messages"][0]["content"])}}], "usage": {"prompt_tokens": 1}}
        with patch.object(L, "http_post_json", post), patch.dict(os.environ, {"TOKENHUB_API_KEY": "sk-secret"}), \
                patch.dict(L.ALLOWED, {("tencent", "hy3"): "看过额度"}):
            a = self.run_vendor("tencent", "hy3", cost="¥0（免费额度）")
        self.assertEqual((a["hits"], a["complete"], a["vendor"], a["platform"]), (12, True, "腾讯混元", "腾讯 TokenHub"))
        self.assertEqual(seen[0][0], "https://tokenhub.tencentmaas.com/v1/chat/completions")
        self.assertEqual((seen[0][1]["temperature"], seen[0][2]["Authorization"]), (0, "Bearer sk-secret"))
        text = next(self.dir.glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("sk-secret", text); self.assertIn("hy3-20261215", text); self.assertIn("¥0（免费额度）", text)

    def test_model_outside_free_list_is_not_called(self):
        with patch.object(L, "http_post_json", side_effect=AssertionError("不该发请求")), \
                patch.dict(os.environ, {"ECO_ALLOW_PAID": "1", "ECO_FREE_QUOTA_CONFIRMED": "1"}):  # 一设就管所有平台的老开关不再认
            for vendor, model in (("aliyun", "qwen-plus"), ("deepseek", "deepseek-flash"), ("tencent", "hy3"),
                                  ("volcengine", "doubao-x"), ("google", "gemini-3.5-pro"), ("zhipu", "glm-4.7-flashx"), ("spark", "4.0Ultra")):
                with self.subTest(vendor), self.assertRaisesRegex(RuntimeError, "防付费"):
                    self.run_vendor(vendor, model)

    def test_running_again_only_asks_unanswered(self):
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
            full = self.run_vendor("google", "m")
            self.assertEqual((full["hits"], full["complete"], len(asked), len(list(self.dir.glob("*.json")))), (12, True, 12, 1))
            with self.assertRaisesRegex(ValueError, "答错不重跑"):
                self.run_vendor("google", "m")
            self.run_vendor("google", "m", commit="fff0000")  # 代码换了版本，从头跑、另存一份
        self.assertEqual((len(asked), len(list(self.dir.glob("*.json")))), (24, 2))

    def test_summary_counts_a_maker_once_and_never_mixes_versions(self):
        with patch.dict(L.VENDORS, {v: (L.VENDORS[v][0], lambda m, p: (answer(p), {}, m)) for v in ("google", "tencent", "zhipu")}):
            self.run_vendor("tencent", "hy3"); self.run_vendor("tencent", "hy3-lite")
            self.run_vendor("google", "gemini-x"); self.run_vendor("zhipu", "glm-4.7-flash", commit="fff0000")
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


class DemoOnDomesticModel(unittest.TestCase):
    """现场演示不只认 Gemini：国内厂商的 Key 也能走完「一句话进，回执出」。"""
    SAID = "把R3 R4从4.7kΩ换成2.2kΩ"

    def demo(self, *argv, post=None, key="sk-secret", gemini=""):
        import demo_live
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); d = Path(t.name)
        env = {"GEMINI_API_KEY": gemini, "TOKENHUB_API_KEY": key, "ZHIPU_API_KEY": ""}
        out = io.StringIO()
        with patch.multiple(demo_live, VENDOR="google", MODEL=demo_live.MODEL, CONNECTOR_HELPER=Path("/nonexistent")), patch.dict(L.ALLOWED), \
                patch.object(L, "http_post_json", post or (lambda *a, **k: self.fail("不该发请求"))), patch.dict(os.environ, env), \
                patch.object(sys, "argv", ["demo_live.py", *argv, "--emit", str(d / "e"), "--out", str(d / "a.json")]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = demo_live.main()
            except demo_live.ModelUnavailable as e:
                code = str(e)
            except SystemExit as e:
                code = e.code
        return code, d, out.getvalue()

    def test_receipt_names_the_model_that_really_answered(self):
        urls = []

        def post(url, payload, headers):
            urls.append((url, payload["model"]))
            targets = [{"refdes": r, "attribute": "value", "from_val": "4.7kΩ", "to_val": "2.2kΩ", "source_span": self.SAID} for r in ("R3", "R4")]
            return {"model": "hy3-20261215", "choices": [{"message": {"content": json.dumps(
                {"intent_type": "PARAM_CHANGE", "targets": targets, "rationale": "x"}, ensure_ascii=False)}}]}
        code, d, out = self.demo("--live", "--vendor", "tencent", "--say", self.SAID, post=post)
        self.assertIn("--free-quota-confirmed", str(code)); self.assertEqual((urls, list(d.iterdir())), ([], []))
        code, d, out = self.demo("--live", "--vendor", "tencent", "--free-quota-confirmed", "--say", self.SAID, post=post)
        receipt = json.loads((d / "e/receipt.json").read_text(encoding="utf-8"))
        entry = receipt["model_entry"]
        self.assertEqual((code, receipt["status"], entry["mode"], entry["vendor"], entry["model"]), (0, "READY", "LIVE", "腾讯混元", "hy3"))
        self.assertEqual(urls, [("https://tokenhub.tencentmaas.com/v1/chat/completions", "hy3")])
        self.assertIn("LIVE · hy3-20261215", out)
        for f in d.rglob("*.json"):
            self.assertNotIn("sk-secret", f.read_text(encoding="utf-8"))

    def test_default_command_is_not_refused_by_our_own_free_list(self):
        """README 那条不写 --vendor 的命令：有 Gemini Key 就得真把请求发出去。"""
        urls = []

        def post(url, payload, headers):
            urls.append(url.rsplit("/", 1)[1])
            targets = [{"refdes": r, "attribute": "value", "from_val": "4.7kΩ", "to_val": "2.2kΩ", "source_span": self.SAID} for r in ("R3", "R4")]
            return {"modelVersion": "v", "candidates": [{"content": {"parts": [{"text": json.dumps(
                {"intent_type": "PARAM_CHANGE", "targets": targets, "rationale": "x"}, ensure_ascii=False)}]}}]}
        code, d, out = self.demo("--live", "--say", self.SAID, post=post, gemini="k")
        self.assertEqual((code, urls), (0, ["gemini-3.5-flash-lite:generateContent"]), out)
        self.assertEqual(json.loads((d / "e/receipt.json").read_text(encoding="utf-8"))["model_entry"]["model"], "gemini-3.5-flash-lite")
        for vendor, p in L.PLATFORMS.items():  # 不写 --model 时用的型号，不能是要付钱的
            if "model" in p:
                self.assertTrue(p["model"] in p.get("free", ()) or p.get("quota"), vendor)

    def test_no_key_or_refused_call_leaves_no_receipt(self):
        def quota(*a, **k):
            raise RuntimeError("HTTP 403 quota")

        def offline(*a, **k):
            raise OSError("network is unreachable")
        for argv, post, key, why in ((("--vendor", "zhipu"), None, "", "无 ZHIPU_API_KEY"), ((), None, "", "无 GEMINI_API_KEY"),
                                     (("--vendor", "tencent", "--free-quota-confirmed"), quota, "k", "HTTP 403"),
                                     (("--vendor", "tencent", "--free-quota-confirmed"), offline, "k", "unreachable")):
            code, d, _ = self.demo("--live", *argv, "--say", self.SAID, post=post, key=key)
            self.assertIn(why, str(code)); self.assertEqual(list(d.iterdir()), [], why)

    def test_replay_never_borrows_another_vendors_name(self):
        code, d, out = self.demo("--replay", "docs/demo-replay-rev3.json", "--only", "D1", "--vendor", "tencent")
        self.assertEqual((code, list(d.iterdir())), (2, [])); self.assertIn("只能配 --live", out)
        code, d, out = self.demo("--live", "--vendor", "volcengine", "--say", self.SAID)
        self.assertEqual((code, list(d.iterdir())), (2, [])); self.assertIn("要写 --model", out)


if __name__ == "__main__":
    unittest.main()
