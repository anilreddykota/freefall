"""FREEFALL_MCP_ASK=client: the questions of an MCP session with real input go to
the MCP client's own window. Offline: the SDK's in-memory client, no dialog."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult

from freefall import mcp
from freefall.server import local_live
from freefall.server.local_live import CONSENT, NO, RUN, RUN_ALWAYS, LocalLive


class Monitor:
    error = None

    def idle_for(self):
        return 99.0

    def stop(self):
        pass


class Focus:
    target = 5

    def restore(self):
        return True

    def terminal(self):
        return False


def never(text):
    raise AssertionError("a Windows dialog opened")


def never_choose(text):
    raise AssertionError("a Windows dialog opened")


class Fake(mcp.Bridge):
    """A bridge whose session is only its live input."""

    def __init__(self):
        super().__init__()
        self.live = LocalLive(
            lambda: None, dialog=never, choose=never_choose, make_monitor=lambda *a: Monitor(), make_backend=object,
            get_foreground=lambda: 5, make_focus=Focus,
        )  # fmt: skip

    async def call(self, op, **args):
        self.live.client = self.ask
        if op == "set_mode":
            await self.live.start()
            return {"mode": args["mode"]}
        return [str(await self.live.review(args["lines"]))]


def run(*answers, calls=("freefall_set_mode",), can_ask=True):
    """(results, the questions the user saw)"""
    seen, answers = [], list(answers)

    async def user(context, params):
        seen.append(params)
        return answers.pop(0)

    async def main():
        server = mcp.build(Fake())
        async with create_connected_server_and_client_session(
            server, elicitation_callback=user if can_ask else None
        ) as client:
            args = {"freefall_set_mode": {"mode": "drive"}, "freefall_act": {"lines": ['type "hi"']}}
            return [await client.call_tool(name, args[name]) for name in calls]

    return asyncio.run(main()), seen


def said(label, action="accept"):
    return ElicitResult(action=action, content={"answer": label} if label is not None else None)


@pytest.fixture(autouse=True)
def in_client(monkeypatch):
    monkeypatch.setenv(local_live.ASK_ENV, "client")


def test_the_user_is_asked_in_the_client_and_allows():
    (result,), (question,) = run(said("Allow"))
    assert not result.isError
    assert question.message == CONSENT
    assert question.requestedSchema["properties"]["answer"]["enum"] == ["Allow", "Don't allow"]


@pytest.mark.parametrize(
    "answer",
    [
        said("Don't allow"),
        said(None, "decline"),
        said(None, "cancel"),
        said("Allow", "decline"),
        said(None),
        said("yes"),
    ],
)
def test_anything_but_allow_is_no(answer):
    (result,), _ = run(answer)
    assert result.isError and "did not allow" in result.content[0].text


def test_a_client_that_cannot_ask_gets_nothing():
    (result,), seen = run(can_ask=False)
    assert result.isError and "cannot show them a question" in result.content[0].text and not seen


def test_typing_asks_once_more_until_the_user_waives_it():
    calls = ("freefall_set_mode", "freefall_act", "freefall_act", "freefall_act")
    results, seen = run(said("Allow"), said("Don't run"), said("Run, and don't ask about typing again"), calls=calls)
    assert [r.content[0].text for r in results[1:]] == ["False", "True", "True"]
    assert len(seen) == 3 and 'type "hi"' in seen[1].message


def test_no_answer_in_time_is_no(monkeypatch):
    monkeypatch.setattr(local_live, "CLIENT_TIMEOUT_S", 0.01)

    async def main():
        live = LocalLive(lambda: None, dialog=never, choose=never_choose)

        async def slow(text, labels):
            await asyncio.sleep(5)
            return labels[0]

        live.client = slow
        assert await live._question(live.choose, "x") == NO
        assert await live._question(live.dialog, "x") is False

    asyncio.run(main())


def test_without_the_setting_windows_asks(monkeypatch):
    monkeypatch.delenv(local_live.ASK_ENV)
    (result,), seen = run()
    assert result.isError and "a Windows dialog opened" in result.content[0].text and not seen


def test_the_context_is_not_an_argument_of_the_tools():
    async def main():
        return {t.name: t.inputSchema["properties"] for t in await mcp.build(SimpleNamespace()).list_tools()}

    assert not any("ctx" in properties for properties in asyncio.run(main()).values())


def test_the_answers_are_the_three_choices():
    assert len({RUN, RUN_ALWAYS, NO}) == 3
