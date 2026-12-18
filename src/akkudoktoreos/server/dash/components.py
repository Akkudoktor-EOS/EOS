import json
import re
from typing import Any, Callable, Literal, Optional, Union
from urllib.parse import quote

from fasthtml.common import H1, A, Button, Datalist, Div, Img, Li, Select, Span
from monsterui.foundations import stringify
from monsterui.franken import (  # Select: Does not work - using Select from FastHTML instead;; Button: Does not pass hx_vals - using Button from FastHTML instead
    FT,
    H3,
    H4,
    ButtonT,
    Card,
    Code,
    Container,
    ContainerT,
    Details,
    DivHStacked,
    DivLAligned,
    DivRAligned,
    Form,
    Grid,
    Input,
    Kbd,
    Option,
    P,
    Pre,
    Summary,
    TabContainer,
    UkIcon,
)
from pydantic import BaseModel

from akkudoktoreos.server.dash.carditems import (
    item_model_defaults,
    optional_model_is_on,
    required_field_inputs,
)
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.markdown import Markdown

# ---------------------------------------------------------------------------
# HTMX CONTEXT
# ---------------------------------------------------------------------------
# All HTMX requests MUST include these elements to preserve UI state.
#
# Currently includes:
# - #config-search → keeps search/filter state across interactions
#
# If you add more global UI state (e.g. filters, toggles), include them here.
# ---------------------------------------------------------------------------

HTMX_STATE_ELEMENTS = [
    "#config-search",  # search/filter state
    # "#config-filter", # future: filter dropdown
    # "#config-scope",  # future: scope selector
]

HTMX_INCLUDE = ", ".join(HTMX_STATE_ELEMENTS)


scrollbar_viewport_styles = (
    "scrollbar-width: none; -ms-overflow-style: none; -webkit-overflow-scrolling: touch;"
)

scrollbar_cls = "flex touch-none select-none transition-colors p-[1px]"


def ScrollArea(
    *c: Any, cls: Optional[Union[str, tuple]] = None, orientation: str = "vertical", **kwargs: Any
) -> Div:
    """Creates a styled scroll area.

    Args:
        orientation (str):	The orientation of the scroll area. Defaults to vertical.
    """
    new_cls = "relative overflow-hidden"
    if cls:
        new_cls += f" {stringify(cls)}"
    kwargs["cls"] = new_cls

    content = Div(
        Div(*c, style="min-width:100%;display:table;"),
        style=f"overflow: {'hidden scroll' if orientation == 'vertical' else 'scroll'}; {scrollbar_viewport_styles}",
        cls="w-full h-full rounded-[inherit]",
        data_ref="viewport",
    )

    scrollbar = Div(
        Div(cls="bg-border rounded-full hidden relative flex-1", data_ref="thumb"),
        cls=f"{scrollbar_cls} flex-col h-2.5 w-full border-t border-t-transparent"
        if orientation == "horizontal"
        else f"{scrollbar_cls} w-2.5 h-full border-l border-l-transparent",
        data_ref="scrollbar",
        style=f"position: absolute;{'right:0; top:0;' if orientation == 'vertical' else 'bottom:0; left:0;'}",
    )

    return Div(
        content,
        scrollbar,
        role="region",
        tabindex="0",
        data_orientation=orientation,
        data_ref_scrollarea=True,
        aria_label="Scrollable content",
        **kwargs,
    )


def JsonView(data: Any) -> Pre:
    """Render structured data as formatted JSON inside a styled <pre> block.

    The data is serialized to JSON using indentation for readability and
    UTF-8 characters are preserved. The JSON is wrapped in a <code> element
    with a JSON language class to support syntax highlighting, and then
    placed inside a <pre> container with MonsterUI-compatible styling.

    The JSON output is height-constrained and scrollable to safely display
    large payloads without breaking the page layout.

    Args:
        data: Any JSON-serializable Python object to render.

    Returns:
        A FastHTML `Pre` element containing a formatted JSON representation
        of the input data.
    """
    code_str = json.dumps(data, indent=2, ensure_ascii=False)
    return Pre(
        Code(code_str, cls="language-json"),
        cls="rounded-lg bg-muted p-3 max-h-[30vh] overflow-y-auto overflow-x-hidden whitespace-pre-wrap",
    )


def TextView(*c: Any, cls: Optional[Union[str, tuple]] = None, **kwargs: Any) -> Pre:
    """Render plain text with preserved line breaks and wrapped long lines.

    This view uses a <pre> element with whitespace wrapping enabled so that
    newline characters are respected while long lines are wrapped instead
    of causing horizontal scrolling.

    Args:
        *c (Any): Positional arguments representing the TextView content.
        cls (Optional[Union[str, tuple]]): Additional CSS classes for styling. Defaults to None.
        **kwargs (Any): Additional keyword arguments passed to the `Pre`.

    Returns:
        A FastHTML `Pre` element that displays the text with preserved
        formatting and line wrapping.
    """
    new_cls = "whitespace-pre-wrap"
    if cls:
        new_cls += f"{stringify(cls)}"
    kwargs["cls"] = new_cls
    return Pre(*c, **kwargs)


# Colors of the status messages from the theme of EOSdash, readable in light and
# dark mode: (box, icon). daisyUI's alert colors come from its own color theme and
# give dark text on a green or gray background in dark mode.
STATUS_TONES: dict[str, tuple[str, str]] = {
    "success": ("bg-primary/10 border-primary/40", "text-primary"),
    "info": ("bg-muted border-border", "text-muted-foreground"),
    "error": ("bg-destructive/10 border-destructive/40", "text-destructive"),
}


def StatusMessage(tone: str, icon: str, *c: Any) -> Div:
    """A status message box in the colors of the EOSdash theme.

    Args:
        tone: ``"success"``, ``"info"`` or ``"error"``, see ``STATUS_TONES``.
        icon: Name of the icon.
        *c: Content of the message.

    Returns:
        The message box, with ``role="alert"``.
    """
    box_cls, icon_cls = STATUS_TONES[tone]
    return Div(
        DivLAligned(
            UkIcon(icon, cls=icon_cls),
            *c,
        ),
        role="alert",
        cls=f"rounded-lg border p-3 text-foreground {box_cls}",
    )


def Success(*c: Any) -> Div:
    return StatusMessage("success", "check", TextView(*c))


def Info(*c: Any) -> Div:
    return StatusMessage("info", "info", TextView(*c))


def Error(*c: Any) -> Div:
    return StatusMessage("error", "triangle-alert", TextView(*c))


def ConfigButton(*c: Any, cls: Optional[Union[str, tuple]] = None, **kwargs: Any) -> Button:
    """Creates a styled button for configuration actions.

    Args:
        *c (Any): Positional arguments representing the button's content.
        cls (Optional[Union[str, tuple]]): Additional CSS classes for styling. Defaults to None.
        **kwargs (Any): Additional keyword arguments passed to the `Button`.

    Returns:
        Button: A styled `Button` component for configuration actions.
    """
    new_cls = f"px-4 py-2 rounded {ButtonT.primary}"
    if cls:
        new_cls += f"{stringify(cls)}"
    kwargs["cls"] = new_cls
    return Button(*c, submit=False, **kwargs)


# Attributes of a button in a form whose request needs the form's `required` inputs filled in.
# htmx checks the form before the request and does not send it when an input is missing
# (`hx-validate`); `reportValidity()` shows the browser's hint at the missing input.
VALIDATE_FORM_ATTRS: dict[str, str] = {
    "hx_validate": "true",
    "onclick": "this.form.reportValidity()",
}


def UpdateError(error_text: str) -> Div:
    """Renders a compact error with collapsible full detail.

    Extracts the short pydantic validation message (text after
    'validation error for ...') as the summary. Falls back to
    the first line if no match is found.

    Args:
        error_text: The full error string from a config update failure.

    Returns:
        Div: A collapsible error element with error styling.
    """
    short = None
    match = re.search(r"validation error for [^\n]+\n([^\n]+)\n\s+([^\[]+)", error_text)
    if match:
        short = f"Validation error: {match.group(1).strip()}: {match.group(2).strip()}"
    if not short:
        short = error_text.splitlines()[0].strip()

    box_cls, icon_cls = STATUS_TONES["error"]
    return Div(
        Details(
            Summary(
                DivLAligned(
                    UkIcon("triangle-alert", cls=icon_cls),
                    P(short, cls="text-sm ml-2"),
                ),
                cls="list-none cursor-pointer",
            ),
            Pre(
                Code(error_text, cls="language-python"),
                cls="rounded-lg bg-muted p-3 mt-2 max-h-[30vh] overflow-y-auto overflow-x-hidden whitespace-pre-wrap text-xs",
            ),
        ),
        role="alert",
        cls=f"rounded-lg border p-3 text-foreground {box_cls}",
    )


def DeviceType(types_path: str, device_type: str, size: Literal["large", "small"] = "large") -> Div:
    """Picture of the device of a device type and a link to its device page.

    EOSdash serves them below ``types_path``: ``<types_path>/<type>/image`` relays the picture
    cached by the EOS server, ``<types_path>/<type>/product`` redirects to the vendor
    product page, which the picture links, and ``<types_path>/<type>/doc`` to the device page.
    The picture sits in a box of fixed size, so pictures of any shape take the same room. A
    picture that is not available is replaced by its alt text, still linking the product page.

    Args:
        types_path: EOSdash path of the device types, e.g. ``"/eosdash/control/types"``.
        device_type: The device type, e.g. ``"sma:energy-meter"``.
        size: ``"large"`` for a page header, ``"small"`` for a card header.

    Returns:
        The picture and the link.
    """
    base = f"{request_url_for(types_path)}/{quote(device_type, safe='')}"
    new_tab = {"target": "_blank", "rel": "noopener noreferrer"}
    alt = f"Device of {device_type}"
    box = "w-32 h-20" if size == "large" else "w-16 h-10"
    return Div(
        A(
            Img(
                src=f"{base}/image",
                alt=alt,
                loading="lazy",
                cls="max-w-full max-h-full object-contain",
                onerror="this.hidden=true;this.nextElementSibling.hidden=false",
            ),
            Span(alt, hidden=True, cls="text-xs underline"),
            href=f"{base}/product",
            title=f"Product page of {device_type}",
            cls=(
                "eosdash-device-picture flex flex-none items-center justify-center "
                f"{box} rounded-md bg-white p-1"
            ),
            **new_tab,
        ),
        A(
            "Device documentation",
            href=f"{base}/doc",
            cls="uk-link text-xs underline",
            **new_tab,
        ),
        cls=f"eosdash-device eosdash-device-{size} inline-flex items-center gap-3",
    )


def Badge(icon: str, text: str, tone: str = "muted") -> Div:
    """A small pill with an icon and a label.

    tone: 'muted' (neutral), 'accent' (highlighted), 'warn' (attention).
    """
    palette = {
        "muted": "bg-muted text-muted-foreground border-border",
        "accent": "bg-primary/10 text-primary border-primary/30",
        "warn": "bg-destructive/10 text-destructive border-destructive/30",
    }[tone]
    return DivLAligned(
        UkIcon(icon, cls="w-3.5 h-3.5 shrink-0"),
        P(text, cls="text-xs font-mono leading-none"),
        cls=f"inline-flex items-center gap-1 rounded-full border px-2 py-0.5 {palette}",
    )


def make_config_update_form() -> Callable[[str, str], Grid]:
    """Factory for a form that sets a single configuration value.

    Returns:
        A function (config_name: str, value: str) -> Grid
    """

    def ConfigUpdateForm(config_name: str, value: str) -> Grid:
        config_id = config_name.lower().replace(".", "-")

        return Grid(
            DivRAligned(P("update")),
            Grid(
                Form(
                    Input(value="update", type="hidden", id="action"),
                    Input(value=config_name, type="hidden", id="key"),
                    Input(value=value, type="text", id="value"),
                    hx_put=request_url_for("/eosdash/configuration"),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_include=HTMX_INCLUDE,
                ),
            ),
            id=f"{config_id}-update-form",
        )

    return ConfigUpdateForm


def make_config_update_value_form(
    available_values: list[str],
) -> Callable[[str, str], Grid]:
    """Factory for a form that sets a single configuration value with pre-set avaliable values.

    Args:
        available_values: Allowed values for the configuration

    Returns:
        A function (config_name: str, value: str) -> Grid
    """

    def ConfigUpdateValueForm(config_name: str, value: str) -> Grid:
        config_id = config_name.lower().replace(".", "-")

        return Grid(
            DivRAligned(P("update value")),
            DivHStacked(
                ConfigButton(
                    "Set",
                    hx_put=request_url_for("/eosdash/configuration"),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_vals=f"""js:{{
                        action: "update",
                        key: "{config_name}",
                        value: document
                            .querySelector("[name='{config_id}_selected_value']")
                            .value
                    }}""",
                    hx_include=HTMX_INCLUDE,
                ),
                Select(
                    Option("Select a value...", value="", selected=True, disabled=True),
                    *[
                        Option(
                            val,
                            value=val,
                            selected=(val == value),
                        )
                        for val in available_values
                    ],
                    id=f"{config_id}-value-select",
                    name=f"{config_id}_selected_value",
                    required=True,
                    cls="border rounded px-3 py-2 mr-2 col-span-4",
                ),
            ),
            id=f"{config_id}-update-value-form",
        )

    return ConfigUpdateValueForm


def make_config_update_list_form(
    available_values: list[str], free_text: bool = False
) -> Callable[[str, str], Grid]:
    """Factory function that creates a ConfigUpdateListForm with pre-set available values.

    Args:
        available_values: List of available values to choose from
        free_text: Let the add field take any value: a text input that suggests
            ``available_values`` (those not in the list yet), instead of a select of them.

    Returns:
        A function that creates ConfigUpdateListForm instances with the given available_values.
        The returned function takes (config_name: str, value: str) and returns a Grid.
    """

    def ConfigUpdateListForm(config_name: str, value: str) -> Grid:
        """Creates a card with a form to add/remove values from a list.

        Sends to "/eosdash/configuration":
            The form sends an HTTP PUT request with the following parameters:

            - key (str): The configuration key name (value of config_name parameter)
            - value (str): A JSON string representing the updated list of values

            The value parameter will always be a valid JSON string representation of a list.

        Args:
            config_name: The name of the configuration
            value (str): The current value of the configuration, a list of values in json format.
        """
        current_values = json.loads(value)
        if current_values is None:
            current_values = []
        config_id = config_name.lower().replace(".", "-")

        add_button = ConfigButton(
            "Add",
            hx_put=request_url_for("/eosdash/configuration"),
            hx_target="#page-content",
            hx_swap="innerHTML",
            hx_vals=f"""js:{{
                action: "update",
                key: "{config_name}",
                value: JSON.stringify(
                    [...new Set([
                        ...{json.dumps(current_values)},
                        document.querySelector("[name='{config_id}_selected_add_value']").value.trim()
                    ])].filter(v => v !== "")
                )
            }}""",
            hx_include=HTMX_INCLUDE,
            **(VALIDATE_FORM_ATTRS if free_text else {}),
        )
        if free_text:
            # Any value can be typed; the values not in the list yet are suggested.
            options_id = f"{config_id}-add-value-options"
            add_control: Any = Form(
                DivHStacked(
                    add_button,
                    Input(
                        id=f"{config_id}-add-value-input",
                        name=f"{config_id}_selected_add_value",
                        list=options_id,
                        placeholder="Type or pick a value...",
                        required=True,
                        autocomplete="off",
                        cls="border rounded px-3 py-2 mr-2 col-span-4",
                    ),
                    Datalist(
                        *[
                            Option(value=val)
                            for val in available_values
                            if val not in current_values
                        ],
                        id=options_id,
                    ),
                ),
            )
        else:
            add_control = DivHStacked(
                add_button,
                Select(
                    Option("Select a value...", value="", selected=True, disabled=True),
                    *[
                        Option(val, value=val, disabled=val in current_values)
                        for val in available_values
                    ],
                    id=f"{config_id}-add-value-select",
                    name=f"{config_id}_selected_add_value",  # Name of hidden input with selected value
                    required=True,
                    cls="border rounded px-3 py-2 mr-2 col-span-4",
                ),
            )

        return Grid(
            DivRAligned(P("update list")),
            Grid(
                # Form to add new value to list
                add_control,
                # Form to delete value from list
                DivHStacked(
                    ConfigButton(
                        "Delete",
                        hx_put=request_url_for("/eosdash/configuration"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                        hx_vals=f"""js:{{
                            action: "update",
                            key: "{config_name}",
                            value: JSON.stringify(
                                [...new Set([
                                    ...{json.dumps(current_values)}
                                ])].filter(v => v !== document.querySelector("[name='{config_id}_selected_delete_value']").value.trim())
                            )
                        }}""",
                        hx_include=HTMX_INCLUDE,
                    ),
                    Select(
                        Option("Select a value...", value="", selected=True, disabled=True),
                        *[Option(val, value=val) for val in current_values],
                        id=f"{config_id}-delete-value-select",
                        name=f"{config_id}_selected_delete_value",  # Name of hidden input with selected value
                        required=True,
                        cls="border rounded px-3 py-2 mr-2 col-span-4",
                    ),
                ),
                cols=1,
            ),
            id=f"{config_id}-update-list-form",
        )

    # Return the function that creates a ConfigUpdateListForm instance
    return ConfigUpdateListForm


def make_config_update_lazy_select_form(options_source: str) -> Callable[[str, str], Grid]:
    """Factory for a form that sets a value via a server-filtered select.

    Unlike make_config_update_value_form, the <select> is never populated
    with the full candidate list up front. A search Input drives an HTMX
    GET against /eosdash/configuration/options/{options_source} which
    returns a capped, filtered <select> fragment — safe for lists with
    thousands of entries (e.g. the pvlib CEC module/inverter database).

    Args:
        options_source: Registry key into uihints.LAZY_OPTIONS_SOURCES.

    Returns:
        A function (config_name: str, value: str) -> Grid
    """

    def ConfigUpdateLazySelectForm(config_name: str, value: str) -> Grid:
        config_id = config_name.lower().replace(".", "-")
        select_id = f"{config_id}-lazy-select"
        select_name = f"{config_id}_lazy_selected_value"

        # value arrives JSON-encoded (e.g. '"SomeModule"') same as the
        # other form factories receive it from ConfigCard.
        try:
            parsed = json.loads(value) if value else None
        except (TypeError, ValueError):
            parsed = value
        current = "" if parsed is None else str(parsed)

        return Grid(
            DivRAligned(P("update value")),
            DivHStacked(
                ConfigButton(
                    "Set",
                    hx_put=request_url_for("/eosdash/configuration"),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_vals=f"""js:{{
                        action: "update",
                        key: "{config_name}",
                        value: document.querySelector("#{select_id}").value
                    }}""",
                    hx_include=HTMX_INCLUDE,
                ),
                Div(
                    Input(
                        placeholder="Type to search…",
                        id=f"{config_id}-lazy-search",
                        autocomplete="off",
                        hx_get=request_url_for(f"/eosdash/configuration/options/{options_source}"),
                        hx_trigger="load, keyup delay:300ms",
                        # hx_trigger="load, keyup",
                        hx_target=f"#{select_id}",
                        hx_swap="outerHTML",
                        hx_vals=f"""js:{{
                            search: this.value,
                            select_id: {json.dumps(select_id)},
                            name: {json.dumps(select_name)},
                            current: {json.dumps(current)}
                        }}""",
                        cls="border rounded px-3 py-2 mb-1 w-full",
                    ),
                    Select(
                        Option(current, value=current, selected=True)
                        if current
                        else Option("Select a value...", value="", selected=True, disabled=True),
                        id=select_id,
                        name=select_name,
                        required=True,
                        cls="border rounded px-3 py-2 w-full",
                    ),
                    cls="col-span-4",
                ),
            ),
            id=f"{config_id}-update-lazy-select-form",
        )

    return ConfigUpdateLazySelectForm


def make_config_update_map_form(
    available_keys: list[str] | None = None,
    available_values: list[str] | None = None,
) -> Callable[[str, str], Grid]:
    """Factory function that creates a ConfigUpdateMapForm.

    Args:
        available_keys: Optional list of allowed keys (None = free text)
        available_values: Optional list of allowed values (None = free text)

    Returns:
        A function that creates ConfigUpdateMapForm instances.
        The returned function takes (config_name: str, value: str) and returns a Grid.
    """

    def ConfigUpdateMapForm(config_name: str, value: str) -> Grid:
        """Creates a card with a form to add/update/delete entries in a map."""
        current_map: dict[str, str] = json.loads(value) or {}
        config_id = config_name.lower().replace(".", "-")

        return Grid(
            DivRAligned(P("update map")),
            Grid(
                # Add / update key-value pair
                DivHStacked(
                    ConfigButton(
                        "Set",
                        hx_put=request_url_for("/eosdash/configuration"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                        hx_vals=f"""js:{{
                            action: "update",
                            key: "{config_name}",
                            value: JSON.stringify(
                                Object.assign(
                                    {json.dumps(current_map)},
                                    {{
                                        [document.querySelector("[name='{config_id}_set_key']").value.trim()]:
                                        document.querySelector("[name='{config_id}_set_value']").value.trim()
                                    }}
                                )
                            )
                        }}""",
                        hx_include=HTMX_INCLUDE,
                    ),
                    (
                        Select(
                            Option("Select key...", value="", selected=True, disabled=True),
                            *[Option(k, value=k) for k in (sorted(available_keys) or [])],
                            name=f"{config_id}_set_key",
                            cls="border rounded px-3 py-2 col-span-2",
                        )
                        if available_keys
                        else Input(
                            name=f"{config_id}_set_key",
                            placeholder="Key",
                            required=True,
                            cls="border rounded px-3 py-2 col-span-2",
                        ),
                    ),
                    (
                        Select(
                            Option("Select value...", value="", selected=True, disabled=True),
                            *[Option(k, value=k) for k in (sorted(available_values) or [])],
                            name=f"{config_id}_set_value",
                            cls="border rounded px-3 py-2 col-span-2",
                        )
                        if available_values
                        else Input(
                            name=f"{config_id}_set_value",
                            placeholder="Value",
                            required=True,
                            cls="border rounded px-3 py-2 col-span-2",
                        ),
                    ),
                ),
                # Delete key
                DivHStacked(
                    ConfigButton(
                        "Delete",
                        hx_put=request_url_for("/eosdash/configuration"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                        hx_vals=f"""js:{{
                            action: "update",
                            key: "{config_name}",
                            value: JSON.stringify(
                                Object.fromEntries(
                                    Object.entries({json.dumps(current_map)})
                                        .filter(([k]) =>
                                            k !== document.querySelector("[name='{config_id}_delete_key']").value
                                        )
                                )
                            )
                        }}""",
                        hx_include=HTMX_INCLUDE,
                    ),
                    Select(
                        Option("Select key...", value="", selected=True, disabled=True),
                        *[Option(k, value=k) for k in sorted(current_map.keys())],
                        name=f"{config_id}_delete_key",
                        required=True,
                        cls="border rounded px-3 py-2 col-span-4",
                    ),
                ),
                cols=1,
            ),
            id=f"{config_id}-update-map-form",
        )

    return ConfigUpdateMapForm


def make_config_update_time_windows_windows_form(
    value_description: Optional[str] = None,
) -> Callable[[str, str], Grid]:
    """Factory for a form that edits the windows field of a TimeWindowSequence.

    Renders one collapsible row per existing window with inline edit inputs
    pre-filled with the current values, a two-click delete control (trash icon
    arms on first click, red confirm button on second), and an "Add window"
    section at the bottom for appending new entries.

    Args:
        value_description: If given, a numeric value field is included in
            both the edit rows and the add section, labelled with this string
            (e.g. ``"electricity_price_kwh [Amt/kWh]"``).  When ``None`` no
            value field is rendered.

    Returns:
        A factory ``(config_name: str, value: str) -> Grid``.
    """
    DOW_LABELS = [
        "0 – Monday",
        "1 – Tuesday",
        "2 – Wednesday",
        "3 – Thursday",
        "4 – Friday",
        "5 – Saturday",
        "6 – Sunday",
    ]

    DOW_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    def _dow_select(name: str, current: Optional[int]) -> Select:
        """Render a day-of-week dropdown pre-selected to *current*."""
        return Select(
            Option("— any day —", value="", selected=(current is None)),
            *[
                Option(lbl, value=str(i), selected=(current == i))
                for i, lbl in enumerate(DOW_LABELS)
            ],
            name=name,
            cls="border rounded px-2 py-1 text-sm",
        )

    MONTH_LABELS = [
        "1 – January",
        "2 – February",
        "3 – March",
        "4 – April",
        "5 – May",
        "6 – June",
        "7 – July",
        "8 – August",
        "9 – September",
        "10 – October",
        "11 – November",
        "12 – December",
    ]

    MONTH_SHORT = [
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    ]

    def _month_select(name: str, current: Optional[int]) -> Select:
        """Render a month dropdown pre-selected to *current*."""
        return Select(
            Option("— any month —", value="", selected=(current is None)),
            *[
                Option(lbl, value=str(i), selected=(current == i))
                for i, lbl in enumerate(MONTH_LABELS, start=1)
            ],
            name=name,
            cls="border rounded px-2 py-1 text-sm",
        )

    def _window_summary(win: dict) -> Div:
        """Render a window as a compact row of attribute pills."""
        pills: list[Any] = []

        # Time range: "08:00 → 8 hours" (or "→ 16:00" if end_time given)
        start = win.get("start_time") or "?"
        dur = win.get("duration") or None
        end_time = win.get("end_time") or None
        if dur and end_time:
            time_text = f"{start}  ·  +{dur}  or  until {end_time}"
        elif end_time:
            time_text = f"{start}  →  {end_time}"
        else:
            time_text = f"{start}  +  {dur or '?'}"
        pills.append(Badge("clock", time_text, tone="accent"))

        # Value (only if the form has a value field)
        if value_description is not None:
            val = win.get("value")
            if val is not None:
                pills.append(Badge("coins", str(val)))

        # Day of week
        dow = win.get("day_of_week")
        if dow is not None and 0 <= int(dow) < 7:
            pills.append(Badge("calendar-days", DOW_SHORT[int(dow)]))

        # Month
        month = win.get("month")
        if month is not None and 1 <= int(month) <= 12:
            pills.append(Badge("calendar", MONTH_SHORT[int(month) - 1]))

        # Exact date
        date_val = win.get("date")
        if date_val:
            pills.append(Badge("calendar-clock", str(date_val)))

        # Locale
        locale_val = win.get("locale")
        if locale_val:
            pills.append(Badge("globe", str(locale_val)))

        return DivHStacked(*pills, cls="flex-wrap gap-1.5 ml-2")

    def ConfigUpdateTimeWindowsWindowsForm(config_name: str, value: str) -> Grid:
        config_id = config_name.lower().replace(".", "-")

        try:
            parsed = json.loads(value)
            current_windows: list[dict] = parsed if isinstance(parsed, list) else []
        except (json.JSONDecodeError, AttributeError):
            current_windows = []

        num_cols = 7 + (1 if value_description is not None else 0)

        # ----------------------------------------------------------------
        # Existing window rows — each is a collapsible <details> with
        # pre-filled edit inputs and a two-click delete control.
        # ----------------------------------------------------------------
        window_rows = []
        for idx, win in enumerate(current_windows):
            wid = f"{config_id}_w{idx}"
            remaining = [w for i, w in enumerate(current_windows) if i != idx]
            rem_json = json.dumps(json.dumps(remaining))

            # --- Two-click delete ---
            delete_ctrl = Details(
                Summary(
                    UkIcon(
                        "trash-2", cls="text-muted-foreground hover:text-destructive cursor-pointer"
                    ),
                    cls="list-none",
                ),
                Div(
                    ConfigButton(
                        UkIcon("trash-2"),
                        " Confirm delete",
                        hx_put=request_url_for("/eosdash/configuration"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                        hx_vals=f'js:{{ action: "update", key: "{config_name}", value: {rem_json} }}',
                        hx_include=HTMX_INCLUDE,
                        cls="px-3 py-1 text-sm bg-destructive text-destructive-foreground hover:bg-destructive/90",
                    ),
                    cls="absolute z-10 mt-1 p-2 rounded-md border bg-background shadow-md",
                ),
                cls="relative",
            )

            # --- Save-edit JS: build updated list with this window replaced ---
            before_json = json.dumps(current_windows[:idx])
            after_json = json.dumps(current_windows[idx + 1 :])
            val_js_read = (
                f"const val = parseFloat(document.querySelector(\"[name='{wid}_value']\").value);"
                if value_description is not None
                else ""
            )
            val_js_guard = "isNaN(val)" if value_description is not None else "false"
            val_js_field = "value: val," if value_description is not None else ""

            save_button = ConfigButton(
                UkIcon("save"),
                " Save",
                hx_put=request_url_for("/eosdash/configuration"),
                hx_target="#page-content",
                hx_swap="innerHTML",
                hx_vals=f"""js:{{
                    action: "update",
                    key: "{config_name}",
                    value: (() => {{
                        const start    = document.querySelector("[name='{wid}_start_time']").value.trim();
                        const dur      = document.querySelector("[name='{wid}_duration']").value.trim();
                        const end      = document.querySelector("[name='{wid}_end_time']").value.trim();
                        {val_js_read}
                        const dowRaw   = document.querySelector("[name='{wid}_dow']").value;
                        const monthRaw = document.querySelector("[name='{wid}_month']").value;
                        const date     = document.querySelector("[name='{wid}_date']").value.trim();
                        const locale   = document.querySelector("[name='{wid}_locale']").value.trim();
                        if (!start || {val_js_guard}) return {json.dumps(json.dumps(current_windows))};
                        const edited = {{
                            start_time:  start,
                            duration:    dur !== "" ? dur : "PT0S",
                            end_time:    end      !== "" ? end                : null,
                            {val_js_field}
                            day_of_week: dowRaw   !== "" ? parseInt(dowRaw)   : null,
                            month:       monthRaw !== "" ? parseInt(monthRaw) : null,
                            date:        date     !== "" ? date               : null,
                            locale:      locale   !== "" ? locale             : null,
                        }};
                        const updated = [...{before_json}, edited, ...{after_json}];
                        return JSON.stringify(updated);
                    }})()
                }}""",
                hx_include=HTMX_INCLUDE,
            )

            # --- Edit inputs pre-filled from current window ---
            edit_cols = [
                Input(
                    value=win.get("start_time", ""),
                    name=f"{wid}_start_time",
                    placeholder="e.g. 08:00",
                    cls="border rounded px-2 py-1 text-sm",
                ),
                Input(
                    value=win.get("duration", ""),
                    name=f"{wid}_duration",
                    placeholder="e.g. 8 hours",
                    cls="border rounded px-2 py-1 text-sm",
                ),
                Input(
                    value=win.get("end_time", "") or "",
                    name=f"{wid}_end_time",
                    placeholder="e.g. 06:00 (optional)",
                    cls="border rounded px-2 py-1 text-sm",
                ),
            ]
            if value_description is not None:
                edit_cols.append(
                    Input(
                        value=str(win.get("value", "")),
                        name=f"{wid}_value",
                        type="number",
                        step="0.001",
                        cls="border rounded px-2 py-1 text-sm",
                    )
                )
            edit_cols += [
                _dow_select(f"{wid}_dow", win.get("day_of_week")),
                _month_select(f"{wid}_month", win.get("month")),
                Input(
                    value=win.get("date") or "",
                    name=f"{wid}_date",
                    placeholder="YYYY-MM-DD",
                    cls="border rounded px-2 py-1 text-sm",
                ),
                Input(
                    value=win.get("locale") or "",
                    name=f"{wid}_locale",
                    placeholder="e.g. de",
                    cls="border rounded px-2 py-1 text-sm",
                ),
            ]

            window_rows.append(
                Details(
                    Summary(
                        DivHStacked(
                            delete_ctrl,
                            Div(
                                _window_summary(win),
                                cls="cursor-pointer",  # keep the whole row clickable to expand
                            ),
                        ),
                        cls="list-none",
                    ),
                    Grid(
                        Grid(*edit_cols, cols=num_cols, cls="gap-2 mt-2"),
                        save_button,
                        cols=1,
                        cls="gap-2 mt-1 p-2 border rounded-md bg-muted/30",
                    ),
                )
            )

        # ----------------------------------------------------------------
        # Add new window section
        # ----------------------------------------------------------------
        add_wid = f"{config_id}_new"

        header_cols = [
            P("start time *", cls="text-xs text-muted-foreground font-semibold"),
            P("duration", cls="text-xs text-muted-foreground font-semibold"),
            P("end time", cls="text-xs text-muted-foreground font-semibold"),
        ]
        add_input_cols = [
            Input(
                placeholder="e.g. 08:00 Europe/Berlin",
                name=f"{add_wid}_start_time",
                cls="border rounded px-2 py-1 text-sm",
            ),
            Input(
                placeholder="e.g. 8 hours",
                name=f"{add_wid}_duration",
                cls="border rounded px-2 py-1 text-sm",
            ),
            Input(
                placeholder="e.g. 06:00 (optional)",
                name=f"{add_wid}_end_time",
                cls="border rounded px-2 py-1 text-sm",
            ),
        ]
        if value_description is not None:
            header_cols.append(
                P(f"{value_description} *", cls="text-xs text-muted-foreground font-semibold")
            )
            add_input_cols.append(
                Input(
                    placeholder="e.g. 0.288",
                    name=f"{add_wid}_value",
                    type="number",
                    step="0.001",
                    cls="border rounded px-2 py-1 text-sm",
                )
            )
        header_cols += [
            P("day of week", cls="text-xs text-muted-foreground font-semibold"),
            P("month", cls="text-xs text-muted-foreground font-semibold"),
            P("date (YYYY-MM-DD)", cls="text-xs text-muted-foreground font-semibold"),
            P("locale", cls="text-xs text-muted-foreground font-semibold"),
        ]
        add_input_cols += [
            _dow_select(f"{add_wid}_dow", None),
            _month_select(f"{add_wid}_month", None),
            Input(
                placeholder="e.g. 2025-12-24",
                name=f"{add_wid}_date",
                cls="border rounded px-2 py-1 text-sm",
            ),
            Input(
                placeholder="e.g. de",
                name=f"{add_wid}_locale",
                cls="border rounded px-2 py-1 text-sm",
            ),
        ]

        current_json = json.dumps(json.dumps(current_windows))
        add_val_js_read = (
            f"const val = parseFloat(document.querySelector(\"[name='{add_wid}_value']\").value);"
            if value_description is not None
            else ""
        )
        add_val_js_guard = "isNaN(val)" if value_description is not None else "false"
        add_val_js_field = "value: val," if value_description is not None else ""

        add_section = Grid(
            Grid(*header_cols, cols=num_cols),
            Grid(*add_input_cols, cols=num_cols),
            ConfigButton(
                UkIcon("plus"),
                " Add window",
                hx_put=request_url_for("/eosdash/configuration"),
                hx_target="#page-content",
                hx_swap="innerHTML",
                hx_vals=f"""js:{{
                    action: "update",
                    key: "{config_name}",
                    value: (() => {{
                        const start    = document.querySelector("[name='{add_wid}_start_time']").value.trim();
                        const dur      = document.querySelector("[name='{add_wid}_duration']").value.trim();
                        const end      = document.querySelector("[name='{add_wid}_end_time']").value.trim();
                        {add_val_js_read}
                        const dowRaw   = document.querySelector("[name='{add_wid}_dow']").value;
                        const monthRaw = document.querySelector("[name='{add_wid}_month']").value;
                        const date     = document.querySelector("[name='{add_wid}_date']").value.trim();
                        const locale   = document.querySelector("[name='{add_wid}_locale']").value.trim();
                        if (!start || {add_val_js_guard}) return {current_json};
                        const newWin = {{
                            start_time:  start,
                            duration:    dur !== "" ? dur : "PT0S",
                            end_time:    end      !== "" ? end                : null,
                            {add_val_js_field}
                            day_of_week: dowRaw   !== "" ? parseInt(dowRaw)   : null,
                            month:       monthRaw !== "" ? parseInt(monthRaw) : null,
                            date:        date     !== "" ? date               : null,
                            locale:      locale   !== "" ? locale             : null,
                        }};
                        const existing = {json.dumps(current_windows)};
                        existing.push(newWin);
                        return JSON.stringify(existing);
                    }})()
                }}""",
                hx_include=HTMX_INCLUDE,
            ),
            cols=1,
            cls="gap-2 mt-2",
        )

        return Grid(
            DivRAligned(P("update time windows")),
            Grid(
                *window_rows,
                P("Add new window", cls="text-sm font-semibold mt-3 mb-1"),
                P(
                    "* required  |  date, day_of_week and month apply to the start date. "
                    "Overnight windows remain applicable after midnight.",
                    cls="text-xs text-muted-foreground mb-1",
                ),
                add_section,
                cols=1,
                cls="gap-1",
            ),
            id=f"{config_id}-update-time-windows-windows-form",
        )

    return ConfigUpdateTimeWindowsWindowsForm


def CollapsedSection(title: str, *c: Any, open: bool = False, **kwargs: Any) -> Details:
    """A titled section that is collapsed unless ``open``.

    Used e.g. for the JSON views and the raw JSON update input of the list and map
    configuration cards, which only the expert needs.

    Args:
        title: The title shown while collapsed.
        *c: The content of the section.
        open: Show the section expanded.
        **kwargs: Additional keyword arguments passed to the ``Details``, e.g. ``id``.

    Returns:
        Details: The section.
    """
    return Details(
        Summary(
            DivLAligned(
                UkIcon(icon="chevron-right"),
                P(title, cls="text-sm text-muted-foreground"),
            ),
            cls="list-none cursor-pointer",
        ),
        Div(*c, cls="space-y-4 mt-2"),
        open=open,
        **kwargs,
    )


def make_config_update_optional_model_form(
    model: type[BaseModel], current_value: str
) -> Callable[[str, str], Grid]:
    """Factory for the on/off switch of an optional sub-model configuration value.

    An optional sub-model (e.g. ``pv_curtailment: Optional[SmaPvCurtailmentSettings]``) is
    either ``null`` (off) or a model value (on). Switching on sets the defaults of the model;
    fields without a default are asked for first, ``required`` blocks the switch until they are
    filled in. Switching off sets ``null`` after a second click, as it drops the sub-settings.

    The state of the switch is the current value of the field, not the value of the last
    update, which may have failed.

    Args:
        model: The Pydantic model class of the sub-model.
        current_value: The current JSON-encoded value of the field.

    Returns:
        A function (config_name: str, value: str) -> Grid
    """
    defaults, required_missing = item_model_defaults(model)
    is_on = optional_model_is_on(current_value)

    def ConfigUpdateOptionalModelForm(config_name: str, value: str) -> Grid:
        config_id = config_name.lower().replace(".", "-")

        control: FT
        if is_on:
            control = Details(
                Summary(
                    ConfigButton(UkIcon("power"), " Switch off", cls=" pointer-events-none"),
                    cls="list-none cursor-pointer",
                ),
                Div(
                    ConfigButton(
                        UkIcon("power"),
                        " Confirm switch off",
                        hx_put=request_url_for("/eosdash/configuration"),
                        hx_target="#page-content",
                        hx_swap="innerHTML",
                        hx_vals=f'js:{{ action: "update", key: "{config_name}", value: "null" }}',
                        hx_include=HTMX_INCLUDE,
                        cls=" px-3 py-1 text-sm bg-destructive text-destructive-foreground"
                        " hover:bg-destructive/90",
                    ),
                    cls="absolute z-10 mt-1 p-2 rounded-md border bg-background shadow-md",
                ),
                id=f"{config_id}-switch-off",
                cls="relative",
            )
        else:
            inputs, js_pairs = required_field_inputs(model, required_missing, f"{config_id}-on")
            value_expr = f"JSON.stringify(Object.assign({json.dumps(defaults)}, {{ {', '.join(js_pairs)} }}))"
            control = Form(
                Grid(*inputs, cols=1, cls="gap-2") if inputs else None,
                ConfigButton(
                    UkIcon("power"),
                    " Switch on",
                    hx_put=request_url_for("/eosdash/configuration"),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_vals=f'js:{{ action: "update", key: "{config_name}", value: {value_expr} }}',
                    hx_include=HTMX_INCLUDE,
                    **VALIDATE_FORM_ATTRS,
                ),
                id=f"{config_id}-switch-on",
                cls="space-y-2",
            )

        return Grid(
            DivRAligned(P("on" if is_on else "off")),
            control,
            id=f"{config_id}-update-optional-model-form",
        )

    return ConfigUpdateOptionalModelForm


def ConfigCard(
    config_name: str,
    config_type: str,
    read_only: str,
    value: str,
    default: str,
    description: str,
    deprecated: Optional[Union[str, bool]],
    scope: Optional[list[str]],
    update_error: Optional[str],
    update_value: Optional[str],
    update_open: Optional[bool],
    update_form_factory: Optional[Callable[[str, str], Grid]] = None,
) -> Card:
    """Creates a styled configuration card for displaying configuration details.

    This function generates a configuration card that is displayed in the UI with
    various sections such as configuration name, type, description, default value,
    current value, and error details. It supports both read-only and editable modes.

    Args:
        config_name (str): The name of the configuration.
        config_type (str): The type of the configuration.
        read_only (str): Indicates if the configuration is read-only ("rw" for read-write,
            any other value indicates read-only).
        value (str): The current value of the configuration.
        default (str): The default value of the configuration.
        description (str): A description of the configuration.
        deprecated (Optional[Union[str, bool]]): The deprecated marker of the configuration.
        update_error (Optional[str]): The error message, if any, during the update process.
        update_value (Optional[str]): The value to be updated, if different from the current value.
        update_open (Optional[bool]): A flag indicating whether the update section of the card
            should be initially expanded.
        update_form_factory (Optional[Callable[[str, str], Grid]]): The factory to create a form to
            use to update the configuration value. Defaults to simple text input.

    Returns:
        Card: A styled Card component containing the configuration details.
    """
    config_id = config_name.replace(".", "-")
    if not update_value:
        update_value = value
    if not update_open:
        update_open = False
    if not update_form_factory:
        # Default update form
        update_form = make_config_update_form()(config_name, update_value)
    else:
        update_form = update_form_factory(config_name, update_value)
    if deprecated:
        if isinstance(deprecated, bool):
            deprecated = "Deprecated"
    return Card(
        Details(
            Summary(
                Grid(
                    Grid(
                        DivLAligned(
                            UkIcon(icon="play"),
                            P(config_name),
                        ),
                        DivRAligned(
                            P(read_only),
                        ),
                    ),
                    JsonView(json.loads(value)),
                ),
                cls="list-none",
            ),
            Grid(
                Div(
                    DivHStacked(
                        *[Kbd(s) for s in scope],
                    )
                    if scope
                    else None,
                    Markdown(description),
                ),
                P(config_type),
            )
            if not deprecated
            else None,
            Grid(
                P(deprecated),
                P("DEPRECATED!"),
            )
            if deprecated
            else None,
            # Default
            Grid(
                DivRAligned(P("default")),
                P(default),
            )
            if read_only == "rw" and not deprecated
            else None,
            # Set value
            update_form if read_only == "rw" and not deprecated else None,
            # Last error
            Grid(
                DivRAligned(P("update error")),
                UpdateError(update_error),
            )
            if update_error
            else None,
            # Provide minimal update form on error if complex update_form is used
            make_config_update_form()(config_name, update_value)
            if update_error and update_form_factory is not None
            else None,
            cls="space-y-4 gap-4",
            open=update_open,
        ),
        cls="w-full",
    )


def ConfigSection(
    title: str, *content: Any, open: bool = False, compact: bool = False, **kwargs: Any
) -> Details:
    """Collapsible section for grouping configuration entries.

    Args:
        title: Title shown in the summary.
        *content: Content of the section.
        open: Whether the section is open.
        compact: Smaller title and less padding, e.g. for pages with plots.
        **kwargs: Further attributes of the ``details`` element, e.g. ``data_*``.
    """
    heading = H4(title, cls="text-base") if compact else H3(title, cls="ml-2")
    return Details(
        Summary(
            Div(
                UkIcon("chevron-right", cls="transition-transform group-open:rotate-90"),
                heading,
                cls="flex items-center gap-2 cursor-pointer",
            ),
            cls="list-none",
        ),
        Div(*content, cls="space-y-2 mt-2" if compact else "space-y-3 mt-3"),
        open=open,
        cls="group border rounded-md px-3 py-2" if compact else "group border rounded-lg p-2",
        **kwargs,
    )


def DashboardHeader(title: Optional[str]) -> Div:
    """Creates a styled header with a title.

    Args:
        title (Optional[str]): The title text for the header.

    Returns:
        Div: A styled `Div` element containing the header.
    """
    if title is None:
        return Div("", cls="header")
    return Div(H1(title, cls="text-2xl font-bold mb-4"), cls="header")


def DashboardFooter(*c: Any, path: str) -> Card:
    """Creates a styled footer with the provided information.

    The footer content is reloaded every 5 seconds from path.

    Args:
        path (str): Path to reload footer content from

    Returns:
        Card: A styled `Card` element containing the footer.
    """
    return Card(
        Container(*c, id="footer-content"),
        hx_get=request_url_for(path),
        hx_trigger="every 5s",
        hx_target="#footer-content",
        hx_swap="innerHTML",
        hx_include=HTMX_INCLUDE,
    )


def DashboardTrigger(*c: Any, cls: Optional[Union[str, tuple]] = None, **kwargs: Any) -> Button:
    """Creates a styled button for the dashboard trigger.

    Args:
        *c: Positional arguments to pass to the button.
        cls (Optional[str]): Additional CSS classes for styling. Defaults to None.
        **kwargs: Additional keyword arguments for the button.

    Returns:
        Button: A styled `Button` component.
    """
    #   new_cls = f"{ButtonT.primary} uk-border-rounded uk-padding-small"
    new_cls = "uk-btn uk-btn-primary uk-border-rounded uk-padding-medium"
    if cls:
        new_cls += f" {stringify(cls)}"
    kwargs["cls"] = new_cls
    return Button(*c, submit=False, **kwargs)


def DashboardTabs(dashboard_items: dict[str, str]) -> Card:
    """Creates a dashboard tab with dynamic dashboard items.

    Args:
        dashboard_items (dict[str, str]): A dictionary of dashboard items where keys are item names
            and values are paths for navigation.

    Returns:
        Card: A styled `Card` component containing the dashboard tabs.
    """
    dash_items = [
        Li(
            DashboardTrigger(
                H3(menu),
                hx_get=request_url_for(path),
                hx_target="#page-content",
                hx_swap="innerHTML",
                hx_vals='js:{ "dark": window.matchMedia("(prefers-color-scheme: dark)").matches }',
                hx_include=HTMX_INCLUDE,
            ),
        )
        for menu, path in dashboard_items.items()
    ]
    return Card(TabContainer(*dash_items, cls="gap-4"), alt=True)


def DashboardContent(content: Any) -> Card:
    """Creates a content section within a styled card.

    Args:
        content (Any): The content to display.

    Returns:
        Card: A styled `Card` element containing the content.
    """
    return Card(
        ScrollArea(Container(content, id="page-content"), cls="h-[75vh] w-full rounded-md"),
    )


def Page(
    title: Optional[str],
    dashboard_items: dict[str, str],
    content: Any,
    footer_content: Any,
    footer_path: str,
) -> Div:
    """Generates a full-page layout with a header, dashboard items, content, and footer.

    Args:
        title (Optional[str]): The page title.
        dashboard_items (dict[str, str]): A dictionary of dashboard items.
        content (Any): The main content for the page.
        footer_content (Any): Footer content.
        footer_path (Any): Path to reload footer content from.

    Returns:
        Div: A `Div` element representing the entire page layout.
    """
    return Container(
        DashboardHeader(title),
        DashboardTabs(dashboard_items),
        DashboardContent(content),
        DashboardFooter(footer_content, path=footer_path),
        cls=("bg-background text-foreground p-4 space-y-4", ContainerT.xl),
    )
