from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from importlib.util import find_spec
from typing import Any


@dataclass
class ProbeGroup:
    run_id: str | None = None
    owns_run: bool = True
    active: bool = True
    pending: int = 0
    status: str = "completed"
    initial_model: str = ""
    final_model: str = ""


@dataclass
class ProbeScope:
    group: ProbeGroup
    label: str
    runner: Any = None
    previous_provider: tuple[str, str] | None = None


@dataclass
class ProbeCall:
    run_id: str
    fields: dict
    group: ProbeGroup | None


class ProbeChains:
    """Track the execution boundary of an agent turn, tool or message handler."""

    def __init__(self, finish_group, main_run):
        self.current = ContextVar("llm_trace_probe_scope", default=None)
        self.finish_group = finish_group
        self.main_run = main_run
        self.bindings = []

    def sync(self, enabled):
        if not enabled:
            for owner, name, original, wrapped in reversed(self.bindings):
                if vars(owner)[name] is wrapped:
                    setattr(owner, name, original)
            self.bindings.clear()
            return
        if self.bindings:
            return
        from astrbot.core.agent.runners.tool_loop_agent_runner import (
            ToolLoopAgentRunner,
        )
        from astrbot.core.pipeline.process_stage.method import star_request

        if find_spec("astrbot.core.astr_agent_run_util") is not None:
            from astrbot.core import astr_agent_run_util
            from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
            from astrbot.core.pipeline.process_stage.method.agent_sub_stages import (
                internal,
            )

            # The live feeder and the regular pipeline import this entry separately.
            self.bind(astr_agent_run_util, "run_agent", "runner")
            self.bind(internal, "run_agent", "runner")
        else:
            from astrbot.core.astr_agent_runtime.tool_executor import (
                FunctionToolExecutor,
            )

        self.bind(ToolLoopAgentRunner, "step_until_done", "runner")
        self.bind(FunctionToolExecutor, "execute", "tool")
        self.bind(star_request, "call_handler", "handler")

    def bind(self, owner, name, kind):
        original = vars(owner)[name]
        method = isinstance(original, classmethod)
        function = original.__func__ if method else original

        @wraps(function)
        async def wrapped(*args, **kwargs):
            parent = self.current.get()
            group = parent.group if parent and parent.group.active else ProbeGroup()
            root = not parent or group is not parent.group
            runner = None
            if kind == "runner":
                runner = (
                    args[0] if args else kwargs.get("agent_runner", kwargs.get("self"))
                )
                label = "Runner"
                main_id = self.main_run(runner)
                if main_id and group.run_id != main_id:
                    group = ProbeGroup(run_id=main_id, owns_run=False)
                    root = True
            elif kind == "tool":
                tool = args[1] if len(args) > 1 else kwargs["tool"]
                label = f"工具 {tool.name}"
            else:
                handler = args[1] if len(args) > 1 else kwargs["handler"]
                label = getattr(handler, "__qualname__", type(handler).__name__)
            if not root:
                label = f"{parent.label} / {label}"
            scope = ProbeScope(group, label, runner)
            stream = function(*args, **kwargs)
            exhausted = False
            try:
                while True:
                    # Consumers and sibling handlers execute outside this scope.
                    token = self.current.set(scope)
                    try:
                        item = await anext(stream)
                    except StopAsyncIteration:
                        exhausted = True
                        break
                    finally:
                        self.current.reset(token)
                    yield item
            finally:
                token = self.current.set(scope)
                try:
                    await stream.aclose()
                finally:
                    self.current.reset(token)
                    if root:
                        group.active = False
                        response = None
                        if not exhausted:
                            group.status = "error"
                        elif runner is not None and group.run_id and group.owns_run:
                            response = runner.get_final_llm_resp()
                            if (
                                response is None
                                or response.role == "err"
                                or runner.was_aborted()
                            ):
                                group.status = "error"
                            elif scope.previous_provider:
                                group.final_model = scope.previous_provider[1]
                        self.finish_group(group, response)

        replacement = classmethod(wrapped) if method else wrapped
        setattr(owner, name, replacement)
        self.bindings.append((owner, name, original, replacement))
