"""SVG charts for the writeup page: one data file, two layouts, no script.

`data/charts.json` holds every plotted value with the source line it comes from. This module draws
each chart twice, once for the wide column and once for a narrow screen, and writes the standalone
file the Markdown needs. The build in `build_demo.py` writes those files.
"""

from __future__ import annotations

import html
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHARTS_JSON = HERE / "data" / "charts.json"

# The series colours of the page, light and dark. `space.css` holds the same values; a test compares them.
SERIES_COLOURS = {
    "1": ("#257de0", "#338ced"),
    "2": ("#f47230", "#e76624"),
    "3": ("#00b894", "#00a888"),
    "n": ("#767676", "#8a8a86"),
}
INK_COLOURS = ("#191919", "#e9e9e5")
SURFACE_COLOURS = ("#ffffff", "#131313")
RULE_COLOURS = ("#d8d8d4", "#3a3a38")
MUTED_COLOURS = ("#565656", "#a5a5a0")
FONT_STACK = "system-ui, -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif"

# The final guard and the entry are blue, the untrained base and every other arm are gray,
# mmBERT-small is orange and Julia-1 is aqua, in every chart.
SERIES_ROLE = {"final": "1", "entry": "1", "seed-44": "1", "mmbert": "2", "julia": "3"}

# The column the page offers a figure: `body` is 60rem wide with 1rem of padding on each side, and
# `space.css` lets a figure use all of it while the text keeps its 42rem measure. At the default
# root size that column is 928 px, so the wide drawing is designed at that width and renders one
# unit to one pixel; a 390 px window gets the 360 px drawing instead.
WIDE_COLUMN = 928

LAYOUTS = {
    "wide": {"width": WIDE_COLUMN, "pad": 16, "gutter": 150, "row_gap": 10},
    "narrow": {"width": 360, "pad": 12, "gutter": 104, "row_gap": 10},
}
PANEL_GAP = 16
BAR_HEIGHT = 12
BAR_GAP = 5
TITLE_SIZE = 14
LABEL_SIZE = 12
NOTE_SIZE = 11
# The room a label keeps from a dot: its radius plus the surface ring, and then 7 px of air.
DOT_CLEAR = 13.5
# The air a value label keeps from a bar, a dot, a whisker, an axis or a grid rule, on every side.
# It is measured from the ink of the number, not from the room a descender would take.
VALUE_AIR = 4
# The height of a digit above its baseline, as a share of the font size.
CAP_HEIGHT = 0.72


class ChartError(SystemExit):
    """The chart data and the drawing disagree, so the build stops."""


def series_role(name):
    return SERIES_ROLE.get(name, "n")


def text_width(text, size):
    """The room a text needs, at 0.6 x the font size per character."""
    return 0.6 * size * len(text)


def number(value):
    """The plotted number of a value: its text without the thousands commas."""
    return float(value["text"].replace(",", ""))


def label_text(value):
    """The text drawn on the chart: the value verbatim, plus its unit."""
    unit = value.get("unit")
    return f"{value['text']} {unit}" if unit else value["text"]


def milliseconds(value):
    """A latency value in milliseconds; a target given in seconds is scaled, nothing else is."""
    amount = number(value)
    return amount * 1000 if value.get("unit") == "s" else amount


def ticks_text(number_value):
    return f"{number_value:,}"


def _along(marks, x):
    """The y of the line at one x, so a label can clear the segment as well as the dot."""
    for first, second in zip(marks, marks[1:], strict=False):
        if first["x"] <= x <= second["x"]:
            share = (x - first["x"]) / (second["x"] - first["x"])
            return first["y"] + share * (second["y"] - first["y"])
    return marks[0]["y"] if x < marks[0]["x"] else marks[-1]["y"]


# --- the data file ---------------------------------------------------------------------------


def load(path=CHARTS_JSON):
    return json.loads(Path(path).read_text(encoding="utf-8"))


_SPECS = []


def specs():
    """Every chart of the data file, in figure order, loaded once."""
    if not _SPECS:
        _SPECS.extend(load()["charts"])
    return _SPECS


def spec(chart_id):
    for entry in specs():
        if entry["id"] == chart_id:
            return entry
    raise ChartError(f"charts.json holds no chart {chart_id!r}")


def find(chart, row, series, kind, panel=None):
    """The one value a mark draws: its row, its series and its kind."""
    for value in chart["values"]:
        matches = value["row"] == row and value["series"] == series and value["kind"] == kind
        if matches and (panel is None or value.get("panel") in (None, panel)):
            return value
    raise ChartError(f"chart {chart['id']!r}: no value for {row}/{series}/{kind}/{panel}")


def ticktip(name, value):
    return f"<title>{html.escape(f'{name}: {label_text(value)}')}</title>"


# --- the drawing surface ---------------------------------------------------------------------


def _n(amount):
    return f"{amount:.1f}"


def _overlap(first, second):
    return not (first[2] <= second[0] or second[2] <= first[0] or first[3] <= second[1] or second[3] <= first[1])


def wrap(text, max_width, size, factor=0.6):
    """The words of one label, split into lines that fit `max_width`, with no one-word last line."""
    lines = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and len(candidate) * size * factor > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    lines.append(current)
    lines = [line for line in lines if line] or [""]
    if len(lines) > 1 and len(lines[-1].split()) == 1 and len(lines[-2].split()) > 1:
        head, word = lines[-2].rsplit(" ", 1)
        if len(f"{word} {lines[-1]}") * size * factor <= max_width:
            lines[-2:] = [head, f"{word} {lines[-1]}"]
    return lines


class Canvas:
    """The marks of one chart, and a box for every text it draws.

    A text is placed only where it fits inside the drawing and touches no other text, so a label
    is never clipped and no two labels collide. A value label that fits nowhere is dropped: the
    table in the writeup keeps the number. Grid lines are collected apart from the marks, so the
    drawing can put the rules behind the bars and dots, and a value label keeps clear of them too.
    """

    def __init__(self, width):
        self.width = width
        self.parts = []
        self.grid = []
        self.boxes = []
        self.marks = []
        self.rules = []
        self.values = []
        self.dropped = []
        self.panel = ""

    def add(self, markup):
        self.parts.append(markup)

    def mark(self, kind, left, top, right, bottom):
        """Remember a drawn mark, so a test can prove no label sits on top of one."""
        self.marks.append((kind, (left, top, right, bottom), self.panel))

    def free(self, box, avoid_marks=False, room=None, avoid_rules=True):
        """Whether a text box is inside the drawing, clear of every other text, and of the marks.

        `room` is the room the ink of a value label needs, its air included; the marks and the grid
        rules must stay out of it, so the label reads as a label and not as part of the drawing.
        """
        room = box if room is None else room
        if box[0] < 2 or box[2] > self.width - 2 or box[1] < 2 or room[0] < 2 or room[2] > self.width - 2:
            return False
        if any(_overlap(box, other) for other in self.boxes):
            return False
        if not avoid_marks:
            return True
        if any(_overlap(room, mark[1]) for mark in self.marks):
            return False
        return not (avoid_rules and any(_overlap(room, rule) for rule in self.rules))

    def value(self, box, body):
        """Remember a value label, and mask the surface under it.

        The mask is a rectangle in the surface colour behind the number, so a grid rule or a
        connector never shows through a value the reader is looking up.
        """
        if box:
            self.values.append((body, box))
            baseline = box[3] - 0.2 * LABEL_SIZE
            self.parts.insert(
                len(self.parts) - 1,
                f'<rect class="chart-surface" x="{_n(box[0] - 2)}"'
                f' y="{_n(baseline - CAP_HEIGHT * LABEL_SIZE - 1)}"'
                f' width="{_n(box[2] - box[0] + 4)}" height="{_n(CAP_HEIGHT * LABEL_SIZE + 2)}"/>',
            )
        return box

    def text(
        self,
        x,
        baseline,
        body,
        cls,
        size,
        anchor="start",
        drops=(0,),
        strict=True,
        avoid_marks=False,
        air=0,
        avoid_rules=True,
    ):
        width = text_width(body, size)
        left = x - width / 2 if anchor == "middle" else x - width if anchor == "end" else x
        for drop in drops:
            base = baseline + drop
            box = (left, base - 0.8 * size, left + width, base + 0.2 * size)
            # A value label asks for its air around the ink of the number: the digits stand on the
            # baseline and reach CAP_HEIGHT above it, so the descender room is not part of the ask.
            room = None
            if air:
                room = (left - air, base - CAP_HEIGHT * size - air, left + width + air, base + air)
            if not self.free(box, avoid_marks, room, avoid_rules):
                continue
            self.boxes.append(box)
            self.parts.append(
                f'<text class="{cls}" x="{_n(x)}" y="{_n(baseline + drop)}" text-anchor="{anchor}">'
                f"{html.escape(body)}</text>"
            )
            return box
        if strict:
            raise ChartError(f"no room for the label {body!r}")
        self.dropped.append(body)
        return None


def bar_path(start, end, centre, height):
    """A bar with a rounded data end and a square baseline end."""
    radius = min(4.0, height / 2, abs(end - start))
    low, high = (start, end) if end >= start else (end, start)
    top = centre - height / 2
    bottom = centre + height / 2
    return (
        f"M{_n(low)} {_n(top)} H{_n(high - radius)} A{_n(radius)} {_n(radius)} 0 0 1 {_n(high)} {_n(top + radius)}"
        f" V{_n(bottom - radius)} A{_n(radius)} {_n(radius)} 0 0 1 {_n(high - radius)} {_n(bottom)}"
        f" H{_n(low)} Z"
    )


def bar(canvas, start, end, centre, cls, tooltip, height=BAR_HEIGHT):
    canvas.add(f'<path class="{cls}" d="{bar_path(start, end, centre, height)}">{tooltip}</path>')
    canvas.mark("bar", min(start, end), centre - height / 2, max(start, end), centre + height / 2)


def grid_line(canvas, x1, y1, x2, y2):
    """A rule of the grid: kept apart, so every mark is drawn on top of it, and remembered as a
    box a value label keeps clear of."""
    canvas.grid.append(f'<line class="chart-grid" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}"/>')
    canvas.rules.append((min(x1, x2) - 0.5, min(y1, y2) - 0.5, max(x1, x2) + 0.5, max(y1, y2) + 0.5))


def ink_line(canvas, x1, y1, x2, y2, width=1.5):
    canvas.add(
        f'<line class="chart-ink" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}" stroke-width="{width}"/>'
    )


def axis_line(canvas, x1, y1, x2, y2):
    """The axis a panel stands on: a grid rule, remembered as a mark the labels must clear."""
    grid_line(canvas, x1, y1, x2, y2)
    canvas.mark("axis", min(x1, x2) - 0.5, min(y1, y2), max(x1, x2) + 0.5, max(y1, y2))


def series_line(canvas, x1, y1, x2, y2, role, width=2):
    """A connector between two marks of one series; labels keep clear of it."""
    canvas.add(
        f'<line class="chart-l{role}" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}" stroke-width="{width}"/>'
    )
    canvas.mark("connector", min(x1, x2), min(y1, y2) - width / 2, max(x1, x2), max(y1, y2) + width / 2)


def dot(canvas, x, y, role, tooltip, hollow=False):
    """A dot with a ring in the surface colour, or a hollow dot ringed in its series colour."""
    canvas.mark("dot", x - 6.5, y - 6.5, x + 6.5, y + 6.5)
    if hollow:
        canvas.add(
            f'<circle class="chart-surface chart-l{role}" cx="{_n(x)}" cy="{_n(y)}" r="4.5"'
            f' stroke-width="2">{tooltip}</circle>'
        )
        return
    canvas.add(f'<circle class="chart-surface" cx="{_n(x)}" cy="{_n(y)}" r="6.5"/>')
    canvas.add(f'<circle class="chart-c{role}" cx="{_n(x)}" cy="{_n(y)}" r="4.5">{tooltip}</circle>')


def whisker(canvas, x1, x2, centre, cap=4):
    """An interval: a 1.5 px line in the ink colour with small caps."""
    ink_line(canvas, x1, centre, x2, centre)
    for x in (x1, x2):
        ink_line(canvas, x, centre - cap, x, centre + cap)
    canvas.mark("whisker", min(x1, x2), centre - cap, max(x1, x2), centre + cap)


def value_text(canvas, x, baseline, body, anchor="start", drops=(0, -13, 13)):
    """A value label: it keeps VALUE_AIR clear of every mark, and clear of every grid rule.

    The label is a number the reader looks up, so it never sits on a bar, a dot, a whisker, an axis
    or another label. Where a panel leaves no place clear of the rules, the label keeps its air from
    the marks, and the mask under it cuts the rule it crosses.
    """
    box = canvas.text(
        x, baseline, body, "chart-value", LABEL_SIZE, anchor, drops, strict=False, avoid_marks=True, air=VALUE_AIR
    )
    if box is None:
        # The panel has no place left that clears the rules, so this label takes the nearest place
        # that clears the marks, and its mask cuts the rule it crosses.
        box = canvas.text(
            x,
            baseline,
            body,
            "chart-value",
            LABEL_SIZE,
            anchor,
            drops,
            strict=False,
            avoid_marks=True,
            air=VALUE_AIR,
            avoid_rules=False,
        )
    return canvas.value(box, body)


def value_label(canvas, x, baseline, value, anchor="start", drops=(0, -13, 13)):
    return value_text(canvas, x, baseline, label_text(value), anchor, drops)


# --- panels ----------------------------------------------------------------------------------


def header_height(panel, width):
    """The room a panel's title and its subtitle take, so a pair of panels can share one plot top."""
    height = 0
    if panel.get("title"):
        height += 16 * len(wrap(panel["title"], width - 8, LABEL_SIZE, 0.62))
    if panel.get("subtitle"):
        height += 14 * len(wrap(panel["subtitle"], width - 8, NOTE_SIZE, 0.62))
    return height


def panel_title(canvas, panel, y, x0, width, head=None):
    """The title and the subtitle of a panel; `head` is the room the whole pair of panels agreed on."""
    top = y
    if panel.get("title"):
        for line in wrap(panel["title"], width - 8, LABEL_SIZE, 0.62):
            canvas.text(x0, y + LABEL_SIZE, line, "chart-value", LABEL_SIZE)
            y += 16
    if panel.get("subtitle"):
        for line in wrap(panel["subtitle"], width - 8, NOTE_SIZE, 0.62):
            canvas.text(x0, y + NOTE_SIZE, line, "chart-note", NOTE_SIZE)
            y += 14
    return max(y, top + head) if head is not None else y


def axis_label(canvas, centre, baseline, text, max_width, max_lines=1, cls="chart-sub", size=LABEL_SIZE):
    """One axis label, centred on its panel. Returns the height it used.

    A label is one line wide, or `max_lines` at most: a label that needs more is a data problem
    the build stops on, because three short lines are harder to read than one long one.
    """
    lines = wrap(text, max_width, size, 0.62)
    if len(lines) > max_lines:
        raise ChartError(f"axis label {text!r} needs {len(lines)} lines, {max_lines} allowed")
    for index, line in enumerate(lines):
        canvas.text(centre, baseline + index * 14, line, cls, size, "middle")
    return len(lines) * 14


def legend_block(canvas, panel, y, x0, width):
    """Swatches and labels of a panel, then its one-line note."""
    for item in panel.get("legend") or []:
        role = series_role(item.get("series", "neutral"))
        mark = item.get("mark")
        if mark == "hollow":
            canvas.add(
                f'<circle class="chart-surface chart-l{role}" cx="{_n(x0 + 7)}" cy="{_n(y - 4)}" r="4.5"'
                f' stroke-width="2"/>'
            )
        elif mark == "filled":
            canvas.add(f'<circle class="chart-c{role}" cx="{_n(x0 + 7)}" cy="{_n(y - 4)}" r="4.5"/>')
        elif mark == "line":
            canvas.add(
                f'<line class="chart-ink" x1="{_n(x0)}" y1="{_n(y - 4)}" x2="{_n(x0 + 14)}"'
                f' y2="{_n(y - 4)}" stroke-width="2"/>'
            )
        else:
            canvas.add(f'<rect class="chart-c{role}" x="{_n(x0)}" y="{_n(y - 10)}" width="11" height="11"/>')
        canvas.text(x0 + 22 if mark == "line" else x0 + 18, y, item["label"], "chart-legend", LABEL_SIZE)
        y += 16
    if panel.get("legend_note"):
        for line in wrap(panel["legend_note"], width - 8, NOTE_SIZE, 0.62):
            canvas.text(x0, y + NOTE_SIZE - 2, line, "chart-note", NOTE_SIZE)
            y += 14
    return y + 6


def panel_line(canvas, panel, chart, y, config, region):
    x0, width = region
    geometry = panel["geometry"]
    points = panel["points"]
    left = x0 + 34
    right = x0 + width - 16
    rows = [number(point["x"]) for point in points]
    low_x = min(rows)
    high_x = max(rows)
    span = math.log10(high_x) - math.log10(low_x)

    canvas.text(x0, y + LABEL_SIZE, panel["y_label"], "chart-sub", LABEL_SIZE)
    y += 18
    plot_top = y + 6
    plot_bottom = plot_top + (168 if config["width"] > 500 else 196)

    def across(value):
        return left + (math.log10(value) - math.log10(low_x)) / span * (right - left)

    def down(value):
        share = (value - geometry["y_min"]) / (geometry["y_max"] - geometry["y_min"])
        return plot_bottom - share * (plot_bottom - plot_top)

    for tick in geometry["y_ticks"]:
        grid_line(canvas, left, down(tick), right, down(tick))
        canvas.text(left - 6, down(tick) + 4, ticks_text(tick), "chart-sub", LABEL_SIZE, "end")
    axis_line(canvas, left, plot_bottom, right, plot_bottom)
    for tick in panel["x_ticks"]:
        grid_line(canvas, across(tick), plot_bottom, across(tick), plot_bottom + 4)
        canvas.text(across(tick), plot_bottom + 18, ticks_text(tick), "chart-sub", LABEL_SIZE, "middle")
    used = axis_label(
        canvas,
        x0 + width / 2,
        plot_bottom + 36,
        panel["x_label"],
        width - 8,
        2 if config["width"] <= 500 else 1,
    )

    marks = []
    for point in points:
        value = find(chart, point["row"], "final", "value")
        marks.append(
            {
                "row": point["row"],
                "name": f"{ticks_text(number(point['x']))} rows",
                "value": value,
                "x": across(number(point["x"])),
                "y": down(number(value)),
            }
        )
    canvas.add(
        '<polyline class="chart-l1" fill="none" stroke-width="2" stroke-linejoin="round" points="'
        + " ".join(f"{_n(mark['x'])},{_n(mark['y'])}" for mark in marks)
        + '"/>'
    )
    for mark in marks:
        dot(canvas, mark["x"], mark["y"], "1", ticktip(mark["name"], mark["value"]))
    for mark in marks:
        # The label clears the line as well as the dot: the line is steeper than the label is wide.
        body = label_text(mark["value"])
        half = text_width(body, LABEL_SIZE) / 2
        highest = min(mark["y"], _along(marks, mark["x"] - half), _along(marks, mark["x"] + half))
        value_text(canvas, mark["x"], highest - 13, body, "middle", (0, -13, -26))
    note = panel.get("note")
    if note:
        mark = next(item for item in marks if item["row"] == note["row"])
        canvas.text(
            mark["x"], mark["y"] + 20, note["text"], "chart-note", NOTE_SIZE, "end", strict=False, avoid_marks=True
        )
    return plot_bottom + 36 + used + 12


def panel_bar_rows(canvas, panel, chart, y, config, region):
    x0, width = region
    geometry = panel["geometry"]
    rows = panel["rows"]
    # A panel of a side-by-side pair keeps a narrow row-label column and a slim right margin, so the
    # two bar areas together use the whole width of the drawing.
    narrow = config["width"] <= 500
    gutter = 104 if panel.get("side") else min(config["gutter"], width // 3)
    left = x0 + gutter
    # A whisker can reach the end of the axis, so its value label needs the room of a wider margin.
    margin = 24 if panel.get("side") else (52 if any(row.get("whisker") for row in rows) else 46)
    right = x0 + width - margin
    span = geometry["x_max"] - geometry["x_min"]

    y = panel_title(canvas, panel, y, x0, width, panel.get("head")) + 4
    plot_top = y

    def across(value):
        return left + (value - geometry["x_min"]) / span * (right - left)

    for row in rows:
        series = row["series"]
        block = len(series) * BAR_HEIGHT + (len(series) - 1) * BAR_GAP
        lines = wrap(row["label"], gutter - 14, LABEL_SIZE)
        band = max(block, len(lines) * 14)
        centre = y + band / 2
        for index, line in enumerate(lines):
            canvas.text(
                left - 10, centre + 4 - (len(lines) - 1) * 7 + index * 14, line, "chart-value", LABEL_SIZE, "end"
            )
        for index, name in enumerate(series):
            value = find(chart, row["key"], name, "value", panel.get("index"))
            role = series_role(name)
            bar_centre = centre + (index - (len(series) - 1) / 2) * (BAR_HEIGHT + BAR_GAP)
            bar(canvas, left, across(number(value)), bar_centre, f"chart-c{role}", ticktip(row["label"], value))
            tip = across(number(value))
            if row.get("whisker"):
                low = find(chart, row["key"], series[0], "ci_low", panel.get("index"))
                high = find(chart, row["key"], series[0], "ci_high", panel.get("index"))
                whisker(canvas, across(number(low)), across(number(high)), bar_centre)
                # The label starts past the whisker, never between the bar tip and the whisker end.
                tip = max(tip, across(number(high)))
            value_label(canvas, tip + 6, bar_centre + 4, value, "start", (0, -13))
        y += band + config["row_gap"]

    plot_bottom = y - config["row_gap"] + 4
    for tick in geometry["x_ticks"]:
        grid_line(canvas, across(tick), plot_top - 2, across(tick), plot_bottom)
        canvas.text(across(tick), plot_bottom + 18, ticks_text(tick), "chart-sub", LABEL_SIZE, "middle")
    axis_line(canvas, left, plot_top - 2, left, plot_bottom)
    used = axis_label(canvas, x0 + width / 2, plot_bottom + 36, panel["x_label"], width - 8, 2 if narrow else 1)
    y = plot_bottom + 36 + used + 12
    if panel.get("legend") or panel.get("legend_note"):
        y = legend_block(canvas, panel, y + 8, x0, width)
    return y + 8


def seed_number(seed):
    """The small number under a seed dot: the seed id at the end of its series name."""
    return seed["series"].rsplit("-", 1)[-1]


def dot_caption(canvas, x, dot_y, body):
    """A value label beside a dot: above it first, then below, then one step to a side.

    The label stays as close to its dot as the air allows: the places are tried in that order, so a
    label moves out only when the room above and below it belongs to a line or another mark.
    """
    places = [(0, -12), (0, 21), (-30, -12), (30, -12), (0, -26), (0, 34), (-30, 21), (30, 21)]
    for shift, baseline in places:
        box = canvas.text(
            x + shift,
            dot_y + baseline,
            body,
            "chart-value",
            LABEL_SIZE,
            "middle",
            (0,),
            strict=False,
            avoid_marks=True,
            air=VALUE_AIR,
        )
        if box:
            canvas.value(box, body)
            return True
    return False


def panel_dot_groups(canvas, panel, chart, y, config, region):
    x0, width = region
    geometry = panel["geometry"]
    groups = panel["groups"]
    seeds = panel["seeds"]
    narrow = config["width"] <= 500
    left = x0 + 34
    right = x0 + width - 14
    step = (right - left) / len(groups)
    # The three seeds of a group stand side by side, wide enough apart for their labels.
    offsets = (-48, 0, 48) if width > 500 else (-40, 0, 40)
    labelled = panel.get("label_groups") or []

    canvas.text(x0, y + LABEL_SIZE, panel["y_label"], "chart-sub", LABEL_SIZE)
    y += 18
    plot_top = y + 6
    plot_bottom = plot_top + (240 if not narrow else 250)

    def down(value):
        share = (value - geometry["y_min"]) / (geometry["y_max"] - geometry["y_min"])
        return plot_bottom - share * (plot_bottom - plot_top)

    for tick in geometry["y_ticks"]:
        grid_line(canvas, left, down(tick), right, down(tick))
        canvas.text(left - 6, down(tick) + 4, ticks_text(tick), "chart-sub", LABEL_SIZE, "end")
    axis_line(canvas, left, plot_bottom, right, plot_bottom)

    used = 0
    for group_index, group in enumerate(groups):
        centre_x = left + step * (group_index + 0.5)
        mean = find(chart, group["key"], panel["mean"]["series"], "mean")
        mean_y = down(number(mean))
        span_x = min(step / 2 - 4, abs(offsets[-1]) + 14)
        tip = f"{panel['mean']['label']} {group['label']}: {mean['text']}"
        # The mean runs behind the dots, so the surface ring of a dot breaks it where the two cross.
        canvas.add(
            f'<line class="chart-ink" x1="{_n(centre_x - span_x)}" y1="{_n(mean_y)}"'
            f' x2="{_n(centre_x + span_x)}" y2="{_n(mean_y)}" stroke-width="2">'
            f"<title>{html.escape(tip)}</title></line>"
        )
        canvas.mark("mean", centre_x - span_x, mean_y - 1, centre_x + span_x, mean_y + 1)
        for seed_index, seed in enumerate(seeds):
            value = find(chart, group["key"], seed["series"], "value")
            dot_x = centre_x + offsets[seed_index]
            if group["key"] == panel.get("whisker_group"):
                low = find(chart, group["key"], seed["series"], "ci_low")
                high = find(chart, group["key"], seed["series"], "ci_high")
                ink_line(canvas, dot_x, down(number(low)), dot_x, down(number(high)))
                for cap_y in (down(number(low)), down(number(high))):
                    ink_line(canvas, dot_x - 4, cap_y, dot_x + 4, cap_y)
                canvas.mark("whisker", dot_x - 4, down(number(high)), dot_x + 4, down(number(low)))
        for seed_index, seed in enumerate(seeds):
            value = find(chart, group["key"], seed["series"], "value")
            dot_x = centre_x + offsets[seed_index]
            dot_y = down(number(value))
            dot(canvas, dot_x, dot_y, series_role(seed["series"]), ticktip(seed["label"], value))
            if group["key"] == panel.get("whisker_group"):
                value_text(
                    canvas,
                    dot_x,
                    down(number(find(chart, group["key"], seed["series"], "ci_high"))) - 8,
                    label_text(value),
                    "middle",
                    (0, -13, -26),
                )
            elif group["key"] in labelled:
                dot_caption(canvas, dot_x, dot_y, label_text(value))
        for seed_index, seed in enumerate(seeds):
            canvas.text(
                centre_x + offsets[seed_index],
                plot_bottom + 13,
                seed_number(seed),
                "chart-note",
                NOTE_SIZE,
                "middle",
            )
        canvas.text(centre_x, plot_bottom + 30, group["label"], "chart-sub", LABEL_SIZE, "middle")
        mean_line = f"mean {mean['text']}"
        if group["key"] == panel.get("note_group"):
            spread = find(chart, group["key"], panel["mean"]["series"], "spread")
            mean_line = f"{mean_line} (spread {spread['text']})"
        lines = wrap(mean_line, step - 6, NOTE_SIZE)
        used = max(used, len(lines))
        for index, line in enumerate(lines):
            canvas.text(centre_x, plot_bottom + 48 + index * 13, line, "chart-note", NOTE_SIZE, "middle")
    y = plot_bottom + 48 + 13 * (used - 1) + 8
    if panel.get("legend") or panel.get("legend_note"):
        y = legend_block(canvas, panel, y + 14, x0, width)
    return y + 8


def combined_label(low, high):
    """One label for a pair of dots: the 50th and the 95th percentile, then one unit."""
    body = f"{low['text']} / {high['text']}"
    unit = high.get("unit")
    return f"{body} {unit}" if unit else body


def panel_dumbbell(canvas, panel, chart, y, config, region):
    x0, width = region
    geometry = panel["geometry"]
    rows = panel["rows"]
    narrow = config["width"] <= 500
    gutter = min(config["gutter"], width // 3)
    left = x0 + gutter + 6
    right = x0 + width - 30
    span = geometry["x_max"] - geometry["x_min"]
    row_height = 60 if narrow else 56

    y = panel_title(canvas, panel, y, x0, width, panel.get("head")) + 4
    plot_top = y + 26
    y = plot_top

    def across(value):
        return left + (value - geometry["x_min"]) / span * (right - left)

    def places():
        """The centre of every row, and the heading line of every group, in drawing order."""
        centres = []
        heads = []
        cursor = plot_top
        previous = None
        for row in rows:
            if row.get("group") and row["group"] != previous:
                heads.append((row["group"], cursor + NOTE_SIZE))
                cursor += 14
            previous = row.get("group")
            centres.append(cursor + row_height / 2 - 4)
            cursor += row_height
        return centres, heads

    centres, heads = places()
    target = panel.get("target")
    target_x = across(milliseconds(target)) if target else None
    if target:
        # The target belongs to the rows that ask for it, so it stops at the last of those, and its
        # own label sits in the strip above the plot, clear of the labels of the first row.
        aimed = [centres[index] for index, row in enumerate(rows) if row.get("target", True)]
        bottom = max(aimed) + 10 if aimed else plot_top - 6
        ink_line(canvas, target_x, plot_top, target_x, bottom)
        canvas.mark("target", target_x - 1, plot_top, target_x + 1, bottom)
        canvas.text(target_x, plot_top - 8, target["label"], "chart-value", LABEL_SIZE, "middle")

    def note_value(dot_x, baseline, body, drops):
        """A value beside its dot: inside the plot, off the marks and the rules, and never across
        the target."""
        wide = text_width(body, LABEL_SIZE)
        for anchor, x in (("middle", dot_x), ("start", dot_x + DOT_CLEAR), ("end", dot_x - DOT_CLEAR)):
            edge = x - wide / 2 if anchor == "middle" else (x if anchor == "start" else x - wide)
            if edge < left + 1:
                continue
            if target_x is not None and edge < target_x < edge + wide:
                continue
            if value_text(canvas, x, baseline, body, anchor, drops):
                return

    def combined(high_x, baseline, body, aimed):
        """One label for a pair of dots, right of the 95th percentile dot.

        On a narrow screen the target line sits so close to the small encoders that a label right
        of the dot would cross it, so the label starts just right of the target line instead.
        """
        wide = text_width(body, LABEL_SIZE)
        line_x = target_x if aimed else None
        starts = [high_x + DOT_CLEAR]
        if line_x is not None:
            starts.append(line_x + 6)
        for x in starts:
            if x < left + 1:
                continue
            if line_x is not None and x < line_x < x + wide:
                continue
            if value_text(canvas, x, baseline, body, "start", (0,)):
                return

    for heading, heading_y in heads:
        canvas.text(x0, heading_y, heading, "chart-note", NOTE_SIZE)

    for index, row in enumerate(rows):
        centre = centres[index]
        role = series_role(row.get("series", "entry"))
        low = find(chart, row["key"], row.get("series", "entry"), "p50", panel.get("index"))
        high = find(chart, row["key"], row.get("series", "entry"), "p95", panel.get("index"))
        low_x, high_x = across(milliseconds(low)), across(milliseconds(high))
        series_line(canvas, low_x, centre, high_x, centre, role, 2)
        dot(canvas, low_x, centre, role, ticktip(f"{row['label']} p50", low))
        dot(canvas, high_x, centre, role, ticktip(f"{row['label']} p95", high), hollow=True)
        lines = wrap(row["label"], gutter - 16, LABEL_SIZE)
        for line_index, line in enumerate(lines):
            canvas.text(
                left - 10,
                centre + 4 - (len(lines) - 1) * 7 + line_index * 14,
                line,
                "chart-value",
                LABEL_SIZE,
                "end",
            )
        if row.get("combined"):
            combined(high_x, centre + 4, combined_label(low, high), row.get("target", True))
        else:
            note_value(low_x, centre - 12, label_text(low), (0, -13, -26))
            note_value(high_x, centre + 18, label_text(high), (0, 13, 26))

    plot_bottom = plot_top + 14 * len(heads) + row_height * len(rows) - 8
    for tick in geometry["x_ticks"]:
        grid_line(canvas, across(tick), plot_top - 4, across(tick), plot_bottom)
        canvas.text(across(tick), plot_bottom + 18, ticks_text(tick), "chart-sub", LABEL_SIZE, "middle")
    axis_line(canvas, left, plot_top - 4, left, plot_bottom)
    used = axis_label(canvas, x0 + width / 2, plot_bottom + 36, panel["x_label"], width - 8, 2 if narrow else 1)
    y = plot_bottom + 36 + used + 12
    if panel.get("legend") or panel.get("legend_note"):
        y = legend_block(canvas, panel, y + 4, x0, width)
    return y + 8


def panel_model_rows(canvas, panel, chart, y, config, region):
    x0, width = region
    geometry = panel["geometry"]
    rows = panel["rows"]
    names = [entry["name"] for entry in panel["series"]]
    narrow = config["width"] <= 500
    gutter = min(config["gutter"], width // 3)
    left = x0 + gutter
    right = x0 + width - 56
    span = geometry["x_max"] - geometry["x_min"]
    # The three models of one set sit one sub-row each, and the sets keep a wider gap than that
    # step, so a reader sees where one set ends and the next begins.
    sub_step = 20
    set_gap = sub_step + 12
    sub_rows = {"entry": -sub_step, "mmbert": 0, "julia": sub_step}
    row_height = 2 * sub_step + set_gap

    y = panel_title(canvas, panel, y, x0, width, panel.get("head")) + 4
    plot_top = y

    def across(value):
        return left + (value - geometry["x_min"]) / span * (right - left)

    for row in rows:
        centre = y + row_height / 2
        lines = wrap(row["label"], gutter - 14, LABEL_SIZE)
        for index, line in enumerate(lines):
            canvas.text(
                left - 10, centre + 4 - (len(lines) - 1) * 7 + index * 14, line, "chart-value", LABEL_SIZE, "end"
            )
        for name in names:
            role = series_role(name)
            line_y = centre + sub_rows[name]
            if name == "entry":
                value = find(chart, row["key"], name, "value", panel.get("index"))
                dot_x = across(number(value))
                dot(canvas, dot_x, line_y, role, ticktip(row["label"], value))
                value_label(canvas, dot_x + DOT_CLEAR, line_y + 4, value, "start", (0, -13, -26))
                continue
            voted = find(chart, row["key"], name, "ml", panel.get("index"))
            cheapest = find(chart, row["key"], name, "lec", panel.get("index"))
            voted_x, cheap_x = across(number(voted)), across(number(cheapest))
            series_line(canvas, voted_x, line_y, cheap_x, line_y, role, 2)
            dot(canvas, voted_x, line_y, role, ticktip(f"{name} most likely", voted), hollow=True)
            dot(canvas, cheap_x, line_y, role, ticktip(f"{name} lowest expected cost", cheapest))
            # One label per encoder, left of the filled dot; right of the hollow dot when the left
            # side would reach into the row labels or onto another mark. The label keeps its air,
            # so it steps one line up or down before it steps further out.
            body = label_text(cheapest)
            wide = text_width(body, LABEL_SIZE)
            for offset in (DOT_CLEAR, DOT_CLEAR + 13):
                placed = None
                for anchor, x in (
                    ("end", min(voted_x, cheap_x) - offset),
                    ("start", max(voted_x, cheap_x) + offset),
                ):
                    if (x - wide if anchor == "end" else x) < left + 1:
                        continue
                    placed = value_text(canvas, x, line_y + 4, body, anchor, (0, -13, -26))
                    if placed:
                        break
                if placed:
                    break
        y += row_height

    plot_bottom = y + 2
    for tick in geometry["x_ticks"]:
        grid_line(canvas, across(tick), plot_top - 2, across(tick), plot_bottom)
        canvas.text(across(tick), plot_bottom + 18, ticks_text(tick), "chart-sub", LABEL_SIZE, "middle")
    axis_line(canvas, left, plot_top - 2, left, plot_bottom)
    used = axis_label(canvas, x0 + width / 2, plot_bottom + 36, panel["x_label"], width - 8, 2 if narrow else 1)
    y = plot_bottom + 36 + used + 12
    if panel.get("legend") or panel.get("legend_note"):
        y = legend_block(canvas, panel, y + 4, x0, width)
    return y + 8


PANELS = {
    "line": panel_line,
    "bar_rows": panel_bar_rows,
    "dot_groups": panel_dot_groups,
    "dumbbell": panel_dumbbell,
    "model_rows": panel_model_rows,
}


# --- one chart -------------------------------------------------------------------------------


def draw(chart, layout):
    """The elements of one chart in one layout, and the height they need."""
    config = LAYOUTS[layout]
    canvas = Canvas(config["width"])
    y = config["pad"]
    for line in wrap(chart["title"], config["width"] - 2 * config["pad"], TITLE_SIZE, 0.62):
        canvas.text(config["pad"], y + TITLE_SIZE, line, "chart-title", TITLE_SIZE)
        y += 18
    y += 6
    panels = chart["panels"]
    if chart.get("side_by_side") and layout == "wide":
        each = (config["width"] - 2 * config["pad"] - PANEL_GAP) // 2
        # A subtitle can run to more lines in one panel than in the other, so the pair agrees on the
        # room of its titles and both plots start on one line.
        head = max(header_height(panel, each) for panel in panels)
        bottoms = []
        for index, panel in enumerate(panels):
            canvas.panel = panel["kind"]
            region = (config["pad"] + index * (each + PANEL_GAP), each)
            drawn = dict(panel, index=str(index), side=True, head=head)
            bottoms.append(PANELS[panel["kind"]](canvas, drawn, chart, y, config, region))
        y = max(bottoms)
    else:
        for index, panel in enumerate(panels):
            canvas.panel = panel["kind"]
            region = (config["pad"], config["width"] - 2 * config["pad"])
            y = PANELS[panel["kind"]](canvas, dict(panel, index=str(index)), chart, y, config, region)
    return canvas, round(y + config["pad"])


def style_block():
    """The rules a standalone file needs, with the colours of the page written out."""

    def rules(index):
        lines = [
            f".chart-bg{{fill:{SURFACE_COLOURS[index]}}}",
            f".chart-surface{{fill:{SURFACE_COLOURS[index]}}}",
            f".chart-grid{{stroke:{RULE_COLOURS[index]};stroke-width:1}}",
            f".chart-ink{{stroke:{INK_COLOURS[index]};fill:none}}",
            f".chart-title{{font-size:{TITLE_SIZE}px;font-weight:700;fill:{INK_COLOURS[index]}}}",
            f".chart-value{{font-size:{LABEL_SIZE}px;fill:{INK_COLOURS[index]}}}",
            f".chart-legend{{font-size:{LABEL_SIZE}px;fill:{INK_COLOURS[index]}}}",
            f".chart-sub{{font-size:{LABEL_SIZE}px;fill:{MUTED_COLOURS[index]}}}",
            f".chart-note{{font-size:{NOTE_SIZE}px;fill:{MUTED_COLOURS[index]}}}",
        ]
        for name, colours in SERIES_COLOURS.items():
            lines.append(f".chart-c{name}{{fill:{colours[index]}}}")
            lines.append(f".chart-l{name}{{stroke:{colours[index]}}}")
        return "".join(lines)

    return (
        "<style>"
        f"text{{font-family:{FONT_STACK}}}"
        "svg{width:100%;height:auto}"
        f"{rules(0)}@media (prefers-color-scheme: dark){{{rules(1)}}}"
        "</style>"
    )


def svg(chart, layout, standalone=False):
    """One chart as an SVG document: inline for the page, or a file of its own."""
    canvas, height = draw(chart, layout)
    title_id = f"fig-{chart['figure']}-{layout}-title"
    desc_id = f"fig-{chart['figure']}-{layout}-desc"
    attributes = [
        f'viewBox="0 0 {canvas.width} {height}"',
        f'class="chart-svg chart-{layout}"',
        'role="img"',
        f'aria-labelledby="{title_id} {desc_id}"',
    ]
    if standalone:
        attributes.insert(0, 'xmlns="http://www.w3.org/2000/svg"')
    parts = [
        f"<svg {' '.join(attributes)}>",
        f'<title id="{title_id}">{html.escape(chart["title"])}</title>',
        f'<desc id="{desc_id}">{html.escape(chart["alt"])}</desc>',
    ]
    if standalone:
        parts.append(style_block())
        parts.append(f'<rect class="chart-bg" x="0" y="0" width="{canvas.width}" height="{height}"/>')
    parts.extend(canvas.grid)
    parts.extend(canvas.parts)
    parts.append("</svg>")
    return "\n".join(parts)


def figure_html(chart, alt, caption):
    """The figure the page carries: both layouts, one caption, one accessible name."""
    return "\n".join(
        [
            f'<figure class="chart" id="fig-{chart["figure"]}">',
            svg(chart, "wide"),
            svg(chart, "narrow"),
            f"<figcaption>Figure {chart['figure']}. {html.escape(caption)}</figcaption>",
            "</figure>",
        ]
    )


def write_files(out_dir):
    """One standalone file per chart, so the Markdown renders with pictures on a Git host."""
    written = {}
    folder = Path(out_dir) / "assets" / "charts"
    folder.mkdir(parents=True, exist_ok=True)
    for chart in specs():
        text = svg(chart, "wide", standalone=True) + "\n"
        (folder / f"{chart['id']}.svg").write_text(text, encoding="utf-8")
        written[f"assets/charts/{chart['id']}.svg"] = len(text)
    return written


# --- what a chart must show ------------------------------------------------------------------


def drawn_values(chart):
    """Every value a chart prints as a label, in drawing order."""
    shown = []
    for panel in chart["panels"]:
        kind = panel["kind"]
        if kind == "line":
            shown.extend(find(chart, point["row"], "final", "value") for point in panel["points"])
        elif kind == "bar_rows":
            shown.extend(
                find(chart, row["key"], row["series"][0], "value", panel.get("index")) for row in panel["rows"]
            )
        elif kind == "dot_groups":
            # A seed carries a value label on the groups that ask for one, and above its whisker on
            # the group that carries the intervals.
            for group in panel["groups"]:
                if group["key"] in (panel.get("label_groups") or []) or group["key"] == panel.get("whisker_group"):
                    shown.extend(find(chart, group["key"], seed["series"], "value") for seed in panel["seeds"])
                shown.append(find(chart, group["key"], panel["mean"]["series"], "mean"))
            shown.append(find(chart, panel["note_group"], panel["mean"]["series"], "spread"))
        elif kind == "dumbbell":
            for row in panel["rows"]:
                if row.get("combined"):
                    shown.append(
                        {
                            "text": combined_label(
                                find(chart, row["key"], row.get("series", "entry"), "p50", panel.get("index")),
                                find(chart, row["key"], row.get("series", "entry"), "p95", panel.get("index")),
                            ),
                            "kind": "combined",
                        }
                    )
                    continue
                for part in ("p50", "p95"):
                    shown.append(find(chart, row["key"], row.get("series", "entry"), part, panel.get("index")))
        elif kind == "model_rows":
            for row in panel["rows"]:
                shown.append(find(chart, row["key"], "entry", "value", panel.get("index")))
                for name in ("mmbert", "julia"):
                    shown.append(find(chart, row["key"], name, "lec", panel.get("index")))
    return shown


def required_labels(chart):
    """The texts a chart must print, so a test can catch a label the drawing lost."""
    labels = []
    for value in drawn_values(chart):
        if value["kind"] == "mean":
            labels.append(f"mean {value['text']}")
        elif value["kind"] == "spread":
            labels.append(f"(spread {value['text']})")
        elif value["kind"] == "combined":
            labels.append(value["text"])
        else:
            labels.append(label_text(value))
    return labels
