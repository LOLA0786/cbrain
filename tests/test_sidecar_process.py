"""The whole path, with nothing doubled but the target: PrivateVault's server in its
secure profile, `cbrain-sidecar` and the agent are three processes over TLS.
"""

from __future__ import annotations

import http.client
import json
import signal
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from sidecar_world import ARGUMENTS, ORG, TOKEN, World, signer

from cbrain import ExecutionStatus
from cbrain.deploy.sidecar import main
from cbrain.execution.approval import QuestionState, resume
from cbrain.execution.sidecar import OUTCOME_PATH


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(signer, "ORGANISATION", ORG)
        world = World(tmp_path_factory.mktemp("world"))
        with world.privatevault():
            yield world
        world.accounts.shutdown()


@pytest.fixture()
def held(world):
    world.accounts.held.clear()
    world.accounts.refused, world.accounts.delay = 0, 0.0
    return world.accounts.held


def ask(world, request_id) -> None:
    result = world.runtime().execute(world.intent(request_id), pytest.fail)
    assert result.status is ExecutionStatus.REVIEW_REQUIRED, result.reason


def post(world, body: Any, *, certificate: str | None) -> tuple[int, Any]:
    port, tls = world.ports["sidecar"], world.certificates.client(certificate)
    connection = http.client.HTTPSConnection("localhost", port, timeout=10, context=tls)
    try:
        connection.request("POST", "/v1/dispatch", body=json.dumps(body))
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read() or b"null")
    finally:
        connection.close()


class Recorder:
    """Keeps what the agent sent to the sidecar, as one who took it over could."""

    def __init__(self, runtime) -> None:
        self.rpc = runtime._gateway._transport._rpc
        self.sent: list[dict[str, Any]] = []
        original = self.rpc.call

        def call(payload):
            self.sent.append(json.loads(json.dumps(payload)))
            return original(payload)

        self.rpc.call = call


def test_the_owner_approves_and_the_sidecar_acts_once(world, held):
    with world.sidecar():
        ask(world, "r-1")
        assert held == []
        world.sign("r-1")
        runtime = world.runtime()
        recorder = Recorder(runtime)
        result = resume(runtime, world.approvals, "r-1")

        assert result.status is ExecutionStatus.EXECUTED, result.reason
        assert result.output == {"held": True}
        assert held == [ARGUMENTS]
        assert world.approvals.question("r-1").state is QuestionState.DONE
        assert TOKEN not in json.dumps(recorder.sent)

        # The permit once more, with everything that came with it.
        (sent,) = recorder.sent
        assert post(world, sent, certificate="payment-rakshak")[1]["status"] == (
            "REFUSED"
        )
        assert held == [ARGUMENTS]
    # And to a sidecar that was started again.
    with world.sidecar():
        assert post(world, sent, certificate="payment-rakshak")[1]["status"] == (
            "REFUSED"
        )
    assert held == [ARGUMENTS]


def test_a_permit_does_not_serve_who_stole_it_or_changed_it(world, held):
    """Both have a certificate the sidecar trusts, and are on its list."""
    world.config["clients"] = ["payment-rakshak", "stranger"]
    try:
        with world.sidecar():
            ask(world, "r-2")
            world.sign("r-2")
            runtime = world.runtime()
            recorder = Recorder(runtime)
            real = recorder.rpc.call
            recorder.rpc.call = lambda payload: (
                recorder.sent.append(json.loads(json.dumps(payload))) or {}
            )
            resume(runtime, world.approvals, "r-2")  # the sidecar never saw it
            (stolen,) = recorder.sent

            for certificate, payload in {
                "stranger": stolen,
                "payment-rakshak": json.loads(
                    json.dumps(stolen).replace("V-17", "V-99")
                ),
            }.items():
                _, answer = post(world, payload, certificate=certificate)
                assert answer["status"] == "REFUSED", certificate
            assert (held, world.accounts.refused) == ([], 0)
            assert real(stolen)["status"] == "EXECUTED"  # it was a good one
            assert held == [ARGUMENTS]
    finally:
        world.config["clients"] = ["payment-rakshak"]


def test_who_is_not_on_the_list_gets_nothing(world, held):
    with world.sidecar():
        assert post(world, {}, certificate="stranger") == (403, None)
        with pytest.raises(OSError):
            post(world, {}, certificate=None)
        with pytest.raises(OSError):
            post(world, {}, certificate="other")
        # The agent itself has no token.
        port = world.accounts.server_address[1]
        tls = world.certificates.client()
        direct = http.client.HTTPSConnection("localhost", port, context=tls)
        direct.request("POST", "/v1/vendors/hold", body=json.dumps(ARGUMENTS))
        assert direct.getresponse().status == 401
        direct.close()
    assert held == []


def test_without_a_receiver_nobody_can_ask_about_a_permit(world):
    port, tls = world.ports["sidecar"], world.certificates.client()
    with world.sidecar():
        line = http.client.HTTPSConnection("localhost", port, timeout=10, context=tls)
        line.request("POST", OUTCOME_PATH)
        assert line.getresponse().status == 404
        line.close()


def test_a_sidecar_that_is_told_to_stop_finishes_what_it_began(world, held):
    ask(world, "r-3")
    world.sign("r-3")
    world.accounts.delay = 1.5
    results = []
    with world.sidecar() as sidecar:
        runtime = world.runtime()
        thread = threading.Thread(
            target=lambda: results.append(resume(runtime, world.approvals, "r-3"))
        )
        thread.start()
        while not held:
            time.sleep(0.01)
        sidecar.send_signal(signal.SIGTERM)
        assert sidecar.wait(20) == 0
        thread.join(20)
    assert results[0].status is ExecutionStatus.EXECUTED, results[0].reason
    assert held == [ARGUMENTS]


def test_a_sidecar_that_is_killed_half_way_leaves_it_unknown(world, held):
    ask(world, "r-4")
    world.sign("r-4")
    world.accounts.delay = 1.5
    results = []
    with world.sidecar() as sidecar:
        runtime = world.runtime()
        thread = threading.Thread(
            target=lambda: results.append(resume(runtime, world.approvals, "r-4"))
        )
        thread.start()
        while not held:
            time.sleep(0.01)
        sidecar.kill()
        thread.join(20)
    assert results[0].status is ExecutionStatus.INDETERMINATE
    assert world.approvals.question("r-4").state is QuestionState.UNKNOWN
    with world.sidecar():
        again = resume(world.runtime(), world.approvals, "r-4")
    assert again.status is ExecutionStatus.CONTROL_FAILURE
    assert held == [ARGUMENTS]


# ------------------------------------------------------------- the configuration


def check(world, tmp_path, config) -> int:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return main([str(path), "--check"])


@pytest.fixture()
def config(world, monkeypatch):
    monkeypatch.setenv("ACCOUNTS_TOKEN", TOKEN)
    return json.loads(json.dumps(world.config))


def test_the_example_configuration_is_good(world, tmp_path, config, capsys):
    assert check(world, tmp_path, config) == 0
    assert "good" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"debug": True}, "unknown debug"),
        ({"clients": []}, "clients"),
        ({"clients": [" "]}, "clients"),
        ({"targets": []}, "targets"),
        ({"used_permits": "used.db"}, "absolute path"),
        ({"listen": {"host": "0.0.0.0", "port": 0}}, "port"),
        ({"listen": {"host": "0.0.0.0"}}, "listen needs port"),
        ({"target_timeout_seconds": True}, "target_timeout_seconds"),
        ({"trust_bundle": "/nowhere.json"}, "/nowhere.json"),
    ],
)
def test_a_wrong_setting_ends_it(world, tmp_path, config, capsys, change, complaint):
    assert check(world, tmp_path, config | change) == 2
    assert complaint in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"operations": ["hold the vendor"]}, "operation"),
        ({"credential": {"audience": "accounts"}}, "environment_variable"),
        (
            {"credential": {"audience": "a", "environment_variable": "NOT_THERE"}},
            "NOT_THERE is not set",
        ),
    ],
)
def test_a_wrong_target_ends_it(world, tmp_path, config, capsys, change, complaint):
    config["targets"][0] |= change
    assert check(world, tmp_path, config) == 2
    assert complaint in capsys.readouterr().err


def test_two_targets_cannot_disagree(world, tmp_path, config, capsys):
    (target,) = config["targets"]
    config["targets"] = [target, target]
    assert check(world, tmp_path, config) == 2
    assert "stands twice" in capsys.readouterr().err
    other = {"audience": "accounts", "environment_variable": "HOME"}
    config["targets"][1] = target | {"destination": "b", "credential": other}
    assert check(world, tmp_path, config) == 2
    assert "two credentials" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("key", "complaint"),
    [
        ("closure.key", "is not the dispatch_witness_signer"),
        ("execution-signer.key", "is not the dispatch_witness_signer"),
        ("sidecar.json", "32-byte"),
    ],
)
def test_a_key_the_trust_bundle_does_not_know(
    world, tmp_path, config, capsys, key, complaint
):
    (world.folder / "sidecar.json").touch()
    config["witness"]["key"] = str(world.folder / key)
    assert check(world, tmp_path, config) == 2
    assert complaint in capsys.readouterr().err


def test_a_sidecar_must_not_be_able_to_sign_permits(world, tmp_path, config, capsys):
    trust = json.loads(Path(config["trust_bundle"]).read_text())
    for entry in trust["keys"]:
        if entry["key_id"] == "witness-signer-01":
            entry["usages"].append("execution_authorization_signer")
    config["trust_bundle"] = str(tmp_path / "trust.json")
    Path(config["trust_bundle"]).write_text(json.dumps(trust))
    assert check(world, tmp_path, config) == 2
    assert "more than a sidecar should" in capsys.readouterr().err
