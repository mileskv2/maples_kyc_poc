"""Two independent reads of an ID document (passport, or ID card front + back).

Method A (mrz):     OCR the machine-readable zone and parse it. Check digits make it self-verifying.
Method B (printed): OCR the visual zone and look for each MRZ value as it would be printed
                    ("BLANCHARD", "03.12.1983"...). It works on any design because it doesn't need
                    to know where the labels are, only what the MRZ claims.

A check digit alone can't tell 'G' from '6', so green later needs both methods to agree.
"""

import re
import unicodedata
from datetime import datetime
from functools import lru_cache

import pytesseract
from PIL import ImageOps

from extract.mrz import parse_td1, parse_td3
from extract.pages import flatten_lighting, ocr_size, page_images

MRZ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789<"
MRZ_LINE = re.compile(r"^[A-Z0-9<]{26,50}$")
TD1_LINE2 = re.compile(r"^\d{7}[MF<]\d{7}[A-Z]{3}")


# Field labels printed on almost any ID, in the languages DocXPand uses
ID_LABEL_WORDS = ["surname", "given name", "nationalit", "date of birth", "birth date", "expiry", "prénom",
                  "geburts", "staatsangeh", "vornamen", "date/date", "/nom",
                  "anschrift", "/address", "/authority", "/height"]  # back of an ID card


def id_label_hits(text):
    text = text.lower()
    return sum(w in text for w in ID_LABEL_WORDS)


def upright_by_labels(img):
    """For a page without an MRZ (an ID card front), the rotation where ID labels become readable."""
    gray = ImageOps.autocontrast(ImageOps.grayscale(img))
    best, best_hits = img, 0
    for candidate in (img, gray):  # pale print sometimes survives only one of the two
        for angle in (0, 90, 270, 180):
            rotated = candidate.rotate(angle, expand=True, fillcolor=255) if angle else candidate
            hits = id_label_hits(pytesseract.image_to_string(rotated))
            if hits > best_hits:
                best, best_hits = rotated, hits
            if hits >= 3:
                return rotated, hits
    return best, best_hits


def mrz_lines(img):
    config = f"--psm 3 -c tessedit_char_whitelist={MRZ_CHARS}"
    lines = [l.replace(" ", "") for l in pytesseract.image_to_string(img, config=config).splitlines()]
    return [l for l in lines if MRZ_LINE.match(l) and l.count("<") >= 2]


def tidy_filler(line, length):
    """Trailing '<' runs are often misread as K or E: cut the run, then pad back to full length."""
    line = re.sub(r"(<[<KEX]*|K{3,}[<KEX]*)$", "", line)
    return line.rstrip("<").ljust(length, "<")[:length]


def rebuild_td1_line2(line):
    """18 fixed characters, 11 of filler, then the final check digit."""
    last = line[-1] if line[-1].isdigit() else "<"
    return line[:18] + "<" * 11 + last


def rebuild_td3_line2(line):
    """28 fixed characters, then the optional field (usually all filler), then the final check digit.
    OCR misreads runs of '<' as K/E/X and miscounts them, so rebuild the middle from its fixed size."""
    core, middle, last = line[:28], line[28:-1], line[-1:]
    middle = re.sub(r"[KEX]", "<", middle)
    middle = "<" * 15 if set(middle) <= {"<"} else middle.ljust(15, "<")[:15]
    return core + middle + last


def read_mrz(img):
    """Returns (format, fields, checks); format is None when no MRZ is found."""
    lines = mrz_lines(img)
    # Passport: line 1 starts 'P<'; line 2 follows. Tesseract often drops long '<' runs, so line 2
    # may come out short; its first 28 characters are what matter.
    # 'P' then one filler character; OCR often reads that '<' as S or K, so accept any character there
    starts = [i for i, l in enumerate(lines[:-1]) if re.match(r"^.?P.[A-Z]{3}", l) and len(lines[i + 1]) >= 28]
    if starts:
        line1, line2 = lines[starts[-1]], lines[starts[-1] + 1]
        line1 = "P<" + line1[line1.find("P") + 2:]
        shift = min(max(len(line2) - 44, 0), 2)  # a stray leading character
        candidates = [rebuild_td3_line2(line2[i:]) for i in range(shift + 1)]
        fields, checks = max((parse_td3(tidy_filler(line1, 44), c) for c in candidates),
                             key=lambda result: sum(result[1].values()))
        return "TD3", fields, checks
    # ID card: line 2 is unmistakable (birth date, check, sex, expiry); line 1 is above, names below
    rows = [i for i, l in enumerate(lines) if TD1_LINE2.match(l) and i > 0]
    if rows:
        i = rows[-1]
        line1 = tidy_filler(lines[i - 1], 30)
        line2 = rebuild_td1_line2(lines[i])
        line3 = tidy_filler(lines[i + 1], 30) if i + 1 < len(lines) else ""
        fields, checks = parse_td1(line1, line2, line3)
        return "TD1", fields, checks
    return None, {}, {}


def mrz_score(result):
    """More passing check digits is better; a name found breaks ties (the last line is the faintest)."""
    fmt, fields, checks = result[:3]
    return (fmt is not None, sum(checks.values()), bool(fields.get("surname")))


def find_mrz(img, original=None):
    """Photos come sideways or upside down: try each rotation, stop when the check digits all pass.
    Lighting correction can wash out faint print, so the uncorrected image gets a turn too."""
    best = (None, {}, {}, img)
    for candidate in (img, original):
        if candidate is None:
            continue
        for angle in (0, 90, 270, 180):
            rotated = candidate.rotate(angle, expand=True, fillcolor=255) if angle else candidate
            result = (*read_mrz(rotated), rotated)
            if mrz_score(result) > mrz_score(best):
                best = result
            if best[2] and all(best[2].values()) and best[1].get("surname"):
                return best
    return best


def plain(text):
    """Upper case, accents removed: the MRZ writes 'Adèle' as 'ADELE'."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().upper()


def printed_forms(field, value):
    """The ways an MRZ value can appear in the printed zone."""
    if field in ("date_of_birth", "expiry_date"):
        try:
            d = datetime.strptime(value, "%y%m%d")
        except ValueError:
            return []
        if field == "date_of_birth" and d.year > 2026:
            d = d.replace(year=d.year - 100)
        return [d.strftime(f) for f in ("%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %m %Y", "%d.%m.%y")]
    return [value] if value else []


def squash(text):
    """Keep only what matters for matching, and fold look-alikes (the same font fools both reads)."""
    return re.sub(r"[^A-Z0-9.\-/]", "", plain(text)).translate(str.maketrans("OIl", "011"))


def confirm_in_print(mrz_fields, text):
    """For each MRZ field, the printed form found in the visual zone, or None."""
    squashed = squash(text)
    words = set(re.findall(r"[A-Z0-9]+", plain(text)))
    found = {}
    for field, value in mrz_fields.items():
        if field == "sex":
            continue  # a single letter is always 'found' somewhere; it proves nothing
        if field in ("surname", "given_names"):
            # Names must match as whole words, or 'NICOLASK' would be found inside 'NICOLAS K...'
            parts = re.findall(r"[A-Z0-9]+", plain(value))
            found[field] = value if parts and all(p in words for p in parts) else None
            continue
        if field in ("date_of_birth", "expiry_date"):
            # Digit-only fields: allow one misread digit in the print (a wrong digit always breaks the
            # check digit, so the MRZ side already guards against the G/6-style collision)
            printed_dates = re.findall(r"\d{2}[.\-/ ]\d{2}[.\-/ ]\d{2,4}", plain(text))
            hits = [f for f in printed_forms(field, value)
                    if any(len(d) == len(f) and sum(a != b for a, b in zip(d, f)) <= 1 for d in printed_dates)]
            found[field] = hits[0] if hits else None
            continue
        hits = [f for f in printed_forms(field, value) if len(f) >= 2 and squash(f) in squashed]
        found[field] = hits[0] if hits else None
    return found


# ICAO 9303 sizes: an MRZ line spans about 89% of the document's width; a passport page (TD3)
# is 125 x 88 mm, an ID card (TD1) 85.6 x 54 mm.
MRZ_SHARE_OF_WIDTH = 0.89
HEIGHT_PER_WIDTH = {"TD3": 88 / 125, "TD1": 54 / 85.6}
MRZ_LENGTH = {"TD3": 44, "TD1": 30}


def text_boxes(img, config="", min_conf=40):
    """Each OCR'd line as (text, x0, y0, x1, y1), in pixels of img."""
    data = pytesseract.image_to_data(img, config=config, output_type=pytesseract.Output.DICT)
    lines = {}
    for i, word in enumerate(data["text"]):
        if not word.strip() or float(data["conf"][i]) < min_conf:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        x0, y0 = data["left"][i], data["top"][i]
        x1, y1 = x0 + data["width"][i], y0 + data["height"][i]
        text, a, b, c, d = lines.get(key, ("", x1, y1, x0, y0))
        lines[key] = (text + word, min(a, x0), min(b, y0), max(c, x1), max(d, y1))
    return list(lines.values())


def mrz_document_box(img, fmt):
    """The document's outline, worked out from where the MRZ sits and the format's fixed proportions."""
    # Tesseract scores long MRZ "words" at confidence 0, so keep everything it returns here
    lines = [l for l in text_boxes(img, f"--psm 3 -c tessedit_char_whitelist={MRZ_CHARS}", min_conf=0)
             if len(l[0]) >= 20 and l[0].count("<") >= 2]
    if not lines:
        return None
    # Real MRZ lines are the widest text on the page; texture or a hologram can produce short
    # '<'-heavy fragments, so keep only lines close to the widest one
    widest = max(l[3] - l[1] for l in lines)
    lines = [l for l in lines if l[3] - l[1] >= widest * 0.6]
    x0 = min(l[1] for l in lines)
    bottom = max(l[4] for l in lines)
    # Measure character width, not line width: Tesseract often drops the trailing '<' run
    char_width = max((l[3] - l[1]) / len(l[0]) for l in lines)
    width = char_width * MRZ_LENGTH[fmt] / MRZ_SHARE_OF_WIDTH
    if width < img.width * 0.25:
        return None  # implausibly small: better to send the whole photo than a wrong crop
    height = width * HEIGHT_PER_WIDTH[fmt]
    left = x0 - width * (1 - MRZ_SHARE_OF_WIDTH) / 2
    bottom += height * 0.08  # the MRZ sits a few millimetres above the bottom edge
    return left, bottom - height, left + width, bottom


def words_box(img):
    """No MRZ (an ID card's front): the area where confident words were found."""
    lines = [l for l in text_boxes(img) if len(l[0]) >= 3]
    if len(lines) < 3:
        return None
    x0, y0 = min(l[1] for l in lines), min(l[2] for l in lines)
    x1, y1 = max(l[3] for l in lines), max(l[4] for l in lines)
    # The portrait has no text, so the words stop short of it. ICAO card fronts put the photo on the
    # left: stretch the box leftwards to the card's 85.6 x 54 mm shape.
    x0 = min(x0, x1 - (y1 - y0) * 85.6 / 54)
    return x0, y0, x1, y1


def matching_rotation(original, upright):
    """read_side returns a processed, upright copy; find the turn that puts the colour original the same way."""
    target = ImageOps.grayscale(upright).resize((48, 48))
    best, best_diff = original, None
    for angle in (0, 90, 270, 180):
        rotated = original.rotate(angle, expand=True, fillcolor="white") if angle else original
        if rotated.size != upright.size:
            continue
        diff = sum(abs(a - b) for a, b in zip(ImageOps.grayscale(rotated).resize((48, 48)).getdata(),
                                              target.getdata()))
        if best_diff is None or diff < best_diff:
            best, best_diff = rotated, diff
    return best


def document_crop(path):
    """The ID upright and cropped to the document, in colour, for readers that work best without the
    background (vision LLMs shrink the whole photo to a fixed size, so the card's text gets tiny).
    Falls back to the whole upright photo when no document outline can be found."""
    fmt, _, _, upright, _ = read_side(path)
    image = matching_rotation(ocr_size(page_images(path)[0]), upright)
    box = mrz_document_box(upright, fmt) if fmt else words_box(upright)
    if not box:
        # No trustworthy outline usually means the turn was wrong too: send the photo as it came,
        # so a failed crop can never be worse than no crop
        return page_images(path)[0]
    # The MRZ gives the outline directly; a card front's text stops well short of its edges
    pad = 0.05 if fmt else 0.10
    x0, y0, x1, y1 = box
    dx, dy = (x1 - x0) * pad, (y1 - y0) * pad
    box = (max(0, x0 - dx), max(0, y0 - dy), min(image.width, x1 + dx), min(image.height, y1 + dy))
    return image.crop(tuple(int(v) for v in box))


@lru_cache(maxsize=64)
def read_side(path):
    """MRZ and upright image for one file. Cached: classification and extraction both need it."""
    original = ocr_size(page_images(path)[0])
    img = flatten_lighting(original)
    fmt, fields, checks, rotated = find_mrz(img, original)
    if fmt:
        return fmt, fields, checks, rotated, 0
    # No MRZ on this side (an ID card front): turn it upright using its printed labels instead
    upright, hits = upright_by_labels(img)
    return None, {}, {}, upright, hits


def read_id_document(paths):
    """paths: one passport image, or an ID card's sides in any order."""
    fmt, fields, checks, upright = None, {}, {}, []
    for path in paths:  # the MRZ is on the passport data page or the back of the card
        side_fmt, side_fields, side_checks, img, _ = read_side(path)
        upright.append(img)
        if side_fmt and not fmt:
            fmt, fields, checks = side_fmt, side_fields, side_checks
    printed_text = "\n".join(pytesseract.image_to_string(img) for img in upright)
    # Drop the MRZ itself from the printed text, or the MRZ would end up confirming its own misreads
    printed_text = "\n".join(l for l in printed_text.splitlines() if l.count("<") < 2)
    return {"format": fmt, "mrz": fields, "mrz_checks": checks,
            "printed": confirm_in_print(fields, printed_text), "printed_text": printed_text}
