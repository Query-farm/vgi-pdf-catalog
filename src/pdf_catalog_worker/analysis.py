"""Conservative table interpretation. Never mutate the source grid or its raw cells."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, localcontext

from .datasets import GridKey, Rows
from .structure import Inventory, Row, issue

type Matrix = list[list[str | None]]
type Profile = tuple[str, str | None, int]
SCALES = {"thousand": 1000, "million": 1000000, "billion": 1000000000}
CURRENCIES = {"USD": r"\b(?:usd|us dollars?)\b", "EUR": r"€|\beur(?:os?)?\b", "GBP": r"£|\bgbp\b"}
CONT = re.compile(r"\s*[-—(,: ]*\bcont(?:inued|['\u2019]?d|\.)\)?\s*$", re.I)
YEAR = re.compile(r"(?:FY\s*)?(?:19|20)\d\d(?:[-/]\d\d(?:[-/]\d\d)?)?", re.I)
NUMBER = re.compile(r"([+-]?)\s*([$€£]?)\s*((?:0|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)(?:\.\d+)?)\s*(%?)")
MARK = re.compile(r"(\*{1,3}|[†‡¹²³⁴⁵⁶⁷⁸⁹⁰]+|\[\d+\])\s*$")
STATEMENTS = {
    "income_statement": (
        r"income statements?|statements? of (?:income|earnings|operations|profit (?:and|or) loss)",
        {
            "revenue": "revenue|revenues|total revenue|total revenues|net sales|sales",
            "gross_profit": "gross profit",
            "operating_income": "operating income|income from operations",
            "net_income": "net income|net earnings|net profit|net loss",
        },
    ),
    "balance_sheet": (
        r"balance sheets?|statements? of financial position",
        {
            "total_assets": "total assets",
            "total_liabilities": "total liabilities",
            "total_equity": "total equity|total shareholders equity|total stockholders equity",
            "cash": "cash|cash and cash equivalents",
        },
    ),
    "cash_flow_statement": (
        r"(?:statements? of cash flows?|cash flow statements?)",
        {
            "operating_cash_flow": "operating cash flow|net cash from operating activities|"
            "net cash provided by operating activities",
            "investing_cash_flow": "investing cash flow|net cash from investing activities|"
            "net cash used in investing activities",
            "financing_cash_flow": "financing cash flow|net cash from financing activities|"
            "net cash provided by financing activities",
            "net_change_in_cash": "net change in cash|net increase in cash",
        },
    ),
    "shareholders_equity": (
        r"(?:statements? of (?:changes in )?)?(?:shareholders|stockholders) equity|statements? of changes in equity",
        {
            "retained_earnings": "retained earnings",
            "common_stock": "common stock",
            "total_equity": "total equity|total shareholders equity|total stockholders equity",
            "dividends": "dividends|dividends paid",
        },
    ),
}


def cleaned(text: str | None) -> str:
    """Fold simple variations without fuzzy matching financial metrics."""
    return " ".join(re.findall(r"\w+", MARK.sub("", text or "").casefold()))


def number(raw: str | None, scale: int = 1, percent: bool = False) -> str | None:
    """Convert only complete, unambiguous decimal values with valid grouping."""
    text = (raw or "").strip().replace("\u2212", "-")
    negative = text.startswith("(") and text.endswith(")")
    m = NUMBER.fullmatch(text[1:-1].strip() if negative else text)
    if not m or (negative and m[1]) or len(m[3]) > 55:
        return None
    with localcontext() as ctx:
        ctx.prec = 70
        value = Decimal(("-" if negative else m[1]) + m[3].replace(",", ""))
        value = value / 100 if percent or m[4] else value * scale
        return format(value, "f")


def currencies(text: str) -> set[str]:
    """Keep unspecified dollars distinct from explicitly named US dollars."""
    codes = {key for key, pattern in CURRENCIES.items() if re.search(pattern, text, re.I)}
    if "$" in text and "USD" not in codes:
        codes.add("$")
    return codes


def profile(head: str | None, values: list[str | None], context: str) -> Profile:
    """Infer unit evidence per physical grid, with column-specific units first."""
    label = cleaned(head)
    if re.search(r"\b(?:id|sku|no|code|zip|identifier|number)$", label):
        return "identifier", None, 1
    if label in ("year", "period", "date", "reporting period", "fiscal year"):
        return "period", None, 1
    present = [v for v in values if v and v.strip()]
    numbers = [v for v in present if number(v) is not None]
    if not numbers:
        return "text", None, 1
    if len(numbers) != len(present):
        return "mixed", None, 1
    if "%" in (head or "") or re.search(r"\bpercent(?:age)?\b", label) or any("%" in v for v in numbers):
        if any(re.search(r"[$€£]", v) for v in numbers) or (
            any("%" in v for v in numbers) and not all("%" in v for v in numbers)
        ):
            return "mixed", None, 1
        return "percentage", "%", 1
    if label in ("units", "count", "quantity", "employees", "headcount", "shares"):
        return "count", "count", 1
    evidence = (head or "") + " " + " ".join(numbers)
    codes = currencies(evidence + " " + context)
    scales = {n for word, n in SCALES.items() if re.search(rf"\b{word}s?\b", (head or "") + " " + context, re.I)}
    if len(codes) > 1 or len(scales) > 1:
        return "mixed", None, 1
    if re.search(r"\bper share\b", label):
        scales.clear()
    return ("currency" if codes else "number"), next(iter(codes), None), next(iter(scales), 1)


def role(line: list[str | None], head: list[str | None]) -> str:
    """Classify visible summary and non-data rows before aggregation."""
    if line == head:
        return "header"
    label = cleaned(line[0])
    if re.match(r"^(?:grand total|overall total|total)$", label):
        return "grand_total"
    if re.search(r"^(?:sub ?total|total)\b|\b(?:sub ?total|total)$", label):
        return "subtotal"
    if re.match(r"^(?:notes?|sources?|footnotes?)\b", label) or re.match(r"^(?:\*+|[†‡]|\[\d+\])", line[0] or ""):
        return "footnote"
    if len(line) > 1 and not any(v and v.strip() for v in line[1:]):
        return "heading" if label else "blank"
    return "detail"


def financial(rows: Inventory, g: Row, grid: Matrix, context: str) -> None:
    """Project unambiguous, explicitly named statements, retaining the printed scale."""
    label = cleaned(CONT.sub("", g.get("label") or ""))
    for name, (pattern, metrics) in STATEMENTS.items():
        if not re.fullmatch(r"(?:consolidated )?(?:" + pattern + r")(?: \d{4})?", label):
            continue
        codes = currencies(context + " " + " ".join(cell or "" for line in grid for cell in line))
        scales = {n for word, n in SCALES.items() if re.search(rf"\b{word}s?\b", context, re.I)}
        if len(codes) > 1 or len(scales) > 1:
            issue(rows, g, "statement_units", "Conflicting currency or scale.")
            return
        entries: dict[str, Row] = {}
        for r, line in enumerate(grid[1:], 2):
            for c, cell in enumerate(line[1:], 2):
                a, b = (line[0] or "").strip(), (grid[0][c - 1] or "").strip()
                period, metric = (a, b) if YEAR.fullmatch(a) else (b, a)
                if not YEAR.fullmatch(period):
                    continue
                for key, aliases in metrics.items():
                    if not re.fullmatch(aliases, cleaned(metric)):
                        continue
                    raw = number(cell)
                    if (
                        not raw
                        or "%" in (cell or "")
                        or len(raw.partition(".")[2]) > 6
                        or len(raw.lstrip("-").partition(".")[0]) > 32
                    ):
                        issue(rows, g, "statement_value", f"Check row {r}, column {c} for {key}.")
                        continue
                    item = entries.setdefault(
                        period,
                        {
                            "reporting_period": period,
                            "currency": next(iter(codes), None),
                            "scale": next(iter(scales), 1),
                            "page": g["page"],
                            "table_no": g["table_no"],
                            "locator": g["locator"],
                            "_metric_cells": {},
                        },
                    )
                    if key in item:
                        item[key] = None
                        item["_metric_cells"].pop(key, None)
                        issue(rows, g, "duplicate_metric", f"{key} occurs more than once for {period}.")
                    else:
                        item[key] = Decimal(raw)
                        item["_metric_cells"][key] = (r, c)
        if entries:
            rows.setdefault(name, []).extend(entries.values())
        else:
            issue(rows, g, "statement_layout", "No supported period and metric pair found.")
        return


def notes(rows: Inventory, matrices: dict[GridKey, Matrix]) -> None:
    """Associate a note with a unique marked cell, falling back to proximity."""
    markers: dict[tuple[int, str], Rows] = defaultdict(list)
    for (page, num), matrix in matrices.items():
        for r, line in enumerate(matrix, 1):
            for c, cell in enumerate(line, 1):
                if m := MARK.search(cell or ""):
                    markers[page, unicodedata.normalize("NFKC", m[1]).strip("[]")].append(
                        {"table_no": num, "row_no": r, "col_no": c}
                    )
    for note in rows["footnotes"]:
        marker = unicodedata.normalize("NFKC", note["marker"] or "").strip("[]().")
        matches = markers.get((note["page"], marker), [])
        if len(matches) > 1 and note.get("table_no"):
            matches = [m for m in matches if m["table_no"] == note["table_no"]]
        if len(matches) == 1:
            note.update(**matches[0], source="cell_marker", confidence="high")
        elif not note.get("table_no"):
            issue(rows, note, "unlinked_note", note["text"])
            note["confidence"] = "low"
        else:
            note["source"] = "proximity"
        rows["elements"][note["element_id"] - 1].update(
            table_no=note.get("table_no"), source=note["source"], confidence=note["confidence"]
        )


def analyze(rows: Inventory, matrices: dict[GridKey, Matrix]) -> None:
    """Link consecutive grids and expose conflicts instead of guessing conversions."""
    profiles: dict[tuple[str, int], set[Profile]] = defaultdict(set)
    lines: dict[int, Rows] = defaultdict(list)
    for line in rows["lines"]:
        if not line.get("table_no"):
            lines[line["page"]].append(line)
    previous: Row = {}
    for g in rows["tables"]:
        page, num = g["page"], g["table_no"]
        grid = matrices[page, num]
        label = g.get("label") or ""
        base = cleaned(CONT.sub("", label))
        context = " ".join(
            source_line["text"]
            for source_line in lines[page]
            if 0 <= g["top"] - source_line["bottom"] <= 100
            and (not previous or previous["page"] != page or source_line["top"] >= previous["bottom"])
        )
        g.update(root=(page, num), head=grid[0], context=context, continuation=False)
        if previous and page == previous["page"] + 1 and g["column_count"] == previous["column_count"]:
            repeat = grid[0] == previous["head"]
            aligned = all(abs(g[k] - previous[k]) <= 6 for k in ("x0", "x1"))
            continued = bool(CONT.search(label))
            same = bool(base and base == cleaned(CONT.sub("", previous.get("label") or "")))

            def numeric(line: list[str | None]) -> list[bool]:
                return [number(v) is not None for v in line]

            signature = numeric(grid[0])
            previous_grid = matrices[previous["page"], previous["table_no"]]
            compatible = any(signature) and any(
                signature == numeric(line)
                for line, k in zip(previous_grid, previous["roles"], strict=True)
                if k == "detail"
            )
            if aligned and same and (repeat or (continued and compatible)):
                g.update(root=previous["root"], head=previous["head"], continuation=True)
                if not currencies(context) and not re.search("thousand|million|billion", context, re.I):
                    g["context"] = previous["context"]
                issue(
                    rows,
                    g,
                    "continuation",
                    "Matching title and aligned "
                    + ("repeated header." if repeat else "numeric columns with a continued caption."),
                    "medium",
                )
            elif continued or (repeat and not label):
                issue(rows, g, "possible_continuation", "Insufficient evidence to combine adjacent grids.")
        g["logical_locator"] = f"/document/page[{g['root'][0]}]/table[{g['root'][1]}]"
        g["roles"] = [role(line, g["head"]) for line in grid]
        for r, kind in enumerate(g["roles"], 1):
            rows["row_roles"].append(
                {"page": page, "table_no": num, "row_no": r, "row_type": kind, "logical_locator": g["logical_locator"]}
            )
        if any(k == "grand_total" for k in g["roles"][:-1]):
            issue(rows, g, "summary_boundary", "A total precedes more rows. Check where the table ends.")
        g["profiles"] = []
        for i, h in enumerate(g["head"]):
            values = [
                line[i] for line, k in zip(grid, g["roles"], strict=True) if k in ("detail", "subtotal", "grand_total")
            ]
            info = profile(h, values, g["context"])
            g["profiles"].append(info)
            profiles[g["data_table"], i + 1].add(info)
            if info[0] == "mixed":
                issue(rows, g, "mixed_column", f"Column {i + 1} ({h}) contains mixed values or units.")
        financial(rows, g, grid, g["context"])
        previous = g
    for col in rows["columns"]:
        options = profiles[col["data_table"], col["col_no"]]
        kind, unit, scale = next(iter(options)) if len(options) == 1 else ("mixed", None, None)
        col.update(semantic_type=kind, unit=unit, scale=scale)
        if len(options) > 1:
            issue(rows, {}, "conflicting_units", f"{col['data_table']}.{col['column_name']} has inconsistent profiles.")
    notes(rows, matrices)
