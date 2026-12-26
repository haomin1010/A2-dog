"""Bundle a static demonstration without a server, external scripts or requests."""
from base64 import b64encode
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parent


def build(assets: Path, output: Path):
    def read(name):
        return (ROOT / name).read_text(encoding="utf-8")

    page = read("index.html").replace("/* STYLES */", read("style.css") + "\n" + read("panels.css"))
    modules = ("icons.js", "simulation.js", "map.js", "app.js")
    code = "\n".join(read(source) for source in modules)
    page = page.replace("/* SCRIPT */", "(() => {\n'use strict';\n" + code + "\n})();")
    for name in ("lab", "a2"):
        raw = (assets / (name + ".png")).read_bytes()
        page = page.replace("@@" + name + "@@", "data:image/png;base64," + b64encode(raw).decode("ascii"))
    output.write_text(page, encoding="utf-8")
    print(f"{output} ({output.stat().st_size:,} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path, help="Directory containing the two synthetic PNG assets")
    parser.add_argument("output", type=Path, help="Standalone HTML file")
    options = parser.parse_args()
    build(options.assets, options.output)
