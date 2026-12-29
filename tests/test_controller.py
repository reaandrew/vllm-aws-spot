import contextlib
import io
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "automation"))
import controller  # noqa: E402

HOUR = 3600


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


class World:
    """Fake AWS plus a fake clock. sleep() advances time and runs scripted worker behaviour."""

    class exceptions:
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self, start="2026-12-29T09:00:00", workers=1):
        self.now = at(start)
        self.env = {
            "NAME": "test", "ASG_NAME": "asg", "CLUSTER": "c", "SERVICE": "s", "TABLE_NAME": "t", "TOPIC_ARN": "topic",
            "WORKERS": str(workers), "IDLE_SECONDS": "1800", "LIMIT_SECONDS": str(113 * HOUR), "HOURLY_RATE": "0.2677",
            "STARTUP_CRON": "cron(0 9 ? * MON-FRI *)", "SCHEDULE_TIMEZONE": "Europe/London", "SCHEDULE_ENABLED": "true",
        }
        self.item, self.beats = {}, {}
        self.desired, self.instances, self.tasks = 0, {}, {}
        self.deployments, self.refreshes = 1, []
        self.scale_calls, self.alerts = [], []
        self.on_sleep, self.scale_error, self.sns_error = None, None, None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep:
            self.on_sleep()

    # DynamoDB
    def update_item(self, **kw):
        values, expression = kw.get("ExpressionAttributeValues", {}), kw["UpdateExpression"]
        lease = self.item.get("lease_until")
        if "attribute_not_exists" in kw["ConditionExpression"]:
            ok = lease is None or int(lease["N"]) < int(values[":now"]["N"])
        else:
            ok = self.item.get("lease_owner") == values[":me"]
        if not ok:
            raise self.exceptions.ConditionalCheckFailedException
        if expression.startswith("REMOVE"):
            self.item.pop("lease_owner"), self.item.pop("lease_until")
        elif ":data" in values:
            self.item["data"] = values[":data"]
        else:
            self.item.update(lease_owner=values[":me"], lease_until=values[":until"])
        return {"Attributes": dict(self.item)}

    def get_item(self, Key, **kw):
        assert kw["ConsistentRead"]
        key = Key["pk"]["S"]
        item = self.item if key == "state" else self.beats.get(key[len("worker#"):])
        return {"Item": item} if item else {}

    # Auto Scaling
    def describe_auto_scaling_groups(self, **_):
        instances = [{"InstanceId": i, "LifecycleState": s} for i, s in self.instances.items()]
        return {"AutoScalingGroups": [{"DesiredCapacity": self.desired, "Instances": instances}]}

    def describe_instance_refreshes(self, **_):
        return {"InstanceRefreshes": self.refreshes}

    def describe_scaling_activities(self, **_):
        return {"Activities": [{"StatusCode": "Failed", "StatusMessage": "no capacity"}, {"StatusCode": "Successful"}]}

    def set_desired_capacity(self, AutoScalingGroupName, DesiredCapacity, HonorCooldown):
        assert AutoScalingGroupName == "asg"
        if self.scale_error:
            raise self.scale_error
        self.scale_calls.append(DesiredCapacity)
        self.desired = DesiredCapacity

    # ECS
    def list_container_instances(self, **_):
        return {"containerInstanceArns": list(self.instances)}

    def describe_container_instances(self, containerInstances, **_):
        return {"containerInstances": [
            {"containerInstanceArn": i, "ec2InstanceId": i, "status": "ACTIVE", "agentConnected": True}
            for i in containerInstances
        ]}

    def list_tasks(self, **_):
        return {"taskArns": list(self.tasks)}

    def describe_tasks(self, tasks, **_):
        return {"tasks": [
            {"containerInstanceArn": i, "lastStatus": self.tasks[i][0], "healthStatus": self.tasks[i][1]} for i in tasks
        ]}

    def describe_services(self, **_):
        return {"services": [{"deployments": [{}] * self.deployments, "pendingCount": 0}]}

    def publish(self, Message, **_):
        if self.sns_error:
            raise self.sns_error
        self.alerts.append(Message)

    # Helpers
    def run(self, action, **event):
        clients = dict.fromkeys(("autoscaling", "ecs", "dynamodb", "sns"), self)
        self.output = io.StringIO()
        with contextlib.redirect_stdout(self.output):
            return controller.Controller(self.env, clients, self.clock, self.sleep).run({"action": action, **event})

    def scheduled(self, when=None):
        when = when or datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.run("scheduled_wake", scheduled_time=when)

    @property
    def state(self):
        return json.loads(self.item["data"]["S"])

    def edit(self, **changes):
        self.item["data"] = {"S": json.dumps({**self.state, **changes})}

    def beat(self, host="i-1", idle=0, ready=True, busy=False, ever_ready=True, age=0, identity="a"):
        old = self.beats.get(host)
        self.beats[host] = {
            "identity": {"S": identity}, "sequence": {"N": str(int(old["sequence"]["N"]) + 1 if old else 1)},
            "observed_at": {"N": str(int(self.now - age))}, "ready": {"BOOL": ready}, "busy": {"BOOL": busy},
            "ever_ready": {"BOOL": ever_ready}, "idle_seconds": {"N": str(idle)},
        }

    def serve(self, *hosts):
        """Bring up healthy workers whose observers report again on each poll."""
        for host in hosts or ("i-1",):
            self.instances[host], self.tasks[host] = "InService", ("RUNNING", "HEALTHY")

    def awake(self, *hosts, idle=0, busy=False):
        self.run("wake")
        self.serve(*hosts)
        for host in self.instances:
            self.beat(host, idle, busy=busy)
        self.on_sleep = lambda: [self.beat(h, idle, busy=busy) for h in self.instances]

    def gone(self):
        self.instances, self.tasks = {}, {}


class ScheduleTests(unittest.TestCase):
    def test_local_nine_in_winter_and_summer(self):
        for now, due in (("2026-12-29T09:00:10", "2026-12-29T09:00:00Z"), ("2027-06-28T08:00:10", "2027-06-28T08:00:00Z")):
            world = World(now)
            self.assertEqual(world.scheduled(due)["result"], "starting")
            self.assertEqual(world.scale_calls, [1])

    def test_no_restart_the_same_day_then_restart_the_next(self):
        world = World()
        world.scheduled()
        world.run("stop")
        self.assertEqual(world.desired, 0)
        self.assertEqual(world.scheduled("2026-12-29T09:00:00Z")["reason"], "already started today")
        world.now += 24 * HOUR
        self.assertEqual(world.scheduled()["result"], "starting")
        self.assertEqual(world.scale_calls, [1, 0, 1])

    def test_stale_delivery_rejected(self):
        world = World("2026-12-29T09:05:01")
        self.assertEqual(world.scheduled("2026-12-29T09:00:00Z")["reason"], "stale scheduled start")
        self.assertEqual(world.scale_calls, [])

    def test_failed_start_can_be_retried(self):
        world = World()
        world.scale_error = RuntimeError("api down")
        with self.assertRaises(RuntimeError):
            world.scheduled("2026-12-29T09:00:00Z")
        self.assertNotIn("lease_owner", world.item)
        world.scale_error, world.now = None, world.now + 60
        self.assertEqual(world.scheduled("2026-12-29T09:00:00Z")["result"], "starting")

    def test_wake_while_awake_changes_nothing(self):
        world = World()
        world.awake()
        self.assertEqual(world.run("wake")["result"], "already awake")
        self.assertEqual(world.scheduled()["result"], "already awake")
        self.assertEqual(world.scale_calls, [1])

    def test_tick_never_wakes(self):
        world = World()
        for _ in range(5):
            world.run("tick")
            world.now += 60
        self.assertEqual(world.scale_calls, [])
        self.assertIn("TICK_OK", world.output.getvalue())

    def test_zero_workers_rejected(self):
        self.assertEqual(World(workers=0).run("wake")["result"], "rejected")

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            World().run("scale")


class IdleTests(unittest.TestCase):
    def test_boundary(self):
        world = World()
        world.awake(idle=1799)
        world.run("tick")
        self.assertEqual(world.scale_calls, [1])
        world.awake(idle=1800)
        world.run("tick")
        world.gone()
        world.run("tick")
        self.assertEqual(world.scale_calls, [1, 0])

    def test_needs_a_newer_sample(self):
        world = World()
        world.awake(idle=1800)
        world.on_sleep = None
        world.run("tick")
        self.assertEqual(world.scale_calls, [1])

    def test_activity_during_confirmation_cancels(self):
        for change in ({"busy": True}, {"idle": 0}, {"ready": False}, {"identity": "b", "idle": 0}):
            world = World()
            world.awake(idle=1800)
            world.on_sleep = lambda w=world, c=change: w.beat(**{"idle": 1800, **c})
            world.run("tick")
            self.assertEqual(world.scale_calls, [1], change)

    def test_replacement_during_confirmation_cancels(self):
        world = World()
        world.awake(idle=1800)

        def replace():
            world.beat(idle=1800)
            world.gone()
            world.serve("i-2")

        world.on_sleep = replace
        world.run("tick")
        self.assertEqual(world.scale_calls, [1])

    def test_second_busy_host_blocks(self):
        world = World(workers=2)
        world.awake("i-1", "i-2", idle=1800)
        world.on_sleep = None
        world.beat("i-2", busy=True)
        world.run("tick")
        self.assertEqual(world.scale_calls, [2])

    def test_stale_or_missing_sample_blocks(self):
        for broken in (lambda w: w.beat(idle=1800, age=46), lambda w: w.beats.clear()):
            world = World()
            world.awake(idle=1800)
            world.on_sleep = None
            broken(world)
            world.run("tick")
            self.assertEqual(world.scale_calls, [1])

    def test_unstable_fleet_blocks(self):
        def pending(w):
            w.instances["i-2"] = "Pending"

        def deploying(w):
            w.deployments = 2

        def refreshing(w):
            w.refreshes = [{"Status": "InProgress"}]

        for unsettle in (pending, deploying, refreshing):
            world = World()
            world.awake(idle=1800)
            unsettle(world)
            world.run("tick")
            self.assertEqual(world.scale_calls, [1], unsettle.__name__)


class OperatorTests(unittest.TestCase):
    def test_pause_survives_month_end_and_blocks_both_starts(self):
        world = World("2026-12-31T09:00:00")
        world.run("pause")
        world.now = at("2027-01-01T09:00:00")
        world.run("tick")
        self.assertEqual(world.run("wake")["reason"], "paused")
        self.assertEqual(world.scheduled()["reason"], "paused")
        world.run("resume")
        self.assertEqual(world.scale_calls, [])
        self.assertEqual(world.run("wake")["result"], "starting")

    def test_stop_waits_for_work_then_completes(self):
        world = World()
        world.awake(busy=True)
        self.assertEqual(world.run("stop")["result"], "draining")
        world.on_sleep = lambda: world.beat(idle=0)
        world.beat(idle=0)
        world.run("tick")
        self.assertEqual(world.scale_calls, [1, 0])

    def test_stop_during_cold_start(self):
        world = World()
        world.run("wake")
        world.instances["i-1"], world.tasks["i-1"] = "InService", ("RUNNING", "UNKNOWN")
        world.beat(ready=False, ever_ready=False)
        world.on_sleep = lambda: world.beat(ready=False, ever_ready=False)
        self.assertEqual(world.run("stop")["result"], "stopped")

    def test_stop_keeps_a_worker_that_served_but_is_now_unreadable(self):
        world = World()
        world.awake()
        world.beat(ready=False)
        world.on_sleep = lambda: world.beat(ready=False)
        self.assertEqual(world.run("stop")["result"], "draining")
        self.assertEqual(world.scale_calls, [1])

    def test_rejected_stop_is_retried(self):
        world = World()
        world.awake()
        world.scale_error = RuntimeError("api down")
        with self.assertRaises(RuntimeError):
            world.run("stop")
        world.scale_error = None
        world.run("tick")
        self.assertEqual(world.scale_calls, [1, 0])

    def test_lease(self):
        world = World()
        world.run("tick")
        world.item.update(lease_owner={"S": "other"}, lease_until={"N": str(int(world.now) + 500)})
        self.assertIn("skipped", world.run("tick")["result"])
        self.assertNotIn("TICK_OK", world.output.getvalue())
        self.assertEqual(world.run("wake")["result"], "rejected")
        with self.assertRaises(controller.LeaseBusy):
            world.scheduled()
        world.now += 600
        self.assertEqual(world.run("wake")["result"], "starting")

    def test_lost_lease_prevents_scaling(self):
        world = World()
        world.awake(idle=1800)

        def steal():
            world.beat(idle=1800)
            world.item["lease_owner"] = {"S": "other"}

        world.on_sleep = steal
        with self.assertRaises(World.exceptions.ConditionalCheckFailedException):
            world.run("tick")
        self.assertEqual(world.scale_calls, [1])

    def test_status(self):
        world = World()
        self.assertEqual(world.run("status")["phase"], "sleeping")
        world.run("wake")
        self.assertEqual(world.run("status")["phase"], "starting")
        world.awake(idle=60)
        world.now += 30
        status = world.run("status")
        self.assertEqual((status["phase"], status["idle_seconds"]), ("serving", 60))
        self.assertEqual(status["scaling_failures"], ["no capacity"])
        self.assertNotIn("lease_owner", world.item)
        world.on_sleep = None
        world.beat(busy=True)
        world.run("pause")
        self.assertEqual(world.run("status")["phase"], "draining")


class FaultTests(unittest.TestCase):
    def ticks(self, world, minutes):
        for _ in range(minutes):
            world.now += 60
            for host in world.beats:
                world.beat(host, ready=False, ever_ready=False)
            world.run("tick")

    def test_no_capacity_is_cancelled_after_15_minutes(self):
        world = World()
        world.run("wake")
        self.ticks(world, 15)
        self.assertEqual(world.scale_calls, [1])
        self.ticks(world, 5)
        self.assertEqual(world.scale_calls, [1, 0])
        self.assertEqual(len(world.alerts), 1)

    def test_partial_capacity_keeps_the_worker(self):
        world = World(workers=2)
        world.run("wake")
        world.serve("i-1")
        self.ticks(world, 17)
        self.assertEqual(world.scale_calls, [2, 1])

    def test_failed_cold_start_released_after_30_minutes(self):
        world = World()
        world.run("wake")
        world.instances["i-1"] = "InService"
        self.ticks(world, 29)
        self.assertEqual(world.scale_calls, [1])
        self.ticks(world, 2)
        self.assertEqual(world.scale_calls, [1, 0])

    def test_unhealthy_running_task_alerts_once_and_is_preserved(self):
        world = World()
        world.run("wake")
        world.instances["i-1"], world.tasks["i-1"] = "InService", ("RUNNING", "UNHEALTHY")
        self.ticks(world, 60)
        self.assertEqual(world.scale_calls, [1])
        self.assertEqual(len(world.alerts), 1)
        world.tasks.clear()  # a crash loop leaves a gap between tasks
        self.ticks(world, 1)
        self.assertEqual(world.scale_calls, [1, 0])

    def test_missing_telemetry_alerts_once(self):
        world = World()
        world.run("wake")
        world.serve()
        self.ticks(world, 60)
        self.assertEqual(world.scale_calls, [1])
        self.assertEqual(len(world.alerts), 1)
        self.assertIn("not reporting", world.alerts[0])

    def test_failed_alert_is_retried(self):
        world = World()
        world.run("wake")
        world.serve()
        world.sns_error = RuntimeError("sns down")
        self.ticks(world, 10)
        world.sns_error = None
        self.ticks(world, 2)
        self.assertEqual(len(world.alerts), 1)

    def test_unowned_capacity_is_adopted(self):
        world = World()
        world.desired = 1
        world.serve()
        world.beat()
        world.run("tick")
        self.assertIsNotNone(world.state["session"])
        self.assertEqual(len(world.alerts), 1)

    def test_external_stop_and_slow_scale_in_alert(self):
        world = World()
        world.run("wake")
        world.desired = 0
        self.ticks(world, 5)
        self.assertEqual(len(world.alerts), 1)
        world.awake()
        world.run("stop")
        self.ticks(world, 20)
        self.assertEqual(len(world.alerts), 2)


class AccountingTests(unittest.TestCase):
    def test_partial_hours_and_repeated_tick(self):
        world = World()
        world.awake(busy=True)
        world.now += 1800
        world.beat(busy=True)
        world.run("tick")
        world.run("tick")
        self.assertEqual(world.state["consumed_seconds"], 1800)

    def test_pending_capacity_counts(self):
        world = World()
        world.run("wake")
        world.now += 300
        world.run("tick")
        self.assertEqual(world.state["consumed_seconds"], 300)

    def test_two_workers_and_overlap(self):
        world = World(workers=2)
        world.awake("i-1", "i-2", busy=True)
        world.instances["i-3"] = "Terminating"
        world.run("tick")
        world.now += 100
        world.run("tick")
        self.assertEqual(world.state["consumed_seconds"], 300)

    def test_terminating_counts_and_sleep_is_free(self):
        world = World()
        world.awake()
        world.run("stop")
        world.instances["i-1"] = "Terminating"
        world.run("tick")
        before = world.state["consumed_seconds"]
        world.now += 60
        world.gone()
        world.run("tick")
        self.assertEqual(world.state["consumed_seconds"], before + 60)
        world.now += 9999
        world.run("tick")
        self.assertEqual(world.state["consumed_seconds"], before + 60)

    def test_month_rollover_splits_the_interval(self):
        world = World("2026-12-31T23:50:00")
        world.awake(busy=True)
        world.now += 1200
        world.beat(busy=True)
        world.run("tick")
        self.assertEqual((world.state["month"], world.state["consumed_seconds"]), ("2027-01", 600))

    def test_admission_needs_a_useful_session(self):
        for remaining, expected in ((2700, "starting"), (2699, "rejected")):
            world = World()
            world.run("tick")
            world.edit(consumed_seconds=113 * HOUR - remaining)
            self.assertEqual(world.run("wake")["result"], expected)

    def test_allowance_stops_only_idle_workers_and_alerts_once(self):
        world = World()
        world.awake(busy=True)
        world.edit(consumed_seconds=113 * HOUR)
        for _ in range(3):
            world.run("tick")
        self.assertEqual(world.scale_calls, [1])
        self.assertEqual(len(world.alerts), 1)
        world.edit(consumed_seconds=115 * HOUR)
        world.run("tick")
        self.assertEqual(len(world.alerts), 2)
        world.beat(idle=0)
        world.on_sleep = lambda: world.beat(idle=3)
        world.run("tick")
        self.assertEqual(world.scale_calls, [1, 0])
        self.assertEqual(world.run("wake")["result"], "rejected")


if __name__ == "__main__":
    unittest.main()
