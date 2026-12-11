"""Export both pages of the editable sequence diagram with `fig build gen.py`."""
from pathlib import Path
from tempfile import TemporaryDirectory

from paperfig.export import embed_fonts, render, run_drawio

HERE = Path(__file__).resolve().parent
IMAGES = HERE.parents[2] / "images"

with TemporaryDirectory() as directory:
    for index, name in enumerate(("sequence", "sequence.en")):
        svg = Path(directory) / f"{name}.svg"
        run_drawio(["--export", "--format", "svg", "--theme", "light", "--border", "16", "--embed-svg-images",
                    "--page-index", str(index + 1), "--output", str(svg), str(HERE / "sequence.drawio")])
        embed_fonts(svg)
        render(svg, png=IMAGES / f"{name}.png")
