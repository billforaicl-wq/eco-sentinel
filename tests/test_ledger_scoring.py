"""台账判分全对+503退避（Claude P1）离线测试，不调用真模型。"""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import run_model_ledger as L

class Scoring(unittest.TestCase):
    def test_full_match(self):
        d=L.score_case("C8","param_change",{"targets":[
            {"refdes":"R3","attribute":"value","to_val":"470Ω"},
            {"refdes":"C2","attribute":"value","to_val":"1µF"}]},"READY")
        self.assertTrue(d["targets_ok"] and d["receipt_ok"])
    def test_wrong_value_fails(self):
        d=L.score_case("C1","param_change",{"targets":[
            {"refdes":"R3","attribute":"value","to_val":"330Ω"}]},"READY")
        self.assertFalse(d["targets_ok"])
    def test_blocked_receipt_fails_c8(self):
        d=L.score_case("C8","param_change",{"targets":[
            {"refdes":"R3","attribute":"value","to_val":"470Ω"},
            {"refdes":"C2","attribute":"value","to_val":"1uF"}]},"BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(d["receipt_ok"])
    def test_refusal_empty_targets(self):
        d=L.score_case("C9","INSUFFICIENT_EVIDENCE",{"intent_type":"INSUFFICIENT_EVIDENCE"},"BLOCKED_PENDING_SIGNOFF")
        self.assertTrue(d["targets_ok"] and d["receipt_ok"])
    def test_backoff_503_then_ok(self):
        calls=[0]; waits=[]
        def flaky(m,p):
            calls[0]+=1
            if calls[0]<3: raise RuntimeError("HTTP 503 x: busy")
            return ("ok",{},"v")
        out,retries=L.call_with_backoff(flaky,"m","p",sleep=waits.append)
        self.assertEqual(out[0],"ok"); self.assertEqual(waits,[5,15]); self.assertEqual(len(retries),2)
    def test_no_retry_on_403(self):
        def bad(m,p): raise RuntimeError("HTTP 403 x: quota")
        with self.assertRaises(RuntimeError):
            L.call_with_backoff(bad,"m","p",sleep=lambda s:None)
if __name__=="__main__": unittest.main()
