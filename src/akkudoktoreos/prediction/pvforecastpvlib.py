"""Calculates pvforecast forecast data using PVLib."""

import asyncio
import bz2
import hashlib
import os
import pickle
import threading
from functools import cache
from importlib.metadata import version
from pathlib import Path
from statistics import median_low
from typing import ClassVar, Literal, Optional, Union, override

import numpy as np
import pandas as pd
from loguru import logger
from pydantic import PrivateAttr

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.coreabc import PredictionMixin, get_config
from akkudoktoreos.prediction.pvforecastabc import PVForecastProvider
from akkudoktoreos.prediction.pvhorizon import irradiance_above_horizon
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    compare_datetimes,
    to_datetime,
    to_duration,
)

type DeviceType = Literal["module", "inverter"]


# Memory cache for CEC databases
_cec_cache: dict[Path, tuple[int, pd.DataFrame]] = {}

# Databases checked against their sources by this process
_cec_checked: set[Path] = set()

# One build writes both databases, and the forecasts are calculated in worker threads.
_cec_lock = threading.Lock()

# Folder of the CSV files the CEC databases are built from
_CEC_SOURCE_PATH = Path(__file__).parent.parent / "data"

# CSV files the CEC databases are built from
_CEC_SOURCES = (
    "cec_modules.csv",
    "cec_inverters.csv",
    "emhass_modules.csv",
    "emhass_inverters.csv",
)


def _cec_modules_path() -> Path:
    """Provide path to the modules database."""
    try:
        return get_config().general.data_folder_path / "cec_modules.pbz2"
    except Exception:
        # Config may not be initialized
        return Path("modules_invalid_dummy_path")


def _cec_inverters_path() -> Path:
    """Provide path to the inverters database."""
    try:
        return get_config().general.data_folder_path / "cec_inverters.pbz2"
    except Exception:
        # Config may not be initialized
        return Path("inverters_invalid_dummy_path")


def _cec_fingerprint_path(path: Path) -> Path:
    """Provide path to the fingerprint of the sources the database at path was built from."""
    return path.with_name(f"{path.name}.sources")


@cache
def _cec_sources_fingerprint() -> str:
    """Fingerprint of the sources of the CEC databases: the CSV files and the PVLib version.

    Modification times do not tell whether the sources changed: in a container image they are the
    ones of the image build. PVLib counts because its bundled databases are merged as well.
    """
    digest = hashlib.sha256(f"pvlib {version('pvlib')}".encode())
    for name in _CEC_SOURCES:
        digest.update(hashlib.sha256((_CEC_SOURCE_PATH / name).read_bytes()).digest())
    return digest.hexdigest()


def _cec_database_current(path: Path) -> bool:
    """Whether the database at path exists and was built from the current sources."""
    try:
        fingerprint = _cec_fingerprint_path(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return False
    return path.exists() and fingerprint == _cec_sources_fingerprint()


def _update_cec_database() -> None:
    """Build the EOS CEC module and inverter databases.

    This follows the EMHASS database generation procedure:

    - start with the current SAM database
    - restore models missing from the new SAM database
        but present in the PVLib database
    - add EMHASS custom module/inverter definitions
    - store compressed pickle databases

    Script taken from https://github.com/davidusb-geek/emhass/blob/master/scripts/save_pvlib_module_inverter_database.py
    """
    from pvlib.pvsystem import retrieve_sam

    data_path = _CEC_SOURCE_PATH

    logger.info("Reading original outdated database bundled with PVLib")
    cec_modules_old = retrieve_sam("CECMod")
    cec_inverters_old = retrieve_sam("cecinverter")

    # Download from https://github.com/NatLabRockies/SAM/tree/develop/samples/CEC%20Module%20and%20Inverter%20Libraries/CEC%20Modules
    logger.info("Reading downloaded modules database from SAM")
    cec_modules = retrieve_sam(path=str(data_path / "cec_modules.csv"))
    cec_modules = cec_modules.loc[:, ~cec_modules.columns.duplicated()]

    # DOwnload from https://github.com/NatLabRockies/SAM/tree/develop/samples/CEC%20Module%20and%20Inverter%20Libraries/CEC%20Inverters
    logger.info("Reading downloaded inverters database from SAM")
    cec_inverters = retrieve_sam(path=str(data_path / "cec_inverters.csv"))
    cec_inverters = cec_inverters.loc[:, ~cec_inverters.columns.duplicated()]

    # Download from https://github.com/davidusb-geek/emhass/tree/master/src/emhass/data
    logger.info("Reading custom EMHASS database")
    cec_modules_emhass = retrieve_sam(path=str(data_path / "emhass_modules.csv"))
    cec_inverters_emhass = retrieve_sam(path=str(data_path / "emhass_inverters.csv"))

    #
    # Modules
    #

    cols_to_keep = [col for col in cec_modules_old.columns if col not in cec_modules.columns]

    cec_modules = pd.concat(
        [
            cec_modules,
            cec_modules_old[cols_to_keep],
        ],
        axis=1,
    )

    logger.info(f"Copied {len(cols_to_keep)} old PVLib module entries")

    cols_to_keep = [col for col in cec_modules_emhass.columns if col not in cec_modules.columns]

    cec_modules = pd.concat(
        [
            cec_modules,
            cec_modules_emhass[cols_to_keep],
        ],
        axis=1,
    )

    logger.info(f"Copied {len(cols_to_keep)} custom EMHASS module entries")

    #
    # Inverters
    #
    cols_to_keep = [col for col in cec_inverters_old.columns if col not in cec_inverters.columns]

    cec_inverters = pd.concat(
        [
            cec_inverters,
            cec_inverters_old[cols_to_keep],
        ],
        axis=1,
    )

    logger.info(f"Copied {len(cols_to_keep)} old PVLib inverter entries")

    cols_to_keep = [col for col in cec_inverters_emhass.columns if col not in cec_inverters.columns]

    cec_inverters = pd.concat(
        [
            cec_inverters,
            cec_inverters_emhass[cols_to_keep],
        ],
        axis=1,
    )

    logger.info(f"Copied {len(cols_to_keep)} custom EMHASS inverter entries")

    #
    # Save databases
    #
    for path, database in (
        (_cec_modules_path(), cec_modules),
        (_cec_inverters_path(), cec_inverters),
    ):
        # Replace the file in one step: an interrupted write must not leave half a file.
        partial_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            with bz2.BZ2File(partial_path, "wb") as file:
                pickle.dump(database, file)
            os.replace(partial_path, path)
        finally:
            partial_path.unlink(missing_ok=True)
        # Written last: without it, the database is built again
        _cec_fingerprint_path(path).write_text(_cec_sources_fingerprint())

    logger.info(f"CEC databases written: {_cec_modules_path()}, {_cec_inverters_path()}")


def _read_cec_database(path: Path) -> pd.DataFrame:
    """Read a CEC database file."""
    with bz2.BZ2File(path, "rb") as f:
        return pickle.load(f)  # noqa: S301


def _load_cec_database(path: Path) -> pd.DataFrame:
    """Load a CEC database, reloading only if the file changed.

    If the database does not exist, its file is damaged or it was built from other source files,
    e.g. by another version of EOS, it is created. If the build from other source files fails, the
    existing database is used as it is.
    """
    if path not in _cec_checked or not path.exists():
        if not _cec_database_current(path):
            try:
                _update_cec_database()
            except Exception as e:
                if not path.exists():
                    raise
                logger.warning(f"Can not update the CEC database {path}, using it as it is: {e}")
        # Try a failed update again after the next start only, building takes a while
        _cec_checked.add(path)

    mtime = path.stat().st_mtime_ns

    cached = _cec_cache.get(path)
    if cached is not None:
        cached_mtime, database = cached
        if cached_mtime == mtime:
            return database

    try:
        database = _read_cec_database(path)
    except (EOFError, OSError, pickle.UnpicklingError) as e:
        logger.warning(f"CEC database {path} is damaged, building it again: {e}")
        _update_cec_database()
        mtime = path.stat().st_mtime_ns
        database = _read_cec_database(path)

    _cec_cache[path] = (mtime, database)
    return database


def _cec_modules() -> pd.DataFrame:
    """Provide CEC modules database."""
    with _cec_lock:
        return _load_cec_database(_cec_modules_path())


def _cec_inverters() -> pd.DataFrame:
    """Provide CEC inverters database."""
    with _cec_lock:
        return _load_cec_database(_cec_inverters_path())


class PVForecastPVLibCommonSettings(SettingsBaseModel):
    """Common settings for pvforecast data calculation with PVLib."""

    # Nothing in here


class PVForecastPVLib(PredictionMixin, PVForecastProvider):
    """Calculate PV forecast data using PVLib."""

    _warned_features: ClassVar[set[str]] = set()

    # End of the weather data that was last reported as too early.
    _weather_end_reported: Optional[DateTime] = PrivateAttr(default=None)

    @classmethod
    @override
    def provider_id(cls) -> str:
        """Return the unique identifier for the PVForecastPVLib provider."""
        return "PVForecastPVLib"

    def _warn_once(self, feature: str, message: str) -> None:
        """Log a warning only once for this process."""
        if feature not in self._warned_features:
            self._warned_features.add(feature)
            logger.warning(message)

    def _get_model_power(self, params: pd.Series, device_type: DeviceType) -> Optional[float]:
        """Helper to extract power rating based on device type and available parameters."""
        if device_type == "module":
            if "STC" in params:
                return params["STC"]
            if "I_mp_ref" in params and "V_mp_ref" in params:
                return params["I_mp_ref"] * params["V_mp_ref"]
        elif device_type == "inverter":
            if "Paco" in params:
                return params["Paco"]
            if "Pdco" in params:
                return params["Pdco"]
        return None

    def _find_closest_model(
        self, target_power: float, database: pd.DataFrame, device_type: DeviceType
    ) -> Optional[pd.Series]:
        """Find the model in the database that has a power rating closest to the target_power."""
        closest_model = None
        min_diff = float("inf")
        # Handle DataFrame
        for _, params in database.items():
            power = self._get_model_power(params, device_type)
            if power is not None:
                diff = abs(power - target_power)
                if diff < min_diff:
                    min_diff = diff
                    closest_model = params
        if closest_model is not None:
            # Safely get name if it exists (DataFrame Series usually have a .name attribute)
            model_name = getattr(closest_model, "name", "unknown")
            logger.info(f"Closest {device_type} model to {target_power}W found: {model_name}")
        else:
            logger.warning(f"No suitable {device_type} model found close to {target_power}W")
        return closest_model

    def _get_model(
        self, model_spec: Union[str, int, float], database: pd.DataFrame, device_type: DeviceType
    ) -> Optional[pd.Series]:
        """Retrieve a model from the database by name or by power rating."""
        # If it's a string, try to find it by name
        if isinstance(model_spec, str):
            if model_spec in database:
                return database[model_spec]
            # If not found by name, check if it is a number string (e.g., "300")
            try:
                target_power = float(model_spec)
                return self._find_closest_model(target_power, database, device_type)
            except ValueError:
                # Not a number, fallback to original behavior (will likely raise KeyError later)
                logger.warning(f"{device_type} model '{model_spec}' not found in database.")
                return database[model_spec]
        # If it's a number (int or float), find closest by power
        elif isinstance(model_spec, int | float):
            return self._find_closest_model(model_spec, database, device_type)
        else:
            logger.error(f"Invalid type for {device_type} model: {type(model_spec)}")
            return None

    def _calculate_pvlib_power(self, df_weather: pd.DataFrame) -> pd.DataFrame:
        """Simulate PV power generation using PVLib.

        Returns:
            Dataframe with pv_dc_power, ac_power

        Note:
            Taken from emhass
        """
        # pvlib is imported on first use, so a server without this provider does
        # not load it.
        from pvlib.location import Location
        from pvlib.modelchain import ModelChain
        from pvlib.pvsystem import PVSystem
        from pvlib.solarposition import get_solarposition
        from pvlib.temperature import TEMPERATURE_MODEL_PARAMETERS

        # Validate weather data
        required = [
            "temp_air",
            "ghi",
            "dni",
            "dhi",
        ]
        missing = df_weather[required].isna().any()
        if missing.any():
            raise ValueError(f"PV weather contains NaN values: {missing[missing].index.tolist()}")
        df_weather[required] = df_weather[required].astype(float)

        # Setting the main parameters of the PV plant
        location = Location(
            latitude=self.config.general.latitude, longitude=self.config.general.longitude
        )
        temp_params = TEMPERATURE_MODEL_PARAMETERS["sapm"]["close_mount_glass_glass"]

        @cache
        def solar_position() -> pd.DataFrame:
            """Return the position of the sun, calculated for the first plane with a horizon."""
            return get_solarposition(
                df_weather.index, self.config.general.latitude, self.config.general.longitude
            )

        def run_single_config(plane_idx: int) -> pd.DataFrame:
            """Inner helper to run a single simulation configuration.

            Returns:
                Dataframe with times, weather, solar_position, airmass, total_irrad, aoi,
                aoi_modifier, spectral_modifier, and effective_irradiance, cell_temperature,
                dc, ac, losses, diode_params (if dc_model is a single diode model).
            """
            plane = self.config.pvforecast.planes[plane_idx]

            # Check configuration
            # - warnings
            if plane.optimalangles:
                self._warn_once(
                    "optimalangles",
                    f"optimalangles is currently not supported by the {self.provider_id()} provider.",
                )
            if plane.trackingtype not in (None, 0):
                self._warn_once(
                    "trackingtype",
                    f"trackingtype is currently not supported by the {self.provider_id()} provider.",
                )
            # - mandatory parameters
            if plane.surface_tilt is None:
                raise ValueError(f"Plane {plane_idx}: surface_tilt must be configured.")
            if plane.surface_azimuth is None:
                raise ValueError(f"Plane {plane_idx}: surface_azimuth must be configured.")
            if plane.module_model is None:
                raise ValueError(f"Plane {plane_idx}: module_model must be configured.")
            module = self._get_model(plane.module_model, _cec_modules(), "module")

            if plane.inverter_model is None:
                raise ValueError(f"Plane {plane_idx}: inverter_model must be configured.")
            inverter = self._get_model(plane.inverter_model, _cec_inverters(), "inverter")

            if plane.modules_per_string is None:
                raise ValueError(f"Plane {plane_idx}: modules_per_string must be configured.")

            if plane.strings_per_inverter is None:
                raise ValueError(f"Plane {plane_idx}: strings_per_inverter must be configured.")

            mountingplace = plane.mountingplace.lower() if plane.mountingplace is not None else None
            if mountingplace == "building":
                temp_params = TEMPERATURE_MODEL_PARAMETERS["sapm"]["close_mount_glass_glass"]
            elif mountingplace == "free" or mountingplace is None:
                temp_params = TEMPERATURE_MODEL_PARAMETERS["sapm"]["open_rack_glass_glass"]
            else:
                raise ValueError(
                    f"Plane {plane_idx}: mountingplace '{plane.mountingplace}' invalid."
                )
            if plane.albedo is None:
                df_weather["albedo"] = 0.2  # Take a default
                self._warn_once(
                    f"Plane {plane_idx}: albedo",
                    f"Plane {plane_idx}: albedo set to 0.2 (was None).",
                )
            else:
                df_weather["albedo"] = plane.albedo

            system = PVSystem(
                surface_tilt=plane.surface_tilt,
                surface_azimuth=plane.surface_azimuth,
                module_parameters=module,
                inverter_parameters=inverter,
                temperature_model_parameters=temp_params,
                modules_per_string=plane.modules_per_string,
                strings_per_inverter=plane.strings_per_inverter,
            )

            mc = ModelChain(system, location, aoi_model="physical")

            # For testing split out parameter preparation
            # mc.prepare_inputs(df_weather)
            # print("surface_tilt:", plane.surface_tilt, type(plane.surface_tilt))
            # print("surface_azimuth:", plane.surface_azimuth, type(plane.surface_azimuth))
            # print("albedo:", plane.albedo, type(plane.albedo))
            # print("weather irradiance")
            # print(df_weather[["ghi", "dni", "dhi"]])
            # print("after prepare_inputs")
            # print("solar position")
            # print(mc.results.solar_position[["zenith", "azimuth"]])
            # print(mc.results.total_irrad)
            # print(mc.results.aoi)
            # print(mc.results.effective_irradiance)

            weather = df_weather
            if plane.userhorizon:
                ghi, dni = irradiance_above_horizon(
                    plane.userhorizon,
                    solar_position(),
                    ghi=df_weather["ghi"],
                    dni=df_weather["dni"],
                    dhi=df_weather["dhi"],
                )
                weather = df_weather.assign(ghi=ghi, dni=dni)
            mc.run_model(weather)

            return mc.results

        df_pvforecast = pd.DataFrame(
            {
                "pv_dc_power": 0.0,
                "ac_power": 0.0,
            },
            index=df_weather.index,
        )
        # Planes sharing the same inverter_paco feed one physical inverter:
        # their combined AC output must not exceed that rating. Planes with
        # distinct ratings have their own inverter; planes without a rating
        # are not clipped. `loss` is the PVGIS-style lump of soiling,
        # mismatch, wiring and ageing (percent), with the same semantics as
        # PVForecastAkkudoktorLocal.
        ac_by_inverter: dict[float | None, pd.Series] = {}
        for plane_idx in range(len(self.config.pvforecast.planes)):
            plane = self.config.pvforecast.planes[plane_idx]
            result = run_single_config(plane_idx)
            loss = plane.loss if plane.loss is not None else 0.0
            loss_factor = max(0.0, 1.0 - float(loss) / 100.0)
            df_pvforecast["pv_dc_power"] += result.dc["p_mp"].fillna(0.0) * loss_factor
            ac = result.ac.fillna(0.0) * loss_factor
            paco = float(plane.inverter_paco) if plane.inverter_paco is not None else None
            if paco in ac_by_inverter:
                ac_by_inverter[paco] = ac_by_inverter[paco] + ac
            else:
                ac_by_inverter[paco] = ac
        for paco, ac_sum in ac_by_inverter.items():
            if paco is not None:
                ac_sum = ac_sum.clip(upper=paco)
            df_pvforecast["ac_power"] += ac_sum

        # replace any negative PV values with zero
        df_pvforecast["pv_dc_power"] = df_pvforecast["pv_dc_power"].clip(lower=0.0)
        df_pvforecast["ac_power"] = df_pvforecast["ac_power"].clip(lower=0.0)

        return df_pvforecast

    @staticmethod
    def compute_solar_angles(df: pd.DataFrame, latitude: float, longitude: float) -> pd.DataFrame:
        """Compute solar angles (elevation, azimuth) based on timestamps and location.

        :param df: DataFrame with a DateTime index.
        :param latitude: Latitude of the PV system.
        :param longitude: Longitude of the PV system.
        :return: DataFrame with added solar elevation and azimuth.
        """
        from pvlib.solarposition import get_solarposition

        df = df.copy()
        solpos = get_solarposition(df.index, latitude, longitude)
        df["solar_elevation"] = solpos["elevation"]
        df["solar_azimuth"] = solpos["azimuth"]
        return df

    @staticmethod
    def add_cyclic_hour_features(df: pd.DataFrame) -> pd.DataFrame:
        """Encode the time of day as a continuous sin/cos pair.

        A raw integer hour feature is piecewise constant: with sub-hourly
        optimization time steps a (linear) regression model then produces a
        discontinuity at every hour boundary, which shows up as a sawtooth in
        the adjusted PV forecast. The cyclic encoding is computed from the
        fractional hour (hour + minute/60) so it evolves smoothly within the
        hour and stays continuous across midnight.

        :param df: DataFrame with a DateTime index.
        :type df: pd.DataFrame
        :return: DataFrame with added hour_sin and hour_cos columns.
        :rtype: pd.DataFrame
        """
        if not isinstance(df.index, pd.DatetimeIndex):
            raise ValueError("DataFrame must have a DatetimeIndex to compute cyclic hour features.")
        df = df.copy()
        fractional_hour = df.index.hour + df.index.minute / 60.0  # type: ignore[attr-defined]
        df["hour_sin"] = np.sin(2 * np.pi * fractional_hour / 24.0)
        df["hour_cos"] = np.cos(2 * np.pi * fractional_hour / 24.0)
        return df

    async def _weather_end(self, start_datetime: DateTime) -> DateTime:
        """Return the end of the interval of the last weather value.

        Args:
            start_datetime: Start of the calculation.

        Returns:
            The end of the value that ends first, of those the calculation needs. It is
            ``start_datetime`` if there is none since the day before.
        """
        ends = []
        for key in ("weather_temp_air", "weather_ghi", "weather_dni", "weather_dhi"):
            series = await self.prediction.key_to_raw_series(
                key, start_datetime=start_datetime.subtract(days=1)
            )
            if series.empty:
                return start_datetime
            stamps = pd.DatetimeIndex(series.index).tz_convert("UTC").sort_values()
            # The usual distance of the values: there may be a gap before the last one.
            steps = stamps[1:] - stamps[:-1]
            step = median_low(steps) if len(steps) else pd.Timedelta(hours=1)
            ends.append(to_datetime(stamps[-1] + step, in_timezone=self.config.general.timezone))
        return min(ends)

    @override
    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        # Both _sequence_lock and _record_lock are already held by the caller.
        # Use internal sync methods only — never await public async counterparts.

        # Assure we have something to request PV power for.
        if not self.config.pvforecast.planes:
            # No planes for PV
            error_msg = "Requested PV forecast, but no planes configured."
            logger.error(f"Configuration error: {error_msg}")
            raise ValueError(error_msg)

        start_datetime = self.ems_start_datetime.start_of("day")
        end_datetime = self.ems_start_datetime.add(hours=self.config.prediction.hours)

        # Prepare weather data for the PV forecast calculation
        #
        # We need a dataframe with the following columns:
        # - "temp_air"              temperature_2m
        # - "relative_humidity"     relative_humidity_2m
        # - "precipitable_water"    precipitable_water (cm)
        # - "cloud_cover"           cloud_cover
        # - "wind_speed"            wind_speed_10m (m/s)
        # - "ghi"                   shortwave_radiation_instant
        # - "dhi"                   diffuse_radiation_instant
        # - "dni"                   direct_normal_irradiance_instant
        #
        # Data shall be given in 15-minutes intervals
        keys = [
            "weather_temp_air",
            "weather_relative_humidity",
            "weather_preciptable_water",
            "weather_total_clouds",
            "weather_wind_speed",
            "weather_ghi",
            "weather_dhi",
            "weather_dni",
        ]
        df_weather = await self.prediction.keys_to_dataframe(
            keys=keys,
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            interval=to_duration("15 minutes"),
            fill_method="linear",
            resample_method="mean",
            dropna=True,
            boundary="context",
            align_to_interval=True,
        )
        df_weather = df_weather.rename(
            columns={
                "weather_temp_air": "temp_air",
                "weather_relative_humidity": "relative_humidity",
                "weather_preciptable_water": "precipitable_water",
                "weather_total_clouds": "cloud_cover",
                "weather_wind_speed": "wind_speed",
                "weather_ghi": "ghi",
                "weather_dhi": "dhi",
                "weather_dni": "dni",
            }
        )

        # EOS stores wind speed in km/h, the PVLib temperature models expect m/s.
        if "wind_speed" in df_weather:
            df_weather["wind_speed"] = df_weather["wind_speed"] / 3.6

        # The weather is extrapolated to the end of the horizon with its last values, e.g. the
        # irradiance of the night. That is no forecast: leave the time behind the weather data
        # without PV power, so that the planning sees that it is missing.
        if not df_weather.empty:
            weather_end = await self._weather_end(start_datetime)
            await self.key_delete_by_datetime("pvforecast_dc_power", start_datetime=weather_end)
            await self.key_delete_by_datetime("pvforecast_ac_power", start_datetime=weather_end)
            if compare_datetimes(weather_end, end_datetime).lt:
                message = (
                    f"PVForecastPVLib: the weather data of '{self.config.weather.provider}' end at "
                    f"{weather_end}, before the end of the prediction at {end_datetime}. There is "
                    "no PV forecast from then on."
                )
                if (
                    self._weather_end_reported is not None
                    and compare_datetimes(self._weather_end_reported, weather_end).equal
                ):
                    logger.debug(message)
                else:
                    self._weather_end_reported = weather_end
                    logger.warning(message)
                df_weather = df_weather[df_weather.index < pd.Timestamp(weather_end)].copy()
                if df_weather.empty:
                    raise ValueError(message)
            else:
                self._weather_end_reported = None

        # Calculate the PV forecast. In a worker thread: the first use builds the CEC database,
        # which takes seconds; on the event loop it would stop the REST API meanwhile.
        df_pvforecast = await asyncio.to_thread(self._calculate_pvlib_power, df_weather)

        for row in df_pvforecast.itertuples():
            await self._update_value(row.Index, "pvforecast_dc_power", float(row.pv_dc_power))  # type: ignore
            await self._update_value(row.Index, "pvforecast_ac_power", float(row.ac_power))  # type: ignore
