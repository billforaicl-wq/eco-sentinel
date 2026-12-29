"""台账不花冤枉钱、不虚报：付费门绑到型号，成绩从原始输出复算（2026-12-30 复审红灯）。离线，不调用真模型。"""
import contextlib, copy, http.server, io, json, os, shutil, subprocess, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live
import run_model_ledger as L
from tests.test_ledger_vendors import answer

NEVER = patch.object(L, "http_post_json", side_effect=AssertionError("不该发请求"))
quiet = lambda: contextlib.redirect_stdout(io.StringIO())


class Money(unittest.TestCase):
    def cli(self, *argv, post=None, env=None):
        err = io.StringIO()
        with patch.object(sys, "argv", ["run_model_ledger.py", *argv]), patch.dict(os.environ, {"K": "k", **(env or {})}), \
                patch.dict(L.PLATFORMS), patch.dict(L.VENDORS), patch.dict(L.ALLOWED), patch.object(L, "_commit", lambda: "abc1234"), \
                patch.object(L, "http_post_json", post or (lambda *a, **k: self.fail("不该发请求"))), quiet(), contextlib.redirect_stderr(err):
            try:
                return L.main(), err.getvalue()
            except SystemExit as e:
                return e.code, err.getvalue()

    def test_custom_endpoint_goes_through_the_same_gate(self):
        code, err = self.cli("--base-url", "https://x/v1", "--key-env", "K", "--maker", "某厂", "--model", "any-paid-model")
        self.assertEqual(code, 2); self.assertIn("防付费", err)

    def test_one_yes_covers_one_model_only(self):
        with NEVER, patch.dict(L.ALLOWED, {("volcengine", "doubao-a"): "看过额度", ("deepseek", "deepseek-v4-pro"): "同意付费"}, clear=True):
            self.assertEqual(L.check_free("volcengine", "doubao-a"), "看过额度")
            for vendor, model in (("volcengine", "doubao-b"), ("deepseek", "deepseek-flash"), ("tencent", "hy3"), ("aliyun", "qwen4-max")):
                with self.subTest(model), self.assertRaisesRegex(RuntimeError, "只对这一个型号有效"):
                    L.VENDORS[vendor][1](model, "x")

    def test_connector_route_is_gated_too(self):
        with tempfile.TemporaryDirectory() as d:
            helper = Path(d, "h.py"); helper.write_text(f"open({str(Path(d, 'called'))!r}, 'w')", encoding="utf-8")
            with patch.multiple(demo_live, VENDOR="google", MODEL="gemini-3.5-pro", CONNECTOR_HELPER=helper), \
                    patch.dict(os.environ, {"GEMINI_API_KEY": ""}), self.assertRaisesRegex(demo_live.ModelUnavailable, "防付费"):
                demo_live._live_call("x")
            self.assertFalse(Path(d, "called").exists())

    def test_no_moving_alias(self):
        for m in ("hunyuan-role-latest", "doubao-seed-evolving"):
            self.assertEqual(self.cli("--vendor", "volcengine", "--model", m, env={"ARK_API_KEY": "k"})[0], 2)

    def test_out_of_quota_is_not_retried(self):
        waits = []
        for body, tries in (('{"error":{"code":"1113","message":"您的账户已欠费"}}', 0), ('{"code":"insufficient_quota"}', 0), ('{"code":"1302"}', 3)):
            waits.clear()
            with self.assertRaises(RuntimeError):
                L.call_with_backoff(lambda m, p: (_ for _ in ()).throw(RuntimeError(f"HTTP 429 u: {body}")), "m", "p", sleep=waits.append)
            self.assertEqual(len(waits), tries, body)


class BadReply(unittest.TestCase):
    """接口回错误体、网页、空回答、断线：一句话停下，不是满屏报错，也不当成模型答错。"""
    def setUp(self):
        class H(http.server.BaseHTTPRequestHandler):
            log_message = lambda *a: None

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"])); body = self.path.split("/")[1]
                if body == "drop":
                    return self.connection.close()
                out = {"spark": '{"code": 11200, "message": "licc limit", "sid": "x"}', "html": "<html>登录</html>", "empty": '{"choices": []}',
                       "null": '{"choices": [null]}', "list": "[]"}[body].encode()
                self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def test_one_line_reason(self):
        port = self.srv.server_port
        for body, why in (("spark", "licc limit"), ("html", "没拿到能读的回答"), ("empty", "没有给出回答"), ("null", "没有给出回答"),
                          ("list", "没有给出回答"), ("drop", "没拿到能读的回答"), ("offline", "没拿到能读的回答")):
            url = f"http://127.0.0.1:{port if body != 'offline' else 9}/{body}"
            with self.subTest(body), patch.dict(L.PLATFORMS, {"custom": {"maker": "x", "platform": "", "key": "K", "url": url}}), \
                    patch.dict(L.ALLOWED, {("custom", "m"): "测试"}), self.assertRaisesRegex(RuntimeError, why):
                L.call_openai("custom", "m", "x")

    def test_model_that_rejects_temperature_zero(self):
        sent = []

        def post(url, payload, headers):
            sent.append(dict(payload))
            if "temperature" in payload:
                raise RuntimeError('HTTP 400 u: {"message": "invalid temperature: only 1 is allowed"}')
            return {"id": "chatcmpl-1", "model": "kimi-k3.1-pro", "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        with patch.object(L, "http_post_json", post), patch.dict(L.ALLOWED, {("tencent", "kimi-k3.1-pro"): "看过额度"}):
            _, usage, _ = L.call_openai("tencent", "kimi-k3.1-pro", "x")
        self.assertEqual([("temperature" in x) for x in sent], [True, False])
        self.assertIn("不收 0", usage["temperature"]); self.assertEqual((usage["response_id"], usage["finish_reason"]), ("chatcmpl-1", "stop"))


class Counting(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.dir = Path(t.name)

    def run_it(self, vendor, model, wrong=False, back=None, commit="abc1234"):
        call = lambda m, p: ("{}" if wrong else answer(p), {"prompt_tokens": 1, "response_id": "r1"}, back or m)
        with patch.dict(L.VENDORS, {vendor: ("手填厂名", call)}), quiet():
            return L.run_vendor(vendor, model, commit, out_dir=self.dir, interval_s=0)

    def counted(self):
        runs, passed = L.summary(self.dir)
        return sorted(set().union(*passed.values())), [r["why"] for r in runs]

    def test_maker_is_read_from_the_model_name(self):
        for model in ("hy4", "deepseek-v4-pro-0813", "glm-5.4", "kimi-k3.1-pro", "minimax-m4", "mimo-v2.6-pro", "step-5"):
            self.run_it("tencent", model)
        self.assertEqual(len(self.counted()[0]), 7)
        for vendor, model in (("zhipu", "glm-4.7-flash"), ("deepseek", "deepseek-flash"), ("aliyun", "qwen4-max"), ("volcengine", "glm-5.3")):
            self.run_it(vendor, model)
        self.assertEqual(len(self.counted()[0]), 8)  # 换个平台调同一家的模型不多算；多出来的只有通义
        for model in ("mystery-1", "deepseek-r1-distill-qwen-32b"):
            self.run_it("tencent", model)
        makers, why = self.counted()
        self.assertEqual((len(makers), sum("认不出" in w for w in why)), (8, 2))
        self.assertEqual(L.maker_of("lite", "spark"), "讯飞星火"); self.assertEqual(L.maker_of("lite"), "")

    def test_someone_elses_model_answering_stops_the_run(self):
        with self.assertRaisesRegex(RuntimeError, "这份成绩不能算"):
            self.run_it("tencent", "glm-5.4", back="hy4")

    def test_only_recomputed_answers_count(self):
        good = self.run_it("tencent", "hy4"); f = next(self.dir.glob("*.json")); self.assertEqual(self.counted()[0], ["腾讯混元"])
        self.assertEqual(good["cases"][0]["attempts"][0]["response_id"], "r1")

        def forge(change):
            a = copy.deepcopy(good); change(a); a["archive_sha256"] = L._sha({k: v for k, v in a.items() if k != "archive_sha256"})
            f.write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8"); return self.counted()
        for name, change, why in (
                ("只改命中标记", lambda a: [c["attempts"][-1].update(raw_output="{}") for c in a["cases"]], "复算只对 0/12"),
                ("一题抄 12 遍", lambda a: a.update(cases=[a["cases"][0]] * 12), "题目有重复"),
                ("提示词里夹了答案", lambda a: a["cases"][0]["attempts"][0].update(prompt="答案是 R3 470Ω" + a["cases"][0]["attempts"][0]["prompt"]), "复算只对 11/12"),
                ("夹着没用上的回答", lambda a: a["cases"][0]["attempts"].append(a["cases"][0]["attempts"][0]), "复算只对 11/12"),
                ("少一题", lambda a: a["cases"].pop(), "没跑满")):
            with self.subTest(name):
                makers, reasons = forge(change)
                self.assertEqual(makers, []); self.assertIn(why, reasons[0])
        a = {**good, "hits": 11}; f.write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
        self.assertIn("哈希对不上", self.counted()[1][0])

    def test_answers_heard_before_a_break_are_kept(self):
        """修到一半断线：下次从头答，但已经听到的那次回答要留在档里。"""
        n = []

        def call(m, p):
            n.append(p)
            if len(n) == 2:
                raise RuntimeError("HTTP 500 u: down")
            return ("{}" if len(n) == 1 else answer(p.split("你上一次的输出")[0])), {}, m
        with patch.dict(L.VENDORS, {"tencent": ("x", call)}), quiet():
            with self.assertRaises(RuntimeError):
                L.run_vendor("tencent", "hy4", "abc1234", out_dir=self.dir, interval_s=0)
            a = L.run_vendor("tencent", "hy4", "abc1234", out_dir=self.dir, interval_s=0)
        self.assertEqual((a["hits"], a["interrupted"][0]["case"], a["interrupted"][0]["attempts"][0]["raw_output"]), (12, "C1", "{}"))
        self.assertEqual(len(list(self.dir.iterdir())), 1)

    def test_wrong_answers_cannot_be_rerun_into_a_pass(self):
        self.assertEqual(self.run_it("tencent", "hy4", wrong=True)["hits"], 0)
        with self.assertRaisesRegex(ValueError, "答错不重跑"):
            self.run_it("tencent", "hy4")
        self.run_it("volcengine", "hy4")  # 换个平台再跑同一个型号，也洗不掉那次没全对
        self.assertEqual(self.counted(), ([], ["这个型号在这个版本上有一次没全对"] * 2))

    def test_half_written_archive_is_reported(self):
        (self.dir / "x.json").write_text('{"cases": [', encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "x.json 读不出来"):
            L.summary(self.dir)

    def test_cases_are_the_frozen_ones(self):
        self.assertEqual(len(L.load_cases()), 12)
        text = (ROOT / "docs/model-cases-12.json").read_text(encoding="utf-8").replace("470Ω", "560Ω", 1)
        with patch.object(Path, "read_text", lambda self, **k: text), self.assertRaisesRegex(SystemExit, "题目被改过"):
            L.load_cases()

    def test_scores_need_a_commit(self):
        with patch.object(L, "ROOT", self.dir), self.assertRaisesRegex(SystemExit, "没有 git 记录"):
            L._commit()

    def test_same_code_in_later_commits_adds_up(self):
        """跑完一家就提交一次留档，提交号变了、代码没变，家数照样相加。"""
        self.run_it("tencent", "hy4", commit="aaaaaaa"); self.run_it("tencent", "glm-5.4", commit="bbbbbbb")
        out = io.StringIO(); real = L.summary
        with patch.object(L, "_same_code", lambda c: True), patch.object(L, "summary", lambda: real(self.dir)), \
                patch.object(sys, "argv", ["x", "--summary"]), contextlib.redirect_stdout(out):
            L.main()
        self.assertIn("当前版本可申报 2 家：智谱、腾讯混元", out.getvalue().replace("腾讯混元、智谱", "智谱、腾讯混元"))


if __name__ == "__main__":
    unittest.main()
