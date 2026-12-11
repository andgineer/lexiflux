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
