-- Requires Tesseract and a local Ollama server with llama3.2 or PDF_CATALOG_OLLAMA_MODEL installed.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'pdf_extractor' AS invoice (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH 'examples/scanned-invoice.pdf',
  OCR 'auto',
  AGENT 'ollama'
);

SELECT page, text_source, has_embedded_text, round(ocr_confidence) AS mean_score
FROM invoice.pages ORDER BY page;
SHOW TABLES FROM invoice.extracted;
SELECT product, units, price FROM invoice.read_table('Produce orders') ORDER BY _row;
SELECT sum(units * price) AS calculated, invoice.field('Amount due') AS printed
FROM invoice.read_table(1, 1);
SELECT page, line_no, text FROM invoice.search('Riverside');
SELECT name, value, status, source, line_no, evidence
FROM invoice.extract_fields('Invoice number,Amount due,Supplier,Delivery location,Purchase order', page := 1)
ORDER BY name;
