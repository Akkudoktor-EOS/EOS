# Module taken from https://github.com/koaning/fh-altair
# MIT license
from typing import Callable, Optional, cast

from bokeh.embed import components
from bokeh.models import Plot
from bokeh.models.annotations import Title
from bokeh.plotting import figure
from bokeh.resources import INLINE
from monsterui.franken import H4, Card, Div, NotStr

# Bokeh accepts FigureOptions as constructor keywords, but its generated
# constructor signature only lists model properties. Preserve the typed result.
create_figure = cast(Callable[..., figure], figure)

# Javascript for bokeh - to be included by the page
BokehJS = [NotStr(INLINE.render_css()), NotStr(INLINE.render_js())]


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
    if header:
        # Canvas titles cannot wrap; the HTML heading remains readable on phones.
        cast(Title, plot.title).text = ""
        header = H4(header, cls="mt-2 break-words")
    script, div = components(plot)
    # Reserve the plot height before BokehJS has rendered the plot, so the page
    # layout (and scroll position) does not jump when the content is replaced.
    height = getattr(plot, "height", None)
    return Card(
        Div(NotStr(div), style=f"min-height: {height}px") if height else NotStr(div),
        NotStr(script),
        header=header,
    )
