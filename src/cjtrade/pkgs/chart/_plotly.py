from datetime import datetime
from typing import List

import plotly.graph_objects as go
from cjtrade.pkgs.chart._chart_base import KbarChartBase
from cjtrade.pkgs.chart.models.kbar_data import KbarData
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.product import Product
from plotly.subplots import make_subplots

log = get_logger("chart")

# Theme configurations moved outside the class
CHART_THEMES = {
    'nordic': {
        'plot_bgcolor': '#2e3440',
        'paper_bgcolor': '#2e3440',
        'font_color': '#eceff4',
        'grid_color': '#434c5e',
        'candlestick_up': '#bf616a',      # Red for up
        'candlestick_down': '#a3be8c',    # Green for down
        'volume_color': '#5e81ac',
        'modebar': {'bgcolor': 'rgba(0,0,0,0)', 'color': '#eceff4'},
        'config': {
            'displayModeBar': False,
            'scrollZoom': True,
            'doubleClick': 'autosize',
            'showTips': False,
            'modeBarButtonsToRemove': ['pan2d', 'select2d', 'lasso2d'],
            'displaylogo': False
        }
    },
    'gruvbox': {
        'plot_bgcolor': '#282828',        # Gruvbox dark background
        'paper_bgcolor': '#282828',       # Gruvbox dark background
        'font_color': '#ebdbb2',          # Gruvbox light foreground
        'grid_color': '#504945',          # Gruvbox gray
        'candlestick_up': '#fb4934',      # Red for up (Gruvbox bright red)
        'candlestick_down': '#b8bb26',    # Green for down (Gruvbox bright green)
        'volume_color': '#83a598',        # Gruvbox bright blue
        'modebar': {'bgcolor': 'rgba(0,0,0,0)', 'color': '#ebdbb2'},
        'config': {
            'displayModeBar': False,
            'scrollZoom': True,
            'doubleClick': 'autosize',
            'showTips': False,
            'modeBarButtonsToRemove': ['pan2d', 'select2d', 'lasso2d'],
            'displaylogo': False
        }
    },
    'light': {
        'plot_bgcolor': 'white',
        'paper_bgcolor': 'white',
        'font_color': 'black',
        'grid_color': '#e6e6e6',
        'candlestick_up': '#ef5350',      # Red for up
        'candlestick_down': '#26a69a',    # Green for down
        'volume_color': 'lightblue',
        'modebar': {'bgcolor': 'rgba(255,255,255,0.8)', 'color': 'black'},
        'config': {
            'displayModeBar': True,
            'scrollZoom': True,
            'doubleClick': 'autosize',
            'modeBarButtonsToRemove': ['pan2d', 'select2d', 'lasso2d'],
            'displaylogo': False
        }
    },
    'dark': {
        'plot_bgcolor': '#0d1117',        # GitHub dark background
        'paper_bgcolor': '#0d1117',       # GitHub dark background
        'font_color': '#f0f6fc',          # GitHub dark text
        'grid_color': '#21262d',          # GitHub dark border
        'candlestick_up': '#f85149',      # Red for up (GitHub red)
        'candlestick_down': '#56d364',    # Green for down (GitHub green)
        'volume_color': '#58a6ff',        # GitHub blue
        'modebar': {'bgcolor': 'rgba(0,0,0,0)', 'color': '#f0f6fc'},
        'config': {
            'displayModeBar': False,
            'scrollZoom': True,
            'doubleClick': 'autosize',
            'showTips': False,
            'modeBarButtonsToRemove': ['pan2d', 'select2d', 'lasso2d'],
            'displaylogo': False
        }
    }
}


class PlotlyKbarChart(KbarChartBase):
    """K-bar chart drawn with plotly: candlesticks over a volume subplot.

    Parameters
    ----------
    width : int, default 1200
        Figure width in pixels.
    height : int, default 600
        Figure height in pixels.
    auto_save : bool, default True
        Rewrite the HTML file whenever the chart changes; the page then
        polls itself for live updates.

    Warnings
    --------
    With ``auto_save=True`` the chart writes ``kbar_<symbol>_<timestamp>.html``
    in the current directory once a product is set.
    """
    def __init__(self, width: int = 1200, height: int = 600, auto_save: bool = True):
        super().__init__()
        self.width = width
        self.height = height
        self.auto_save = auto_save
        self.fig = None
        self.output_filename = None
        self.theme = "nordic"
        # indicators: list of dicts {name, values, color, mode, row, trace_index}
        self.indicators = []

    def set_theme(self, theme: str) -> None:
        """Set the colour theme and redraw if a chart exists.

        Parameters
        ----------
        theme : str
            One of ``nordic``, ``gruvbox``, ``light``, ``dark``.

        Raises
        ------
        ValueError
            If `theme` is not a known theme.

        Warnings
        --------
        The redraw rewrites the HTML file when auto-save is on.
        """
        valid_themes = list(CHART_THEMES.keys())
        if theme not in valid_themes:
            raise ValueError(f"Invalid theme '{theme}'. Valid themes: {valid_themes}")
        self.theme = theme

        if self.fig and hasattr(self, 'kbar_data') and self.kbar_data:
            self._create_chart()

    def _get_theme_config(self) -> dict:
        return CHART_THEMES.get(self.theme, CHART_THEMES['nordic'])

    def set_kbar_data(self, data: List[KbarData], product: Product) -> None:
        """Replace the bars, set the product and output filename, and redraw.

        Parameters
        ----------
        data : list of KbarData
            Bars in time order.
        product : Product
            The product; its symbol names the output file.

        Warnings
        --------
        Writes the HTML file when auto-save is on.
        """
        self.kbar_data = data
        self.product = product
        self._generate_filename()
        self._create_chart()

    def set_product(self, product: Product) -> None:
        """Set product and generate filename without needing data."""
        self.product = product
        self._generate_filename()
        # print(f"Chart will be saved to: {self.output_filename}")

    def _generate_filename(self) -> None:
        if self.product:
            from datetime import datetime
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.output_filename = f"kbar_{self.product.symbol}_{timestamp}.html"

    def append_kbar(self, kbar: KbarData) -> None:
        """Append one bar, log it at DEBUG, and update the figure.

        Parameters
        ----------
        kbar : KbarData
            The new bar.

        Warnings
        --------
        Rewrites the HTML file when auto-save is on and a filename is set.
        """
        # Initialize data list if empty
        if not hasattr(self, 'kbar_data') or self.kbar_data is None:
            self.kbar_data = []

        self.kbar_data.append(kbar)
        log.debug("o=%s h=%s l=%s c=%s v=%s", kbar.open, kbar.high,
                  kbar.low, kbar.close, kbar.volume, extra=at(kbar.timestamp))

        # Create chart if this is the first data
        if len(self.kbar_data) == 1:
            self._create_chart()
        else:
            self._update_chart_data()

        if self.auto_save and self.output_filename:
            self._auto_save()

    def _save_html_with_template(self, filename: str) -> None:
        if not self.fig:
            return

        import os
        import time
        import json
        import plotly.io as pio

        theme_config = self._get_theme_config()

        # Generate HTML div for the chart (Plotly.js loaded by template CDN)
        html_content = pio.to_html(
            self.fig,
            config=theme_config['config'],
            div_id="plotly-div",
            include_plotlyjs=False,
            full_html=False
        )

        # Read template HTML
        template_path = os.path.join(os.path.dirname(__file__), 'templates', 'chart_template.html')
        with open(template_path, 'r', encoding='utf-8') as f:
            template = f.read()

        def calculate_nav_bgcolor(paper_bg):
            if paper_bg == '#0d1117':
                return '#161b22'
            elif paper_bg == '#2e3440':
                return '#3b4252'
            elif paper_bg == '#282828':
                return '#32302f'
            elif paper_bg == 'white':
                return '#f8f9fa'
            else:
                return paper_bg

        nav_bgcolor = calculate_nav_bgcolor(theme_config['paper_bgcolor'])
        accent_color = '#58a6ff' if theme_config['paper_bgcolor'] == '#0d1117' else '#3498db'
        border_color = '#30363d' if theme_config['paper_bgcolor'] == '#0d1117' else '#34495e'

        # Stamp + embedded JSON enable live partial-update without a sidecar file.
        # The browser polls the HTML itself, extracts the new stamp and JSON,
        # and calls Plotly.react() — no file:// fetch CORS issues.
        live_stamp = str(time.time()) if self.auto_save else ''
        live_plotly_json = pio.to_json(self.fig) if self.auto_save else '{}'

        full_html = template.format(
            paper_bgcolor=theme_config['paper_bgcolor'],
            font_color=theme_config['font_color'],
            nav_bgcolor=nav_bgcolor,
            accent_color=accent_color,
            border_color=border_color,
            chart_width=self.width,
            chart_height=self.height,
            chart_content=html_content,
            theme_name=self.theme,
            live_update_enabled='true' if self.auto_save else 'false',
            live_stamp=live_stamp,
            live_plotly_json=live_plotly_json,
        )

        if not os.path.isabs(filename):
            filename = os.path.abspath(filename)

        with open(filename, 'w', encoding='utf-8') as f:
            f.write(full_html)

    def _auto_save(self) -> None:
        if self.fig and self.output_filename:
            self._save_html_with_template(self.output_filename)

    def _create_chart(self) -> None:
        if not self.kbar_data or not self.product:
            return
        theme_config = self._get_theme_config()

        self.fig = make_subplots(
            rows=2, cols=1,
            row_heights=[0.7, 0.3],
            vertical_spacing=0.15,
            subplot_titles=[f"{self.product.symbol} Kbar Chart", "Volume"],
            shared_xaxes=True
        )

        # Create continuous x-axis indices and custom timestamps for multi-day data
        x_indices, tick_vals, tick_texts = self._prepare_time_axis()

        opens = [kbar.open for kbar in self.kbar_data]
        highs = [kbar.high for kbar in self.kbar_data]
        lows = [kbar.low for kbar in self.kbar_data]
        closes = [kbar.close for kbar in self.kbar_data]
        volumes = [kbar.volume for kbar in self.kbar_data]

        candlestick = go.Candlestick(
            x=x_indices,  # Use indices instead of timestamps
            open=opens,
            high=highs,
            low=lows,
            close=closes,
            name="Price",
            increasing_line_color=theme_config['candlestick_up'],
            decreasing_line_color=theme_config['candlestick_down']
        )

        volume_bar = go.Bar(
            x=x_indices,  # Use indices instead of timestamps
            y=volumes,
            name="Volume",
            marker_color=theme_config['volume_color']
        )

        self.fig.add_trace(candlestick, row=1, col=1)
        self.fig.add_trace(volume_bar, row=2, col=1)

        # Add any registered indicators as Scatter traces (on price subplot by default)
        for ind in self.indicators:
            aligned = self._align_values(ind['values'])
            scatter = go.Scatter(
                x=x_indices,
                y=aligned,
                name=ind.get('name', 'indicator'),
                mode=ind.get('mode', 'lines'),
                line=dict(color=ind.get('color', 'orange')),
                showlegend=True
            )
            # add to the same price subplot
            self.fig.add_trace(scatter, row=ind.get('row', 1), col=1)
            # store trace index for later updates
            ind['trace_index'] = len(self.fig.data) - 1

        self.fig.update_layout(
            width=self.width,
            height=self.height,
            xaxis_rangeslider_visible=False,
            showlegend=False,
            plot_bgcolor=theme_config['plot_bgcolor'],
            paper_bgcolor=theme_config['paper_bgcolor'],
            font_color=theme_config['font_color'],
            modebar=theme_config['modebar'],
            margin=dict(l=20, r=20, t=20, b=20)
        )

        # Update axes with custom time labels
        self.fig.update_xaxes(
            gridcolor=theme_config['grid_color'],
            linecolor=theme_config['font_color'],
            rangeslider_visible=False,
            fixedrange=False,
            autorange=True,
            tickmode='array',
            tickvals=tick_vals,
            ticktext=tick_texts,
            tickangle=45,
            showgrid=True
        )

        # Price chart y-axis (row 1) - let plotly auto-scale naturally
        self.fig.update_yaxes(
            gridcolor=theme_config['grid_color'],
            linecolor=theme_config['font_color'],
            fixedrange=False,
            autorange=True,
            showgrid=True,
            row=1, col=1
        )

        # Volume chart y-axis (row 2) - start from 0, auto-scale max
        self.fig.update_yaxes(
            gridcolor=theme_config['grid_color'],
            linecolor=theme_config['font_color'],
            fixedrange=False,
            autorange=True,
            rangemode='tozero',
            showgrid=True,
            row=2, col=1
        )

        for i in range(1, 3):
            self.fig.update_xaxes(
                showline=True,
                linecolor=theme_config['font_color'],
                row=i, col=1
            )
            self.fig.update_yaxes(
                showline=True,
                linecolor=theme_config['font_color'],
                row=i, col=1
            )

        if self.auto_save and self.output_filename:
            self._auto_save()

    def _prepare_time_axis(self):
        """
        Prepare continuous x-axis indices and custom tick labels for multi-day K-bar data.
        Eliminates gaps between trading sessions while maintaining readable time labels.
        """
        if not self.kbar_data:
            return [], [], []

        x_indices = list(range(len(self.kbar_data)))
        tick_vals = []
        tick_texts = []

        # Determine appropriate tick interval based on data density
        total_bars = len(self.kbar_data)

        if total_bars <= 50:
            # For small datasets, show every few bars
            step = max(1, total_bars // 10)
        elif total_bars <= 300:
            # For single day or short periods, show hourly or half-hourly
            step = max(1, total_bars // 8)
        else:
            # For longer periods, show daily markers and some intraday
            step = max(1, total_bars // 15)

        # Group kbars by trading date
        current_date = None

        for i in range(0, total_bars, step):
            if i >= total_bars:
                break

            kbar = self.kbar_data[i]
            kbar_date = kbar.timestamp.date()

            # Check if this is start of new trading day
            if current_date != kbar_date:
                current_date = kbar_date
                # For new day, show date
                tick_vals.append(i)
                tick_texts.append(kbar_date.strftime('%m/%d'))
            else:
                # For same day, show time
                tick_vals.append(i)
                tick_texts.append(kbar.timestamp.strftime('%H:%M'))

        # Always add the last bar for completeness
        if total_bars > 1 and (total_bars - 1) not in tick_vals:
            tick_vals.append(total_bars - 1)
            last_kbar = self.kbar_data[-1]
            tick_texts.append(last_kbar.timestamp.strftime('%H:%M'))

        return x_indices, tick_vals, tick_texts

    def _align_values(self, values):
        """Align a values list to the kbar_data length by padding the left with None if shorter.
        If longer, it will be truncated to match the kbar_data length.
        """
        if not hasattr(self, 'kbar_data') or not self.kbar_data:
            return []
        n = len(self.kbar_data)
        vals = list(values) if values is not None else []
        if len(vals) >= n:
            return vals[-n:]
        # pad front with None
        pad = [None] * (n - len(vals))
        return pad + vals

    def _update_chart_data(self) -> None:
        if not self.fig:
            self._create_chart()
            return

        with self.fig.batch_update():
            x_indices, tick_vals, tick_texts = self._prepare_time_axis()

            opens = [kbar.open for kbar in self.kbar_data]
            highs = [kbar.high for kbar in self.kbar_data]
            lows = [kbar.low for kbar in self.kbar_data]
            closes = [kbar.close for kbar in self.kbar_data]
            volumes = [kbar.volume for kbar in self.kbar_data]

            self.fig.data[0].x = x_indices
            self.fig.data[0].open = opens
            self.fig.data[0].high = highs
            self.fig.data[0].low = lows
            self.fig.data[0].close = closes

            self.fig.data[1].x = x_indices
            self.fig.data[1].y = volumes

            # update indicator traces if any
            for ind in self.indicators:
                ti = ind.get('trace_index')
                # If trace index not assigned (e.g., indicator added after _create_chart), skip
                if ti is None or ti >= len(self.fig.data):
                    continue
                aligned = self._align_values(ind['values'])
                self.fig.data[ti].x = x_indices
                self.fig.data[ti].y = aligned


            # Update x-axis ticks
            self.fig.update_xaxes(
                tickmode='array',
                tickvals=tick_vals,
                ticktext=tick_texts,
                tickangle=45
            )

    def render_chart(self) -> go.Figure:
        """Return the plotly figure, building it first if needed.

        Returns
        -------
        plotly.graph_objects.Figure or None
            None if there are no bars or no product.
        """
        if not self.fig:
            self._create_chart()
        return self.fig

    def show_chart(self) -> None:
        """Write the chart's HTML file, or call ``fig.show()`` if no filename is set.

        Warnings
        --------
        Writes a file; without a filename plotly's ``show()`` may open a browser.
        """
        if not self.fig:
            self._create_chart()

        if self.output_filename:
            self._save_html_with_template(self.output_filename)
        else:
            # Fallback to old behavior if no filename set
            theme_config = self._get_theme_config()
            self.fig.show(config=theme_config['config'])

    def save_chart(self, filename: str) -> None:
        """Save the chart to `filename`.

        ``.png`` and ``.pdf`` are written as images; anything else is
        written as HTML, adding ``.html`` if missing.

        Parameters
        ----------
        filename : str
            Output path.

        Warnings
        --------
        Writes a file.
        """
        if not self.fig:
            self._create_chart()

        if filename.endswith('.png'):
            self.fig.write_image(filename)
        elif filename.endswith('.pdf'):
            self.fig.write_image(filename)
        else:
            if not filename.endswith('.html'):
                filename = f"{filename}.html"
            self._save_html_with_template(filename)
