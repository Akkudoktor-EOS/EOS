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
  | `save_eos_database` | `save_eos_database` | `database/autosave_interval_sec` | Persists in‑memory measurement and prediction data to the database. |
  | `compact_eos_database` | `compact_eos_database` | `database/compaction_interval_sec` | Compacts and vacuums the database to reclaim space and improve performance. |
  | `manage_energy` | `ems_manage_energy` | `ems/interval` | Core energy management loop: triggers predictions, optimisation, and device control. |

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
  - `POST /v1/admin/server/restart` – spawns a new process and schedules a shutdown task.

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

Adapters only send at the end of a run, a snapshot of the plan that run computed. An
instruction planned between two runs is not sent at its time: if the plan switches an appliance
to `OFF` at 14:07 and runs end at 14:05:20 and 14:10:35, Home Assistant or Node-RED receive the
instruction active at about 14:10:35. That is `OFF` if the new plan still contains it; the new
plan can also replace it, then it is never sent. The delay can exceed `ems.interval` by the
duration of the next run.

A shorter `ems.interval` only reduces the typical delay; even at 60 seconds an instruction can
arrive later or be replaced before it is sent. Devices that must follow the plan to the minute
need their own controller that reads the planned instructions with their execution times
(`GET /v1/energy-management/plan`) and schedules them itself.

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
        Retention->>Prediction: save
        Prediction->>DatabaseRecords: db_save_records
        DatabaseRecords-->>Prediction: done
        Prediction-->>Retention: done
        Retention->>Measurement: save
        Measurement->>DatabaseRecords: db_save_records
        DatabaseRecords-->>Measurement: done
        Measurement-->>Retention: done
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

For server shutdown or restart, the Retention Manager’s task is cancelled, and the server waits
for in‑flight jobs to finish (shutdown timeout = 10 seconds). The state is saved via
`save_eos_state()`.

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

- **Asynchronous shutdown/restart** – When a restart is requested, a new process is spawned, and the
  current process schedules a delayed termination (`server_shutdown_task`). This ensures zero
  downtime if the new process starts before the old one exits.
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
