"""Tests for the six charts of the writeup: the values against their sources, the two layouts, the figure
Markdown the page needs, and the build that must reproduce the committed files byte for byte.

    PYTHONPATH=entry python -m unittest entry/tests/test_space_charts.py
"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

ENTRY = Path(__file__).resolve().parents[1]
SPACE = ENTRY / "space"
sys.path.insert(0, str(SPACE))

import build_demo  # noqa: E402
import charts  # noqa: E402

WRITEUP = SPACE / "writeup.md"
INDEX = SPACE / "index.html"
CSS = SPACE / "assets" / "space.css"
CHART_FILES = SPACE / "assets" / "charts"
SOURCES = {
    "writeup.md": WRITEUP,
    "development-notes.md": ENTRY / "results" / "development-notes.md",
}
TEXT = re.compile(
    r'<text class="(?P<cls>[^"]+)" x="(?P<x>-?[\d.]+)" y="(?P<y>-?[\d.]+)" text-anchor="(?P<anchor>[a-z]+)">'
    r"(?P<body>.*?)</text>"
)
CIRCLE = re.compile(
    r'<circle class="(?P<cls>[^"]+)" cx="(?P<cx>-?[\d.]+)" cy="(?P<cy>-?[\d.]+)" r="(?P<r>[\d.]+)"'
    r"(?P<rest>[^>]*)>(?:<title>(?P<title>[^<]*)</title>)?</circle>"
)
SIZES = {"chart-title": 14, "chart-sub": 12, "chart-value": 12, "chart-note": 11, "chart-legend": 12}
DOT_EDGE = 6.5
MASK = re.compile(
    r'<rect class="chart-surface" x="(?P<x>[-?\d.]+)" y="(?P<y>[-?\d.]+)"'
    r' width="(?P<width>[\d.]+)" height="(?P<height>[\d.]+)"/>'
)


def box(match):
    """The room one text takes: 0.6 x the font size per character, from its anchor."""
    size = SIZES[match.group("cls")]
    width = charts.text_width(match.group("body"), size)
    left = float(match.group("x"))
    anchor = match.group("anchor")
    if anchor == "middle":
        left -= width / 2
    elif anchor == "end":
        left -= width
    top = float(match.group("y")) - 0.8 * size
    return (left, top, left + width, top + size)


def ink(match):
    """The room the ink of a number takes: the digits stand on the baseline and reach the cap height.

    A text box carries the room of a descender below its baseline, which a number never uses, so the
    air of a value label is measured from its ink and not from that room.
    """
    size = SIZES[match.group("cls")]
    width = charts.text_width(match.group("body"), size)
    left = float(match.group("x"))
    anchor = match.group("anchor")
    if anchor == "middle":
        left -= width / 2
    elif anchor == "end":
        left -= width
    baseline = float(match.group("y"))
    return (left, baseline - charts.CAP_HEIGHT * size, left + width, baseline)


def value_labels(chart, layout):
    """Every value label one drawing prints, with its ink box, and the masks the drawing carries."""
    text = charts.svg(chart, layout)
    owed = charts.required_labels(chart)
    labels = []
    for match in TEXT.finditer(text):
        if match.group("cls") != "chart-value":
            continue
        body = match.group("body")
        if any(body == label or label in body for label in owed):
            labels.append((body, ink(match)))
    masks = [
        (
            float(found.group("x")),
            float(found.group("y")),
            float(found.group("x")) + float(found.group("width")),
            float(found.group("y")) + float(found.group("height")),
        )
        for found in MASK.finditer(text)
    ]
    return labels, masks


def overlaps(first, second):
    return not (first[2] <= second[0] or second[2] <= first[0] or first[3] <= second[1] or second[3] <= first[1])


def values_of(chart):
    """Every object of a chart that claims a number, the anchor included."""

    def walk(node):
        if isinstance(node, dict):
            if "text" in node and "anchor" in node:
                yield node
            for item in node.values():
                yield from walk(item)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item)

    return list(walk(chart))


def bodies_of(chart, layout):
    """The body of every text one drawing prints, in drawing order."""
    return [match.group("body") for match in TEXT.finditer(charts.svg(chart, layout))]


class DataSourcesTest(unittest.TestCase):
    """No value is retyped: its own text sits on the line its anchor points at."""

    def test_every_value_anchor_is_on_a_line_of_its_source(self):
        for chart in charts.specs():
            for value in values_of(chart):
                path = SOURCES[value["source"]]
                lines = [line for line in path.read_text(encoding="utf-8").split("\n") if value["anchor"] in line]
                self.assertTrue(lines, f"{chart['id']}: no line holds {value['anchor']!r}")
                self.assertGreater(len(value["anchor"]), 8, f"{chart['id']}: anchor {value['anchor']!r} is vague")

    def test_every_value_is_a_whole_number_token_on_that_line(self):
        for chart in charts.specs():
            for value in values_of(chart):
                path = SOURCES[value["source"]]
                token = re.compile(r"(?<![\d.,])" + re.escape(value["text"]) + r"(?!\d)(?!\.\d)")
                lines = [line for line in path.read_text(encoding="utf-8").split("\n") if value["anchor"] in line]
                self.assertTrue(
                    any(token.search(line) for line in lines),
                    f"{chart['id']}: {value['text']!r} is not on the line of {value['anchor']!r}",
                )

    def test_the_figures_are_numbered_in_reading_order(self):
        self.assertEqual([chart["figure"] for chart in charts.specs()], [1, 2, 3, 4, 5, 6])
        writeup = WRITEUP.read_text(encoding="utf-8")
        order = [int(number) for number in re.findall(r"^\*Figure (\d+)\.", writeup, re.MULTILINE)]
        self.assertEqual(order, [1, 2, 3, 4, 5, 6])

    def test_a_chart_that_shows_a_held_out_test_says_it_was_not_tuned_against(self):
        for chart in charts.specs():
            if re.search(r"Test [CD]\b", chart["caption"]):
                self.assertIn("never trained on or tuned against", chart["caption"], chart["id"])

    def test_no_plotted_number_is_retyped_in_the_data_file(self):
        """Every number is a value with its source and anchor; the axis ranges and ticks are the exception."""
        allowed = {"x_ticks", "y_ticks", "geometry", "figure"}

        def walk(node, path):
            if isinstance(node, dict):
                if "text" in node:
                    self.assertTrue({"source", "anchor"} <= set(node), f"{path}: a value without its source")
                    return
                for key, item in node.items():
                    if key in allowed or isinstance(item, bool):
                        continue
                    self.assertNotIsInstance(item, (int, float), f"{path}/{key} is a retyped number")
                    walk(item, f"{path}/{key}")
            elif isinstance(node, list):
                for index, item in enumerate(node):
                    walk(item, f"{path}[{index}]")

        for chart in charts.specs():
            walk(chart, chart["id"])


class LayoutTest(unittest.TestCase):
    """Both layouts, measured: nothing outside the box, no two texts on top of each other, no label on a mark."""

    def test_both_layouts_use_the_design_widths(self):
        """The wide drawing is designed at the column the page gives a figure, the narrow at a 390 px one."""
        self.assertEqual(charts.LAYOUTS["wide"]["width"], 928)
        self.assertEqual(charts.svg(charts.spec("cpu-latency"), "wide").count('viewBox="0 0 928'), 1)
        self.assertEqual(charts.svg(charts.spec("cpu-latency"), "narrow").count('viewBox="0 0 360'), 1)

    def test_the_narrow_drawing_is_the_taller_one(self):
        for chart in charts.specs():
            heights = {}
            for layout in ("wide", "narrow"):
                view = re.search(r'viewBox="0 0 [\d.]+ ([\d.]+)"', charts.svg(chart, layout))
                heights[layout] = float(view.group(1))
            self.assertGreater(heights["narrow"], heights["wide"], chart["id"])

    def test_every_text_is_inside_the_drawing_and_clear_of_every_other_text(self):
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                text = charts.svg(chart, layout)
                size = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', text)
                width, height = float(size.group(1)), float(size.group(2))
                boxes = []
                for match in TEXT.finditer(text):
                    found = box(match)
                    for edge in (found[0], found[2]):
                        self.assertGreaterEqual(
                            edge, 0, f"{chart['id']}/{layout}: {match.group('body')!r} leaves the box"
                        )
                        self.assertLessEqual(edge, width, f"{chart['id']}/{layout}: {match.group('body')!r} leaves")
                    self.assertGreaterEqual(found[1], 0, f"{chart['id']}/{layout}: {match.group('body')!r} is above")
                    self.assertLessEqual(found[3], height, f"{chart['id']}/{layout}: {match.group('body')!r} is below")
                    for other, earlier in boxes:
                        self.assertFalse(
                            overlaps(found, other),
                            f"{chart['id']}/{layout}: {match.group('body')!r} overlaps {earlier!r}",
                        )
                    boxes.append((found, match.group("body")))

    def test_no_label_sits_on_a_mark(self):
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                canvas, _height = charts.draw(chart, layout)
                for match in TEXT.finditer(charts.svg(chart, layout)):
                    found = box(match)
                    for kind, mark, _panel in canvas.marks:
                        self.assertFalse(
                            overlaps(found, mark), f"{chart['id']}/{layout}: {match.group('body')!r} covers a {kind}"
                        )

    def test_every_value_label_keeps_four_pixels_of_air_from_every_mark(self):
        """A number never sits on a bar, a dot, a whisker, a connector, an axis or the mean line."""
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                canvas, _height = charts.draw(chart, layout)
                labels, _masks = value_labels(chart, layout)
                self.assertGreaterEqual(len(labels), len(charts.required_labels(chart)) // 2, chart["id"])
                for body, box in labels:
                    for kind, mark, _panel in canvas.marks:
                        gap = max(mark[0] - box[2], box[0] - mark[2], mark[1] - box[3], box[1] - mark[3])
                        self.assertGreaterEqual(
                            gap,
                            charts.VALUE_AIR - 0.01,
                            f"{chart['id']}/{layout}: {body!r} sits {gap:.1f} px from a {kind}",
                        )

    def test_every_value_label_carries_a_mask_so_no_rule_shows_through_it(self):
        """The rule a label of a crowded panel crosses is cut by a mask in the surface colour."""
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                labels, masks = value_labels(chart, layout)
                self.assertTrue(labels, f"{chart['id']}/{layout}: no value label")
                for body, box in labels:
                    covered = any(
                        mask[0] <= box[0] and mask[1] <= box[1] and box[2] <= mask[2] and box[3] <= mask[3]
                        for mask in masks
                    )
                    self.assertTrue(covered, f"{chart['id']}/{layout}: no mask under the label {body!r}")

    def test_the_two_bar_panels_of_a_pair_start_on_one_line(self):
        """A longer subtitle in one panel must not lift its plot above the other panel's plot."""
        chart = charts.spec("finishes-compared")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            tops = [mark[1] for kind, mark, _panel in canvas.marks if kind == "axis"]
            if layout == "wide":
                self.assertEqual(len(tops), 2)
                self.assertAlmostEqual(tops[0], tops[1], delta=0.6, msg="the pair does not share a plot top")

    def test_each_panel_of_the_bar_pair_says_what_it_compares(self):
        chart = charts.spec("finishes-compared")
        for panel in chart["panels"]:
            self.assertTrue(panel.get("subtitle"), "a panel of the pair carries a subtitle")
        for layout in ("wide", "narrow"):
            config = charts.LAYOUTS[layout]
            if layout == "wide":
                width = (config["width"] - 2 * config["pad"] - charts.PANEL_GAP) // 2
            else:
                width = config["width"] - 2 * config["pad"]
            bodies = bodies_of(chart, layout)
            for panel in chart["panels"]:
                for line in charts.wrap(panel["subtitle"], width - 8, charts.NOTE_SIZE, 0.62):
                    self.assertIn(line, bodies, f"{layout}: the subtitle {line!r} is not drawn in full")

    def test_the_seeds_of_one_group_stand_side_by_side(self):
        chart = charts.spec("training-seeds")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            dots = [mark[1][0] + 6.5 for mark in canvas.marks if mark[0] == "dot"]
            self.assertEqual(len(dots), 9, layout)
            for start in range(0, 9, 3):
                group = sorted(dots[start : start + 3])
                for left, right in zip(group, group[1:], strict=False):
                    self.assertGreaterEqual(right - left, 36, f"{layout}: two seeds of one group are on each other")

    def test_the_three_models_of_a_set_row_have_a_sub_row_each(self):
        chart = charts.spec("encoders-compared")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            dots = [mark[1][1] + 6.5 for mark in canvas.marks if mark[0] == "dot" and mark[2] == "model_rows"]
            self.assertEqual(len(dots), 35, layout)
            for start in range(0, 35, 5):
                # the two encoders sit on sub-rows of their own, so their rings never touch
                self.assertGreaterEqual(abs(dots[start + 1] - dots[start + 3]), 15, f"{layout}: shared sub-row")

    def test_a_gap_between_two_sets_of_encoder_rows(self):
        """The sets of the Error-per-set panel keep a wider gap than the step between their models.

        The step from the last sub-row of a set to the first sub-row of the next set is at least that
        step plus 12 px, so a reader sees where one set ends; the set label stays centred on its
        three sub-rows.
        """
        chart = charts.spec("encoders-compared")
        labels = [row["label"] for row in chart["panels"][0]["rows"]]
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            dots = [mark[1] + DOT_EDGE for kind, mark, panel in canvas.marks if kind == "dot" and panel == "model_rows"]
            self.assertEqual(len(dots), 5 * len(labels), layout)
            baselines = {
                match.group("body"): float(match.group("y"))
                for match in TEXT.finditer(charts.svg(chart, layout))
                if match.group("cls") == "chart-value"
            }
            for index, label in enumerate(labels):
                start = index * 5
                step = dots[start + 1] - dots[start]
                self.assertGreater(step, 0, layout)
                if index + 1 < len(labels):
                    gap = dots[start + 5] - dots[start + 3]
                    self.assertGreaterEqual(
                        gap - step,
                        12 - 0.01,
                        f"{layout}: the set {label!r} runs into the next set, {gap:.1f} px against a step of {step:.1f} px",
                    )
                self.assertAlmostEqual(
                    baselines[label] - 4,
                    dots[start + 1],
                    delta=0.6,
                    msg=f"{layout}: {label!r} is not centred on its sub-rows",
                )

    def test_the_rows_of_a_dumbbell_are_tall_enough_for_two_labels(self):
        for chart_id in ("cpu-latency", "encoders-compared"):
            for layout, least in (("wide", 40), ("narrow", 44)):
                canvas, _height = charts.draw(charts.spec(chart_id), layout)
                rows = sorted(
                    {
                        round(mark[1][1] + DOT_EDGE, 1)
                        for mark in canvas.marks
                        if mark[0] == "dot" and mark[2] == "dumbbell"
                    }
                )
                self.assertGreater(len(rows), 1, chart_id)
                for first, second in zip(rows, rows[1:], strict=False):
                    self.assertGreaterEqual(second - first, least, f"{chart_id}/{layout}: crowded rows")

    def test_every_value_label_the_chart_owes_is_printed(self):
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                text = charts.svg(chart, layout)
                bodies = [match.group("body") for match in TEXT.finditer(text)]
                for label in charts.required_labels(chart):
                    self.assertTrue(
                        any(label in body for body in bodies), f"{chart['id']}/{layout}: no label {label!r}"
                    )

    def test_every_drawing_has_one_title_and_one_description(self):
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                text = charts.svg(chart, layout)
                self.assertEqual(text.count('role="img"'), 1, chart["id"])
                self.assertEqual(text.count("<title id="), 1, chart["id"])
                self.assertEqual(text.count("<desc id="), 1, chart["id"])
                self.assertIn(f'aria-labelledby="fig-{chart["figure"]}-{layout}-title', text)
                self.assertIn(chart["title"], text)
                self.assertIn(chart["alt"], text)

    def test_the_two_drawings_of_a_chart_never_share_an_element_id(self):
        page = INDEX.read_text(encoding="utf-8")
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                self.assertEqual(page.count(f'id="fig-{chart["figure"]}-{layout}-title"'), 1, chart["id"])


class RulesTest(unittest.TestCase):
    """The drawing rules the figures owe the reader: one grid behind the marks, one-line axis labels,
    and six charts whose labels say which mark they belong to."""

    def test_the_grid_of_a_drawing_sits_behind_every_mark(self):
        for chart in charts.specs():
            for layout in ("wide", "narrow"):
                canvas, _height = charts.draw(chart, layout)
                self.assertTrue(canvas.grid, f"{chart['id']}/{layout}: no grid")
                self.assertFalse([part for part in canvas.parts if "chart-grid" in part], f"{chart['id']}: grid")
                body = charts.svg(chart, layout)
                last_grid = body.rfind('class="chart-grid"')
                first_mark = body.find('class="chart-c')
                self.assertLess(last_grid, first_mark, f"{chart['id']}/{layout}: grid over a bar or dot")

    def test_each_axis_label_is_one_line_wide_and_two_at_most(self):
        for chart in charts.specs():
            wide, narrow = bodies_of(chart, "wide"), bodies_of(chart, "narrow")
            for panel in chart["panels"]:
                label = panel.get("x_label")
                if not label:
                    continue
                self.assertIn(label, wide, f"{chart['id']}: {label!r} is not one line in the wide layout")
                lines = [body for body in narrow if body and label.startswith(body)]
                self.assertGreaterEqual(len(lines), 1, f"{chart['id']}: no {label!r}")
                self.assertLessEqual(len(lines), 2, f"{chart['id']}: {label!r} needs {len(lines)} lines narrow")

    def test_the_two_bar_panels_share_a_scale_and_together_fill_the_width(self):
        chart = charts.spec("finishes-compared")
        panels = chart["panels"]
        self.assertEqual(panels[0]["geometry"], panels[1]["geometry"], "the panels use two x scales")
        canvas, _height = charts.draw(chart, "wide")
        axes = [mark[0] for kind, mark, _panel in canvas.marks if kind == "axis"]
        self.assertEqual(len(axes), 2, "a side-by-side pair draws two axes")
        ticks = [
            (match.group("body"), float(match.group("x")))
            for match in TEXT.finditer(charts.svg(chart, "wide"))
            if match.group("body") in ("0", "30")
        ]
        self.assertEqual(len(ticks), 4)
        widths = []
        for axis in axes:
            zero = min((x for body, x in ticks if body == "0"), key=lambda x: abs(x - axis))
            thirty = min((x for body, x in ticks if body == "30" and x > axis), key=lambda x: x - axis)
            self.assertAlmostEqual(zero, axis, delta=0.6, msg="the axis does not start at zero")
            widths.append((thirty - zero) / 30 * panels[0]["geometry"]["x_max"])
        self.assertAlmostEqual(widths[0], widths[1], delta=0.5, msg="the panels use two scales")
        for width in widths:
            self.assertGreaterEqual(width, 200, "a panel leaves more than half of its width empty")

    def test_the_seed_chart_names_its_dots_and_its_mean(self):
        chart = charts.spec("training-seeds")
        for layout in ("wide", "narrow"):
            bodies = bodies_of(chart, layout)
            for words in ("seed 44 (submitted)", "seeds 42 and 43", "mean of the 3 seeds"):
                self.assertIn(words, bodies, f"{layout}: the legend misses {words!r}")
            for seed in ("42", "43", "44"):
                self.assertEqual(bodies.count(seed), 3, f"{layout}: no {seed} under the dots of each group")

    def test_every_dot_of_a_labelled_seed_group_shows_its_value(self):
        chart = charts.spec("training-seeds")
        for layout in ("wide", "narrow"):
            bodies = bodies_of(chart, layout)
            for group in ("val", "valr"):
                for seed in ("seed-42", "seed-43", "seed-44"):
                    body = charts.label_text(charts.find(chart, group, seed, "value"))
                    self.assertIn(body, bodies, f"{layout}: {group}/{seed} carries no value label")

    def test_the_mean_of_a_seed_group_runs_behind_the_dots_it_crosses(self):
        chart = charts.spec("training-seeds")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            means = []
            rings = []
            for index, part in enumerate(canvas.parts):
                mean = re.search(r'class="chart-ink" x1="([\d.]+)" y1="([\d.]+)" x2="([\d.]+)".*<title>', part)
                if mean:
                    means.append((index, float(mean.group(1)), float(mean.group(2)), float(mean.group(3))))
                ring = re.search(r'class="chart-surface" cx="([\d.]+)" cy="([\d.]+)" r="6.5"', part)
                if ring:
                    rings.append((index, float(ring.group(1)), float(ring.group(2))))
            self.assertEqual(len(means), 3, layout)
            self.assertEqual(len(rings), 9, f"{layout}: a dot without a surface ring")
            crossing = 0
            for index, left, y, right in means:
                for ring in rings:
                    if left <= ring[1] <= right and abs(ring[2] - y) < DOT_EDGE:
                        crossing += 1
                        self.assertLess(index, ring[0], f"{layout}: the mean is drawn on top of a dot")
            self.assertGreaterEqual(crossing, 1, f"{layout}: no mean crosses a dot, so nothing is proved")

    def test_the_target_line_stops_before_the_gpu_row(self):
        chart = charts.spec("cpu-latency")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            target = next(mark for kind, mark, _panel in canvas.marks if kind == "target")
            gpu = [mark for kind, mark, _panel in canvas.marks if kind == "dot"][-2:]
            self.assertLess(target[3], min(box[1] for box in gpu), f"{layout}: the target reaches the GPU row")
            bodies = bodies_of(chart, layout)
            self.assertIn("target p95 1.5 s", bodies)

    def test_the_gpu_row_carries_one_label_for_both_percentiles(self):
        chart = charts.spec("cpu-latency")
        for layout in ("wide", "narrow"):
            bodies = bodies_of(chart, layout)
            self.assertIn("162 / 271 ms", bodies, f"{layout}: no combined GPU label")
            for part in ("162 ms", "271 ms"):
                self.assertNotIn(part, bodies, f"{layout}: the GPU row also prints {part!r}")

    def test_both_encoder_panels_name_both_untuned_lower_bounds(self):
        chart = charts.spec("encoders-compared")
        for layout in ("wide", "narrow"):
            bodies = bodies_of(chart, layout)
            self.assertIn("Entry (submitted guard, full precision)", bodies, layout)
            self.assertIn("Entry (Q4_K_M)", bodies, layout)
            named = [body for body in bodies if "untuned lower bound" in body]
            self.assertEqual(len(named), 4, f"{layout}: the words stand near {len(named)} of the two panels")

    def test_the_dot_classes_agree_with_their_kind_and_with_the_legend_note(self):
        chart = charts.spec("encoders-compared")
        for layout in ("wide", "narrow"):
            text = charts.svg(chart, layout)
            note = " ".join(body for body in bodies_of(chart, layout) if "dot:" in body or "verdict" in body)
            self.assertIn("hollow dot: most likely verdict", note, layout)
            self.assertIn("filled dot: lowest expected cost", note, layout)
            for value in chart["values"]:
                if value.get("panel") != "0" or value["kind"] not in ("ml", "lec"):
                    continue
                tail = f": {charts.label_text(value)}"
                found = [match for match in CIRCLE.finditer(text) if (match.group("title") or "").endswith(tail)]
                self.assertEqual(len(found), 1, f"{layout}: no dot for {tail!r}")
                classes = found[0].group("cls").split()
                hollow = "chart-surface" in classes
                self.assertEqual(hollow, value["kind"] == "ml", f"{layout}: {tail!r} is drawn on the wrong dot")

    def test_a_label_beside_a_dot_keeps_seven_pixels_of_air(self):
        chart = charts.spec("encoders-compared")
        for layout in ("wide", "narrow"):
            canvas, _height = charts.draw(chart, layout)
            dots = [mark for kind, mark, panel in canvas.marks if kind == "dot" and panel == "model_rows"]
            for match in TEXT.finditer(charts.svg(chart, layout)):
                found = box(match)
                for dot in dots:
                    if found[3] <= dot[1] or dot[3] <= found[1]:
                        continue
                    gap = max(dot[0] - found[2], found[0] - dot[2])
                    self.assertGreaterEqual(
                        gap, 6.9, f"{layout}: {match.group('body')!r} sits {gap:.1f} px from a dot edge"
                    )


class WriteupTest(unittest.TestCase):
    """The Markdown carries the six figures, and holds the same words as the data file."""

    def figures(self):
        text = WRITEUP.read_text(encoding="utf-8")
        pattern = re.compile(
            r"^!\[(?P<alt>[^\]]*)\]\(assets/charts/(?P<id>[a-z0-9-]+)\.svg\)\n\n"
            r"\*Figure (?P<number>\d+)\. (?P<caption>.+)\*$",
            re.MULTILINE,
        )
        return {match.group("id"): match for match in pattern.finditer(text)}

    def test_each_chart_is_in_the_writeup_once_with_its_own_alt_text_and_caption(self):
        found = self.figures()
        self.assertEqual(sorted(found), sorted(chart["id"] for chart in charts.specs()))
        for chart in charts.specs():
            match = found[chart["id"]]
            self.assertEqual(match.group("alt"), chart["alt"], chart["id"])
            self.assertEqual(int(match.group("number")), chart["figure"], chart["id"])
            self.assertEqual(f"Figure {match.group('number')}. {match.group('caption')}", chart["caption"])

    def test_the_writeup_sentence_per_line_style_survives(self):
        for chart in charts.specs():
            image = f"](assets/charts/{chart['id']}.svg)"
            text = WRITEUP.read_text(encoding="utf-8")
            self.assertEqual(text.count(image), 1, chart["id"])
            start = text.index(f"![{chart['alt']}{image}")
            self.assertEqual(text[start - 1], "\n", chart["id"])
            self.assertEqual(text[start - 2], "\n", chart["id"])


class MarkdownTest(unittest.TestCase):
    """The pair becomes a figure with both drawings inline, and no image tag."""

    def test_a_chart_pair_becomes_one_figure_with_two_drawings(self):
        html_text = build_demo.markdown_to_html(WRITEUP.read_text(encoding="utf-8"))
        self.assertEqual(html_text.count('<figure class="chart" id="fig-'), 6)
        self.assertEqual(html_text.count('class="chart-svg chart-wide"'), 6)
        self.assertEqual(html_text.count('class="chart-svg chart-narrow"'), 6)
        self.assertNotIn("<img", html_text)
        self.assertNotIn("<script", html_text)

    def test_the_figure_carries_its_caption_and_no_chart_title(self):
        chart = charts.spec("cpu-latency")
        html_text = build_demo.markdown_to_html(WRITEUP.read_text(encoding="utf-8"))
        block = html_text[html_text.index('id="fig-5"') : html_text.index("</figure>", html_text.index('id="fig-5"'))]
        self.assertIn(f"<figcaption>{chart['caption']}</figcaption>", block)
        self.assertIn(chart["title"], block)

    def test_an_unknown_chart_stops_the_build(self):
        text = "![a plot](assets/charts/no-such-chart.svg)\n\n*Figure 9. text*\n"
        with self.assertRaises(SystemExit):
            build_demo.markdown_to_html(text)

    def test_a_chart_without_its_caption_line_stops_the_build(self):
        text = "![a plot](assets/charts/cpu-latency.svg)\n\ntext after the image\n"
        with self.assertRaises(SystemExit):
            build_demo.markdown_to_html(text)

    def test_a_caption_number_that_disagrees_with_the_data_stops_the_build(self):
        text = "![a plot](assets/charts/cpu-latency.svg)\n\n*Figure 2. text*\n"
        with self.assertRaises(SystemExit):
            build_demo.markdown_to_html(text)


class PageTest(unittest.TestCase):
    def test_the_page_loads_nothing_and_points_at_no_chart_file(self):
        page = INDEX.read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertNotIn("<img", page)
        for block in re.findall(r"<svg\b.*?</svg>", page, re.DOTALL):
            for found in re.findall(r"http://\S+", block):
                self.assertTrue(found.startswith('http://www.w3.org/2000/svg"'), found)
            self.assertNotIn("https://", block)

    def test_the_stylesheet_holds_the_same_colours_as_the_chart_module(self):
        css = CSS.read_text(encoding="utf-8")
        names = {"1": "--chart-1", "2": "--chart-2", "3": "--chart-3", "n": "--chart-neutral"}
        for key, variable in names.items():
            light, dark = charts.SERIES_COLOURS[key]
            self.assertEqual(css.count(f"{variable}: {light};"), 1, variable)
            self.assertEqual(css.count(f"{variable}: {dark};"), 1, f"{variable} dark")
            self.assertIn(f"fill: var({variable})", css, variable)

    def test_the_stylesheet_shows_one_layout_at_a_time(self):
        css = CSS.read_text(encoding="utf-8")
        self.assertIn(".chart-narrow {\n  display: none;", css)
        self.assertIn("  .chart-wide {\n    display: none;", css)
        self.assertIn("  .chart-narrow {\n    display: block;", css)
        self.assertIn("@media (max-width: 40rem)", css)


@unittest.skipUnless(
    build_demo.DEFAULT_EVAL_DIR is not None and build_demo.DEFAULT_EVAL_DIR.exists(), "needs the private data repo"
)
class BuildTest(unittest.TestCase):
    """A fresh build reproduces the committed index and the six chart files byte for byte."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "space"
        build_demo.build(build_demo.DEFAULT_EVAL_DIR, build_demo.DEFAULT_PRED_DIR, cls.out, WRITEUP)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_index_of_a_fresh_build_is_the_committed_index(self):
        self.assertEqual((self.out / "index.html").read_bytes(), INDEX.read_bytes())

    def test_the_six_chart_files_of_a_fresh_build_are_the_committed_files(self):
        for chart in charts.specs():
            name = f"{chart['id']}.svg"
            self.assertEqual((self.out / "assets" / "charts" / name).read_bytes(), (CHART_FILES / name).read_bytes())

    def test_every_chart_has_a_committed_file_and_no_other_file_sits_there(self):
        names = sorted(path.name for path in CHART_FILES.glob("*.svg"))
        self.assertEqual(names, sorted(f"{chart['id']}.svg" for chart in charts.specs()))

    def test_the_standalone_file_is_a_page_of_its_own(self):
        text = (CHART_FILES / "cpu-latency.svg").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<svg xmlns="))
        self.assertIn("<style>", text)
        self.assertIn('<rect class="chart-bg"', text)
        self.assertIn("@media (prefers-color-scheme: dark)", text)
        self.assertIn(charts.SERIES_COLOURS["1"][0], text)
        self.assertIn(charts.SERIES_COLOURS["1"][1], text)
        self.assertNotIn("<script", text)
        self.assertNotIn("https://", text)

    def test_two_builds_write_the_same_bytes(self):
        again = Path(self.tmp.name) / "again"
        build_demo.build(build_demo.DEFAULT_EVAL_DIR, build_demo.DEFAULT_PRED_DIR, again, WRITEUP)
        for name in ("index.html", "assets/charts/base-vs-final.svg", "data/explorer.json"):
            self.assertEqual((again / name).read_bytes(), (self.out / name).read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
