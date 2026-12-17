"""Generate a standalone, scannable SVG of the public short URL."""

from io import BytesIO

import segno


def share_svg(data: str) -> str:
    try:
        qr = segno.make_qr(data, error="m", encoding="utf-8")
    except segno.DataOverflowError as exc:
        raise ValueError("short_url_too_long") from exc
    svg = BytesIO()
    qr.save(svg, kind="svg", scale=8, border=4, light="white", xmldecl=False, omitsize=True)
    return svg.getvalue().decode("utf-8")
