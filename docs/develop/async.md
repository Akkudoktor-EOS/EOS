# Asynchronous Design of Akkudoktor‑EOS

The Akkudoktor‑EOS server is built on **FastAPI** and is transitioning to a fully asynchronous
design to improve scalability, responsiveness, and resource utilisation, especially for
long‑running or I/O‑bound operations.
The server manages a variety of background tasks through a central **Retention Manager**, which
schedules and supervises all periodic and asynchronous work.

## Core Asynchronous Components

- **FastAPI REST Interface**
  All HTTP endpoints are defined as `async def` handlers (or synchronous where no I/O waiting is
  required), allowing the server to handle many concurrent connections without blocking the event
  loop.

- **Retention Manager**
  A dedicated component responsible for orchestrating all background tasks. It runs an asynchronous
  tick loop that executes registered functions at configurable intervals. The manager also provides
  graceful shutdown handling, waiting for in‑flight jobs to finish.

<!-- pyml disable line-length -->
- **Managed Asynchronous Tasks**
  The following tasks are registered with the Retention Manager and run periodically:

  | Task Name | Function | Interval Configuration | Description |
  |-----------|----------|------------------------|-------------|
  | `supervise_eosdash` | `supervise_eosdash` | `server/eosdash_supervise_interval_sec` | Monitors and restarts the EOSdash UI process if needed. |
  | `autosave_config` | `autosave_config` | `general/config_save_interval_sec` | Saves the current configuration to disk automatically. |
  | `cache_clear` | `cache_clear` | `cache/cleanup_interval` | Removes expired entries from the cache. |
  | `save_measurements` | `save_measurements` | `database/autosave_interval_sec` | Persists in‑memory measurement data to the database. |
  | `save_predictions` | `save_predictions` | `database/autosave_interval_sec` | Persists in‑memory prediction data to the database. Waits while a prediction update runs. |
  | `compact_eos_database` | `compact_eos_database` | `database/compaction_interval_sec` | Compacts and vacuums the database to reclaim space and improve performance. |
  | `manage_energy` | `ems_manage_energy` | `ems/interval` | Core energy management loop: triggers predictions, optimisation, and device control. |
  | `dispatch_instructions` | `ems_dispatch_instructions` | – (checked every tick) | Sends an instruction of the current plan when its time has come. |

  The `manage_energy` task is the central orchestrator that itself calls asynchronous prediction
  updates, adapter scheduling and optimisation runs. It uses the `EnergyManagementSystem`
  (`get_ems()`) which internally manages concurrency to ensure only one energy management run
  happens at a time.
<!-- pyml enable line-length -->

- **On‑Demand Asynchronous Endpoints**
  Several REST endpoints are asynchronous and delegate heavy work to the `EnergyManagementSystem`.
  Examples include:
  - `POST /v1/prediction/update` – updates all prediction providers asynchronously.
  - `POST /v1/prediction/update/{provider_id}` – updates a single prediction provider.
  - `POST /optimize` – runs an hourly OHMRAKEL42 optimization (deprecated).
  - `POST /v1/admin/server/restart` – saves the state and restarts EOS in the background, see
    [](#async-shutdown-restart).

## Timing of an energy management run

The Retention Manager checks its jobs every 5 seconds (its tick). The `manage_energy` job runs
for the first time `ems.startup_delay` seconds (default 5) after the tick loop started,
independent of `ems.interval`. Each later run is due `ems.interval` seconds (default 300, at
least 60) after the **end** of the previous run, so a long optimization shifts the following runs.
Only one run happens at a time; a run requested via `POST /v1/energy-management/run` waits for a
run in progress.

A run goes through these stages (`EnergyManagementStage`):

1. `DATA_ACQUISITION`: the adapters read measurements and configuration values, e.g. the state of
   charge from Home Assistant. Device states are stamped with the actual run time.
2. `FORECAST_RETRIEVAL`: the prediction providers update their forecasts. Provider requests run
   in worker threads.
3. `OPTIMIZATION`: the planning runs in an executor and produces the energy management plan.
4. `CONTROL_DISPATCH`: the adapters send the **instructions active at this moment**
   (`EnergyManagementPlan.get_active_instructions()`): for each resource the latest instruction
   whose execution time has passed.

Example with `ems.mode` `OPTIMIZATION` and the default timing settings (outside the Home
Assistant add-on the default mode is `DISABLED`, and in `PREDICTION` mode a run ends after the
forecasts): EOS starts at 14:00:00. The first run starts at about 14:00:05 and ends
at 14:00:20. The next run starts at about 14:05:20, the one after that about five minutes after
the end of the second run.

Between two runs, the `dispatch_instructions` job sends the instructions of the current plan at
their time, without a new optimization (stage `INSTRUCTION_DISPATCH`). On each tick it checks
whether an instruction became active since the last time the adapters sent. If so, the adapters send
all active instructions, except those of home appliances. If the plan switches a battery to
`NON_EXPORT` at 14:15 and runs end at 14:12:20 and 14:17:35, Home Assistant, MQTT or Node-RED
receive the change at about 14:15:05.

Two things are still sent only at the end of a run:

- The instructions of home appliances. The plan ends a run of an appliance after its configured
  duration, but the appliance may take longer. The next run knows the reported state and decides.
- The values of the optimization solution, also those of batteries and vehicles.

This needs `ems.mode` `OPTIMIZATION`. In the other modes the adapters only send at the end of a run
that a client requested.

An instruction can still arrive late or change shortly after it was sent:

- While a run is in progress, nothing is sent. The instruction follows at the end of that run, from
  the new plan. If the run fails or only updates the forecasts, it follows within a few seconds,
  from the last plan.
- The instruction comes from the last plan. The next run plans with the current measurements and can
  replace it.
- If runs fail, the instructions of the last plan are sent until that plan expires, except those of
  home appliances.
- If an adapter cannot send an instruction, it is not repeated before the next instruction or the
  next run.

Devices that must follow the plan to the second need their own controller that reads the planned
instructions with their execution times (`GET /v1/energy-management/plan`) and schedules them
itself.

## Asynchronous Workflow

The diagram below shows how periodic tasks are registered and executed by the Retention Manager,
and how a client request can trigger an asynchronous update.

```mermaid

sequenceDiagram
    participant Client
    participant FastAPI as FastAPI (Async)
    participant Retention as Retention Manager (Async)
    participant EMS as EnergyManagementSystem (Async)
    participant Adapter as Adapter (Async)
    participant Prediction as Prediction (Async)
    participant Measurement as Measurement (Async)
    participant DatabaseRecords as DatabaseRecords (Async)
    participant Database as Database (Sync)
    Note over Retention: On startup (lifespan)
    FastAPI->>Retention: register tasks with intervals
    Retention-->>FastAPI: tasks registered
    Retention->>Retention: start tick loop
    Note over Retention,EMS: first run after ems.startup_delay

    loop every EMS interval
        Retention->>EMS: run(mode=PREDICTION+OPTIMIZATION)
        EMS->>Adapter: update_data, DATA_AQUISITION
        Adapter->>Measurement: update_value
        Measurement-->>Adapter: done
        Adapter-->>EMS: done
        EMS->>Prediction: update_data, FORECAST_RETRIEVAL
        Prediction-->>EMS: done
        EMS->>EMS: optimize in executor, OPTIMIZATION
        EMS->>Adapter: update_data, CONTROL_DISPATCH
        Adapter-->>EMS: done
        EMS-->>Retention: done
    end

    loop every DatabaseRecords autosave interval
        par measurements
            Retention->>Measurement: save
            Measurement->>DatabaseRecords: db_save_records
            DatabaseRecords-->>Measurement: done
            Measurement-->>Retention: done
        and predictions
            Retention->>Prediction: save
            Prediction->>DatabaseRecords: db_save_records
            DatabaseRecords-->>Prediction: done
            Prediction-->>Retention: done
        end
    end

    loop every DatabaseRecords compaction interval
        Retention->>Prediction: db_compact
        Prediction->>DatabaseRecords: db_delete_records
        DatabaseRecords-->>Prediction: done
        Prediction->>DatabaseRecords: db_save_records
        DatabaseRecords-->>Prediction: done
        Prediction-->>Retention: done
        Retention->>Measurement: db_compact
        Measurement->>DatabaseRecords: db_delete_records
        DatabaseRecords-->>Measurement: done
        Measurement->>DatabaseRecords: db_save_records
        DatabaseRecords-->>Measurement: done
        Measurement-->>Retention: done
    end

    Client->>FastAPI: POST /v1/prediction/update
    FastAPI->>EMS: await run(mode=PREDICTION)
    EMS-->>FastAPI: predictions updated
    FastAPI-->>Client: 200 OK
```

(async-shutdown-restart)=

## Shutdown and restart

At a shutdown the server takes these steps, one after the other:

1. It accepts no new requests and waits up to 30 seconds for the running ones. Requests that take
   longer are cancelled.
2. The Retention Manager’s task is cancelled, and the server waits up to 10 seconds for in‑flight
   jobs to finish.
3. `save_eos_state()` saves the configuration, the measurements, the predictions and the cache. It
   waits up to 5 seconds each for the measurements and for the predictions, as a prediction update
   can lock the predictions for minutes. After that EOS goes on. A measurement file that is not
   completely written until the process ends keeps its previous content.
4. EOSdash is stopped, which takes up to 5 seconds.

Together these waits stay below the 60 seconds that `docker-compose.yaml` and the Home Assistant
add-on grant for the stop. Work of the server itself is not limited, e.g. converting a very long
history of measurements to JSON when no database is used. As the main process of a container (PID 1)
EOS then ends without waiting for its worker threads, e.g. for a slow download.

`POST /v1/admin/server/restart` saves the state and restarts EOS in the background in one of two
ways:

- **A new process** takes over. It starts beside the current one, before the request is answered, and
  waits until that one has released the port. Requests fail between the release and the end of its
  start.
- **The same process** goes on if EOS is the main process of a container (PID 1), because the
  container would end with it. EOS first takes all steps of the shutdown and then replaces itself by
  a new EOS. It is not available from the first step until the new EOS has started. A stop of the
  container or `POST /v1/admin/server/shutdown` meanwhile cancels the restart.

A container with an init process (`docker run --init`, `init: true` in Compose) ends at a restart:
there EOS is not PID 1. It needs a restart policy to start again.

## Asynchronous vs. Synchronous

- **REST endpoints** that perform I/O or heavy computation are `async def`.
- **Retention Manager** uses `asyncio.create_task()` to run the tick loop and individual task
  executions.
- **Database** that synchronizes database access is `async def`, but the database backends
  **DataBaseBackendABC** are synchronous.
- **DatabaseRecordProtocolMixin** provides asynchronous access to in memory data records and
  database storage.
- **Prediction** and **Measurement** provide asynchronous access to the undelying database using
  the **DatabaseRecordProtocolMixin**.
- **Energy management runs** are serialised using an internal lock (via `EMS.run()`) to avoid
  overlapping optimisation cycles.
- **Process management** for shutdown/restart uses `asyncio.create_task(server_shutdown_task())`
  to gracefully terminate after a delay.

## Benefits of Full Asynchrony

- **Higher throughput** – FastAPI’s event loop can handle thousands of idle keep‑alive connections.
- **Lower latency** – Long‑running tasks (database compaction, prediction updates) do not block HTTP
  responses.
- **Easier maintenance** – Uniform async patterns replace mixed sync/async code.
- **Better resource usage** – The Retention Manager can throttle, skip, or prioritise tasks based on
  configuration and system load.
- **Graceful shutdown** – All background tasks are cancelled cooperatively, and state is saved
  before exit.

## Additional Asynchronous Patterns

Beyond the Retention Manager, the server uses:

- **Asynchronous shutdown/restart** – The current process schedules its delayed termination
  (`server_shutdown_task`), so it can still answer the request, see [](#async-shutdown-restart).
- **Concurrent request handling** – Multiple clients can call prediction update endpoints
  simultaneously; the `EMS.run()` method serialises them internally, preventing race conditions.
- **Non‑blocking logging** – Log entries are written asynchronously (via loguru’s async sinks when
  configured).

The combination of FastAPI, the Retention Manager, and asynchronous I/O enables Akkudoktor‑EOS to
run efficiently on resource‑constrained devices (e.g., Raspberry Pi) while maintaining responsive
REST APIs and reliable background data maintenance.

## Asynchronous Detailed Design

### Database

The database backends are synchronous. The selected backend is wrapped in the asynchronous
thread-safe database singleton defined by the Database class.

### DatabaseRecordProtocol, DataRecordProtocol

The DatabaseRecordProtocol completely manages in memory records and database storage. It acesses
the database backend by the database singleton and is therefor asynchronous. The
DatabaseRecordProtocol has a minimum expectation for data records defined by the DataRecordProtocol.
Data records are expected to be synchronous.

### Data Records

Data records are synchronous.

### Data Sequence, Data Provide, Data Container

Data sequences, the derived data provider, and the data provider aggregation data containers are
asynchronous. Data sequences' data can be backed by the database using the
DatabaseRecordProtocol to access the data. That is the reason why all the classes are
asynchronous.
