"""Worker process: connects to Temporal and runs RefundWorkflow and its activities."""
from __future__ import annotations

import asyncio
import logging
import os

from temporalio.client import Client
from temporalio.runtime import PrometheusConfig, Runtime, TelemetryConfig
from temporalio.worker import Worker

from refundguard_agent.llm import make_client
from refundguard_agent.prompts import load_prompts
from refundguard_worker.activities import RefundActivities
from refundguard_worker.payments import PaymentsClient
from refundguard_worker.policy import PolicyConfig
from refundguard_worker.shared import TASK_QUEUE
from refundguard_worker.workflows import RefundWorkflow


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"{name} must be set")
    return value


async def run() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    bind = os.environ.get("WORKER_METRICS_BIND", "0.0.0.0:9464")
    try:
        runtime = Runtime(telemetry=TelemetryConfig(metrics=PrometheusConfig(bind_address=bind)))
    except Exception:  # e.g. the port is still held by a just-killed worker; run without metrics
        logging.getLogger(__name__).warning("could not bind worker metrics on %s; continuing without", bind)
        runtime = Runtime(telemetry=TelemetryConfig())
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"), runtime=runtime)
    payments = PaymentsClient(os.environ.get("PAYMENTS_URL", "http://localhost:8080"), _env("WORKER_SERVICE_TOKEN"))
    acts = RefundActivities(
        payments=payments, llm=make_client(), prompts=load_prompts(), policy=PolicyConfig.load(),
        mcp_url=os.environ.get("MCP_URL", "http://localhost:8000/mcp"), mcp_token=_env("MCP_CLIENT_TOKEN"))
    worker = Worker(client, task_queue=os.environ.get("TEMPORAL_TASK_QUEUE", TASK_QUEUE),
                    workflows=[RefundWorkflow],
                    activities=[acts.run_agent, acts.check_policy, acts.execute_refund, acts.mark_ticket],
                    max_concurrent_activities=int(os.environ.get("WORKER_MAX_ACTIVITIES", "8")))
    logging.getLogger(__name__).info("worker started on task queue %s with %s/%s",
                                     worker.task_queue, acts.llm.provider, acts.llm.model)
    await worker.run()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
