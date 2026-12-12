# orpheus_orchestration

Run one background worker while you work and up to four while you're away. Take a project back without stopping the rest of the queue.

[Try the interactive preview](https://danjohnson.au/tools/orpheus-orchestration/) · [Worker contract](#write-a-worker) · [GPLv3](LICENSE)

Orpheus is a local scheduler for people who work across several projects. You supply short, resumable commands. Orpheus keeps their progress in SQLite, limits concurrent work and hands the next step to an available worker. Python 3.11 or newer is all you need to try it.

## Run the demo

```sh
git clone https://github.com/kamtS/orpheus_orchestration.git
cd orpheus_orchestration
python3 -m orpheus_orchestration demo
```

The demo holds a store project, reserves one job, simulates an absence and then releases the store. It uses sample subprocesses in a temporary queue. No accounts, network calls or model credits are needed after cloning.

```text
active   | limit 1 | docs
away     | limit 4 | api, search, website, billing
release  | limit 1 | store
6 sample tasks completed. No queue saved.
```

## Run a real queue

From the clone, install the command in a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
orpheus --db .orpheus/sample.sqlite add guide 'Check document'
orpheus --db .orpheus/sample.sqlite add licence 'Check document'
orpheus --db .orpheus/sample.sqlite hold guide
orpheus --db .orpheus/sample.sqlite run --worker 'docs=python examples/check_docs.py' --drain
orpheus --db .orpheus/sample.sqlite status
```

The licence task has a word count. The guide is still queued. Release it and run the same worker again.

```sh
orpheus --db .orpheus/sample.sqlite release guide
orpheus --db .orpheus/sample.sqlite run --worker 'docs=python examples/check_docs.py' --drain
orpheus --db .orpheus/sample.sqlite history
```

Omit `--drain` to keep polling. Ctrl-C or SIGTERM tells the dispatcher to finish current steps and exit. The default queue lives at `~/.orpheus/queue.sqlite`. Use the same absolute database path from each client. Keep it on one local machine.

## Connect your editor or agent

Send these commands from your own session hooks or another terminal. Orpheus reads no private chat history and has no built-in connection to T3, Codex Desktop or a ticket tracker.

| Command | Effect |
| --- | --- |
| `orpheus active` | Signal human activity. Send on each interaction to reset the 30-minute clock. |
| `orpheus away` | Allow up to four concurrent steps immediately. This also happens after 30 minutes without a signal. |
| `orpheus hold store` | Reserve the store project for yourself and signal activity. Holds survive restarts and idle periods. |
| `orpheus release store` | Return the project to the queue and signal activity. |
| `orpheus pause` / `orpheus resume` | Stop new assignments globally or return to active mode. |
| `orpheus status` / `orpheus history` | Inspect current tasks, claims and holds, or read the event log as JSON. |

**Handoffs happen between steps.** After a hold, wait until the project has no running or unresolved review task before editing. A hold never interrupts a step. Use a consistent, case-sensitive project key for everything that shares a writable resource. Separate keys may run in parallel. The dispatcher cannot detect two aliases for the same checkout or activity on another machine.

Higher `add --priority` numbers go first, then tasks with fewer steps, then older IDs. All dispatchers sharing the file use the same concurrency limit and project claims. Use a separate queue for each group of compatible workers.

## Write a worker

Register a trusted executable with `--worker 'name=command args'`. Each invocation reads one JSON object on stdin and returns one JSON object on stdout (up to 64 KiB) with exit code zero. Commands run without shell expansion, in the dispatcher's current directory. Project names and goals are data. Never evaluate them as commands.

```json
{"id":1,"project":"guide","goal":"Check document","checkpoint":"","note":"","decision":"","steps":0}
```

```json
{"outcome":"more","checkpoint":"located","note":"Found the document"}
```

| Outcome | Next action |
| --- | --- |
| `done` | Record verified completion and the required non-empty note. |
| `more` | Save a new text checkpoint and requeue. Ten consecutive continuations require a human decision. |
| `waiting` | Ask a question in the note. Other tasks may proceed. |
| `unavailable` | Only before doing any work. Cool this worker down for five minutes and try another. |
| `review` | Hold this project for inspection. Use this for any uncertain side effects. |

Repeat `--worker` to provide interchangeable adapters. The least busy available name wins, with ties resolved in argument order. A missing executable is unavailable. A timeout (default 300 seconds per step, configurable with `--timeout`), invalid reply or non-zero exit requires review. When every adapter is cooling down, continuous mode waits and drain mode exits.

A worker receives the last checkpoint, most recent note and latest operator decision. Preserve the decision's scope on every step. The event log retains earlier answers. Handle permissions, verification, isolation, cost limits and any required approvals in your adapter. The scheduler trusts worker replies. It does not grant permission to publish, spend money or deploy.

### Optional Codex example

[examples/codex_review.py](examples/codex_review.py) asks an installed and authenticated Codex CLI for a read-only review of the current Git checkout. It sends context to your provider and can use paid allowance. Inspect your CLI configuration and enabled integrations first. Only use it on a trusted repository you can share with that provider.

```sh
orpheus --db .orpheus/review.sqlite add review 'Review queue fairness'
orpheus --db .orpheus/review.sqlite run --worker 'review=python examples/codex_review.py' --drain
orpheus --db .orpheus/review.sqlite status
```

## Recover interrupted work

Inspect the project and any external effects before retrying. For a waiting or review task, record your decision with `orpheus resolve 1 retry 'Continue from the verified draft'` or `orpheus resolve 1 done 'Verified manually'`. A crash can leave a running claim. Only after confirming the previous worker and its descendants have stopped, use `orpheus resolve 1 retry 'Checked the working tree' --stopped-claim CLAIM_ID` with the exact claim from status. An expired claim cannot submit another result.

Workers inherit your environment and permissions. The queue stores plaintext goals, answers and results. Keep secrets out, restrict access to the database and run untrusted code separately. Do not use a shared network drive. Use idempotent steps for external effects, since SQLite cannot make a remote action and a local checkpoint atomic.

## Contributing

Run `python3 -m unittest discover -s tests -v` and the demo before submitting a change. Include a regression test for scheduling or recovery changes. Use synthetic examples and omit credentials, logs and private project details.

Copyright © 2026 Dan Johnson. Released under the [GNU General Public License version 3 only](LICENSE), without warranty.
