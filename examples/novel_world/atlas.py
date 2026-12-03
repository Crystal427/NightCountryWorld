"""Render an operator's terrain/portal contact sheet, not a participant observation."""

from collections import defaultdict
from xml.etree import ElementTree as ET

from examples.novel_world.seed import read_pack


COLORS = {
    "stone_wall": "#3c464a", "bookcase": "#5c4740", "tiled_roof": "#586378",
    "tree_canopy": "#405f54", "lake_water": "#476d88", "stone_floor": "#d4c9b4",
    "cobblestone": "#c4b7a0", "grass": "#9fab84", "wood_plank": "#ceae8b",
    "stage_board": "#c18d77",
}


def node(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()})


def label(group, x, y, value, size, color="#263c38", **attrs):
    node(group, "text", x=x, y=y, font_size=size, fill=color, **attrs).text = value


def render(world):
    cell = 12
    columns = 5
    rows = (len(world["places"]) + columns - 1) // columns
    footer = 112 + rows * 177
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg",
                     viewBox=f"0 0 1140 {footer + 88}", role="img")
    node(svg, "title").text = "Lanternflower Eve: walkable terrain and paired portals"
    node(svg, "rect", width="100%", height="100%", fill="#f3efe4")
    canvas = node(svg, "g", font_family="sans-serif")
    label(canvas, 26, 30, "NIGHT COUNTRY   /   FIELD ATLAS  01", 13, letter_spacing=2)
    label(canvas, 26, 68, "The village before the first invitation", 32, font_weight="bold")
    label(canvas, 26, 94, "North up   /   one square per tile   /   matching letters are return gates", 15)
    markers = {}
    by_place = defaultdict(list)
    for portal in world["portals"]:
        pair = tuple(sorted(((portal["from_place_id"], portal["x"], portal["y"]),
                             (portal["to_place_id"], portal["destination_x"], portal["destination_y"]))))
        markers.setdefault(pair, chr(65 + len(markers)))
        by_place[portal["from_place_id"]].append((portal, markers[pair]))

    for index, place in enumerate(world["places"]):
        pid = place["place_id"]
        x, y = 26 + (index % columns) * 222, 112 + (index // columns) * 177
        panel = node(canvas, "g", id=pid, transform=f"translate({x} {y})")
        node(panel, "title").text = place["name"]
        node(panel, "rect", width=208, height=164, rx=4, fill="#faf8ef", stroke="#cfcabd")
        label(panel, 12, 25, pid.upper(), 16, font_weight="bold")
        label(panel, 196, 25, f"{place['width']}x{place['height']}", 12, text_anchor="end")
        grid = node(panel, "g", transform="translate(12 39)")
        paths = defaultdict(list)
        for yy, row in enumerate(place["tile_rows"]):
            for xx, token in enumerate(row):
                tile = world["tileset"][token]["tile"]
                paths[tile].append(f"M{xx*cell} {yy*cell}h{cell}v{cell}h-{cell}z")
        for tile, blocks in paths.items():
            node(grid, "path", d="".join(blocks), fill=COLORS[tile],
                 stroke="#ffffff", stroke_opacity=".22", stroke_width=".5")
        for gate, letter in by_place[pid]:
            cx, cy = (gate["x"] + .5) * cell, (gate["y"] + .5) * cell
            marker = node(grid, "g", id=gate["portal_id"])
            node(marker, "title").text = f"{gate['portal_id']} ({gate['x']}, {gate['y']})"
            node(marker, "circle", cx=cx, cy=cy, r=8, fill="#802f28", stroke="#fff5da")
            label(marker, cx, cy+3.5, letter, 10, "#fff5da", text_anchor="middle", font_weight="bold")
    label(canvas, 26, footer+18, "TILE KEY", 12, letter_spacing=2)
    for i, (name, color) in enumerate(COLORS.items()):
        x = 26 + i % columns * 222
        y = footer + 27 + i // columns * 23
        node(canvas, "rect", x=x, y=y, width=13, height=13, fill=color)
        label(canvas, x+19, y+11, name.replace("_", " "), 13)
    return ET.tostring(svg, encoding="unicode")


if __name__ == "__main__":
    print(render(read_pack("world.json")))
