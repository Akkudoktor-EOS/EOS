"""PV plane forms for the setup wizard."""

import json
import math
from typing import Any, Union

from fasthtml.common import (
    Button,
    Details,
    Div,
    Form,
    Input,
    Label,
    Option,
    Script,
    Select,
    Span,
    Summary,
)
from monsterui.franken import H3, Card, P
from pydantic import ValidationError

from akkudoktoreos.config.readiness import PV_PLANES
from akkudoktoreos.prediction.pvforecast import PVForecastPlaneSetting
from akkudoktoreos.server.dash.components import ConfigButton, Error, Success
from akkudoktoreos.server.dash.configuration import (
    config_entry_change,
    config_update_latest,
)
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.translation import translate as tr

PV_EDITOR_ID = "pv-plane-editor"

# The browser keeps the draft of a save that is not confirmed. The restored draft replaces only the
# editor, so the results of other actions on the page stay.
PV_DRAFT_SCRIPT = r"""
(() => {
    if (window.eosPvDraftInstalled) return;
    window.eosPvDraftInstalled = true;
    // The form of the last save stays on the page if EOSdash does not answer
    let restoring = false, saving = null, sent = null, sentValues = null, unavailable = false;
    // The draft as in the storage of the browser, which can be unavailable
    let memory = null;
    // The draft form of a request without an answer. It must not be sent again before its check.
    let unanswered = null;
    // Counts the edits. A restored draft from before the last edit must not replace the form.
    let edits = 0, restoredEdits = null, outdated = false;
    function wizard() { return document.getElementById('wizard'); }
    function editor() { return document.getElementById('pv-plane-editor'); }
    function draftForm() { return document.querySelector('#wizard form[data-pv-draft-form="true"]'); }
    function key() { return 'eos-pv-draft:' + new URL(wizard().dataset.pvRestoreUrl, location.href).pathname; }
    function show(name, visible = true) {
        const message = document.querySelector(`[data-pv-${name}-warning]`);
        if (message) message.hidden = !visible;
        return message;
    }
    function warn() {
        unavailable = true;
        show('storage');
    }
    function tell(name) {
        // The button can be far below the message
        const message = show(name);
        if (message) message.scrollIntoView({block: 'center'});
    }
    function store(form) {
        try {
            const values = Object.fromEntries(new FormData(form).entries());
            values.browser_draft = 'true';
            if (!values.unconfirmed) {
                values.unconfirmed = form === sent && sentValues
                    ? JSON.stringify({form: sentValues}) : values.submission || 'pending';
            }
            memory = JSON.stringify(values);
            sessionStorage.setItem(key(), memory);
        } catch (error) { warn(); }
    }
    function stored() {
        try {
            const raw = unavailable ? memory : sessionStorage.getItem(key());
            let values = null;
            try { values = JSON.parse(raw); } catch (error) { /* Not a draft */ }
            if (values && typeof values === 'object') return values;
            if (raw !== null) sessionStorage.removeItem(key());
        } catch (error) { warn(); }
        return null;
    }
    function forget() {
        memory = null;
        try { sessionStorage.removeItem(key()); } catch (error) { warn(); }
    }
    function refresh() {
        const root = wizard();
        if (!root || root.dataset.pvStep !== 'true') return;
        if (unavailable) warn();
        const status = root.dataset.pvDraftStatus;
        root.dataset.pvDraftStatus = '';
        if (status === 'resolved' || status === 'rejected') forget();
        const draft = draftForm();
        if (draft && status === 'pending') store(draft);
        // Without the editor, e.g. for a provider without planes, the draft waits
        if ((draft && draft !== unanswered) || saving || restoring || !editor()) return;
        const values = stored();
        if (!values) return;
        values.action = 'restore_pv_plane';
        if (!values.unconfirmed) values.unconfirmed = 'pending';
        const target = editor();
        restoring = true;
        restoredEdits = edits;
        outdated = false;
        htmx.ajax('POST', root.dataset.pvRestoreUrl, {
            source: target, target, select: '#pv-plane-editor', swap: 'outerHTML', values
        }).catch(() => {}).finally(() => {
            restoring = false;
            restoredEdits = null;
            if (editor() === target && !outdated) tell('no-answer');
            else refresh();  // The page has newer entries, or a new editor by now
        });
    }
    document.addEventListener('htmx:configRequest', event => {
        const element = event.detail.elt;
        const form = element && element.closest('form[data-pv-plane-form]');
        if (!form) return;
        const draft = draftForm();
        const lost = form === unanswered && !form.elements.unconfirmed;
        if (draft ? draft === form && !lost : !stored()) {
            sent = form;
            sentValues = Object.fromEntries(new FormData(form).entries());
            // An equal plane from before the save does not prove that it succeeded
            sentValues.known = editor().dataset.pvPlanes;
            delete sentValues.submission;  // Of an earlier save
            store(form);
            return;
        }
        event.preventDefault();
        if (draft && !lost) {
            tell('existing-draft');
        } else {
            // EOSdash did not answer the last save: first show the draft with its check
            if (form === sent) store(form);
            refresh();
        }
    });
    document.addEventListener('htmx:beforeRequest', event => {
        const element = event.detail.elt;
        if (element && element.closest('form[data-pv-plane-form]')) saving = event.detail.xhr;
    });
    document.addEventListener('htmx:afterRequest', event => {
        if (saving && event.detail.xhr === saving) {
            saving = null;
            unanswered = event.detail.successful ? null : draftForm();
            setTimeout(refresh, 0);
        }
    });
    document.addEventListener('htmx:beforeSwap', event => {
        const parameters = event.detail.requestConfig?.parameters;
        if (restoredEdits === null || parameters?.action !== 'restore_pv_plane') return;
        if (!event.detail.shouldSwap || edits === restoredEdits) return;
        outdated = true;
        event.detail.shouldSwap = false;
    });
    document.addEventListener('htmx:afterSettle', refresh);
    for (const type of ['input', 'change']) document.addEventListener(type, event => {
        const form = event.target.closest('form[data-pv-plane-form]');
        if (form && (form === sent || form === draftForm())) {
            edits += 1;
            store(form);
        }
    });
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-pv-discard]');
        if (!button || restoring) return;
        // Replace only the plane of the draft. The forms of the other planes keep their entries.
        const section = button.closest('details[id]') || editor();
        restoring = true;
        htmx.ajax('GET', wizard().dataset.pvRestoreUrl, {
            source: wizard(), target: section, select: '#' + section.id, swap: 'outerHTML'
        }).catch(() => {}).finally(() => {
            restoring = false;
            if (draftForm()) {
                tell('no-answer');
                return;
            }
            forget();
            for (const name of ['existing-draft', 'no-answer']) show(name, false);
            // EOS did not answer, or the plane is gone: show the page as it is now
            if (!document.getElementById(section.id)) htmx.ajax(
                'GET', wizard().dataset.pvRestoreUrl,
                {source: wizard(), target: '#page-content', swap: 'innerHTML'});
        });
    });
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', refresh);
    else setTimeout(refresh, 0);
})();
"""


def _draft_notices() -> tuple[Any, ...]:
    """Return the script that keeps the draft and its messages, which the script shows."""
    return (
        Script(PV_DRAFT_SCRIPT),
        P(
            tr("Draft storage is unavailable in this browser; copy your entries before reloading."),
            hidden=True,
            data_pv_storage_warning="true",
        ),
        P(
            tr("Finish or discard the current PV draft before saving another plane."),
            hidden=True,
            data_pv_existing_draft_warning="true",
        ),
        P(
            tr("EOSdash did not answer. Your PV draft is kept in this browser tab. Try again."),
            hidden=True,
            data_pv_no_answer_warning="true",
        ),
    )


def PVDraftPlaceholder() -> Div:
    """Take the place of the editor for a draft while the configuration cannot be read."""
    return Div(*_draft_notices(), id=PV_EDITOR_ID)


# These are the fields of PVForecastPlaneSetting. Their descriptions come from the
# model so that the explanation stays aligned with the API's configuration schema.
FIELD_LABELS = {
    "name": "Name",
    "surface_azimuth": "Orientation (°)",
    "surface_tilt": "Tilt (°)",
    "peakpower": "Peak power (kWp)",
    "inverter_paco": "Inverter AC power (W)",
    "measurement_key": "Power measurement key",
    "nowcast_reference": "Independent weather reference",
    "curtailment_sensitive": "Curtailment possible",
    "parameters_estimated": "Parameters are estimates",
    "correction_group": "Correction group",
    "curtailment_key": "Curtailment measurement key",
    "learning_guard_key": "Learning guard measurement key",
    "learning_guard_max": "Learning guard upper bound",
    "learning_guard_max_gap_seconds": "Maximum learning guard gap (s)",
    "userhorizon": "Horizon elevations (°)",
    "pvtechchoice": "Module technology",
    "mountingplace": "Mounting",
    "loss": "System losses (%)",
    "trackingtype": "Tracking",
    "optimal_surface_tilt": "Calculate optimal tilt",
    "optimalangles": "Calculate optimal orientation and tilt",
    "albedo": "Ground reflection",
    "module_model": "Module model",
    "inverter_model": "Inverter model",
    "modules_per_string": "Modules per string",
    "strings_per_inverter": "Strings per inverter",
}

PRIMARY_FIELDS = ("name", "surface_azimuth", "surface_tilt", "peakpower", "inverter_paco")
BOOL_FIELDS = {
    "nowcast_reference",
    "curtailment_sensitive",
    "parameters_estimated",
    "optimal_surface_tilt",
    "optimalangles",
}
INTEGER_FIELDS = {
    "inverter_paco",
    "modules_per_string",
    "strings_per_inverter",
    "learning_guard_max_gap_seconds",
    "trackingtype",
}
NUMBER_FIELDS = {
    "surface_azimuth",
    "surface_tilt",
    "peakpower",
    "loss",
    "albedo",
    "learning_guard_max",
}
SELECT_FIELDS = {
    "pvtechchoice": (
        ("crystSi", "Crystalline silicon"),
        ("CIS", "CIS"),
        ("CdTe", "CdTe"),
        ("Unknown", "Unknown"),
    ),
    "mountingplace": (("building", "On a building"), ("free", "Free-standing")),
    "trackingtype": (
        ("0", "Fixed"),
        ("1", "Horizontal axis north–south"),
        ("2", "Two axes"),
        ("3", "Vertical axis"),
        ("4", "Horizontal axis east–west"),
        ("5", "Inclined axis north–south"),
    ),
}

DIRECTIONS = (
    ("0", "North"),
    ("45", "North-east"),
    ("90", "East"),
    ("135", "South-east"),
    ("180", "South"),
    ("225", "South-west"),
    ("270", "West"),
    ("315", "North-west"),
)

# The browser does not submit a form with an invalid value. It can not show its message at an
# input in a closed section, so the button would seem to do nothing.
OPEN_SECTIONS = (
    "for (let section = this.closest('details'); section;"
    " section = section.parentElement.closest('details')) section.open = true"
)


def _field(name: str, value: Any, suffix: str) -> Div:
    """Render a labelled input and the model's description."""
    field = PVForecastPlaneSetting.model_fields[name]
    extra = field.json_schema_extra
    description = (
        extra.get("description", field.description or "")
        if isinstance(extra, dict)
        else field.description or ""
    )
    if name == "learning_guard_max_gap_seconds":
        description = "Maximum gap between learning guard readings in seconds (1–3600)."
    if name == "userhorizon":
        description = "Horizon elevation angles in degrees, evenly spaced clockwise from north. Separate values with semicolons, e.g. 10.5; 20."
    element_id = f"pv-plane-{suffix}-{name}"
    if name in BOOL_FIELDS:
        choices: tuple[tuple[str, str], ...] = (("false", tr("No")), ("true", tr("Yes")))
        if name in ("optimal_surface_tilt", "optimalangles"):
            choices = (("", tr("Not set")), *choices)
        current = "" if value is None else str(value).lower()
        control = Select(
            *(Option(label, value=key, selected=key == current) for key, label in choices),
            name=name,
            id=element_id,
            cls="border rounded px-3 py-2 w-full",
        )
    elif name in SELECT_FIELDS:
        options = (("", tr("Not set")), *SELECT_FIELDS[name])
        current = "" if value is None else str(value)
        control = Select(
            *(Option(tr(label), value=key, selected=key == current) for key, label in options),
            name=name,
            id=element_id,
            cls="border rounded px-3 py-2 w-full",
        )
    else:
        if name == "userhorizon" and isinstance(value, list):
            value = "; ".join(str(item) for item in value)
        control = Input(
            name=name,
            id=element_id,
            value="" if value is None else str(value),
            type="number" if name in NUMBER_FIELDS | INTEGER_FIELDS else "text",
            step="1" if name in INTEGER_FIELDS else "any" if name in NUMBER_FIELDS else None,
            oninput=(
                f"const direction = document.getElementById('{element_id}-direction');"
                "direction.value = this.value && String(Number(this.value));"
                "if (direction.selectedIndex < 0) direction.value = ''"
            )
            if name == "surface_azimuth"
            else None,
            oninvalid=OPEN_SECTIONS,
            cls="border rounded px-3 py-2 w-full",
        )
    direction = None
    if name == "surface_azimuth":
        direction = Select(
            Option(tr("Choose a direction"), value=""),
            *(
                Option(tr(label), value=angle, selected=angle == str(value).removesuffix(".0"))
                for angle, label in DIRECTIONS
            ),
            id=f"{element_id}-direction",
            aria_label=tr("Choose a direction"),
            onchange=f"if (this.value !== '') document.getElementById('{element_id}').value = this.value",
            cls="border rounded px-3 py-2 w-full",
        )
    return Div(
        Label(tr(FIELD_LABELS[name]), fr=element_id, cls="font-medium"),
        direction,
        control,
        P(tr(str(description)), cls="text-sm text-muted-foreground"),
        cls="space-y-1",
    )


def _submitted_plane(data: dict[str, Any]) -> dict[str, Any]:
    """Parse all form fields while retaining optional empty values."""
    values: dict[str, Any] = {}
    try:
        shown = json.loads(str(data.get("shown", "{}")))
    except ValueError:
        shown = {}
    if not isinstance(shown, dict):
        shown = {}
    for name in FIELD_LABELS:
        text = str(data.get(name, ""))
        if name in shown:
            previous = shown[name]
            if name == "userhorizon" and isinstance(previous, list):
                displayed = "; ".join(str(item) for item in previous)
            elif isinstance(previous, bool):
                displayed = str(previous).lower()
            else:
                displayed = "" if previous is None else str(previous)
            # A text input of the browser removes line breaks
            if text == displayed.replace("\r", "").replace("\n", ""):
                values[name] = previous
                continue
        raw = text.strip()
        if not raw:
            values[name] = None
        elif name in BOOL_FIELDS:
            if raw not in ("true", "false"):
                raise ValueError(tr("Choose a valid value."))
            values[name] = raw == "true"
        elif name == "userhorizon":
            try:
                # A lone comma could be a separator from the previous form.
                if "," in raw and ";" not in raw:
                    raise ValueError(raw)
                values[name] = [float(part.strip().replace(",", ".")) for part in raw.split(";")]
            except ValueError:
                raise ValueError(
                    tr(
                        "Separate values for {field} with semicolons, e.g. 10.5; 20.",
                        field=tr(FIELD_LABELS[name]),
                    )
                ) from None
            if not all(math.isfinite(value) for value in values[name]):
                raise ValueError(
                    tr("Enter a finite number for {field}.", field=tr(FIELD_LABELS[name]))
                )
        elif name in INTEGER_FIELDS:
            try:
                # Browsers accept "8000.0" and "8e3" as whole numbers, too
                number = float(raw)
                if not number.is_integer():
                    raise ValueError(raw)
                values[name] = int(number)
            except (ValueError, OverflowError):
                raise ValueError(
                    tr("Enter a whole number for {field}.", field=tr(FIELD_LABELS[name]))
                ) from None
        elif name in NUMBER_FIELDS:
            try:
                values[name] = float(raw.replace(",", "."))
            except ValueError:
                raise ValueError(
                    tr("Enter a number for {field}.", field=tr(FIELD_LABELS[name]))
                ) from None
            if not math.isfinite(values[name]):
                raise ValueError(
                    tr("Enter a finite number for {field}.", field=tr(FIELD_LABELS[name]))
                )
        else:
            values[name] = raw
    return PVForecastPlaneSetting.model_validate(values).model_dump(mode="json")


def save_plane(eos_host: str, eos_port: Union[str, int], data: dict[str, Any]) -> tuple[Any, bool]:
    """Validate and atomically add or replace one plane."""
    if data.get("unconfirmed"):
        return Error(
            tr("The save result is unknown. Check the current planes before trying again.")
        ), False
    try:
        plane = _submitted_plane(data)
        index = str(data.get("plane_index", "new"))
        if index == "new":
            change = {"key": PV_PLANES, "action": "add_entry", "entry": json.dumps(plane)}
        else:
            shown = json.loads(str(data["shown"]))
            if not index.isdigit() or not isinstance(shown, dict):
                raise ValueError(tr("The plane has changed. Reload the page and try again."))
            change = {
                "key": PV_PLANES,
                "action": "change_entry",
                "entry_key": index,
                "entry": json.dumps(shown),
                "change": json.dumps(plane),
            }
    except ValidationError as exc:
        messages = []
        for detail in exc.errors(include_url=False):
            field = str(detail["loc"][0]) if detail["loc"] else ""
            message = str(detail["msg"]).removeprefix("Value error, ")
            if detail["type"] == "less_than_equal":
                message = tr("Must be at most {limit}.", limit=detail["ctx"]["le"])
            elif detail["type"] == "greater_than_equal":
                message = tr("Must be at least {limit}.", limit=detail["ctx"]["ge"])
            elif detail["type"] == "int_type":
                message = tr("Enter a value.")
            elif detail["type"] == "string_too_long":
                message = tr(
                    "Must have at most {limit} characters.", limit=detail["ctx"]["max_length"]
                )
            label = tr(FIELD_LABELS[field]) if field in FIELD_LABELS else tr("PV plane")
            messages.append(f"{label}: {tr(message)}")
        return Error(
            tr("Could not save the plane. Check the fields: {error}", error="; ".join(messages))
        ), False
    except (ValueError, KeyError, TypeError) as exc:
        return Error(
            tr("Could not save the plane. Check the fields: {error}", error=str(exc))
        ), False
    previous = config_entry_change(eos_host, eos_port, change)
    if error := config_update_latest[PV_PLANES]["error"]:
        if isinstance(previous, list):
            data["unconfirmed"] = json.dumps([plane, previous.count(plane)])
        return Error(str(error)), False
    return Success(tr("PV plane saved.")), True


def plane_has_submitted_values(planes: list[dict[str, Any]], data: dict[str, Any]) -> bool:
    """Check whether the existing plane at the submitted index matches the draft."""
    index = str(data.get("plane_index", "new"))
    try:
        return (
            index.isdecimal()
            and int(index) < len(planes)
            and planes[int(index)] == _submitted_plane(data)
        )
    except ValueError:
        return False


def check_planes(
    planes: list[dict[str, Any]], data: dict[str, Any]
) -> tuple[Any, dict[str, Any] | None]:
    """Compare the draft of an uncertain save with the planes that EOS has now.

    The draft stays, and the user decides whether to save it. It is left out only if the edited
    plane already has all its values.

    Args:
        planes (list[dict[str, Any]]): The current planes.
        data (dict[str, Any]): The submitted form. ``unconfirmed`` has the plane that was sent
            and the number of equal planes before, or the original submitted form and the
            planes shown with it (``known``) if the browser lost the EOSdash response. Older drafts can contain only a pending marker.

    Returns:
        tuple[Any, dict[str, Any] | None]: The message for the form, and the draft to show in it.
    """
    answered = False
    original = None
    try:
        result = json.loads(str(data.get("unconfirmed")))
        if isinstance(result, dict):
            if isinstance(result.get("form"), dict):
                original = result["form"]
        else:
            sent, count = result
            stored = planes.count(sent) > count
            answered = True
    except (ValueError, TypeError):
        pass
    if not answered:
        try:
            sent = _submitted_plane(original if original is not None else data)
        except ValueError:
            sent = None
        try:
            known = json.loads(str((original or {}).get("known")))
        except ValueError:
            known = None
        stored = planes.count(sent) > (known.count(sent) if isinstance(known, list) else 0)
    # A plane is added at the end
    number = len(planes) - planes[::-1].index(sent) if stored else 0
    unknown = P(
        tr("The previous save may have succeeded. Check the current planes before saving again.")
    )
    # A later check, e.g. after a reload, compares with the planes from before the same save
    draft = {**data, "unconfirmed": "", "submission": str(data.get("unconfirmed") or "")}
    index = str(data.get("plane_index", "new"))
    if stored:
        try:
            edited = _submitted_plane(data) != sent
        except ValueError:
            edited = True
        if edited and (
            index == "new"
            or not index.isdecimal()
            or int(index) >= len(planes)
            or planes[int(index)] != sent
        ):
            # The entries change the stored plane and do not add another one
            draft.update(plane_index=str(number - 1), shown=json.dumps(sent))
            return P(
                tr(
                    "Plane {number} has the values of your earlier save. Your newer entries are kept; saving them changes this plane.",
                    number=number,
                )
            ), draft
    if index == "new":
        if stored:
            return P(
                tr(
                    "Plane {number} has the values you sent. If it is the one you wanted to add, discard the draft. Saving again adds another plane.",
                    number=number,
                )
            ), draft
        if not answered:
            return unknown, draft
        return P(
            tr(
                "No additional matching plane is visible. The earlier save may still have succeeded; check the current planes before saving again."
            )
        ), draft
    current = planes[int(index)] if index.isdecimal() and int(index) < len(planes) else None
    try:
        if current is not None and current == _submitted_plane(data):
            return Success(tr("The plane already has these values.")), None
    except ValueError:
        pass  # Saving the draft tells what is wrong in it
    try:
        unchanged = current == json.loads(str(data.get("shown")))
    except ValueError:
        unchanged = False
    if current is not None and current == sent:
        draft["shown"] = json.dumps(current)
    elif not unchanged and stored:
        return P(
            tr(
                "Plane {number} has the values you sent. If it is the one you wanted to change, discard the draft. Saving again adds another plane.",
                number=number,
            )
        ), draft
    elif not unchanged:
        return None, draft  # The form tells that the plane was changed or removed
    if not answered:
        return unknown, draft
    return P(tr("Your entries are kept, you can save them again.")), draft


def _section_state(name: str, submitted: dict[str, Any] | None) -> tuple[Input, dict[str, Any]]:
    """Remember in the form whether a section is open, so that it is open again after an error."""
    is_open = submitted is not None and submitted.get(name) == "true"
    return (
        Input(type="hidden", name=name, value=str(is_open).lower()),
        {
            "open": is_open,
            "ontoggle": f"this.closest('form').querySelector('[name={name}]').value = this.open",
        },
    )


def _plane_form(
    plane: dict[str, Any],
    index: str,
    submitted: dict[str, Any] | None = None,
    status: Any = None,
) -> Form:
    """Render all settings for one plane, with the error of a refused save at its button."""
    values = {**PVForecastPlaneSetting().model_dump(mode="json"), **plane}
    if submitted is not None:
        values.update({name: submitted.get(name, "") for name in FIELD_LABELS})
        for name in BOOL_FIELDS:
            values[name] = {"true": True, "false": False, "": None}.get(
                str(values[name]), values[name]
            )
    calculator_state, calculator_section = _section_state("calculator_open", submitted)
    advanced_state, advanced_section = _section_state("advanced_open", submitted)
    count_id = f"pv-plane-{index}-module-count"
    module_power_id = f"pv-plane-{index}-module-power"
    message_id = f"pv-plane-{index}-module-error"
    peak_id = f"pv-plane-{index}-peakpower"
    invalid_message = json.dumps(
        tr(
            "Enter a positive whole number of modules and a module power above 0 and at most 2000 Wp."
        )
    )
    calculate = (
        f"const count = document.getElementById('{count_id}');"
        f"const power = document.getElementById('{module_power_id}');"
        f"const message = document.getElementById('{message_id}');"
        "if (!count.value || !power.value || !count.checkValidity() || !power.checkValidity()"
        f" || Number(power.value) <= 0) {{ message.textContent = {invalid_message}; return; }}"
        "message.textContent = '';"
        f"const peak = document.getElementById('{peak_id}');"
        "peak.value = String(Math.round(Number(count.value) * Number(power.value)) / 1000);"
        # The browser sends no event for a value set by a script, and the draft would miss it
        "peak.dispatchEvent(new Event('input', {bubbles: true}));"
    )
    # Enter in the calculator would submit the form and save the plane without the result
    calculate_on_enter = f"if (event.key === 'Enter') {{ event.preventDefault(); {calculate} }}"
    return Form(
        Input(type="hidden", name="action", value="save_pv_plane"),
        Input(type="hidden", name="browser_draft", value="true")
        if submitted and (submitted.get("browser_draft") or submitted.get("unconfirmed"))
        else None,
        Input(
            type="hidden",
            name="plane_index",
            # An uncertain change shows in the form for a new plane, but is still one of its plane
            value=str(submitted.get("plane_index", "new"))
            if submitted and submitted.get("unconfirmed")
            else index,
        ),
        Input(
            type="hidden",
            name="shown",
            value=str(submitted["shown"])
            if submitted and "shown" in submitted
            else json.dumps(plane),
        ),
        Input(type="hidden", name="unconfirmed", value=str(submitted["unconfirmed"]))
        if submitted and submitted.get("unconfirmed")
        else None,
        Input(type="hidden", name="submission", value=str(submitted["submission"]))
        if submitted and submitted.get("submission")
        else None,
        Div(
            *(_field(name, values.get(name), index) for name in PRIMARY_FIELDS),
            cls="grid gap-4 md:grid-cols-2",
        ),
        calculator_state,
        advanced_state,
        Details(
            Summary(tr("Calculate peak power from modules"), cls="cursor-pointer font-medium"),
            P(
                tr(
                    "Enter the module count and the Wp on one module's label. The result is inserted above; save the plane to apply it."
                )
            ),
            Div(
                Div(
                    Label(tr("Number of modules"), fr=count_id),
                    Input(
                        type="number",
                        name="calculator_count",
                        id=count_id,
                        min="1",
                        step="1",
                        value=str(submitted.get("calculator_count", "")) if submitted else "",
                        onkeydown=calculate_on_enter,
                        oninvalid=OPEN_SECTIONS,
                        cls="border rounded px-3 py-2 w-full",
                    ),
                    cls="space-y-1",
                ),
                Div(
                    Label(tr("Module power (Wp)"), fr=module_power_id),
                    Input(
                        type="number",
                        name="calculator_power",
                        id=module_power_id,
                        min="0",
                        max="2000",
                        step="any",
                        value=str(submitted.get("calculator_power", "")) if submitted else "",
                        onkeydown=calculate_on_enter,
                        oninvalid=OPEN_SECTIONS,
                        cls="border rounded px-3 py-2 w-full",
                    ),
                    cls="space-y-1",
                ),
                cls="grid gap-4 md:grid-cols-2",
            ),
            Button(
                tr("Calculate"),
                type="button",
                onclick=calculate,
                cls="mt-2 px-3 py-1 border rounded",
            ),
            P("", id=message_id, aria_live="polite", cls="text-sm text-destructive"),
            cls="mt-4",
            **calculator_section,
        ),
        Details(
            Summary(tr("Advanced settings"), cls="cursor-pointer font-medium"),
            Div(
                *(
                    _field(name, values.get(name), index)
                    for name in FIELD_LABELS
                    if name not in PRIMARY_FIELDS
                ),
                cls="grid gap-4 md:grid-cols-2 mt-4",
            ),
            cls="mt-4",
            **advanced_section,
        ),
        # The page keeps its scroll position, so an error above the form would not be seen
        Div(
            status,
            P(tr("The save result is unknown. Check the current planes before trying again."))
            if submitted and submitted.get("unconfirmed")
            else None,
            ConfigButton(tr("Save plane"), type="submit", disabled=True)
            if submitted and submitted.get("unconfirmed")
            else ConfigButton(tr("Save plane"), type="submit"),
            # A reload of the browser would open the first step of the wizard
            ConfigButton(
                tr("Check the current planes"),
                type="button",
                hx_post=request_url_for("/eosdash/wizard"),
                hx_target="#page-content",
                hx_swap="innerHTML",
                hx_vals='{"action": "check_pv_planes"}',
            )
            if submitted and submitted.get("unconfirmed")
            else None,
            Button(
                tr("Discard draft"),
                type="button",
                data_pv_discard="true",
                cls="ml-2 px-3 py-1 border rounded",
            )
            if submitted and (submitted.get("unconfirmed") or submitted.get("browser_draft"))
            else None,
            cls="mt-4 space-y-4",
        ),
        enctype="application/x-www-form-urlencoded",
        hx_post=request_url_for("/eosdash/wizard"),
        hx_target="#page-content",
        hx_swap="innerHTML",
        data_pv_plane_form="true",
        data_pv_draft_form=str(
            bool(submitted and (submitted.get("unconfirmed") or submitted.get("browser_draft")))
        ).lower(),
    )


def PVPlaneDraft(data: dict[str, Any], status: Any = None) -> Card:
    """Keep submitted values available when the configuration cannot be read."""
    index = str(data.get("plane_index", "new"))
    if index != "new" and not index.isdigit():
        index = "new"
    return Card(
        *_draft_notices(),
        P(
            tr(
                "The configuration could not be read. The save may have succeeded; check the current planes after reconnecting before saving again."
            )
        ),
        _plane_form({}, index, data, status),
        header=H3(
            tr("Unconfirmed PV plane") if data.get("unconfirmed") else tr("Unsaved PV plane")
        ),
        id=PV_EDITOR_ID,
        cls="space-y-4",
    )


def PVPlanesEditor(
    planes: list[dict[str, Any]], status: Any = None, submitted: dict[str, Any] | None = None
) -> Card:
    """Render the PV plane editor and one form to add a plane."""
    cards = []
    recover = False
    if submitted and submitted.get("plane_index") != "new":
        try:
            index = int(submitted["plane_index"])
            shown = json.loads(str(submitted["shown"]))
            recover = index < 0 or index >= len(planes) or planes[index] != shown
        except (ValueError, KeyError, TypeError):
            recover = True
    for index, plane in enumerate(planes):
        index_text = str(index)
        name = (
            f"{index + 1}: {plane['name']}"
            if plane.get("name")
            else tr("Plane {number}", number=index + 1)
        )
        summary = " · ".join(
            f"{plane[field]} {unit}"
            for field, unit in (
                ("surface_azimuth", "°"),
                ("surface_tilt", "°"),
                ("peakpower", "kWp"),
            )
            if plane.get(field) is not None
        )
        cards.append(
            Details(
                Summary(
                    Span(str(name)),
                    Span(summary, cls="text-sm text-muted-foreground ml-3"),
                    cls="cursor-pointer font-medium",
                ),
                _plane_form(
                    plane,
                    index_text,
                    submitted,
                    status,
                )
                if submitted and not recover and submitted.get("plane_index") == index_text
                else _plane_form(plane, index_text),
                Details(
                    Summary(tr("Delete plane"), cls="cursor-pointer mt-4"),
                    Form(
                        Input(type="hidden", name="action", value="delete_entry"),
                        Input(type="hidden", name="pv_plane_editor", value="true"),
                        Input(type="hidden", name="key", value=PV_PLANES),
                        Input(type="hidden", name="entry_key", value=index_text),
                        Input(type="hidden", name="entry", value=json.dumps(plane)),
                        ConfigButton(tr("Confirm delete"), type="submit"),
                        enctype="application/x-www-form-urlencoded",
                        hx_post=request_url_for("/eosdash/wizard"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                    ),
                ),
                open=bool(submitted and not recover and submitted.get("plane_index") == index_text),
                id=f"pv-plane-{index_text}",
                cls="border rounded p-4",
            )
        )
    if recover and submitted and submitted.get("unconfirmed"):
        draft_title = tr("Unconfirmed PV plane")
    else:
        draft_title = tr("Recover unsaved plane as new") if recover else tr("Add PV plane")
    cards.append(
        Details(
            Summary(
                draft_title,
                cls="cursor-pointer font-medium",
            ),
            P(
                tr(
                    "The saved plane was changed or removed. You can save your entries as a new plane or discard the draft and edit the current plane."
                )
                if submitted.get("browser_draft")
                else tr(
                    "The saved plane was changed or removed. You can save your entries as a new plane or reload and edit the current plane."
                )
            )
            if recover and submitted and not submitted.get("unconfirmed")
            else None,
            _plane_form({}, "new", submitted, status)
            if submitted and (recover or submitted.get("plane_index") == "new")
            else _plane_form({}, "new"),
            open=bool(submitted and (recover or submitted.get("plane_index") == "new")),
            id="pv-plane-new",
            cls="border rounded p-4",
        )
    )
    return Card(
        *_draft_notices(),
        P(tr("Add one plane for each group of modules with the same orientation and tilt.")),
        None if submitted else status,
        *cards,
        header=H3(tr("PV planes")),
        id=PV_EDITOR_ID,
        data_pv_planes=json.dumps(planes),
        cls="space-y-4",
    )
