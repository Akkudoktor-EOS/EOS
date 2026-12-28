"""Admin UI components for EOS Dashboard.

This module provides functions to generate administrative UI components
for the EOS dashboard.
"""

import json
import re
from pathlib import Path
from typing import Any, Optional, Union

import requests
from fasthtml.common import A, Button, Form
from fasthtml.common import Input as FileInput
from fasthtml.common import Select, Textarea
from loguru import logger
from monsterui.franken import (  # Select, TODO: Select from FrankenUI does not work - using Select from FastHTML instead
    H3,
    ButtonT,
    Card,
    Details,
    Div,
    DivHStacked,
    DividerLine,
    Grid,
    Input,
    Options,
    P,
    Summary,
    UkIcon,
)
from pydantic import TypeAdapter, ValidationError

from akkudoktoreos.config.configabc import is_home_assistant_addon
from akkudoktoreos.config.configencrypt import PASSWORD_MIN_LENGTH, is_encrypted
from akkudoktoreos.core.emsdiagnostics import ReportSummary
from akkudoktoreos.server.dash.components import ConfigButton, Error, Success
from akkudoktoreos.server.dash.configuration import get_nested_value
from akkudoktoreos.server.dash.context import export_import_directory, request_url_for
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.server.rest.secrets import EXPORT_SECRETS_ENV, export_secrets_enabled
from akkudoktoreos.utils.datetimeutil import to_datetime

# Tag in the name of an exported configuration file, it must not lead to another directory
EXPORT_FILE_TAG = re.compile(r"[\w .-]+")

# File of the measurements. In a container it is in the directory of the exported files.
MEASUREMENT_FILE_NAME = "measurement.json"

# The browser reads the selected file and sends its text as a normal form field: FastHTML can drop
# multipart fields when Ingress forwards a request without a length.
READ_RESTORE_FILE = (
    "const text = document.getElementById('restore_file_content'); const file = this.files[0]; "
    "text.value = ''; "
    "if (file) file.text().then(content => { if (this.files[0] === file) text.value = content; });"
)


def config_files() -> list[Path]:
    """List the files in the directory of the exported files that can be a configuration."""
    return sorted(
        file
        for file in export_import_directory.glob("*.json")
        if file.name != MEASUREMENT_FILE_NAME
    )


def backup_label(backup: dict[str, Any]) -> str:
    """Name a backup of the configuration in the list of backups."""
    return f"{backup['date_time']} {backup['version']}"


def restore_config(
    server: str, content: str, password: str, backups: Optional[dict[str, dict[str, Any]]]
) -> tuple[Div, Optional[dict[str, dict[str, Any]]]]:
    """Replace the configuration of EOS by the content of a file.

    Args:
        server: Base URL of the EOS server.
        content: The text of the file.
        password: The password of an encrypted backup.
        backups: The backups of the configuration by their ID, as loaded before.

    Returns:
        The message to show, and the backups after the restore: EOS makes one. None if they can not
        be loaded.
    """

    def failed(message: str) -> tuple[Div, Optional[dict[str, dict[str, Any]]]]:
        return Error(message), backups

    if not content.strip():
        return failed(tr("Can not restore the configuration: No file selected"))
    try:
        settings = json.loads(content)
    except (ValueError, RecursionError) as e:
        return failed(tr("Can not restore the configuration: The file is no valid JSON: {e}", e=e))
    if not isinstance(settings, dict):
        return failed(tr("Can not restore the configuration: The file is no EOS configuration"))
    if is_encrypted(settings):
        if not password:
            return failed(
                tr("Can not restore the configuration: The backup is encrypted, enter its password")
            )
        settings["password"] = password
    try:
        result = requests.put(f"{server}/v1/config/restore", json=settings, timeout=10)
        answer = result.json()
        if not result.ok:
            return failed(
                tr("Can not restore the configuration: {detail}", detail=answer["detail"])
            )
        missing, backup_id = answer["missing_secrets"], answer["backup_id"]
        unknown, saved = answer["unknown_settings"], answer["saved"]
        unusable = answer["unusable_settings"]
    except (requests.RequestException, KeyError) as e:
        return failed(tr("Can not restore the configuration: {detail}", detail=e))

    current: Optional[dict[str, dict[str, Any]]] = None
    try:
        result = requests.get(f"{server}/v1/config/backup", timeout=10)
        result.raise_for_status()
        current = result.json()
    except requests.RequestException as e:
        logger.warning(f"Can not retrieve configuration backups from {server}: {e}")

    message = tr("Restored the configuration from the file.") + " "
    if backup_id is None:
        message += tr("There is no backup of the configuration before, see the log of EOS.")
    else:
        backup = (current or {}).get(backup_id)
        message += tr(
            "To undo it, revert to the backup {backup}.",
            backup=backup_label(backup) if backup else backup_id,
        )
    if missing:
        message += " " + tr(
            "Enter these values again, they are masked in the file: {names}",
            names=", ".join(missing),
        )
    if unknown:
        message += " " + tr(
            "This version of EOS does not know these settings and left them out: {names}",
            names=", ".join(unknown),
        )
    if unusable:
        message += " " + tr(
            "This system can not use these settings, they were left out: {names}",
            names=", ".join(unusable),
        )
    if not saved:
        message += " " + tr(
            'The configuration is not saved and is lost after a restart: use "Save to file".'
        )
    return Success(message), current


INPUT_CLS = "border rounded px-3 py-2"


def FullBackupForm() -> Form:
    """Create the form to download the full backup, encrypted if a password is entered.

    The browser downloads the answer itself, so the form does not use htmx.
    """
    warning = tr(
        "Without a password, the full backup contains your passwords and tokens in readable form. "
        "Keep the file safe and do not share it. Download it?"
    )
    mismatch = tr("The passwords are not the same.")
    return Form(
        Button(tr("Full backup"), type="submit", cls=f"px-4 py-2 rounded {ButtonT.primary}"),
        *(
            FileInput(
                type="password",
                name=name,
                minlength=str(PASSWORD_MIN_LENGTH),
                autocomplete="new-password",
                placeholder=label,
                aria_label=label,
                cls=INPUT_CLS,
            )
            for name, label in (
                ("backup_password", tr("Password (optional)")),
                ("backup_password_repeat", tr("Repeat the password")),
            )
        ),
        method="post",
        action=request_url_for("admin/config/export"),
        # FastHTML can drop multipart fields when Ingress forwards a request without a length.
        enctype="application/x-www-form-urlencoded",
        onsubmit=(
            "if (this.backup_password.value !== this.backup_password_repeat.value) "
            f"{{ alert({json.dumps(mismatch)}); return false; }} "
            f"return this.backup_password.value !== '' || confirm({json.dumps(warning)});"
        ),
        cls="flex flex-wrap items-center gap-2",
    )


def ConfigFileCards(restore_status: Any) -> list[Card]:
    """Create the cards to download the configuration and to restore it from a file.

    Args:
        restore_status: The message about a restore, or a placeholder without one.

    Returns:
        The cards.
    """
    link_cls = f"px-4 py-2 rounded {ButtonT.primary}"
    downloads = [
        A(
            tr("Share configuration"),
            href=request_url_for("admin/config/export"),
            cls=link_cls,
        )
    ]
    full_backup_help = []
    if export_secrets_enabled():
        full_backup_help.append(
            P(
                tr(
                    "The full backup contains the passwords and tokens, for a restore on a new "
                    "system. Enter a password to encrypt it. Keep the password: without it, the "
                    "backup can not be restored."
                )
            )
        )
        downloads.append(FullBackupForm())
    elif not is_home_assistant_addon():
        full_backup_help.append(
            P(
                tr(
                    "A full backup with your passwords and tokens is off by default. "
                    "{variable}=true in the environment of EOS switches it on.",
                    variable=EXPORT_SECRETS_ENV,
                )
            )
        )
    return [
        Card(
            Details(
                Summary(
                    DivHStacked(UkIcon(icon="download"), *downloads),
                    cls="list-none",
                ),
                P(
                    tr(
                        "Download the configuration to your computer. In the shared configuration "
                        "passwords and tokens are masked. It still contains your location, "
                        "addresses, user names and entity IDs: read it before you publish it. "
                        "Values that only come from environment variables are not included."
                    )
                ),
                *full_backup_help,
            ),
        ),
        Card(
            Details(
                Summary(
                    Grid(
                        DivHStacked(
                            UkIcon(icon="upload"),
                            ConfigButton(
                                tr("Restore from upload"),
                                hx_post=request_url_for("/eosdash/admin"),
                                hx_target="#page-content",
                                hx_swap="innerHTML",
                                hx_confirm=tr(
                                    "Replace the whole configuration by the uploaded file? "
                                    "Devices and settings that are not in the file are removed."
                                ),
                                hx_vals='js:{ "category": "configuration", "action": "restore_from_upload", "restore_content": document.getElementById("restore_file_content").value, "restore_password": document.getElementById("restore_password").value }',
                            ),
                            FileInput(
                                type="file",
                                id="restore_file",
                                accept=".json,application/json",
                                aria_label=tr("Select file"),
                                onchange=READ_RESTORE_FILE,
                            ),
                            Textarea(id="restore_file_content", hidden=True),
                            FileInput(
                                type="password",
                                id="restore_password",
                                autocomplete="off",
                                placeholder=tr("Password, if encrypted"),
                                aria_label=tr("Password, if encrypted"),
                                cls=INPUT_CLS,
                            ),
                        ),
                        restore_status,
                    ),
                    cls="list-none",
                ),
                P(
                    tr(
                        "Replace the configuration by a file from your computer: a shared "
                        "configuration, a full backup or an EOS.config.json. Masked passwords and "
                        "tokens keep their current value."
                    )
                ),
            ),
        ),
    ]


def AdminCache(
    eos_host: str, eos_port: Union[str, int], data: Optional[dict], config: Optional[dict[str, Any]]
) -> tuple[str, Union[Card, list[Card]]]:
    """Creates a cache management card.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict]): Incoming data containing action and category for processing.

    Returns:
        tuple[str, Union[Card, list[Card]]]: A tuple containing the cache category label and the `Card` UI component.
    """
    server = f"http://{eos_host}:{eos_port}"
    eos_hostname = "EOS server"
    eosdash_hostname = "EOSdash server"

    category = "cache"

    status_clear = (None,)
    status_clear_expired = (None,)
    if data and data.get("category", None) == category:
        # This data is for us
        if data["action"] == "clear":
            # Clear all cache files
            try:
                result = requests.post(f"{server}/v1/admin/cache/clear", timeout=10)
                result.raise_for_status()
                status_clear = Success(
                    tr("Cleared all cache files on '{eos_hostname}'", eos_hostname=eos_hostname)
                )
            except requests.exceptions.HTTPError as e:
                detail = result.json()["detail"]
                status_clear = Error(
                    tr(
                        "Can not clear all cache files on '{eos_hostname}': {e}, {detail}",
                        eos_hostname=eos_hostname,
                        e=e,
                        detail=detail,
                    )
                )
            except Exception as e:
                status_clear = Error(
                    tr(
                        "Can not clear all cache files on '{eos_hostname}': {e}",
                        eos_hostname=eos_hostname,
                        e=e,
                    )
                )
        elif data["action"] == "clear-expired":
            # Clear expired cache files
            try:
                result = requests.post(f"{server}/v1/admin/cache/clear-expired", timeout=10)
                result.raise_for_status()
                status_clear_expired = Success(
                    tr("Cleared expired cache files on '{eos_hostname}'", eos_hostname=eos_hostname)
                )
            except requests.exceptions.HTTPError as e:
                detail = result.json()["detail"]
                status_clear_expired = Error(
                    tr(
                        "Can not clear expired cache files on '{eos_hostname}': {e}, {detail}",
                        eos_hostname=eos_hostname,
                        e=e,
                        detail=detail,
                    )
                )
            except Exception as e:
                status_clear_expired = Error(
                    tr(
                        "Can not clear expired cache files on '{eos_hostname}': {e}",
                        eos_hostname=eos_hostname,
                        e=e,
                    )
                )

    return (
        category,
        [
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Clear all"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='{"category": "cache", "action": "clear"}',
                                ),
                                P(tr("cache files on '{eos_hostname}'", eos_hostname=eos_hostname)),
                            ),
                            status_clear,
                        ),
                        cls="list-none",
                    ),
                    P(tr("Clear all cache files on '{eos_hostname}'.", eos_hostname=eos_hostname)),
                ),
            ),
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Clear expired"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='{"category": "cache", "action": "clear-expired"}',
                                ),
                                P(tr("cache files on '{eos_hostname}'", eos_hostname=eos_hostname)),
                            ),
                            status_clear_expired,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Clear expired cache files on '{eos_hostname}'.",
                            eos_hostname=eos_hostname,
                        )
                    ),
                ),
            ),
        ],
    )


def AdminConfig(
    eos_host: str,
    eos_port: Union[str, int],
    data: Optional[dict],
    config: Optional[dict[str, Any]],
    config_backup: Optional[dict[str, dict[str, Any]]],
) -> tuple[str, Union[Card, list[Card]]]:
    """Creates a configuration management card with save-to-file functionality.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict]): Incoming data containing action and category for processing.

    Returns:
        tuple[str, Union[Card, list[Card]]]: A tuple containing the configuration category label and the `Card` UI component.
    """
    server = f"http://{eos_host}:{eos_port}"
    eos_hostname = "EOS server"
    eosdash_hostname = "EOSdash server"

    category = "configuration"
    # save config file
    status = (None,)
    config_file_path = "<unknown>"
    try:
        if config:
            config_file_path = get_nested_value(config, ["general", "config_file_path"])
    except Exception as e:
        logger.debug(f"general.config_file_path: {e}")
    # revert to backup
    revert_to_backup_status = (None,)
    # export config file
    export_to_file_next_tag = to_datetime(as_string="YYYYMMDDHHmmss")
    export_to_file_status = (None,)
    # import config file
    import_from_file_status = (None,)
    # restore config from an uploaded file
    restore_status = (None,)

    if data and data.get("category", None) == category:
        # This data is for us
        if data["action"] == "save_to_file":
            # Safe current configuration to file
            try:
                result = requests.put(f"{server}/v1/config/file", timeout=10)
                result.raise_for_status()
                config_file_path = result.json()["general"]["config_file_path"]
                status = Success(
                    tr(
                        "Saved configuration to '{config_file_path}' on '{eos_hostname}'",
                        config_file_path=config_file_path,
                        eos_hostname=eos_hostname,
                    )
                )
            except requests.exceptions.HTTPError as e:
                detail = result.json()["detail"]
                status = Error(
                    tr(
                        "Can not save actual config to file on '{eos_hostname}': {e}, {detail}",
                        eos_hostname=eos_hostname,
                        e=e,
                        detail=detail,
                    )
                )
            except Exception as e:
                status = Error(
                    tr(
                        "Can not save actual config to file on '{eos_hostname}': {e}",
                        eos_hostname=eos_hostname,
                        e=e,
                    )
                )
        elif data["action"] == "revert_to_backup":
            # Revert configuration to backup file
            metadata = data.get("backup_metadata", None)
            if metadata and config_backup:
                date_time = metadata.split(" ")[0]
                backup_id = None
                for bkup_id, bkup_meta in config_backup.items():
                    if bkup_meta.get("date_time") == date_time:
                        backup_id = bkup_id
                        break
                if backup_id:
                    try:
                        result = requests.put(
                            f"{server}/v1/config/revert",
                            params={"backup_id": backup_id},
                            timeout=10,
                        )
                        result.raise_for_status()
                        config_file_path = result.json()["general"]["config_file_path"]
                        revert_to_backup_status = Success(
                            tr(
                                "Reverted configuration to backup `{backup_id}` on '{eos_hostname}'",
                                backup_id=backup_id,
                                eos_hostname=eos_hostname,
                            )
                        )
                    except requests.exceptions.HTTPError as e:
                        detail = result.json()["detail"]
                        revert_to_backup_status = Error(
                            tr(
                                "Can not revert to backup `{backup_id}` on '{eos_hostname}': {e}, {detail}",
                                backup_id=backup_id,
                                eos_hostname=eos_hostname,
                                e=e,
                                detail=detail,
                            )
                        )
                    except Exception as e:
                        revert_to_backup_status = Error(
                            tr(
                                "Can not revert to backup `{backup_id}` on '{eos_hostname}': {e}",
                                backup_id=backup_id,
                                eos_hostname=eos_hostname,
                                e=e,
                            )
                        )
                else:
                    revert_to_backup_status = Error(
                        tr(
                            "Can not revert to backup `{backup_id}` on '{eos_hostname}': Invalid backup datetime {date_time}",
                            backup_id=backup_id,
                            eos_hostname=eos_hostname,
                            date_time=date_time,
                        )
                    )
            else:
                revert_to_backup_status = Error(
                    tr(
                        "Can not revert to backup configuration on '{eos_hostname}': No backup selected",
                        eos_hostname=eos_hostname,
                    )
                )
        elif data["action"] == "export_to_file":
            # Export current configuration to file
            export_to_file_tag = data.get("export_to_file_tag") or export_to_file_next_tag
            export_to_file_path = export_import_directory.joinpath(
                f"eos_config_{export_to_file_tag}.json"
            )
            try:
                if not config:
                    raise ValueError(f"No config from '{eos_hostname}'")
                if not EXPORT_FILE_TAG.fullmatch(export_to_file_tag):
                    raise ValueError(
                        "Only letters, digits, spaces and the characters _ . - are allowed "
                        "in the file name"
                    )
                if export_to_file_path.is_symlink():
                    raise ValueError("The file is a symbolic link")
                export_to_file_path.parent.mkdir(parents=True, exist_ok=True)
                with export_to_file_path.open("w", encoding="utf-8", newline="\n") as fd:
                    json.dump(config, fd, indent=4, sort_keys=True)
                export_to_file_status = Success(
                    tr(
                        "Exported to '{export_to_file_path}' on '{eosdash_hostname}'",
                        export_to_file_path=export_to_file_path,
                        eosdash_hostname=eosdash_hostname,
                    )
                )
            except requests.exceptions.HTTPError as e:
                detail = result.json()["detail"]
                export_to_file_status = Error(
                    tr(
                        "Can not export actual config to '{export_to_file_path}' on '{eosdash_hostname}': {e}, {detail}",
                        export_to_file_path=export_to_file_path,
                        eosdash_hostname=eosdash_hostname,
                        e=e,
                        detail=detail,
                    )
                )
            except Exception as e:
                export_to_file_status = Error(
                    tr(
                        "Can not export actual config to '{export_to_file_path}' on '{eosdash_hostname}': {e}",
                        export_to_file_path=export_to_file_path,
                        eosdash_hostname=eosdash_hostname,
                        e=e,
                    )
                )
        elif data["action"] == "import_from_file":
            import_file_name = data.get("import_file_name", None)
            import_file_path = None
            for f in config_files():
                if f.name == import_file_name:
                    import_file_path = f
            if import_file_path:
                try:
                    with import_file_path.open("r", encoding="utf-8", newline=None) as fd:
                        import_config = json.load(fd)
                    result = requests.put(f"{server}/v1/config", json=import_config, timeout=10)
                    result.raise_for_status()
                    import_from_file_status = Success(
                        tr(
                            "Config imported from '{import_file_path}' on '{eosdash_hostname}'",
                            import_file_path=import_file_path,
                            eosdash_hostname=eosdash_hostname,
                        )
                        + " "
                        + tr(
                            "Settings that are not in the file stay as they are, e.g. devices added "
                            "since the export. Passwords and tokens are not part of an export, enter "
                            "them again on a new system."
                        )
                    )
                except requests.exceptions.HTTPError as e:
                    detail = result.json()["detail"]
                    import_from_file_status = Error(
                        tr(
                            "Can not import config from '{import_file_name}' on '{eosdash_hostname}' {e}, {detail}",
                            import_file_name=import_file_name,
                            eosdash_hostname=eosdash_hostname,
                            e=e,
                            detail=detail,
                        )
                    )
                except Exception as e:
                    import_from_file_status = Error(
                        tr(
                            "Can not import config from '{import_file_name}' on '{eosdash_hostname}' {e}",
                            import_file_name=import_file_name,
                            eosdash_hostname=eosdash_hostname,
                            e=e,
                        )
                    )
            else:
                import_from_file_status = Error(
                    tr(
                        "Can not import config from '{import_file_name}', not found in '{export_import_directory}' on '{eosdash_hostname}'",
                        import_file_name=import_file_name,
                        export_import_directory=export_import_directory,
                        eosdash_hostname=eosdash_hostname,
                    )
                )
        elif data["action"] == "restore_from_upload":
            restore_status, config_backup = restore_config(
                server,
                data.get("restore_content") or "",
                data.get("restore_password") or "",
                config_backup,
            )

    # Update for display, in case we added a new file before
    import_from_file_names = [f.name for f in config_files()]
    if config_backup is None:
        revert_to_backup_metadata_list = ["Backup list not available"]
    else:
        # Newest first: it is selected
        revert_to_backup_metadata_list = sorted(
            map(backup_label, config_backup.values()), reverse=True
        )

    return (
        category,
        [
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Save to file"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='{"category": "configuration", "action": "save_to_file"}',
                                ),
                                P(
                                    tr(
                                        "'{config_file_path}' on '{eos_hostname}'",
                                        config_file_path=config_file_path,
                                        eos_hostname=eos_hostname,
                                    )
                                ),
                            ),
                            status,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Save current configuration to '{config_file_path}' on '{eos_hostname}'.",
                            config_file_path=config_file_path,
                            eos_hostname=eos_hostname,
                        )
                    ),
                ),
            ),
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Revert to backup"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='js:{ "category": "configuration", "action": "revert_to_backup", "backup_metadata": document.querySelector("[name=\'selected_backup_metadata\']").value }',
                                ),
                                Select(
                                    *Options(*revert_to_backup_metadata_list),
                                    id="backup_metadata",
                                    name="selected_backup_metadata",  # Name of hidden input field with selected value
                                    cls="border rounded px-3 py-2 mr-2",
                                    placeholder=tr("Select backup"),
                                ),
                            ),
                            revert_to_backup_status,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Revert configuration to backup on '{eosdash_hostname}'.",
                            eosdash_hostname=eosdash_hostname,
                        )
                    ),
                ),
            ),
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Export to file"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='js:{"category": "configuration", "action": "export_to_file", "export_to_file_tag": document.querySelector("[name=\'chosen_export_file_tag\']").value }',
                                ),
                                P("'eos_config_"),
                                Input(
                                    id="export_file_tag",
                                    name="chosen_export_file_tag",
                                    value=export_to_file_next_tag,
                                ),
                                P(".json'"),
                            ),
                            export_to_file_status,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Export actual configuration to 'eos_config_{export_to_file_next_tag}.json' on '{eosdash_hostname}'.",
                            export_to_file_next_tag=export_to_file_next_tag,
                            eosdash_hostname=eosdash_hostname,
                        )
                    ),
                ),
            ),
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Merge settings from file"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='js:{ "category": "configuration", "action": "import_from_file", "import_file_name": document.querySelector("[name=\'selected_import_file_name\']").value }',
                                ),
                                Select(
                                    *Options(*import_from_file_names),
                                    id="import_file_name",
                                    name="selected_import_file_name",  # Name of hidden input field with selected value
                                    cls="border rounded px-3 py-2 mr-2",
                                    placeholder=tr("Select file"),
                                ),
                            ),
                            import_from_file_status,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Merge the settings of a config file on '{eosdash_hostname}' into the configuration. Settings that are not in the file stay as they are.",
                            eosdash_hostname=eosdash_hostname,
                        )
                    ),
                ),
            ),
            *ConfigFileCards(restore_status),
        ],
    )


def AdminDatabase(
    eos_host: str, eos_port: Union[str, int], data: Optional[dict], config: Optional[dict[str, Any]]
) -> tuple[str, Union[Card, list[Card]]]:
    """Creates a cache management card.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict]): Incoming data containing action and category for processing.

    Returns:
        tuple[str, Union[Card, list[Card]]]: A tuple containing the cache category label and the `Card` UI component.
    """
    server = f"http://{eos_host}:{eos_port}"
    eos_hostname = "EOS server"
    eosdash_hostname = "EOSdash server"

    category = "database"

    status_vacuum = (None,)
    if data and data.get("category", None) == category:
        # This data is for us
        if data["action"] == "vacuum":
            # Remove old records from database
            try:
                result = requests.post(f"{server}/v1/admin/database/vacuum", timeout=30)
                result.raise_for_status()
                status_vacuum = Success(
                    tr(
                        "Removed old data records from database on '{eos_hostname}'",
                        eos_hostname=eos_hostname,
                    )
                )
            except requests.exceptions.HTTPError as e:
                detail = result.json()["detail"]
                status_vacuum = Error(
                    tr(
                        "Can not remove old data records from database on '{eos_hostname}': {e}, {detail}",
                        eos_hostname=eos_hostname,
                        e=e,
                        detail=detail,
                    )
                )
            except Exception as e:
                status_vacuum = Error(
                    tr(
                        "Can not remove old data records from database on '{eos_hostname}': {e}",
                        eos_hostname=eos_hostname,
                        e=e,
                    )
                )

    return (
        category,
        [
            Card(
                Details(
                    Summary(
                        Grid(
                            DivHStacked(
                                UkIcon(icon="play"),
                                ConfigButton(
                                    tr("Vacuum"),
                                    hx_post=request_url_for("/eosdash/admin"),
                                    hx_target="#page-content",
                                    hx_swap="innerHTML",
                                    hx_vals='{"category": "database", "action": "vacuum"}',
                                ),
                                P(
                                    tr(
                                        "Remove old data records from database on '{eos_hostname}'",
                                        eos_hostname=eos_hostname,
                                    )
                                ),
                            ),
                            status_vacuum,
                        ),
                        cls="list-none",
                    ),
                    P(
                        tr(
                            "Remove old data records from database on '{eos_hostname}'.",
                            eos_hostname=eos_hostname,
                        )
                    ),
                ),
            ),
        ],
    )


def AdminReports(server: str, timezone: str) -> tuple[str, Card]:
    """Show retained EMS report summaries and links to view or download them.

    Args:
        server: Base URL of the EOS server.
        timezone: Time zone used to display failure times.

    Returns:
        The section title and a card with report links, an empty state, or an error.
    """
    title = tr("EMS diagnostic reports")
    try:
        response = requests.get(f"{server}/v1/energy-management/reports", timeout=10)
        response.raise_for_status()
        reports = TypeAdapter(list[ReportSummary]).validate_json(response.content)
    except (requests.RequestException, ValidationError, OverflowError):
        return title, Card(Error(tr("Could not load diagnostic reports.")))
    if not reports:
        return title, Card(P(tr("No diagnostic reports available.")))

    rows = []
    for report in reports:
        identifier = str(report.report_id)
        url = request_url_for(f"admin/reports/{identifier}")
        try:
            timestamp = to_datetime(report.timestamp, in_timezone=timezone, as_string=True)
        except OverflowError:
            timestamp = to_datetime(report.timestamp, in_timezone="UTC", as_string=True)
        rows.append(
            Div(
                P(timestamp),
                P(identifier, cls="font-mono text-sm break-all"),
                A(tr("View"), href=url, target="_blank", cls="uk-link"),
                A(tr("Download"), href=f"{url}?download=true", cls="uk-link"),
                cls="flex flex-wrap items-center gap-3",
            )
        )
    return title, Card(*rows, P(tr("Review the entire report before sharing it.")))


def Admin(eos_host: str, eos_port: Union[str, int], data: Optional[dict] = None) -> Div:
    """Generates the administrative dashboard layout.

    This includes configuration management and other administrative tools.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict], optional): Incoming data to trigger admin actions. Defaults to None.

    Returns:
        Div: A `Div` component containing the assembled admin interface.
    """
    # Get current configuration from server
    server = f"http://{eos_host}:{eos_port}"
    try:
        result = requests.get(f"{server}/v1/config", timeout=10)
        result.raise_for_status()
        config = result.json()
    except requests.exceptions.HTTPError as e:
        detail = result.json()["detail"]
        warning_msg = f"Can not retrieve configuration from {server}: {e}, {detail}"
        logger.warning(warning_msg)
        return Error(warning_msg)
    except Exception as e:
        warning_msg = f"Can not retrieve configuration from {server}: {e}"
        logger.warning(warning_msg)
        return Error(warning_msg)
    # Get current configuration backups from server
    try:
        result = requests.get(f"{server}/v1/config/backup", timeout=10)
        result.raise_for_status()
        config_backup = result.json()
    except requests.exceptions.HTTPError as e:
        detail = result.json()["detail"]
        warning_msg = f"Can not retrieve configuration from {server}: {e}, {detail}"
        logger.warning(warning_msg)
        return Error(warning_msg)
    except Exception as e:
        warning_msg = f"Can not retrieve configuration from {server}: {e}"
        logger.warning(warning_msg)
        return Error(warning_msg)

    rows = []
    last_category = ""
    for category, admin in [
        AdminCache(eos_host, eos_port, data, config),
        AdminConfig(eos_host, eos_port, data, config, config_backup),
        AdminDatabase(eos_host, eos_port, data, config),
        AdminReports(server, config["general"].get("timezone") or "UTC"),
    ]:
        if category != last_category:
            rows.append(H3(category))
            rows.append(DividerLine())
            last_category = category
        if isinstance(admin, list):
            for card in admin:
                rows.append(card)
        else:
            rows.append(admin)

    return Div(*rows, cls="space-y-4")
