"""Optional Temporal execution of the same persisted, idempotent studio jobs."""

import asyncio
import os
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():
    from .jobs import next_jobs, run_one


@activity.defn
async def produce(args: list[str]):
    task = asyncio.create_task(asyncio.to_thread(run_one, *args))
    while not task.done():
        activity.heartbeat()
        await asyncio.wait({task}, timeout=15)
    await task


@workflow.defn
class Produce:
    @workflow.run
    async def run(self, args: list[str]):
        await workflow.execute_activity(
            produce,
            args,
            start_to_close_timeout=timedelta(hours=24),
            heartbeat_timeout=timedelta(minutes=2),
        )


async def main():
    client = await Client.connect(
        os.getenv("STUDIO_TEMPORAL_ADDRESS", "localhost:7233")
    )
    queue = os.getenv("STUDIO_TEMPORAL_QUEUE", "studio-production")
    async with Worker(
        client,
        task_queue=queue,
        workflows=[Produce],
        activities=[produce],
        max_concurrent_activities=1,
    ):
        while True:
            for pid, rid in await asyncio.to_thread(next_jobs):
                try:
                    await client.start_workflow(
                        Produce.run, [pid, rid], id=f"studio-{rid}", task_queue=queue
                    )
                except WorkflowAlreadyStartedError:
                    pass
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
