from __future__ import annotations

import asyncio
import json
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from astrbot.api.provider import LLMResponse, ProviderRequest

from astrbot_plugin_llm_trace.main import LLMTracePlugin, PARENT_RUN_ID
from astrbot_plugin_llm_trace.provider_probe import ProviderProbe
from astrbot_plugin_llm_trace.probe_chain import ProbeChains
from astrbot_plugin_llm_trace.serializer import TraceSerializer


class _FakeStore:
    def __init__(self) -> None:
        self.operations: list[dict] = []

    def submit(self, operation: dict) -> bool:
        self.operations.append(operation)
        return True


class _FakeProvider:
    def __init__(self) -> None:
        self.provider_config = {"id": "probe-provider", "type": "fake"}
        self.calls: list[dict] = []
        self.error: Exception | None = None
        self.stream_completes = False

    def meta(self):
        return SimpleNamespace(
            id=self.provider_config["id"], type="fake", model="fake-model"
        )

    def get_model(self) -> str:
        return "fake-model"

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return LLMResponse(role="assistant", completion_text="probe complete")

    async def text_chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        yield LLMResponse(role="assistant", completion_text="chunk", is_chunk=True)
        if self.stream_completes:
            yield LLMResponse(role="assistant", completion_text="stream complete")
            return
        await asyncio.Event().wait()


def _probe_plugin(
    providers: list[_FakeProvider], *, probe_enabled: bool
) -> tuple[LLMTracePlugin, _FakeStore]:
    plugin = LLMTracePlugin.__new__(LLMTracePlugin)
    store = _FakeStore()
    plugin.context = SimpleNamespace(get_all_providers=lambda: providers)
    plugin.config = {}
    plugin.enabled = True
    plugin.provider_probe_enabled = probe_enabled
    plugin.serializer = TraceSerializer()
    plugin.store = store
    plugin._sequence_by_run = {}
    plugin._fallback_state_by_run = {}
    plugin._actual_model_by_run = {}
    plugin._chains = ProbeChains(plugin._finish_probe_group, plugin._runner_main_id)
    plugin._subscribers = set()
    plugin._terminating = False
    plugin._provider_probe_task = None
    plugin._provider_probe = ProviderProbe(
        plugin.context.get_all_providers,
        plugin._start_provider_probe,
        plugin._finish_provider_probe,
        plugin._fail_provider_probe,
        plugin._cancel_provider_probe,
        logging.getLogger("test_provider_probe"),
    )
    return plugin, store


class ProviderProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_runner_groups_failed_attempt_and_fallback(self) -> None:
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import (
            ToolLoopAgentRunner,
        )

        primary, backup = _FakeProvider(), _FakeProvider()
        primary.error = RuntimeError("offline")
        backup.provider_config["id"] = "backup"
        backup.get_model = lambda: "backup-model"
        plugin, store = _probe_plugin([primary, backup], probe_enabled=True)
        original = ToolLoopAgentRunner.step_until_done
        plugin._chains.sync(True)
        self.addCleanup(plugin._chains.sync, False)
        plugin._sync_provider_probe()
        runner = ToolLoopAgentRunner()
        await runner.reset(
            primary,
            ProviderRequest(prompt="hello"),
            ContextWrapper(context=None),
            None,
            AsyncMock(),
            streaming=False,
            fallback_providers=[backup],
        )
        async for _ in runner.step_until_done(2):
            self.assertIsNone(plugin._chains.current.get())
        self.assertEqual(len({op["run_id"] for op in store.operations}), 1)
        events = [op["event_type"] for op in store.operations if op["kind"] == "event"]
        self.assertEqual(
            events,
            [
                "provider.request",
                "provider.error",
                "provider.fallback",
                "provider.request",
                "provider.response",
                "probe.done",
            ],
        )
        self.assertEqual(store.operations[-1]["status"], "completed")
        self.assertEqual(store.operations[-1]["actual_model"], "backup-model")
        plugin._chains.sync(False)
        self.assertIs(ToolLoopAgentRunner.step_until_done, original)

    async def test_handler_concurrency_pairs_calls_and_isolates_turns(self) -> None:
        from astrbot.core.pipeline.process_stage.method import star_request

        provider = _FakeProvider()
        provider.stream_completes = True
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._chains.sync(True)
        self.addCleanup(plugin._chains.sync, False)
        plugin._sync_provider_probe()

        async def handler(event):
            stream = provider.text_chat_stream(prompt=event)
            await anext(stream)
            await asyncio.create_task(provider.text_chat(prompt=event))
            await anext(stream)
            await stream.aclose()
            yield

        async def dispatch(event):
            async for _ in star_request.call_handler(event, handler):
                self.assertIsNone(plugin._chains.current.get())

        await asyncio.gather(dispatch("first"), dispatch("second"))
        runs = {op["run_id"] for op in store.operations}
        self.assertEqual(len(runs), 2)
        for run in runs:
            ops = [op for op in store.operations if op["run_id"] == run]
            events = [
                op["payload"]
                for op in ops
                if op.get("event_type", "").startswith("provider.")
            ]
            self.assertEqual([p["call_id"] for p in events], [1, 2, 2, 1])
            self.assertEqual(
                events[0]["request"]["prompt"], events[1]["request"]["prompt"]
            )
            self.assertTrue(all("handler" in p["scope"] for p in events))
            self.assertEqual(ops[-1]["status"], "completed")

    async def test_tool_uses_main_run_without_finishing_or_switching_it(self) -> None:
        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._sync_provider_probe()
        req = ProviderRequest()

        class Executor:
            @classmethod
            async def execute(cls, tool):
                yield await provider.text_chat(
                    prompt="inside tool", model="internal-model"
                )

        class Runner:
            async def run(self):
                async for item in Executor.execute(SimpleNamespace(name="search")):
                    yield item

        runner = Runner()
        runner.req = req
        plugin._fallback_state_by_run["main"] = {"request": req, "abort_signal": None}
        plugin._sequence_by_run["main"] = 0
        plugin._chains.bind(Runner, "run", "runner")
        plugin._chains.bind(Executor, "execute", "tool")
        token = PARENT_RUN_ID.set("main")
        try:
            async for _ in runner.run():
                pass
        finally:
            PARENT_RUN_ID.reset(token)
            plugin._chains.sync(False)
        self.assertEqual([op["run_id"] for op in store.operations], ["main", "main"])
        self.assertEqual(
            [op["event_type"] for op in store.operations],
            ["provider.request", "provider.response"],
        )
        self.assertEqual(
            store.operations[0]["payload"]["scope"], "Runner / 工具 search"
        )
        self.assertEqual(plugin._actual_model_by_run, {})

    async def test_cancelled_handler_closes_group_and_restores_context(self) -> None:
        from astrbot.core.pipeline.process_stage.method import star_request

        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._chains.sync(True)
        self.addCleanup(plugin._chains.sync, False)
        plugin._sync_provider_probe()
        ready = asyncio.Event()

        async def handler(event):
            async for _ in provider.text_chat_stream():
                ready.set()

        async def dispatch():
            async for _ in star_request.call_handler(None, handler):
                pass

        task = asyncio.create_task(dispatch())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(
            [op.get("event_type") for op in store.operations if op["kind"] == "event"],
            ["provider.request", "provider.cancelled", "probe.done"],
        )
        self.assertEqual(store.operations[-1]["status"], "error")
        self.assertEqual(plugin._sequence_by_run, {})

    async def test_main_requests_grouped_without_standalone_probe(self) -> None:
        primary = _FakeProvider()
        primary.error = RuntimeError("primary unavailable")
        fallback = _FakeProvider()
        fallback.provider_config["id"] = "fallback-provider"
        fallback.get_model = lambda: "backup"
        fallback.stream_completes = True
        plugin, store = _probe_plugin([primary, fallback], probe_enabled=False)
        plugin._initial_model_by_run = {}
        plugin._actual_model_by_run = {}
        plugin._ensure_ready = AsyncMock()
        plugin.context.get_using_provider = lambda **kwargs: primary
        extras = {}
        event = Mock(unified_msg_origin="room", trace=SimpleNamespace(span_id="main-run"))
        event.get_extra.side_effect = extras.get
        event.set_extra.side_effect = extras.__setitem__
        event.get_sender_id.return_value = event.get_sender_name.return_value = "sender"
        original = [{"role": "tool", "content": "original search results"}]
        compact = [{"role": "tool", "content": "summary: 7 results"}]
        req = ProviderRequest(contexts=original)
        plugin._sync_provider_probe()
        args = {
            "abort_signal": asyncio.Event(),
            "extra_user_content_parts": req.extra_user_content_parts,
        }
        token = PARENT_RUN_ID.set(None)
        try:
            await plugin.capture_llm_request(event, req)
            await plugin.capture_agent_begin(event, SimpleNamespace(messages=original))
            await fallback.text_chat(abort_signal=asyncio.Event(), extra_user_content_parts=[])
            with self.assertRaisesRegex(RuntimeError, "primary unavailable"):
                await asyncio.create_task(primary.text_chat(contexts=compact, **args))
            await fallback.text_chat(contexts=compact, **args)
            plugin.provider_probe_enabled = True
            followup = [*compact, {"role": "tool", "content": "next result"}]
            async for _ in fallback.text_chat_stream(contexts=followup, **args):
                pass
            self.assertFalse(any(op["kind"] == "finish" for op in store.operations))
            self.assertEqual({op["run_id"] for op in store.operations}, {"main-run"})
            await fallback.text_chat(prompt="independent tool call", abort_signal=asyncio.Event())
            independent = [op for op in store.operations if op["run_id"] != "main-run"]
            self.assertEqual([op["kind"] for op in independent], ["start", "event", "event", "finish"])
            self.assertTrue(independent[0]["run_id"].startswith("probe-"))
            self.assertEqual(independent[1]["payload"]["request"]["prompt"], "independent tool call")
            response = LLMResponse(role="assistant", raw_completion={"model": "backup"})
            await plugin.capture_llm_response(event, response)
            await plugin.capture_agent_done(event, SimpleNamespace(messages=[]), response)
            self.assertIsNone(PARENT_RUN_ID.get())
        finally:
            PARENT_RUN_ID.reset(token)

        requests = [
            op["payload"] for op in store.operations
            if op["run_id"] == "main-run" and op.get("event_type") == "provider.request"
        ]
        self.assertEqual(
            [p["request"]["contexts"] for p in requests], [compact, compact, followup]
        )
        self.assertEqual([p["attempt"] for p in requests], [1, 2, 3])
        self.assertEqual(store.operations[1]["payload"]["request"]["contexts"], original)
        self.assertEqual(store.operations[-1]["actual_model"], "backup")
        fallback_events = [
            operation
            for operation in store.operations
            if operation.get("kind") == "event"
            and operation.get("run_id") == "main-run"
            and operation.get("event_type") == "provider.fallback"
        ]
        self.assertEqual(len(fallback_events), 1)
        self.assertEqual(
            fallback_events[0]["payload"]["from_provider"], "probe-provider"
        )
        self.assertEqual(
            fallback_events[0]["payload"]["to_provider"], "fallback-provider"
        )

    async def test_capture_disabled_does_not_wrap_or_record(self) -> None:
        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=False)
        plugin.enabled = False
        original = provider.text_chat

        self.assertEqual(plugin._sync_provider_probe(), 0)
        response = await provider.text_chat(prompt="unobserved")

        self.assertEqual(response.completion_text, "probe complete")
        self.assertEqual(store.operations, [])
        self.assertEqual(provider.text_chat, original)

    async def test_records_direct_provider_call_and_redacts_extra_kwargs(self) -> None:
        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=True)

        self.assertEqual(plugin._sync_provider_probe(), 1)
        response = await provider.text_chat(
            prompt="inspect this call",
            model="chosen-model",
            api_key="do-not-store",
        )

        self.assertEqual(response.completion_text, "probe complete")
        self.assertEqual(
            [op["kind"] for op in store.operations],
            ["start", "event", "event", "finish"],
        )
        self.assertEqual(store.operations[0]["platform"], "provider_probe")
        self.assertEqual(store.operations[0]["model"], "chosen-model")
        self.assertEqual(store.operations[1]["event_type"], "provider.request")
        self.assertEqual(
            store.operations[1]["payload"]["extra_kwargs"]["api_key"], "[REDACTED]"
        )
        self.assertEqual(store.operations[2]["event_type"], "provider.response")
        self.assertEqual(store.operations[3]["status"], "completed")
        self.assertEqual(plugin._sequence_by_run, {})

    async def test_summarizes_abort_signal_without_serializing_event_loop(self) -> None:
        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._sync_provider_probe()
        abort_signal = asyncio.Event()
        waiter = asyncio.create_task(abort_signal.wait())
        await asyncio.sleep(0)

        try:
            await provider.text_chat(prompt="bounded call", abort_signal=abort_signal)
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

        request = store.operations[1]["payload"]
        self.assertEqual(
            request["extra_kwargs"]["abort_signal"],
            {"type": "Event", "is_set": False},
        )
        self.assertNotIn("_loop", str(request))
        self.assertLess(len(json.dumps(request)), 5_000)

    async def test_records_error_and_preserves_provider_exception(self) -> None:
        provider = _FakeProvider()
        provider.error = RuntimeError("provider unavailable")
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._sync_provider_probe()

        with self.assertRaisesRegex(RuntimeError, "provider unavailable"):
            await provider.text_chat(prompt="failing call")

        self.assertEqual(store.operations[-2]["event_type"], "provider.error")
        self.assertEqual(store.operations[-2]["payload"]["error_type"], "RuntimeError")
        self.assertEqual(store.operations[-1]["status"], "error")

    async def test_records_stream_close_and_restores_provider_method(self) -> None:
        provider = _FakeProvider()
        plugin, store = _probe_plugin([provider], probe_enabled=True)
        plugin._sync_provider_probe()
        wrapped = provider.text_chat_stream

        stream = provider.text_chat_stream(prompt="stream call")
        first = await anext(stream)
        self.assertTrue(first.is_chunk)
        await stream.aclose()

        self.assertEqual(store.operations[-2]["event_type"], "provider.cancelled")
        self.assertEqual(store.operations[-1]["status"], "error")
        plugin.enabled = False
        self.assertEqual(plugin._sync_provider_probe(), 0)
        self.assertIsNot(provider.text_chat_stream, wrapped)

    async def test_records_completed_stream_and_rescans_reloaded_provider(self) -> None:
        first_provider = _FakeProvider()
        providers = [first_provider]
        plugin, store = _probe_plugin(providers, probe_enabled=True)
        plugin._sync_provider_probe()
        first_wrapped = first_provider.text_chat

        replacement = _FakeProvider()
        replacement.provider_config["id"] = "replacement-provider"
        providers[:] = [replacement]
        self.assertEqual(plugin._sync_provider_probe(), 1)
        self.assertIsNot(first_provider.text_chat, first_wrapped)

        replacement.stream_completes = True
        responses = [
            response
            async for response in replacement.text_chat_stream(prompt="complete stream")
        ]

        self.assertEqual(len(responses), 2)
        self.assertEqual(store.operations[-2]["event_type"], "provider.response")
        self.assertEqual(store.operations[-1]["status"], "completed")
        self.assertEqual(store.operations[0]["provider_id"], "replacement-provider")


if __name__ == "__main__":
    unittest.main()
