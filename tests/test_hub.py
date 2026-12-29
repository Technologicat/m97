import asyncio
import time

import pytest

from m97 import hub as hub_module
from m97.settings import load, merge


RAVEN = {"raven-server": {"command": "/opt/raven/raven-server"}, "raven-mcp": {"command": "/opt/raven/raven-mcp"}}


def make_hub(monkeypatch, tmp_path, *, start, stop, overrides=None):
    """A hub whose services `start` and `stop` as given. A start or stop that succeeds sets the hub's state as
    podman's event, or a unit's going active or inactive, would; `services.state`, `services.unit_info`
    and `services.listen_scope` answer from it, and the I/O pressure is unknown, so that no test asks the
    real podman, systemd or kernel."""
    settings = merge(load("/nonexistent/settings.toml"), overrides or {})
    hub = hub_module.Hub(settings, state_path=tmp_path / "state.json")

    async def started(service, *, lan):
        maybe_error = await start(service, lan=lan)
        if not maybe_error:
            hub.state[service.key] = "running"
        return maybe_error

    async def stopped(service):
        maybe_error = await stop(service)
        if not maybe_error:
            hub.state[service.key] = None
        return maybe_error

    async def state(service):
        return hub.state[service.key]

    async def unit_info(unit):
        key = next(k for k, service in hub.services.items() if service.unit == unit)
        return {"ActiveState": "active" if hub.state[key] == "running" else "inactive", "Result": "success",
                "ExecMainStatus": "0", "ControlGroup": ""}

    monkeypatch.setattr(hub_module.services, "start", started)
    monkeypatch.setattr(hub_module.services, "stop", stopped)
    def listen_scope(port):
        running = [k for k, service in hub.services.items() if service.port == port and hub.state[k] == "running"]
        return "all" if running else None

    monkeypatch.setattr(hub_module.services, "state", state)
    monkeypatch.setattr(hub_module.services, "unit_info", unit_info)
    monkeypatch.setattr(hub_module.services, "listen_scope", listen_scope)
    # No pressure reading and no settling time: starts are spaced only in the tests about that.
    monkeypatch.setattr(hub_module.sensors, "io_pressure", lambda: None)
    monkeypatch.setattr(hub_module, "START_SETTLE", 0.0)
    monkeypatch.setattr(hub_module, "START_POLL", 0.005)

    async def decision():
        return hub.access
    monkeypatch.setattr(hub, "decision", decision)
    return hub


def test_stop_cancels_a_start_under_way(monkeypatch, tmp_path):
    events = []

    async def start(service, *, lan):
        events.append("start")
        try:
            await asyncio.sleep(3600)          # a slow load
        except asyncio.CancelledError:
            events.append("start cancelled")
            raise

    async def stop(service):
        events.append("stop")

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.start_service("gufo")
        await asyncio.sleep(0.01)
        assert hub.status("gufo") == "starting"
        hub.stop_service("gufo")
        await asyncio.sleep(0.01)
        return hub

    hub = asyncio.run(scenario())
    assert events == ["start", "start cancelled", "stop"]
    assert hub.action["gufo"] is None
    assert hub.error["gufo"] == ""


def test_failed_start_reports_error(monkeypatch, tmp_path):
    async def start(service, *, lan):
        return "gufo stopped while starting"

    async def stop(service):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.start_service("gufo")
        await asyncio.sleep(0.01)
        return hub

    hub = asyncio.run(scenario())
    assert hub.error["gufo"] == "gufo stopped while starting"
    assert hub.action["gufo"] is None


def test_wanted_state_is_remembered_and_a_crash_reported_after_a_reboot(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
    hub.state["gufo"] = "running"
    hub._remember(now=100.0)
    assert hub.want["gufo"] == "running"
    # It dies by itself; the crash is seen live, then it stays down past the grace period.
    hub.state["gufo"] = "exited"
    hub._crash["gufo"] = "gufo stopped unexpectedly"
    hub._remember(now=101.0)
    assert hub.want["gufo"] == "running", "not yet: a shutdown would look the same for these few seconds"
    hub._remember(now=131.0)
    assert hub.want["gufo"] == "stopped"
    # After a restart of m97, the state and the reason are back.
    again = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
    assert again.want["gufo"] == "stopped"
    assert again.problem["gufo"] == "gufo stopped unexpectedly"


def test_pending_autostart_is_not_forgotten_while_waiting_for_the_network(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
    hub.want["gufo"] = "running"
    hub._autostart_pending.add("gufo")
    hub._remember(now=0.0)
    hub._remember(now=100.0)       # longer than the grace period, still waiting
    assert hub.want["gufo"] == "running"
    hub._autostart_pending.clear()
    hub._remember(now=101.0)
    hub._remember(now=200.0)
    assert hub.want["gufo"] == "stopped", "control: without the pending autostart, the grace period applies"


def test_autostart_starts_gufo_first_and_open_webui_after_it(monkeypatch, tmp_path):
    events = []

    async def start(service, *, lan):
        events.append(f"start {service.key}")
        await asyncio.sleep(0.05)              # a load
        events.append(f"ready {service.key}")

    async def nothing(*args, **kwargs):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=nothing)
        monkeypatch.setattr(hub_module.services, "container_state", nothing)
        monkeypatch.setattr(hub_module.access, "network_started", lambda timeout: True)
        hub.want = {"openwebui": "running", "gufo": "running"}
        await hub._autostart()
        await asyncio.gather(*hub._action_tasks.values())

    asyncio.run(scenario())
    assert events == ["start gufo", "ready gufo", "start openwebui", "ready openwebui"]


def test_a_running_container_is_unknown_until_its_readiness_is_checked(monkeypatch, tmp_path):
    # Just after m97 starts, the container is known to run but nobody has asked the service yet: saying
    # "starting" there told an agent a server up for hours was still loading.
    async def nothing(*args, **kwargs):
        return None

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
    monkeypatch.setattr(hub_module.services, "answers", lambda url: True)
    monkeypatch.setattr(hub_module.services, "listen_scopes", lambda ports: dict.fromkeys(ports, "all"))
    monkeypatch.setattr(hub_module.services, "container_cgroup", nothing)
    hub._sample = lambda: {}

    async def scenario():
        hub._on_container("open-webui", "running", None)
        assert hub.status("openwebui") == "unknown"
        await hub._tick()
        assert hub.status("openwebui") == "running"
        hub._on_container("open-webui", "exited", None)
        hub._on_container("open-webui", "running", None)
        assert hub.status("openwebui") == "unknown", "a restarted container is checked afresh"

    asyncio.run(scenario())


def _gated_actions(events):
    """A start and a stop that log themselves and wait on a gate each, so a test can look in between."""
    gates = {"start": asyncio.Event(), "stop": asyncio.Event()}

    async def start(service, *, lan):
        events.append("start")
        try:
            await gates["start"].wait()
        except asyncio.CancelledError:
            events.append("start cancelled")
            raise

    async def stop(service):
        events.append("stop")
        await gates["stop"].wait()

    return gates, start, stop


def test_restart_stops_then_starts_and_stays_wanted_running(monkeypatch, tmp_path):
    events = []
    gates, start, stop = _gated_actions(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.state["gufo"] = "running"
        hub._remember(now=0.0)
        assert hub.want["gufo"] == "running"
        outcome = asyncio.create_task(hub.run_action("gufo", "restart"))
        await asyncio.sleep(0.01)
        assert hub.status("gufo") == "stopping"
        hub.state["gufo"] = None          # the container is gone while the restart is between its halves
        hub._remember(now=1.0)
        assert hub.want["gufo"] == "running", "a restart must not record the service as wanted stopped"
        gates["stop"].set()
        await asyncio.sleep(0.01)
        assert hub.status("gufo") == "starting"
        gates["start"].set()
        return hub, await outcome

    hub, outcome = asyncio.run(scenario())
    assert events == ["stop", "start"]
    assert outcome == ("running", "")
    assert hub._restarting == set()


def test_a_plain_stop_is_recorded_as_wanted_stopped(monkeypatch, tmp_path):
    # The control for the test above: the same moment in a stop, not a restart.
    events = []
    gates, start, stop = _gated_actions(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.state["gufo"] = "running"
        hub._remember(now=0.0)
        hub.stop_service("gufo")
        await asyncio.sleep(0.01)
        hub.state["gufo"] = None
        hub._remember(now=1.0)
        gates["stop"].set()
        await asyncio.sleep(0.01)
        return hub

    assert asyncio.run(scenario()).want["gufo"] == "stopped"


def test_stop_cancels_a_restart_and_start_is_refused_during_one(monkeypatch, tmp_path):
    events = []
    gates, start, stop = _gated_actions(events)
    gates["stop"].set()

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        restart = hub.restart_service("gufo")
        await asyncio.sleep(0.01)
        assert hub.status("gufo") == "starting"
        assert hub.start_service("gufo") is None
        assert await hub.run_action("gufo", "start") is None
        assert hub.restart_service("gufo") is restart, "a second restart joins the one under way"
        hub.stop_service("gufo")
        await asyncio.sleep(0.01)
        return hub

    hub = asyncio.run(scenario())
    assert events == ["stop", "start", "start cancelled", "stop"]
    assert hub.action["gufo"] is None
    assert hub._restarting == set()


def test_failed_stop_skips_the_start_of_a_restart(monkeypatch, tmp_path):
    events = []

    async def start(service, *, lan):
        events.append("start")

    async def stop(service):
        events.append("stop")
        return "The gufo container is still there"

    hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
    status, error = asyncio.run(hub.run_action("gufo", "restart"))
    assert events == ["stop"]
    assert error == "The gufo container is still there"


def test_start_of_a_running_service_succeeds_without_acting(monkeypatch, tmp_path):
    events = []

    async def start(service, *, lan):
        events.append("start")
        return "gufo is already running."

    async def stop(service):
        events.append("stop")

    hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
    hub.state["gufo"], hub.ready["gufo"], hub.ready_known["gufo"] = "running", True, True
    assert asyncio.run(hub.run_action("gufo", "start")) == ("running", "")
    assert events == []
    assert hub._crash["gufo"] == ""


# --------------------------------------------------------------------------------
# Services run as systemd units

def test_autostart_brings_up_raven_server_before_raven_mcp(monkeypatch, tmp_path):
    events = []

    async def start(service, *, lan):
        events.append(f"start {service.key}")
        await asyncio.sleep(0.05)
        events.append(f"ready {service.key}")

    async def nothing(*args, **kwargs):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=nothing, overrides=RAVEN)
        monkeypatch.setattr(hub_module.access, "network_started", lambda timeout: True)
        hub.want = {"raven-mcp": "running", "raven-server": "running", "gufo": None, "openwebui": None}
        await hub._autostart()

    asyncio.run(scenario())
    assert events == ["start raven-server", "ready raven-server", "start raven-mcp", "ready raven-mcp"]


def test_a_service_started_outside_m97_is_not_stopped_nor_wanted_stopped(monkeypatch, tmp_path):
    actions_seen = []

    async def start(service, *, lan):
        raise AssertionError("nothing should be started")

    async def stop(service):
        actions_seen.append(hub.action[service.key])
        return f"{service.title} was started outside m97, so m97 does not stop it."

    hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop, overrides=RAVEN)
    hub.state["raven-mcp"], hub.ready["raven-mcp"], hub.ready_known["raven-mcp"] = "outside", True, True
    hub._remember(now=0.0)
    assert hub.want["raven-mcp"] == "running", "seen running counts as wanted running, whoever started it"
    status, error = asyncio.run(hub.run_action("raven-mcp", "stop"))
    assert "started outside m97" in error
    assert actions_seen == [None], "no stop was under way while it was refused"
    assert status == "running"
    hub._remember(now=100.0)
    assert hub.want["raven-mcp"] == "running"


def _unit_hub(monkeypatch, tmp_path, infos):
    """A hub with the Raven units, whose systemd answers `infos` in turn: (ActiveState, Result) pairs."""
    async def nothing(*args, **kwargs):
        return None

    answers = iter(infos)

    async def unit_info(unit):
        active, result = next(answers)
        return {"ActiveState": active, "Result": result, "ExecMainStatus": "3", "ControlGroup": ""}

    async def log_tail(service, lines):
        return "OSError: boom"

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing, overrides=RAVEN)
    monkeypatch.setattr(hub_module.services, "unit_info", unit_info)
    monkeypatch.setattr(hub_module.services, "log_tail", log_tail)
    return hub


def test_a_unit_that_fails_by_itself_is_reported(monkeypatch, tmp_path):
    hub = _unit_hub(monkeypatch, tmp_path, [("active", "success"), ("active", "success"), ("failed", "exit-code")])
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=True))
    assert hub.state["raven-mcp"] == "running" and hub.error["raven-mcp"] == ""
    # The port closes; systemd still says active for a moment, then failed.
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=False, settle=0))
    assert hub.state["raven-mcp"] == "failed"
    assert "raven-mcp stopped unexpectedly" in hub.error["raven-mcp"] and "(exit code 3)" in hub.error["raven-mcp"]
    assert "journalctl --user -u m97-raven-mcp" in hub.error["raven-mcp"]
    assert "OSError: boom" in hub._crash["raven-mcp"]


def test_a_killed_unit_is_reported_without_an_exit_code(monkeypatch, tmp_path):
    hub = _unit_hub(monkeypatch, tmp_path, [("active", "success"), ("failed", "signal")])
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=True))
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=False, settle=0))
    assert "(signal)" in hub.error["raven-mcp"] and "exit code" not in hub.error["raven-mcp"]


def test_a_stopped_container_reads_stopped_before_podman_s_event(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
        _set_running(hub, "openwebui")
        # podman has removed the container, and its event of that has not reached the hub yet.
        monkeypatch.setattr(hub_module.services, "stop", nothing)
        monkeypatch.setattr(hub_module.services, "state", nothing)
        return await hub.run_action("openwebui", "stop")

    assert asyncio.run(scenario()) == ("stopped", ""), "the state waited for podman's event"


def test_a_stopped_unit_reads_stopped_before_the_next_sample(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing, overrides=RAVEN)
        # As the last sample left it: the unit active, its port open.
        hub.state["raven-server"], hub._unit_active["raven-server"] = "running", "active"
        hub._listening["raven-server"] = True
        hub.ready["raven-server"] = hub.ready_known["raven-server"] = True
        return await hub.run_action("raven-server", "stop")

    assert asyncio.run(scenario()) == ("stopped", ""), "the port as last sampled made it read as run outside m97"


def test_a_unit_found_failed_at_the_first_look_is_not_news(monkeypatch, tmp_path):
    hub = _unit_hub(monkeypatch, tmp_path, [("failed", "exit-code")])
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=False, settle=0))
    assert hub.state["raven-mcp"] == "failed"
    assert hub.error["raven-mcp"] == ""


def test_a_unit_stopped_from_a_shell_is_not_a_crash(monkeypatch, tmp_path):
    hub = _unit_hub(monkeypatch, tmp_path, [("active", "success"), ("inactive", "success")])
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=True))
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=False, settle=0))
    assert hub.state["raven-mcp"] is None and hub.error["raven-mcp"] == ""


# --------------------------------------------------------------------------------
# All services at once

def _logged_actions(events, *, load=0.05):
    """A start and a stop that log when they begin and end, each taking `load` seconds."""
    async def start(service, *, lan):
        events.append(f"start {service.key}")
        await asyncio.sleep(load)
        events.append(f"ready {service.key}")

    async def stop(service):
        events.append(f"stop {service.key}")
        await asyncio.sleep(load)
        events.append(f"stopped {service.key}")

    return start, stop


def _set_running(hub, key):
    hub.state[key], hub.ready[key], hub.ready_known[key] = "running", True, True


async def _no_container(*args, **kwargs):
    return None


def test_autostart_waits_for_networkmanager_before_starting_anything(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events, load=0)

    def network_started(timeout):
        events.append("network started")
        return True

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        monkeypatch.setattr(hub_module.access, "network_started", network_started)
        monkeypatch.setattr(hub_module.services, "container_state", _no_container)
        hub.want = {"gufo": "running", "openwebui": None}
        await hub._autostart()
        await asyncio.gather(*hub._action_tasks.values())

    asyncio.run(scenario())
    assert events[:2] == ["network started", "start gufo"]


def test_autostart_starts_anyway_when_networkmanager_does_not_finish(monkeypatch, tmp_path, caplog):
    events = []
    start, stop = _logged_actions(events, load=0)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        monkeypatch.setattr(hub_module.access, "network_started", lambda timeout: False)
        monkeypatch.setattr(hub_module.services, "container_state", _no_container)
        hub.want = {"gufo": "running", "openwebui": None}
        await hub._autostart()
        await asyncio.gather(*hub._action_tasks.values())

    with caplog.at_level("WARNING"):
        asyncio.run(scenario())
    assert "start gufo" in events
    assert "starting anyway" in caplog.text


def test_start_all_starts_the_stopped_services_each_after_those_it_needs(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop, overrides=RAVEN)
        _set_running(hub, "raven-server")
        await hub.start_all()
        assert all(not note for note in hub.note.values()), f"notes left behind: {hub.note}"

    asyncio.run(scenario())
    assert "start raven-server" not in events, "a running service is not started again"
    assert events.index("ready gufo") < events.index("start openwebui")
    # raven-mcp's dependency is running already, so it starts at once, alongside gufo.
    assert events.index("start raven-mcp") < events.index("ready gufo")


def test_stop_all_stops_each_service_after_those_that_need_it(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        for key in ("gufo", "openwebui"):
            _set_running(hub, key)
        await hub.stop_all()

    asyncio.run(scenario())
    assert events == ["stop openwebui", "stopped openwebui", "stop gufo", "stopped gufo"]


def test_stop_all_leaves_a_service_started_outside_m97_alone(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events, load=0)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        _set_running(hub, "gufo")
        _set_running(hub, "openwebui")
        hub.state["gufo"] = "outside"
        await hub.stop_all()
        return hub

    hub = asyncio.run(scenario())
    assert events == ["stop openwebui", "stopped openwebui"]
    assert not hub.error["gufo"]


def test_stop_all_during_start_all_keeps_the_waiting_services_from_starting(monkeypatch, tmp_path):
    events = []
    gates, start, stop = _gated_actions(events)

    async def stopped(service):
        return None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        monkeypatch.setattr(hub_module.services, "state", stopped)
        start_all = hub.start_all()
        for _ in range(5):
            await asyncio.sleep(0)
        assert hub.action["gufo"] == "start" and hub.action["openwebui"] is None
        assert hub.note["openwebui"] == "start all: waiting for gufo", (
            "Open WebUI is not waiting for gufo, so this fixture cannot tell a cancelled wait from no wait")
        gates["stop"].set()
        await hub.stop_all()
        gates["start"].set()   # a start of Open WebUI begun after all would now run through, and show in `events`
        await asyncio.wait_for(asyncio.gather(start_all, return_exceptions=True), timeout=1.0)
        await asyncio.sleep(0.01)
        return hub

    hub = asyncio.run(scenario())
    assert events == ["start", "start cancelled", "stop"], "only gufo was started, and its start cancelled"
    assert hub.note["openwebui"] == ""


def test_run_all_waits_for_the_sequence_and_reports_every_service(monkeypatch, tmp_path):
    events = []
    start, logged_stop = _logged_actions(events)
    hubs = []

    async def stop(service):
        await logged_stop(service)
        hubs[0].state[service.key] = None   # what podman's event of the removal would do

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hubs.append(hub)
        for key in ("gufo", "openwebui"):
            _set_running(hub, key)
        return await hub.run_all("stop")

    outcome = asyncio.run(scenario())
    assert events[-1] == "stopped gufo", "run_all returned before the sequence was done"
    assert outcome == {"gufo": ("stopped", ""), "openwebui": ("stopped", "")}


# --------------------------------------------------------------------------------
# One service at a time, still in order

def _keyed_gates(events):
    """A start and a stop that log themselves with the service's key, and wait on a gate per service and verb."""
    gates = {}

    def gate(verb, key):
        return gates.setdefault((verb, key), asyncio.Event())

    async def start(service, *, lan):
        events.append(f"start {service.key}")
        try:
            await gate("start", service.key).wait()
        except asyncio.CancelledError:
            events.append(f"start {service.key} cancelled")
            raise
        events.append(f"ready {service.key}")

    async def stop(service):
        events.append(f"stop {service.key}")
        await gate("stop", service.key).wait()
        events.append(f"stopped {service.key}")

    return gate, start, stop


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_a_start_waits_for_the_start_under_way_of_a_service_it_needs(monkeypatch, tmp_path):
    events = []
    gate, start, stop = _keyed_gates(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.start_service("gufo")
        await _settle()
        assert hub.action["gufo"] == "start", "gufo is not starting, so this fixture cannot show a wait for it"
        webui = hub.start_service("openwebui")
        await _settle()
        assert events == ["start gufo"], "Open WebUI started while gufo was still loading"
        assert hub.status("openwebui") == "starting"
        assert hub.note["openwebui"] == "waiting for gufo"
        assert hub.start_service("openwebui") is None, "a second Start is refused during the wait"
        gate("start", "gufo").set()
        gate("start", "openwebui").set()
        await asyncio.wait_for(webui, timeout=1.0)
        return hub

    hub = asyncio.run(scenario())
    assert events == ["start gufo", "ready gufo", "start openwebui", "ready openwebui"]
    assert hub.note["openwebui"] == ""


def test_a_stop_during_the_wait_cancels_it_and_leaves_the_other_start_running(monkeypatch, tmp_path):
    events = []
    gate, start, stop = _keyed_gates(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        gufo = hub.start_service("gufo")
        await _settle()
        hub.start_service("openwebui")
        await _settle()
        assert hub.note["openwebui"] == "waiting for gufo", (
            "Open WebUI is not waiting for gufo, so this fixture cannot tell a cancelled wait from no wait")
        gate("stop", "openwebui").set()
        await asyncio.wait_for(hub.stop_service("openwebui"), timeout=1.0)
        gate("start", "gufo").set()
        gate("start", "openwebui").set()   # a start of Open WebUI begun after all would now show in `events`
        await asyncio.wait_for(gufo, timeout=1.0)
        await _settle()
        return hub

    hub = asyncio.run(scenario())
    assert events == ["start gufo", "stop openwebui", "stopped openwebui", "ready gufo"]
    assert hub.action["openwebui"] is None and hub.note["openwebui"] == ""


def test_a_start_is_refused_while_a_service_it_needs_is_stopped(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events, load=0)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        outcome = await hub.run_action("openwebui", "start")
        return hub, outcome

    hub, outcome = asyncio.run(scenario())
    assert events == [], "Open WebUI was started without gufo, or gufo was started for it"
    assert outcome == ("stopped", "Open WebUI needs gufo: start gufo first, or use Start all.")
    assert not hub._crash["openwebui"], "a refused start is not a crash, and must not hold back autostart"
    assert hub.action["openwebui"] is None and hub.note["openwebui"] == ""


def test_a_start_is_refused_when_the_start_it_waited_for_fails(monkeypatch, tmp_path):
    events = []
    logged_start, stop = _logged_actions(events, load=0.05)

    async def start(service, *, lan):
        await logged_start(service, lan=lan)
        return "gufo: out of memory" if service.key == "gufo" else None

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        hub.start_service("gufo")
        await _settle()
        outcome = await hub.run_action("openwebui", "start")
        return hub, outcome

    hub, outcome = asyncio.run(scenario())
    assert "start openwebui" not in events
    assert outcome == ("stopped", "Open WebUI needs gufo: start gufo first, or use Start all.")
    assert hub.error["gufo"] == "gufo: out of memory"


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_a_finished_start_reports_the_service_running(monkeypatch, tmp_path, verb):
    # `services.start` returns once the service is ready, so the answer need not wait for the next refresh.
    events = []
    start, logged_stop = _logged_actions(events, load=0)

    async def stop(service):
        await logged_stop(service)
        hub.ready[service.key] = hub.ready_known[service.key] = False   # as podman's event of the stop does

    hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
    if verb == "restart":
        hub.state["gufo"], hub.ready["gufo"], hub.ready_known["gufo"] = "running", True, True
    assert asyncio.run(hub.run_action("gufo", verb)) == ("running", "")
    assert "ready gufo" in events


def test_a_start_goes_ahead_when_what_it_needs_runs_outside_m97(monkeypatch, tmp_path):
    events = []
    start, stop = _logged_actions(events, load=0)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop, overrides=RAVEN)
        hub.state["raven-server"] = "outside"
        return await hub.run_action("raven-mcp", "start")

    outcome = asyncio.run(scenario())
    assert events == ["start raven-mcp", "ready raven-mcp"]
    assert outcome[1] == ""


def test_a_stop_waits_for_the_stop_under_way_of_a_service_that_needs_it(monkeypatch, tmp_path):
    events = []
    gate, start, stop = _keyed_gates(events)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop)
        for key in ("gufo", "openwebui"):
            _set_running(hub, key)
        hub.stop_service("openwebui")
        await _settle()
        assert hub.action["openwebui"] == "stop", "Open WebUI is not stopping, so this fixture cannot show a wait"
        gufo = hub.stop_service("gufo")
        await _settle()
        assert events == ["stop openwebui"], "gufo stopped while Open WebUI was still stopping"
        assert hub.note["gufo"] == "waiting for Open WebUI to stop"
        gate("stop", "openwebui").set()
        gate("stop", "gufo").set()
        await asyncio.wait_for(gufo, timeout=1.0)

    asyncio.run(scenario())
    assert events == ["stop openwebui", "stopped openwebui", "stop gufo", "stopped gufo"]


# --------------------------------------------------------------------------------
# What the services hold

def test_a_container_cgroup_is_found_when_it_starts_and_dropped_when_it_stops(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    async def container_cgroup(name):
        await asyncio.sleep(0.01)
        return f"/libpod-{name}.scope"

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
        monkeypatch.setattr(hub_module.services, "container_cgroup", container_cgroup)
        hub._on_container("open-webui", "running", None)
        await asyncio.sleep(0.05)
        found = hub.cgroup["openwebui"]
        hub._on_container("open-webui", "exited", None)
        stopped = hub.cgroup["openwebui"]
        # An answer that arrives after the container has stopped is not kept.
        hub._on_container("gufo", "running", None)
        hub._on_container("gufo", "exited", None)
        await asyncio.sleep(0.05)
        return found, stopped, hub.cgroup["gufo"]

    found, stopped, late = asyncio.run(scenario())
    assert found == "/libpod-open-webui.scope" and stopped is None and late is None


def test_a_unit_cgroup_comes_from_systemd(monkeypatch, tmp_path):
    hub = _unit_hub(monkeypatch, tmp_path, [("active", "success")])

    async def unit_info(unit):
        return {"ActiveState": "active", "Result": "success", "ExecMainStatus": "0",
                "ControlGroup": f"/app.slice/{unit}.service"}

    monkeypatch.setattr(hub_module.services, "unit_info", unit_info)
    asyncio.run(hub._refresh_unit("raven-mcp", maybe_listening=True))
    assert hub.cgroup["raven-mcp"] == "/app.slice/m97-raven-mcp.service"


def test_memory_is_read_for_the_services_with_a_cgroup(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing)
    read = []

    def cgroup_memory(cgroup):
        read.append(cgroup)
        return None if cgroup == "/gone" else {"ram": 1, "cache": 2, "gtt": 3}

    monkeypatch.setattr(hub_module.sensors, "cgroup_memory", cgroup_memory)
    hub.cgroup.update(gufo="/libpod-gufo.scope", openwebui="/gone")
    assert hub._read_memory() == {"gufo": {"ram": 1, "cache": 2, "gtt": 3}}
    assert read == ["/libpod-gufo.scope", "/gone"]


def test_a_tick_reads_the_socket_tables_once_for_all_services(monkeypatch, tmp_path):
    async def nothing(*args, **kwargs):
        return None

    hub = make_hub(monkeypatch, tmp_path, start=nothing, stop=nothing, overrides=RAVEN)
    reads = []

    def listen_scopes(ports):
        reads.append(sorted(ports))
        return dict.fromkeys(ports, None)

    def listen_scope(port):
        raise AssertionError(f"port {port} read on its own")

    monkeypatch.setattr(hub_module.services, "listen_scopes", listen_scopes)
    monkeypatch.setattr(hub_module.services, "listen_scope", listen_scope)
    async def unit_info(unit):
        return {"ActiveState": "inactive", "Result": "", "ExecMainStatus": "", "ControlGroup": ""}

    monkeypatch.setattr(hub_module.services, "unit_info", unit_info)
    hub._sample = lambda: {}
    hub.state.update(gufo="running", openwebui="running")   # so the containers' ports are wanted too
    monkeypatch.setattr(hub, "_poll_gufo", nothing)
    monkeypatch.setattr(hub_module.services, "answers", lambda url: True)
    asyncio.run(hub._tick())
    assert reads == [[3000, 5100, 8080, 8130]]


def _timed_actions(events, *, load):
    """Like `_logged_actions`, each event with the `time.monotonic()` it happened at."""
    async def start(service, *, lan):
        events.append((f"start {service.key}", time.monotonic()))
        await asyncio.sleep(load)
        events.append((f"ready {service.key}", time.monotonic()))

    async def stop(service):
        events.append((f"stop {service.key}", time.monotonic()))

    return start, stop


def _start_gufo_and_raven_server(monkeypatch, tmp_path, *, pressure, settle, load=0.1):
    """Start all, gufo and Raven-server stopped; neither is in the other's `after`. Returns the timed events."""
    events = []
    start, stop = _timed_actions(events, load=load)

    async def scenario():
        hub = make_hub(monkeypatch, tmp_path, start=start, stop=stop, overrides=RAVEN)
        monkeypatch.setattr(hub_module.sensors, "io_pressure", lambda: pressure)
        monkeypatch.setattr(hub_module, "START_SETTLE", settle)
        _set_running(hub, "openwebui")
        _set_running(hub, "raven-mcp")
        await hub.start_all()

    asyncio.run(scenario())
    return dict(events)


def test_a_start_waits_while_another_starts_under_heavy_io(monkeypatch, tmp_path):
    t = _start_gufo_and_raven_server(monkeypatch, tmp_path, pressure=87.0, settle=0.0)
    assert t["start raven-server"] >= t["ready gufo"], "a start went ahead while another loaded the machine"


def test_a_start_goes_ahead_while_another_starts_under_light_io(monkeypatch, tmp_path):
    # The control for the one above: only the pressure differs.
    t = _start_gufo_and_raven_server(monkeypatch, tmp_path, pressure=10.0, settle=0.0)
    assert t["start raven-server"] < t["ready gufo"], "with light I/O, the second start should not wait"


def test_an_unknown_pressure_does_not_hold_a_start_back(monkeypatch, tmp_path):
    t = _start_gufo_and_raven_server(monkeypatch, tmp_path, pressure=None, settle=0.0)
    assert t["start raven-server"] < t["ready gufo"]


def test_a_start_waits_out_the_settling_time_before_reading_the_pressure(monkeypatch, tmp_path):
    # Light I/O, so only the settling time holds the second start: long enough to see, short of the load.
    t = _start_gufo_and_raven_server(monkeypatch, tmp_path, pressure=10.0, settle=0.05, load=0.2)
    began = min(t["start gufo"], t["start raven-server"])
    later = max(t["start gufo"], t["start raven-server"])
    assert later - began >= 0.05, "the second start did not wait out the settling time"
    assert later < max(t["ready gufo"], t["ready raven-server"]), "control: it went before the first was ready"
