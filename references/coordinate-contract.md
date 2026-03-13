# Coordinate Contract

Use two coordinate representations:

- Gemini response: `box_2d = [ymin, xmin, ymax, xmax]` in `0..1000` integer space
- Qwen VL response: `box_2d` or `bbox_2d` = `[x1, y1, x2, y2]` in `0..1000` integer space
- Sidecar JSON: `{ x, y, w, h }` in `0..1` normalized page space

Convert Gemini `box_2d` to normalized bbox:

```text
x = xmin / 1000
y = ymin / 1000
w = (xmax - xmin) / 1000
h = (ymax - ymin) / 1000
```

Convert Qwen `box_2d` or `bbox_2d` to normalized bbox:

```text
x = x1 / 1000
y = y1 / 1000
w = (x2 - x1) / 1000
h = (y2 - y1) / 1000
```

Apply padding before burning redactions into the PDF so glyph edges do not leak:

- horizontal padding: about `4%` of box width, minimum `2` PDF points
- vertical padding: about `10%` of box height, minimum `2` PDF points

Treat preview PNGs as the final check for correctness.
