# Brand assets (demonstration template)

**Use pending AInsurtech approval.** These assets are used only in the demonstration proposal
template. Confirm the official logo file and brand colours with AInsurtech before any external or
client use.

## `ainsurtech-logo-original.png`
| Field | Value |
|---|---|
| Source URL | https://ainsurtek.com/decks/ai_profile.pdf (public company-profile PDF) |
| Retrieval date | 2026-12-05 |
| Location in source | Page 1 (cover), embedded image object xref 14, placed at about (478, 27)-(774, 82) pt |
| Pixel size | 780 x 145, RGBA |
| SHA-256 | `8762587ff208f101b0558a889046eb10700f3dc32e0d8c6ec0dc35b11062f3b6` |
| Extraction | pymupdf `extract_image`: the embedded PNG colour stream combined with its own embedded soft mask (xref 15) as the alpha channel. No pixel was redrawn, recoloured or resized. |

The logo was not redrawn and no artwork was generated. The downloaded PDF was kept in a scratch
directory and is not part of the repository. No personal contact details, photos or other content
from the PDF were stored.

The AJMS Group mark (page 1, xref 6) was not extracted: spec 2.1 allows it only where the design is
approved.

## Tagline
"Insuring your technology" (spec 2.1). It is not extractable text in the PDF (it appears to be part
of rasterised artwork), so the template sets it as plain text beside the logo, not as a logo.

## `tokens.yaml`
Design tokens read by the renderer (`backend/app/proposals/render/`). The orange and blue were
sampled from the logo's dominant opaque pixels (`#FD6C03`, 9,595 px; `#257CE1`, 34,018 px). They
are measured from a raster, not taken from a brand guide: replace them once official values exist.

## Fonts (`../fonts/`)
Aptos (spec 9.1) is not available on Linux. The template uses **Carlito** (SIL Open Font License
1.1, see `../fonts/LICENSE-Carlito.txt`), metric-compatible with Calibri. The renderer measures
text with these exact TTF files, and the documents worker image installs the same files for
LibreOffice, so the overflow check and the PDF use identical metrics.
