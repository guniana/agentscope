# -*- coding: utf-8 -*-
"""The lifespan of the agent service."""
import logging
import socket
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator

from ._manager import (
    BackgroundTaskManager,
    CancelDispatcher,
    ChatRunRegistry,
    SchedulerManager,
    WakeupDispatcher,
)
from ._service import (
    ChatService,
    IndexSweeper,
    IndexTaskConsumer,
    IndexWorker,
    KnowledgeBaseService,
    SessionService,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
else:
    FastAPI = Any

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown of all application-wide resources.

    Every resource with a lifecycle is an async context manager and is
    entered through a single :class:`AsyncExitStack`. The stack tears
    them down in reverse order on shutdown — including when an entry
    later in the sequence raises during startup, so no resource leaks
    on partial failure.

    Service-layer ``ChatService`` and ``SessionService`` have no
    lifecycle of their own and are constructed inline.
    """
    storage = app.state.storage
    message_bus = app.state.message_bus
    workspace_manager = app.state.workspace_manager
    knowledge_base_manager = app.state.knowledge_base_manager
    blob_store = app.state.blob_store
    enable_index_worker = app.state.enable_index_worker

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(storage)
        await stack.enter_async_context(message_bus)
        await stack.enter_async_context(workspace_manager)
        if knowledge_base_manager is not None:
            # ``KnowledgeBaseManagerBase.__aenter__`` enters the bound
            # vector store too, so a single context covers both.
            await stack.enter_async_context(knowledge_base_manager)
        if blob_store is not None:
            await stack.enter_async_context(blob_store)

        bg_manager = await stack.enter_async_context(
            BackgroundTaskManager(message_bus=message_bus),
        )
        app.state.background_task_manager = bg_manager

        # Per-process registry of in-flight chat-run asyncio tasks.
        # Entered before the wake-up + cancel dispatchers so they can
        # share the same registry; exited last so its shutdown can
        # cancel any leftover runs after the dispatchers stop.
        chat_run_registry = await stack.enter_async_context(ChatRunRegistry())
        app.state.chat_run_registry = chat_run_registry

        # Scheduler is independent of ChatService now (its fire path
        # pushes to inbox + enqueues wakeup via the bus), so we build it
        # before ChatService and inject it via the constructor.
        scheduler = await stack.enter_async_context(
            SchedulerManager(
                storage=storage,
                message_bus=message_bus,
            ),
        )
        app.state.scheduler_manager = scheduler

        # ---------------- OpenCode Bridge runtime ----------------
        # If create_app() was called with opencode_config, a
        # RuntimeManager (L1) or RuntimePool (L2) was created and stored
        # on app.state.  Start it here (after the message bus is ready)
        # and ensure it is recycled on shutdown.
        #
        # We also create a dedicated Bridge instance for ChatService to
        # use directly (the middleware stack creates its own instance
        # for HTTP /opencode/ routes).  Both share the same config,
        # message_bus, and runtime_manager/pool.
        opencode_bridge = None
        opencode_runtime = getattr(app.state, "opencode_runtime", None)
        opencode_pool = getattr(app.state, "opencode_pool", None)
        if opencode_pool is not None or opencode_runtime is not None:
            opencode_config = app.state.opencode_config

            # Context injector (L2-5)
            opencode_context_injector = None
            if opencode_config.enable_context_injection:
                from ._opencode import OpenCodeContextInjector

                opencode_context_injector = OpenCodeContextInjector(
                    storage=storage,
                    knowledge_base_manager=knowledge_base_manager,
                    max_history_messages=opencode_config.context_max_history_messages,
                    rag_top_k=opencode_config.context_rag_top_k,
                    rag_score_threshold=opencode_config.context_rag_score_threshold,
                )

            if opencode_pool is not None:
                # Pool mode (L2-1)
                if opencode_config.auto_start_runtime:
                    try:
                        await opencode_pool.startup()
                    except Exception:
                        logger.exception(
                            "Failed to start OpenCode runtime pool during "
                            "lifespan startup — Bridge will retry lazily",
                        )
                stack.push_async_callback(opencode_pool.shutdown)

                from ._opencode import OpenCodeA2ABridge

                opencode_bridge = OpenCodeA2ABridge(
                    app=None,
                    config=opencode_config,
                    message_bus=message_bus,
                    runtime_pool=opencode_pool,
                    context_injector=opencode_context_injector,
                )
            else:
                # Single-runtime mode (L1)
                if opencode_config.auto_start_runtime:
                    try:
                        await opencode_runtime.acquire()
                    except Exception:
                        logger.exception(
                            "Failed to start OpenCode runtime during lifespan "
                            "startup — Bridge will retry lazily on first request",
                        )
                stack.push_async_callback(opencode_runtime.recycle)

                from ._opencode import OpenCodeA2ABridge

                opencode_bridge = OpenCodeA2ABridge(
                    app=None,
                    config=opencode_config,
                    message_bus=message_bus,
                    runtime_manager=opencode_runtime,
                    context_injector=opencode_context_injector,
                )

            await opencode_bridge.startup()
            stack.push_async_callback(opencode_bridge.shutdown)
            app.state.opencode_bridge = opencode_bridge

        chat_service = ChatService(
            storage=storage,
            workspace_manager=workspace_manager,
            scheduler_manager=scheduler,
            background_task_manager=bg_manager,
            message_bus=message_bus,
            knowledge_base_manager=knowledge_base_manager,
            extra_agent_middlewares=app.state.extra_agent_middlewares,
            extra_agent_tools=app.state.extra_agent_tools,
            custom_subagent_templates=app.state.custom_subagent_templates,
            custom_agent_cls=app.state.custom_agent_cls,
            opencode_bridge=opencode_bridge,
        )
        app.state.chat_service = chat_service

        app.state.session_service = SessionService(
            storage=storage,
            message_bus=message_bus,
        )

        # ---------------- Knowledge-base wiring ----------------
        knowledge_base_service = None
        if knowledge_base_manager is not None:
            # Indexing is uniformly driven by the message bus: the
            # service publishes an index-task entry, and a consumer
            # (in-process or in a dedicated worker process) drains it.
            #
            # * Embedded — ``enable_index_worker=True``: this lifespan
            #   additionally starts an :class:`IndexWorker` plus an
            #   :class:`IndexTaskConsumer` that subscribes to the same
            #   channel. The ``InMemoryMessageBus`` makes the round
            #   trip near-free; everything runs in one binary.
            #
            # * Dedicated — ``enable_index_worker=False``: this
            #   lifespan does NOT start a worker. One or more separate
            #   processes (``python -m agentscope.app.rag.index_worker``)
            #   run their own consumer + worker pair subscribed to the
            #   same channel.
            #
            # The sweeper STILL runs in the API process either way,
            # because the API is the only resource guaranteed to be
            # live whenever uploads happen — if the publish ever races
            # a worker restart the durable queue catches the task, and
            # if the queue write itself failed the sweeper eventually
            # re-enqueues from storage.
            if enable_index_worker:
                node_id = f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"
                worker = IndexWorker(
                    storage=storage,
                    blob_store=blob_store,
                    knowledge_base_manager=knowledge_base_manager,
                    parsers=app.state.knowledge_parsers,
                    chunker=app.state.knowledge_chunker,
                    node_id=node_id,
                )
                await stack.enter_async_context(
                    IndexTaskConsumer(
                        message_bus=message_bus,
                        worker=worker,
                    ),
                )

            sweeper = IndexSweeper(
                storage=storage,
                message_bus=message_bus,
            )
            await sweeper.start()
            stack.push_async_callback(sweeper.stop)

            knowledge_base_service = KnowledgeBaseService(
                storage=storage,
                knowledge_base_manager=knowledge_base_manager,
                blob_store=blob_store,
                message_bus=message_bus,
            )

        app.state.knowledge_base_service = knowledge_base_service

        # Dispatchers need live references somewhere, or they would be
        # garbage-collected; the AsyncExitStack holds those references
        # for us, so we don't need local bindings or app.state slots.
        await stack.enter_async_context(
            WakeupDispatcher(
                message_bus=message_bus,
                storage=storage,
                chat_service=chat_service,
                chat_run_registry=chat_run_registry,
            ),
        )
        await stack.enter_async_context(
            CancelDispatcher(
                message_bus=message_bus,
                registry=chat_run_registry,
                bg_manager=bg_manager,
            ),
        )

        yield
