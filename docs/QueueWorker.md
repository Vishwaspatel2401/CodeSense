# Queue and Worker Notes (POC)

## Why In-Memory Queue in This POC

The queue exists to decouple webhook ingestion from long-running agent execution.

- GitHub webhooks expect a fast response; queueing lets the API return quickly with `202`.
- Agent stages (Hunter/Coder/Evaluator) can take seconds to minutes; they should not block the request thread.
- For a 1-2 day demo, in-memory queue is the fastest path to prove asynchronous behavior without extra infrastructure.
- This keeps deployment simple (single VM, single service process) and reduces integration risk.

Trade-off accepted for POC:

- Jobs are lost if the process restarts.
- No horizontal scaling or shared work state across multiple service instances.
- No built-in durability/replay.

Planned upgrade path:

- Replace in-memory queue/state with Redis or SQLite-backed persistence after demo validation.

## Worker Behavior (POC)

The background worker runs continuously inside the FastAPI process and pulls jobs from the queue.

1. Webhook handler validates trigger and enqueues a `job` object.
2. API immediately responds `202 Accepted` with `request_id`.
3. Worker dequeues the job and logs `job_started`.
4. Worker executes the graph loop for the job context.
5. Worker logs final status (`job_finished` or `job_failed`) and timing metadata.

Initial reliability controls for POC:

- Single consumer worker to keep behavior deterministic.
- Structured logs for each state transition (`job_enqueued`, `job_started`, `job_finished`).
- Attempt counter in state (`max_attempts=2`) to prevent infinite fail loops.

## TODO (Post-POC)

- Retry counter policy: if evaluator failure changes to a new error signature/class, do not count it as a retry attempt; only count repeated error classes toward `max_attempts`.
