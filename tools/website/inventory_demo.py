"""Build the offline Inventory walkthrough from the synthetic browser journey.

See CONTRIBUTING.md for the capture command. The standalone file includes its own
screens, mark, font and licence so the presentation works without a network.
"""

import argparse
from base64 import b64encode
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "build" / "Inventory-demo.html"

# Capture in e2e/test_inventory.py, heading, explanation, screen description.
STEPS = [
    (
        "register",
        "Check the stockroom",
        "Two of four supplies are at or below their minimum. The counts at the top open the "
        "matching items. Check the gloves before issuing any boxes.",
        "The register shows six boxes of gloves and warns they expire soon.",
    ),
    (
        "item",
        "Find the gloves",
        "GLOVE-M is counted in boxes. Six are available, two above the minimum of four. The "
        "laboratory has one lot, GL-042.",
        "The glove item lists the available balance, minimum and a link to lot GL-042.",
    ),
    (
        "lot",
        "Read the lot history",
        "Look on shelf 2 in Store A. The stockroom received ten boxes and issued four. The "
        "history identifies the person who recorded each change.",
        "GL-042 shows two movements and a six-box balance.",
    ),
    (
        "overdraw",
        "Try to issue seven boxes",
        "Only six boxes remain. Inventory refuses the issue, puts focus back on Quantity and "
        "keeps the reason so the supervisor can correct the amount.",
        "The Issue stock dialog shows that seven exceeds the lot balance.",
    ),
    (
        "issue",
        "Issue two boxes instead",
        "The supervisor sends two boxes to sample receiving. The balance falls from six to "
        "four. The issue and its reason now appear in the history.",
        "The new issue shows a change of minus two, with four boxes left.",
    ),
    (
        "low",
        "See what needs replenishing",
        "Four boxes meet the warning threshold. The gloves join the labels and wipes in Low "
        "stock. No purchase order is placed.",
        "Low stock now contains three items, including GLOVE-M.",
    ),
    (
        "count",
        "Recount the shelf",
        "The supervisor finds an unopened box on the top shelf. A recount records the full "
        "count of five boxes and the reason for the difference.",
        "Recount stock shows a quantity of five and a note explaining the extra box.",
    ),
    (
        "history",
        "Trace the correction",
        "The latest entry adds one box. Both earlier issues remain visible. Five boxes are "
        "available, so gloves have left Low stock.",
        "The most recent entry is a recount with a change of one and a balance of five boxes.",
    ),
    (
        "labels",
        "Check the expired labels",
        "Eleven rolls are on the shelf. Eight in LB-108 have expired, so only three in LB-109 "
        "are available. The laboratory wants at least five.",
        "The thermal labels item separates three available rolls from eight expired rolls.",
    ),
    (
        "expired",
        "Confirm the issue is blocked",
        "LB-108 still shows eight rolls. Issue stock is disabled. The laboratory decides how to "
        "handle expired supplies and can record a new count with a reason.",
        "An expiry warning explains why the eight remaining rolls cannot be issued.",
    ),
    (
        "delivery",
        "Receive a new lot",
        "The stockroom is out of wipes. The supervisor opens WIPES-01 and records 12 packs from "
        "lot WP-031 on shelf 3 in Store A. This delivery has no expiry date.",
        "The Receive lot dialog contains WP-031, its shelf and a quantity of 12.",
    ),
    (
        "received",
        "Check the receipt",
        "The first receipt accounts for all 12 packs. All four items now have available stock. "
        "Thermal labels alone are still below the minimum.",
        "WP-031 shows a 12-pack balance, its location and the first receipt.",
    ),
]


def embed(path, mime="image/png"):
    return f"data:{mime};base64,{b64encode(path.read_bytes()).decode('ascii')}"


def picture(directory, name, alt, hidden):
    def screen(view):
        return embed(directory / view / f"{name}.png")

    return (
        f"<picture{' hidden' if hidden else ''}>"
        '<source media="(max-width: 600px) and (prefers-color-scheme: dark)" '
        f'srcset="{screen("390-dark")}">'
        f'<source media="(max-width: 600px)" srcset="{screen("390-light")}">'
        f'<source media="(prefers-color-scheme: dark)" srcset="{screen("1366-dark")}">'
        f'<img alt="{escape(alt)}" src="{screen("1366-light")}">'
        "</picture>"
    )


def render(screenshots, assets):
    font = "overpass-latin-wght-normal.woff2"
    style = (assets / "site.css").read_text().replace(font, embed(assets / font, "font/woff2"))
    choices, screens = [], []
    for index, (name, title, description, alt) in enumerate(STEPS):
        choices.append(
            f'<li><button data-step="{index}" data-description="{escape(description)}">'
            f"{index + 1}. <span>{escape(title)}</span></button></li>"
        )
        screens.append(picture(screenshots / "inventory", name, alt, hidden=index != 0))

    template = Path(__file__).with_suffix(".html").read_text()
    return (
        template.replace("/* site styles */", style)
        .replace("MARK_IMAGE", embed(assets / "mark.svg", "image/svg+xml"))
        .replace("<!-- steps -->", "\n".join(choices))
        .replace("<!-- screens -->", "\n".join(screens))
        .replace("<!-- font licence -->", (assets / "overpass-OFL.txt").read_text())
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("screenshots", type=Path, help="Directory passed to --screenshots-dir")
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    try:
        result = render(args.screenshots, ROOT / "build" / "website" / "assets")
    except FileNotFoundError as error:
        parser.error(f"Missing {error.filename}. Build the site and run the demo journey first.")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(result)
    print(f"Wrote {args.out} ({len(STEPS)} steps)")


if __name__ == "__main__":
    main()
