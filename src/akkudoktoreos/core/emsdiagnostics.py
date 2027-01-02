"""Local diagnostics for EMS failures."""

import platform
import site
from enum import StrEnum
from pathlib import Path
from stat import S_ISREG
from sysconfig import get_path
from tempfile import NamedTemporaryFile
from traceback import walk_tb
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from loguru import logger
from pydantic import (
    ConfigDict,
    JsonValue,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic.main import IncEx

from akkudoktoreos.config.configabc import OHMRAKEL42_ALGORITHM_NAME
from akkudoktoreos.core.emsettings import EnergyManagementStage
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.core.version import __version__
from akkudoktoreos.optimization.forecast import ForecastCoverage
from akkudoktoreos.server.rest.secrets import redact
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    to_aware_iso_datetime,
    to_datetime,
)

if TYPE_CHECKING:
    from akkudoktoreos.config.config import ConfigEOS

REPORT_LIMIT = 10
_REPORT_ID = "_ems_report_id"
_TRACEBACK_ROOTS = (
    Path(__file__).resolve().parents[1],
    *(Path(path) for path in site.getsitepackages()),
    Path(site.getusersitepackages()),
    Path(get_path("stdlib")),
    Path(get_path("platstdlib")),
)

_IMPORT_FIELDS = {"import_file_path", "import_json"}
_SCHEDULE_WINDOW_EXCLUDE: IncEx = {"windows": {"__all__": {"locale"}}}
_BATTERY_EXCLUDE: IncEx = {
    "__all__": {
        "capacity_estimate": True,
        "reserve_soc_time_windows": _SCHEDULE_WINDOW_EXCLUDE,
    }
}
_CONFIG_SNAPSHOT_EXCLUDE: dict[str, IncEx] = {
    "general": {
        "latitude",
        "longitude",
        "timezone_override",
        "data_folder_path",
        "data_output_subpath",
    },
    "cache": {"subpath"},
    "ems": {"notify_url"},
    "server": {
        "host",
        "port",
        "eosdash_host",
        "eosdash_port",
        "eos_public_url",
        "eosdash_public_url",
        "trusted_hosts",
        "frame_ancestors",
        "mdns_host",
        "run_as_user",
    },
    "adapter": {
        "homeassistant": {
            "base_url",
            "config_entity_ids",
            "load_emr_entity_ids",
            "grid_export_emr_entity_ids",
            "grid_import_emr_entity_ids",
            "pv_production_emr_entity_ids",
            "device_measurement_entity_ids",
            "device_instruction_entity_ids",
            "solution_entity_ids",
        },
        "mqtt": {"host", "port", "username", "base_topic", "discovery_prefix"},
        "nodered": {"host", "port"},
    },
    "elecfee": {
        "elecfeefixed": {
            "consumption_amt_kwh": _SCHEDULE_WINDOW_EXCLUDE,
            "consumption_percent_amt": _SCHEDULE_WINDOW_EXCLUDE,
            "feedin_amt_kwh": _SCHEDULE_WINDOW_EXCLUDE,
            "feedin_percent_amt": _SCHEDULE_WINDOW_EXCLUDE,
        },
        "elecfeeimport": _IMPORT_FIELDS,
    },
    "elecprice": {
        "elecpricefixed": {"elecprice_marketprice_amt_kwh": _SCHEDULE_WINDOW_EXCLUDE},
        "elecpriceimport": _IMPORT_FIELDS,
        "energycharts": {"bidding_zone"},
        "smard": {"region"},
        "tibber": {"home_id"},
    },
    "feedintariff": {
        "feedintariffimport": _IMPORT_FIELDS,
        "dvhubonline": {"base_url", "zone"},
        "energycharts": {"bidding_zone"},
        "feedintarifffixed": {"feed_in_tariff_amt_kwh": _SCHEDULE_WINDOW_EXCLUDE},
    },
    "eosdash": {"plan": {"alias", "device_alias"}},
    "gridload": {"connections"},
    "load": {"loadimport": _IMPORT_FIELDS, "vrm": {"site_id"}},
    "presence": {"absences"},
    "pvforecast": {
        "pvforecastimport": _IMPORT_FIELDS,
        "homeassistant": {"base_url", "entity_id"},
        "planes": {"__all__": {"name", "userhorizon"}},
        "pvnode": {"site_id"},
        "solcast": {"site_id"},
        "vrm": {"site_id"},
    },
    "weather": {"weatherimport": _IMPORT_FIELDS},
    "devices": {
        "batteries": _BATTERY_EXCLUDE,
        "electric_vehicles": _BATTERY_EXCLUDE,
        "home_appliances": {
            "__all__": {
                "time_windows": _SCHEDULE_WINDOW_EXCLUDE,
                "cycle_time_windows": _SCHEDULE_WINDOW_EXCLUDE,
            }
        },
        "heat_sources": {
            "__all__": {
                "heat_pump": {
                    "custom_profile": {
                        "provenance": {"source", "source_sha256", "assumptions"},
                        "operating_points": {"__all__": {"source"}},
                    }
                }
            }
        },
    },
}


class DiagnosticEvent(StrEnum):
    """Run events that can be shared without including raw log messages."""

    RUN_STARTED = "Starting energy management run."
    ACQUISITION_FAILED = "DATA_AQUISITION update failed."
    PREDICTION_STARTED = "Starting energy management prediction update."
    PREDICTION_FAILED = "FORECAST_RETRIEVAL update failed."
    OPTIMIZATION_STARTED = "Starting energy management optimization."
    TASK_RESOLVED = "Planning task resolved."
    OPTIMIZATION_FAILED = "Energy management optimization failed."
    DISPATCH_FAILED = "CONTROL_DISPATCH update failed."


class DiagnosticFrame(PydanticBaseModel):
    """Source coordinates without source text or frame data."""

    file: str | None
    line: int
    function: str


class DiagnosticTraceback(PydanticBaseModel):
    """Frames belonging to one exception in the chain."""

    error: str
    frames: list[DiagnosticFrame]


class ReportSummary(PydanticBaseModel):
    """Public metadata of a retained EMS report."""

    report_id: UUID
    timestamp: DateTime

    @field_validator("timestamp", mode="before")
    @classmethod
    def _parse_timestamp(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str):
            return to_aware_iso_datetime(value, in_timezone="UTC")
        if info.mode == "json":
            raise ValueError("Expected an ISO timestamp with a timezone")
        return value


class DiagnosticReport(ReportSummary):
    """Fields permitted in a local EMS failure report."""

    model_config = ConfigDict(extra="forbid", frozen=True, use_enum_values=False)

    eos: str
    python: str
    os: str
    os_release: str
    operation: Literal["energy-management"] = "energy-management"
    stage: EnergyManagementStage
    error: str
    events: tuple[DiagnosticEvent, ...]
    config: dict[str, JsonValue]
    traceback: list[DiagnosticTraceback]
    algorithm: str | None = None
    horizon_hours: int | None = None
    interval_seconds: int | None = None
    forecast_coverage: ForecastCoverage | None = None


def set_report_id(exc: Exception, identifier: UUID | None) -> None:
    """Associate a saved report with the original exception across API boundaries.

    Args:
        exc: The exception that caused the run to fail.
        identifier: The ID of the saved report, or None to clear a previous one.
    """
    exc.__dict__[_REPORT_ID] = identifier


def report_id_of(exc: Exception) -> UUID | None:
    """Return the ID attached by EMS after a successful write.

    Args:
        exc: The exception that caused the run to fail.

    Returns:
        The ID of the saved report, or None if no report was saved for the exception.
    """
    identifier = exc.__dict__.get(_REPORT_ID)
    return identifier if isinstance(identifier, UUID) else None


def report_directory(output: Path | None) -> Path:
    """Locate the private report directory without creating it on reads.

    Args:
        output: The EOS output directory.

    Returns:
        The report directory below the output directory.

    Raises:
        FileNotFoundError: If no output directory is configured.
        OSError: If the report directory is a symbolic link.
    """
    if output is None:
        raise FileNotFoundError("No EOS output directory configured")
    directory = output / "ems-reports"
    if directory.is_symlink():
        raise OSError("Invalid EMS report directory")
    return directory


def load_report(output: Path | None, report_id: UUID) -> bytes:
    """Read a saved report exactly as it was written.

    Args:
        output: The EOS output directory.
        report_id: The ID of the report.

    Returns:
        The JSON content of the report.

    Raises:
        FileNotFoundError: If the report does not exist or is not a regular file.
        OSError: If the report directory is unavailable or the report cannot be read.
    """
    path = report_directory(output) / f"{report_id}.json"
    if not S_ISREG(path.lstat().st_mode):
        raise FileNotFoundError(f"No EMS report {report_id}")
    return path.read_bytes()


def _report_file_id(entry: Path) -> UUID | None:
    if entry.suffix != ".json":
        return None
    try:
        identifier = UUID(entry.stem)
    except ValueError:
        return None
    return identifier if str(identifier) == entry.stem else None


def list_reports(output: Path | None) -> list[ReportSummary]:
    """List available reports by failure time, newest first.

    Args:
        output: The EOS output directory.

    Returns:
        Summaries of readable, valid reports, or an empty list if the report directory is missing.

    Raises:
        OSError: If the report directory is a symbolic link or cannot be listed.
    """
    try:
        entries = list(report_directory(output).iterdir())
    except FileNotFoundError:
        return []

    reports = []
    for entry in entries:
        identifier = _report_file_id(entry)
        if identifier is None:
            continue
        try:
            summary = ReportSummary.model_validate_json(load_report(output, identifier))
        except (FileNotFoundError, ValidationError, OverflowError):
            # Rotation or a damaged report should not hide the others.
            continue
        except OSError:
            logger.warning("Could not read EMS diagnostic report {}", identifier)
            continue
        if summary.report_id == identifier:
            reports.append(summary)
    return sorted(reports, key=lambda report: report.timestamp, reverse=True)


def _save(output: Path | None, report: DiagnosticReport) -> None:
    directory = report_directory(output)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{report.report_id}.json"
    stream = NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(report.model_dump_json(mode="json", indent=2, exclude_none=True))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

    try:
        reports = []
        for entry in directory.glob("*.json"):
            if entry == path or _report_file_id(entry) is None:
                continue
            if not entry.is_symlink() and entry.is_file():
                reports.append(entry)
        reports.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for old in reports[REPORT_LIMIT - 1 :]:
            old.unlink()
    except OSError:
        logger.warning("Could not rotate EMS reports")


def _config_snapshot(config: "ConfigEOS") -> dict[str, JsonValue]:
    settings = config.model_dump(
        mode="json",
        exclude_computed_fields=True,
        exclude=_CONFIG_SNAPSHOT_EXCLUDE,
    )
    # Keep absolute scheduling instants without exposing the installation's UTC offset.
    battery_times = ("min_soc_deadline_datetime", "charge_start_datetime")
    for group, fields in (
        ("batteries", battery_times),
        ("electric_vehicles", battery_times),
        ("home_appliances", ("earliest_start_datetime", "deadline_datetime")),
    ):
        for device in (settings["devices"][group] or {}).values():
            for field in fields:
                if (value := device.get(field)) is not None:
                    device[field] = to_datetime(value, in_timezone="UTC", as_string=True)
    snapshot: dict[str, JsonValue] = redact(settings)
    return snapshot


def _relative_file(filename: str) -> str | None:
    path = Path(filename)
    if ".." not in path.parts:
        for root in _TRACEBACK_ROOTS:
            if path.is_relative_to(root):
                return path.relative_to(root).as_posix()
    return None


def _exception_tracebacks(exc: BaseException) -> list[DiagnosticTraceback]:
    chain = []
    seen = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = [
            DiagnosticFrame(
                file=_relative_file(frame.f_code.co_filename),
                line=line,
                function=frame.f_code.co_name,
            )
            for frame, line in walk_tb(current.__traceback__)
        ]
        chain.append(DiagnosticTraceback(error=type(current).__name__, frames=frames))
        if current.__cause__ is not None:
            current = current.__cause__
        else:
            current = None if current.__suppress_context__ else current.__context__
    return chain


def save_report(
    exc: Exception,
    events: list[DiagnosticEvent],
    *,
    stage: EnergyManagementStage,
    config: "ConfigEOS",
    forecast_coverage: ForecastCoverage | None = None,
) -> UUID:
    """Validate and save a diagnostic report for an EMS failure.

    Args:
        exc: The exception that caused the run to fail.
        events: The diagnostic events recorded during the run.
        stage: The EMS stage at the time of failure.
        config: The effective EOS configuration, including the report output path.
        forecast_coverage: Coverage counts for a scheduled run rejected on forecasts.

    Returns:
        The identifier of the saved report.

    Raises:
        ValidationError: If the diagnostic report fails validation.
        OSError: If the report directory is unavailable or the report cannot be saved.
    """
    settings = config.optimization if stage == EnergyManagementStage.OPTIMIZATION else None
    report = DiagnosticReport(
        report_id=uuid4(),
        timestamp=to_datetime(in_timezone="UTC"),
        eos=__version__,
        python=platform.python_version(),
        os=platform.system(),
        os_release=platform.release(),
        stage=stage,
        error=type(exc).__name__,
        events=tuple(events),
        config=_config_snapshot(config),
        traceback=_exception_tracebacks(exc),
        algorithm=OHMRAKEL42_ALGORITHM_NAME if settings else None,
        horizon_hours=settings.horizon_hours if settings else None,
        interval_seconds=settings.interval_sec if settings else None,
        forecast_coverage=forecast_coverage,
    )
    _save(config.general.data_output_path, report)
    return report.report_id
