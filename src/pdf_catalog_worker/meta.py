"""Discovery metadata for the built-in sales report and local PDF catalog."""

import json
from typing import Any

import pyarrow as pa

TITLE = "PDF Extractor"
DESCRIPTION = (
    "Extract tables and repeated records from local PDFs and trace results to the original pages, words and cells."
)
DOC = (
    "Attach a local PDF by filename using the stdio worker, or attach pdf_extractor for the built-in sales report. "
    "Each attachment has its own typed grids and document structure. Physical page and grid numbers start at one. "
    "Look up a table by its visible label, or copy its physical locator when names repeat. "
    "Matching unique headings produce a combined dataset. Use read_table for an individual grid, "
    "or opt into stitching for detail rows from a continuous table. Verify inferred units and summary rows "
    "against the original text before aggregating. "
    "Use ranked search for BM25, or semantic mode after installing the local model. "
    "Start with record_types. Each kind is a table under records. "
    "Use read_records for custom boundaries or validation. Inspect record_issues for warnings. "
    "Recognized financial statements appear under financials, with amounts in printed units. "
    "Request include_links := true with read_table or extract_data for _row_url and _table_url. "
    "Use viewer_url on cells, fields, search results and elements to check the source. "
    "The parser looks for ruled grids. Image-only pages may need separate OCR."
)
KEYWORDS = json.dumps(["PDF", "document", "text extraction", "layout", "tables", "records", "cells"])
MARKDOWN = (
    "## Read the document\n\n" + DOC + "\n\n"
    "## Check the extraction\n\n"
    "Start with `pages` to find page numbers. Compare `cells` against each detected "
    "table before relying on inferred types and totals. Empty pages can indicate a scan. "
    "This worker uses [pdfplumber](https://github.com/jsvine/pdfplumber) for text positions and table detection."
)
TASKS = [
    {
        "name": "typed_grid",
        "prompt": "Use extract_data to list products and integer units on page two, ordered by product.",
    },
    {
        "name": "extract_report_type",
        "prompt": "Use extract_fields to read the report type, review status and source line on page one.",
    },
    {"name": "headings", "prompt": "List section titles and starting pages in document order."},
    {"name": "element_count", "prompt": "Count all document elements."},
    {"name": "heading_count", "prompt": "Count headings using the element path function."},
    {"name": "q1_text", "prompt": "Return Q1 prose using the named section."},
    {"name": "fields", "prompt": "List printed field names by page."},
    {"name": "report_type", "prompt": "Look up the Report type with the scalar field function."},
    {"name": "notes", "prompt": "List all footnotes in order."},
    {"name": "q2_note", "prompt": "Find the Q2 table note by its label."},
    {"name": "details", "prompt": "Count the rows classified as detail."},
    {
        "name": "labeled_records",
        "prompt": "Use read_records with the Report type label to return the report type per page in order.",
    },
    {"name": "record_label_count", "prompt": "Using the records schema, count blocks starting with Report type."},
    {"name": "record_type_count", "prompt": "How many record types were automatically detected in this PDF?"},
    {"name": "record_field_count", "prompt": "How many automatically detected record field observations are there?"},
    {"name": "record_warning_count", "prompt": "Count the automatic record extraction warnings."},
    {"name": "warnings", "prompt": "Does the sample have zero extraction warnings?"},
    {"name": "find_sales", "prompt": "Find every sales table and show its page and locator in document order."},
    {"name": "document_label", "prompt": "Read the Q2 table by label anywhere in the report and total its units."},
    {"name": "label_units", "prompt": "Use the sales label on page two to find the number of units of Apples."},
    {
        "name": "extracted_units",
        "prompt": "Using the extracted schema, return the total units for each page in page order.",
    },
    {"name": "grid_total", "prompt": "Using read_table, total units in the first table on page two."},
    {"name": "page_headings", "prompt": "Show each page number and its first line of text in page order."},
    {"name": "summary", "prompt": "How many PDF pages and distinct table layouts are in the sample report?"},
    {"name": "revenue", "prompt": "What is the total value of sales on each page, in page order?"},
    {"name": "types", "prompt": "Which SQL type did the connector infer for the unit price?"},
    {
        "name": "returns",
        "prompt": "On which pages and lines does the report mention returns? Include the left coordinate.",
    },
    {"name": "link_count", "prompt": "How many URI annotations are embedded in the PDF?"},
    {"name": "title", "prompt": "What is the title recorded in the example PDF document properties?"},
    {"name": "orders", "prompt": "Which distinct page numbers contain the exact word Apples, in ascending order?"},
    {
        "name": "sales_change",
        "prompt": "Which product had the largest increase in units from Q1 to Q2? Give its name and the increase.",
    },
    {"name": "report_pages", "prompt": "How many pages in the example report have embedded text?"},
    {"name": "table_width", "prompt": "How many columns does the first table on the first page contain?"},
    {
        "name": "apple_units",
        "prompt": "What quantity appears in the second row, second column of the first table on page one?",
    },
]
CATALOG_TAGS = {
    "vgi.title": TITLE,
    "vgi.subtitle": "Explore a PDF by querying the tables, text and word positions on each page.",
    "vgi.doc_llm": DOC,
    "vgi.doc_md": MARKDOWN,
    "vgi.license": "0BSD",
    "vgi.author": "Query.Farm",
    "vgi.copyright": "Copyright 2026 Query Farm LLC",
    "vgi.keywords": KEYWORDS,
    "vgi.support_contact": "https://query.farm/",
    "vgi.support_policy_url": "https://query.farm/",
    "vgi.agent_test_tasks": json.dumps(TASKS),
}
SCHEMA_TAGS = {
    "vgi.title": "Document content",
    "domain": "documents",
    "vgi.keywords": KEYWORDS,
    "vgi.doc_llm": DOC,
    "vgi.doc_md": MARKDOWN,
    "vgi.categories": json.dumps([{"name": "document", "title": "Document", "description": DESCRIPTION}]),
}


def column(name: str, type_: pa.DataType, comment: str) -> pa.Field[Any]:
    """Build one field with its column documentation."""
    return pa.field(name, type_, metadata={b"comment": comment.encode()})


BOX_EDGES = {"x0": "Left", "top": "Upper", "x1": "Right", "bottom": "Lower"}


def tags(title: str, description: str, query: str) -> dict[str, str]:
    """Document one relation with an example against the bundled report."""
    extra = {}
    if title == "PDF metadata":
        extra["vgi.executable_examples"] = json.dumps(
            [
                {
                    "description": "Read the embedded title of the sample report",
                    "sql": query,
                    "expected_result": [["Orchard quarterly sales"]],
                }
            ]
        )
    return {
        **extra,
        "domain": "documents",
        "vgi.title": title,
        "vgi.keywords": KEYWORDS,
        "vgi.category": "document",
        "vgi.doc_llm": description + " " + DOC,
        "vgi.doc_md": description + "\n\n" + DOC,
        "vgi.example_queries": json.dumps([{"description": description, "sql": query}]),
    }
