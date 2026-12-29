import io
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "automation"))
import activity  # noqa: E402

MODEL = "ministral-8b"


def metrics_text(running=0, waiting=0, success=0, prompt=0, generated=0, model=MODEL):
    label = f'engine="0",model_name="{model}"'
    return f"""# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{{{label}}} {running}.0
vllm:num_requests_waiting{{{label}}} {waiting}.0
vllm:num_requests_waiting_by_reason{{{label},reason="capacity"}} 7.0
# TYPE vllm:request_success_total counter
vllm:request_success_total{{{label},finished_reason="stop"}} {success}.0
vllm:request_success_total{{{label},finished_reason="abort"}} 0.0
vllm:request_success_created{{{label},finished_reason="stop"}} 1.7e+09
vllm:prompt_tokens_total{{{label}}} {prompt}.0
vllm:prompt_tokens_by_source_total{{{label},source="local_compute"}} 99.0
vllm:generation_tokens_total{{{label}}} {generated}.0
"""


def parsed(**kwargs):
    return activity.parse_metrics(metrics_text(**kwargs), MODEL)


class ParseTests(unittest.TestCase):
    def test_exact_names_only(self):
        self.assertEqual(parsed(prompt=5)["vllm:prompt_tokens_total"], 5)
        self.assertEqual(parsed()["vllm:num_requests_waiting"], 0)

    def test_sums_series_and_ignores_other_models(self):
        text = metrics_text(running=1) + metrics_text(running=2) + metrics_text(running=9, model="other")
        self.assertEqual(activity.parse_metrics(text, MODEL)["vllm:num_requests_running"], 3)

    def test_missing_metric_is_an_error_not_zero(self):
        text = "\n".join(x for x in metrics_text().splitlines() if not x.startswith("vllm:num_requests_running"))
        with self.assertRaises(ValueError):
            activity.parse_metrics(text, MODEL)
        with self.assertRaises(ValueError):
            activity.parse_metrics(metrics_text(model="other"), MODEL)

    def test_unusable_value(self):
        for bad in ("NaN", "+Inf", "-1"):
            with self.assertRaises(ValueError):
                activity.parse_metrics(metrics_text().replace("} 0.0", "} " + bad, 1), MODEL)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.observer, self.now = activity.Observer(), 1000.0

    def step(self, seconds=15, fail=False, **kwargs):
        self.now += seconds
        return self.observer.sample(self.now, None if fail else parsed(**kwargs))

    def idle(self, seconds, **kwargs):
        for _ in range(seconds // 15):
            state = self.step(**kwargs)
        return state

    def test_idle_boundary(self):
        self.step()
        self.idle(1785)
        self.assertEqual(self.step(14)["idle_seconds"], 1799)
        self.assertEqual(self.step(1)["idle_seconds"], 1800)

    def test_short_request_between_polls_resets(self):
        self.step()
        self.idle(600)
        self.assertEqual(self.step(success=1, prompt=8, generated=2)["idle_seconds"], 0)
        self.assertEqual(self.step(success=1, prompt=8, generated=2)["idle_seconds"], 15)

    def test_aborted_request_with_only_prompt_tokens_resets(self):
        self.step()
        self.idle(600)
        self.assertEqual(self.step(prompt=8)["idle_seconds"], 0)

    def test_queued_work_is_busy(self):
        self.step()
        self.assertEqual(self.step(waiting=1), {"ready": True, "busy": True, "idle_seconds": 0})

    def test_stream_longer_than_the_timeout_never_idles(self):
        self.step()
        state = self.idle(2400, running=1)
        self.assertTrue(state["busy"])
        self.assertEqual(self.step()["idle_seconds"], 0)

    def test_failure_reset_and_gap_restart_the_clock(self):
        self.step(prompt=50)
        self.idle(600, prompt=50)
        self.assertEqual(self.step(fail=True), {"ready": False, "busy": False, "idle_seconds": 0})
        self.assertEqual(self.step(prompt=50)["idle_seconds"], 0)
        self.idle(600, prompt=50)
        self.assertEqual(self.step(prompt=0)["idle_seconds"], 0)  # counter reset
        self.idle(600)
        self.assertEqual(self.step(45)["idle_seconds"], 645)
        self.assertEqual(self.step(46)["idle_seconds"], 0)

    def test_ever_ready(self):
        self.step(fail=True)
        self.assertFalse(self.observer.ever_ready)
        self.step()
        self.step(fail=True)
        self.assertTrue(self.observer.ever_ready)


class HostTests(unittest.TestCase):
    def test_probe(self):
        with mock.patch.object(activity, "fetch", side_effect=["", metrics_text(running=1)]) as fetch:
            self.assertEqual(activity.probe(MODEL)["vllm:num_requests_running"], 1)
        self.assertEqual(
            [c.args[0] for c in fetch.call_args_list], ["http://127.0.0.1:8000/health", "http://127.0.0.1:8000/metrics"]
        )
        with mock.patch.object(activity, "fetch", side_effect=urllib.error.URLError("down")):
            self.assertIsNone(activity.probe(MODEL))
        with mock.patch.object(activity, "fetch", side_effect=["", "garbage"]):
            self.assertIsNone(activity.probe(MODEL))

    def test_instance_id_uses_imdsv2(self):
        opener = mock.Mock()
        opener.open.side_effect = [io.BytesIO(b"tok"), io.BytesIO(b"i-1")]
        with mock.patch("urllib.request.build_opener", return_value=opener):
            self.assertEqual(activity.instance_id(), "i-1")
        first, second = (c.args[0] for c in opener.open.call_args_list)
        self.assertEqual(first.get_method(), "PUT")
        self.assertEqual(second.get_header("X-aws-ec2-metadata-token"), "tok")

    def test_loop_survives_publish_failure(self):
        client = mock.Mock()
        factory = mock.Mock(return_value=client)
        client.put_item.side_effect = [RuntimeError("throttled"), None]
        fake = {"boto3": types.SimpleNamespace(client=factory), "botocore": types.ModuleType("botocore"),
                "botocore.config": types.SimpleNamespace(Config=mock.Mock())}
        with mock.patch.dict(sys.modules, fake), \
                mock.patch.dict("os.environ", {"TABLE_NAME": "t", "MODEL_NAME": MODEL, "AWS_REGION": "eu-west-3"}), \
                mock.patch.object(activity, "instance_id", return_value="i-1"), \
                mock.patch.object(activity, "probe", return_value=None), \
                mock.patch.object(activity.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                mock.patch("builtins.print"), self.assertRaises(KeyboardInterrupt):
            activity.main()
        self.assertEqual(factory.call_args.kwargs["region_name"], "eu-west-3")
        item = client.put_item.call_args.kwargs["Item"]
        self.assertEqual((item["pk"]["S"], item["sequence"]["N"]), ("worker#i-1", "2"))


if __name__ == "__main__":
    unittest.main()
