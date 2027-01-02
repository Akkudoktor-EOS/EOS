# Module taken from https://github.com/koaning/fh-altair
# MIT license
from pathlib import Path
from typing import Callable, Optional, cast

from bokeh import __version__ as bokeh_version
from bokeh.document import Document
from bokeh.embed import components
from bokeh.models import Plot
from bokeh.models.annotations import Title
from bokeh.plotting import figure
from bokeh.settings import settings as bokeh_settings
from fasthtml.common import FT, Script
from monsterui.franken import H4, Card, Div, NotStr

from akkudoktoreos.server.dash.context import request_url_for

# Bokeh accepts FigureOptions as constructor keywords, but its generated
# constructor signature only lists model properties. Preserve the typed result.
create_figure = cast(Callable[..., figure], figure)

# BokehJS of the installed bokeh package. The plots need only the core bundle, not the ones for
# WebGL, widgets, tables and MathJax. The version in the name makes a browser that keeps the file
# load the new one after an update of bokeh.
BOKEHJS_FILENAME = f"bokeh-{bokeh_version}.min.js"
BOKEHJS_FILEPATH = Path(bokeh_settings.bokehjs_path()) / "js" / "bokeh.min.js"


class BokehJS:
    """The script element that loads BokehJS from EOSdash.

    The page headers are created once for all requests, but the URL depends on the Ingress path of
    the request. So the element is built when the page is rendered.
    """

    def __ft__(self) -> FT:
        """Build the script element for the current request."""
        return Script(src=request_url_for(f"/eosdash/bokeh/{BOKEHJS_FILENAME}"))


# BokehJS keeps each chart in the memory of the browser until its document is cleared. htmx only
# takes the elements of the chart out of the page. So release the charts that are no longer there.
# A document without a manager is a chart that BokehJS could not draw, because its page was already
# gone. A manager without a view means that BokehJS is still drawing the chart.
RELEASE_CHARTS_JS = """
(function () {
    function releaseCharts() {
        if (!window.Bokeh) return;
        for (const doc of [...Bokeh.documents]) {
            const manager = doc.views_manager;
            if (manager) {
                const views = manager.roots;
                if (!views.length || views.some(view => view.el.isConnected)) continue;
                manager.clear();
            }
            doc.clear();
            Bokeh.documents.splice(Bokeh.documents.indexOf(doc), 1);
        }
    }
    document.addEventListener('htmx:afterSwap', releaseCharts);
    document.addEventListener('htmx:historyRestore', releaseCharts);
})();
"""


def bokey_apply_theme_to_plot(plot: Plot, dark: bool) -> None:
    """Apply a dark or light theme to a Bokeh plot.

    This function modifies the appearance of a Bokeh `Plot` object in-place,
    adjusting background, border, title, axis, and grid colors based on the
    `dark` parameter.

    Args:
        plot (Plot): The Bokeh plot to style.
        dark (bool): Whether to apply the dark theme (`True`) or light theme (`False`).

    Notes:
        - This only affects the plot passed in; it does not change other plots
          in the same document.
    """
    if dark:
        plot.background_fill_color = "#1e1e1e"
        plot.border_fill_color = "#1e1e1e"
        cast(Title, plot.title).text_color = "white"
        for ax in plot.xaxis + plot.yaxis:
            ax.axis_line_color = "white"
            ax.major_tick_line_color = "white"
            ax.major_label_text_color = "white"
            ax.axis_label_text_color = "white"
        # Grid lines
        for grid in plot.renderers:
            if hasattr(grid, "grid_line_color"):
                grid.grid_line_color = "#333"
        for grid in plot.xgrid + plot.ygrid:
            grid.grid_line_color = "#333"
    else:
        plot.background_fill_color = "white"
        plot.border_fill_color = "white"
        cast(Title, plot.title).text_color = "black"
        for ax in plot.xaxis + plot.yaxis:
            ax.axis_line_color = "black"
            ax.major_tick_line_color = "black"
            ax.major_label_text_color = "black"
            ax.axis_label_text_color = "black"
        # Grid lines
        for grid in plot.renderers:
            if hasattr(grid, "grid_line_color"):
                grid.grid_line_color = "#ddd"
        for grid in plot.xgrid + plot.ygrid:
            grid.grid_line_color = "#ddd"


def Bokeh(plot: Plot, header: Optional[str] = None) -> Card:
    """Convert a Bokeh plot to a FastHTML FT component."""
    # BokehJS would add an empty element for messages about a Bokeh server to the page for each
    # plot, and never remove it. EOSdash has no Bokeh server.
    document = Document()
    document.config.notifications = None
    document.add_root(plot)
    script, div = components(plot)
    if header:
        header = H4(header, cls="mt-2")
    # Reserve the plot height before BokehJS has rendered the plot, so the page
    # layout (and scroll position) does not jump when the content is replaced.
    height = getattr(plot, "height", None)
    return Card(
        Div(NotStr(div), style=f"min-height: {height}px") if height else NotStr(div),
        # htmx saves a page with its drawn plot for **Back** and **Forward**, and runs the scripts
        # again when it brings the page back. So remove the saved plot before BokehJS draws it.
        Script(
            "document.currentScript.parentElement.querySelectorAll('[data-root-id]')"
            ".forEach(root => root.replaceChildren());"
        ),
        NotStr(script),
        header=header,
    )
