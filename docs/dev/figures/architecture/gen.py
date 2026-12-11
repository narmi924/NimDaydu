"""Export both editable draw.io pages with `fig build gen.py`."""
from pathlib import Path
import xml.etree.ElementTree as ET

from paperfig.export import render, run_drawio

HERE = Path(__file__).resolve().parent
IMAGES = HERE.parents[2] / "images"
SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

# One illustrative sentence, first on a Nano installation, then on a Parakeet one.
# Times are presentation cues in seconds. The path geometry comes from draw.io.
ROUND = 8
SHARED = [
    ("capture-pcm", 0.1, 1.0),
    ("buffered-audio", 0.85, 2.15),
    ("live-english", 1.1, 2.0),
    ("review-to-phrases", 3.9, 4.45),
    ("reviewed-english", 4.45, 4.8),
    ("save-english", 4.53, 5.2),
    ("queue-english", 4.75, 5.2),
    ("translate", 5.2, 5.6),
    ("translate", 5.85, 6.15),
    ("show-chinese", 6.15, 6.4),
    ("save-chinese", 6.35, 7.3),
]
BRANCHES = {
    "nano": [("nano-hint", 1.1, 2.0), ("nano-audio", 2.15, 2.45), ("nano-result", 3.25, 3.9)],
    "parakeet": [("parakeet-audio", 2.15, 2.45), ("parakeet-result", 3.5, 3.9)],
}

STYLE = """
.motion { display: none }
@media (prefers-reduced-motion: no-preference) {
  .motion { display: inline }
  .active-marker { animation: selected 16s step-end infinite }
  .branch-line { animation: route 16s step-end infinite }
  .parakeet { animation-delay: -8s }
  [data-cell-id="example-english"] { animation: english 8s step-end infinite }
  [data-cell-id="example-chinese"] { animation: chinese 8s step-end infinite }
}
@keyframes selected { 0%, 100% {opacity:1} 50% {opacity:0} }
@keyframes route { 0%, 100% {opacity:1} 50% {opacity:.24} }
@keyframes english { 0%, 100% {opacity:0} 25% {opacity:1} }
@keyframes chinese { 0%, 100% {opacity:0} 80% {opacity:1} }
"""


def element(parent, tag, **attrs):
    return ET.SubElement(parent, f"{{{SVG}}}{tag}", attrs)


def animate(page, english):
    root = ET.parse(page).getroot()
    cells = {g.get("data-cell-id"): g for g in root.iter() if "data-cell-id" in g.attrib}
    element(root, "style").text = STYLE

    def pulse(edge, start, end, period, reverse=False):
        path = cells[edge].find(f".//{{{SVG}}}path")
        dot = element(cells[edge], "circle", r="4.5", fill=path.get("stroke"), stroke="white",
                      **{"class": "motion", "stroke-width": "1.2", "visibility": "hidden"})
        timing = dict(dur=f"{period}s", keyTimes=f"0;{start/period};{end/period};1", repeatCount="indefinite")
        element(dot, "animateMotion", path=path.get("d"), calcMode="linear",
                keyPoints="1;1;0;0" if reverse else "0;0;1;1", **timing)
        element(dot, "animate", attributeName="visibility", values="hidden;visible;hidden;hidden",
                calcMode="discrete", **timing)

    for edge, start, end in SHARED:
        pulse(edge, start, end, ROUND, reverse=edge == "translate" and start > 5.6)
    for index, (branch, events) in enumerate(BRANCHES.items()):
        rect = cells[f"{branch}-card"].find(f".//{{{SVG}}}rect")
        # Put the active indicator inside the card so a reader can follow a single installation.
        x = float(rect.get("x")) + float(rect.get("width")) - 67
        y = float(rect.get("y")) + 8
        badge = element(cells[f"{branch}-card"], "g", **{"class": f"motion active-marker {branch}"})
        element(badge, "rect", x=str(x), y=str(y), width="58", height="20", rx="10", fill="#32674F")
        element(badge, "text", x=str(x+29), y=str(y+14), fill="white",
                **{"font-family":"Arial, Microsoft YaHei, sans-serif", "font-size":"12",
                   "font-weight":"bold", "text-anchor":"middle"}).text = "Active" if english else "本轮启用"
        for edge, start, end in events:
            cells[edge].set("class", f"branch-line {branch}")
            pulse(edge, start + ROUND * index, end + ROUND * index, ROUND * 2)
    ET.ElementTree(root).write(page, encoding="utf-8", xml_declaration=True)


for index, name in enumerate(("architecture", "architecture.en")):
    svg = IMAGES / f"{name}.svg"
    run_drawio(["--export", "--format", "svg", "--theme", "light", "--border", "14", "--embed-svg-images",
                "--page-index", str(index + 1), "--output", str(svg), str(HERE / "architecture.drawio")])
    render(svg, png=svg.with_suffix(".png"))
    animate(svg, english=bool(index))
