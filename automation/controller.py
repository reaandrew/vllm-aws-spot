"""Cost controller for the vLLM worker group. The only writer of its live desired capacity."""
import json
import os
import time
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FRESH_SECONDS = 45
CONFIRM_SECONDS = 20
ACQUIRE_SECONDS = 15 * 60
COLD_START_SECONDS = 30 * 60
STARTUP_ALLOWANCE_SECONDS = 15 * 60
STALE_WAKE_SECONDS = 5 * 60
TELEMETRY_GRACE_SECONDS = 5 * 60
SCALE_IN_ALERT_SECONDS = 15 * 60
LEASE_SECONDS = 100  # longer than the 90 second Lambda timeout
LEASE_WAIT_SECONDS = 40
NOTIFIED_RETENTION_SECONDS = 40 * 86400
ACTIONS = ("tick", "scheduled_wake", "wake", "stop", "pause", "resume", "status")
TERMINATING = ("Terminating", "Terminating:Wait", "Terminating:Proceed", "Terminated")


class LeaseBusy(Exception):
    pass


def new_state():
    return {
        "month": None,
        "consumed_seconds": 0.0,
        "last_account_at": None,
        "last_count": 0,
        "paused": False,
        "stop_requested": False,
        "last_wake_date": None,
        "session": None,
        "stopped_at": None,
        "last_action": None,
        "last_failure": None,
        "notified": {},
    }


def month_of(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m")


def month_start(epoch):
    start = datetime.fromtimestamp(epoch, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp()


def accrue(state, now):
    """Charge elapsed time at the previous worker count. Only the current UTC month is kept."""
    last = state["last_account_at"]
    if last is not None and now <= last:
        return
    if state["month"] != month_of(now):
        state["month"] = month_of(now)
        state["consumed_seconds"] = 0.0
    if last is not None:
        state["consumed_seconds"] += (now - max(last, month_start(now))) * state["last_count"]
    state["last_account_at"] = now


class Controller:
    def __init__(self, env, clients, clock=time.time, sleep=time.sleep):
        self.env = env
        self.asg, self.ecs, self.ddb, self.sns = (clients[k] for k in ("autoscaling", "ecs", "dynamodb", "sns"))
        self.clock, self.sleep = clock, sleep
        self.workers = int(env["WORKERS"])
        self.idle_seconds = int(env["IDLE_SECONDS"])
        self.limit_seconds = int(env["LIMIT_SECONDS"])
        self.owner = uuid.uuid4().hex

    # State. One JSON document guarded by a short lease.

    def key(self):
        return {"TableName": self.env["TABLE_NAME"], "Key": {"pk": {"S": "state"}}}

    @staticmethod
    def decode(item):
        return {**new_state(), **json.loads(item.get("data", {}).get("S", "{}"))}

    def acquire(self, wait):
        deadline = self.clock() + wait
        while True:
            now = self.clock()
            try:
                result = self.ddb.update_item(
                    **self.key(),
                    UpdateExpression="SET lease_owner = :me, lease_until = :until",
                    ConditionExpression="attribute_not_exists(lease_until) OR lease_until < :now",
                    ExpressionAttributeValues={
                        ":me": {"S": self.owner},
                        ":until": {"N": str(int(now) + LEASE_SECONDS)},
                        ":now": {"N": str(int(now))},
                    },
                    ReturnValues="ALL_NEW",
                )
                return self.decode(result["Attributes"])
            except self.ddb.exceptions.ConditionalCheckFailedException:
                if self.clock() >= deadline:
                    raise LeaseBusy from None
                self.sleep(2)

    def save(self, state):
        """Fails if another invocation has taken over, which stops stale decisions."""
        self.ddb.update_item(
            **self.key(),
            UpdateExpression="SET #data = :data",
            ConditionExpression="lease_owner = :me",
            ExpressionAttributeNames={"#data": "data"},
            ExpressionAttributeValues={":data": {"S": json.dumps(state)}, ":me": {"S": self.owner}},
        )

    def release(self):
        try:
            self.ddb.update_item(
                **self.key(),
                UpdateExpression="REMOVE lease_owner, lease_until",
                ConditionExpression="lease_owner = :me",
                ExpressionAttributeValues={":me": {"S": self.owner}},
            )
        except Exception as error:  # the lease expires by itself
            print(json.dumps({"event": "release_failed", "error": type(error).__name__}))

    # Observation.

    def fleet(self):
        groups = self.asg.describe_auto_scaling_groups(AutoScalingGroupNames=[self.env["ASG_NAME"]])
        group = groups["AutoScalingGroups"][0]
        instances = {i["InstanceId"]: i["LifecycleState"] for i in group.get("Instances", [])}
        hosts = {
            i: {"lifecycle": s, "status": None, "agent": False, "tasks": []}
            for i, s in instances.items()
            if s not in TERMINATING
        }
        result = {
            "desired": group["DesiredCapacity"],
            "observed": len(instances),
            "hosts": hosts,
            "stable": False,
        }
        if not instances:
            return result

        cluster = self.env["CLUSTER"]
        by_arn = {}
        arns = self.ecs.list_container_instances(cluster=cluster)["containerInstanceArns"]
        if arns:
            described = self.ecs.describe_container_instances(cluster=cluster, containerInstances=arns)
            for item in described["containerInstances"]:
                host = hosts.get(item.get("ec2InstanceId"))
                if host is not None:
                    host.update(status=item["status"], agent=item["agentConnected"])
                    by_arn[item["containerInstanceArn"]] = host
        arns = self.ecs.list_tasks(cluster=cluster, serviceName=self.env["SERVICE"])["taskArns"]
        if arns:
            for task in self.ecs.describe_tasks(cluster=cluster, tasks=arns)["tasks"]:
                host = by_arn.get(task.get("containerInstanceArn"))
                if host is not None:
                    host["tasks"].append({"status": task["lastStatus"], "health": task.get("healthStatus")})

        service = self.ecs.describe_services(cluster=cluster, services=[self.env["SERVICE"]])["services"][0]
        refreshes = self.asg.describe_instance_refreshes(AutoScalingGroupName=self.env["ASG_NAME"], MaxRecords=1)
        refreshing = any(
            r["Status"] in ("Pending", "InProgress", "Cancelling", "RollbackInProgress", "Baking")
            for r in refreshes["InstanceRefreshes"]
        )
        result["stable"] = (
            len(instances) == len(hosts) == result["desired"]
            and all(h["lifecycle"] == "InService" for h in hosts.values())
            and len(service["deployments"]) == 1
            and service["pendingCount"] == 0
            and not refreshing
        )
        return result

    def heartbeats(self, hosts):
        beats = {}
        for host in hosts:
            item = self.ddb.get_item(
                TableName=self.env["TABLE_NAME"], Key={"pk": {"S": f"worker#{host}"}}, ConsistentRead=True
            ).get("Item")
            if item:
                beats[host] = {
                    "sample": (item["identity"]["S"], int(item["sequence"]["N"])),
                    "observed_at": int(item["observed_at"]["N"]),
                    "ready": item["ready"]["BOOL"],
                    "busy": item["busy"]["BOOL"],
                    "ever_ready": item["ever_ready"]["BOOL"],
                    "idle_seconds": int(item["idle_seconds"]["N"]),
                }
        return beats

    def fresh(self, beat):
        return beat is not None and abs(self.clock() - beat["observed_at"]) <= FRESH_SECONDS

    def idle_for(self, beat, seconds):
        return self.fresh(beat) and beat["ready"] and not beat["busy"] and beat["idle_seconds"] >= seconds

    def fully_idle(self, fleet, beats):
        """Every host proves a full idle window and nothing is in transition."""
        return (
            fleet["stable"]
            and bool(fleet["hosts"])
            and all(
                serving(host) and self.idle_for(beats.get(name), self.idle_seconds)
                for name, host in fleet["hosts"].items()
            )
        )

    def clear_of_work(self, fleet, beats):
        """For an explicit stop: each host is idle now or has never been able to serve."""

        def clear(name, host):
            beat = beats.get(name)
            if self.idle_for(beat, 0) or not running(host):
                return True
            return self.fresh(beat) and not beat["ever_ready"] and not serving(host)

        return all(clear(name, host) for name, host in fleet["hosts"].items())

    # Effects.

    def notify(self, state, key, message):
        """Send each distinct alert once. A failed publish is retried on the next tick."""
        if key in state["notified"]:
            return
        print(json.dumps({"event": "alert", "key": key, "message": message}))
        try:
            self.sns.publish(
                TopicArn=self.env["TOPIC_ARN"], Subject=f"[{self.env['NAME']}] vLLM controller"[:100], Message=message
            )
            state["notified"][key] = int(self.clock())
        except Exception as error:  # alerting must never block cost control
            print(json.dumps({"event": "alert_failed", "error": type(error).__name__}))

    def fail(self, state, key, message):
        state["last_failure"] = {"at": int(self.clock()), "message": message}
        self.notify(state, key, message)

    def set_desired(self, state, count, reason):
        state["last_action"] = {"at": int(self.clock()), "action": f"set capacity to {count}", "reason": reason}
        self.save(state)
        self.asg.set_desired_capacity(
            AutoScalingGroupName=self.env["ASG_NAME"], DesiredCapacity=count, HonorCooldown=False
        )
        if count == 0:  # only after success, so a rejected stop is tried again
            state.update(session=None, stop_requested=False, stopped_at=self.clock())
        print(json.dumps({"event": "capacity", "desired": count, "reason": reason}))

    def confirm_and_stop(self, state, fleet, beats, check, reason):
        """Wait for a newer sample from each host, then recheck everything before scaling in."""
        before = {name: beat["sample"] for name, beat in beats.items()}
        deadline = self.clock() + CONFIRM_SECONDS
        while before:
            self.sleep(3)
            beats = self.heartbeats(fleet["hosts"])
            if all(name in beats and beats[name]["sample"] != old for name, old in before.items()):
                break
            if self.clock() >= deadline:
                return False
        again = self.fleet()
        if again["hosts"].keys() != fleet["hosts"].keys() or again["desired"] != fleet["desired"]:
            return False
        if not check(again, beats):
            return False
        self.set_desired(state, 0, reason)
        return True

    # Decisions.

    def exhausted(self, state):
        return state["consumed_seconds"] >= self.limit_seconds

    def account(self, state, fleet):
        accrue(state, self.clock())
        state["last_count"] = max(fleet["desired"], fleet["observed"])

    def reconcile(self, state, fleet):
        now, hosts = self.clock(), fleet["hosts"]
        cutoff = now - NOTIFIED_RETENTION_SECONDS
        state["notified"] = {k: at for k, at in state["notified"].items() if at > cutoff}

        if self.exhausted(state):
            hours = self.limit_seconds // 3600
            self.notify(
                state,
                f"budget#{state['month']}",
                f"The {hours} worker-hour allowance for {state['month']} is used. New starts are blocked until next "
                "month (UTC). Running workers stop as soon as they are idle.",
            )
            if fleet["desired"] and state["consumed_seconds"] > self.limit_seconds + 3600:
                day = datetime.fromtimestamp(now, timezone.utc).date()
                self.notify(state, f"overrun#{day}", "A worker is still running over the monthly allowance.")

        if fleet["desired"] == 0:
            session = state["session"]
            if session and not hosts and now - session["started_at"] > 120:
                self.fail(state, f"lost#{session['started_at']}", "Capacity returned to zero outside the controller.")
                state["session"] = None
            if hosts and state["stopped_at"] and now - state["stopped_at"] > SCALE_IN_ALERT_SECONDS:
                self.fail(state, f"scale-in#{state['stopped_at']}", "Workers are still running 15 minutes after a stop.")
            if not state["session"]:
                state["stop_requested"] = False
            return

        session = state["session"]
        if session is None:
            session = state["session"] = {"started_at": now, "short_since": None, "healthy_at": None, "blind_since": None}
            self.notify(state, f"adopt#{now}", "Found running capacity that the controller did not start. Now managing it.")
        started = session["started_at"]

        beats = self.heartbeats(hosts)
        if any(serving(h) for h in hosts.values()) or any(self.fresh(b) and b["ready"] for b in beats.values()):
            session["healthy_at"] = now

        # No Spot capacity: drop the outstanding demand but keep any worker already held.
        if len(hosts) >= fleet["desired"]:
            session["short_since"] = None
        elif session["short_since"] is None:
            session["short_since"] = now
        elif now - session["short_since"] >= ACQUIRE_SECONDS:
            message = f"No Spot capacity after 15 minutes. Reduced the request to {len(hosts)} worker(s)."
            session["short_since"] = None
            self.set_desired(state, len(hosts), "Spot capacity unavailable")
            self.fail(state, f"acquire#{started}#{now}", message)
            return

        # Never or no longer healthy. Cancel only when no task could be holding work.
        if now - max(started, session["healthy_at"] or 0) >= COLD_START_SECONDS:
            if any(running(h) for h in hosts.values()):
                self.fail(state, f"unverified#{started}", "A vLLM task has not been healthy for 30 minutes. Check its logs.")
            else:
                self.set_desired(state, 0, "vLLM did not start")
                self.fail(state, f"cold-start#{started}", "vLLM did not start within 30 minutes. The worker was released.")
                return

        blind = any(serving(h) and not (self.fresh(beats.get(n)) and beats[n]["ready"]) for n, h in hosts.items())
        if not blind:
            session["blind_since"] = None
        elif session["blind_since"] is None:
            session["blind_since"] = now
        elif now - session["blind_since"] >= TELEMETRY_GRACE_SECONDS:
            self.fail(
                state,
                f"telemetry#{started}",
                "A healthy worker is not reporting activity, so idle shutdown is blocked. Check it or stop it manually.",
            )

        if state["paused"] or state["stop_requested"] or self.exhausted(state):
            check = self.clear_of_work
            reason = "paused" if state["paused"] else "stop requested" if state["stop_requested"] else "allowance used"
        else:
            check, reason = self.fully_idle, "idle"
        if check(fleet, beats):
            self.confirm_and_stop(state, fleet, beats, check, reason)

    def wake(self, state, fleet, scheduled_time=None):
        now = self.clock()
        if scheduled_time is not None:
            due = datetime.fromisoformat(scheduled_time.replace("Z", "+00:00"))
            if not -60 <= now - due.timestamp() <= STALE_WAKE_SECONDS:
                self.fail(state, f"stale#{scheduled_time}", "Ignored a scheduled start delivered outside its window.")
                return rejected("stale scheduled start")
            local_date = due.astimezone(ZoneInfo(self.env["SCHEDULE_TIMEZONE"])).date().isoformat()
            if state["last_wake_date"] == local_date:
                return rejected("already started today")

        needed = self.workers * (self.idle_seconds + STARTUP_ALLOWANCE_SECONDS)
        if state["paused"]:
            return rejected("paused")
        if self.workers == 0:
            return rejected("workers is set to 0")
        if self.limit_seconds - state["consumed_seconds"] < needed:
            self.notify(state, f"blocked#{state['month']}", "A start was refused because the monthly allowance is used up.")
            return rejected("monthly allowance exhausted")

        if fleet["desired"] > 0:
            state["stop_requested"] = False
            result = {"result": "already awake", "target": fleet["desired"]}
        else:
            state["session"] = {"started_at": now, "short_since": None, "healthy_at": None, "blind_since": None}
            state["stop_requested"] = False
            state["last_count"] = max(self.workers, fleet["observed"])
            self.set_desired(state, self.workers, "scheduled start" if scheduled_time else "manual start")
            result = {"result": "starting", "target": self.workers}
        if scheduled_time is not None:
            # Recorded after the start succeeds so that a failed attempt can be retried.
            state["last_wake_date"] = local_date
        return result

    def run(self, event):
        action = event.get("action")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        if action == "status":
            return self.status()
        try:
            state = self.acquire(0 if action == "tick" else LEASE_WAIT_SECONDS)
        except LeaseBusy:
            if action == "tick":
                return {"result": "skipped, another operation is running"}
            if action == "scheduled_wake":
                raise  # let Lambda retry inside the validity window
            return rejected("busy, try again shortly")
        try:
            fleet = self.fleet()
            self.account(state, fleet)
            if action == "pause":
                state["paused"] = True
            elif action == "resume":
                state["paused"] = False
            elif action == "stop" and fleet["desired"]:
                state["stop_requested"] = True
            # Persist accounting and intent before anything that can fail.
            self.save(state)

            if action in ("wake", "scheduled_wake"):
                result = self.wake(state, fleet, event["scheduled_time"] if action == "scheduled_wake" else None)
            elif action == "resume":
                result = {"result": "resumed"}
            else:
                self.reconcile(state, fleet)
                stopping = state["session"] is None
                result = {"result": "stopped" if stopping else "running" if action == "tick" else "draining"}
            self.save(state)
        finally:
            self.release()
        if action == "tick":
            print("TICK_OK")
        return result

    def status(self):
        item = self.ddb.get_item(**self.key(), ConsistentRead=True).get("Item", {})
        state, fleet = self.decode(item), self.fleet()
        accrue(state, self.clock())
        beats = self.heartbeats(fleet["hosts"])
        used = state["consumed_seconds"]
        blocked = self.limit_seconds - used < self.workers * (self.idle_seconds + STARTUP_ALLOWANCE_SECONDS)
        if fleet["desired"] == 0:
            phase = "paused" if state["paused"] else "budget-blocked" if blocked else "sleeping"
            if fleet["observed"]:
                phase += ", workers terminating"
        elif state["paused"] or state["stop_requested"] or self.exhausted(state):
            phase = "draining"
        elif any(serving(h) for h in fleet["hosts"].values()):
            phase = "serving"
        else:
            phase = "starting"
        idle = [b["idle_seconds"] for b in beats.values() if self.fresh(b) and b["ready"]]
        activities = self.asg.describe_scaling_activities(AutoScalingGroupName=self.env["ASG_NAME"], MaxRecords=10)
        return {
            "phase": phase,
            "paused": state["paused"],
            "budget_blocked": blocked,
            "desired": fleet["desired"],
            "observed": fleet["observed"],
            "hosts": {n: {**h, "telemetry": self.fresh(beats.get(n))} for n, h in fleet["hosts"].items()},
            "idle_seconds": min(idle) if idle else None,
            "idle_timeout_seconds": self.idle_seconds,
            "last_action": state["last_action"],
            "last_failure": state["last_failure"],
            "scaling_failures": [
                a.get("StatusMessage", a["StatusCode"])
                for a in activities["Activities"]
                if a["StatusCode"] in ("Failed", "Cancelled")
            ][:3],
            "month": state["month"],
            "worker_hours_used": round(used / 3600, 2),
            "worker_hours_remaining": round(max(0, self.limit_seconds - used) / 3600, 2),
            "estimated_worker_usd": round(used / 3600 * float(self.env["HOURLY_RATE"]), 2),
            "schedule": {
                "enabled": self.env["SCHEDULE_ENABLED"] == "true",
                "cron": self.env["STARTUP_CRON"],
                "timezone": self.env["SCHEDULE_TIMEZONE"],
            },
        }


def running(host):
    return any(t["status"] != "STOPPED" and t["status"] not in ("PROVISIONING", "PENDING") for t in host["tasks"])


def serving(host):
    return any(t["status"] == "RUNNING" and t["health"] == "HEALTHY" for t in host["tasks"])


def rejected(reason):
    return {"result": "rejected", "reason": reason}


def handler(event, _context):
    # Provided by the Lambda runtime, not needed by the offline tests.
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 3})
    clients = {name: boto3.client(name, config=config) for name in ("autoscaling", "ecs", "dynamodb", "sns")}
    return Controller(os.environ, clients).run(event)
