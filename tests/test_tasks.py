import json
import re

import allure
import pytest
from invoke import MockContext, Result

import tasks

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


@pytest.mark.parametrize("task", [tasks.runssl, tasks.runcloud])
def test_the_ssl_servers_use_the_stat_reloader(task):
    context = MockContext(run=Result())
    task.body(context)
    [command] = [call.args[0] for call in context.run.call_args_list]
    assert "runserver_plus" in command
    assert "--reloader-type stat" in command


@pytest.mark.parametrize("build", [False, True])
def test_run_builds_the_app_only_when_asked(build):
    context = MockContext(run=Result(), repeat=True)
    tasks.run.body(context, build=build)
    commands = [call.args[0] for call in context.run.call_args_list]
    assert "runserver" in commands[-1]
    assert ("npm --prefix webapp run build" in commands) is build


def tailscale_context(web):
    status = {"Self": {"DNSName": "mac.example.ts.net."}}
    return MockContext(
        run={
            "tailscale status --json": Result(json.dumps(status)),
            "tailscale serve status --json": Result(json.dumps({"Web": web} if web else {})),
            re.compile("tailscale serve --bg|LEXIFLUX_ENV"): Result(),
        },
        repeat=True,
    )


def route(port, proxy):
    return {f"mac.example.ts.net:{port}": {"Handlers": {"/": {"Proxy": proxy}}}}


@pytest.mark.parametrize(
    "web",
    [{}, route(443, "http://127.0.0.1:8000"), route(8444, "http://127.0.0.1:8001")],
    ids=["no routes", "another app on another port", "set up before"],
)
def test_run_opens_the_server_to_tailscale_when_asked(web, capsys):
    context = tailscale_context(web)
    tasks.run.body(context, tailscale=True)
    commands = [call.args[0] for call in context.run.call_args_list]
    assert commands[-2] == "tailscale serve --bg --yes --https=8444 http://127.0.0.1:8001"
    assert "runserver" in commands[-1]
    assert "https://mac.example.ts.net:8444" in capsys.readouterr().out


def test_run_does_not_take_the_address_of_another_app():
    context = tailscale_context(route(8444, "http://127.0.0.1:9000"))
    with pytest.raises(SystemExit, match="Another app already uses"):
        tasks.run.body(context, tailscale=True)
    commands = [call.args[0] for call in context.run.call_args_list]
    assert not any("--bg" in command for command in commands)
